# Work plan

The project splits into 8 work packages (updated after the Crosscheck). Packages 1–5 run in parallel and only meet through the shared formats below. Tick tasks as you go; each task's tag says when it is due.

## Critical path

This chain decides whether we have a demo; everything else runs alongside it and can be cut.

1. API key (or a teammate's own key tonight)
2. Voice session with the case-1 prompt
3. Disclosure rules + negatives
4. Second persona for case 1
5. Transcript log
6. Feedback screen
7. Tagged demo build + backup video at M2

## Overview

| # | Package | Goal | Done when | Needs first |
| --- | --- | --- | --- | --- |
| 0 | Setup | Everyone runs the app and codes against the same formats | Repo runs locally, a key works, contracts written | – |
| 1 | Voice & web app | Talk to a patient in the browser, fast | Voice call works; latency and cost logged per turn | 0 |
| 2 | Patient engine | Case file + persona → a believable patient | Facts only when asked, no invented symptoms, stays in character | 0, case 1 from 3 |
| 3 | Cases & medical content | Medically correct, varied patients | 3 cases × 2 personas, mentor-checked | 0 |
| 4 | Evaluation & scoring | Prove authenticity with numbers | 100 text + 20 voice runs scored; scores checked against hand labels | 0, 2, 3 |
| 5 | Student feedback | Show what the student missed and how they asked | Feedback screen after every interview | 0, 3, fact matcher from 4 |
| 6 | Demo & pitch | A demo that cannot fail | Tagged build, 2 backup videos, rehearsed, submitted by 09:30 | 1–5 |
| 7 | Extras | Teacher creator, avatar, more | Only after M3, on a branch | 1–5 |

Packages 2 and 4 are the heaviest: split them across both technical people.

## Milestones

| Tag | When | Must be true |
| --- | --- | --- |
| M0 Hello patient | Tonight, by \~02:00 | Repo + contracts v1, case-1 draft, a first voice call with a hard-coded patient, usage logged |
| Sat AM | Sat 09:00–11:00 | Case-1 facts frozen (09:00), project registered (10:00), mentor check of case 1 (11:00), headsets |
| M1 One real patient | Sat 12:00 | Case 1 by voice; disclosure and negatives work; transcripts saved; latency from end of speech |
| M2 Variety + feedback | Sat 18:00 | Case 1 with 2 personas + case 2; feedback screen v1; 20 scored bot runs; demo build tagged; backup video #1 |
| M3 Measured | Sat 24:00 | Case 3; 100 text + 20 voice runs; scores checked against hand labels; dashboard; backup video #2; core frozen |
| Sun AM | Sun 09:30 | Rehearsed three times, submitted |

Submission deadline Sun 10:00; pitches start 10:15.

## Shared contracts (agree tonight)

| Contract | Written by | Read by | Contents |
| --- | --- | --- | --- |
| Case file (JSON) | 3 | 2, 4, 5 | Demographics, chief complaint, opening lines; facts (id, topic, truth, first answer, full answer, reveal rule, keywords, good question, red flag); negatives (symptoms the patient does not have); concerns and expectations; one sensitive fact unlocked by empathy; exam-request rule; per persona: traits, voice, speaking style, emotional arc, facts it may volunteer |
| Question bank (JSON) | 4 | 4, 5 | \~80 questions with paraphrases, each tagged by topic (smoking, medication, …), plus leading and false-premise questions |
| Transcript log (JSON lines) | 1 (live), 4 (bot runs) | 4, 5 | One line per turn: session, turn, speaker, text (patient text trimmed to what was played), end-of-speech and first-audio timestamps, tokens and cost, question ID (bot runs) |
| Metrics file (JSON) | 4 | 1 (dashboard), 6 | Per run: case, persona, latency p50 / p95, false barge-ins, leak rate, recall, invented symptoms, contradictions, jargon rate, agreement with hand labels |

## Not building

- Login, accounts, user management
- Cloud deployment (it runs on our laptops)
- Languages other than English
- More than 3 cases or every specialty
- Fine-tuned or self-hosted models
- Polished UI or a mobile app
- Avatar, creator or other extras before M3

## 0 · Setup (tonight)

- [ ] **M0** · Request the OpenAI key on Discord (team name, all members, one contact person)
- [ ] **M0** · If the key hasn't arrived: decide whether to prototype on a teammate's own key with a small spend limit
- [ ] **M0** · Repo folders: `frontend/`, `backend/`, `cases/`, `eval/`, `docs/`; README with run commands
- [ ] **M0** · API key only in the backend `.env`, never committed
- [ ] **M0** · Contracts as example files: `cases/example.json`, `eval/questions.json`, `logs/example.jsonl`, `eval/example_metrics.json`
- [ ] **Sat AM** · Register the project before 10:00
- [ ] **Sat AM** · Ask the mentors the open questions, including pitch length and format and what the submission needs
- [ ] **Sat AM** · Get two USB headsets

## 1 · Voice & web app

- [ ] **M0** · Voice session with the OpenAI Agents SDK (`@openai/agents/realtime`): backend mints a short-lived key, browser connects over WebRTC
- [ ] **M0** · Log tokens and cost per session from the first call
- [ ] **M1** · Latency from the real end of speech (browser mic detection) to the first patient audio; p50 / p95
- [ ] **M1** · Turn detection: semantic mode with low eagerness; test pauses, "hmm", thinking aloud; count false barge-ins
- [ ] **M1** · English pinned for the student transcription
- [ ] **M1** · Live transcript on screen; every turn sent to the backend log, patient text trimmed to what was actually played
- [ ] **M1** · Patient picker (case + persona); voice set when the session starts
- [ ] **M2** · Push-to-talk button and text-chat fallback
- [ ] **M2** · Echo test (laptop speakers vs. headset); WebRTC test on venue Wi-Fi and a phone hotspot
- [ ] **M2** · "End interview" opens the feedback screen
- [ ] **M3** · Metrics dashboard page that reads the metrics file

## 2 · Patient engine

- [ ] **M0** · First hard-coded patient prompt (the chest-tightness case from the Avelios slides)
- [ ] **M1** · Prompt builder: case file + persona → instructions; fixed seed for the demo and tests
- [ ] **M1** · Disclosure rules: first answer vs. full answer, only the facts this persona may volunteer, lay words only
- [ ] **M1** · Negatives + unknown-question rule: not in the case → "no" or "I don't know"; never agrees to a leading question
- [ ] **M1** · Character guard: never mentions AI, never gives medical advice, stays in persona when pushed
- [ ] **M1** · Exam and vitals requests ("Can I listen to your chest?"): patient agrees; the screen says this simulation covers history-taking only
- [ ] **M2** · Second persona: different voice, speaking style, concerns and emotional arc; emotion-shift rules written into the fixed instructions
- [ ] **M2** · Concerns and expectations come out naturally; the sensitive fact only after an empathic remark
- [ ] **M2** · Patient is confused by jargon ("Dyspnoea? What's that?")
- [ ] **M3** · Notes during the talk (memory, corrections) added as conversation items, never by changing the instructions
- [ ] **M3** · Tune prompts using the numbers from package 4

## 3 · Cases & medical content

- [ ] **M0** · Draft case 1 (chest tightness from the slides), based on a public OSCE chest-pain case
- [ ] **Sat AM** · Freeze case-1 facts, negatives, concerns and expectations by 09:00; mentor check by 11:00
- [ ] **M1** · Two contrasting personas for case 1 (e.g. downplays everything vs. anxious and chatty), each with its list of facts it may volunteer
- [ ] **M2** · Case 2 with two personas
- [ ] **M2** · Lay phrases checked against the CHV list ("heart attack", not "myocardial infarction")
- [ ] **M2** · Rule checks: medication fits the condition, ages and dates add up
- [ ] **M3** · Case 3: the case-1 patient returning for results (breaking bad news), or a third history case (team decides)
- [ ] **M3** · Mentor review of cases 2 and 3

## 4 · Evaluation & scoring

- [ ] **M1** · Question bank: \~80 questions with 2–3 paraphrases each, tagged by topic so one bank works for every case
- [ ] **M1** · Bot runner: same Realtime model and prompt as the demo, text input over WebSocket; writes the transcript log
- [ ] **M1** · Fact matcher: keywords first, sentence embeddings as backup (also used by package 5)
- [ ] **M2** · Stage-aware scoring: each reply checked against the answers allowed at that moment (first or full answer, volunteer list); numbers checked only after full disclosure
- [ ] **M2** · Invented symptoms: the patient agrees to something on the negatives list or not in the case
- [ ] **M2** · Five bot styles: thorough, sloppy, topic-jumper, adversarial, leading questions ("Any sweating?", "So the pain is sharp?")
- [ ] **M2** · Run 10 bot interviews and check the real cost before scaling up
- [ ] **M2** · Jargon rate (CHV list) and in-character checks
- [ ] **M3** · Label 50 patient turns by hand; report how well the automatic scores agree
- [ ] **M3** · 100 text runs + 15–20 voice runs with generated student audio (pauses, "hmm", topic change mid-sentence)
- [ ] **M3** · Drift test: same question at turn 5 and turn 35
- [ ] **M3** · Write the metrics file, including one before / after number from a prompt fix
- [ ] **Sun AM** · Blind listening test (listeners name persona and mood from audio only) and blind 1–5 realism ratings
- [ ] **Optional** · NLI model, medical entity recogniser, persona classifier, only if time is left

## 5 · Student feedback

- [ ] **M1** · Checklist of what a good history covers: complaint, present illness, past history, meds, allergies, family, social, other symptoms, the patient's concerns and expectations
- [ ] **M2** · Facts found vs. missed (uses the fact matcher from package 4); missed red flags first
- [ ] **M2** · Structured history view next to the true case
- [ ] **M2** · Communication: open vs. closed questions, jargon used, chain questions, talk-time share, empathy, concerns explored, closing summary
- [ ] **M2** · Encouraging tone: strengths first, then 2–3 "try next time" questions (students arrive nervous)
- [ ] **M2** · Feedback screen in the web app
- [ ] **M3** · Check the feedback on 5 real interviews by teammates

## 6 · Demo & pitch

- [ ] **M2** · Tag a demo build in git; record backup video #1
- [ ] **M2** · 90-second demo script: the same three questions to both personas, then the feedback screen, then one metric
- [ ] **M3** · Backup video #2; pitch outline: the problem → live talk → feedback → numbers
- [ ] **M3** · Judge mode: headset plus a printed card of questions judges can ask the patient
- [ ] **Sun AM** · Final check on venue Wi-Fi with the headset; text fallback ready
- [ ] **Sun AM** · Three timed rehearsals
- [ ] **Sun AM** · Submit by 09:30: repo, video, short description

## 7 · Extras (only after M3)

On a separate branch, never on the tagged demo build. In this order:

- [ ] Teacher patient creator: a form that writes the case file; "Test it" runs 5 bot interviews
- [ ] 3D avatar with TalkingHead + HeadAudio; patient emotion → facial expression
- [ ] Paste a doctor's note → case file (history extraction)
- [ ] LLM case generator for more variety
- [ ] ElevenLabs voice with emotion tags, if the main voice sounds flat
- [ ] GPT-Live-1.1 comparison, only if Realtime turn-taking is poor
