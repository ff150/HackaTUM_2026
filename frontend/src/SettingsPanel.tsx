// Settings behind the gear in the top bar: practice or exam, the voice, and what the student sees during
// the call. Saved in this browser (App.tsx). Exam mode locks the help a real exam doesn't give.
import { useEffect, useRef, type ReactNode, type RefObject } from "react";
import type { Pipeline } from "./api";
import { CameraIcon, CloseIcon, FaceIcon, GaugeIcon, InfoIcon, TranscriptIcon } from "./icons";
import type { Training } from "./settings";

const VOICE_LABELS: Record<Pipeline, string> = { live: "Live call", turn: "Turn by turn" };
const VOICE_INFO: Record<Pipeline, string> = {
  live: "The reply streams while it is spoken. Fast, and you can interrupt.",
  turn: "The patient answers when you have finished. Works on any network.",
};
const TRAINING_INFO: Record<Training, string> = {
  practice: "Pick the case and the personality. Hints and your camera view are shown during the call.",
  exam: "Like the real exam: a random patient, no transcript, no mood meter, no camera view. You see everything in the feedback.",
};

type Option<T extends string> = { value: T; label: string };

/** Two or more buttons of which one is chosen, with one line about the chosen one. */
function Segmented<T extends string>({ label, options, value, onChange, info }: {
  label: string; options: Option<T>[]; value: T; onChange: (v: T) => void; info: string;
}) {
  return (
    <div className="settings-seg">
      <div className="seg" role="group" aria-label={label} style={{ gridTemplateColumns: `repeat(${options.length}, minmax(0, 1fr))` }}>
        {options.map((o) => (
          <button key={o.value} type="button" aria-pressed={o.value === value} onClick={() => onChange(o.value)}>
            {o.label}
          </button>
        ))}
      </div>
      <p className="seg-info">
        <InfoIcon size={16} />
        <span>{info}</span>
      </p>
    </div>
  );
}

/** One on/off setting with an icon; `locked` shows it off and unchangeable (exam mode). */
function Toggle({ icon, title, sub, on, onChange, locked = false }: {
  icon: ReactNode; title: string; sub: string; on: boolean; onChange: (on: boolean) => void; locked?: boolean;
}) {
  const shown = on && !locked;
  return (
    <div className="toggle-row">
      <span className="toggle-icon" aria-hidden="true">{icon}</span>
      <span className="toggle-text">
        <b>{title}</b>
        <span>{sub}</span>
      </span>
      {locked && <span className="toggle-lock">Off in exam</span>}
      <button type="button" role="switch" aria-checked={shown} aria-label={title} className="toggle" disabled={locked} onClick={() => onChange(!on)}>
        <span />
      </button>
    </div>
  );
}

type Props = {
  anchor: RefObject<HTMLButtonElement | null>; // the gear: a click on it closes the panel itself
  onClose: () => void;
  training: Training;
  onTraining: (t: Training) => void;
  pipelines: Pipeline[];
  pipeline: Pipeline;
  onPipeline: (p: Pipeline) => void;
  transcript: boolean;
  onTranscript: (on: boolean) => void;
  moodMeter: boolean;
  onMoodMeter: (on: boolean) => void;
  face: boolean;
  onFace: (on: boolean) => void;
  bodyLanguage: boolean;
  onBodyLanguage: (on: boolean) => void;
};

export default function SettingsPanel(p: Props) {
  const panel = useRef<HTMLElement>(null);
  const exam = p.training === "exam";
  const { anchor, onClose } = p;

  // Close on Escape or a click outside, like a menu; focus starts on the close button.
  useEffect(() => {
    panel.current?.querySelector<HTMLButtonElement>(".settings-close")?.focus();
    const onPointer = (e: PointerEvent) => {
      const target = e.target as Node;
      if (!panel.current?.contains(target) && !anchor.current?.contains(target)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
        anchor.current?.focus();
      }
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [anchor, onClose]);

  return (
    <aside ref={panel} className="settings-panel" aria-label="Settings">
      <div className="settings-head">
        <h2>Settings</h2>
        <button type="button" className="btn-icon settings-close" aria-label="Close settings" onClick={onClose}>
          <CloseIcon size={20} />
        </button>
      </div>

      <h3>Mode</h3>
      <div className="settings-box">
        <Segmented
          label="Practice or exam"
          options={[{ value: "practice", label: "Practice" }, { value: "exam", label: "Exam" }]}
          value={p.training}
          onChange={p.onTraining}
          info={TRAINING_INFO[p.training]}
        />
      </div>

      <h3>Conversation</h3>
      <div className="settings-box">
        {p.pipelines.length > 1 && (
          <Segmented
            label="Voice"
            options={p.pipelines.map((v) => ({ value: v, label: VOICE_LABELS[v] ?? v }))}
            value={p.pipeline}
            onChange={p.onPipeline}
            info={VOICE_INFO[p.pipeline] ?? ""}
          />
        )}
        <Toggle icon={<TranscriptIcon size={20} />} title="Show transcript" sub="Read along while you talk"
          on={p.transcript} onChange={p.onTranscript} locked={exam} />
      </div>

      <h3>Patient</h3>
      <div className="settings-box">
        <Toggle icon={<FaceIcon size={20} />} title="Show face" sub="See how the patient feels" on={p.face} onChange={p.onFace} />
        <Toggle icon={<GaugeIcon size={20} />} title="Show mood meter" sub="Exact levels, for teachers"
          on={p.moodMeter} onChange={p.onMoodMeter} locked={exam} />
      </div>

      <h3>You</h3>
      <div className="settings-box">
        <Toggle icon={<CameraIcon size={20} />} title="Track my body language" sub="Uses your camera; nothing is recorded"
          on={p.bodyLanguage} onChange={p.onBodyLanguage} />
      </div>
    </aside>
  );
}
