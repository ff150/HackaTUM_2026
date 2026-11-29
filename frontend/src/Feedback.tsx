// Feedback after the interview (docs/feedback.md):
// 1. the student names up to 3 diagnoses, most likely first
// 2. the rule-based report (instant), compact: the score, the diagnosis and the top things to do next on
//    top; the details in tabs (history and answer key, communication, AI coach, mood, transcript)
// 3. the AI coach (optional, separate call, never changes the score)
import { useEffect, useState } from "react";
import { getCoach, getFeedback, type CoachReport, type FeedbackFact, type FeedbackMood, type FeedbackNonverbal, type FeedbackReport, type SessionStats, type Verdict } from "./api";
import { criterionLabel, describeChange, describeSignals } from "./mood";
import { tipKind, verdict } from "./feedbackSummary";

type Props = {
  sessionId: string;
  accessCode: string;
  llmEnabled: boolean;
  onAgain: () => void; // back to the setup for the next consultation
};

type Tab = "history" | "communication" | "coach" | "mood" | "transcript";

const VERDICT_LABEL: Record<Verdict, string> = { correct: "correct", close: "close", wrong: "not it" };
const NEXT_SHOWN = 3; // "Next time" shows the most important tips; the rest behind "+N more"

/** How the patient felt and which questions moved the mood; not scored, the student only heard it during the call. */
function MoodSection({ mood, name }: { mood: Extract<FeedbackMood, { available: true }>; name: string }) {
  const criteria = Object.entries(mood.by_criterion);
  return (
    <>
      <p className="muted">
        Not part of the score. Peak anxiety {mood.peak.anxiety}/4, peak irritation {mood.peak.irritation}/4
        {mood.opened ? `, and ${name} opened up about the real worry.` : `; ${name} never opened up about the real worry.`}
      </p>
      {criteria.length > 0 && (
        <p className="muted small">
          {criteria
            .map(([c, n]) => `${criterionLabel(c)}: ${n.calming} calming, ${n.upsetting} upsetting`)
            .join(" · ")}
        </p>
      )}
      {mood.changes.length === 0 ? (
        <p className="muted">Nothing you said changed how {name} felt.</p>
      ) : (
        <ul className="fb-rows">
          {mood.changes.map((c) => (
            <li key={c.turn} className="fb-row">
              <div>
                <b>Question {c.turn}:</b> {describeChange(c.before, c.after)}{" "}
                <span className="muted small">
                  · {c.signals.length ? describeSignals(c.signals) : `settled back towards ${name}'s usual mood`}
                </span>
              </div>
              {c.question && <div className="fb-quote">“{c.question}”</div>}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** What the optional camera saw while the patient spoke; not scored. */
function NonverbalSection({ n, name }: { n: Extract<FeedbackNonverbal, { available: true }>; name: string }) {
  return (
    <>
      <h3>Body language</h3>
      <p className="muted">
        While {name} spoke ({n.answers} {n.answers === 1 ? "answer" : "answers"}): eye contact {Math.round(n.eye_contact * 100)}%,{" "}
        {n.nods} {n.nods === 1 ? "nod" : "nods"}
        {n.turned_away_s > 0 ? `, turned away ${n.turned_away_s.toFixed(1)} s` : ""}
        {n.leaning >= 0.25 ? `, leaned in ${Math.round(n.leaning * 100)}% of the time` : ""}.
      </p>
      {n.low_eye_contact.length > 0 && (
        <ul className="fb-rows">
          {n.low_eye_contact.map((x) => (
            <li key={`${x.turn}-${x.eye_contact}`} className="fb-row">
              <div>
                <b>Answer to question {x.turn}:</b> eye contact {Math.round(x.eye_contact * 100)}%
                {x.mattered && <span className="muted small"> · a moment that mattered to {name}</span>}
              </div>
              {x.question && <div className="fb-quote">“{x.question}”</div>}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** Show the total as a ring that fills with the score. */
function ScoreRing({ total, max }: { total: number; max: number }) {
  const r = 70;
  const full = 2 * Math.PI * r;
  const part = max ? (Math.min(total, max) / max) * full : 0;
  return (
    <svg className="fb-ring" width="168" height="168" viewBox="0 0 168 168" role="img" aria-label={`Score ${total} of ${max}`}>
      <circle cx="84" cy="84" r={r} className="fb-ring-track" />
      <circle cx="84" cy="84" r={r} className="fb-ring-fill" strokeDasharray={`${part} ${full}`} transform="rotate(-90 84 84)" />
      <text x="84" y="88" textAnchor="middle" className="fb-ring-total">
        {total}
      </text>
      <text x="84" y="114" textAnchor="middle" className="fb-ring-max">
        of {max}
      </text>
    </svg>
  );
}

function ScoreTile({ label, points, max, sub }: { label: string; points: number; max: number; sub: string }) {
  const pct = max ? Math.round((points / max) * 100) : 0;
  return (
    <div className="fb-tile">
      <div className="fb-tile-head">
        <span>{label}</span>
        <b>
          {points}
          <small> / {max}</small>
        </b>
      </div>
      <div className="meter">
        <div className="meter-fill" style={{ width: `${pct}%` }} />
      </div>
      <div className="fb-tile-sub">{sub}</div>
    </div>
  );
}

/** What the patient knew about one fact and the question that finds it. */
function FactDetail({ f, name }: { f: FeedbackFact; name: string }) {
  return (
    <div className="fb-fact-body">
      <div>
        <span className="muted">The truth:</span> {f.truth}
      </div>
      <div>
        <span className="muted">{name} would have said:</span> “{f.answer}”{" "}
        <span className="muted">(to a vague question: “{f.vague}”)</span>
      </div>
      {f.volunteered && <div className="muted">{name} told you this unprompted.</div>}
      {f.found && f.question && (
        <div>
          <span className="muted">Your question:</span> “{f.question}”
        </div>
      )}
      {!f.found && f.good_question && (
        <div>
          <span className="muted">Try asking:</span> “{f.good_question}”
        </div>
      )}
    </div>
  );
}

/** One row per topic with a chip per fact: found, a missed red flag, or missed. A tap opens the fact. */
function HistoryTab({ r, name }: { r: FeedbackReport; name: string }) {
  const [open, setOpen] = useState<string | null>(null);
  const groups = new Map<string, FeedbackFact[]>();
  for (const f of r.facts) groups.set(f.category_label, [...(groups.get(f.category_label) ?? []), f]);
  return (
    <>
      {r.facts_source === "replayed" && (
        <p className="muted small">This session ran without the controller, so the facts found are estimated from your questions.</p>
      )}
      <p className="muted small fb-legend">
        Tap a topic to see what {name} knew and the question that finds it. <span className="fb-key found">✓ found</span> ·{" "}
        <span className="fb-key red">! red flag</span> · grey: missed
      </p>
      <div className="fb-cats-rows">
        {[...groups.entries()].map(([cat, facts]) => {
          const found = facts.filter((f) => f.found || f.volunteered).length;
          const shown = facts.find((f) => f.id === open);
          return (
            <div key={cat} className="fb-cat-row">
              <span className="fb-cat-name">{cat}</span>
              <span className="fb-cat-count">
                {found}/{facts.length}
              </span>
              <div className="fb-chips">
                {facts.map((f) => {
                  const state = f.found || f.volunteered ? "found" : f.red_flag ? "red" : "missed";
                  return (
                    <button
                      key={f.id}
                      type="button"
                      className={`fb-chip ${state}`}
                      aria-expanded={open === f.id}
                      onClick={() => setOpen((o) => (o === f.id ? null : f.id))}
                    >
                      {state === "found" ? "✓ " : state === "red" ? "! " : ""}
                      {f.label}
                    </button>
                  );
                })}
              </div>
              {shown && <FactDetail f={shown} name={name} />}
            </div>
          );
        })}
      </div>
      {r.negatives.length > 0 && (
        <p className="muted small">
          {name} did not have: {r.negatives.join(", ")}.
        </p>
      )}
    </>
  );
}

function CommunicationTab({ r }: { r: FeedbackReport }) {
  const c = r.communication;
  return (
    <>
      <ul className="fb-rows">
        {c.items.map((item) => (
          <li key={item.id} className="fb-row">
            <div className="fb-row-head">
              <b>{item.label}</b>
              <span className={`fb-pts${item.points === item.max ? " ok" : ""}`}>
                {item.points}/{item.max}
              </span>
            </div>
            <div className="muted small">{item.detail}</div>
            {item.examples.slice(0, 2).map((q, i) => (
              <div key={i} className="fb-quote">
                “{q}”
              </div>
            ))}
          </li>
        ))}
      </ul>
      <p className="muted small">
        {c.stats.questions} questions
        {c.stats.student_talk_share != null && ` · you spoke ${Math.round(c.stats.student_talk_share * 100)}% of the words`}
      </p>
    </>
  );
}

function TranscriptTab({ r }: { r: FeedbackReport }) {
  const labelOf = new Map(r.facts.map((f) => [f.id, f.label] as const));
  return (
    <div className="fb-transcript">
      {r.transcript.map((t, i) => (
        <div key={i}>
          {t.student && (
            <p className="line student">
              <b>You:</b> {t.student}
              {t.unlocked.map((id) => (
                <span key={id} className="fb-tag found">
                  {labelOf.get(id) ?? id}
                </span>
              ))}
            </p>
          )}
          {t.patient && (
            <p className="line patient">
              <b>Patient:</b> {t.patient}
            </p>
          )}
        </div>
      ))}
    </div>
  );
}

function Coach({ coach, error, loading }: { coach: CoachReport | null; error: string; loading: boolean }) {
  if (loading) return <p className="muted">The AI coach is reading your interview…</p>;
  if (error) return <p className="error">AI coach: {error}</p>;
  if (!coach) return null;
  if (!coach.enabled) return <p className="muted">{coach.reason}</p>;
  return (
    <>
      {coach.summary && <p>{coach.summary}</p>}
      <ul className="fb-rows">
        {coach.rubric.map((r) => (
          <li key={r.id} className="fb-row">
            <div className="fb-row-head">
              <b>{r.label}</b>
              <span className="fb-rating" title={`${r.rating} of 2`}>
                {[0, 1].map((i) => (
                  <span key={i} className={`dot${r.rating > i ? " on" : ""}`} />
                ))}
              </span>
            </div>
            {r.quote && <div className="fb-quote">“{r.quote}”</div>}
            {r.tip && <div className="muted small">{r.tip}</div>}
          </li>
        ))}
      </ul>
      {coach.diagnosis.length > 0 && (
        <>
          <h4>Its view on your diagnoses</h4>
          <ul className="fb-rows">
            {coach.diagnosis.map((d, i) => (
              <li key={i} className="fb-row">
                <div>
                  {d.guess} <span className={`fb-verdict ${d.verdict}`}>{VERDICT_LABEL[d.verdict]}</span>
                </div>
                <div className="muted small">{d.why}</div>
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="muted small">The AI coach ({coach.model}) gives a second opinion; it doesn't change your score.</p>
    </>
  );
}

const PIPELINES: Record<string, string> = { live: "Live call", turn: "Turn by turn" };
const sec = (ms: number | null) => (ms == null ? "–" : `${(ms / 1000).toFixed(1)} s`);
const usd = (v: number) => (v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(3)}`);

/** How long, how fast, how much (backend/app/metrics.py). */
function SessionLine({ s }: { s: SessionStats }) {
  const mins = s.duration_s == null ? "–" : `${Math.floor(s.duration_s / 60)}:${String(s.duration_s % 60).padStart(2, "0")}`;
  const ear = s.latency_ear_ms;
  const parts = [
    PIPELINES[s.pipeline] ?? (s.pipeline || "voice"),
    s.random ? "random patient" : "",
    `${mins} min`,
    `${s.replies} ${s.replies === 1 ? "reply" : "replies"}`,
    ear.n ? `reply ${sec(ear.p50)}` : "",
    usd(s.cost.usd),
  ].filter(Boolean);
  const title = [
    ear.n ? `reply time ${sec(ear.p50)} typical, ${sec(ear.p95)} slowest` : "",
    `replies ${usd(s.cost.replies_usd)}, transcription ${usd(s.cost.transcription_usd)}, AI coach ${usd(s.cost.coach_usd)} (${s.cost.source === "server" ? "booked by the server" : "measured in the browser"})`,
    s.model && `model ${s.model}`,
    s.transcribe_model && `transcription ${s.transcribe_model}`,
  ].filter(Boolean).join(" · ");
  return (
    <p className="fb-stats muted small" title={title}>
      {parts.join(" · ")}
    </p>
  );
}

export default function Feedback({ sessionId, accessCode, llmEnabled, onAgain }: Props) {
  const [guesses, setGuesses] = useState(["", "", ""]);
  const [report, setReport] = useState<FeedbackReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [coach, setCoach] = useState<CoachReport | null>(null);
  const [coachLoading, setCoachLoading] = useState(false);
  const [coachError, setCoachError] = useState("");
  const [tab, setTab] = useState<Tab>("history");
  const [allTips, setAllTips] = useState(false);

  // a new session starts over
  useEffect(() => {
    setGuesses(["", "", ""]);
    setReport(null);
    setError("");
    setCoach(null);
    setCoachError("");
    setTab("history");
    setAllTips(false);
  }, [sessionId]);

  async function submit(skip = false) {
    const dx = skip ? [] : guesses.map((g) => g.trim()).filter(Boolean);
    setLoading(true);
    setError("");
    try {
      const r = await getFeedback(sessionId, dx);
      setReport(r);
      if (llmEnabled && r.llm_available) {
        setCoachLoading(true);
        getCoach(sessionId, dx, accessCode)
          .then(setCoach)
          .catch((e) => setCoachError(String(e?.message ?? e)))
          .finally(() => setCoachLoading(false));
      }
    } catch (e) {
      setError(String((e as Error)?.message ?? e));
    } finally {
      setLoading(false);
    }
  }

  if (!report) {
    return (
      <section className="card feedback">
        <h2>What do you think it is?</h2>
        <p className="muted">List up to three diagnoses, most likely first. The first one counts most.</p>
        <form
          className="fb-dx-form"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          {guesses.map((g, i) => (
            <label key={i} className="fb-dx-row">
              <span className="fb-rank">{i + 1}</span>
              <input
                value={g}
                maxLength={200}
                autoFocus={i === 0}
                placeholder={i === 0 ? "Most likely diagnosis" : "Alternative (optional)"}
                onChange={(e) => setGuesses((xs) => xs.map((x, j) => (j === i ? e.target.value : x)))}
              />
            </label>
          ))}
          <div className="buttons">
            <button className="btn btn-primary" type="submit" disabled={loading || !guesses.some((g) => g.trim())}>
              {loading ? "Scoring…" : "Show my feedback"}
            </button>
            <button className="btn btn-ghost" type="button" disabled={loading} onClick={() => void submit(true)}>
              Skip the diagnosis
            </button>
            <button className="btn btn-ghost" type="button" disabled={loading} onClick={onAgain}>
              Back to start
            </button>
          </div>
        </form>
        {error && <p className="alert error">{error}</p>}
      </section>
    );
  }

  const r = report;
  const name = r.persona.name.split(" ")[0];
  const [plain, highlight] = verdict(r, name);
  const guessed = r.diagnosis.guesses;
  const dxSub =
    guessed.length === 0
      ? "no diagnosis given"
      : guessed.some((g) => g.verdict === "correct")
        ? "right diagnosis"
        : guessed.some((g) => g.verdict === "close")
          ? "close"
          : "not found";
  const tips = allTips ? r.improve : r.improve.slice(0, NEXT_SHOWN);
  const tabs: { id: Tab; label: string }[] = [
    { id: "history", label: `History ${r.history.found}/${r.history.total}` },
    { id: "communication", label: `Communication ${r.communication.points}/${r.communication.max}` },
    ...(llmEnabled && r.llm_available ? [{ id: "coach" as const, label: "AI coach" }] : []),
    ...(r.mood?.available ? [{ id: "mood" as const, label: `How ${name} felt` }] : []),
    { id: "transcript", label: "Transcript" },
  ];

  return (
    <section className="card feedback compact">
      {/* 1. the score and a one-sentence verdict */}
      <div className="fb-top">
        <ScoreRing total={r.score.total} max={r.score.max} />
        <div className="fb-top-main">
          <div className="fb-headline">
            <h1>
              {plain}
              {highlight && <span className="accent-text">{highlight}</span>}
            </h1>
            <p className="fb-dx">
              Diagnosis: <b>{r.diagnosis.correct}</b> ·{" "}
              {guessed.length === 0
                ? "you didn't give one"
                : guessed.map((g) => (
                    <span key={g.rank} className={`fb-guess ${g.verdict}`} title={g.points > 0 ? `+${g.points} points` : "0 points"}>
                      {g.rank}. {g.guess} · {VERDICT_LABEL[g.verdict]}
                    </span>
                  ))}
            </p>
          </div>
          <div className="fb-tiles">
            <ScoreTile
              label="History"
              points={r.score.history}
              max={r.history.max}
              sub={`${r.history.found} of ${r.history.total} facts · ${r.history.red_flags_found} of ${r.history.red_flags_total} red flags`}
            />
            <ScoreTile label="Diagnosis" points={r.score.diagnosis} max={r.diagnosis.max} sub={dxSub} />
            <ScoreTile
              label="Communication"
              points={r.score.communication}
              max={r.communication.max}
              sub={`${r.communication.stats.questions} ${r.communication.stats.questions === 1 ? "question" : "questions"}`}
            />
          </div>
        </div>
      </div>

      {/* 2. what to ask next time, what went well */}
      <div className="fb-summary">
        <div className="fb-panel">
          <div className="fb-panel-head">
            <h2>Ask next time</h2>
            <span className="fb-dot-legend">
              <span><i className="fb-dot red">●</i> critical</span>
              <span><i className="fb-dot missed">●</i> important</span>
              <span><i className="fb-dot tip">●</i> nice to have</span>
            </span>
          </div>
          {r.improve.length === 0 ? (
            <p className="muted small">Nothing important missed.</p>
          ) : (
            <ol className="fb-next">
              {tips.map((x, i) => (
                <li key={i}>
                  <span className="fb-next-text">
                    <span className={`fb-dot ${tipKind(x.text)}`} aria-hidden="true">
                      ●
                    </span>{" "}
                    {x.text}
                  </span>
                  {x.question && <span className="fb-try">Try: “{x.question}”</span>}
                </li>
              ))}
            </ol>
          )}
          {r.improve.length > NEXT_SHOWN && (
            <button type="button" className="fb-more" onClick={() => setAllTips((v) => !v)}>
              {allTips ? "Show fewer" : `+${r.improve.length - NEXT_SHOWN} more`}
            </button>
          )}
        </div>
        <div className="fb-panel">
          <h2>Went well</h2>
          {r.strengths.length === 0 ? (
            <p className="muted small">Nothing to highlight yet. An open first question is a good start.</p>
          ) : (
            <ul className="fb-good-list">
              {r.strengths.map((x, i) => (
                <li key={i}>
                  <span className="fb-check" aria-hidden="true">
                    ✓
                  </span>
                  {x}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {/* 3. the details, one tab at a time */}
      <div className="fb-details">
        <div className="fb-tabs" role="tablist" aria-label="Feedback details">
          {tabs.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              className={`fb-tab${tab === t.id ? " active" : ""}`}
              onClick={() => setTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </div>
        <div className="fb-tabpanel" role="tabpanel">
          {tab === "history" && <HistoryTab r={r} name={name} />}
          {tab === "communication" && <CommunicationTab r={r} />}
          {tab === "coach" && <Coach coach={coach} error={coachError} loading={coachLoading} />}
          {tab === "mood" && r.mood?.available && <MoodSection mood={r.mood} name={name} />}
          {tab === "mood" && r.nonverbal?.available && <NonverbalSection n={r.nonverbal} name={name} />}
          {tab === "transcript" && <TranscriptTab r={r} />}
        </div>
      </div>

      {/* 4. the session in one line, and the way back */}
      <div className="fb-foot">
        {r.stats ? <SessionLine s={r.stats} /> : <span />}
        <button type="button" className="btn btn-call" onClick={onAgain}>
          Practise again
        </button>
      </div>
    </section>
  );
}
