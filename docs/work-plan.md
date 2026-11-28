# Work plan

Updated Sat Nov 28, 01:30, after merging the architecture review (disclosure controller, `server_vad`, LLM judge with κ) with the crosscheck. Updated again ~03:00: M0 and M1 code is in the repo and tested offline (backend + frontend tests, fake OpenAI server); nothing has run against the live API yet. Items marked _needs a live test_ are built but not yet heard. The project splits into 8 work packages; packages 1–5 run in parallel and only meet through the shared formats below. Tick tasks as you go; each task's tag says when it is due.

## Critical path

This chain decides whether we have a demo; everything else runs alongside it and can be cut.

1. API key (or a teammate's own key tonight)
2. Voice call in the browser with a hard-coded case-1 patient
3. Controller on the server's sideband (browser relay as fallback): transcript → controller → private note with the unlocked fact + `response.create` ([m1-controller.md](m1-controller.md))
4. Vague / full tiers + negatives rule working for case 1
5. Second persona for case 1
6. Controller log + transcripts saved
7. Feedback screen from the log
8. Tagged demo build + backup video at M2

## Overview

| #   | Package                 | Goal                                                     | Done when                                                                                       | Needs first           |
| --- | ----------------------- | -------------------------------------------------------- | ----------------------------------------------------------------------------------------------- | --------------------- |
| 0   | Setup                   | Everyone runs the app and codes against the same formats | Repo runs locally, a key works, contracts written                                               | –                     |
| 1   | Voice & web app         | Talk to a patient in the browser, fast                   | Voice call works; latency at the ear and cost logged per turn; per-turn relay to the controller | 0                     |
| 2   | Patient engine          | Case file + persona → a believable patient               | Disclosure controller gates facts, no invented symptoms, ledger keeps minute 15 consistent      | 0, case 1 from 3      |
| 3   | Cases & medical content | Medically correct, varied patients                       | 3 cases × 2 HEXACO personas, mentor-checked                                                     | 0                     |
| 4   | Evaluation & scoring    | Prove authenticity with numbers                          | 100 text + 20 voice runs scored; LLM judge agreement (κ) with 50 hand-labelled turns            | 0, 2, 3               |
| 5   | Student feedback        | Show what the student missed and how they asked          | Feedback screen after every interview                                                           | 0, 2 (controller log) |
| 6   | Demo & pitch            | A demo that cannot fail                                  | Tagged build, 2 backup videos, rehearsed, submitted by 09:30                                    | 1–5                   |
| 7   | Extras                  | Teacher creator, avatar, more                            | Only after M3, on a branch                                                                      | 1–5                   |

## Milestones

| Tag                   | When               | Must be true                                                                                                                                                                  |
| --------------------- | ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| M0 Hello patient      | Tonight, by ~03:00 | Repo + contracts v1; a hard-coded patient answers by voice in the browser; `server_vad` 0.8; latency at the ear and usage logged                                              |
| Sat AM                | Sat 09:00–11:00    | 09:00 case-1 facts frozen; 10:00 project registered; 10:00–10:30 gating spike (controller latency → option B or C); 11:00 mentor check of case 1; headsets                    |
| M1 One real patient   | Sat 12:00          | Case 1 by voice with facts gated by the controller; negatives rule; controller log + transcripts saved                                                                        |
| M2 Variety + feedback | Sat 18:00          | Case 1 with 2 personas + case 2; emotion state; ledger + extractor; feedback screen v1 from the log; 20 scored bot runs; staging URL live; demo build tagged; backup video #1 |
| M3 Measured           | Sat 24:00          | Case 3; 100 text + 20 voice bot runs; LLM judge + 50 labelled turns with κ; dashboard; backup video #2; core frozen                                                           |
| Extras                | Sun 00:00–06:00    | Avatar or creator only if M3 is done, on a branch; overnight eval run                                                                                                         |
| Sun AM                | Sun 06:00–09:30    | 5–10 human interviews, blind listening test, three timed rehearsals, submitted by 09:30                                                                                       |

Submission deadline Sun 10:00; pitches start 10:15. Sleep in shifts so someone always has a working demo.

## Shared contracts (agree tonight)

Written down as files: [cases/README.md](../cases/README.md) + `cases/chest_pain_driver.json` (case file, validated by `backend/app/cases.py`), [eval/questions.json](../eval/questions.json) (question bank), [logs/example.jsonl](../logs/example.jsonl) + the log table in [m0-plan.md](m0-plan.md) (transcript + controller log), [eval/example_metrics.json](../eval/example_metrics.json) (metrics). The controller runs inside the backend (sideband), or behind `POST /api/session/{id}/events` (relay), instead of a separate controller API; unlocked facts reach the model as private notes, not as re-sent instructions (keeps the prompt cache).

| Contract                                 | Written by             | Read by          | Contents                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ---------------------------------------- | ---------------------- | ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Case file (JSON)                         | 3                      | 2, 4, 5          | Demographics, chief complaint, opening lines; facts (id, category, truth, `vague`, `full`, `variants` downplayed / denied, `triggers`, `good_question`, red flag); negatives; concerns and expectations; one sensitive fact unlocked by empathy; exam rule; per persona: HEXACO levels, humour, CEFR level, conversational style, voice, pace, interruption policy, emotional arc, volunteered facts, 6–8 example patient lines |
| Controller API (JSON)                    | 2                      | 1, 4             | Request: session, question text, timestamps. Response: instructions = persona + vague answers + unlocked facts + emotion line + ledger. Log entry: which question unlocked which fact                                                                                                                                                                                                                                           |
| Question bank (JSON)                     | 4                      | 4, 5             | ~80 questions with paraphrases, each tagged with the facts it should unlock, plus leading and false-premise questions                                                                                                                                                                                                                                                                                                           |
| Transcript + controller log (JSON lines) | 1 (live), 4 (bot runs) | 4, 5             | One line per turn: session, turn, speaker, text (patient text trimmed to what was played), unlocked facts, end-of-speech and first-audio-at-ear timestamps, tokens and cost, question ID (bot runs)                                                                                                                                                                                                                             |
| Metrics file (JSON)                      | 4                      | 1 (dashboard), 6 | Per run: case, persona, latency p50 / p95 at the ear, false barge-ins, leaks, recall, invented symptoms, contradictions, jargon rate, style distance to PriMock57, judge κ                                                                                                                                                                                                                                                      |

## Not building

- Login, accounts, user management
- Languages other than English
- More than 3 cases or every specialty
- Fine-tuned or self-hosted models
- Polished UI or a mobile app
- Avatar, creator or other extras before M3

## 0 · Setup (tonight)

- [x] **M0** · Request the OpenAI key on Discord (team name, all members, one contact person)
- [ ] **M0** · If the key hasn't arrived: decide whether to prototype on a teammate's own key with a small spend limit
- [x] **M0** · Repo folders: `frontend/`, `backend/`, `cases/`, `eval/`, `docs/`; README with run commands (`deploy/` comes with the server deploy at M1)
- [x] **M0** · API key only in the backend `.env`, never committed (`.gitignore`; checked that the built frontend holds no key)
- [x] **M0** · Contracts as example files: `cases/chest_pain_driver.json` + `cases/README.md`, `eval/questions.json`, `logs/example.jsonl`, `eval/example_metrics.json`
- [x] **Sat AM** · Register the project before 10:00
- [ ] **Sat AM** · Ask the mentors the open questions, including pitch length and format and what the submission needs
- [ ] **Sat AM** · Get two USB headsets
- [ ] **M1** · Server deploy copied from MontessoriSP: `deploy/` (bootstrap, deploy.sh, restricted deploy key, systemd, nginx), GitHub Actions workflow, secrets
- [ ] **M2** · Staging URL live over HTTPS; usable as a demo backup from any laptop

## 1 · Voice & web app

- [ ] **M0** · Backend creates the call (unified interface, `POST /v1/realtime/calls`, no browser key); browser connects over WebRTC (`gpt-realtime-2.1-mini`) · _built, needs a live test_
- [ ] **M0** · `server_vad` with threshold 0.8; log tokens and cost per session from the first call · _built, needs a live test_
- [ ] **M0** · Latency at the ear: local mic level "student stopped speaking" → first patient audio audible; p50 / p95 · _built, needs a live test_
- [ ] **M1** · Controller: `create_response: false`; on each finished question the controller unlocks facts and sends notes + `response.create` over the sideband (relay as fallback, watchdog against silence) · _built, needs a live test_
- [x] **M1** · English pinned for the student transcription (`TRANSCRIBE_LANGUAGE=en`)
- [x] **M1** · Barge-in: automatic over WebRTC (the server truncates unplayed audio); cancelled replies are logged per turn
- [x] **M1** · Live transcript on screen in conversation order; every turn written to the log (browser `turn` + server `controller` records)
- [x] **M1** · Patient picker (case + persona + mode); voice set when the session starts
- [ ] **M2** · Push-to-talk button and text-chat fallback
- [ ] **M2** · Echo test (laptop speakers vs. headset); WebRTC test on venue Wi-Fi and a phone hotspot
- [ ] **M2** · "End interview" opens the feedback screen · *built (diagnosis form, then the report; see [feedback.md](feedback.md))*
- [ ] **M2** · Bot runner: same Realtime model and controller, text input; plus voice runs replaying generated student audio (pauses, "hmm", topic change mid-sentence) in real time
- [ ] **M3** · Metrics dashboard page that reads the metrics file

## 2 · Patient engine

- [x] **M0** · First patient prompt (the chest-tightness case from the Avelios slides), built from the case file rather than hard-coded
- [ ] **M1** · Disclosure controller: instructions always hold persona, opening line and every fact's vague answer; triggers, on-topic words and topic-aware follow-ups unlock the full answer (or the persona's variant); unlocked facts stay unlocked; deterministic (no randomness to seed) · _built and tested against the question bank, needs a live test_
- [ ] **Sat AM** · Gating spike (10:00–10:30): measure the controller's added latency from the venue (both modes in the picker; `stt_ms` in the controller log); ≤ 400 ms → option B, otherwise option C (tool-gated `recall(topic)`) · steps in [m1-controller.md](m1-controller.md)
- [x] **M1** · Rules in the instructions: never invent a number; negatives and anything not in the case → "no" or "I don't know"; never agree to a leading question; never mention AI or give medical advice
- [ ] **M1** · Speak-like-a-patient pack in the fixed instructions: CEFR level, conversational style, 1–3 short sentences, fillers and hesitation are in; the 6–8 example lines are placeholders until H1 picks real PriMock57 lines
- [x] **M1** · Exam requests ("Can I listen to your chest?"): patient agrees; the screen says this simulation covers history-taking only
- [ ] **M2** · Second persona: HEXACO variants (downplayed / denied), voice, pace, interruption policy, concerns
- [ ] **M2** · Emotion state updated by the controller each turn (e.g. anxiety rises on "heart") and written as a delivery line into `response.create`
- [ ] **M2** · Revealed-facts ledger re-sent every turn; ledger extractor (small text model, off the hot path) adds invented non-medical details
- [ ] **M2** · Concerns and expectations come out naturally; the sensitive fact only after an empathic remark; confusion at student jargon
- [ ] **M2** · Embedding fallback for triggers (MiniLM via fastembed / ONNX) only if keywords miss paraphrases in the hand-label check
- [ ] **M3** · Background monitor as a safety net; tune prompts using the numbers from package 4

### If we stay on the OpenAI Realtime call: pacing and naturalness

First live test (Sat): controller / sideband, 3 turns, latency p50 2,106 ms, transcript wait p50 562 ms, 1 cancelled reply. Works, but feels a bit unnatural, and students need room to think. Speed is not the only goal: a patient who waits through a pause feels more real than one who jumps in.

**Give the student time to think**

- [ ] **M2** · Measure first: 20+ turns in controller mode and 20+ in prompt mode (local), then `python -m app.report`; note false cut-offs per session
- [ ] **M2** · Try longer end-of-turn silence: `VAD_SILENCE_MS` 500 → 700 → 900; pick the value with the fewest cut-offs of hesitant speech (H2 test script: pauses mid-question, "um…", thinking aloud) at acceptable latency
- [ ] **M2** · Controller waits for unfinished questions: if the transcript ends in a filler or connector ("um", "and", "so", "the"), or is a fragment, hold the reply for up to ~1.5 s and merge it with what the student says next
- [ ] **M2** · Push-to-talk as an option for nervous students (no end-of-turn guessing at all), already listed in package 1
- [ ] **M2** · Optimistic reply: the model answers at end of turn (`create_response: true`); the controller cancels and re-issues only when the transcript unlocks a new fact before any audio was heard; turns that unlock nothing get prompt-mode latency. Spec + fake-server tests for the cancel / re-create race first

**Make it sound like a person (prompt experiments)**

- [ ] **M2** · Experiment loop: record 3 sessions, list the lines that sound off, change one thing in the prompt, re-run the same H2 script, blind-compare old vs new; keep a short changelog of what helped
- [ ] **M2** · Candidates to test: fewer words per reply; no assistant habits ("Sure!", "Great question", repeating the question back, offering help); fillers and hesitations at the start of replies; reacting before answering ("Oh. Well…"); pauses before sensitive answers; answering slightly off when the question is vague
- [ ] **M2** · Voice and pace per persona: audition 2–3 voices (`cedar`, `ash`, `marin`, …) with the same lines; add a pace line to the persona (slow downplayer, fast anxious patient)
- [ ] **M2** · Real patient lines from PriMock57 as style examples (with package 3); check they don't make replies longer
- [ ] **M2** · Interruption policy in the prompt: when cut off, stop and answer the new question without restarting the old answer
- [ ] **M3** · Full `gpt-realtime-2.1` vs mini on the same script: switch for the demo only if it clearly sounds better (budget rules in research.md)

## 3 · Cases & medical content

- [x] **M0** · Draft case 1 (chest tightness from the slides): facts with vague / full tiers, topics, triggers, good questions, red flags, negatives (`cases/chest_pain_driver.json`)
- [ ] **Sat AM** · Freeze case-1 facts, negatives, concerns and expectations by 09:00; mentor check by 11:00
- [ ] **M1** · Two contrasting HEXACO personas for case 1 (downplayer: low Honesty + low Emotionality; anxious: high Emotionality + high Honesty) with variants and volunteered facts · _the anxious persona is a dev draft so the picker has two; H1 rewrites it_
- [ ] **M1** · Pick 6–8 real patient lines per persona from the PriMock57 transcripts (fillers, vague timing, hedges)
- [ ] **M2** · Case 2 with two personas
- [ ] **M2** · Cases 4–7 drafted from NHS.uk (extract in `data/sources/nhs_extract.md`), 3 personas each: pneumonia (`cough_and_fever`: stoic / chatty / brave face), atrial fibrillation (`fluttering_heart`: engineer / minimiser / frightened), migraine with aura (`recurring_headaches`: organised / anxious / vague; hidden red flag = combined pill), panic disorder (`panic_episodes`: embarrassed / jokey / convinced it's his heart). Plus a 3rd persona for PE (`dismissive`) and GERD (`worrier`). Question scripts in `eval/questions.json` · *needs `pytest`, a live listen and a mentor check*
- [ ] **M2** · Lay phrases checked against the CHV list ("heart attack", not "myocardial infarction")
- [ ] **M2** · Rule checks: medication fits the condition, ages and dates add up
- [ ] **M3** · Case 3: the case-1 patient returning for results (breaking bad news), or a third history case (team decides)
- [ ] **M3** · Mentor review of cases 2 and 3

## 4 · Evaluation & scoring

- [ ] **M1** · Question bank: ~80 questions with 2–3 paraphrases, each tagged with the facts it should unlock · _v1 has 83 questions in 9 scripts (`eval/questions.json`), no paraphrase groups yet; `pytest` checks every tag against the controller, so extend it there_
- [ ] **M2** · Exact checks from the controller log: leaks (0 by construction, still measured), recall, numbers vs. the case
- [ ] **M2** · Invented symptoms: the patient agrees to something on the negatives list (leading-question bot style)
- [ ] **M2** · Five scripted bot styles: thorough, sloppy, topic-jumper, adversarial, leading questions; plus an LLM student with 3 styles (sloppy, jargon-heavy, interrupting)
- [ ] **M2** · Run 10 bot interviews and check the real cost before scaling up
- [ ] **M2** · Jargon rate (CHV list) and in-character checks
- [ ] **M2** · "Sounds like a patient" distance: words per turn, filler rate, jargon rate and readability vs. PriMock57 patient turns
- [ ] **M3** · LLM judge (different small model, temperature 0): `contradicts_fact_id`, `invented_medical_detail`, `out_of_character`, `jargon`; persona variants count as allowed answers
- [ ] **M3** · Label 50 patient turns by hand, 10 with planted errors; report judge–human κ and the local checks' hit rate
- [ ] **M3** · 100 text runs + 15–20 voice runs; drift test (same question at turn 5 and turn 35)
- [ ] **M3** · Write the metrics file, including one before / after number from a prompt fix
- [ ] **Sun AM** · 5–10 real interviews by mentors or other teams; blind listening test (persona and mood from audio only); blind 1–5 realism ratings
- [ ] **Optional** · NLI model, scispaCy, MedJEx, persona classifier, only if time is left (laptops)

## 5 · Student feedback

- [ ] **M1** · Checklist of what a good history covers: complaint, present illness, past history, meds, allergies, family, social, other symptoms, the patient's concerns and expectations; align with the mentors' checklist, else Calgary-Cambridge / MIRS
- [ ] **M2** · Facts found vs. missed and the structured history form, straight from the controller log; missed red flags first · *built ([feedback.md](feedback.md)), needs a live test*
- [ ] **M2** · Rules: open vs. closed questions, chain questions, jargon used, talk-time share · *built, needs a live test*
- [ ] **M2** · LLM rubric for empathy, signposting, concerns explored and the closing summary, each point with a quote · *built as a separate AI-coach panel, `FEEDBACK_LLM=0` switches it off; needs a live test*
- [ ] **M2** · Encouraging tone: strengths first, then 2–3 "try next time" questions from the missed facts (students arrive nervous) · *built*
- [ ] **M2** · Feedback screen in the web app · *built: diagnosis form → score /100 (history 40, diagnosis 40, communication 20) → answer key → AI coach*
- [ ] **M2** · Student's ranked diagnosis (top 3, free text) scored against `diagnosis_accepts` / `diagnosis_close` in each case · *built; mentors check the lists*
- [ ] **M2** · Run `pytest` and `npm test` / `npm run build` on the feedback branch (written without a local run)
- [ ] **M3** · Check the feedback on 5 real interviews by teammates

## 6 · Demo & pitch

- [ ] **M2** · Tag a demo build in git; record backup video #1
- [ ] **M2** · 90-second demo script: the same three questions to both personas, then the feedback screen, then one metric
- [ ] **M3** · Backup video #2; pitch outline: the problem → live talk → feedback → numbers (leaks 0 by construction, judge κ, latency at the ear)
- [ ] **M3** · Judge mode: headset plus a printed card of questions judges can ask the patient
- [ ] **Sun AM** · Final check on venue Wi-Fi with the headset; text fallback ready
- [ ] **Sun AM** · Three timed rehearsals
- [ ] **Sun AM** · Submit by 09:30: repo, video, short description

## 7 · Extras (only after M3)

On a separate branch, never on the tagged demo build. In this order:

- [ ] Teacher patient creator: a form that writes the case file; "Test it" runs 5 bot interviews
- [ ] 3D avatar with TalkingHead + HeadAudio; mood from the same emotion state as the voice
- [ ] Paste a doctor's note → case file (history extraction)
- [ ] LLM case generator for more variety
- [ ] Offline fallback: canned answers + pre-generated audio for the question bank, if Wi-Fi or the key fails
- [ ] ElevenLabs voice with emotion tags, if the main voice sounds flat
- [ ] GPT-Live-1.1 comparison, only if Realtime turn-taking is poor
