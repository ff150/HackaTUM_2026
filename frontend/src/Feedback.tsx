// Feedback after the interview (docs/feedback.md):
// 1. the student names up to 3 diagnoses, most likely first
// 2. the rule-based report (instant): score /100, strengths, diagnosis, what was missed, the
//    answer key, communication, the transcript with the facts each question unlocked
// 3. the AI coach panel (optional, separate call, never changes the score)
import { useEffect, useState, type CSSProperties } from "react";
import { getCoach, getFeedback, type CoachReport, type FeedbackFact, type FeedbackMood, type FeedbackReport, type SessionStats, type Verdict } from "./api";
import { criterionLabel, describeChange, describeSignals } from "./mood";

type Props = {
  sessionId: string;
  accessCode: string;
  llmEnabled: boolean;
};

const VERDICT_LABEL: Record<Verdict, string> = { correct: "correct", close: "close", wrong: "not it" };

/** Show how the patient felt and which questions moved the mood; not scored, the student only heard it during the call. */
function MoodSection({ mood, name }: { mood: Extract<FeedbackMood, { available: true }>; name: string }) {
  const criteria = Object.entries(mood.by_criterion);
  return (
    <>
      <h3>How {name} felt</h3>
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
        <ul className="fb-list">
          {mood.changes.map((c) => (
            <li key={c.turn}>
              <b>Question {c.turn}:</b> {describeChange(c.before, c.after)}{" "}
              <span className="muted">· {describeSignals(c.signals)}</span>
              {c.question && <div className="fb-quote">“{c.question}”</div>}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function Bar({ label, points, max }: { label: string; points: number; max: number }) {
  const pct = max ? Math.round((points / max) * 100) : 0;
  return (
    <div className="fb-bar">
      <div className="fb-bar-head">
        <span>{label}</span>
        <b>
          {points} / {max}
        </b>
      </div>
      <div className="meter">
        <div className="meter-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function FactRow({ f, name }: { f: FeedbackFact; name: string }) {
  return (
    <li className={`fb-fact ${f.found ? "found" : "missed"}`}>
      <div>
        <span className="fb-mark">{f.found ? "✓" : "✗"}</span> <b>{f.label}</b>
        {f.red_flag && <span className="fb-tag red">red flag</span>}
        {f.volunteered && <span className="fb-tag">{name} told you unprompted</span>}
      </div>
      <div className="fb-fact-body">
        <div>
          <span className="muted">The truth:</span> {f.truth}
        </div>
        <div>
          <span className="muted">{name} would have said:</span> “{f.answer}”{" "}
          <span className="muted">(to a vague question: “{f.vague}”)</span>
        </div>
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
    </li>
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
      <ul className="fb-list">
        {coach.rubric.map((r) => (
          <li key={r.id}>
            <b>{r.label}</b>{" "}
            <span className="fb-rating" title={`${r.rating} of 2`}>
              {[0, 1].map((i) => (
                <span key={i} className={`dot${r.rating > i ? " on" : ""}`} />
              ))}
            </span>
            {r.quote && <div className="fb-quote">“{r.quote}”</div>}
            {r.tip && <div className="muted">{r.tip}</div>}
          </li>
        ))}
      </ul>
      {coach.diagnosis.length > 0 && (
        <>
          <h4>Its view on your diagnoses</h4>
          <ul className="fb-list">
            {coach.diagnosis.map((d, i) => (
              <li key={i}>
                {d.guess}: <span className={`fb-verdict ${d.verdict}`}>{VERDICT_LABEL[d.verdict]}</span>{" "}
                <span className="muted">{d.why}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      <p className="muted">The AI coach ({coach.model}) gives a second opinion; it doesn't change your score.</p>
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
    ear.n ? `reply time ${sec(ear.p50)} typical, ${sec(ear.p95)} slowest` : "",
    `cost ${usd(s.cost.usd)}${s.replies ? ` (${usd(s.cost.usd / s.replies)} per reply)` : ""}`,
  ].filter(Boolean);
  const title = [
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

export default function Feedback({ sessionId, accessCode, llmEnabled }: Props) {
  const [guesses, setGuesses] = useState(["", "", ""]);
  const [report, setReport] = useState<FeedbackReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [coach, setCoach] = useState<CoachReport | null>(null);
  const [coachLoading, setCoachLoading] = useState(false);
  const [coachError, setCoachError] = useState("");

  // a new session starts over
  useEffect(() => {
    setGuesses(["", "", ""]);
    setReport(null);
    setError("");
    setCoach(null);
    setCoachError("");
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
          </div>
        </form>
        {error && <p className="alert error">{error}</p>}
      </section>
    );
  }

  const r = report;
  const byCategory = new Map<string, FeedbackFact[]>();
  for (const f of r.facts) byCategory.set(f.category_label, [...(byCategory.get(f.category_label) ?? []), f]);
  const labelOf = new Map(r.facts.map((f) => [f.id, f.label] as const));

  const pct = r.score.max ? Math.round((r.score.total / r.score.max) * 100) : 0;

  return (
    <section className="card feedback">
      <div className="fb-hero">
        <div className="score-ring" style={{ "--pct": pct } as CSSProperties} role="img" aria-label={`Score ${r.score.total} of ${r.score.max}`}>
          <span>
            <b>{r.score.total}</b>
            <small>/ {r.score.max}</small>
          </span>
        </div>
        <div className="fb-hero-text">
          <h2>Your feedback</h2>
          <div className="fb-bars">
            <Bar label="History" points={r.score.history} max={r.history.max} />
            <Bar label="Diagnosis" points={r.score.diagnosis} max={r.diagnosis.max} />
            <Bar label="Communication" points={r.score.communication} max={r.communication.max} />
          </div>
        </div>
      </div>
      {r.stats && <SessionLine s={r.stats} />}
      {r.facts_source === "replayed" && (
        <p className="muted small">This session ran without the controller, so the facts found are estimated from your questions.</p>
      )}

      <div className="fb-good">
        <h3>What went well</h3>
        <ul className="fb-list good">
          {r.strengths.map((s, i) => (
            <li key={i}>{s}</li>
          ))}
        </ul>
      </div>

      <h3>Diagnosis</h3>
      <p>
        The answer: <b>{r.diagnosis.correct}</b>
      </p>
      {r.diagnosis.guesses.length === 0 ? (
        <p className="muted">You didn't give a diagnosis.</p>
      ) : (
        <ol className="fb-list">
          {r.diagnosis.guesses.map((g) => (
            <li key={g.rank}>
              {g.guess} <span className={`fb-verdict ${g.verdict}`}>{VERDICT_LABEL[g.verdict]}</span>{" "}
              <span className="muted">{g.points > 0 ? `+${g.points} points` : "0 points"}</span>
            </li>
          ))}
        </ol>
      )}

      {r.improve.length > 0 && (
        <>
          <h3>Try next time</h3>
          <ul className="fb-list">
            {r.improve.map((x, i) => (
              <li key={i}>
                {x.text}
                {x.question && <div className="fb-quote">Try: “{x.question}”</div>}
              </li>
            ))}
          </ul>
        </>
      )}

      <h3>
        History: {r.history.found} of {r.history.total} facts, {r.history.red_flags_found} of {r.history.red_flags_total} red flags
      </h3>
      <ul className="fb-cats">
        {r.categories.map((c) => (
          <li key={c.id} className={c.found === c.total ? "ok" : undefined}>
            {c.label}: {c.found}/{c.total}
          </li>
        ))}
      </ul>
      <details open>
        <summary>What the patient knew (answer key)</summary>
        {[...byCategory.entries()].map(([cat, facts]) => (
          <div key={cat}>
            <h4>{cat}</h4>
            <ul className="fb-facts">
              {facts.map((f) => (
                <FactRow key={f.id} f={f} name={r.persona.name.split(" ")[0]} />
              ))}
            </ul>
          </div>
        ))}
        {r.negatives.length > 0 && (
          <p>
            <span className="muted">{r.persona.name.split(" ")[0]} did not have:</span> {r.negatives.join(", ")}.
          </p>
        )}
      </details>

      <h3>
        Communication: {r.communication.points} / {r.communication.max}
      </h3>
      <ul className="fb-list">
        {r.communication.items.map((c) => (
          <li key={c.id}>
            <b>{c.label}</b> {c.points}/{c.max} <span className="muted">· {c.detail}</span>
            {c.examples.map((q, i) => (
              <div key={i} className="fb-quote">
                “{q}”
              </div>
            ))}
          </li>
        ))}
      </ul>
      <p className="muted">
        {r.communication.stats.questions} questions
        {r.communication.stats.student_talk_share != null &&
          ` · you spoke ${Math.round(r.communication.stats.student_talk_share * 100)}% of the words`}
      </p>

      {r.mood?.available && <MoodSection mood={r.mood} name={r.persona.name.split(" ")[0]} />}

      {llmEnabled && r.llm_available && (
        <>
          <h3>AI coach</h3>
          <Coach coach={coach} error={coachError} loading={coachLoading} />
        </>
      )}

      <details>
        <summary>Transcript with what each question unlocked</summary>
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
      </details>
    </section>
  );
}
