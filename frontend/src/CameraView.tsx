// Optional camera during the call: a small self-view, whether the student looks at the screen, and what
// the last patient answer looked like. Off by default; the call works the same without it.
import { useEffect, useRef, useState } from "react";
import { postNonverbal } from "./api";
import type { NonverbalReport } from "./bodyLanguage";
import { BodyLanguageTracker, CameraUnavailable, type CameraState, type LiveTracking } from "./camera";
import { describeNonverbal } from "./mood";

const MIN_REPORT_SECONDS = 1; // a cut-off "Well..." says nothing

const STATE_LABELS: Record<CameraState, string> = {
  starting: "Starting the camera…",
  calibrating: "Look at the screen for a moment…",
  looking: "Looking at the patient",
  away: "Looking away",
  "no-face": "No face in the picture",
};

// selfView false (exam mode): the camera still measures, but the card stays out of sight and gives no hints.
// sessionId null: a camera check before the call (nothing is sent); inline: in the page, not floating.
type Props = { sessionId: string | null; patientSpeaking: boolean; onOff: () => void; selfView?: boolean; inline?: boolean };

export default function CameraView({ sessionId, patientSpeaking, onOff, selfView = true, inline = false }: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const trackedRef = useRef<HTMLVideoElement>(null); // the second view: same stream, with the markings
  const tracker = useRef<BodyLanguageTracker | null>(null);
  const [ready, setReady] = useState(false);
  const [showTracking, setShowTracking] = useState(true); // the markings show what the camera follows
  const [live, setLive] = useState<LiveTracking | null>(null);
  const [state, setState] = useState<CameraState>("starting");
  const [error, setError] = useState("");
  const [last, setLast] = useState<NonverbalReport | null>(null);

  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    let stopped = false;
    BodyLanguageTracker.start(
      video,
      (s) => !stopped && setState(s),
      (l) => !stopped && setLive(l),
      () => stopped,
    )
      .then((t) => {
        if (stopped) t.stop();
        else {
          tracker.current = t;
          setReady(true);
        }
      })
      .catch((err) => {
        if (!stopped) setError(err instanceof CameraUnavailable ? err.message : String(err)); // after a stop: nothing to show
      });
    return () => {
      stopped = true;
      tracker.current?.stop();
      tracker.current = null;
    };
  }, []);

  useEffect(() => {
    const t = tracker.current;
    const tracked = trackedRef.current;
    if (!ready || !t) return;
    if (showTracking && tracked) {
      tracked.srcObject = videoRef.current?.srcObject ?? null;
      void tracked.play().catch(() => {
        // a view that doesn't play only leaves the markings without a picture
      });
    }
    t.setOverlay(showTracking ? canvasRef.current : null);
  }, [ready, showTracking]);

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
    if (!sessionId) return; // a camera check: nothing to report
    postNonverbal(sessionId, report).catch(() => {
      // A lost report only means one answer without body language.
    });
  }, [patientSpeaking, sessionId]);

  return (
    <section className={`card camera${showTracking && !error ? " two" : ""}${selfView ? "" : " offscreen"}${inline ? " inline" : ""}`} aria-hidden={!selfView || undefined}>
      <div className="card-head">
        <h2>Body language</h2>
        <span className="card-head-side">
          {!error && (
            <>
              <button type="button" className="btn btn-ghost btn-small" onClick={() => setShowTracking((on) => !on)}>
                {showTracking ? "Hide tracking" : "Show tracking"}
              </button>
              <button type="button" className="btn btn-ghost btn-small" onClick={() => tracker.current?.recalibrate()}>
                Recalibrate
              </button>
            </>
          )}
          <button type="button" className="btn btn-ghost btn-small" onClick={onOff}>
            Turn off
          </button>
        </span>
      </div>
      <div className="camera-body">
        <div className="camera-views" hidden={!!error}>
          <figure className="camera-view">
            <div className="camera-frame">
              <video ref={videoRef} className="camera-video" playsInline muted />
            </div>
            {showTracking && <figcaption>You</figcaption>}
          </figure>
          {showTracking && (
            <figure className="camera-view">
              <div className="camera-frame">
                <video ref={trackedRef} className="camera-video" playsInline muted />
                <canvas ref={canvasRef} className="camera-overlay" />
              </div>
              <figcaption>Tracking</figcaption>
            </figure>
          )}
        </div>
        <div>
          {error ? (
            <p className="muted">{error}</p>
          ) : (
            <p className={`camera-state ${state}`}>
              <span className="camera-dot" />
              {STATE_LABELS[state]}
            </p>
          )}
          {showTracking && live && state !== "calibrating" && (
            <p className="muted small camera-live">
              head {live.turn}° turned · {live.tilt}° tilted
              {live.nods !== null && ` · nods ${live.nods}`}
            </p>
          )}
          {last && <p className="muted small">Last answer: {describeNonverbal(last)}</p>}
          <p className="muted small camera-note">The video stays in this browser; only these numbers go to the server.</p>
        </div>
      </div>
    </section>
  );
}
