# Crosscheck

After the fixes below, the plan covers every must-have and every item Avelios listed. An independent review of the plan against the brief (Nov 27) found 5 critical flaws; all are fixed. The architecture review (Nov 28) then replaced three of the crosscheck's choices with stronger, evidence-backed ones; see "Superseded" below.

## Coverage of the brief

| Brief item | Where the plan covers it | Status |
| --- | --- | --- |
| **Must:** believable medical backstory | Package 3: hand-written cases from a public OSCE case, mentor-checked; life story, concerns and expectations in the case file | Covered |
| **Must:** English in and out | Packages 1–2: English pinned in the instructions and the transcription | Covered |
| **Must:** distinct personality with emotion in the voice | Package 2: two HEXACO personas per case with their own variants, voice, pace and emotion state; Package 4: blind listening test | Covered |
| **Must:** flowing conversation, facts only when asked | Package 2: disclosure controller (facts unlocked only when asked), negatives rule; Package 1: `server_vad` 0.8, barge-in truncation | Covered |
| **Must:** working demo (recorded or live) | Package 6: tagged demo build, two backup videos, judge mode, staging URL | Covered |
| **Judged:** naturalness | Latency at the ear, false barge-ins, jargon rate, in-character checks, style distance to PriMock57 | Covered |
| **Judged:** medical consistency | Controller (0 leaks by construction), negatives + leading-question bot, ledger, drift test, LLM judge with κ vs. human labels | Covered |
| **Judged:** personality | Same case, two HEXACO personas with different variants and concerns; listening test | Covered |
| **Judged:** demo that works | Package 6 | Covered |
| **Hard part:** latency | Package 1, from M0; honest target p50 ≤ 1.4 s, p95 ≤ 2.0 s at the ear | Covered |
| **Hard part:** selective disclosure | Disclosure controller; gating spike Sat 10:00 picks option B or C | Covered |
| **Hard part:** consistency at minute 15 | No truncation; revealed-facts ledger re-sent every turn; drift test at turn 5 vs. 35 | Covered |
| **Hard part:** turn-taking | `server_vad` 0.8, barge-in truncation, false barge-in count, voice bot runs with pauses and topic changes | Covered |
| **Hard part:** evaluation beyond one lucky run | 100 text + 20 voice bot runs; LLM judge checked against 50 hand-labelled turns (κ); 5–10 real interviews | Covered |
| **Early choice:** speak like a patient | CHV lay phrases, speak-like-a-patient pack (CEFR, style preset, PriMock57 lines, short replies, fillers), jargon rate | Covered |
| **Early choice:** keep the story straight | Read-only case file, controller, ledger, negatives, "never invent a number" | Covered |
| **Early choice:** measure latency | Package 1, M0 | Covered |
| **Early choice:** watch API costs | Usage logged from M0, cost check after 10 bot runs, $10 reserve | Covered |
| **Early choice:** plan for a loud room | Headsets Sat AM, echo and Wi-Fi tests, push-to-talk, text fallback, backup videos | Covered |
| **Early choice:** cut scope early | "Not building" list; extras only after M3, on a branch | Covered |
| **Nice:** history extraction, feedback | Package 5 (from the controller log) | Covered |
| **Nice:** teacher tool, avatar | Package 7, after M3 | Optional |
| Slide 3 mentions "breaking bad news" | Case 3 option in Package 3 | Team decides |

## Critical findings and fixes (Nov 27)

| # | Finding | Fix applied |
| --- | --- | --- |
| 1 | Scoring punished what Avelios asked for: a downplaying answer counted as a contradiction, a chatty persona volunteering a fact counted as a leak | Persona variants count as allowed answers; volunteered facts are unlocked from the start; the controller log makes leaks exact |
| 2 | Bulk tests ran in a different setup from the voice demo, and turn-taking was never tested | Bot runs use the same Realtime model and controller, plus 15–20 voice runs with generated student audio; GPT-Live optional |
| 3 | No rule for questions outside the case, so "Any sweating?" invites made-up symptoms | Negatives list and an unknown-question rule; a leading-question bot style measures it |
| 4 | Budget had no reserve and left out transcription | $10 reserve for Sunday, transcription line, 100 text runs, cost check after 10 runs, usage logged from M0 |
| 5 | M0 was overloaded and blocked on the API key | M0 cut down to repo, contracts, case-1 draft and a first voice call; option to prototype on a teammate's own key |

## Superseded by the architecture review (Nov 28)

| Crosscheck choice | Now | Why |
| --- | --- | --- |
| Semantic turn detection, low eagerness | `server_vad`, threshold 0.8 | Independent tests: semantic mode p90 3.3–8.7 s of silence ([turnprobe](https://github.com/sahasrarjn/turnprobe)) |
| Latency target p50 < 1 s | p50 ≤ 1.4 s, p95 ≤ 2.0 s, measured at the ear | Measured gpt-realtime-2.1 median is 1.38 s |
| Disclosure by prompt rules + stage-aware scoring | Disclosure controller: the model only sees facts the student asked for | "Non-oversharing by construction" ([PWP](https://arxiv.org/abs/2606.17441)) |
| Fully local scoring, LLM judge as plan B | Hybrid: exact checks locally, LLM judge for contradictions and invented facts, κ vs. 50 human-labelled turns | Small NLI / NER models miss lay, question-dependent replies |

## Other improvements applied

- **Consistency at minute 15:** no truncation; revealed-facts ledger re-sent every turn; notes added as conversation items, never by changing instructions mid-talk.
- **Realism:** concerns and expectations, one sensitive fact that needs an empathic remark, confusion at jargon, an exam-request rule, and a speak-like-a-patient pack with real PriMock57 lines.
- **Credible metrics:** judge κ against hand labels; 10 planted errors; 5–10 real interviews next to the bot numbers.
- **Demo safety:** tagged demo build and backup video at M2, a second video at M3, a judge-mode question card, headsets, echo and Wi-Fi tests, staging URL.
- **Deployment:** same pipeline as MontessoriSP on a 4 GB server; trigger matcher via ONNX; batch work on laptops.
- **Reproducible:** fixed seed for the demo and the tests.
- **Feedback tone:** strengths first, because students arrive nervous.
- **Workload:** T2 carried the most; the bot runner, dashboard and deploy moved to T1.

## Open choices for the team

- [ ] Prototype tonight on a teammate's own key (with a small spend limit) if the Avelios key hasn't arrived?
- [ ] Case 3: a "breaking bad news" follow-up of case 1 (strongest emotion demo), or a third history case?
- [ ] Demo on gpt-realtime-2.1 or stay on mini? Decide at M2 by listening to both.
- [x] Scoring: hybrid with an LLM judge validated by κ (decided in the architecture review; ask the mentors whether a judge is acceptable).
