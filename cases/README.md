# Writing a case file

One JSON file per case, named `<id>.json`. The backend validates it on every session start, and `pytest` validates every file here, so a typo fails loudly instead of being silently ignored. Keys starting with `_` are comments.

Check your file and read the prompt the patient will get:

```powershell
cd backend
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m app.prompt chest_pain_driver --persona downplayer --mode controller
```

## Where every piece comes from (required)

Every case says where its data came from; validation and `pytest` reject anything unsourced.

- `sources`: one entry per source: `id`, `name`, `url`, `licence`, `used_for` (one line). Declare only what you actually used. The app shows names and licences under the case picker (CC BY and OGL require attribution).
- `provenance`: which sources the case-level fields come from (`life_story` and `negatives` required; `diagnosis`, `setting` optional).
- `sources` on every **fact** and every **persona**: source ids, optionally with where in it: `"ddxplus:E_220"`, `"nhs_pe:999"`.
- Every **example line** is `{"text": …, "source": …}` with the exact place: `"primock57:day4_consultation01_patient.TextGrid#40"` (transcript file and interval), `"aci_bench:data/challenge_data/valid.csv#D2N070:27"`. Copy patient lines verbatim; mark a shortened line `(excerpt)`.
- What we write ourselves (names, life stories, wording, clinical choices) cites `vip_team` and is fictional; say so.
- Source extracts live in `data/sources/` (DDXPlus codes and questions, NHS summaries). Approved sources and their licences: [docs/patient-data.md](../docs/patient-data.md#where-to-get-data).

Example lines must still contain no case facts and nothing that contradicts the persona (a divorced patient can't say "my wife…"). If the transcripts have no fitting line, use fewer lines rather than inventing them.

## Case

| Field | Meaning |
| --- | --- |
| `id`, `title`, `diagnosis`, `setting` | `id` must match the file name. `diagnosis` is never told to the patient. |
| `diagnosis_accepts`, `diagnosis_close`, `diagnosis_not` | Scoring the student's ranked diagnosis on the feedback screen: names that count as correct, names worth half, and words that turn a correct-looking answer into a close one ("unstable" angina). Same phrase syntax as triggers. See [docs/feedback.md](../docs/feedback.md). |
| `life_story` | Who the patient is: job, family, home. Used for small talk. Keep symptoms out of it. |
| `negatives` | Symptoms the patient does **not** have. Asked about them, he says no, even to a leading question. |
| `personas` | One or more personalities for the same case (the first is the default). |
| `facts` | Everything the patient knows about his health (below). |
| `follow_ups` | Optional. Generic follow-up phrases ("how many", "tell me more"); the default list is in `backend/app/cases.py`. |
| `empathy_phrases` | Optional. What counts as an empathic remark ("that sounds", "I understand"). |
| `small_talk` | Optional. Words that always mean the student changed the subject ("children", "work"); see below. |

## Fact

| Field | Meaning |
| --- | --- |
| `id`, `label` | `label` is how the patient thinks of the topic ("smoking", "your family's health"). |
| `category` | One of `presenting_complaint`, `history_present_illness`, `past_history`, `medication`, `allergies`, `family_history`, `social_history`, `systems_review`, `ideas_concerns_expectations`. Feedback groups facts by this. |
| `truth` | The medical ground truth. Never spoken; used by scoring. |
| `vague` | First answer to a general question ("Now and then."). Always in the prompt, so make it **evasive, not false**: "Mostly the chest" rather than "Just the chest" when it does spread; otherwise the patient contradicts himself once the full answer unlocks. |
| `full` | The real answer once the student asks specifically ("Twenty a day. Thirty years."). Keep facts **atomic**: one fact's full answer shouldn't contain another fact (the chest answer doesn't say what brings it on), or the feedback can't tell what the student actually asked. The same goes for `life_story` and opening lines. |
| `variants` | Other versions of `full` a persona can use instead, e.g. `downplayed`, `denied`. |
| `reveal` | `only_if_asked` (default): needs a trigger or a follow-up. `on_topic`: unlocks as soon as a topic word comes up. `volunteer`: known from the start. |
| `topics` | Words meaning "we are talking about this" (`"smok*"` matches smoke, smoker, smoking). A topic alone never unlocks an `only_if_asked` fact, so topics can be broad. |
| `triggers` | Phrases that ask for the detail on their own ("blood pressure", "spread*", `"make* ... worse"`). Keep them specific: a trigger fires in any question, so "regularly" would unlock the tablets on "Do you exercise regularly?", and "heart attack" would unlock the father's history on "Have you ever had a heart attack?". Generic words belong in `follow_ups`. |
| `follow_ups` | Extra follow-ups for this fact, on top of the case's list ("how many", "how long", ...). |
| `default_follow_ups` | `false`: only this fact's own `follow_ups` count. Use it for facts that share their topic with others (what brings the pain on shouldn't unlock on "How long have you had the pain?"). |
| `not_with` | Words that rule this fact out ("water", "coffee" for alcohol; "breath" for pain at rest). |
| `needs_empathy` | Sensitive fact: unlocks only after the student said something empathic. |
| `red_flag` | Missing it is shown first in the feedback. |
| `good_question` | Shown in the feedback when the student missed the fact. |

## How the controller unlocks a fact (M1)

For each question, a locked fact unlocks if none of its `not_with` words is in the question and:

1. one of its `triggers` is in the question, or
2. it is `on_topic` and one of its `topics` is in the question, or
3. a follow-up phrase ("how many") is in the same part of the question as one of the fact's topics. Questions are split at commas, full stops, question marks and "and / but / or", so "How long have you had the chest pain, and do you smoke?" asks about the pain's duration, not how long he has smoked. A part without a topic continues the part before it ("Do you smoke? How many a day?").
4. **Bare follow-ups** continue the conversation. A question made only of small words ("How many a day?", "Since when?", "Do you take them regularly?") has no subject of its own, so it uses the topics of the previous question and of the patient's last reply. With neither, its subject is the presenting complaint, and only the complaint's own follow-ups count ("Since when?" works; "How many?" doesn't). Any other word ("grandchildren", "van", "coffee") means the student moved on, so "Do you smoke?" then "How many grandchildren do you have?" unlocks nothing. The list of small words is `FUNCTION_WORDS` in `backend/app/controller.py`; `small_talk` words always count as a new subject.

`needs_empathy` facts also need an empathic remark: before the question, or within the next two turns ("Anything you're worried about?" ... "I'm sorry, that sounds stressful." releases it). Once unlocked, a fact stays unlocked.

Matching ignores case and punctuation, and possessives (`dad's` matches `dad`). A word also matches its plural and -ed / -ing forms; `word*` matches any ending; `...` in a phrase allows up to three words in between (`"make* ... worse"` matches "makes the pain worse").

The patient gets an unlocked fact as a private note: if the latest question touches that topic in any words ("any pain", "anything wrong", "how is it"), she tells it and never denies it; if the question is about something else, she keeps it. So a wrong unlock usually isn't spoken, but it still counts as "asked" in the feedback: keep triggers tight. `vague` answers must stay evasive, never a denial, because before the unlock that is what she says.

Every question in `eval/questions.json` lists the facts it must unlock, and `pytest` checks them. When you change triggers, run the tests; when a real student's question unlocks the wrong thing, add it there first.

## Persona

| Field | Meaning |
| --- | --- |
| `hexaco` | `low` / `medium` / `high` for honesty, emotionality, extraversion, agreeableness, conscientiousness, openness. Each level adds one line to the prompt (`backend/app/prompt.py`). |
| `humour`, `cefr`, `style` | Humour `none` / `dry` / `playful`; language level `A2`–`C1`; style `plain`, `reserved`, `verbose`, `upset`, `tangent`, `pleasing`. |
| `voice` | OpenAI voice (`cedar`, `marin`, `ash`, ...). `VOICE` in `backend/.env` overrides it for every persona. |
| `speaking_style`, `opening_line` | One paragraph on how he talks; his answer to "What brings you in?". |
| `example_lines` | 6–8 real patient lines in this voice (pick them from PriMock57). **No case facts in them**: they are always in the prompt, so a fact here leaks. A test checks this. |
| `volunteers` | Fact ids this persona brings up unprompted (a chatty or anxious patient). |
| `fact_variants` | `{"smoking": "downplayed"}`: this persona says that variant instead of `full`. |
