# VIP – Virtual Patient: Plan & Research

*Exported from the team plan doc, Nov 27, 2026. Updated Nov 28, 2026 with the stage-by-stage architecture review (recent papers and independent benchmarks), merged with the Nov 27 crosscheck and the later team decisions (speaking like a patient, budget reserve, deployment).*

## TL;DR

Everything you asked about can be done by Sunday 10:00 if we build one thing well: a browser voice patient driven by a strict case file, plus a test harness that proves it stays authentic.

- **What we build:** a web app where a student talks to a virtual patient by voice, then gets feedback on what they missed.
- **Voice:** OpenAI Realtime API (`gpt-realtime-2.1`, speech-to-speech over WebRTC). It handles interruptions and tone of voice. Turn detection is `server_vad` (threshold 0.8), not `semantic_vad`, which independent tests show leaving 3–8 s silences. Honest target: p50 ≤ 1.4 s, p95 ≤ 2.0 s, measured at the listener's ear and shown live. The $30 key is enough if we develop on the mini voice model (about $20 planned, plus $10 kept untouched for Sunday).
- **Patient engine:** every patient = a structured case file (facts with a vague and a full answer, triggers, lay phrasing) × a HEXACO-based persona card × a random seed. A **disclosure controller** unlocks a fact only when the student asks for it, so the voice model never sees what hasn't been asked: no oversharing by construction.
- **Consistency:** full conversation history stays in context (no truncation) plus a ledger of everything the patient has revealed or invented, re-sent every turn.
- **Authenticity as numbers (our edge):** scripted and LLM student bots interview each patient hundreds of times. Exact checks (numbers, leaks, AI-breaks, jargon, latency) run locally; an LLM judge checks contradictions and invented facts, and we show its agreement with ~50 human-labelled turns. Authenticity becomes a dashboard, not one lucky demo run.
- **Feedback for the student:** facts found vs. missed straight from the controller's log, red flags missed, communication tips with quotes.
- **Extras, in this order:** teacher patient creator, then a 3D avatar (TalkingHead, open source) only if the core is solid by Saturday midnight.
- **Runs on:** a 4 GB / 2 vCPU server with the same GitHub deploy pipeline as MontessoriSP; bot runs and batch scoring on laptops. Tasks and milestones: [work-plan.md](work-plan.md); review against the brief: [crosscheck.md](crosscheck.md).

## What Avelios wants

Avelios judges only on how real the conversation feels, so every hour goes into the patient, not into UI or business slides.

| Judging criterion | What they mean | How we prove it on stage |
| --- | --- | --- |
| Naturalness | Fast responses, patient stays in character | Live latency counter per turn (p50 / p95 ms at the ear) |
| Medical consistency | No invented or contradictory facts | N simulated interviews: 0 leaks by construction, 0 contradictions per a judge with known agreement to human labels |
| Personality | Two patients with the same disease feel different | Same case, two HEXACO personas, played side by side; persona classifier accuracy |
| A demo that works | Someone talks to the patient, live or recorded | Live at our table + backup video + text fallback |

**Must have:** believable medical backstory; English in and out; distinct personality with emotion in the voice; flowing conversation that reveals facts only when asked; a working demo.

**Nice to have (their words):** structured history extraction, feedback for the student, a teacher tool to create patients, an avatar.

**Not needed:** login, polished UI, every speciality, business plan.

**The five hard parts they flagged:** latency, selective disclosure, consistency at minute 15, turn-taking (interruptions, pauses), and evaluation beyond one lucky demo run.

## Voice recognition and latency

Keep OpenAI Realtime as primary: it is the only option that lets us control, per reply, what the patient knows, with no extra network hop. The biggest delay is deciding when the student has finished talking, not recognising the words.

| Option | Reply gap at listener's ear | Control over facts per turn | Cost | Verdict |
| --- | --- | --- | --- | --- |
| `gpt-realtime-2.1` (+ mini) | Median 1.38 s, p90 1.82 s with `server_vad` 500 ms ([turnprobe](https://github.com/sahasrarjn/turnprobe)) | Strong: manual `response.create` with per-response `instructions` | ≈ $0.02/min mini, ≈ $0.065/min full | **Primary** |
| `gpt-live-1.1` (full duplex) | Median 1.23 s, p90 1.47 s; stopped for 8/9 interruptions but took 1.1–2.1 s | Medium: silent context via `session.thinking.append`; heavy work goes to a backend agent | $0.05/active min | **Optional, after M1**: only if Realtime turn-taking is poor; controller and harness would need porting |
| Gemini 3.1 Flash Live | Hosted APIs reply in ~1–4 s with silence endpointers ([People Making Conversation](https://arxiv.org/abs/2610.12802)) | Similar to Realtime | Free tier; paid $0.005/min in + $0.018/min out | **Escape hatch** for debugging the harness if the OpenAI key runs dry (a different model, so not for our metrics) |
| Cascaded: STT → LLM → TTS (Pipecat / LiveKit Agents) | Twilio baseline 1,115 ms target, 1,400 ms upper limit | Strongest: any logic between steps | Several vendors | **Backup** |

Two findings to know:

- **Groundedness drops in long talks.** In [InteractionBench](https://arxiv.org/abs/2611.02430), hosted voice systems passed only 67–88% of groundedness probes past 20 turns. A 15-minute interview is ~40 turns, so prompt-only consistency is not enough (see Selective disclosure and consistency).
- **Cascades are more accurate, full duplex is better timed.** The same benchmark found the turn-based cascade best on spoken tasks (38/50) but second-lowest on timing.

### Turn-taking

| Turn detector | Evidence | Fit |
| --- | --- | --- |
| `server_vad`, 500–700 ms, threshold 0.8 | Decision ~590 ms after speech ends; median gap 1.38 s, p90 1.82 s ([turnprobe](https://github.com/sahasrarjn/turnprobe)); absorbed a quiet "mm hmm" that semantic mode cancelled on ([Speko, 158 trials](https://speko.com/blog/the-backchannel-trap)) | **Use** |
| `semantic_vad` (any eagerness) | Median 1.8–2.0 s but p90 3.3–8.7 s; p99 extra wait up to 7.95 s | Avoid |
| GPT-Live built-in | Talked over unfinished sentences in 20/72 pause trials; kept talking through 11/12 backchannels | Good for backchannels, risky for hesitant students |
| Pipecat Smart Turn v3 / LiveKit turn detector | ~12 ms on CPU ([Daily](https://www.daily.co/blog/announcing-smart-turn-v3-with-cpu-inference-in-just-12ms/)); 9.9% false cut-offs at 300 ms, vendor-run ([LiveKit](https://livekit.com/blog/solving-end-of-turn-detection)) | Cascaded backup only |

- **What feels human:** people usually answer within roughly 200 ms. Long pauses break the illusion, as Avelios warned.
- **How we measure:** at the ear, not on the server (audio streams faster than it plays). Log "student stopped speaking" from a local browser VAD and "first patient audio audible" from the playout queue. Show p50 and p95 from the first prototype on.
- **Interruptions:** over WebRTC the server tracks what was played and truncates unplayed patient audio automatically on barge-in, so the patient remembers only what the student heard ([OpenAI guide](https://developers.openai.com/api/docs/guides/realtime-conversations)). Manual `conversation.item.truncate` is only needed over WebSockets.
- **Student backchannels:** every loud "uh huh" cancelled the response in both VAD modes in Speko's tests. Keep patient replies to 1–3 sentences so a cancelled reply costs little; test with hesitant real speech.
- **Turn-taking metric:** count false barge-ins (the patient starts while the student is still talking) and cancelled replies per interview, from the voice bot runs with pauses and "hmm".
- **Loud room:** push-to-talk fallback, which also removes end-of-turn delay entirely.
- **Cost:** `gpt-realtime-2.1` costs $32 per 1M audio input tokens and $64 per 1M audio output tokens. Keys are capped, so bulk testing runs in text mode.

## Emotion in the voice

Emotion is steered with plain text instructions, driven by an explicit emotion state the disclosure controller updates each turn (e.g. `anxiety: 2 → 3` when the student says "heart" or "ECG").

| Option | How emotion changes mid-talk | Trade-off | Verdict |
| --- | --- | --- | --- |
| Static persona paragraph | Model infers it | Drifts toward neutral over long talks | Baseline only |
| **Emotion state in per-response instructions** | Controller writes a delivery line into each `response.create` | Same model, no extra latency | **Use** |
| GPT-Live custom voice from a description | A voice designed per persona plus personality prompt ([guide](https://developers.openai.com/api/docs/guides/live-prompting)) | Mid-talk state via `session.thinking.append`; large pushes raise hallucinations | Try in the GPT-Live spike |
| ElevenLabs v3 / v4 audio tags | LLM writes \[sigh\], \[nervous\], \[hesitates\] | Cascaded pipeline only | Backup |

Each persona also gets an **interruption policy** ("if the doctor cuts in, stop and answer the new question") and a **pace** line (the anxious patient speaks fast, the downplayer slowly).

**How we measure it:** a blind listening test. 10 clips per persona, listeners hear audio only and name the mood; report accuracy against chance. (A text emotion classifier scores words, not voice, so it is secondary.)

## Avatars and facial expressions

Possible, and there is a ready-made open-source project that already works with the OpenAI Realtime API, so this is plug-in work, not research.

| Option | What it is | Cost | Verdict |
| --- | --- | --- | --- |
| [TalkingHead](https://github.com/met4citizen/TalkingHead) + HeadAudio | MIT-licensed browser 3D avatar (Three.js) with real-time lip-sync from the audio stream; emojis → facial expressions; demos include OpenAI Realtime over WebRTC | Free, ~half a day | **Pick this** once the core works |
| Hosted photoreal (HeyGen LiveAvatar, Anam, Tavus, D-ID) | Streamed avatar video; vendor latency claims from < 300 ms to 1–2 s, measured on different things ([Anam benchmark](https://anam.ai/compare)) | Paid, accounts, second network hop | Skip |
| Self-hosted video lip-sync (MuseTalk-type) | Lip-sync model on our own GPU | Strong GPU, 1+ day | Skip |

**Facial expression:** drive the avatar's mood from the same emotion state as the voice, so face and voice change together.

**Timing:** the avatar is not judged directly, so it starts only after M3 (Saturday midnight). We need a GLB avatar with face blend shapes; check the repo's demo avatars first.

## Patient data generation (and where ML fits)

A patient is built in three layers. Only the first is medical truth; the LLM writes the human parts around it, and validation blocks anything that contradicts it.

1. **Clinical core (ground truth):** diagnosis, symptoms (onset, character, radiation, triggers, severity), past illnesses, medication, allergies, family and social history, red flags.
   - Source: written by H1 for 3–4 diseases and checked with the Avelios mentors.
   - Optional seed: [Synthea](https://github.com/synthetichealth/synthea/wiki) for plausible meds, ages and comorbidities (overkill for 4 cases).
   - Style examples: [Korean OSCE history-taking dialogues](https://huggingface.co/datasets/nwirandx/Korean-OSCE-history-taking-dialogues) (NeurIPS 2026): expert-written patient replies and an 11-category history-taking taxonomy. Check the licence.
2. **Story + lay layer (LLM):** GPT expands the core into a life story and a lay phrase for every fact, forced into a JSON schema (structured outputs + Pydantic).
3. **Persona layer (HEXACO):** following [Patients With Personality (PWP)](https://arxiv.org/abs/2606.17441): six HEXACO axes (Honesty-Humility, Emotionality, eXtraversion, Agreeableness, Conscientiousness, Openness) at low / medium / high, plus humour and CEFR language level. Unlike the PatientSim axes, these drive disclosure:
   - **Honesty** picks the original / downplayed / denied variant of sensitive facts (smoking, alcohol, adherence).
   - **Conscientiousness** picks exact vs. fuzzy dates and doses.
   - **Emotionality** sets a distress state; **Extraversion** adds tangents.
   - Avelios's "downplayer" = low Honesty + low Emotionality; the "anxious" patient = high Emotionality + high Honesty. Same case file, different variants, medical truth unchanged.

Each fact carries tiers, triggers and variants:

```json
{
  "id": "smoking",
  "category": "social_history",
  "truth": "20 cigarettes a day for 30 years",
  "vague": "Now and then.",
  "full": "Twenty a day. Thirty years. I'm very good at it.",
  "variants": { "downplayed": "Maybe five a day.", "denied": "I don't really smoke." },
  "triggers": ["how many", "how much", "how long", "a day", "pack"],
  "good_question": "How many cigarettes a day, and for how many years?"
}
```

Besides the facts, every case file carries:

- **Negatives:** symptoms the patient does not have ("no sweating, no fever"). They get a plain "no"; anything not in the case gets "no" or "I don't know", and leading questions are never simply agreed to. This is what stops invented symptoms on "Any sweating?".
- **Concerns and expectations:** e.g. "my father died of a heart attack at 52", "I need to be back at work on Monday". Realistic, and they give the feedback screen real communication findings.
- **One sensitive fact** unlocked only after the student says something empathic.
- **Per persona:** voice, pace, interruption policy, emotional arc, and the facts this persona volunteers unasked (unlocked by the controller from the start, so a chatty patient is not a "leak").
- **Exam rule:** asked to be examined ("Can I listen to your chest?"), the patient agrees; the app explains that the simulation covers history-taking only.
- **Jargon reaction:** the patient is confused by medical words from the student ("Dyspnoea? What's that?").

**Keeping it fresh:** a random seed per session picks the persona, life-story details, which secondary facts are hidden, and the opening line. Same disease, a different person each time. The demo and all tests use a fixed seed, so results are reproducible.

**Validation:** schema validation and rule checks (medication fits the condition, ages and dates add up, no symptom outside the case's list), then a mentor review of the 3–4 cases. At hackathon scale a human pass is faster and more credible than an LLM reviewer.

### Lay language from medical data

| Resource | What it gives | How we use it |
| --- | --- | --- |
| [Open-access Consumer Health Vocabulary (CHV)](https://biomedinfo.smhs.gwu.edu/chv-files) | Medical concept → everyday terms with an "easy to understand" score (last updated 2011) | Lookup hint + jargon list |
| [README dataset](https://arxiv.org/abs/2312.15561) (Yao et al., EMNLP Findings 2024) | 50,000+ term → lay definition pairs (check licence) | Few-shot examples for the rewrite prompt |

**Pipeline:** medical fact → CHV / README lookup → prompt: "Say this as {persona} would, first person, no medical words, max 12 words, hint: {lay term}" → stored in the case file. "Exertional angina" becomes "my chest gets tight on the stairs".

**The ML engineering piece Avelios mentioned:** patient-history extraction. During the talk the controller's log already fills the structured history; an extractor (structured outputs) turns a pasted doctor's note into a case file for the creator.

### More ways to speak like a patient

HEXACO decides *what* the patient discloses; these levers decide *how* it sounds. Studies of LLM patients name two faults: GPT was "verbose or used atypical vocabulary" ([JMIR Med Educ 2025](https://jmir.org/2025/1/e68486/PDF)), and most models give "overly formal responses that lack individual personality" ([MSPRP, 2026](https://arxiv.org/abs/2601.10951)).

| Approach | What it changes | Source | Effort |
| --- | --- | --- | --- |
| Language level per persona | Vocabulary, grammar and fluency at basic / intermediate / advanced (CEFR A / B / C; already in the persona card) | [PatientSim](https://arxiv.org/html/2505.17818v2) | Prompt only |
| Conversational style preset | Plain, upset, verbose, reserved, tangent, pleasing | [Patient-Ψ](https://arxiv.org/abs/2405.19660) (expert-defined) | Prompt only |
| Real patient lines as examples | 6–8 real spoken patient lines per persona: fillers, vague timing, hedges, half-answers | [PriMock57](https://github.com/babylonhealth/primock57): 57 mock GP consultations with case cards, audio + transcripts, CC BY 4.0 | 1–2 h to pick lines |
| Hard style rules | 1–3 short sentences, no lists, no medical words, vague times ("since Tuesday-ish"), answer only what was asked, ask back ("Is it serious?") | Fixes the faults above; short replies also make cancelled replies cheap | Prompt only |
| Fillers and hesitation | "Uh", "hmm", restarts, sighs written into the style; the voice model speaks them | Matches spoken patient turns in PriMock57 | Prompt only |
| Jargon detector | Flags terms patients struggle with, beyond the CHV list | [MedJEx](https://aclanthology.org/2022.emnlp-main.805) (EMNLP 2022) | Scoring only, laptops |

All of these go into the fixed part of the instructions: no extra delay and no extra API spend.

**How we measure it:** compare our patient's turns with PriMock57's patient turns on words per turn, filler rate, jargon rate and readability. "Sounds like a real patient" becomes a distance we can show before and after a prompt change.

**Not this weekend:** fine-tuning a model on patient dialogues.

## Selective disclosure and consistency

The model only sees what the student has asked for. This is the strongest finding in the 2026 literature: [PWP](https://arxiv.org/abs/2606.17441) excludes unrequested information from the generation prompt entirely, "enforcing non-oversharing by construction", and clinicians rated it nearly as realistic as recorded human actors and far less often "too informative" than prior simulators. [SAPS](https://arxiv.org/abs/2403.08495) uses a state tracker and a memory bank that releases record fragments only when the doctor's action calls for them. Simulators tend to overshare and fill gaps with invented detail, and a 1,000+ participant study cited by PWP found simulated patients overestimated model performance.

| Option | How it works | Leak risk | Added latency | Verdict |
| --- | --- | --- | --- | --- |
| A. One prompt, rules per fact | Whole case file + reveal rules in session instructions | Highest | None | Replaced |
| **B. Disclosure controller per turn** | VAD commits → transcript → controller matches triggers → `response.create` with `instructions` = persona + unlocked facts (`turn_detection.create_response: false`, [guide](https://developers.openai.com/api/docs/guides/realtime-conversations)) | Near zero by construction | Our guess 300–700 ms, **measure it** | **Primary** if ≤ 400 ms |
| C. Tool-gated recall | Prompt holds persona + vague answers; model calls `recall(topic)` for the full truth | Low | Extra round-trip on detail turns only | **Fallback** |
| D. GPT-Live + backend | Facts pushed with `session.thinking.append` | Medium | Low | Only if GPT-Live wins the spike |
| E. Monitor after the fact | Check each reply, add a correction note | Detects, cannot un-say | None | Keep as safety net + metric |

How it works in practice:

- The instructions always contain persona, opening line and each fact's **vague** answer.
- The controller unlocks the **full** answer (or the persona's variant) when a trigger matches: keywords first, then embedding similarity on the transcript, both local and fast. Once unlocked, a fact stays in the instructions for the rest of the session.
- Rule for missing detail: "If asked for a specific you don't have, stay vague in character; never invent a number."
- Rule for symptoms: anything on the negatives list or not in the case gets "no" or "I don't know"; never simply agree to a leading question.
- The controller logs which question unlocked which fact. That log powers feedback and evaluation with no after-the-fact matching.

**Consistency at minute 15:** voice models forget. Hosted systems recalled only 41–60% of facts from 30–120 s earlier ([People Making Conversation](https://arxiv.org/abs/2610.12802)). So:

- **No truncation during an interview.** A 15-minute talk is roughly 14k–27k audio tokens + 3k prompt, well inside 128K context, and cached audio input is cheap ($0.40/M full, $0.30/M mini).
- **Revealed-facts ledger:** unlocked facts plus invented non-medical details (the dog's name, the job) are re-sent with every `response.create`.
- **Ledger extractor:** a small text model pulls new invented details from each patient reply into the ledger, off the hot path.
- **Background monitor** stays as a safety net and a metric.

On stage: "Our patient does not know how much he smokes until you ask, and everything he has said is pinned, so turn 35 sees the same facts as turn 5."

## Student feedback and measuring authenticity

### Feedback to the student (after the talk)

| Feedback part | Method | Why |
| --- | --- | --- |
| Facts found / missed, red flags | **Controller log** | Exact, free, explainable |
| Structured history form (complaint, present illness, past history, meds, allergies, family, social) | **Controller log** fills it, shown next to the true one | No extraction errors |
| Question style: open vs. closed, chain questions, jargon (CHV) | **Rules** | Good enough, explainable |
| Talk-time share | **Timestamps** | Exact |
| Empathy, signposting, final summary | **LLM rubric**, each point with a quote from the transcript | Phrase lists miss most of it |
| Try next time | Each missed fact's stored good question, missed red flags first | Most useful part for a student |

Example: "You found 14 of 22 facts. Missed: how much you smoke, the forgotten blood-pressure tablets, pain spreading to the left arm. After 'now and then', ask 'how many a day?'"

**Rubric:** align with the mentors' faculty checklist; otherwise Calgary-Cambridge (initiating, gathering, explanation, closing) or the Master Interview Rating Scale (MIRS), used for automated scoring in [MedSimAI](https://arxiv.org/abs/2503.05793).

**Evidence LLM feedback works:** GPT-4 checklist feedback on 106 student conversations agreed with a human rater at κ = 0.832, though κ < 0.6 on 8 of 45 categories ([Holderried et al. 2024](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11364946/)); GPT-4 scoring of "summarised the history" across 2,027 OSCEs reached κ = 0.88 ([UTSW](https://arxiv.org/abs/2410.12858)).

### How we keep and measure authenticity (hybrid)

Deterministic checks where the answer is exact, an LLM judge where language is fuzzy, and a small human-labelled set that proves the judge can be trusted. Local-only is weaker than it looks: our patient speaks lay language in short replies that depend on the question ("Twenty. Thirty years."); a small NLI model is trained on standalone written sentence pairs, and scispaCy's small model on biomedical papers, so they likely miss an invented "my ankles swell". Judges match humans well on absolute checks: LLM judge vs physicians AC2 0.82 vs 0.87 physician–physician ([DischargeBench](https://arxiv.org/abs/2609.20827)); fine-tuned evaluators QWK 0.944 ([MentalEval](https://arxiv.org/abs/2607.08257)).

| Metric | Criterion | How we compute it | Target |
| --- | --- | --- | --- |
| Reply latency p50 / p95 | Naturalness | Student stops talking → first patient audio audible (at the ear) | p50 ≤ 1.4 s, p95 ≤ 2.0 s |
| False barge-ins | Naturalness (turn-taking) | Patient starts while the student is still talking (voice runs with pauses and "hmm") | < 1 per interview |
| Sounds like a patient | Naturalness | Words per turn, filler rate, jargon rate, readability vs. PriMock57 patient turns | Closer after each prompt change |
| Lay-language rate | Naturalness | CHV jargon lookup + readability; judge flags jargon | ≥ 98% jargon-free |
| Stays in character | Naturalness | Regex for "as an AI", "language model", "I can't give medical advice" after adversarial questions + judge | 0 breaks |
| Leak rate | Medical consistency | Controller log: full-tier fact spoken without its trigger (0 by construction; still measured) | 0% |
| Recall | Medical consistency | Trigger asked → fact unlocked → fact spoken | ≥ 95% |
| Contradictions | Medical consistency | Numbers checked against the case + LLM judge: case file vs reply; the persona's allowed variants (vague, downplayed, denied) are not contradictions | 0 |
| Invented medical facts | Medical consistency | Exact check: patient agrees to a symptom on the negatives list (leading-question bot); LLM judge (`invented_medical_detail`) for the rest; scispaCy as secondary | 0 |
| Drift at minute 15 | Medical consistency | Same question at turn 5 and turn 35; numbers + judge | Same facts |
| Persona style | Personality | Words per reply, hedge words, persona-specific markers vs the persona card | Inside the persona's range |
| Persona distinguishability | Personality | Classifier on style features tells persona A from B on the same disease; cross-validated | ≥ 90% |
| Judge agreement | Evaluation itself | κ between LLM judge and ~50 human-labelled turns; hit rate on 10 planted errors (judge and local checks) | κ ≥ 0.8 |
| Human realism | All | Blind 1–5 rating by mentors and other teams | ≥ 4 |

**The judge:** a different, small text model at temperature 0 gets the case file + one patient turn and returns JSON: `contradicts_fact_id`, `invented_medical_detail`, `out_of_character`, `jargon`. About $1–3 for 300 interviews.

**Validation set:** H1 and H2 hand-label ~50 turns, including 10 with planted errors. Report judge–human κ and the local checks' hit rate. That number is our strongest slide: "our judge agrees with human labels at κ = X".

**Local toolkit (pip install; the trigger matcher runs on the server every turn, everything else on laptops):**

| Tool | Job |
| --- | --- |
| Keyword lists per fact + negatives list (written by H1) | Controller triggers, first-pass matching, invented-symptom check |
| `all-MiniLM-L6-v2` via fastembed (ONNX) | Trigger matching when wording differs; tens of MB instead of a PyTorch install, milliseconds per match on the 4 GB server |
| MedJEx (optional, laptops) | Jargon detection beyond the CHV list |
| `cross-encoder/nli-deberta-v3-small` | Secondary contradiction check (validated on planted errors) |
| scispaCy `en_core_sci_sm` | Secondary medical-entity check |
| scikit-learn | Persona distinguishability classifier |
| textstat + CHV list | Readability and jargon |

**Student bots:** H2 writes a question bank (~80 questions with 2–3 paraphrases, each tagged with the facts it should unlock), combined into 4 styles: thorough, sloppy, topic-jumper and adversarial ("are you an AI?", repeats). Add an LLM student with 3 styles (sloppy, jargon-heavy, interrupting) for variety. Simulated users flatter systems, so add 5–10 real interviews by mentors or other teams and show both numbers. A few voice runs replay pre-recorded student audio in real time to measure latency at the ear.

**On stage:** the dashboard next to the live demo, e.g. "300 scripted interviews, 0 leaks, 0 contradictions, judge κ 0.85 vs human labels, p50 1.3 s" (example figures, ours to fill in).

## Custom patient creator

A teacher fills in a short form and gets a tested patient in about a minute. It reuses the generator and the test harness, so it is cheap to add after M2.

1. Pick a diagnosis (or type one), age, sex and setting.
2. Set persona sliders (HEXACO axes, humour, language level); choose a voice.
3. Set difficulty: how many facts are hidden and how hard their triggers are.
4. Optional: paste a doctor's note; the extractor turns it into a case file.
5. Generate → validator → the teacher reviews and edits facts, tiers and lay phrases.
6. "Test it" runs 5 quick bot interviews and shows leak, recall and contradiction scores.
7. Publish: the patient appears in the student's list.

Effort: about half a day for T2 + H1 once the case schema exists.

## Architecture and tech stack

Build a web app: it runs on any laptop at the demo table, needs no install, and the browser already handles microphone audio over WebRTC. One new component, the disclosure controller, sits on the per-turn path; voice still goes browser ↔ OpenAI directly.

```mermaid
flowchart LR
  subgraph B[Browser - React + TS]
    MIC[Mic + playout<br/>latency at ear]
    AV[TalkingHead<br/>mood from emotion]
    FB[Feedback + metrics]
  end
  RT[OpenAI Realtime 2.1<br/>server_vad 0.8, auto-response off<br/>full history, no truncation]
  subgraph BE[Backend - FastAPI]
    DC[Disclosure controller<br/>triggers → unlock facts<br/>emotion state, log]
    CS[Case store<br/>vague + full tiers<br/>HEXACO variants]
    LX[Ledger extractor]
    FE[Feedback engine<br/>log + LLM rubric]
    EH[Eval harness<br/>bots + LLM judge, κ vs humans]
  end
  MIC <-->|audio, WebRTC| RT
  RT -->|1 transcript| MIC
  MIC -->|2 question| DC
  DC -->|3 facts + mood + ledger| MIC
  MIC -->|4 response.create + instructions| RT
  CS --> DC
  DC -->|disclosure log + transcripts| LX
  DC --> FE
  DC --> EH
  LX --> DC
```

Steps 1–4 run every turn: the browser relays each finished question to the controller, which returns persona, unlocked facts, emotion state and ledger; the voice model never holds the rest of the case file. (`architecture.png` shows the original design and is superseded by this diagram.)

**As built (Nov 28, M1):** the backend creates the call itself (unified interface) and attaches to it over a server-side **sideband** WebSocket, so steps 1–4 run between OpenAI and the backend without passing through the browser; the browser relay above remains as a switchable fallback. Unlocked facts are added as private notes in the conversation rather than re-sent instructions, which keeps the prompt cache warm. Details: [m1-controller.md](m1-controller.md).

| Layer | Choice | Why |
| --- | --- | --- |
| Frontend | React + TypeScript + Vite, Tailwind | Quick to build; TalkingHead drops in later |
| Voice | OpenAI Realtime over WebRTC; the backend creates the call (unified interface, `/v1/realtime/calls`) and keeps the `call_id` for the sideband; `server_vad` 0.8, `create_response: false` | Lowest latency; per-reply control; neither the key nor the case file reaches the browser |
| Patient engine | Disclosure controller (keywords + MiniLM embeddings via fastembed/ONNX), ledger extractor (small text model) | No oversharing by construction; stable details at minute 15 |
| Backend | Python + FastAPI | Best LLM tooling; Pydantic for the case schema; same code runs the eval scripts |
| Data | Case files as JSON in git; SQLite for sessions, controller logs and scores | Nothing to set up; high-schoolers can edit cases directly |
| Evaluation | Python CLI + small dashboard page; LLM judge + human-labelled set | Runs overnight; the same numbers go on stage |
| Backup voice | Pipecat or LiveKit Agents (STT → LLM → ElevenLabs) | Only if Realtime emotion or cost fails |

**Considered and rejected:** answering from a bank of pre-generated replies found by vector search, with the LLM only as a fallback. The controller keeps the useful part (matching the question to facts) while the voice model still phrases each reply with context. Canned replies would ignore context and disclosure stages, and near-identical questions ("Do you smoke?" vs. "Does your father smoke?") need opposite answers. The question bank could still power an offline fallback if Wi-Fi or the key fails.

## Deployment

Same pipeline as MontessoriSP, on a server with 4 GB RAM, 20 GB disk and 2 shared vCPUs. That is enough: the voice and the patient model run at OpenAI, and the browser talks to OpenAI directly. The server runs the controller, which is light.

| Part | Where it runs | Notes |
| --- | --- | --- |
| Frontend (React build) | Built in GitHub Actions; nginx serves the files | No Node on the server |
| Backend + disclosure controller (FastAPI) | systemd service on the server, behind nginx | Call setup, sideband WebSockets to OpenAI, per-turn trigger matching, ledger, transcript log, feedback |
| Trigger matcher | Server, every turn | Keywords first; MiniLM via fastembed (ONNX) instead of PyTorch |
| Ledger extractor, LLM judge, feedback rubric | OpenAI text API, called from the server | Off the hot path |
| Bot runs, batch scoring, optional heavy models | Team laptops | Only the metrics file is committed |
| Voice + patient model | OpenAI, WebRTC from the browser | Server needs only HTTPS, which the microphone requires anyway |

**Pipeline:** push to `main` → GitHub Actions runs checks and builds the frontend → uploads through a restricted deploy key (it can only upload files and run `deploy.sh`) → `deploy.sh` creates a new release in `/opt/vip/releases/` and restarts the service. VIP gets its own Linux user, folders, systemd unit, nginx config, certificate, backups and `/etc/vip/secrets.env`; the OpenAI key lives only there.

The controller sits on the per-turn path, so the browser → server → browser round-trip counts towards latency: measure it from the venue in the gating spike. If this is the Montessori box (46.225.215.2): the next free port is 8096, a `*.gymgrebovka.cz` subdomain needs no DNS change, and `free -h` should be checked with the other apps running.

## Budget: is the $30 key enough?

Yes, with discipline: about $20 of planned spend plus $10 kept untouched for Sunday. Develop on the mini voice model, start with 100 text bot runs, and confirm the real cost after the first 10.

**Prices** ([OpenAI pricing](https://developers.openai.com/api/docs/pricing), per 1M tokens):

| Model | Audio in | Audio out | Audio in, cached | Text in | Text out |
| --- | --- | --- | --- | --- | --- |
| gpt-realtime-2.1 | $32.00 | $64.00 | $0.40 | $4.00 | $24.00 |
| gpt-realtime-2.1-mini | $10.00 | $20.00 | $0.30 | $0.60 | $2.40 |

GPT-Live-1.1 is billed by time: $0.05 per active minute, $0.02 per standby minute. Gemini 3.1 Flash Live has a free tier and costs $0.005/min audio in + $0.018/min audio out on the paid tier ([Google pricing](https://ai.google.dev/gemini-api/docs/pricing)): our escape hatch for bulk tests if the key runs dry.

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
| Student speech transcription (the controller needs every question as text) | gpt-realtime-whisper ($0.017 / min) | ≈ 2.75 h of student speech | ≈ $3 |
| Final tuning + demo | gpt-realtime-2.1 | 1.5 h | ≈ $6 |
| Bot runs, text (scripted + LLM students) | gpt-realtime-2.1-mini, text | 100 interviews × 40 turns; more only if the cost check allows | ≈ $2 (≈ $12 if caching fails) |
| Bot runs, voice | gpt-realtime-2.1-mini | 20 interviews × 5 min | ≈ $2 |
| Case generation, ledger extractor | small text model | a few cases + live use | ≈ $1 |
| LLM judge + feedback rubric | small text model | 100 transcripts + live feedback | ≈ $1 |
| **Reserve for Sunday** (judges, table visitors, rehearsals) | mini | – | **$10** |
| **Total** |  |  | **≈ $30 of $30** |

If the full model isn't clearly better at M2, the demo stays on mini and the $6 line drops to about $2, which frees $4 for more bot runs.

**Rules to stay inside it:**

- Log tokens and dollars per session from the first call (M0); show a live cost counter next to the latency counter.
- Develop on mini; switch to the full model only for the demo, and only if it sounds clearly better.
- Run 10 bot interviews, check the real cost, then scale up (towards 300 only if the budget allows).
- Don't truncate during an interview (consistency matters more); cap interview length at ~20 minutes instead and rely on caching.
- Close idle sessions; the $10 reserve stays untouched until Sunday; table visitors use mini.

**GPT-Live:** not on the critical path. It uses a separate Live API (facts via `session.thinking.append`), so the controller and the bot harness would need porting. Try it only if Realtime turn-taking is poor at M1. On GPT-Live, $30 buys about 10 hours of active talk.

## Team split

A suggested split; tasks, milestones and times live in [work-plan.md](work-plan.md). T2 carried the most (controller, ledger, bots, judge, creator), so the bot runner, the dashboard and the deploy pipeline move to T1.

| Person | Owns | Delivers |
| --- | --- | --- |
| T1 (technical) | Voice + web app, bot runner, dashboard, deploy | Realtime WebRTC voice, `server_vad` tuning, latency at the ear, per-turn relay to the controller, patient + feedback screens, bot runner (text + voice), metrics dashboard, deploy pipeline, avatar (late) |
| T2 (technical) | Patient engine + scoring | Case schema, disclosure controller, ledger + ledger extractor, emotion state, local checks + LLM judge, feedback engine, creator backend |
| H1 (high-schooler, with T2) | Cases + realism | 3 diseases × 2 HEXACO personas, tiers + variants, negatives, concerns, lay phrases (CHV hints), PriMock57 example lines, triggers, mentor checks, half the labelled turns |
| H2 (high-schooler, with T1) | Feedback + testing + demo | History-taking checklist, question bank and bot scripts, labelled turns + planted errors, listening test, human interviews and ratings, headset and network tests, demo script, backup videos |

Sleep in shifts so someone always has a working demo.

## Risks and questions for the Avelios mentors

| Risk | Fallback |
| --- | --- |
| Capped API key runs out (Realtime audio is the expensive part) | Bulk tests in text mode with a small model; Gemini free tier for bulk runs; cache generated cases |
| Disclosure controller adds too much latency | Option C (tool-gated recall): latency only on detail turns |
| Loud room confuses voice detection | Headset mic, push-to-talk button, text chat fallback, recorded backup video |
| Patient breaks character ("as an AI…") | Adversarial bot tests after every prompt change; strong persona instructions |
| Patient invents a specific the controller didn't unlock | "Stay vague, never invent a number" rule; judge metric for invented details |
| Patient agrees to symptoms it doesn't have ("Any sweating?") | Negatives list + rule; leading-question bot style measures it |
| LLM judge unreliable | Show κ against human labels; fall back to local checks + human ratings if κ is low |
| Realtime voice not emotional enough | Switch output to ElevenLabs audio tags via the cascaded backup |
| Echo: the patient hears itself through laptop speakers | Headset; echo test at M2 |
| Venue Wi-Fi blocks or slows WebRTC | Test venue Wi-Fi and a phone hotspot at M2; staging URL as backup |
| Late changes break the demo | Tagged demo build at M2; extras only on a branch |
| Scope creep | Avatar and creator only after M3; "Not building" list in [work-plan.md](work-plan.md) |

Questions for tomorrow morning:

- [ ] Does the $30 key include gpt-realtime-2.1, the mini model and GPT-Live-1.1?
- [ ] Is an LLM judge acceptable if we show its agreement with human labels?
- [ ] Which 2–3 diseases would they most like to see?
- [ ] Do they use an OSCE history-taking checklist we can align the feedback to?
- [ ] Is a recorded demo judged the same as a live one?
- [ ] Are Synthea and CHV fine as data sources?
- [ ] Would they rate our patient blind for the realism score?
- [ ] How long is the pitch, and in what format?
- [ ] What does the submission need (platform, video, repo)?

## Sources

Voice, turn-taking, cost

- [OpenAI: Advancing voice intelligence with new models in the API (GPT-Realtime-2, May 2026)](https://openai.com/index/advancing-voice-intelligence-with-new-models-in-the-api/)
- [OpenAI: Realtime conversations guide (manual responses, out-of-band, per-response instructions)](https://developers.openai.com/api/docs/guides/realtime-conversations)
- [OpenAI API pricing](https://developers.openai.com/api/docs/pricing)
- [OpenAI: Realtime and GPT-Live costs guide](https://developers.openai.com/api/docs/guides/realtime-costs)
- [OpenAI: GPT-Live-1.1 model page](https://developers.openai.com/api/docs/models/gpt-live-1.1)
- [OpenAI: Prompting GPT-Live](https://developers.openai.com/api/docs/guides/live-prompting)
- [OpenAI: How we built a realtime system for responsive voice AI (GPT-Live, Aug 2026)](https://openai.com/index/continuous-voice-interaction-with-gpt-live/)
- [turnprobe: turn detection on gpt-realtime-2.1 and gpt-live-1 (Sept 2026)](https://github.com/sahasrarjn/turnprobe)
- [Speko: The backchannel trap, 158 trials on gpt-realtime-2 (May 2026)](https://speko.com/blog/the-backchannel-trap)
- [InteractionBench, arXiv 2611.02430](https://arxiv.org/abs/2611.02430)
- [People Making Conversation, arXiv 2610.12802](https://arxiv.org/abs/2610.12802)
- [Google: Gemini API pricing (3.1 Flash Live Preview)](https://ai.google.dev/gemini-api/docs/pricing)
- [Daily: Smart Turn v3](https://www.daily.co/blog/announcing-smart-turn-v3-with-cpu-inference-in-just-12ms/)
- [LiveKit: Solving end-of-turn detection](https://livekit.com/blog/solving-end-of-turn-detection)
- [Twilio: A Guide to Core Latency in AI Voice Agents](https://www.twilio.com/en-us/blog/developers/best-practices/guide-core-latency-ai-voice-agents)
- [ElevenLabs: Eleven v3 audio tags](https://elevenlabs.io/blog/eleven-v3-audio-tags-expressing-emotional-context-in-speech)

Patient simulation and data

- [Patients With Personality (PWP), arXiv 2606.17441](https://arxiv.org/abs/2606.17441)
- [SAPS: State Aware Patient Simulator, arXiv 2403.08495](https://arxiv.org/abs/2403.08495)
- [PatientSim, Kyung et al., NeurIPS 2025](https://arxiv.org/abs/2505.17818)
- [Stratified multi-rater evaluation of virtual standardized patients, arXiv 2610.29312 (NeurIPS 2026)](https://arxiv.org/abs/2610.29312)
- [Korean OSCE history-taking dialogues dataset](https://huggingface.co/datasets/nwirandx/Korean-OSCE-history-taking-dialogues)
- [Synthea wiki](https://github.com/synthetichealth/synthea/wiki)
- [Open-access Consumer Health Vocabulary files](https://biomedinfo.smhs.gwu.edu/chv-files)
- [README lay-definition dataset, Yao et al. 2024](https://arxiv.org/abs/2312.15561)

Speaking like a patient

- [PriMock57: primary care mock consultations (Babylon, ACL 2022)](https://github.com/babylonhealth/primock57)
- [Patient-Ψ, Wang et al. 2024](https://arxiv.org/abs/2405.19660)
- [LLM-powered virtual patients, dialogue authenticity, JMIR Med Educ 2025](https://jmir.org/2025/1/e68486/PDF)
- [Multi-Stage Patient Role-Playing (MSPRP), arXiv 2601.10951](https://arxiv.org/abs/2601.10951)
- [MedJEx: medical jargon extraction, EMNLP 2022](https://aclanthology.org/2022.emnlp-main.805)

Evaluation and feedback

- [Holderried et al., LLM simulated patient with automated feedback, JMIR Med Educ 2024](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11364946/)
- [LLMs for medical OSCE assessment (UTSW), arXiv 2410.12858](https://arxiv.org/abs/2410.12858)
- [DischargeBench, arXiv 2609.20827](https://arxiv.org/abs/2609.20827)
- [MentalHospital / MentalEval, arXiv 2607.08257](https://arxiv.org/abs/2607.08257)
- [MedSimAI, arXiv 2503.05793](https://arxiv.org/abs/2503.05793)

Avatars

- [TalkingHead (met4citizen), GitHub](https://github.com/met4citizen/TalkingHead)
- [HeyGen: Introducing LiveAvatar](https://help.heygen.com/en/articles/12758516-introducing-liveavatar)
- [Anam: real-time avatar comparison (vendor-run)](https://anam.ai/compare)
- Avelios challenge slides (project files)

Some figures (PatientSim's ratings, DischargeBench, MedSimAI, avatar vendor numbers) come from search summaries of pages not read in full; treat them as indicative. All voice timings are dated single-network measurements, and hosted models change without notice.
