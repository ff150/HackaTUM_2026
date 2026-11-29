// Optional camera during the call: a small self-view, whether the student looks at the screen, and what
// the last patient answer looked like. Off by default; the call works the same without it.
import { useEffect, useRef, useState } from "react";
import { postNonverbal } from "./api";
import type { NonverbalReport } from "./bodyLanguage";
import { BodyLanguageTracker, CameraUnavailable, type CameraState } from "./camera";
import { describeNonverbal } from "./mood";

const MIN_REPORT_SECONDS = 1; // a cut-off "Well..." says nothing

const STATE_LABELS: Record<CameraState, string> = {
  starting: "Starting the camera…",
  calibrating: "Look at the screen for a moment…",
  looking: "Looking at the patient",
  away: "Looking away",
  "no-face": "No face in the picture",
};

type Props = { sessionId: string; patientSpeaking: boolean; onOff: () => void };

export default function CameraView({ sessionId, patientSpeaking, onOff }: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const tracker = useRef<BodyLanguageTracker | null>(null);
  const [state, setState] = useState<CameraState>("starting");
  const [error, setError] = useState("");
  const [last, setLast] = useState<NonverbalReport | null>(null);

  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    let stopped = false;
    BodyLanguageTracker.start(video, (s) => !stopped && setState(s))
      .then((t) => {
        if (stopped) t.stop();
        else tracker.current = t;
      })
      .catch((err) => {
        if (!stopped) setError(err instanceof CameraUnavailable ? err.message : String(err));
      });
    return () => {
      stopped = true;
      tracker.current?.stop();
      tracker.current = null;
    };
  }, []);

  // One report per patient answer: from when he starts speaking until he stops (or is cut off).
  useEffect(() => {
    const t = tracker.current;
    if (!t) return;
    if (patientSpeaking) {
      t.beginAnswer();
      return;
    }
    const report = t.endAnswer();
    if (!report || report.seconds < MIN_REPORT_SECONDS) return;
    setLast(report);
    postNonverbal(sessionId, report).catch(() => {
      // A lost report only means one answer without body language.
    });
  }, [patientSpeaking, sessionId]);

  return (
    <section className="card camera">
      <div className="card-head">
        <h2>Body language</h2>
        <span className="card-head-side">
          {!error && (
            <button type="button" className="btn btn-ghost btn-small" onClick={() => tracker.current?.recalibrate()}>
              Recalibrate
            </button>
          )}
          <button type="button" className="btn btn-ghost btn-small" onClick={onOff}>
            Turn off
          </button>
        </span>
      </div>
      <div className="camera-body">
        <video ref={videoRef} className="camera-video" playsInline muted hidden={!!error} />
        <div>
          {error ? (
            <p className="muted">{error}</p>
          ) : (
            <p className={`camera-state ${state}`}>
              <span className="camera-dot" />
              {STATE_LABELS[state]}
            </p>
          )}
          {last && <p className="muted small">Last answer: {describeNonverbal(last)}</p>}
          <p className="muted small camera-note">The video stays in this browser; only these numbers go to the server.</p>
        </div>
      </div>
    </section>
  );
}
