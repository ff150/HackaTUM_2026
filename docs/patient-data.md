# Patient data: how we build cases

*Deep dive on generating patient cases, written Sat 28 Nov after case 1 and two code reviews. The earlier plan is in [research.md](research.md) ("Patient data generation"); the case format in [cases/README.md](../cases/README.md).*

## TL;DR

- **A good case is mostly not text, it's structure:** atomic facts, evasive (never false) vague answers, the right negatives, and triggers that fire on real student questions and nowhere else. Case 1 showed that the triggers are the hard part: an independent review found ~40 wrong or missed unlocks in a hand-written case.
- **Approach:** an LLM drafts the case into our exact schema from a *clinical skeleton* taken from open data, then automatic checks run (schema, leaks, medication and timeline rules, jargon, and a trigger self-test against generated paraphrases), then H1 edits and a mentor signs off. Neither "LLM from scratch" nor "hand-written from scratch" scales to 3 good cases by Saturday night.
- **Best data:** see [Where to get data](#where-to-get-data). In short: a symptom/antecedent profile per disease for the medical core and the negatives, guideline pages for correctness, real consultation transcripts for how patients talk, a lay-vocabulary list against jargon.
- **Not:** fine-tuning, MIMIC (credentialing takes days and its licence restricts sending notes to a hosted LLM), copying OSCE cases from websites (copyright).

## What a case needs (from the judging criteria and case 1)

| Judged on | What the case data must provide | Lesson from case 1 |
| --- | --- | --- |
| Medical consistency | A coherent clinical core: onset, character, triggers, relief, radiation, duration; past history, medication that fits it, allergies, family and social history; real red flags | Medication and history must fit the diagnosis and each other; mentor check needed |
| No invented symptoms | **Negatives**: the symptoms that tell this diagnosis apart from its neighbours (for stable angina: rest pain, sweating, nausea, breathlessness at rest, palpitations, syncope). Leading questions target exactly these | The prompt says "no" only for the negatives; for anything else "not that I know of", so a locked true fact is never denied |
| Facts only when asked | **Atomic facts** with a vague and a full tier; triggers, topics and follow-ups per fact | The chest answer first also said "on the stairs" (another fact): feedback couldn't tell what the student asked. Vague answers must be evasive, not false ("Mostly the chest", not "Just the chest") |
| Facts only when asked | Triggers that fire on real phrasings and *not* on near misses | "Any heart problems?" unlocked the father's heart attack; "Do you exercise regularly?" unlocked the tablets; "What makes the pain worse?" unlocked nothing. Fixed only by testing against many real questions |
| Personality | Persona cards: HEXACO, humour, language level, style, voice, variants (downplayed / denied), volunteered facts | Example lines must not contain case facts (they're always in the prompt); a test now checks this |
| Sounds like a patient | Lay phrasing, short replies, fillers; 6–8 *real* patient lines per persona | Our example lines are still developer drafts |
| Communication feedback | Concerns and expectations, one sensitive fact behind empathy, a good question per fact | Empathy gate needs realistic empathy phrases and a release when empathy comes right after the question |

So "patient data" is really four kinds of data, from different places:

1. **Clinical core** (truth): per diagnosis, what is present, what is absent, what is dangerous.
2. **Disclosure structure**: tiers, triggers, topics, follow-ups, exclusions, good questions.
3. **Voice**: how patients actually phrase things, per persona.
4. **Test data**: student questions with the facts they should unlock (`eval/questions.json`), which also make the triggers correct.

## Approaches compared

| Approach | How | Good | Bad | Use for |
| --- | --- | --- | --- | --- |
| A. Hand-written (case 1) | H1 writes the JSON from a guideline and a teaching template | Credible, mentor-friendly | ~2–3 h per case; triggers miss real phrasings; little variety | Polishing, mentor fixes |
| B. LLM from scratch | Prompt: "write a case of X" into our schema | Fast | Plausible-sounding errors, generic stories, invented specifics; nothing to cite | Never on its own |
| C. LLM grounded in a clinical skeleton | Open data gives the symptom profile, negatives and red flags for X; the LLM only writes structure and lay text around it | Fast, consistent, citable ("symptom profile from dataset Y, checked by a mentor") | Needs the API key and a validation loop | **Main route for cases 2 and 3** |
| D. From real case reports | Published case reports turned into our schema | Real, detailed | Case reports are *unusual* presentations by nature – the opposite of a teaching case; licences often non-commercial | Inspiration for a hard case only |
| E. From a doctor's note (creator) | Paste a note → extractor → case file | Great demo of "history extraction" (an Avelios nice-to-have) | Notes lack the lay and disclosure layers | Teacher creator (extras) |

**Recommendation:** C as the pipeline, A as the final human pass, E later for the creator. Same pipeline serves the creator: the teacher's form is just another way to provide the skeleton.

## The pipeline

```
diagnosis + teaching goal                       (mentors: which 2–3 diseases?)
   │
   ▼
1. clinical skeleton  ── open data: symptom/antecedent profile, differential → negatives,
   │                     guideline: red flags, usual medication; optional synthetic record for age/meds
   ▼
2. LLM draft (structured outputs = our Pydantic schema, as JSON schema)
   │   facts with truth / vague / full / variants, topics, triggers, follow-ups, not_with,
   │   negatives, concerns, life story, 2 contrasting personas
   ▼
3. automatic checks (all exist or are small to add)
   │   • schema (cases.py)                       • leak test: no fact in example lines, story, openings
   │   • rules: meds fit the conditions, ages and dates add up, ≥1 red flag, negatives ∩ facts = ∅
   │   • jargon: vague/full answers against a lay-vocabulary list
   │   • trigger self-test: LLM writes 8–10 student phrasings per fact (+ near misses, small talk)
   │     → run the real controller → precision / recall per fact → fix triggers → repeat
   ▼
4. H1 edits (voice, story, real patient lines), mentor checks the truth
   ▼
5. commit: cases/<id>.json + its questions in eval/questions.json (pytest keeps them in sync)
```

Step 3's self-test is the important new piece. For case 1 we did it by hand with two reviewers; a script can do it for every case: it writes the phrasings to `eval/questions.json`, so every future change to a case is tested against them.

### Variety without breaking consistency

The research plan's "random seed per session" should vary only what can't contradict the medical core: persona, life-story details (names, job details, family), opening line, and *which secondary facts exist* (e.g. one of two plausible hobbies). Medical facts, negatives and red flags never vary. Not built yet; a `seed` on the session and a few `options` lists in the case file would do it (M2).

### Where ML actually fits

- **LLM, structured outputs:** drafting the case (step 2), writing student paraphrases (step 3), lay rewrites, later the creator's note extraction.
- **Embeddings:** trigger fallback when keywords miss a paraphrase (planned for M2; the self-test tells us whether we need it).
- **LLM judge:** a second opinion on medical plausibility, *after* the rules and *before* the mentor, never instead of the mentor.
- **Not this weekend:** training or fine-tuning anything.

## Where to get data

Checked source by source on 28 Nov 2026 (official pages, licence files). Everything in the first table may be sent to the OpenAI API and used commercially, with attribution where the licence asks for it.

### Use these

| Layer | Source | What we take from it | Licence | Access |
| --- | --- | --- | --- | --- |
| Clinical core, negatives, triggers | [DDXPlus](https://github.com/mila-iqia/ddxplus) (49 pathologies, 223 symptoms and risk factors, each with an English question) | Per diagnosis: present symptoms and antecedents; **negatives = symptoms of the neighbouring diagnoses that this patient lacks**; a ready student question per symptom (seed for triggers and the question bank) | CC BY 4.0 | Open download |
| Clinical core, structured cases | [AgentClinic](https://github.com/SamuelSchmidgall/AgentClinic) MedQA subset (215 OSCE-style JSON cases with review-of-systems negatives); [MediQ](https://github.com/stellalisy/mediQ) (cases split into atomic facts) | A case skeleton close to our schema; MediQ's atomic facts map to our facts | MIT / CC BY 4.0 (skip the NEJM subset: rights unclear) | Open |
| Medical correctness, red flags | [NHS.uk conditions](https://www.nhs.uk/conditions/) ("call 999 / urgent GP" sections), [MedlinePlus](https://medlineplus.gov/xml.html) health topics | Check facts and red flags; lay names of conditions | OGL v3.0 (attribution line required) / public domain | Open (NHS also via a free API key) |
| How patients talk | [PriMock57](https://github.com/babylonhealth/primock57) (57 mock GP consultations, audio + transcripts), [Fareez OSCE interviews](https://springernature.figshare.com/articles/dataset/Collection_of_simulated_medical_exams/16550013) (272 history-taking interviews), [ACI-Bench](https://github.com/wyim/aci-bench) (207 dialogues + notes) | Real patient lines with fillers and hedges for each persona's `example_lines`; dialogue + note pairs show how a fact turns into lay speech; Fareez gives 272 complete history-taking flows (student questions for the bank) | CC BY 4.0 / CC0 / CC BY 4.0 | Open |
| Background people | [Synthea](https://github.com/synthetichealth/synthea) | Plausible age, comorbidities, medication lists and timelines for the life story | Apache 2.0, data unrestricted | Open |
| Lay vocabulary | [Consumer Health Vocabulary](https://biomedinfo.smhs.gwu.edu/chv-files) | Medical term → lay term, with familiarity scores (jargon check) | No explicit licence ("open access"); 2011 | Guestbook download |
| Persona design (ideas, no data) | [PatientSim](https://arxiv.org/abs/2505.17818) axes (personality, CEFR, recall, confusion), [VeriSim](https://github.com/mohitmarvania/VeriSim) noise dimensions, AgentClinic's patient biases | Extra persona knobs beyond HEXACO | Ideas only | – |

### Avoid

| Source | Why |
| --- | --- |
| MIMIC-IV / -ED / -Note, PatientSim data | Credentialing takes 1–2+ weeks; the licence forbids sending the data through the OpenAI API |
| NICE guidance and CKS | Licence excludes AI use and creating material "informed by" CKS |
| Geeky Medics, OSCEstop | Terms forbid AI use / derivative works (Geeky Medics sells its own AI patient). Station *structure* as general inspiration only |
| MedDialog | Copyright stays with the scraped websites, which forbid copying |
| NoteChat, MedSynth | No licence stated |
| PMC-Patients, MedQA-CS | Non-commercial only (CC BY-NC-SA / CC BY-NC); fine for a research demo, not for anything Avelios ships |

### How we'd use them for case 2

1. Mentors name the diagnosis (say, migraine or renal colic).
2. DDXPlus gives the symptom profile and the neighbouring diagnoses → present facts and the negatives; its questions seed the triggers.
3. NHS.uk confirms red flags and typical treatment; Synthea suggests a fitting age, medication and comorbidity.
4. The LLM drafts the case into our schema (structured outputs), writing lay `vague` / `full` answers, the life story and two personas, with 6–8 real patient lines from PriMock57 / Fareez / ACI-Bench as style examples.
5. Checks and the trigger self-test, then H1 and a mentor.

Attribution goes in `cases/README.md` and the case file's `_comment` (e.g. "Symptom profile from DDXPlus, CC BY 4.0; red flags checked against NHS.uk, OGL v3.0").
