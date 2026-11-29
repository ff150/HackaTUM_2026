// The patient's face during the call: it follows his mood (brows, eyes, mouth), talks while he speaks
// and blinks now and then. A drawing, no photo or real person. Like a simulated patient's face, it
// shows the mood in the exam too; the numbers stay in the optional mood view.
import { useEffect, useState } from "react";
import { getMood, type MoodSnapshot } from "./api";
import { faceFor, hairFor, type FaceMood, type FaceStyles } from "./face";

const POLL_MS = 1000;
const SKIN = "#e8b996";
const SKIN_LINE = "#c98f68";
const BROWS = "#5b4a3e";
const LIPS = "#8a4b3c";
const CALM: FaceMood = { anxiety: 0, irritation: 0, opened: false };
const NEUTRAL: FaceStyles = { anxiety: "open", irritation: "guarded" };

type Props = { sessionId: string | null; speaking: boolean; name: string; age: number; sex?: "male" | "female" };

/** Name the look for screen readers: "Gary Holt looks worried". */
function lookWord(m: FaceMood): string {
  if (m.opened) return "serious and open";
  if (m.anxiety >= 2 && m.irritation >= 2) return "worried and annoyed";
  if (m.anxiety >= 2) return "worried";
  if (m.irritation >= 2) return "annoyed";
  return "calm";
}

export default function PatientFace({ sessionId, speaking, name, age, sex }: Props) {
  const [mood, setMood] = useState<MoodSnapshot | null>(null);

  useEffect(() => {
    if (!sessionId) return;
    let stopped = false;
    const poll = async () => {
      try {
        const m = await getMood(sessionId);
        if (!stopped) setMood(m);
      } catch {
        // A missed poll is fine; the face keeps its look until the next one.
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), POLL_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [sessionId]);

  const m: FaceMood = mood?.available ? { anxiety: mood.anxiety, irritation: mood.irritation, opened: mood.opened } : CALM;
  const styles = (mood?.available && mood.styles) || NEUTRAL;
  return <FaceDrawing mood={m} styles={styles} speaking={speaking} name={name} age={age} sex={sex} />;
}

type DrawingProps = { mood: FaceMood; styles: FaceStyles; speaking: boolean; name: string; age: number; sex?: "male" | "female" };

/** Draw the face for one mood; no polling, so it can be shown on its own. */
export function FaceDrawing({ mood: m, styles, speaking, name, age, sex }: DrawingProps) {
  const f = faceFor(m, styles);
  const hair = hairFor(age, name);
  const long = sex === "female";
  const eyeRy = 4 * f.eyeOpen;
  const pupilY = 58 + (f.lookDown ? 1.8 : 0);
  const mouth = `M ${60 - f.mouthWidth / 2} 84 Q 60 ${84 + f.mouthCurve} ${60 + f.mouthWidth / 2} 84`;

  return (
    <svg className={`patient-face${speaking ? " talking" : ""}`} viewBox="0 0 120 120" role="img" aria-label={`${name} looks ${lookWord(m)}`}>
      {long && <path d="M22 60 Q20 18 60 14 Q100 18 98 60 L100 104 Q60 112 20 104 Z" fill={hair} />}
      <path d="M30 120 Q32 100 60 98 Q88 100 90 120 Z" fill="#9fb7c4" />
      <rect x="52" y="88" width="16" height="14" rx="6" fill={SKIN} />
      <ellipse cx="27" cy="62" rx="5" ry="8" fill={SKIN} stroke={SKIN_LINE} strokeWidth="1" />
      <ellipse cx="93" cy="62" rx="5" ry="8" fill={SKIN} stroke={SKIN_LINE} strokeWidth="1" />
      <ellipse cx="60" cy="60" rx="33" ry="38" fill={SKIN} stroke={SKIN_LINE} strokeWidth="1" />
      {long ? (
        <path d="M27 52 Q30 20 60 20 Q90 20 93 52 Q78 30 58 34 Q40 36 27 52 Z" fill={hair} />
      ) : (
        <path d="M27 54 Q26 20 60 18 Q94 20 93 54 Q88 34 60 32 Q34 34 27 54 Z" fill={hair} />
      )}

      <g stroke={BROWS} strokeWidth="3" strokeLinecap="round">
        <line x1="40" y1={45 + f.browOuter} x2="54" y2={45 + f.browInner} />
        <line x1="66" y1={45 + f.browInner} x2="80" y2={45 + f.browOuter} />
      </g>

      <g className="face-eyes">
        <ellipse cx="47" cy="58" rx="6" ry={eyeRy} fill="#fff" />
        <ellipse cx="73" cy="58" rx="6" ry={eyeRy} fill="#fff" />
        <circle cx="47" cy={pupilY} r="2.6" fill="#2d2a28" />
        <circle cx="73" cy={pupilY} r="2.6" fill="#2d2a28" />
      </g>

      <path d="M60 61 Q55 72 61 73" fill="none" stroke={SKIN_LINE} strokeWidth="1.6" strokeLinecap="round" />
      <path d={mouth} fill="none" stroke={LIPS} strokeWidth="2.6" strokeLinecap="round" />
      <ellipse className="face-talk" cx="60" cy="85" rx={f.mouthWidth / 3} ry="3.2" fill="#6b2f28" />
      {f.sweat && <path d="M84 30 Q78 40 84 43 Q90 40 84 30 Z" fill="#8cc8ea" stroke="#5fa8d3" strokeWidth="0.8" />}
    </svg>
  );
}

/** Draw a patient not chosen yet: a silhouette with a question mark (random or exam patient). */
export function UnknownFace({ label }: { label: string }) {
  return (
    <svg className="patient-face unknown" viewBox="0 0 120 120" role="img" aria-label={label}>
      <path d="M30 120 Q32 98 60 96 Q88 98 90 120 Z" fill="currentColor" opacity="0.35" />
      <ellipse cx="60" cy="58" rx="27" ry="32" fill="currentColor" opacity="0.35" />
      <text x="60" y="70" textAnchor="middle" fontSize="34" fontWeight="600" fill="currentColor">
        ?
      </text>
    </svg>
  );
}
