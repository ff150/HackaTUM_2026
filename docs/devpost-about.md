## Inspiration

Medical students learn to take a patient's history early, but they rarely get to practise it.

- Trained actors are expensive and hard to book.
- Practising on classmates doesn't work: they tell you everything at once.

Real patients are different. They only answer what you ask. And every patient is a person: one jokes it off, one is scared, one insists it's "only a cold".

Avelios asked for a virtual patient that behaves like that. So we built one.

## What it does

**VIP – Virtual Interview Patient** is a patient you can call. You take the history by voice, like in a GP appointment.

- **7 cases, 20 personalities.** Angina, pulmonary embolism, reflux, pneumonia, atrial fibrillation, migraine and panic disorder, each played by 2–3 different personalities.
- **The patient only says what you ask.** Ask in general, get a vague answer. Ask specifically, get the full answer.
  - *"Do you smoke?"* → "Not any more."
  - *"Have you ever smoked?"* → "Fifteen a day for thirty years. I stopped twenty years ago."
- **Red flags and worries stay hidden** until you ask the right question, or show some empathy.
- **Feedback after every call:**
  - a score out of 100 (history, diagnosis, communication)
  - every fact you missed, with the question that would have found it
  - an optional AI coach that quotes your own words

## How we built it

**1. Patient data**

- **Only openly licensed sources:**
  - **[NHS.uk](https://www.nhs.uk/conditions/)** condition pages ([Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/)): symptoms, red flags, risk factors, how long attacks last.
  - **[GOV.UK](https://www.gov.uk/angina-and-driving)** (Open Government Licence v3.0): everyday rules patients worry about, like angina and driving.
  - **[DDXPlus](https://github.com/mila-iqia/ddxplus)** (Mila, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)): synthetic patient profiles, for which symptoms go together and which are absent.
  - **[PriMock57](https://github.com/babylonhealth/primock57)** (Babylon Health, CC BY 4.0): recorded mock GP consultations. Real patient sentences, used word for word as speaking examples for the voices.
  - The **Avelios** challenge case.
- **Attribution built in:** every case file lists its sources with links and licences, and the app shows them for each patient.
- **Each fact is written three ways**, in lay words: the truth (for scoring), a full answer and a vague answer. It also has the phrases that unlock it, a red-flag mark where it matters, and the symptoms the patient doesn't have.
- **An everyday story** around the medicine: a job, a family, a normal reason to come in today, and times said the way people say them ("four days or so").
- **Checked:** a medical cross-check of every case, and a test that makes sure the real patient sentences never give away a case fact.

**2. Personalities**

- Six HEXACO personality traits per persona (honesty, emotionality, extraversion, agreeableness, conscientiousness, openness), following the method of the paper [*Patients with Personality*](https://arxiv.org/abs/2606.17441).
- Plus humour, speaking style, language level and a voice.
- Kept separate from the medicine, so one case can be played by many different people.

**3. Selective disclosure**

- A rule-based controller on our server checks every question and unlocks only the facts that were asked for.
- Only unlocked facts reach the AI voice. The rest never leaves the server.

**4. Two ways to talk**

- **Live call:** one WebRTC call to OpenAI's Realtime speech-to-speech model. Natural, fast, and you can interrupt.
- **Turn by turn:** we transcribe the question and look it up in a bank of approved answers (Qdrant with embeddings + BM25, safety checks, and a cross-encoder that would rather miss than guess). A match is spoken directly; anything else goes to the AI model.

**5. The rest**

- FastAPI backend, React + TypeScript frontend, works on a phone.
- A budget ledger that reserves every paid call before it happens.
- 250+ automated tests, and a bot that runs several spoken interviews at once.

## Challenges we ran into

- **AI wants to help.** Give a model the whole case and it tells you everything. We moved the decision about what to reveal out of the AI and into fixed rules.
- **Fast vs natural.** The live call answers in about 2 seconds. Our first turn-by-turn version took 5–7. Timing every step, we found a whole second lost just closing a connection.
- **Two systems, two opinions.** At first the answer bank and the controller disagreed: the patient said "a bit hot and cold" while the score credited a 38.6 °C fever. Now the controller decides, and the bank only provides the words.
- **Believable, not textbook.** Real patients say "four days or so", mention allergies only when asked, and come in because their daughter nagged them. The diagnosis still has to be findable.

## Accomplishments that we're proud of

- 7 cases and 20 personalities, built on licensed medical sources.
- Selective disclosure that holds: in 51 automated spoken turns, every question unlocked exactly the facts it should.
- One patient, three personalities, identical medicine.
- Approved answers in about 3–4 seconds for about $0.001 each. A 17-question interview costs 6–9 cents.
- The answer bank gave no wrong answer on 103 trick questions.

## What we learned

- Put fixed rules around the AI where correctness matters. Let the AI do what it's good at: sounding human.
- Personality and medicine are separate problems. Keep them apart.
- Measure speed step by step. The biggest delays were not where we expected.
- For medical answers, "I don't know" is cheap and a wrong answer is dangerous.

## What's next for Avelios Penguins

- **Faster:** live transcription and pre-recorded answers, to reply in under a second.
- **More cases,** reviewed by doctors and educators.
- **German** and other languages.
- **Scoring against real OSCE checklists.**
