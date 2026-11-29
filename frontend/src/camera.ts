// Optional camera: finds the student's face in the browser (MediaPipe Face Landmarker) and keeps the
// frames of each patient answer for bodyLanguage.ts. Video never leaves the browser; only the numbers
// of one answer go to the server. Loaded only when the camera is switched on.
import type { FaceLandmarker, FaceLandmarkerResult } from "@mediapipe/tasks-vision";
import { blendshape, calibrate, isLooking, poseFromMatrix, summarize, type Calibration, type Frame, type NonverbalReport } from "./bodyLanguage";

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

  private constructor(
    private readonly stream: MediaStream,
    private readonly video: HTMLVideoElement,
    private readonly landmarker: FaceLandmarker,
    private readonly onState: (state: CameraState) => void,
  ) {}

  /** Ask for the camera, load the face model and start watching; throws CameraUnavailable. */
  static async start(video: HTMLVideoElement, onState: (state: CameraState) => void): Promise<BodyLanguageTracker> {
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
    try {
      video.srcObject = stream;
      video.muted = true;
      await video.play();
      const { FaceLandmarker, FilesetResolver } = await import("@mediapipe/tasks-vision");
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
      const tracker = new BodyLanguageTracker(stream, video, landmarker, onState);
      tracker.recalibrate();
      tracker.timer = window.setInterval(() => tracker.tick(), FRAME_MS);
      return tracker;
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop());
      throw new CameraUnavailable(`Face model could not load (${(err as Error)?.message ?? err}). The call works without it.`);
    }
  }

  /** Learn again how the student sits while looking at the screen (the next 1.5 s). */
  recalibrate() {
    this.calibration = null;
    this.calibrationFrames = [];
    this.calibrationStart = performance.now();
    this.onState("calibrating");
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
    this.landmarker.close();
    this.stream.getTracks().forEach((t) => t.stop());
    this.video.srcObject = null;
  }

  private tick() {
    if (this.video.readyState < 2) return;
    const now = performance.now();
    const ts = Math.max(now, this.lastTs + 1); // the model needs rising timestamps
    this.lastTs = ts;
    let frame: Frame;
    try {
      frame = this.read(this.landmarker.detectForVideo(this.video, ts), now);
    } catch {
      return; // one bad frame (the camera is switching): skip it
    }
    if (!this.calibration) {
      this.calibrationFrames.push(frame);
      if (now - this.calibrationStart >= CALIBRATION_MS) {
        this.calibration = calibrate(this.calibrationFrames);
        if (!this.calibration) this.recalibrate(); // no face yet: try again
      }
      return;
    }
    if (this.window && this.window.length < MAX_WINDOW_FRAMES) this.window.push(frame);
    this.onState(!frame.face ? "no-face" : isLooking(frame, this.calibration) ? "looking" : "away");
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
    return { t, face: true, yaw, pitch, eyesDown, eyesSide, size };
  }
}
