// Optional camera: finds the student's face in the browser (MediaPipe Face Landmarker) and keeps the
// frames of each patient answer for bodyLanguage.ts. Video never leaves the browser; only the numbers
// of one answer go to the server. Loaded only when the camera is switched on.
import type { DrawingUtils, FaceLandmarker, FaceLandmarkerResult, NormalizedLandmark } from "@mediapipe/tasks-vision";
import { blendshape, calibrate, countNods, headOffset, isLooking, noseOffset, poseFromMatrix, summarize, type Calibration, type Frame, type NonverbalReport } from "./bodyLanguage";

// Same version as package.json: the wasm files must match the library.
const WASM_URL = "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@1.2.3/wasm";
const MODEL_URL =
  "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task";
const FRAME_MS = 125; // 8 frames a second: enough for a nod, light next to the call
const CALIBRATION_MS = 1500;
const MAX_WINDOW_FRAMES = 8 * 120; // two minutes of one answer
// Landmarks at the left and right edge of the face (MediaPipe face mesh): their distance is the face width.
const FACE_LEFT = 234;
const FACE_RIGHT = 454;
const NOSE_TIP = 1;
const ARROW_SCALE = 3; // the head-direction arrow, in face widths per face width the nose moved

/** What the tracking overlay shows under the picture, updated with every frame. */
export type LiveTracking = { turn: number; tilt: number; nods: number | null }; // nods: null outside an answer

type Drawing = { utils: typeof DrawingUtils; lines: (typeof FaceLandmarker.FACE_LANDMARKS_FACE_OVAL)[] };
export type CameraState = "starting" | "calibrating" | "looking" | "away" | "no-face";

/** Explain why the camera can't run, in words for the call screen. */
export class CameraUnavailable extends Error {}

export class BodyLanguageTracker {
  private calibration: Calibration | null = null;
  private calibrationFrames: Frame[] = [];
  private calibrationStart = 0;
  private window: Frame[] | null = null;
  private timer = 0;
  private lastTs = 0;
  private overlay: { canvas: HTMLCanvasElement; ctx: CanvasRenderingContext2D; utils: DrawingUtils; ok: string; away: string } | null = null;

  private constructor(
    private readonly stream: MediaStream,
    private readonly video: HTMLVideoElement,
    private readonly landmarker: FaceLandmarker,
    private readonly drawing: Drawing,
    private readonly onState: (state: CameraState) => void,
    private readonly onLive: (live: LiveTracking) => void,
  ) {}

  /** Ask for the camera, load the face model and start watching; throws CameraUnavailable.
   *  `cancelled`: the view went away while waiting (the permission prompt): give the camera back untouched. */
  static async start(
    video: HTMLVideoElement,
    onState: (state: CameraState) => void,
    onLive: (live: LiveTracking) => void = () => {},
    cancelled: () => boolean = () => false,
  ): Promise<BodyLanguageTracker> {
    onState("starting");
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new CameraUnavailable("Camera not available here: open the app as http://localhost:5173.");
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { width: 640, height: 480, facingMode: "user" }, audio: false });
    } catch (err) {
      const name = (err as Error)?.name;
      throw new CameraUnavailable(
        name === "NotAllowedError"
          ? "Camera blocked: allow it for this page. On the deployed site the server doesn't allow the camera; use localhost."
          : name === "NotFoundError"
            ? "No camera found."
            : `Camera failed: ${(err as Error)?.message ?? err}`,
      );
    }
    if (cancelled()) {
      stream.getTracks().forEach((t) => t.stop());
      throw new CameraUnavailable("cancelled");
    }
    try {
      video.srcObject = stream;
      video.muted = true;
      await video.play();
      const { DrawingUtils, FaceLandmarker, FilesetResolver } = await import("@mediapipe/tasks-vision");
      const files = await FilesetResolver.forVisionTasks(WASM_URL);
      const create = (delegate: "GPU" | "CPU") =>
        FaceLandmarker.createFromOptions(files, {
          baseOptions: { modelAssetPath: MODEL_URL, delegate },
          runningMode: "VIDEO",
          numFaces: 1,
          outputFaceBlendshapes: true,
          outputFacialTransformationMatrixes: true,
        });
      const landmarker = await create("GPU").catch(() => create("CPU")); // no usable GPU: slower, still fine
      const lines = [
        FaceLandmarker.FACE_LANDMARKS_FACE_OVAL,
        FaceLandmarker.FACE_LANDMARKS_LEFT_EYE,
        FaceLandmarker.FACE_LANDMARKS_RIGHT_EYE,
        FaceLandmarker.FACE_LANDMARKS_LEFT_IRIS,
        FaceLandmarker.FACE_LANDMARKS_RIGHT_IRIS,
      ];
      const tracker = new BodyLanguageTracker(stream, video, landmarker, { utils: DrawingUtils, lines }, onState, onLive);
      tracker.recalibrate();
      tracker.timer = window.setInterval(() => tracker.tick(), FRAME_MS);
      return tracker;
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop());
      const why = err instanceof Error ? err.message : "no connection to the model files"; // a failed script load is an Event
      throw new CameraUnavailable(`Face model could not load (${why}). The call works without it.`);
    }
  }

  /** Learn again how the student sits while looking at the screen (the next 1.5 s). */
  recalibrate() {
    this.calibration = null;
    this.calibrationFrames = [];
    this.calibrationStart = performance.now();
    this.onState("calibrating");
  }

  /** Draw what the camera tracks onto this canvas (over the self-view); null stops drawing. */
  setOverlay(canvas: HTMLCanvasElement | null) {
    this.overlay?.ctx.clearRect(0, 0, this.overlay.canvas.width, this.overlay.canvas.height);
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) {
      this.overlay = null;
      return;
    }
    const css = getComputedStyle(canvas); // the app's colours, light or dark
    const ok = css.getPropertyValue("--accent").trim() || "#0d8a85";
    const away = css.getPropertyValue("--warn").trim() || "#a45a06";
    this.overlay = { canvas, ctx, utils: new this.drawing.utils(ctx), ok, away };
  }

  /** Start collecting frames: the patient begins to speak. */
  beginAnswer() {
    this.window = [];
  }

  /** Stop collecting and sum up the answer; null when there is nothing to report. */
  endAnswer(): NonverbalReport | null {
    const frames = this.window;
    this.window = null;
    if (!frames || frames.length < 2 || !this.calibration) return null;
    return summarize(frames, this.calibration);
  }

  stop() {
    window.clearInterval(this.timer);
    this.window = null;
    this.setOverlay(null);
    this.landmarker.close();
    this.stream.getTracks().forEach((t) => t.stop());
    if (this.video.srcObject === this.stream) this.video.srcObject = null; // another start may own the view by now
  }

  private tick() {
    if (this.video.readyState < 2) return;
    const now = performance.now();
    const ts = Math.max(now, this.lastTs + 1); // the model needs rising timestamps
    this.lastTs = ts;
    let frame: Frame;
    let points: NormalizedLandmark[] | undefined;
    try {
      const result = this.landmarker.detectForVideo(this.video, ts);
      points = result.faceLandmarks?.[0];
      frame = this.read(result, now);
    } catch {
      return; // one bad frame (the camera is switching): skip it
    }
    const cal = this.calibration;
    if (!cal) {
      this.calibrationFrames.push(frame);
      this.draw(points, frame, null, true);
      if (now - this.calibrationStart >= CALIBRATION_MS) {
        this.calibration = calibrate(this.calibrationFrames);
        if (!this.calibration) this.recalibrate(); // no face yet: try again
      }
      return;
    }
    if (this.window && this.window.length < MAX_WINDOW_FRAMES) this.window.push(frame);
    const looking = isLooking(frame, cal);
    this.onState(!frame.face ? "no-face" : looking ? "looking" : "away");
    this.draw(points, frame, cal, looking);
    if (frame.face) this.onLive({ ...headOffset(frame, cal), nods: this.window ? countNods(this.window, cal) : null });
  }

  // Outline, eyes and irises in green (looking) or orange (away), and an arrow where the head points.
  private draw(points: NormalizedLandmark[] | undefined, frame: Frame, cal: Calibration | null, looking: boolean) {
    const o = this.overlay;
    if (!o) return;
    const { canvas, ctx, utils } = o;
    if (canvas.width !== this.video.videoWidth || canvas.height !== this.video.videoHeight) {
      canvas.width = this.video.videoWidth;
      canvas.height = this.video.videoHeight;
    }
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (!points) return;
    const color = looking ? o.ok : o.away;
    for (const line of this.drawing.lines) utils.drawConnectors(points, line, { color, lineWidth: 2 });
    const tip = points[NOSE_TIP];
    if (!tip || !frame.nose || !cal?.nose) return;
    const width = frame.size * canvas.width;
    const x = tip.x * canvas.width;
    const y = tip.y * canvas.height;
    const dx = (frame.nose.x - cal.nose.x) * ARROW_SCALE * width;
    const dy = (frame.nose.y - cal.nose.y) * ARROW_SCALE * width;
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(x + dx, y + dy);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(x + dx, y + dy, 5, 0, 2 * Math.PI);
    ctx.fill();
  }

  private read(result: FaceLandmarkerResult, t: number): Frame {
    const points = result.faceLandmarks?.[0];
    const matrix = result.facialTransformationMatrixes?.[0]?.data;
    if (!points || !matrix) return { t, face: false, yaw: 0, pitch: 0, eyesDown: 0, eyesSide: 0, size: 0 };
    const { yaw, pitch } = poseFromMatrix(matrix);
    const shapes = result.faceBlendshapes?.[0]?.categories ?? [];
    const score = (name: string) => blendshape(shapes, name);
    const eyesDown = (score("eyeLookDownLeft") + score("eyeLookDownRight")) / 2;
    // both eyes to the same side: one looks out, the other in
    const eyesSide = Math.max(
      (score("eyeLookOutLeft") + score("eyeLookInRight")) / 2,
      (score("eyeLookInLeft") + score("eyeLookOutRight")) / 2,
    );
    const a = points[FACE_LEFT];
    const b = points[FACE_RIGHT];
    const size = a && b ? Math.hypot(a.x - b.x, a.y - b.y) : 0;
    const tip = points[NOSE_TIP];
    const nose = a && b && tip ? noseOffset(tip, a, b) : undefined;
    return { t, face: true, yaw, pitch, eyesDown, eyesSide, size, nose };
  }
}
