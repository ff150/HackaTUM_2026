# Crosscheck

After the fixes below, the plan covers every must-have and every item Avelios listed. An independent review of the plan against the brief found 5 critical flaws: scoring that punished what Avelios asked for, testing a different system from the demo, no budget reserve, an overloaded first milestone, and no rules against invented symptoms. All are now fixed in the Plan and Work plan tabs.

## Coverage of the brief

| Brief item | Where the plan covers it | Status |
| --- | --- | --- |
| **Must:** believable medical backstory | Package 3: hand-written cases from a public OSCE case, mentor-checked; life story, concerns and expectations in the case file | Covered |
| **Must:** English in and out | Packages 1–2: English pinned in the instructions and the transcription | Covered |
| **Must:** distinct personality with emotion in the voice | Package 2: two personas per case with their own voice, style, concerns and emotional arc; Package 4: blind listening test | Covered |
| **Must:** flowing conversation, facts only when asked | Package 2: disclosure stages, volunteer list, negatives; Package 1: semantic turn detection, interruptions | Covered |
| **Must:** working demo (recorded or live) | Package 6: tagged demo build, two backup videos, judge mode | Covered |
| **Judged:** naturalness | Latency from the real end of speech, false barge-ins, jargon rate, in-character checks | Covered |
| **Judged:** medical consistency | Stage-aware scoring, negatives + leading-question bot, drift test, check against hand labels | Covered |
| **Judged:** personality | Same case, two personas with different concerns and arcs; listening test | Covered |
| **Judged:** demo that works | Package 6 | Covered |
| **Hard part:** latency | Package 1, from M0 | Covered |
| **Hard part:** selective disclosure | Package 2 (M1) + stage-aware leak and recall scores | Covered |
| **Hard part:** consistency at minute 15 | No context cut below \~30K tokens; drift test at turn 5 vs. 35; notes added as conversation items | Covered |
| **Hard part:** turn-taking | Semantic turn detection (low eagerness), false barge-in count, voice bot runs with pauses and topic changes | Covered |
| **Hard part:** evaluation beyond one lucky run | 100 text + 20 voice bot runs; scores checked against 50 hand-labelled turns | Covered |
| **Early choice:** speak like a patient | CHV lay phrases, jargon rate, confusion when the student uses jargon | Covered |
| **Early choice:** keep the story straight | Read-only case file, negatives, unknown-question rule | Covered |
| **Early choice:** measure latency | Package 1, M0 | Covered |
| **Early choice:** watch API costs | Usage logged from M0, cost check after 10 bot runs, $10 reserve | Covered |
| **Early choice:** plan for a loud room | Headsets Sat AM, echo and Wi-Fi tests, push-to-talk, text fallback, backup videos | Covered |
| **Early choice:** cut scope early | "Not building" list; extras only after M3, on a branch | Covered |
| **Nice:** history extraction, feedback | Package 5 | Covered |
| **Nice:** teacher tool, avatar | Package 7, after M3 | Optional |
| Slide 3 mentions "breaking bad news" | Case 3 option in Package 3 | Team decides |

## Critical findings and fixes

| # | Finding | Fix applied |
| --- | --- | --- |
| 1 | Scoring punished what Avelios asked for: a downplaying answer ("now and then") counted as a contradiction, and a chatty persona volunteering a fact counted as a leak | Stage-aware scoring: each reply is checked against the answers allowed at that moment; each persona has a list of facts it may volunteer; numbers are checked only after full disclosure |
| 2 | Bulk tests ran in a different setup from the voice demo, and turn-taking was never tested | Bot runs use the same Realtime model and prompt (text over WebSocket), plus 15–20 voice runs with generated student audio; GPT-Live moved to optional |
| 3 | No rule for questions outside the case, so "Any sweating?" invites made-up symptoms | Negatives list and an unknown-question rule in the case file; a leading-question bot style measures it |
| 4 | Budget had no reserve and left out transcription; 300 bot runs could exceed the cap if caching fails | $10 reserve for Sunday, transcription line added, 100 text runs, cost check after 10 runs, usage logged from M0 |
| 5 | Tonight's M0 was overloaded and blocked on the API key | M0 cut down to repo, contracts, case-1 draft and a first voice call; GPT-Live test dropped; option to prototype on a teammate's own key |

## Other improvements applied

- **Consistency at minute 15:** the old context cap would have cut early turns. Now there is no cap below \~30K tokens (a 15-minute talk is \~15–20K), and notes are added as conversation items, not instruction changes.
- **Turn-taking:** latency is measured from the real end of speech; semantic turn detection with low eagerness; false barge-ins counted.
- **Realism:** concerns and expectations, one sensitive fact that needs an empathic remark, confusion at jargon, and a rule for exam requests ("Can I listen to your chest?").
- **Credible metrics:** checked against 50 hand-labelled turns. The heavy local models (NLI, medical entity recogniser, emotion and persona classifiers) are now optional; a blind listening test replaces the persona classifier.
- **Demo safety:** tagged demo build and backup video at M2, a second video at M3, a judge-mode question card, headsets, echo and Wi-Fi tests.
- **Less code:** voice built on the OpenAI Agents SDK, which handles WebRTC, interruptions and history.
- **Sequencing:** question bank tagged by topic so it works for every case; case-1 facts frozen Sat 09:00 and mentor-checked by 11:00.
- **Reproducible:** fixed seed for the demo and the tests.
- **Feedback tone:** strengths first, because students arrive nervous.
- **Scope:** a "Not building" list; model names made consistent (gpt-realtime-2.1).
- **Workload:** packages 2 and 4 are the heaviest; split them across both technical people.

## Open choices for the team

- [ ] Prototype tonight on a teammate's own key (with a small spend limit) if the Avelios key hasn't arrived?
- [ ] Case 3: a "breaking bad news" follow-up of case 1 (strongest emotion demo), or a third history case?
- [ ] Scoring: stay fully local, or allow a cheap LLM judge if local scores disagree with the hand labels? The reviewer leans to the judge; the plan keeps it as plan B.
- [ ] Demo on gpt-realtime-2.1 or stay on mini? Decide at M2 by listening to both.
