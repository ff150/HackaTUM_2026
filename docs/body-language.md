# Body language (optional camera)

The patient notices how the student listens. With the camera on, VIP watches eye contact, nods and turning away while the patient speaks

> [!NOTE]
> Off by default. Switch it on in the setup: **Body language (camera)**. The call works the same without it

## What it does

- **While the patient speaks**, the browser checks about 8 times a second:
  - is the student looking at the screen?
  - is the head turned clearly to the side?
  - did the student nod?
  - is the student leaning in?
- **After each answer** the browser sends only these numbers to `POST /api/session/{id}/nonverbal`. No video, no pictures
- **The patient reacts** with the next question (`backend/app/mood.py`):
  - `looked_away`: under 40 % eye contact while the patient talked about something that matters to him. A worrier gets more worried, a downplayer gets put off
  - `turned_away`: head turned away for 2 s or more, at any time
  - `nodded`: nodding during an answer that matters calms the patient a little
- **Feedback** shows it in the tab "How … felt": eye contact, nods, turning away, and the answers with the least eye contact

Taking notes is normal. That's why looking away only counts when the answer matters: after an alarming question, a sensitive topic, when the patient opens up, or when he is worried (or a worrier by nature)

## Why

- **Berliner Global Rating Scale**: one of its four items is non-verbal expression. Until now VIP only heard the student
- **Calgary-Cambridge**: attentive listening, eye contact and nodding

## How it works

- **[MediaPipe Face Landmarker](https://developers.google.com/mediapipe/solutions/vision/face_landmarker/web_js)** (`@mediapipe/tasks-vision`, Apache 2.0) finds the face in the browser
  - head turn and tilt from the facial transformation matrix
  - eyes down or to the side from the face blendshapes
  - leaning in from the face width in the picture
- **Calibration**: the first 1.5 s learn how the student sits while looking at the screen. Everything is compared with that, so the camera's position doesn't matter. Button **Recalibrate** in the call
- **Where**: the card floats at the right edge during the call, so the student sees the self-view without scrolling
- **Tracking overlay**: next to the plain self-view (**You**), a second view (**Tracking**) shows what the camera follows: face outline, eyes and irises (green: looking, orange: away), an arrow where the head points, and a live line `head 12° turned · 4° tilted · nods 2` (nods count while the patient speaks). **Hide tracking** leaves only the plain view. The markings don't change the measurement
- **Code**: `frontend/src/bodyLanguage.ts` (rules, tested), `frontend/src/camera.ts` (camera and model), `frontend/src/CameraView.tsx` (the card in the call)
- The model loads only when the camera is on

> [!IMPORTANT]
> **Localhost only.** The deployed site doesn't allow it:
> - `deploy/nginx/avelios-headers.conf` sets `camera=()`
> - the Content-Security-Policy blocks WebAssembly and loading the model from the CDN
>
> On the deployed site the card says the camera isn't available, and the call goes on without it

## What it doesn't do

- **No emotion recognition.** It never judges the student's feelings or facial expressions (EU AI Act Art. 5(1)(f) bans emotion recognition in education)
- No recording, no upload of video or pictures

## Tuning

All limits are first guesses:
- `LIMITS` in `frontend/src/bodyLanguage.ts`
- `LOOKED_AWAY_BELOW`, `TURNED_AWAY_SECONDS` and others in `backend/app/mood.py`

Try them with a few real interviews in different light
