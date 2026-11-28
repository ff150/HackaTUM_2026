// Microphone and headphone check – works without an OpenAI key. Uses the same voice threshold
// as the latency meter in a real session (LatencyLogic), so "voice detected" here means the
// latency measurement will see the end of your speech there.
import { useEffect, useRef, useState } from "react";
import { LatencyLogic } from "./latency";
import { echoVerdict, fmtDb, levelFraction, type EchoResult } from "./micLevel";

export const MIC_CONSTRAINTS = { echoCancellation: true, noiseSuppression: true, autoGainControl: true };

type Running = {
  stream: MediaStream;
  ctx: AudioContext;
  analyser: AnalyserNode;
  logic: LatencyLogic;
  timer: number;
  started: number;
  toneUntil: number;
  toneMax: number;
};

function rmsOf(analyser: AnalyserNode, buf: Float32Array): number {
  analyser.getFloatTimeDomainData(buf);
  let sum = 0;
  for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
  return Math.sqrt(sum / buf.length);
}

export default function MicCheck(props: { deviceId: string; onDeviceChange: (id: string) => void; disabled: boolean }) {
  const run = useRef<Running | null>(null);
  const [active, setActive] = useState(false);
  const [error, setError] = useState("");
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [track, setTrack] = useState<{ label: string; settings: MediaTrackSettings } | null>(null);
  const [rms, setRms] = useState(0);
  const [peak, setPeak] = useState(0);
  const [threshold, setThreshold] = useState<number | null>(null);
  const [calibrated, setCalibrated] = useState(false);
  const [voice, setVoice] = useState(false);
  const [echo, setEcho] = useState<EchoResult | null>(null);

  useEffect(() => () => stop(), []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (props.disabled) stop(); // a session is starting: it needs the microphone
  }, [props.disabled]); // eslint-disable-line react-hooks/exhaustive-deps

  async function listDevices() {
    try {
      const all = await navigator.mediaDevices.enumerateDevices();
      setDevices(all.filter((d) => d.kind === "audioinput"));
    } catch {
      /* labels need permission; the list stays empty */
    }
  }

  async function start(deviceId = props.deviceId) {
    stop();
    setError("");
    setEcho(null);
    try {
      const audio: MediaTrackConstraints = { ...MIC_CONSTRAINTS };
      if (deviceId) audio.deviceId = { exact: deviceId };
      const stream = await navigator.mediaDevices.getUserMedia({ audio });
      const ctx = new AudioContext();
      await ctx.resume();
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 1024;
      ctx.createMediaStreamSource(stream).connect(analyser);
      const buf = new Float32Array(1024);
      const t = stream.getAudioTracks()[0];
      setTrack({ label: t?.label || "default microphone", settings: t?.getSettings() ?? {} });
      const started = performance.now();
      const logic = new LatencyLogic({ startedAt: started, silenceMs: 500 });
      let voicedTicks = 0;
      let peakHold = 0;
      const r: Running = { stream, ctx, analyser, logic, started, toneUntil: 0, toneMax: 0, timer: 0 };
      r.timer = window.setInterval(() => {
        const now = performance.now();
        const level = rmsOf(analyser, buf);
        logic.tick(now, level, 0);
        voicedTicks = level > logic.micThreshold ? voicedTicks + 1 : 0;
        peakHold = Math.max(level, peakHold * 0.97);
        if (now < r.toneUntil) r.toneMax = Math.max(r.toneMax, level);
        setRms(level);
        setPeak(peakHold);
        setVoice(voicedTicks >= 3);
        if (now - started >= 1000) {
          setCalibrated(true);
          setThreshold(logic.micThreshold);
        }
      }, 30);
      run.current = r;
      setActive(true);
      setCalibrated(false);
      setThreshold(null);
      await listDevices(); // labels are only available once permission is granted
    } catch (err) {
      const name = (err as Error)?.name;
      setError(
        name === "NotAllowedError"
          ? "Microphone blocked: click the icon in the address bar and allow the microphone for localhost."
          : name === "NotFoundError" || name === "OverconstrainedError"
            ? "No such microphone: plug the headset in, or pick another one below."
            : String((err as Error)?.message ?? err),
      );
      setActive(false);
    }
  }

  function stop() {
    const r = run.current;
    if (!r) return;
    run.current = null;
    clearInterval(r.timer);
    r.stream.getTracks().forEach((t) => t.stop());
    void r.ctx.close();
    setActive(false);
    setVoice(false);
    setRms(0);
    setPeak(0);
  }

  function playTestSound() {
    const r = run.current;
    if (!r) return;
    const { ctx } = r;
    const t0 = ctx.currentTime + 0.05;
    // three short beeps, like a patient's voice would come out of your headphones
    [0, 0.25, 0.5].forEach((offset, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = [523, 659, 784][i];
      gain.gain.setValueAtTime(0, t0 + offset);
      gain.gain.linearRampToValueAtTime(0.25, t0 + offset + 0.02);
      gain.gain.linearRampToValueAtTime(0, t0 + offset + 0.18);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t0 + offset);
      osc.stop(t0 + offset + 0.2);
    });
    r.toneMax = 0;
    r.toneUntil = performance.now() + 900;
    setEcho(null);
    window.setTimeout(() => {
      if (run.current === r) setEcho(echoVerdict(r.toneMax, r.logic.micThreshold));
    }, 1000);
  }

  const s = track?.settings;
  return (
    <section className="miccheck">
      <div className="miccheck-head">
        <b>Microphone check</b>
        <span className="muted">works without an API key</span>
      </div>
      <div className="miccheck-controls">
        {!active ? (
          <button onClick={() => void start()} disabled={props.disabled}>
            Test microphone
          </button>
        ) : (
          <>
            <button onClick={stop}>Stop test</button>
            <button onClick={playTestSound} disabled={!calibrated}>
              Play test sound
            </button>
          </>
        )}
        {devices.length > 0 && (
          <label>
            Microphone
            <select
              value={props.deviceId}
              disabled={props.disabled}
              onChange={(e) => {
                props.onDeviceChange(e.target.value);
                if (active) void start(e.target.value);
              }}
            >
              <option value="">System default</option>
              {devices.map((d) => (
                <option key={d.deviceId} value={d.deviceId}>
                  {d.label || `Microphone ${d.deviceId.slice(0, 6)}`}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {error && <p className="error">{error}</p>}
      {active && (
        <>
          <div className="meter" aria-label="microphone level">
            <div className="meter-fill" style={{ width: `${levelFraction(rms) * 100}%` }} />
            {threshold !== null && <div className="meter-threshold" style={{ left: `${levelFraction(threshold) * 100}%` }} title="voice threshold" />}
            <div className="meter-peak" style={{ left: `${levelFraction(peak) * 100}%` }} />
          </div>
          <ul className="miccheck-facts">
            <li>
              <span className={`dot ${voice ? "on" : ""}`} /> {calibrated ? (voice ? "voice detected" : "quiet") : "measuring the room – stay quiet for a second…"}
            </li>
            <li>
              Level {fmtDb(rms)} · noise floor threshold {fmtDb(threshold)}
            </li>
            <li>
              {track?.label}
              {s?.sampleRate ? ` · ${s.sampleRate / 1000} kHz` : ""}
              {s ? ` · echo cancellation ${s.echoCancellation ? "on" : "off"}, noise suppression ${s.noiseSuppression ? "on" : "off"}` : ""}
            </li>
            {echo === "heard" && (
              <li className="error">Your microphone picked up the test sound. The patient would hear himself: use headphones or turn the volume down.</li>
            )}
            {echo === "not-heard" && <li className="ok">Test sound not picked up by the microphone: good, no echo.</li>}
          </ul>
          <p className="hint">
            Talk normally: the bar should jump past the line and "voice detected" light up. In silence it should stay below the line;
            if it lights up while you're quiet, the room is too loud for the laptop mic: use a headset.
          </p>
        </>
      )}
    </section>
  );
}
