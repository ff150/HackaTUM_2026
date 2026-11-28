// Optional mood view during the call (teacher, jury or testing). Off by default: in an exam the
// student should only hear how the patient feels, and sees it in the feedback afterwards.

import { useEffect, useState } from "react";
import { getMood, type MoodSnapshot } from "./api";
import { describeSignals, levelWord } from "./mood";

const POLL_MS = 1000;

function Bar({ label, level, max, baseline }: { label: string; level: number; max: number; baseline: number }) {
  return (
    <div className="mood-row">
      <span className="mood-label">{label}</span>
      <span className="mood-bar" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={level}>
        {Array.from({ length: max }, (_, i) => (
          <span key={i} className={`mood-seg${i < level ? " on" : ""}${i === baseline - 1 ? " base" : ""}`} />
        ))}
      </span>
      <span className="muted small">
        {level}/{max} · {levelWord(level)}
      </span>
    </div>
  );
}

export default function MoodMeter({ sessionId, onHide }: { sessionId: string; onHide: () => void }) {
  const [mood, setMood] = useState<MoodSnapshot | null>(null);

  useEffect(() => {
    let stopped = false;
    const poll = async () => {
      try {
        const m = await getMood(sessionId);
        if (!stopped) setMood(m);
      } catch {
        // A missed poll is fine; the next one catches up.
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), POLL_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [sessionId]);

  return (
    <section className="card mood">
      <div className="card-head">
        <h2>Patient mood</h2>
        <button type="button" className="btn btn-ghost btn-small" onClick={onHide}>
          Hide
        </button>
      </div>
      {!mood && <p className="empty">Loading…</p>}
      {mood && !mood.available && <p className="empty">The mood needs Controller mode.</p>}
      {mood && mood.available && (
        <>
          <Bar label="Anxiety" level={mood.anxiety} max={mood.max} baseline={mood.baseline.anxiety} />
          <Bar label="Irritation" level={mood.irritation} max={mood.max} baseline={mood.baseline.irritation} />
          {mood.opened && <p className="mood-opened">Opened up: speaks more slowly and honestly now</p>}
          {mood.expression && mood.expression.length > 0 && (
            <p className="muted small">This patient {mood.expression.join(" and ")}.</p>
          )}
          <p className="muted small">
            {mood.turn > 0 ? `Question ${mood.turn}: ` : ""}
            {describeSignals(mood.signals)}
          </p>
        </>
      )}
    </section>
  );
}
