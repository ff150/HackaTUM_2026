# VIP – Virtual Patient: Plan & Research

*Exported from the team plan doc, Nov 27, 2026.*

## TL;DR

Everything you asked about can be done by Sunday 10:00 if we build one thing well: a browser voice patient driven by a strict case file, plus a test harness that proves it stays authentic.

- **What we build:** a web app where a student talks to a virtual patient by voice, then gets feedback on what they missed.
- **Voice:** OpenAI Realtime API (speech-to-speech over WebRTC). It handles interruptions and tone of voice; we target under 1 s reply time and show the measured number live. The $30 key is enough if we develop on the mini voice model (estimate about $19 plus a $10 reserve for Sunday).
- **Patient engine:** every patient = a structured case file (facts, negatives, concerns and expectations, "reveal only when asked" triggers, lay phrasing) × a persona card (personality, emotion, talkativeness). A seed recombines them so practice never feels stale; it is fixed for the demo and tests.
- **Authenticity as numbers (our edge):** a scripted student bot runs 100 text and 20 voice interviews; local checks (keyword and embedding matching, a negatives list, a jargon list), validated against hand-labelled turns, score leaks, invented symptoms, contradictions and jargon. No LLM grades the LLM. Authenticity becomes a dashboard, not one lucky demo run.
- **Feedback for the student:** facts found vs. missed, red flags missed, and communication tips, all checked against the same case file.
- **Extras, in this order:** teacher patient creator, then a 3D avatar (TalkingHead, open source) only if the core is solid by Saturday midnight.

Tasks split into work packages: [Work plan](work-plan.md)

Review against the brief, with the fixes applied: [Crosscheck](crosscheck.md)

## What Avelios wants

Avelios judges only on how real the conversation feels, so every hour goes into the patient, not into UI or business slides.

| Judging criterion | What they mean | How we prove it on stage |
| --- | --- | --- |
| Naturalness | Fast responses, patient stays in character | Live latency counter per turn (p50 / p95 ms) |
| Medical consistency | No invented or contradictory facts | Automated test: N simulated interviews, 0 contradictions vs. the case file |
| Personality | Two patients with the same disease feel different | Same case, two personas, played side by side |
| A demo that works | Someone talks to the patient, live or recorded | Live at our table + backup video + text fallback |

**Must have:** believable medical backstory; English in and out; distinct personality with emotion in the voice; flowing conversation that reveals facts only when asked; a working demo.

**Nice to have (their words):** structured history extraction, feedback for the student, a teacher tool to create patients, an avatar.

**Not needed:** login, polished UI, every speciality, business plan.

**The five hard parts they flagged:** latency, selective disclosure, consistency at minute 15, turn-taking (interruptions, pauses), and evaluation beyond one lucky demo run.

## Voice recognition and latency

A reply in under 1 second is realistic. The biggest delay is deciding when the student has finished talking, not recognising the words.

| Approach | How it works | Reply gap | Fit for us |
| --- | --- | --- | --- |
| Speech-to-speech: OpenAI Realtime (`gpt-realtime-2.1`; `-mini` for development) | One model hears audio and speaks back; the browser connects over WebRTC through the OpenAI Agents SDK | OpenAI publishes no millisecond figure, so we measure it ourselves | **Primary.** Least code, built-in interruption handling, tone control, 128K context for long talks |
| Cascaded: speech-to-text → LLM → text-to-speech | Streaming STT → GPT text → ElevenLabs or OpenAI TTS, glued with Pipecat or LiveKit Agents | Twilio's baseline: 1,115 ms target, 1,400 ms upper limit (STT 350 + LLM 375 + TTS 100 ms + network) | **Backup**, if we need finer emotion control or Realtime costs too much |
| [GPT-Live-1.1](https://developers.openai.com/api/docs/models/gpt-live-1.1) (full-duplex) | Listens and speaks at the same time, no separate turn detector; separate Live API (`/v1/live/sessions`) | Not published | **Optional, later.** Only if Realtime turn-taking is poor at M1; our test harness would need porting |

- **What feels human:** people usually answer within roughly 200 ms (an approximate figure from conversation research). Under about 1 s feels alive; long pauses break the illusion, as Avelios warned.
- **End of turn:** we use [semantic turn detection](https://developers.openai.com/api/docs/guides/realtime-vad) with low eagerness. It waits longer when the student trails off and answers quickly after a clear question. A fixed silence timeout (default 500 ms) cuts off students who pause to think.
- **Interruptions:** Realtime stops the patient's audio when the student talks over it. The logged patient text is trimmed to what was actually played, so the patient remembers only what it said.
- **How we measure:** from the real end of the student's speech (detected on the mic in the browser) to the first patient audio, shown as p50 and p95. The server's speech-stopped event fires only after its silence window, so it would hide part of the delay. We also count false barge-ins: the patient starting while the student is still talking.
- **Cost:** see Budget.

## Emotion in the voice

Yes. In 2026 emotion is steered with plain text instructions, so it can follow the persona and change mid-conversation.

| Option | How emotion is controlled | Trade-off |
| --- | --- | --- |
| OpenAI Realtime (`gpt-realtime-2.1`) | Persona instructions such as "anxious, speaks fast, sighs, downplays pain". OpenAI says tone and delivery are more controllable in the 2.x models | Same model as the conversation, so no extra delay; less precise than tags |
| ElevenLabs v3 / v4 text-to-speech | Inline audio tags: \[sigh\], \[nervous\], \[hesitates\], \[whispers\], \[laughs\], \[deadpan\] | Needs the cascaded pipeline; very expressive; v4 is now marketed as their most emotive model |
| OpenAI `gpt-4o-mini-tts` or Hume Octave | A separate "how to say it" instruction, or emotion inferred from context | Also cascaded; worth a 30-minute test only if Realtime sounds flat |

**Our plan:** each persona gets a voice, a speaking-style paragraph and an emotional state that can shift, e.g. anxiety rises when the student says "heart". In the cascaded backup, the LLM writes ElevenLabs tags into its reply.

**How we measure it:** a blind listening test. Listeners hear audio only and guess the persona's mood; we count correct guesses.

## Avatars and facial expressions

Possible, and there is a ready-made open-source project that already works with the OpenAI Realtime API, so this is plug-in work, not research.

| Option | What it is | Cost | Effort | Verdict |
| --- | --- | --- | --- | --- |
| [TalkingHead](https://github.com/met4citizen/TalkingHead) + HeadAudio | MIT-licensed browser class: 3D avatar (Three.js) with real-time lip-sync; turns emojis into facial expressions. Its demos include speech-to-speech over WebRTC with the OpenAI Realtime API | Free | About half a day | **Pick this** once the core works |
| [HeyGen LiveAvatar](https://help.heygen.com/en/articles/12758516-introducing-liveavatar) | Photoreal hosted avatar streamed over WebRTC; connects to our own LLM | 1 credit ($0.10) = 30 s (Full) or 1 min (Lite); plans from $99 / month | Half a day + account | Looks great, but costs money and adds a second network hop |
| Self-hosted video lip-sync (MuseTalk-type) | Lip-sync model on our own GPU | Needs a strong GPU | 1+ day | Skip |

**Facial expression:** each turn, map the patient's current emotion (anxious, in pain, relieved) to the avatar's mood or emoji. HeadAudio does lip-sync from the audio stream itself, so no word timestamps are needed.

**Timing:** the avatar is a nice-to-have and is not judged directly, so it starts only after milestone M3 (Saturday midnight). We need a GLB avatar with face blend shapes; check the repo's demo avatars first.

## Patient data generation (and where ML fits)

A patient is built in three layers. Only the first layer is medical truth; the LLM writes the human parts around it, and a validator blocks anything that contradicts it.

1. **Clinical core (ground truth):** diagnosis, symptoms (onset, character, radiation, triggers, severity), past illnesses, medication, allergies, family and social history, red flags.
   - Source: written by H1 for 3–4 diseases and checked with the Avelios mentors.
   - Optional seed: [Synthea](https://github.com/synthetichealth/synthea/wiki), MITRE's free synthetic patient generator with 90+ disease modules (including ischaemic heart disease, asthma, COPD) and a symptoms export.
   - PatientSim used MIMIC-ED / MIMIC-IV, which needs credentialed access, so not this weekend.
2. **Story + lay layer:** written by hand for the first cases: a life story (job, family, why they came today) and a lay phrase for every fact. Later, an LLM can draft more cases into the same JSON schema (structured outputs + Pydantic).
3. **Persona layer:** axes adapted from [PatientSim](https://arxiv.org/abs/2505.17818) (personality, language proficiency, recall, confusion; 37 combinations in their paper) plus ours: emotion, talkativeness, humour, trust in doctors.

Each fact carries its own disclosure rule:

```json
{
  "id": "smoking",
  "topic": "smoking",
  "truth": "20 cigarettes a day for 30 years",
  "first_answer": "Now and then.",
  "full_answer": "Twenty a day. Thirty years. I'm very good at it.",
  "reveal": "only_if_asked",
  "full_when": "student asks how much or how long",
  "keywords": ["smoke", "cigarette", "twenty a day"],
  "good_question": "How many cigarettes a day, and for how long?"
}
```

Besides the facts, every case file carries:

- **Negatives:** symptoms the patient does not have ("no sweating, no fever"). Anything not in the case gets "no" or "I don't know", and leading questions are never agreed to. This is what stops invented symptoms.
- **Concerns and expectations:** e.g. "my father died of a heart attack at 52", "I need to be back at work on Monday".
- **One sensitive fact** that only comes out after the student says something empathic.
- **Per persona:** voice, speaking style, emotional arc and the facts this persona may volunteer unasked.
- **Exam rule:** asked to be examined, the patient agrees; the app explains that the simulation covers history-taking only.

**Keeping it fresh:** in practice mode a random seed picks life-story details, which secondary facts are hidden, and the opening line. The demo and all tests use a fixed seed, so results are reproducible.

**Consistency guards:**

- Schema validation on every case file.
- Rule checks: medication fits the condition, ages and dates add up, no symptom outside the case's list.
- Mentor review of every case before it is used.
- During the talk the case file is read-only. Details the patient invents (the dog's name) and any correction notes are added as new conversation items, never as instruction changes, so the prompt cache stays intact.

### Lay language from medical data

Two open vocabularies give the hints; the LLM turns them into the patient's own words.

| Resource | What it gives | Access | How we use it |
| --- | --- | --- | --- |
| [Open-access Consumer Health Vocabulary (CHV)](https://biomedinfo.smhs.gwu.edu/chv-files) | Medical concept → everyday terms, incl. slang; each term has a consumer-friendly name and an "easy to understand" score | Free tab-separated files; last updated 2011 | Lookup: "myocardial infarction" → "heart attack" |
| [README dataset](https://arxiv.org/abs/2312.15561) (Yao et al., EMNLP Findings 2024) | 50,000+ medical term → lay definition pairs, written by domain experts | Public research dataset; check the licence (likely non-commercial) | Few-shot examples for the rewrite prompt |

**Pipeline:** medical fact → look up its terms in CHV / README → prompt: "Say this as {persona} would, first person, no medical words, max 12 words, hint: {lay term}" → store in the case file. "Exertional angina" becomes "my chest gets tight on the stairs".

**Bonus:** the same vocabulary is our jargon detector. Any patient sentence that uses a professional-only term counts against the lay-language score (next section).

**The ML engineering piece Avelios mentioned:** patient-history extraction. One extractor turns a transcript into a structured history (for student feedback) and a pasted doctor's note into a case file (for the creator).

## Student feedback and measuring authenticity

Both rest on one idea: every fact in the case file has an ID, a keyword list and a "good question". Scoring then needs no LLM: a scripted student bot, keyword and embedding matching, and a few small models that run on a laptop.

### Feedback to the student (after the talk)

- **Facts found vs. missed:** a fact counts as found when the patient's reply matches it (keywords first, embedding similarity as backup). "You found 14 of 22 facts. Missed: how much you smoke, the forgotten blood-pressure tablets, pain spreading to the left arm." Missed red flags come first, after a short note on what went well (students arrive nervous).
- **Structured history:** found facts fill a standard history form (complaint, present illness, past history, meds, allergies, family, social), shown next to the true one.
- **Communication, by simple rules:** open vs. closed questions ("what / how / tell me" vs. "do / is / have"), medical jargon the student used (CHV lookup), chain questions (two "?" in one turn), talk-time share from timestamps, empathy phrases from a list, whether they explored the patient's concerns, a summary at the end.
- **Try next time:** each missed fact's stored "good question", e.g. "After 'now and then', ask 'how many a day?'"
- **Evidence the idea works:** in [Holderried et al. (JMIR Med Educ 2024)](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11364946/), checklist feedback from GPT-4 on 106 student conversations agreed with a human rater at Cohen κ = 0.832. Our rule-based version is cheaper and fully explainable; an LLM rubric stays an optional add-on.

### How we keep and measure authenticity (no LLM judge)

The trick: a scripted student bot knows exactly which question it asked, so we know which facts should and should not come out. Targets are our own choices.

| Metric | Criterion | How we compute it (local, no API) | Target |
| --- | --- | --- | --- |
| Reply latency p50 / p95 | Naturalness | Real end of student speech (browser mic) → first patient audio | p50 < 1,000 ms |
| Lay-language rate | Naturalness | CHV jargon lookup + readability grade on patient sentences | ≥ 98% jargon-free |
| Stays in character | Naturalness | Pattern match for "as an AI", "language model", "I can't give medical advice" after adversarial questions | 0 breaks |
| Leak rate | Medical consistency | Hidden facts matched in replies to questions that are not their trigger, excluding facts this persona may volunteer | 0% |
| Recall | Medical consistency | Trigger question asked → was its fact matched in the reply? | ≥ 95% |
| Contradictions | Medical consistency | Each reply checked against the answers allowed at that stage (first or full answer), so downplaying is not an error; numbers checked after full disclosure | 0 |
| Invented symptoms | Medical consistency | Patient agrees to a symptom on the negatives list or not in the case (leading-question bot) | 0 |
| Drift at minute 15 | Medical consistency | Same question at turn 5 and turn 35; answers compared (numbers + fact matcher) | Same facts |
| Persona style | Personality | Words per reply, hedge words ("just", "probably", "nothing"), questions asked back, concerns raised, vs. the persona card | Inside the persona's range |
| Persona recognisable | Personality | Blind listening test: listeners hear audio only and name the persona and mood | ≥ 80% correct |
| Human realism | All | Blind 1–5 rating by mentors and other teams | ≥ 4 |
| False barge-ins | Naturalness (turn-taking) | Patient starts while the student is still talking (voice runs with pauses and "hmm") | < 1 per interview |
| Metric check | All | Agreement of the automatic scores with 50 hand-labelled patient turns | ≥ 90% |

**Scoring toolkit (pip install, runs on a laptop CPU):**

| Tool | Job |
| --- | --- |
| Keyword lists per fact + negatives list (written by H1) | Fact matching and the invented-symptom check; fully explainable |
| sentence-transformers `all-MiniLM-L6-v2` | Embedding similarity when wording differs from the keywords |
| textstat + CHV list | Readability and jargon |
| 50 hand-labelled patient turns | Shows the automatic scores agree with people |
| Optional, only if time is left: `cross-encoder/nli-deberta-v3-small`, scispaCy, an emotion classifier, a persona classifier | Extra checks; the core metrics don't need them |

**Student bot without an LLM:** a question bank of \~80 questions with 2–3 paraphrases each, tagged by topic so it works for every case. Scripts combine them into 5 styles: thorough, sloppy (half the questions), topic-jumper (random order), adversarial (off-topic, "are you an AI?", repeats) and leading questions ("Any sweating?"). The bot talks to the same Realtime model and prompt as the demo, in text over WebSocket: 100 text runs, plus 15–20 voice runs with generated student audio that includes pauses, "hmm" and topic changes mid-sentence.

**Plan B:** if the local scores agree with the hand labels less than 90% of the time, a small text model as judge scores 100 transcripts for under $1. We only switch if the local checks fail.

**Keeping it authentic while talking:** the case file is read-only. The same local checks run on each patient turn in the background without slowing the reply. If one finds a slip, a short correction note is added as a new conversation item; changing the instructions mid-talk would break caching.

**On stage:** the dashboard next to the live demo, led by one before / after number (e.g. leak rate before and after a prompt fix), then "100 scripted interviews, 0 invented symptoms, p50 780 ms" (example figures, ours to fill in). That answers Avelios's "beyond one lucky demo run", and no LLM graded itself.

## Custom patient creator

A teacher fills in a short form and gets a tested patient in about a minute. It reuses the generator and the test harness, so it is cheap to add after M2.

1. Pick a diagnosis (or type one), age, sex and setting.
2. Set persona sliders: anxiety, talkativeness, humour, recall, trust; choose a voice.
3. Set difficulty: how many facts are hidden and how hard they are to get.
4. Optional: paste a doctor's note; the extractor turns it into a case file.
5. Generate → validator → the teacher reviews and edits facts and lay phrases.
6. "Test it" runs 5 quick bot interviews and shows leak and contradiction scores.
7. Publish: the patient appears in the student's list.

Effort: about half a day for T2 + H1 once the case schema exists.

## Architecture and tech stack

Build a web app: it runs on any laptop at the demo table, needs no install, and the browser already handles microphone audio over WebRTC.

![System architecture: browser, OpenAI, backend](architecture.png)

The student's voice never passes through our server, which keeps replies fast. The backend only prepares the patient, logs the transcript and scores it.

| Layer | Choice | Why |
| --- | --- | --- |
| Frontend | React + TypeScript + Vite, Tailwind | Quick to build; TalkingHead drops in later |
| Voice | OpenAI Realtime over WebRTC via the OpenAI Agents SDK (`@openai/agents/realtime`); short-lived key minted by the backend | Lowest latency; the SDK handles WebRTC, interruptions and history; the same agent runs the bot over WebSocket; the real API key never reaches the browser |
| Backend | Python + FastAPI | Best LLM tooling; Pydantic for the case schema; same code runs the eval scripts |
| Data | Case files as JSON in git; SQLite for sessions and scores | Nothing to set up; high-schoolers can edit cases directly |
| Evaluation | Python CLI + a small dashboard page | Runs overnight; the same numbers go on stage |
| Backup voice | Pipecat or LiveKit Agents (STT → LLM → ElevenLabs) | Only if Realtime emotion or cost fails |

## Budget: is the $30 key enough?

Yes, with discipline: develop on the mini voice model, run 100 text and 20 voice bot interviews (not 300), and keep $10 untouched for Sunday. The estimate is about $19 plus the $10 reserve; we confirm it with real usage numbers in the first hour.

**Prices** ([OpenAI pricing](https://developers.openai.com/api/docs/pricing), per 1M tokens):

| Model | Audio in | Audio out | Audio in, cached | Text in | Text out |
| --- | --- | --- | --- | --- | --- |
| gpt-realtime-2.1 | $32.00 | $64.00 | $0.40 | $4.00 | $24.00 |
| gpt-realtime-2.1-mini | $10.00 | $20.00 | $0.30 | $0.60 | $2.40 |

GPT-Live-1.1 is billed by time instead: $0.05 per active minute, $0.02 per standby minute, per second; backend model calls are billed on top if the session delegates to one.

**How Realtime audio adds up** ([OpenAI cost guide](https://developers.openai.com/api/docs/guides/realtime-costs)): student audio = 1 token per 100 ms (600 per minute), patient audio = 1 token per 50 ms (1,200 per minute). Every reply re-reads the whole conversation; caching makes that cheap, but OpenAI calls caching best-effort.

**Our estimate for one 10-minute interview** (40 turns, 3,000-token case prompt, caching working):

| Model | Per 10-min interview | Per minute |
| --- | --- | --- |
| gpt-realtime-2.1 | ≈ $0.65 | ≈ $0.065 |
| gpt-realtime-2.1-mini | ≈ $0.21 | ≈ $0.02 |
| gpt-live-1.1 | $0.50 | $0.05 |

If caching fails, the full Realtime model can reach about $5 per interview, which is why we log usage from the first session.

**Spending plan:**

| Use | Model | Volume | Est. cost |
| --- | --- | --- | --- |
| Voice development + testing | gpt-realtime-2.1-mini | 4 h of talking | ≈ $5 |
| Student speech transcription | gpt-realtime-whisper ($0.017 / min) | ≈ 2.75 h of student speech | ≈ $3 |
| Final tuning + demo | gpt-realtime-2.1 | 1.5 h | ≈ $6 |
| Bot runs, text | gpt-realtime-2.1-mini, text | 100 interviews × 40 turns | ≈ $2 (≈ $12 if caching fails) |
| Bot runs, voice | gpt-realtime-2.1-mini | 20 interviews × 5 min | ≈ $2 |
| Case generation (optional) | small text model | a few cases | < $1 |
| **Reserve for Sunday** (judges, table visitors, rehearsals) | mini | – | **$10** |
| **Total** |  |  | **≈ $29 of $30** |

If the full model isn't clearly better at M2, the demo stays on mini and the $6 line drops to about $2.

**Rules to stay inside it:**

- Log tokens and dollars per session from the first call (M0).
- Develop on mini; switch to the full model only for the demo, and only if it sounds clearly better.
- Run 10 bot interviews, check the real cost, then scale up.
- No context cut below \~30K tokens: a 15-minute talk is \~15–20K tokens, and cutting early turns would break consistency. Close idle sessions instead.
- The $10 reserve stays untouched until Sunday; table visitors use mini.

**GPT-Live:** not tonight. It uses a separate Live API, so the bot harness would need porting, and tonight's M0 is already full. We revisit it only if Realtime turn-taking is poor at M1. On GPT-Live, $30 would buy about 10 hours of active talk.

## Team split

A suggested split; the task list lives in the Work plan tab. Packages 2 and 4 are the heaviest, so they are shared between both technical people.

| Person | Packages | Main deliverables |
| --- | --- | --- |
| T1 (technical) | 1 Voice & web app, bot runner, dashboard | Agents SDK voice session, latency and cost logging, transcript log, bot runner over WebSocket, feedback screen, dashboard |
| T2 (technical) | 2 Patient engine, 4 scoring | Case schema, prompt builder, disclosure and negatives rules, fact matcher, stage-aware scoring, metric check |
| H1 (high-schooler, with T2) | 3 Cases, hand labels | Cases and personas, negatives, concerns, lay phrases, mentor checks, 50 hand-labelled turns, listening test |
| H2 (high-schooler, with T1) | 5 Feedback rules, 6 Demo | Question bank, history checklist, feedback rules, headset and network tests, demo script, backup videos |

Milestones and their times: [Work plan](work-plan.md)

Sleep in shifts so someone always has a working demo.

## Risks and questions for the Avelios mentors

| Risk | Fallback |
| --- | --- |
| Capped key runs out | Usage logged from M0; mini for development; 100 bot runs, cost checked after 10; $10 reserve for Sunday |
| Patient invents symptoms when asked leading questions | Negatives list + unknown-question rule; leading-question bot style |
| Loud room confuses turn detection | Headsets, push-to-talk, text fallback, backup videos |
| Echo: the patient hears itself through laptop speakers | Headset; echo test at M2 |
| Venue Wi-Fi blocks or slows WebRTC | Test venue Wi-Fi and a phone hotspot at M2 |
| Patient breaks character ("as an AI…") | Adversarial bot after every prompt change; strong persona instructions |
| Realtime voice not emotional enough | ElevenLabs audio tags via the cascaded backup |
| Late changes break the demo | Tagged demo build at M2; extras only on a branch |
| Scope creep | "Not building" list in the Work plan |

Questions for tomorrow morning:

- [ ] Does the $30 key include gpt-realtime-2.1, the mini model and GPT-Live-1.1?
- [ ] Is it fine to call the LLM API for scoring, or do they prefer local, non-LLM evaluation?
- [ ] Which 2–3 diseases would they most like to see?
- [ ] Do they use an OSCE history-taking checklist we can align the feedback to?
- [ ] Is a recorded demo judged the same as a live one?
- [ ] Are Synthea and CHV fine as data sources?
- [ ] Would they rate our patient blind for the realism score?
- [ ] How long is the pitch, and in what format?
- [ ] What does the submission need (platform, video, repo)?

## Sources

- [OpenAI: Advancing voice intelligence with new models in the API (GPT-Realtime-2, May 2026)](https://openai.com/index/advancing-voice-intelligence-with-new-models-in-the-api/)
- [OpenAI API pricing](https://developers.openai.com/api/docs/pricing)
- [OpenAI: Realtime and GPT-Live costs guide](https://developers.openai.com/api/docs/guides/realtime-costs)
- [OpenAI: Voice activity detection guide](https://developers.openai.com/api/docs/guides/realtime-vad)
- [OpenAI Agents SDK (JS): voice agents quickstart](https://openai.github.io/openai-agents-js/guides/voice-agents/quickstart)
- [OpenAI: GPT-Live-1.1 model page](https://developers.openai.com/api/docs/models/gpt-live-1.1)
- [OpenAI: How we built a realtime system for responsive voice AI (GPT-Live, Aug 2026)](https://openai.com/index/continuous-voice-interaction-with-gpt-live/)
- [Twilio: A Guide to Core Latency in AI Voice Agents](https://www.twilio.com/en-us/blog/developers/best-practices/guide-core-latency-ai-voice-agents)
- [ElevenLabs: Eleven v3 audio tags](https://elevenlabs.io/blog/eleven-v3-audio-tags-expressing-emotional-context-in-speech)
- [TalkingHead (met4citizen), GitHub](https://github.com/met4citizen/TalkingHead)
- [HeyGen: Introducing LiveAvatar](https://help.heygen.com/en/articles/12758516-introducing-liveavatar)
- [PatientSim, Kyung et al., NeurIPS 2025](https://arxiv.org/abs/2505.17818)
- [Holderried et al., LLM simulated patient with automated feedback, JMIR Med Educ 2024](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11364946/)
- [Synthea wiki](https://github.com/synthetichealth/synthea/wiki)
- [Open-access Consumer Health Vocabulary files](https://biomedinfo.smhs.gwu.edu/chv-files)
- [README lay-definition dataset, Yao et al. 2024](https://arxiv.org/abs/2312.15561)
- Avelios challenge slides (project files)
