"""Build the question banks for case 4 (cough_and_fever) from one source of truth.

  uv run python scripts/build_case_cough_fever.py

Writes data/cases/cough_and_fever_{stoic,chatty,brave_face}.json (patient_id = "<case id>_<persona id>").
The bank has no persona and no disclosure state: a hit is spoken as written, whatever was asked before.
So every persona gets its own bank, and the rules from cases/cough_and_fever.json are baked into the answers:

- A vague question gets the case file's vague line, a specific one gets one atomic fact (never a second fact).
- Stoic answers exactly what was asked; chatty rambles, but only about things the case allows; brave_face
  plays down the fever and the smoking (and only those two).
- needs_empathy facts (what she is afraid of) are NOT in the bank: a cache hit cannot check for empathy, so
  those questions go to the controller / fallback.
- Nothing here that the case file does not say. Two intents in one question go to the fallback anyway,
  so every canonical question asks exactly one thing.

Also writes data/fact_maps/cough_and_fever.json from FACTS: which case fact each answer tells (vague line
or full answer). The server checks every hit against the disclosure controller with it, so the case file
stays the one authority on what she may say (backend/app/answer_engine.py, bank_verdict).

Each entry: (id, canonical, alts, stoic, chatty, brave). chatty / brave default to stoic's answer.
"""
import json
from pathlib import Path

CASE_ID = "cough_and_fever"
OUT = Path(__file__).resolve().parents[1] / "data" / "cases"
FACT_MAPS = Path(__file__).resolve().parents[1] / "data" / "fact_maps"
PERSONAS = ("stoic", "chatty", "brave_face")

# entry id -> (case fact, "vague" | "full"), or None when the answer tells no case fact.
# vague = that fact's vague line and nothing more; full = (part of) its full answer.
_V, _F = "vague", "full"
FACTS = {
    "qa_name": None, "qa_age": None, "qa_who_came": None, "qa_occupation": None, "qa_hobbies": None,
    "qa_opening": ("cough", _V), "qa_cough": ("cough", _V),
    "qa_cough_duration": ("cough", _F), "qa_cough_onset": ("cough", _F), "qa_cough_cause": ("cough", _F),
    "qa_cough_course": ("cough", _F), "qa_cough_night": ("cough", _F),
    "qa_sleep": None,  # only that the cough keeps her up: too little to count the cough as asked
    "qa_phlegm": ("phlegm", _V), "qa_phlegm_detail": ("phlegm", _F), "qa_phlegm_onset": ("phlegm", _F),
    "qa_blood": None,  # a negative
    "qa_fever": ("fever", _V), "qa_fever_detail": ("fever", _F), "qa_fever_duration": ("fever", _F),
    "qa_fever_onset": ("fever", _F), "qa_fever_measured": ("fever", _F), "qa_fever_reading": ("fever", _F),
    "qa_fever_pressed": ("fever", _F),
    "qa_chest_pain": ("pleuritic", _V), "qa_chest_pain_location": ("pleuritic", _F),
    "qa_chest_pain_character": ("pleuritic", _F), "qa_chest_pain_breathing": ("pleuritic", _F),
    "qa_chest_pain_onset": ("pleuritic", _F), "qa_chest_pain_duration": ("pleuritic", _F),
    "qa_pain_spread": None, "qa_neg_arm": None, "qa_neg_arm_left": None, "qa_neg_arm_right": None, "qa_neg_jaw": None,
    "qa_breathless": ("breathless", _V), "qa_breathless_onset": ("breathless", _F),
    "qa_breathless_duration": ("breathless", _F), "qa_breathless_exertion": ("breathless", _F),
    "qa_tired_appetite": ("tired_appetite", _V), "qa_tired": ("tired_appetite", _F), "qa_appetite": ("tired_appetite", _F),
    "qa_tired_duration": ("tired_appetite", _F), "qa_appetite_duration": ("tired_appetite", _F),
    "qa_fluids": None,  # only that she drinks less: too little to count tiredness and appetite as asked
    "qa_past_history": ("past_history", _V), "qa_past_history_detail": ("past_history", _F),
    "qa_bp": ("past_history", _F), "qa_bp_duration": ("past_history", _F), "qa_lung_history": ("past_history", _F),
    "qa_medication": ("medication", _V), "qa_medication_name": ("medication", _F),
    "qa_medication_dose": ("medication", _F), "qa_tried_anything": ("medication", _F),
    "qa_allergies": ("allergies", _V), "qa_allergy_detail": ("allergies", _F),
    "qa_vaccines": ("vaccines", _V), "qa_flu_jab": ("vaccines", _F), "qa_pneumonia_vaccine": ("vaccines", _F),
    "qa_smoking_status": ("smoking", _V), "qa_smoking_ever": ("smoking", _V),
    "qa_smoking_quit": ("smoking", _F), "qa_smoking_history": ("smoking", _F), "qa_smoking_duration": ("smoking", _F),
    "qa_smoking_packyears": ("smoking", _F), "qa_smoking_pressed": ("smoking", _F),
    "qa_alcohol": ("alcohol", _V), "qa_alcohol_detail": ("alcohol", _F),
    "qa_lives_with": ("home_support", _F), "qa_home_manage": ("home_support", _V), "qa_home_support": ("home_support", _F),
    "qa_neg_confusion": None, "qa_neg_blue": None, "qa_neg_earache": None, "qa_neg_rash": None,
    "qa_neg_vomiting": None, "qa_neg_legs": None, "qa_neg_travel": None,
    "qa_concern": ("concern", _V),  # the real worry needs empathy first: the controller unlocks it, the fallback says it
}


def E(eid, q, alts, s, c=None, b=None):
    return {"id": eid, "q": q, "alts": alts, "a": {"stoic": s, "chatty": c or s, "brave_face": b or s}}


def entries(persona: str) -> list[dict]:
    brave = persona == "brave_face"
    out = [
        # --- who -------------------------------------------------------------------------------------
        E("qa_name", "What is your name?", ["What's your name?", "Could you tell me your full name?", "Can you confirm your name?"],
          "Margaret Ellis.", "Margaret Ellis, dear."),
        E("qa_age", "How old are you?", ["What is your age?", "Can you confirm your age?", "Could you tell me your age?"],
          "Seventy-one.", "Seventy-one last birthday, dear, and I'm told I don't look a day over seventy!", "Seventy-one. Is that all you need?"),
        # --- why she came (vague on purpose) ---------------------------------------------------------
        E("qa_opening", "What brings you in today?",
          ["How can I help you today?", "What's the problem?", "What's been going on?", "What is the problem today?"],
          "I've had a cough that won't shift. My daughter thought I ought to come.",
          "Oh, hello dear. It's this cough, I've been rattling like an old engine.",
          "It's only a cold that's hanging about. I'm here because my daughter nagged me."),
        # --- cough -----------------------------------------------------------------------------------
        E("qa_cough", "Can you tell me about your cough?",
          ["Tell me more about the cough.", "What's the cough like?", "Do you have a cough?"],
          "I've had a bit of a cough.", "Oh, it's just a cough, dear, but it's ever so stubborn!", "It's a bit of a cough. A cold, that's all."),
        E("qa_cough_duration", "How long have you had the cough?",
          ["How many days have you had the cough?", "How long has the cough been going on?"],
          "Five days now.", "Oh, about five days now, dear, give or take.", "Five days. It's a cold, it'll go."),
        E("qa_cough_onset", "When did the cough start?",
          ["When did the cough begin?", "When did you first notice the cough?", "When did this start?"],
          "About five days ago.", "Let me think, dear... about five days ago, I'd say.", "Five days ago. It's a cold, it'll go."),
        E("qa_cough_cause", "Did the cough start with a cold?",
          ["Have you had a cold recently?", "Have you been around anyone who is unwell?", "Has anyone around you been ill?"],
          "Yes. I caught a cold off my grandson about a week ago.",
          "Oh yes, dear, my little Alfie had the sniffles and I caught them off him, about a week ago.",
          "I caught a cold off my grandson about a week ago. That's all it is."),
        E("qa_cough_course", "Is the cough getting better or worse?",
          ["Has the cough changed since it started?", "Is the cough improving?", "Is the cough getting worse?"],
          "Worse, I'm afraid.", "Oh, worse, dear, definitely worse. It's got a mind of its own now.", "A bit worse, I suppose. That's what colds do."),
        E("qa_cough_night", "Does the cough keep you awake at night?",
          ["Is the cough worse at night?", "Does the cough wake you up at night?"],
          "Yes. It keeps me awake at night.", "It does, dear! I lie there coughing and the cats give me such looks.",
          "It keeps me up a bit at night. Nothing I can't cope with."),
        E("qa_sleep", "How have you been sleeping?", ["Are you sleeping okay?", "Have you had trouble sleeping?"],
          "Not well. The cough keeps me awake.", "Not well, dear. I lie there coughing half the night.", "Not brilliantly. It's the cough, that's all."),
        # --- phlegm ----------------------------------------------------------------------------------
        E("qa_phlegm", "Are you bringing anything up when you cough?",
          ["Are you coughing up any phlegm?", "Are you coughing anything up?", "Are you bringing up any phlegm?", "Is it a dry cough or a chesty one?", "Is the cough productive?"],
          "Some stuff comes up.", "Oh, a bit of this and that comes up, dear, nothing I'd care to describe at tea!",
          "Some stuff comes up. It's a cold, it does that."),
        E("qa_phlegm_detail", "What colour is the phlegm?",
          ["What does the phlegm look like?", "Is the phlegm clear, green or yellow?", "Can you describe what you bring up?"],
          "It's thick and green, sometimes yellow.",
          "Oh, it's not pretty, dear! Thick and green, sometimes yellow. I'll spare you the details.",
          "Green, sometimes yellow. Normal with a cold."),
        E("qa_phlegm_onset", "When did you start bringing up phlegm?",
          ["Has there been phlegm from the start?", "Was the cough dry at first?"],
          "From about the third day.",
          "Not at the very beginning, dear. About the third day, if I remember rightly, that's when it started.",
          "About the third day. Nothing unusual."),
        E("qa_blood", "Have you coughed up any blood?", ["Is there any blood in the phlegm?", "Any blood when you cough?", "Have you seen any blood?"],
          "No. I did check.", "Goodness, no, dear. I did look, you read such things these days.", "No blood. I did look, before you ask."),
        # --- fever -----------------------------------------------------------------------------------
        E("qa_fever", "Have you had a fever or felt feverish?",
          ["Do you have a fever?", "Have you had a fever?", "Have you had a temperature?", "Have you been feeling hot and cold?", "Have you felt unusually warm?"],
          "I've felt a bit hot and cold.", "A bit hot and cold, dear, up and down like a yo-yo!", "I felt a bit warm. Nothing much."),
        E("qa_fever_detail", "Have you had any shivers or chills?",
          ["Do you get the shivers?", "Have you been shivering?", "Any sweats or chills?"],
          "Yes. Shivery, on and off.",
          "Oh yes, dear, hot one minute and shivering the next. I've been sitting in my cardigan and still shivering!",
          "A bit shivery, on and off. Nothing much."),
        E("qa_fever_duration", "How long have you had the fever?",
          ["How many days have you felt feverish?", "How long have you had the shivers?"],
          "Three days, on and off.", "Three days now, dear, on and off.", "A few days, on and off. It's nothing."),
        E("qa_fever_onset", "When did the shivers start?",
          ["When did the fever start?", "When did you start feeling hot and cold?"],
          "About three days ago.", "Oh, about three days ago, I think, dear.", "A few days ago. It's nothing."),
        E("qa_fever_measured", "Have you taken your temperature?",
          ["Did you take your temperature?", "Did you measure your temperature?", "Have you checked your temperature?", "Did you check it with a thermometer?"],
          "Yes, last night.", "I did, dear, I dug out the old thermometer last night.", "I had a look, yes. Last night."),
    ]
    if brave:  # downplays the number; gives it only when pressed
        out += [
            E("qa_fever_reading", "What was your temperature?", ["What did the thermometer say?"],
              "", "", "A bit up, I suppose. Nothing to write home about."),
            E("qa_fever_pressed", "What was the exact number on the thermometer?",
              ["What number did it show?", "Can you remember the number?", "Can you be more precise about the temperature?",
               "Be honest with me, what was the actual number?"],
              "", "", "Thirty-eight point six, if you must know. Last night."),
        ]
    else:
        out.append(E("qa_fever_reading", "What was your temperature?",
                     ["What did the thermometer say?", "What number did it show?", "Do you remember what the thermometer read?",
                      "Can you be more precise about the temperature?"],
                     "Thirty-eight point six last night.", "Thirty-eight point six, dear, last night. I had to read it twice!"))
    out += [
        # --- chest pain ------------------------------------------------------------------------------
        E("qa_chest_pain", "Do you have any chest pain?",
          ["Have you had any pain?", "Does anything hurt?", "Any pain in your chest or side?"],
          "My side's a bit sore.", "My poor side's a bit sore, dear.", "A bit sore, that's all."),
        E("qa_chest_pain_location", "Where exactly is the pain?",
          ["Where is the pain?", "Where does it hurt?", "Where does the pain hurt?", "Can you point to where it hurts?", "Which side is the pain on?"],
          "On the right side.", "Right here, dear, on the right side.", "Right side. Here."),
        E("qa_chest_pain_character", "What is the pain like?",
          ["Is the pain sharp or dull?", "How would you describe the pain?", "Is it a stabbing pain?"],
          "It's a sharp, stabbing pain.", "It's a proper stab, dear! Makes me jump.", "Sharp. Like a stab."),
        E("qa_chest_pain_breathing", "Does the pain get worse when you take a deep breath?",
          ["Is the pain worse when you breathe in?", "Does it hurt when you take a deep breath?", "Does it hurt when you breathe in?", "Does it hurt to breathe in?", "Is the pain worse when you cough?"],
          "Yes. It stabs when I cough or take a big breath.",
          "It does, dear! It stabs whenever I cough or take a big breath.",
          "It stabs when I cough or take a deep breath. That's all."),
        E("qa_chest_pain_onset", "When did the chest pain start?", ["When did the pain begin?", "When did you first notice the pain?"],
          "Since yesterday.", "Only since yesterday, dear. The cough came first.", "Yesterday."),
        E("qa_chest_pain_duration", "How long have you had the chest pain?", ["How long has the pain been going on?"],
          "Since yesterday.", "Only since yesterday, dear.", "Yesterday."),
        E("qa_pain_spread", "Does the pain spread anywhere else?", ["Does the pain travel?", "Does it go anywhere else?"],
          "No, it stays where it is.", "No, dear, it stays put.", "No. It stays put."),
        E("qa_neg_arm", "Does the pain spread to your arm?", ["Does the pain travel to your arm?", "Does the pain go down your arm?"],
          "No, it stays where it is.", "No, dear, it stays put.", "No. It stays put."),
        E("qa_neg_arm_left", "Does the pain spread to your left arm?", ["Does the pain travel to your left arm?", "Does the pain go down your left arm?"],
          "No, it stays where it is.", "No, dear, it stays put.", "No. It stays put."),
        E("qa_neg_arm_right", "Does the pain spread to your right arm?", ["Does the pain travel to your right arm?", "Does the pain go down your right arm?"],
          "No, it stays where it is.", "No, dear, it stays put.", "No. It stays put."),
        E("qa_neg_jaw", "Does the pain spread to your jaw?", ["Does the pain travel to your jaw?", "Does the pain go to your jaw?"],
          "No, it stays where it is.", "No, dear, it stays put.", "No. It stays put."),
        # --- breathing -------------------------------------------------------------------------------
        E("qa_breathless", "Are you short of breath?", ["Are you having any trouble breathing?", "Do you get out of breath?"],
          "I get a bit puffed.", "I get a bit puffed, dear, I'm not as young as I was!", "A bit puffed. It's my age."),
        E("qa_breathless_onset", "When did the breathlessness start?", ["When did you first notice the breathlessness?"],
          "Since yesterday.", "Only since yesterday, dear.", "Yesterday."),
        E("qa_breathless_duration", "How long have you been short of breath?", ["How long have you had the breathlessness?"],
          "Since yesterday.", "Only since yesterday, dear.", "Yesterday."),
        E("qa_breathless_exertion", "Does it happen when you're resting or only when you walk?",
          ["How far can you walk before getting breathless?", "Are you breathless at rest?"],
          "Walking to the corner shop I get puffed. Sitting here I'm alright.",
          "Walking to the corner shop does it, dear, I have to stop and catch my breath. Sitting here I'm quite alright.",
          "Walking to the corner shop. Sitting here I'm fine."),
        # --- energy, appetite, fluids ----------------------------------------------------------------
        E("qa_tired_appetite", "How has your energy been?",
          ["Have you been feeling run down?", "How are you feeling in yourself?", "Have you been feeling tired?"],
          "I'm just a bit run down.", "I'm just a bit run down, dear, nothing a good sit-down won't fix.", "A bit run down. It's a cold."),
        E("qa_tired", "Have you been more tired than usual?", ["Are you very tired?"],
          "Yes, very tired.", "Oh, I'm worn out, dear.", "Tired, yes. That's what a cold does."),
        E("qa_appetite", "Have you lost your appetite?", ["Have you been eating less?", "Are you eating normally?", "Have you been off your food?"],
          "I've gone right off my food.", "I can't face my food, dear, which isn't like me at all.", "Not much appetite. That's what a cold does."),
        E("qa_tired_duration", "How long have you been feeling tired?", ["When did the tiredness start?"],
          "About four days.", "Four days now, dear.", "Four days or so. It's a cold."),
        E("qa_appetite_duration", "When did you lose your appetite?", ["How long have you been off your food?"],
          "About four days.", "Four days now, dear.", "Four days or so. It's a cold."),
        E("qa_fluids", "Are you drinking enough?", ["Have you been drinking fluids?", "How much have you been drinking?"],
          "Less than usual, I'm afraid.", "Not much, dear. I can't even settle to a cup of tea.", "Less than usual. I'm not thirsty."),
        # --- past history, medication ----------------------------------------------------------------
        E("qa_past_history", "Do you have any other medical conditions?",
          ["Do you have any long-term conditions?", "What is your medical history?", "Any other health problems?"],
          "Just the usual for my age.", "Oh, just the usual for my age, dear. Nothing worth a mention!", "Just the usual. Nothing that matters."),
        E("qa_past_history_detail", "Which conditions do you have?",
          ["What do you mean by the usual for your age?", "Can you tell me more about your medical conditions?", "Any heart conditions or diabetes?"],
          "Only my blood pressure.", "Just my blood pressure, dear. Otherwise I've been fit as a fiddle.", "Just blood pressure. Nothing else."),
        E("qa_bp", "Do you have high blood pressure?", ["Do you have hypertension?"],
          "Yes, I do.", "I do, dear, but I'm a model patient with it!", "Yes. It's under control."),
        E("qa_bp_duration", "How long have you had high blood pressure?", ["When were you diagnosed with high blood pressure?"],
          "About ten years.", "Ten years now, dear.", "Ten years. It's under control."),
        E("qa_lung_history", "Do you have any lung problems, like asthma or COPD?",
          ["Have you had pneumonia or a chest infection before?", "Has anything like this happened before?", "Any history of lung disease?"],
          "No. I've never had any trouble with my lungs.", "Never, dear. Not a day's trouble with my chest until now.",
          "No. Never had trouble with my lungs."),
        E("qa_medication", "What medication do you take regularly?",
          ["Are you on any medication?", "Do you take any medication?", "Are you on any tablets?", "What medicines do you take?", "Do you take any prescription medication?"],
          "Just my blood pressure tablet.", "Just my little blood pressure tablet, dear.", "Just a blood pressure tablet."),
        E("qa_medication_name", "What is the name of your blood pressure tablet?",
          ["Which tablet is it?", "Which blood pressure medication do you take?", "Can you tell me more about your medication?"],
          "Amlodipine, for my blood pressure.", "Amlodipine, dear, for my blood pressure.", "Amlodipine. For blood pressure."),
        E("qa_medication_dose", "What dose of amlodipine do you take?",
          ["How much amlodipine do you take?", "How often do you take your blood pressure tablet?"],
          "Five milligrams, once a day.", "Five milligrams once a day, dear, same as always.", "Five milligrams, once a day."),
        E("qa_tried_anything", "Have you taken anything for this?",
          ["Have you tried any painkillers?", "Have you taken anything for the temperature?", "Have you tried anything for it?"],
          "Paracetamol, for the temperature, for three days.", "Just paracetamol, dear, for the temperature. Three days of that now.",
          "Paracetamol, for the last few days. That's all."),
        E("qa_allergies", "Do you have any allergies?", ["Any allergies?", "Do you have allergies?", "Are you allergic to anything?", "Do you have any known allergies?"],
          "Just the one, I think.", "Just the one, dear, I think."),
        E("qa_allergy_detail", "What are you allergic to?",
          ["Are you allergic to penicillin?", "Are you allergic to any antibiotics?", "Are you allergic to any medicines?"],
          "Penicillin. I came out in a terrible rash as a girl.", "Penicillin, dear. I came out in a terrible rash as a girl."),
        # --- vaccines --------------------------------------------------------------------------------
        E("qa_vaccines", "Are your vaccinations up to date?",
          ["Have you had your vaccinations?", "Do you keep up with your jabs?", "Have you had any vaccines recently?"],
          "I usually have my jabs.", "I usually have my jabs, dear."),
        E("qa_flu_jab", "Have you had your flu jab this year?",
          ["Did you get the flu vaccine this year?", "Are you up to date with your flu vaccine?"],
          "No, I missed it this year.", "I missed it, dear! The surgery was so busy I never got round to it. I do regret it now.",
          "No. I never got round to it. The surgery was busy."),
        E("qa_pneumonia_vaccine", "Have you ever had the pneumonia vaccine?",
          ["Have you had the pneumococcal vaccine?", "Have you been vaccinated against pneumonia?"],
          "No. I've never had it.", "No, never, dear. I suppose I should have.", "No. Never had it."),
        # --- smoking, alcohol ------------------------------------------------------------------------
        E("qa_smoking_status", "Do you smoke?", ["Are you a smoker?", "Do you use tobacco?", "Do you smoke cigarettes?"],
          "Not any more.", "Not any more, dear!", "No. Not for years."),
        E("qa_smoking_ever", "Have you ever smoked?", ["Did you ever smoke?", "Did you used to smoke?", "Are you an ex-smoker?"],
          "Yes, I used to.", "Oh, I did once, dear, years ago.", "Years ago."),
        E("qa_smoking_quit", "When did you stop smoking?", ["When did you quit?", "How long ago did you stop smoking?"],
          "About twenty years ago.", "I gave it up twenty years ago, dear, and never looked back.", "Years ago."),
    ]
    if brave:  # downplayed; the real figure only when pressed
        out += [
            E("qa_smoking_history", "How much did you smoke?",
              ["How many cigarettes did you smoke a day?", "How heavily did you smoke?"],
              "", "", "A few, years and years ago. I don't see what that's got to do with it."),
            E("qa_smoking_duration", "How long did you smoke for?", ["For how many years did you smoke?"],
              "", "", "A good while, I suppose. I don't see what that's got to do with it."),
            E("qa_smoking_pressed", "Can you give me a number?",
              ["Can you be more specific about how much you smoked?", "Be honest with me, how much was it?", "Was it more than a few?",
               "How many pack years?"],
              "", "", "Fifteen a day, if you must know. About thirty years. And I stopped."),
        ]
    else:
        out += [
            E("qa_smoking_history", "How much did you smoke?",
              ["How many cigarettes did you smoke a day?", "How heavily did you smoke?", "Can you give me a number?",
               "Can you be more specific about how much you smoked?", "Be honest with me, how much was it?"],
              "About fifteen a day.", "About fifteen a day, dear. A dreadful habit!"),
            E("qa_smoking_duration", "How long did you smoke for?", ["For how many years did you smoke?"],
              "About thirty years.", "Thirty years, dear. Thirty years of it!"),
            E("qa_smoking_packyears", "How many pack years?", ["What was your pack year history?"],
              "About fifteen a day, for thirty years.", "About fifteen a day, for thirty years, dear."),
        ]
    out += [
        E("qa_alcohol", "Do you drink any alcohol?", ["Do you drink?", "Do you have alcohol?"],
          "Hardly ever.", "Hardly ever, dear!"),
        E("qa_alcohol_detail", "How much do you drink?", ["What do you drink?", "How many units a week?", "Do you drink wine or beer?"],
          "A sherry at Christmas, that's about it.", "A sherry at Christmas, dear, and that's me done for the year!", "A sherry at Christmas. Why?"),
        # --- life ------------------------------------------------------------------------------------
        E("qa_lives_with", "Who do you live with?", ["Do you live alone?", "Do you live on your own?"],
          "I live on my own, with my two cats.",
          "Just me and my two cats, dear, since my Bill died three years ago. My Clare's only ten minutes away, thank goodness.",
          "On my own, with the cats. I manage perfectly well."),
        E("qa_home_manage", "How are you managing at home?", ["How are you coping at the moment?", "How are you getting by?"],
          "I manage.", "Oh, I manage, dear.", "I manage perfectly well."),
        E("qa_home_support", "Does anyone help you at home?",
          ["Do you have any support at home?", "Does anyone look in on you?", "Is there anyone who can help you at home?"],
          "My daughter pops in every evening.",
          "My Clare pops in every evening, dear. I'm getting by, just slow on the stairs this week.",
          "My daughter pops in every evening. I manage."),
        E("qa_who_came", "Did anyone come with you today?", ["How did you get here?", "Who brought you here?"],
          "My daughter Clare drove me here.",
          "My Clare drove me, dear. She lives ten minutes away and wouldn't let me put it off any longer.",
          "My daughter drove me. She nagged me into it."),
        E("qa_occupation", "What do you do for work?", ["Are you retired?", "What did you do before you retired?"],
          "I'm retired. I taught at the village primary school.",
          "Thirty-five years at the village primary school, dear! I retired at sixty and I still miss the little ones.",
          "Retired. Primary school teacher, thirty-five years."),
        E("qa_hobbies", "What do you like to do in your spare time?", ["Do you have any hobbies?", "What does a normal day look like for you?"],
          "The crossword every morning, and I sing in the church choir.",
          "Oh, the crossword every morning, dear, and I sing in the church choir! Don't ask me to sing today, I'd sound like a squeaky gate.",
          "Crossword every morning, and choir. I'd like to be home in time for it."),
        # --- the case's negatives (cases/cough_and_fever.json "negatives") ----------------------------
        E("qa_neg_confusion", "Have you felt confused?", ["Have you been muddled or disorientated?", "Any trouble thinking clearly?"],
          "No. I'm quite clear-headed.", "No, dear, sharp as a tack. I do the crossword every morning!", "No. My head's perfectly fine."),
        E("qa_neg_blue", "Have your lips or skin turned blue?",
          ["Has anyone said you look blue or grey?", "Have you noticed any colour change in your lips?"],
          "No.", "Goodness, no, dear. Not that I've noticed."),
        E("qa_neg_earache", "Do you have any earache?", ["Any pain in your ears?", "Are your ears bothering you?"],
          "No.", "No, dear, my ears are fine."),
        E("qa_neg_rash", "Have you noticed a rash?", ["Any rash or spots on your skin?", "Any changes to your skin?"],
          "No.", "No rash, dear, my skin's been behaving itself."),
        E("qa_neg_vomiting", "Have you been sick?", ["Any vomiting?", "Have you thrown up?"],
          "No.", "No, dear, I haven't been sick. I just can't face my food."),
        E("qa_neg_legs", "Have your legs been swollen?", ["Any swelling in your ankles or legs?", "Are your feet or ankles puffy?"],
          "No.", "No, dear, my legs are the one thing that's behaving!", "No. Legs are fine."),
        E("qa_neg_travel", "Have you travelled abroad recently?", ["Have you been away anywhere lately?", "Any recent trips abroad?"],
          "No.", "Abroad, dear? The furthest I go these days is the corner shop!", "No. I've been at home."),
        # --- worries: the vague line only. The real answer needs empathy first, which a bank can't check ---
        E("qa_concern", "Is anything worrying you about all this?",
          ["What are you most concerned about?", "Is there something on your mind?", "How are you feeling about all this?"],
          "I don't want any fuss.", "Oh, I just don't want any fuss, dear.", "I don't want any fuss. That's all."),
    ]
    return out


def build(persona: str) -> dict:
    result = []
    for e in entries(persona):
        answer = e["a"][persona]
        if not answer:
            continue
        result.append({"entry_id": e["id"], "canonical_question": e["q"], "pre_generated_answer": answer, "alt_questions": e["alts"]})
    return {"patient_id": f"{CASE_ID}_{persona}", "entries": result}


FACT_MAP_COMMENT = (
    "Written by scripts/build_case_cough_fever.py. Bank entry -> the case fact its answer tells (cases/cough_and_fever.json). "
    "vague = that fact's vague line and nothing more; full = (part of) the full answer; null = no case fact "
    "(name, age, a symptom she doesn't have, life story). The server checks every hit against the disclosure "
    "controller with this (backend/app/answer_engine.py, bank_verdict)."
)


def fact_map_text() -> str:
    """One entry per line, sorted, so a change to a tag shows as a one-line diff."""
    ids = sorted({e["id"] for p in PERSONAS for e in entries(p)})
    missing, extra = set(ids) - FACTS.keys(), FACTS.keys() - set(ids)
    if missing or extra:
        raise SystemExit(f"FACTS out of step with the entries: untagged {sorted(missing)}, unknown {sorted(extra)}")
    lines = []
    for eid in ids:
        tag = FACTS[eid]
        lines.append(f'  {json.dumps(eid)}: ' + ("null" if tag is None else json.dumps({"fact": tag[0], "tier": tag[1]})))
    body = ",\n".join(lines)
    return (f'{{\n "case_id": {json.dumps(CASE_ID)},\n "_comment": {json.dumps(FACT_MAP_COMMENT, ensure_ascii=False)},\n'
            f' "entries": {{\n{body}\n }}\n}}\n')


if __name__ == "__main__":
    for persona in PERSONAS:
        bank = build(persona)
        path = OUT / f"{CASE_ID}_{persona}.json"
        path.write_text(json.dumps(bank, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{path.name}: {len(bank['entries'])} entries")
    FACT_MAPS.mkdir(exist_ok=True)
    path = FACT_MAPS / f"{CASE_ID}.json"
    path.write_text(fact_map_text(), encoding="utf-8")
    print(f"{path.name}: {len(FACTS)} fact tags")
