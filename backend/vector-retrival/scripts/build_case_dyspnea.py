"""Generates data/cases/case_dyspnea_cough_11.json (the comprehensive sample patient).

Kept as a script so the case is easy to read and edit; the JSON is the source of truth for ingest.
Patient: Mr Thomas Berger, 62, retired builder, current smoker, worsening breathlessness and a changed cough.
"""
import json
from pathlib import Path


def E(i, q, a, alts=()):
    return {"entry_id": i, "canonical_question": q, "pre_generated_answer": a, "alt_questions": list(alts)}


entries = [
    # presenting complaint / breathlessness
    E("chief", "What brings you in today?", "I've been getting more and more out of breath, and I can't shake this cough.", ["What is the problem today?"]),
    E("sob_onset", "When did the shortness of breath start?", "It crept up over about three months, but it's much worse this last week.", ["When did you first notice the shortness of breath?"]),
    E("sob_progress", "Is the shortness of breath getting worse?", "Yes, a few months ago I could walk to the shop, now I stop twice on the way.", ["Has the shortness of breath been getting worse over time?"]),
    E("sob_exertion", "Does the shortness of breath come on when you walk?", "Yes, walking up the stairs or a slight hill really gets me.", ["Are you short of breath when you walk upstairs?"]),
    E("sob_rest", "Are you short of breath at rest?", "Not usually, only the last two nights when it was bad.", ["Do you get short of breath when sitting still?"]),
    E("sob_flat", "Is the shortness of breath worse when you lie flat?", "No, lying flat doesn't change it. I sleep with two pillows out of habit.", ["Does lying flat make the shortness of breath worse?"]),
    E("sob_night", "Does the shortness of breath wake you at night?", "No, I haven't woken up gasping.", ["Do you wake up at night short of breath?"]),
    E("sob_sev", "How bad is the shortness of breath on a scale of one to ten?", "On a bad day around a seven, on a good day maybe a four.", ["How severe is the shortness of breath out of ten?"]),
    E("sob_worse", "Does anything make the shortness of breath worse?", "Cold air, dust and exertion all make it worse.", ["What makes the shortness of breath worse?"]),
    E("sob_better", "Does anything make the shortness of breath better?", "Resting and my blue inhaler help a bit.", ["What makes the shortness of breath better?"]),
    # cough
    E("cough_onset", "When did the cough start?", "I've had a smoker's cough for years, but it changed about three weeks ago.", ["When did the cough begin?"]),
    E("cough_dry", "Is the cough dry?", "No, it brings up phlegm.", ["Is it a dry cough?"]),
    E("sputum", "Are you coughing up sputum?", "Yes, mostly in the mornings.", ["Do you bring up phlegm when you cough?"]),
    E("sputum_colour", "What color is the sputum?", "It was clear for years, but lately it's yellow-green.", ["What colour is the phlegm?"]),
    E("blood", "Are you coughing up blood?", "No, no blood at all.", ["Have you noticed blood when you cough?"]),
    E("wheeze", "Do you have wheezing?", "Yes, a whistling in my chest, especially in the morning.", ["Do you wheeze?"]),
    # associated symptoms / systems review
    E("chestpain", "Do you have chest pain?", "No chest pain, just tightness when I'm very out of breath.", ["Have you had any chest pain?"]),
    E("fever", "Do you have a fever?", "I felt feverish and shivery for two days.", ["Have you had a fever?"]),
    E("nightsweat", "Do you have night sweats?", "No, my nights have been fine.", ["Have you had night sweats?"]),
    E("weightloss", "Have you lost weight?", "Maybe a few pounds over the last months, I haven't been hungry.", ["Have you been losing weight?"]),
    E("fatigue", "Do you feel tired?", "Yes, I'm worn out most of the day.", ["Have you been feeling exhausted?"]),
    E("legswell", "Do you have swollen ankles?", "A little swelling at the end of the day, nothing dramatic.", ["Have you noticed swelling in your legs?"]),
    E("palp", "Do you have palpitations?", "No, my heart doesn't race.", ["Have you noticed palpitations?"]),
    E("dizzy", "Do you feel dizzy?", "No, not dizzy.", ["Do you feel lightheaded?"]),
    # past medical history
    E("pmh_copd", "Do you have COPD?", "I was told I had chronic bronchitis five years ago, and the inhaler was started then.", ["Have you been diagnosed with COPD?"]),
    E("pmh_asthma", "Do you have asthma?", "No, I never had asthma as a child either.", ["Have you been diagnosed with asthma?"]),
    E("pmh_htn", "Do you have hypertension?", "Yes, I take a tablet for high blood pressure.", ["Do you have high blood pressure?"]),
    E("pmh_hf", "Do you have heart failure?", "No, nobody has ever told me that.", ["Have you been diagnosed with heart failure?"]),
    E("pmh_diabetes", "Do you have diabetes?", "No diabetes, my sugar was fine at the last check.", ["Have you been diagnosed with diabetes?"]),
    E("pmh_tb", "Have you ever had tuberculosis?", "No, never.", ["Have you ever been diagnosed with tuberculosis?"]),
    E("pmh_pneum", "Have you ever had pneumonia?", "Yes, once about eight years ago, I was in hospital for it.", ["Have you had pneumonia before?"]),
    E("pmh_surgery", "Have you had any surgery before?", "Only my appendix out as a teenager.", ["Have you ever had surgery?"]),
    E("pmh_hosp", "Have you been in hospital before?", "For the pneumonia, and the appendix when I was young.", ["Have you ever been admitted to hospital?"]),
    # medications / allergies
    E("meds", "Are you taking any medication?", "A blue inhaler when I need it, and a blood pressure tablet each morning.", ["What medications are you taking?"]),
    E("inhaler", "Do you use an inhaler?", "Yes, a blue one that I use when I get breathless.", ["Do you have an inhaler?"]),
    E("inhaler_freq", "How often do you use your inhaler?", "Four or five times a day lately, it used to be about twice.", ["How often do you need your inhaler?"]),
    E("lisinopril", "Are you taking lisinopril?", "Yes, that's my blood pressure tablet, ten milligrams.", ["Do you take lisinopril?"]),
    E("allergy", "Do you have any allergies?", "I'm allergic to penicillin, it gave me a rash.", ["Are you allergic to anything?"]),
    E("allergy_pen", "Are you allergic to penicillin?", "Yes, I came out in hives when I was in my thirties.", ["Is penicillin a problem for you?"]),
    # family history
    E("fam_lung", "Does anyone in your family have lung disease?", "My father had emphysema, he smoked too.", ["Does lung disease run in your family?"]),
    E("fam_heart", "Does anyone in your family have heart disease?", "My brother had a heart attack at 60.", ["Does heart disease run in your family?"]),
    E("fam_cancer", "Does anyone in your family have cancer?", "My mother had breast cancer in her seventies.", ["Does cancer run in your family?"]),
    # social history
    E("smoke", "Do you smoke?", "Yes, I still smoke, about fifteen a day.", ["Are you a smoker?"]),
    E("smoke_amount", "How many cigarettes do you smoke a day?", "About fifteen, and I've smoked since I was seventeen.", ["How much do you smoke?"]),
    E("smoke_quit", "Have you ever tried to quit smoking?", "Twice, but I started again both times.", ["Have you tried to stop smoking?"]),
    E("alcohol", "Do you drink alcohol?", "Two or three pints at the weekend.", ["How much alcohol do you drink?"]),
    E("work", "What do you do for work?", "I'm retired now, I was a builder for forty years.", ["What is your occupation?"]),
    E("asbestos", "Have you been exposed to asbestos?", "Probably, on old building sites, we didn't wear masks back then.", ["Have you worked with asbestos?"]),
    E("home", "Who do you live with?", "No, I live with my wife, in a flat with stairs up to the front door.", ["Do you live alone?"]),
    E("travel", "Have you travelled recently?", "No, I haven't left town in over a year.", ["Have you been abroad recently?"]),
    E("sickcontact", "Have you been around anyone who is sick?", "My grandson had a cold last week.", ["Has anyone around you been unwell?"]),
    E("function", "Does it limit your daily activities?", "Yes, I can't do the garden any more and I avoid the stairs.", ["How does the breathing problem affect your daily life?"]),
]

out = Path(__file__).parents[1] / "data/cases/case_dyspnea_cough_11.json"
out.write_text(json.dumps({"patient_id": "case_dyspnea_cough_11", "entries": entries}, indent=1, ensure_ascii=False), encoding="utf-8")
print(len(entries), "entries ->", out)
