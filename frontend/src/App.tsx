import { useEffect, useMemo, useRef, useState } from "react";
import { beaconEnd, endSession, getBudget, getConfig, makeLogger, type AppConfig, type BudgetSnapshot, type Logger, type Mode, type SessionInfo } from "./api";
import { responseCost, transcriptionCost } from "./cost";
import { isExamRequest } from "./exam";
import Feedback from "./Feedback";
import { EarLatency, percentile, type LatencySample } from "./latency";
import MicCheck, { MIC_CONSTRAINTS } from "./MicCheck";
import { makeIsNoise } from "./noise";
import { connect, type RealtimeConnection } from "./realtime";
import { Conversation, type Line, type TurnRecord } from "./turns";

type Status = "idle" | "connecting" | "live" | "ended" | "error";

// Everything that belongs to one session. A new Start builds a new one, so nothing
// (meter, ids, transcript) leaks from the previous session.
type Live = {
  conn: RealtimeConnection;
  meter: EarLatency;
  mic: MediaStream;
  conv: Conversation;
  log: Logger;
  seen: Record<string, number>;
  timer: number;
  startedAt: number;
  lastSpeech: number;
};

const MODE_LABELS: Record<Mode, string> = {
  prompt: "Baseline (M0): whole case in the prompt",
  controller: "Controller (M1): facts unlocked per question",
};

const ACCESS_CODE_KEY = "vip.accessCode";
const MIC_KEY = "vip.micDeviceId";
const BUDGET_STOP = "Interview ended because the budget cannot cover another question.";
const fmtUsd = (usd: number) => `$${usd.toFixed(2)}`;

const fmtMs = (ms: number | null | undefined) => (ms == null ? "–" : `${ms} ms`);

function loadPref(key: string): string {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function savePref(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* private window: just don't remember it */
  }
}

export default function App() {
  const audioRef = useRef<HTMLAudioElement>(null);
  const live = useRef<Live | null>(null);
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [configError, setConfigError] = useState("");
  const [caseId, setCaseId] = useState("");
  const [personaId, setPersonaId] = useState("");
  const [mode, setMode] = useState<Mode>("controller");
  const [accessCode, setAccessCode] = useState(() => loadPref(ACCESS_CODE_KEY));
  const [micDeviceId, setMicDeviceId] = useState(() => loadPref(MIC_KEY));
  const [status, setStatus] = useState<Status>("idle");
  const [error, setError] = useState("");
  const [lines, setLines] = useState<Line[]>([]);
  const [lat, setLat] = useState<LatencySample[]>([]);
  const [cost, setCost] = useState({ usd: 0, unpriced: 0 });
  const [exam, setExam] = useState(false);
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [feedbackSession, setFeedbackSession] = useState<string | null>(null);
  const isNoise = useMemo(() => makeIsNoise(config?.noise), [config]);
  const [seen, setSeen] = useState<Record<string, number>>({});
  const [budget, setBudget] = useState<BudgetSnapshot | null>(null);

  useEffect(() => {
    getConfig()
      .then((cfg) => {
        setConfig(cfg);
        const c = cfg.cases.find((x) => x.id === cfg.default_case) ?? cfg.cases[0];
        setCaseId((prev) => prev || c?.id || "");
        setPersonaId((prev) => prev || c?.personas[0]?.id || "");
        setMode(cfg.default_mode);
      })
      .catch((e) => setConfigError(String(e?.message ?? e)));

    // Closing the tab: normal fetches may be cancelled, beacons are delivered.
    const onPageHide = () => {
      const L = live.current;
      if (!L) return;
      for (const r of L.conv.flush(true)) L.log.beacon("turn", r);
      L.log.beacon("events_seen", { counts: L.seen });
      beaconEnd(L.conn.session.sessionId);
    };
    window.addEventListener("pagehide", onPageHide);
    // No stop() here: Vite's hot reload re-runs this effect and would kill a live session.
    return () => window.removeEventListener("pagehide", onPageHide);
  }, []);

  useEffect(() => {
    if (!config) return;
    let active = true;
    const refresh = async () => {
      try {
        const snapshot = await getBudget();
        if (active) applyBudget(snapshot);
      } catch {
        // The backend still enforces the cap if a refresh fails.
      }
    };
    void refresh();
    const timer = window.setInterval(refresh, 2000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [config]);

  const currentCase = config?.cases.find((c) => c.id === caseId);
  const vad = { threshold: config?.vad_threshold, prefixMs: config?.vad_prefix_ms, silenceMs: config?.vad_silence_ms };

  function addCost(usd: number | null, hadUsage: boolean) {
    if (!hadUsage) return;
    setCost((c) => (usd == null ? { ...c, unpriced: c.unpriced + 1 } : { ...c, usd: c.usd + usd }));
  }

  function emit(L: Live, records: TurnRecord[]) {
    for (const r of records) void L.log("turn", r);
  }

  function fail(message: string) {
    setError(message);
    void stop("error");
  }

  function budgetCutoff() {
    setError(BUDGET_STOP);
    void stop();
  }

  function applyBudget(snapshot: BudgetSnapshot) {
    setBudget((current) => current?.phase === snapshot.phase && current.spent_usd > snapshot.spent_usd ? current : snapshot);
    if (snapshot.cutoff && live.current) budgetCutoff();
  }

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  function onEvent(e: any) {
    const L = live.current;
    if (!L || !config) return;
    L.seen[e.type] = (L.seen[e.type] ?? 0) + 1;
    switch (e.type) {
      case "input_audio_buffer.speech_started":
        L.meter.speechStarted();
        L.lastSpeech = performance.now();
        break;
      case "input_audio_buffer.speech_stopped":
        L.meter.speechStopped();
        break;
      case "conversation.item.input_audio_transcription.completed": {
        const prices = config.pricing.transcribe[L.conn.session.transcribeModel];
        const usd = typeof e.usd === "number" ? e.usd : transcriptionCost(e.usage, prices);
        addCost(usd, !!e.usage);
        if (isExamRequest(e.transcript ?? "")) {
          setExam(true);
          void L.log("exam_request", { item_id: e.item_id, text: e.transcript });
        }
        break;
      }
      case "conversation.item.truncated":
        void L.log("turn_truncated", { item_id: e.item_id, audio_end_ms: e.audio_end_ms });
        break;
      case "response.done":
        addCost(typeof e.usd === "number" ? e.usd : responseCost(e.response?.usage, config.pricing.realtime), !!e.response?.usage);
        break;
      case "error":
        console.error("realtime error", e);
        setError(e.error?.message ?? JSON.stringify(e.error));
        void L.log("error", { error: e.error });
        break;
    }
    emit(L, L.conv.handle(e));
    setLines([...L.conv.lines]);
  }

  async function start() {
    if (!config || live.current || !audioRef.current) return;
    setStatus("connecting");
    setError("");
    setLines([]);
    setLat([]);
    setCost({ usd: 0, unpriced: 0 });
    setExam(false);
    setSession(null);
    setFeedbackSession(null);
    setSeen({});

    const t0 = performance.now();
    let ready = false;
    let mic: MediaStream | null = null;
    let meter: EarLatency | null = null;
    try {
      const audio: MediaTrackConstraints = { ...MIC_CONSTRAINTS };
      if (micDeviceId) audio.deviceId = { exact: micDeviceId };
      mic = await navigator.mediaDevices.getUserMedia({ audio });
      const onSample = (s: LatencySample) => {
        setLat((xs) => [...xs, s]);
        const L = live.current;
        if (L) emit(L, L.conv.latency(s, s.at - t0));
      };
      const m = new EarLatency(mic, { silenceMs: config.vad_silence_ms, onSample });
      meter = m;
      await m.resume();
      const conv = new Conversation(
        () => performance.now() - t0,
        (u) => responseCost(u as Parameters<typeof responseCost>[0], config.pricing.realtime),
      );
      const conn = await connect({
        mic,
        params: { case: caseId, persona: personaId, mode },
        // a code remembered from another server must not be sent where none is needed
        accessCode: config.access_code_required ? accessCode : "",
        audioEl: audioRef.current,
        vad,
        onPlayback: () => m.playbackStarted(),
        onEvent,
        onReady: () => {
          ready = true;
          if (live.current) setStatus("live");
        },
        onBudget: applyBudget,
        onCutoff: budgetCutoff,
        onError: fail,
      });
      const log = makeLogger(conn.session.sessionId);
      const now = performance.now();
      const L: Live = {
        conn,
        meter: m,
        mic,
        conv,
        log,
        seen: {},
        startedAt: now,
        lastSpeech: now,
        timer: window.setInterval(() => tick(L), 1000),
      };
      live.current = L;
      setSession(conn.session);
      if (ready) setStatus("live");
      applyBudget(conn.session.budget);
    } catch (err) {
      console.error(err);
      meter?.stop();
      mic?.getTracks().forEach((t) => t.stop());
      const name = (err as Error)?.name;
      setError(
        name === "NotAllowedError" || name === "NotFoundError"
          ? "No microphone: allow mic access for this page (open it as http://localhost:5173, not via an IP address) and check a headset is plugged in."
          : String((err as Error)?.message ?? err),
      );
      setStatus("error");
    }
  }

  function tick(L: Live) {
    if (live.current !== L || !config) return;
    emit(L, L.conv.flush(false));
    setSeen({ ...L.seen });
    // Cost caps: a forgotten tab in a loud room would keep answering background chatter.
    const now = performance.now();
    if (now - L.startedAt > config.max_session_minutes * 60_000) {
      fail(`Stopped after ${config.max_session_minutes} minutes (session limit).`);
    } else if (now - L.lastSpeech > config.idle_stop_minutes * 60_000) {
      fail(`Stopped after ${config.idle_stop_minutes} minutes without the student speaking.`);
    }
  }

  async function stop(final: Status = "ended") {
    const L = live.current;
    if (!L) return;
    live.current = null;
    clearInterval(L.timer);
    emit(L, L.conv.flush(true));
    void L.log("events_seen", { counts: L.seen });
    L.conn.close();
    L.meter.stop();
    L.mic.getTracks().forEach((t) => t.stop());
    setLines([...L.conv.lines]);
    setSeen({ ...L.seen });
    setStatus(final);
    await L.log.drain(); // the last turn records before session_ended
    await endSession(L.conn.session.sessionId);
    setFeedbackSession(L.conn.session.sessionId);
  }

  const ms = lat.map((s) => s.ms);
  const estimated = lat.filter((s) => s.source !== "mic").length;
  const busy = status === "connecting" || status === "live";
  const caseErrors = Object.entries(config?.case_errors ?? {});

  return (
    <main>
      <header>
        <h1>VIP – Virtual Interview Patient</h1>
        <span className={`status ${status}`}>{status}</span>
      </header>

      {configError && <p className="error">{configError}</p>}
      {caseErrors.length > 0 && (
        <details className="error">
          <summary>
            {caseErrors.length} case {caseErrors.length === 1 ? "file is" : "files are"} invalid and hidden from the list
          </summary>
          {caseErrors.map(([file, msg]) => (
            <pre key={file}>
              {file}: {msg}
            </pre>
          ))}
        </details>
      )}

      <section className="controls">
        <label>
          Case
          <select
            value={caseId}
            disabled={busy}
            onChange={(e) => {
              setCaseId(e.target.value);
              setPersonaId(config?.cases.find((c) => c.id === e.target.value)?.personas[0]?.id ?? "");
            }}
          >
            {config?.cases.map((c) => (
              <option key={c.id} value={c.id}>
                {c.title}
              </option>
            ))}
          </select>
        </label>
        <label>
          Patient
          <select value={personaId} disabled={busy} onChange={(e) => setPersonaId(e.target.value)}>
            {currentCase?.personas.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}, {p.age} – {p.id}
              </option>
            ))}
          </select>
        </label>
        <label>
          Mode
          <select value={mode} disabled={busy} onChange={(e) => setMode(e.target.value as Mode)}>
            {config?.modes.map((m) => (
              <option key={m} value={m}>
                {MODE_LABELS[m] ?? m}
              </option>
            ))}
          </select>
        </label>
        {config?.access_code_required && (
          <label>
            Access code
            <input
              type="password"
              value={accessCode}
              disabled={busy}
              onChange={(e) => {
                setAccessCode(e.target.value);
                savePref(ACCESS_CODE_KEY, e.target.value);
              }}
            />
          </label>
        )}
        <div className="buttons">
          <button
            onClick={start}
            disabled={!config || !caseId || busy || !config.has_key || budget?.can_start === false}
            title={config && !config.has_key ? "No OpenAI key on the server yet" : undefined}
          >
            Start
          </button>
          <button onClick={() => void stop()} disabled={!busy}>
            End
          </button>
        </div>
      </section>
      {currentCase && currentCase.sources.length > 0 && (
        <p className="sources">
          Case data from:{" "}
          {currentCase.sources.map((s, i) => (
            <span key={s.name}>
              {i > 0 && " · "}
              {s.url ? (
                <a href={s.url} target="_blank" rel="noreferrer">
                  {s.name}
                </a>
              ) : (
                s.name
              )}{" "}
              ({s.licence})
            </span>
          ))}
        </p>
      )}
      {config && !config.has_key ? (
        <p className="banner">
          No OpenAI API key on the server yet, so the patient can't talk. You can check the microphone and headphones below.
          To talk: put the key in <code>backend/.env</code> (<code>OPENAI_API_KEY=</code>) and restart the backend.
        </p>
      ) : status === "connecting" ? (
        <p className="hint">Stay quiet while the microphone gets ready.</p>
      ) : (
        <p className="hint">Use headphones, otherwise the patient hears itself. Then greet the patient.</p>
      )}

      <MicCheck
        vad={vad}
        deviceId={micDeviceId}
        disabled={busy}
        onDeviceChange={(id) => {
          setMicDeviceId(id);
          savePref(MIC_KEY, id);
        }}
      />

      <section className="metrics">
        <div>
          <b>Reply latency at the ear</b> last {fmtMs(ms.at(-1))} · p50 {fmtMs(percentile(ms, 50))} · p95{" "}
          {fmtMs(percentile(ms, 95))} · n={ms.length}
          {estimated > 0 && <span className="muted"> ({estimated} estimated from VAD)</span>}
        </div>
        <div>
          <b>Session cost</b> ≈ ${cost.usd.toFixed(3)}
          {cost.unpriced > 0 && <span className="muted"> + {cost.unpriced} unpriced usage blocks</span>}
        </div>
        {budget && (
          <div>
            <b>{budget.phase === "prototype" ? "Prototype spend" : "Pitch spend"}</b>{" "}
            {fmtUsd(budget.spent_usd)} / {fmtUsd(budget.limit_usd)}
            {budget.pending_usd > 0 && <span className="muted"> · ${budget.pending_usd.toFixed(3)} pending</span>}
            {budget.phase === "prototype" && <span className="muted"> · {fmtUsd(budget.pitch_reserve_usd)} reserved for the pitch</span>}
          </div>
        )}
      </section>

      {budget?.cutoff ? (
        <p className="error" role="alert">The {fmtUsd(budget.limit_usd)} budget cannot cover another interview turn.</p>
      ) : budget?.warning && (
        <p className="banner" role="status">Prototype spend has reached the $16 warning threshold.</p>
      )}
      {exam && (
        <div className="banner">
          This simulation covers history-taking only. The patient agrees to the examination; carry on with your questions.
        </div>
      )}
      {error && !(budget?.cutoff && error === BUDGET_STOP) && <p className="error">{error}</p>}

      <section className="transcript">
        {lines.length === 0 && <p className="muted">The transcript appears here.</p>}
        {lines.map((l) => {
          // controller mode: the patient doesn't answer these (room noise, "okay", "thank you")
          const ignored = session?.mode === "controller" && l.who === "student" && l.status === "done" && isNoise(l.text);
          return (
            <p key={l.id} className={`line ${l.who} ${l.status}${ignored ? " ignored" : ""}`}>
              <b>{l.who === "student" ? "You" : "Patient"}:</b> {l.text || "…"}
              {ignored && <span className="tag">ignored as noise</span>}
            </p>
          );
        })}
      </section>

      {/* after the interview (ended, or stopped by a cap): diagnosis, then the feedback screen */}
      {session && feedbackSession === session.sessionId && (status === "ended" || status === "error") && lines.length > 0 && (
        <Feedback
          sessionId={session.sessionId}
          accessCode={config?.access_code_required ? accessCode : ""}
          llmEnabled={!!config?.feedback_llm}
        />
      )}

      <details>
        <summary>Session details</summary>
        <ul>
          <li>Session: {session?.sessionId ?? "–"}</li>
          <li>Mode: {session?.mode ?? "–"}</li>
          <li>Transcription: {session?.transcribeModel || "–"}</li>
          <li>Model: {config?.pricing.realtime_model ?? "–"}</li>
        </ul>
        <p>Event types received (first check that these names match what the code handles):</p>
        <ul className="events">
          {Object.entries(seen)
            .sort()
            .map(([type, n]) => (
              <li key={type}>
                {type} × {n}
              </li>
            ))}
        </ul>
      </details>

      <audio ref={audioRef} autoPlay />
    </main>
  );
}
