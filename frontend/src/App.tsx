import { useEffect, useMemo, useRef, useState } from "react";
import { beaconEnd, endSession, getBudget, getConfig, makeLogger, traitChanges, type AppConfig, type BudgetSnapshot, type Logger, type Mode, type Pipeline, type SessionInfo, type Traits } from "./api";
import CameraView from "./CameraView";
import { ControllerClient } from "./controllerClient";
import { responseCost, transcriptionCost } from "./cost";
import { isExamRequest } from "./exam";
import Feedback from "./Feedback";
import { CameraIcon, ChartIcon, ChevronIcon, GearIcon, HangUpIcon, MicIcon, PhoneIcon, StethoscopeIcon } from "./icons";
import { EarLatency, percentile, type LatencySample } from "./latency";
import MicCheck, { MIC_CONSTRAINTS } from "./MicCheck";
import MoodMeter from "./MoodMeter";
import PatientFace, { FaceDrawing, UnknownFace } from "./PatientFace";
import { makeIsNoise } from "./noise";
import SettingsPanel from "./SettingsPanel";
import { duringCall, personaChoices, RANDOM, stepChoice, type Training } from "./settings";
import { connectLive, type LiveConnection } from "./liveCall";
import { connectTurn, type TurnConnection } from "./turnCall";
import { Conversation, type Line, type ReplyStats, type TurnRecord } from "./turns";

type Status = "idle" | "connecting" | "live" | "ended" | "error";
/** Who has the floor right now, for the call screen. */
type Voice = "idle" | "student" | "thinking" | "patient";

// Everything that belongs to one session. A new Start builds a new one, so nothing
// (meter, ids, transcript) leaks from the previous session.
type Live = {
  conn: LiveConnection | TurnConnection;
  meter: EarLatency;
  mic: MediaStream;
  conv: Conversation;
  log: Logger;
  controller: ControllerClient | null; // live pipeline, controller mode
  seen: Record<string, number>;
  timer: number;
  openTimer: number | null; // live pipeline: offer accepted but audio never connects
  startedAt: number;
  lastSpeech: number;
};

const STATUS_LABELS: Record<Status, string> = {
  idle: "Ready",
  connecting: "Connecting",
  live: "In consultation",
  ended: "Consultation ended",
  error: "Stopped",
};

const AXIS_LABELS: Record<string, string> = {
  honesty: "Honesty",
  emotionality: "Emotionality (worry)",
  extraversion: "Extraversion (talkative)",
  agreeableness: "Agreeableness",
  conscientiousness: "Conscientiousness (precise)",
  openness: "Openness",
};

const CEFR_LABELS: Record<string, string> = { A2: "A2 basic", B1: "B1", B2: "B2", C1: "C1 fluent" };

const STYLE_LABELS: Record<string, string> = {
  plain: "calm",
  reserved: "quiet",
  verbose: "chatty",
  upset: "worried",
  tangent: "drifts off topic",
  pleasing: "eager to please",
};

const PIPELINE_LABELS: Record<Pipeline, string> = {
  live: "Live call (streaming)",
  turn: "Turn by turn",
};

const OPEN_TIMEOUT_MS = 15_000; // live: offer accepted but audio never connects, usually a blocked network
const ACCESS_CODE_KEY = "vip.accessCode";
const PIPELINE_KEY = "vip.pipeline";
const LAST_CASE_KEY = "vip.lastCase"; // the random patient avoids the case just played
const SHOW_TRANSCRIPT_KEY = "vip.showTranscript"; // "1": show the transcript during the call (default: hidden)
const SHOW_MOOD_KEY = "vip.showMood"; // "1": show the patient's mood during the call (default: hidden, as in an exam)
const PATIENT_FACE_KEY = "vip.patientFace"; // "0": show initials instead of the patient's face (default: face)
const TRAINING_KEY = "vip.training"; // "exam": a random patient and no help during the call (default: practice)
const BODY_LANGUAGE_KEY = "vip.bodyLanguage"; // "1": watch gaze and nods with the camera (default: off)
const MIC_KEY = "vip.micDeviceId";
const BUDGET_STOP = "Interview ended because the budget cannot cover another question.";
const fmtUsd = (usd: number) => `$${usd.toFixed(2)}`;
const fmtSpend = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", maximumFractionDigits: 6,
}).format;

const fmtMs = (ms: number | null | undefined) => (ms == null ? "–" : `${ms} ms`);
const fmtSec = (ms: number | null | undefined) => (ms == null ? "–" : `${(ms / 1000).toFixed(1)} s`);
const fmtCost = (usd: number | null | undefined) => (usd == null ? "–" : usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(3)}`);

/** The small line under a patient reply: heard after … · cost; the tooltip has the breakdown. */
export function replyMeta(st: ReplyStats | null): { text: string; title: string } | null {
  if (!st || (st.latency_ms == null && st.usd == null)) return null;
  const total = st.usd != null || st.stt_usd != null ? (st.usd ?? 0) + (st.stt_usd ?? 0) : null;
  const how = st.latency_source && st.latency_source !== "mic" ? " (estimated)" : "";
  const parts = [`heard ${fmtSec(st.latency_ms)} after you stopped${how}`];
  if (st.usd != null) parts.push(`reply ${fmtCost(st.usd)}`);
  if (st.stt_usd != null) parts.push(`transcription ${fmtCost(st.stt_usd)}`);
  const sv = st.server;
  const server = [
    sv.stt_ms != null && `transcription ${fmtSec(sv.stt_ms)}`,
    sv.connect_ms != null && `connect ${fmtSec(sv.connect_ms)}`,
    sv.first_audio_ms != null && `first audio ${fmtSec(sv.first_audio_ms)}`,
    sv.reply_ms != null && `whole reply ${fmtSec(sv.reply_ms)}`,
    sv.engine_ms != null && `answer lookup ${fmtSec(sv.engine_ms)}`,
    sv.generate_ms != null && `generate ${fmtSec(sv.generate_ms)}`,
    sv.tts_ms != null && `speech ${fmtSec(sv.tts_ms)}`,
  ].filter(Boolean);
  if (server.length) parts.push(`server: ${server.join(", ")}`);
  return { text: `${fmtSec(st.latency_ms)} · ${fmtCost(total)}`, title: parts.join(" · ") };
}
const fmtClock = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
const initials = (name: string) =>
  name
    .split(/\s+/)
    .filter(Boolean)
    .map((w) => w[0]?.toUpperCase() ?? "")
    .slice(0, 2)
    .join("");

// Team tools (the personality editor) only with ?dev in the address; students never see them.
const DEV_TOOLS = typeof window !== "undefined" && new URLSearchParams(window.location.search).has("dev");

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
  const chatRef = useRef<HTMLDivElement>(null);
  const live = useRef<Live | null>(null);
  const cancelConnect = useRef(false); // "End consultation" pressed while the call is still being set up
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [configError, setConfigError] = useState("");
  const [caseId, setCaseId] = useState("");
  const [personaId, setPersonaId] = useState("");
  const [mode, setMode] = useState<Mode>("controller");
  const [pipeline, setPipeline] = useState<Pipeline>("live");
  const [netWarning, setNetWarning] = useState("");
  const [fallbacks, setFallbacks] = useState(0);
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
  const [voice, setVoice] = useState<Voice>("idle");
  const [conv, setConv] = useState<Conversation | null>(null); // kept after the call: per-reply stats
  const [blind, setBlind] = useState(false); // random patient: the complaint stays hidden until the end
  // Hidden during the call by default: reading the patient's words back is an advantage a real consultation doesn't give.
  const [showTranscript, setShowTranscript] = useState(() => loadPref(SHOW_TRANSCRIPT_KEY) === "1");
  // Personality changed on the setup screen for quick testing (null: the case's persona as it is).
  const [traits, setTraits] = useState<Traits | null>(null);
  const [sessionChanges, setSessionChanges] = useState<string[]>([]); // what the running/last session changed
  const toggleTranscript = (on: boolean) => {
    setShowTranscript(on);
    savePref(SHOW_TRANSCRIPT_KEY, on ? "1" : "");
  };
  // Hidden by default too: the student should feel the mood in the voice, not read it off a bar.
  const [showMood, setShowMood] = useState(() => loadPref(SHOW_MOOD_KEY) === "1");
  const toggleMood = (on: boolean) => {
    setShowMood(on);
    savePref(SHOW_MOOD_KEY, on ? "1" : "");
  };
  const [patientFace, setPatientFace] = useState(() => loadPref(PATIENT_FACE_KEY) !== "0");
  const togglePatientFace = (on: boolean) => {
    setPatientFace(on);
    savePref(PATIENT_FACE_KEY, on ? "" : "0");
  };
  // Off by default: the camera is optional, and the deployed site doesn't allow it (localhost only).
  const [bodyLanguage, setBodyLanguage] = useState(() => loadPref(BODY_LANGUAGE_KEY) === "1");
  const toggleBodyLanguage = (on: boolean) => {
    setBodyLanguage(on);
    savePref(BODY_LANGUAGE_KEY, on ? "1" : "");
  };
  const [training, setTraining] = useState<Training>(() => (loadPref(TRAINING_KEY) === "exam" ? "exam" : "practice"));
  const changeTraining = (t: Training) => {
    setTraining(t);
    savePref(TRAINING_KEY, t === "exam" ? "exam" : "");
  };
  const examMode = training === "exam";
  const [randomPersona, setRandomPersona] = useState(false); // practice: the server picks one of the case's personalities
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [cameraCheck, setCameraCheck] = useState(false); // the camera test on the setup screen is running
  const gearRef = useRef<HTMLButtonElement>(null);
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    getConfig()
      .then((cfg) => {
        setConfig(cfg);
        const c = cfg.cases.find((x) => x.id === cfg.default_case) ?? cfg.cases[0];
        setCaseId((prev) => prev || c?.id || "");
        setPersonaId((prev) => prev || c?.personas[0]?.id || "");
        setMode(cfg.default_mode);
        const allowed = cfg.pipelines ?? ["turn"];
        const remembered = loadPref(PIPELINE_KEY) as Pipeline;
        setPipeline(allowed.includes(remembered) ? remembered : (cfg.default_pipeline ?? allowed[0]));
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

  // Turn pipeline: the patient's reply plays in the <audio> element, that is when he "speaks".
  // A live call's stream plays all the time; there the output_audio_buffer events decide.
  useEffect(() => {
    const a = audioRef.current;
    if (!a) return;
    const onPlaying = () => {
      if (!a.srcObject) setVoice("patient");
    };
    const onStopped = () => {
      if (!a.srcObject) setVoice((v) => (v === "patient" ? "idle" : v));
    };
    a.addEventListener("playing", onPlaying);
    a.addEventListener("ended", onStopped);
    a.addEventListener("pause", onStopped);
    return () => {
      a.removeEventListener("playing", onPlaying);
      a.removeEventListener("ended", onStopped);
      a.removeEventListener("pause", onStopped);
    };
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

  // keep the newest message in view
  useEffect(() => {
    const el = chatRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines]);

  const currentCase = config?.cases.find((c) => c.id === caseId);
  const currentPersona = currentCase?.personas.find((p) => p.id === personaId) ?? currentCase?.personas[0];
  const baseTraits: Traits | null = currentPersona
    ? {
        hexaco: currentPersona.hexaco ?? {},
        humour: currentPersona.humour ?? "none",
        cefr: currentPersona.cefr ?? "B2",
        style: currentPersona.style,
        voice: currentPersona.voice,
        speaking_style: currentPersona.speaking_style ?? "",
        opening_line: currentPersona.opening_line ?? "",
      }
    : null;
  const edited = traits ?? baseTraits;
  const changes = baseTraits && edited ? traitChanges(baseTraits, edited) : {};
  const customPersona = Object.keys(changes).length > 0;
  const setTrait = <K extends keyof Traits>(key: K, value: Traits[K]) => {
    if (edited) setTraits({ ...edited, [key]: value });
  };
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
        setVoice("student");
        break;
      case "input_audio_buffer.speech_stopped":
        L.meter.speechStopped();
        setVoice("thinking");
        break;
      case "conversation.item.input_audio_transcription.completed": {
        const prices = config.pricing.transcribe[L.conn.session.transcribeModel];
        const usd = typeof e.usd === "number" ? e.usd : transcriptionCost(e.usage, prices);
        addCost(usd, !!e.usage);
        if (usd != null && e.item_id) L.conv.noteCost(e.item_id, usd);
        if (isExamRequest(e.transcript ?? "")) {
          setExam(true);
          void L.log("exam_request", { item_id: e.item_id, text: e.transcript });
        }
        if (e.ignored) setVoice("idle"); // noise: the patient won't answer it
        break;
      }
      case "conversation.item.input_audio_transcription.failed":
        setVoice("idle");
        break;
      case "conversation.item.truncated":
        void L.log("turn_truncated", { item_id: e.item_id, audio_end_ms: e.audio_end_ms });
        break;
      // live pipeline (WebRTC): when the patient's audio starts and stops playing
      case "output_audio_buffer.started":
        setVoice("patient");
        break;
      case "output_audio_buffer.stopped":
      case "output_audio_buffer.cleared":
        setVoice((v) => (v === "patient" ? "idle" : v));
        break;
      case "response.done":
        addCost(typeof e.usd === "number" ? e.usd : responseCost(e.response?.usage, config.pricing.realtime), !!e.response?.usage);
        break;
      case "error":
        console.error("realtime error", e);
        setError(e.error?.message ?? JSON.stringify(e.error));
        void L.log("error", { error: e.error });
        setVoice("idle");
        break;
    }
    L.controller?.onEvent(e);
    L.conv.noteTiming(e);
    emit(L, L.conv.handle(e));
    setLines([...L.conv.lines]);
  }

  // random: the server picks case and personality (exam). anyPersona: the chosen case, a personality picked by the server.
  async function start(random = false, anyPersona = false) {
    if (!config || live.current || !audioRef.current) return;
    cancelConnect.current = false;
    setStatus("connecting");
    setError("");
    setLines([]);
    setLat([]);
    setCost({ usd: 0, unpriced: 0 });
    setExam(false);
    setSession(null);
    setFeedbackSession(null);
    setSeen({});
    setVoice("idle");
    setElapsed(0);
    setNetWarning("");
    setFallbacks(0);
    setBlind(random);
    setSessionChanges(random || anyPersona ? [] : Object.keys(changes));

    const t0 = performance.now();
    let ready = false; // turn: capture is calibrated; live: the data channel is open
    let mic: MediaStream | null = null;
    let meter: EarLatency | null = null;
    try {
      const audio: MediaTrackConstraints = { ...MIC_CONSTRAINTS };
      if (micDeviceId) audio.deviceId = { exact: micDeviceId };
      if (bodyLanguage && navigator.mediaDevices?.getUserMedia) {
        // Ask for the camera now, before the call: a permission prompt during the call hides the self-view.
        try {
          const camera = await navigator.mediaDevices.getUserMedia({ video: true });
          camera.getTracks().forEach((t) => t.stop());
        } catch {
          // No camera or not allowed: the call goes on, and the camera card says why.
        }
      }
      mic = await navigator.mediaDevices.getUserMedia({ audio });
      if (cancelConnect.current) throw new DOMException("cancelled", "AbortError");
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
      setConv(conv);
      const common = {
        mic,
        // random: the server picks the case and the personality, avoiding the case just played
        params: random
          ? { case: "random", persona: "random", mode, avoid: loadPref(LAST_CASE_KEY) }
          : anyPersona
            ? { case: caseId, persona: RANDOM, mode }
            : { case: caseId, persona: personaId, mode, traits: customPersona ? JSON.stringify(changes) : undefined },
        // a code remembered from another server must not be sent where none is needed
        accessCode: config.access_code_required ? accessCode : "",
        audioEl: audioRef.current,
        onEvent,
      };
      const onReady = () => {
        ready = true;
        const L = live.current;
        if (!L) return;
        if (L.openTimer !== null) clearTimeout(L.openTimer);
        L.openTimer = null;
        setStatus("live");
      };
      let liveConn: LiveConnection | null = null;
      const conn =
        pipeline === "live"
          ? (liveConn = await connectLive({
              ...common,
              onRemoteStream: (s) => m.attachRemote(s),
              onState: (state) => {
                if (state === "failed") fail("Connection failed. If the venue Wi-Fi blocks WebRTC, try a phone hotspot or the turn-by-turn voice.");
                else if (state === "disconnected") setNetWarning("Connection unstable, trying to recover…");
                else if (state === "connected") setNetWarning("");
              },
              onOpen: onReady,
              onClose: () => {
                if (live.current) fail("The call was ended by the server.");
              },
            }))
          : await connectTurn({
              ...common,
              vad,
              onPlayback: () => {
                m.playbackStarted();
                setVoice("patient");
              },
              onPlaybackEnd: () => setVoice((v) => (v === "patient" ? "idle" : v)),
              onReady,
              onBudget: applyBudget,
              onCutoff: budgetCutoff,
              onError: fail,
            });
      if (cancelConnect.current) {
        // ended while the server was still setting up the call: hang up what was just created
        conn.close();
        void endSession(conn.session.sessionId);
        throw new DOMException("cancelled", "AbortError");
      }
      const log = makeLogger(conn.session.sessionId);
      const controller =
        liveConn && conn.session.mode === "controller"
          ? new ControllerClient({
              sessionId: conn.session.sessionId,
              transport: conn.session.transport ?? "",
              watchdogMs: config.watchdog_ms ?? 3000,
              send: liveConn.send,
              log,
              onFallback: setFallbacks,
              isNoise,
            })
          : null;
      const now = performance.now();
      const L: Live = {
        conn,
        meter: m,
        mic,
        conv,
        log,
        controller,
        seen: {},
        startedAt: now,
        lastSpeech: now,
        openTimer: null,
        timer: window.setInterval(() => tick(L), 1000),
      };
      live.current = L;
      setSession(conn.session);
      if (conn.session.case) {
        setCaseId(conn.session.case);
        if (conn.session.persona) setPersonaId(conn.session.persona);
        savePref(LAST_CASE_KEY, conn.session.case);
      }
      if (ready) setStatus("live");
      else if (pipeline === "live")
        L.openTimer = window.setTimeout(() => fail("Audio never connected. The network may block WebRTC: try a phone hotspot or the turn-by-turn voice."), OPEN_TIMEOUT_MS);
      if (conn.session.budget) applyBudget(conn.session.budget);
    } catch (err) {
      meter?.stop();
      mic?.getTracks().forEach((t) => t.stop());
      if (cancelConnect.current) {
        setStatus("idle"); // the student ended it while connecting: no error to show
        return;
      }
      console.error(err);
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
    setElapsed(Math.floor((now - L.startedAt) / 1000));
    if (now - L.startedAt > config.max_session_minutes * 60_000) {
      fail(`Stopped after ${config.max_session_minutes} minutes (session limit).`);
    } else if (now - L.lastSpeech > config.idle_stop_minutes * 60_000) {
      fail(`Stopped after ${config.idle_stop_minutes} minutes without the student speaking.`);
    }
  }

  async function stop(final: Status = "ended") {
    const L = live.current;
    if (!L) {
      // still connecting (waiting for the microphone or for OpenAI): start() sees this and cleans up
      if (status === "connecting") {
        cancelConnect.current = true;
        setStatus("idle");
        setVoice("idle");
      }
      return;
    }
    live.current = null;
    clearInterval(L.timer);
    if (L.openTimer !== null) clearTimeout(L.openTimer);
    L.controller?.stop();
    emit(L, L.conv.flush(true));
    void L.log("events_seen", { counts: L.seen });
    L.conn.close();
    L.meter.stop();
    L.mic.getTracks().forEach((t) => t.stop());
    setLines([...L.conv.lines]);
    setSeen({ ...L.seen });
    setNetWarning("");
    setStatus(final);
    setVoice("idle");
    await L.log.drain(); // the last turn records before session_ended
    await endSession(L.conn.session.sessionId);
    setFeedbackSession(L.conn.session.sessionId);
  }

  const ms = lat.map((s) => s.ms);
  const replies = lines.filter((l) => l.who === "patient" && l.text).length;
  const estimated = lat.filter((s) => s.source !== "mic").length;
  const busy = status === "connecting" || status === "live";
  const caseErrors = Object.entries(config?.case_errors ?? {});
  const patientName = currentPersona?.name ?? "the patient";
  const firstName = patientName.split(" ")[0];
  const patientInitials = initials(patientName);
  const choices = personaChoices(currentCase?.personas ?? [], STYLE_LABELS);
  const choiceId = randomPersona ? RANDOM : (currentPersona?.id ?? "");
  const choice = choices.find((c) => c.id === choiceId) ?? choices[0];
  const stepPersona = (delta: number) => {
    const next = stepChoice(choices, choiceId, delta);
    setRandomPersona(next === RANDOM);
    if (next !== RANDOM) setPersonaId(next);
    setTraits(null);
  };
  const shown = duringCall(training, { transcript: showTranscript, moodMeter: showMood, bodyLanguage });
  const startBlocked = !config
    ? "Loading…"
    : !config.has_key
      ? "No OpenAI key on the server yet"
      : budget?.can_start === false
        ? "The budget can't cover another consultation"
        : !caseId
          ? "Pick a case"
          : "";

  const voiceText =
    status === "connecting"
      ? "Connecting… stay quiet while the microphone gets ready."
      : voice === "student"
        ? "Listening to you…"
        : voice === "thinking"
          ? `${firstName} is thinking…`
          : voice === "patient"
            ? `${firstName} is speaking`
            : lines.length === 0
              ? `Say hello to ${firstName} when you're ready.`
              : "Your turn: ask your next question.";

  const showFeedback = session && feedbackSession === session.sessionId && (status === "ended" || status === "error") && lines.length > 0;
  // after a consultation the page shows only its feedback; "Back to start" returns to the setup and mic check
  const reviewing = Boolean(showFeedback);

  function backToStart() {
    setFeedbackSession(null);
    setLines([]);
    setStatus("idle");
    setError("");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  return (
    <div className={`app${busy ? " is-live" : ""}${!busy && !reviewing ? " is-setup" : ""}`}>
      {!busy && !reviewing && (
        <div className={`mode-bar ${examMode ? "exam" : "practice"}`}>
          <span className="mode-pill">{examMode ? "Exam mode" : "Practice mode"}</span>
          {examMode ? "A new patient is waiting" : "Pick a patient and start"}
        </div>
      )}
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">
            <StethoscopeIcon size={22} />
          </span>
          <div className="brand-text">
            <b>VIP</b>
            <span>Virtual Interview Patient</span>
          </div>
        </div>
        <div className="topbar-side">
          <span className={`status ${status}`}>
            <span className="status-dot" />
            {STATUS_LABELS[status]}
          </span>
          <button
            ref={gearRef}
            type="button"
            className="btn-icon settings-btn"
            aria-label="Settings"
            aria-expanded={settingsOpen}
            onClick={() => setSettingsOpen((o) => !o)}
          >
            <GearIcon size={20} />
          </button>
        </div>
        {settingsOpen && (
          <SettingsPanel
            anchor={gearRef}
            onClose={() => setSettingsOpen(false)}
            training={training}
            onTraining={changeTraining}
            pipelines={config?.pipelines ?? []}
            pipeline={pipeline}
            onPipeline={(p) => {
              setPipeline(p);
              savePref(PIPELINE_KEY, p);
            }}
            transcript={showTranscript}
            onTranscript={toggleTranscript}
            moodMeter={showMood}
            onMoodMeter={toggleMood}
            face={patientFace}
            onFace={togglePatientFace}
            bodyLanguage={bodyLanguage}
            onBodyLanguage={toggleBodyLanguage}
          />
        )}
      </header>

      <main>
        {configError && <p className="alert error">{configError}</p>}
        {caseErrors.length > 0 && (
          <details className="alert error">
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

        {reviewing ? (
          <div className="review-bar">
            <span className="muted small">Consultation with {patientName} ended.</span>
            <button type="button" className="btn btn-ghost btn-small" onClick={backToStart}>
              ← Back to start
            </button>
          </div>
        ) : !busy ? (
          <section className="card setup">
            <div className="setup-intro">
              <span className="hero-line" aria-hidden="true" />
              <span className="hero-line" aria-hidden="true" />
              <span className="hero-line" aria-hidden="true" />
              <h1>
                {status === "ended" || status === "error" ? (
                  "Start another consultation"
                ) : (
                  <>
                    Take a <span className="accent-text">history</span>
                  </>
                )}
              </h1>
              <p className="muted">
                <b>Talk to your patient like in clinic:</b> they only tell you what you ask.
              </p>
            </div>

            <div className="setup-patient">
              <div className="setup-face">
                {examMode || randomPersona ? (
                  <UnknownFace label={examMode ? "A new patient" : `${patientName}, personality not chosen yet`} />
                ) : patientFace && currentPersona ? (
                  <FaceDrawing
                    mood={{ ...(currentPersona.mood_start ?? { anxiety: 0, irritation: 0 }), opened: false }}
                    styles={currentPersona.styles ?? { anxiety: "open", irritation: "guarded" }}
                    speaking={false}
                    name={patientName}
                    age={currentPersona.age}
                    sex={currentPersona.sex}
                  />
                ) : (
                  <span className="avatar xxl">{patientInitials}</span>
                )}
                <b className="setup-name">{examMode ? "A new patient" : `${patientName}${currentPersona ? `, ${currentPersona.age}` : ""}`}</b>
              </div>

              <div className="setup-choices">
                {examMode ? (
                  <p className="exam-note">
                    <b>Case and personality are drawn when you start.</b>
                    Like in the exam, you find out by asking.
                  </p>
                ) : (
                  <>
                      <label className="field">
                        <span>Case</span>
                        <select
                          value={caseId}
                          onChange={(e) => {
                            setCaseId(e.target.value);
                            setPersonaId(config?.cases.find((c) => c.id === e.target.value)?.personas[0]?.id ?? "");
                            setTraits(null);
                            setRandomPersona(false);
                          }}
                        >
                          {config?.cases.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.title}
                            </option>
                          ))}
                        </select>
                      </label>

                    {choice && (
                      <div className="field">
                        <span id="personality-label">Personality</span>
                        <div className="persona-picker" role="group" aria-labelledby="personality-label">
                          <button type="button" className="btn-icon" aria-label="Previous personality" onClick={() => stepPersona(-1)}>
                            <ChevronIcon size={20} left />
                          </button>
                          <span className="persona-picker-text" aria-live="polite">
                            <b>{choice.label}</b>
                            <span>
                              {choice.hint}
                              {!randomPersona && customPersona && <span className="tag">adjusted</span>}
                            </span>
                          </span>
                          <button type="button" className="btn-icon" aria-label="Next personality" onClick={() => stepPersona(1)}>
                            <ChevronIcon size={20} />
                          </button>
                        </div>
                      </div>
                    )}

                    {DEV_TOOLS && !randomPersona && edited && config?.persona_options && (
                      <details className="persona-edit">
                        <summary>
                          Adjust {firstName}'s personality <span className="muted small">for testing</span>
                          {customPersona && <span className="tag">adjusted</span>}
                        </summary>
                        <div className="traits-grid">
                          {config.persona_options.axes.map((axis) => (
                            <label key={axis} className="field">
                              <span>{AXIS_LABELS[axis] ?? axis}</span>
                              <select value={edited.hexaco[axis] ?? "medium"} onChange={(e) => setTrait("hexaco", { ...edited.hexaco, [axis]: e.target.value })}>
                                {config.persona_options!.levels.map((l) => (
                                  <option key={l} value={l}>
                                    {l}
                                  </option>
                                ))}
                              </select>
                            </label>
                          ))}
                          <label className="field">
                            <span>Humour</span>
                            <select value={edited.humour} onChange={(e) => setTrait("humour", e.target.value)}>
                              {config.persona_options.humour.map((h) => (
                                <option key={h} value={h}>
                                  {h}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="field">
                            <span>Language level</span>
                            <select value={edited.cefr} onChange={(e) => setTrait("cefr", e.target.value)}>
                              {config.persona_options.cefr.map((c) => (
                                <option key={c} value={c}>
                                  {CEFR_LABELS[c] ?? c}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="field">
                            <span>Style</span>
                            <select value={edited.style} onChange={(e) => setTrait("style", e.target.value)}>
                              {config.persona_options.style.map((st) => (
                                <option key={st} value={st}>
                                  {STYLE_LABELS[st] ? `${st} (${STYLE_LABELS[st]})` : st}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="field">
                            <span>Voice</span>
                            <select value={edited.voice} disabled={!!config.voice_override} onChange={(e) => setTrait("voice", e.target.value)}>
                              {config.persona_options.voices.map((v) => (
                                <option key={v} value={v}>
                                  {v}
                                </option>
                              ))}
                            </select>
                          </label>
                        </div>
                        <label className="field">
                          <span>Speaking style</span>
                          <textarea rows={3} maxLength={600} value={edited.speaking_style} onChange={(e) => setTrait("speaking_style", e.target.value)} />
                        </label>
                        <label className="field">
                          <span>Opening line (answer to "What brings you in?")</span>
                          <input maxLength={240} value={edited.opening_line} onChange={(e) => setTrait("opening_line", e.target.value)} />
                        </label>
                        <div className="persona-edit-foot">
                          <button type="button" className="btn btn-ghost btn-small" disabled={!customPersona} onClick={() => setTraits(null)}>
                            Reset to the case's personality
                          </button>
                          <span className="muted small">
                            Applies to the next consultation and is saved in its log. Symptoms, facts, name and age stay as in the case file.
                            {config.voice_override && ` The server sets every voice to ${config.voice_override}.`}
                          </span>
                        </div>
                      </details>
                    )}
                  </>
                )}

                {config?.access_code_required && (
                  <label className="field">
                    <span>Access code</span>
                    <input
                      type="password"
                      autoComplete="off"
                      value={accessCode}
                      onChange={(e) => {
                        setAccessCode(e.target.value);
                        savePref(ACCESS_CODE_KEY, e.target.value);
                      }}
                    />
                  </label>
                )}

                <div className="setup-actions">
                  <button
                    className="btn btn-call"
                    onClick={() => void (examMode ? start(true) : start(false, randomPersona))}
                    disabled={!!startBlocked}
                    title={startBlocked || undefined}
                  >
                    <PhoneIcon size={20} />
                    Start consultation
                  </button>
                  <p className="muted small">
                    {startBlocked && startBlocked !== "Loading…" ? startBlocked : "Headphones recommended. Greet the patient to begin."}
                  </p>
                </div>
              </div>
            </div>
            {config && !config.has_key && (
              <p className="alert info">
                No OpenAI API key on the server yet, so the patient can't talk. You can still check your microphone below. To
                talk: put the key in <code>backend/.env</code> (<code>OPENAI_API_KEY=</code>) and restart the backend.
              </p>
            )}
          </section>
        ) : (
          <section className={`card call voice-${voice}`} aria-live="polite">
            <div className="call-patient">
              <div className="call-avatar">
                <span className="ring" />
                <span className="ring ring-2" />
                {patientFace ? (
                  <PatientFace
                    sessionId={session?.sessionId ?? null}
                    speaking={voice === "patient"}
                    name={patientName}
                    age={currentPersona?.age ?? 50}
                    sex={currentPersona?.sex}
                  />
                ) : (
                  <span className="avatar xl">{patientInitials}</span>
                )}
              </div>
              <div className="call-who">
                <h1>{patientName}</h1>
                <p className="muted">
                  {currentPersona ? `${currentPersona.age} · ` : ""}
                  {blind ? "New patient: find out why they came" : currentCase?.title}
                </p>
              </div>
            </div>
            <div className="call-state">
              <span className={`call-indicator ${voice}`}>
                {voice === "student" ? <MicIcon size={16} /> : <span className="eq"><i /><i /><i /></span>}
              </span>
              <span>{voiceText}</span>
            </div>
            <div className="call-meta">
              <span className="call-timer">{status === "live" ? fmtClock(elapsed) : "--:--"}</span>
              <span className="muted">
                reply time {fmtSec(ms.at(-1))} · typical {fmtSec(percentile(ms, 50))} · {fmtCost(cost.usd)} so far
              </span>
            </div>
            <div className="call-actions">
              <button className="btn btn-hangup" onClick={() => void stop()}>
                <HangUpIcon size={22} />
                End consultation
              </button>
            </div>
          </section>
        )}

        {budget?.cutoff ? (
          <p className="alert error" role="alert">
            The {fmtUsd(budget.limit_usd)} budget cannot cover another interview turn.
          </p>
        ) : (
          budget?.warning && (
            <p className="alert warn" role="status">
              Prototype spend has reached the $16 warning threshold.
            </p>
          )
        )}
        {netWarning && <p className="alert warn">{netWarning}</p>}
        {fallbacks > 0 && (
          <p className="alert error">
            The controller missed {fallbacks} {fallbacks === 1 ? "turn" : "turns"}; the patient answered with vague answers only.
            If this keeps happening, set CONTROLLER_TRANSPORT=relay (docs/m1-controller.md) or use the turn-by-turn voice.
          </p>
        )}
        {exam && (
          <p className="alert info">
            This simulation covers history-taking only. The patient agrees to the examination; carry on with your questions.
          </p>
        )}
        {error && !(budget?.cutoff && error === BUDGET_STOP) && <p className="alert error">{error}</p>}

        {showFeedback && session && (
          <>
            <Feedback
              sessionId={session.sessionId}
              accessCode={config?.access_code_required ? accessCode : ""}
              llmEnabled={!!config?.feedback_llm}
            />
            <div className="buttons">
              <button type="button" className="btn btn-primary" onClick={backToStart}>
                Back to start
              </button>
            </div>
          </>
        )}

        {busy && shown.moodMeter && session && <MoodMeter sessionId={session.sessionId} onHide={() => toggleMood(false)} />}

        {busy && bodyLanguage && session && (
          <CameraView
            sessionId={session.sessionId}
            patientSpeaking={voice === "patient"}
            onOff={() => toggleBodyLanguage(false)}
            selfView={shown.selfView}
          />
        )}

        {busy && !shown.transcript && (
          <section className="card chat">
            <div className="card-head">
              <h2>Conversation</h2>
              {!examMode && (
                <button type="button" className="btn btn-ghost btn-small" onClick={() => toggleTranscript(true)}>
                  Show transcript
                </button>
              )}
            </div>
            <p className="empty">
              The transcript is hidden during the consultation, as in a real one; listen to the patient. It appears when you end
              the call.
            </p>
          </section>
        )}

        {((busy && shown.transcript) || (!busy && !reviewing && lines.length > 0)) && (
          <section className="card chat">
            <div className="card-head">
              <h2>Conversation</h2>
              <span className="card-head-side">
                {lines.length > 0 && <span className="muted small">{lines.length} messages</span>}
                {busy && (
                  <button type="button" className="btn btn-ghost btn-small" onClick={() => toggleTranscript(false)}>
                    Hide
                  </button>
                )}
              </span>
            </div>
            <div className="chat-scroll" ref={chatRef}>
              {lines.length === 0 && <p className="empty">The conversation appears here as you talk.</p>}
              {lines.map((l) => {
                // controller mode: the patient doesn't answer these (room noise, "okay", "thank you"), so they aren't shown
                const ignored = session?.mode === "controller" && l.who === "student" && l.status === "done" && isNoise(l.text);
                if (ignored) return null;
                return (
                  <div key={l.id} className={`msg ${l.who} ${l.status}`}>
                    {l.who === "patient" && <span className="avatar sm">{patientInitials}</span>}
                    <div className="bubble">
                      {l.text || (
                        <span className="typing" aria-label="…">
                          <i />
                          <i />
                          <i />
                        </span>
                      )}
                      {l.who === "patient" &&
                        (() => {
                          const meta = replyMeta(conv?.replyStats(l.id) ?? null);
                          return meta ? (
                            <span className="bubble-meta" title={meta.title}>
                              {meta.text}
                            </span>
                          ) : null;
                        })()}
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        )}

        {!busy && !reviewing && (
          <details className="card panel">
            <summary>
              <MicIcon size={18} /> Microphone &amp; headphones check
            </summary>
            <MicCheck
              vad={vad}
              deviceId={micDeviceId}
              disabled={busy}
              onDeviceChange={(id) => {
                setMicDeviceId(id);
                savePref(MIC_KEY, id);
              }}
            />
          </details>
        )}

        {!busy && !reviewing && bodyLanguage && (
          <details className="card panel" onToggle={(e) => !e.currentTarget.open && setCameraCheck(false)}>
            <summary>
              <CameraIcon size={18} /> Camera check
            </summary>
            <div className="camcheck">
              <p className="muted small">
                See yourself and what the camera tracks before you start. Allow the camera when the browser asks.
              </p>
              {cameraCheck ? (
                <CameraView sessionId={null} patientSpeaking={false} inline onOff={() => setCameraCheck(false)} />
              ) : (
                <button type="button" onClick={() => setCameraCheck(true)}>
                  Test camera
                </button>
              )}
            </div>
          </details>
        )}

        <details className="card panel">
          <summary>
            <ChartIcon size={18} /> Session stats
          </summary>
          <div className="stats">
            <div className="stat">
              <span className="muted small">Reply time at the ear</span>
              <b>
                {fmtMs(percentile(ms, 50))} <span className="muted small">p50</span>
              </b>
              <span className="muted small">
                last {fmtMs(ms.at(-1))} · p95 {fmtMs(percentile(ms, 95))} · n={ms.length}
                {estimated > 0 && ` (${estimated} estimated)`}
              </span>
            </div>
            <div className="stat">
              <span className="muted small">This session</span>
              <b>≈ ${cost.usd.toFixed(3)}</b>
              <span className="muted small">
                {replies > 0 ? `${replies} ${replies === 1 ? "reply" : "replies"} · ${fmtCost(cost.usd / replies)} per reply` : "no replies yet"}
                {cost.unpriced > 0 && ` · + ${cost.unpriced} unpriced usage blocks`}
              </span>
            </div>
            {budget && (
              <div className="stat">
                <span className="muted small">{budget.phase === "prototype" ? "Prototype spend" : "Pitch spend"}</span>
                <b>
                  {fmtSpend(budget.spent_usd)} / {fmtUsd(budget.limit_usd)}
                </b>
                <span className="muted small">
                  {budget.pending_usd > 0 && `${fmtSpend(budget.pending_usd)} pending · `}
                  {budget.phase === "prototype" && `${fmtUsd(budget.pitch_reserve_usd)} reserved for the pitch`}
                </span>
              </div>
            )}
            {budget && (
              <>
                <div className="stat">
                  <span className="muted small">Reported tokens</span>
                  <b>{(budget.input_tokens + budget.output_tokens).toLocaleString()} total</b>
                  <span className="muted small">
                    {budget.input_tokens.toLocaleString()} input · {budget.output_tokens.toLocaleString()} output
                  </span>
                </div>
                <div className="stat">
                  <span className="muted small">Transcription</span>
                  <b>{fmtSpend(budget.transcription.spent_usd)}</b>
                  <span className="muted small">
                    {budget.transcription.audio_seconds.toLocaleString(undefined, { maximumFractionDigits: 2 })} s of audio
                    {budget.transcription.input_tokens !== null || budget.transcription.output_tokens !== null
                      ? ` · ${budget.transcription.input_tokens?.toLocaleString() ?? "–"} input · ${budget.transcription.output_tokens?.toLocaleString() ?? "–"} output tokens`
                      : budget.transcription.audio_seconds > 0 && " · token counts unavailable"}
                  </span>
                </div>
              </>
            )}
          </div>
          <ul className="session-facts muted small">
            <li>Session: {session?.sessionId ?? "–"}</li>
            <li>
              Voice: {session ? PIPELINE_LABELS[session.pipeline] ?? session.pipeline : "–"}
              {session?.callId ? ` (call ${session.callId})` : ""}
            </li>
            <li>
              Personality: {session?.persona ?? currentPersona?.id ?? "–"}
              {sessionChanges.length > 0 && ` (adjusted: ${sessionChanges.join(", ")})`}
            </li>
            <li>
              Mode: {session?.mode ?? "–"}
              {session?.transport ? ` (controller via ${session.transport})` : ""}
            </li>
            <li>Transcription: {session?.transcribeModel || "–"}</li>
            <li>Model: {config?.pricing.realtime_model ?? "–"}</li>
          </ul>
          {Object.keys(seen).length > 0 && (
            <>
              <p className="muted small">Event types received:</p>
              <ul className="events">
                {Object.entries(seen)
                  .sort()
                  .map(([type, n]) => (
                    <li key={type}>
                      {type} × {n}
                    </li>
                  ))}
              </ul>
            </>
          )}
        </details>

        {currentCase && currentCase.sources.length > 0 && (
          <footer className="sources">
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
          </footer>
        )}
      </main>

      <audio ref={audioRef} autoPlay />
    </div>
  );
}
