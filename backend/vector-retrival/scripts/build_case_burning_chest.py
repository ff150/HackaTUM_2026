"""Build the question banks for case 3 (burning_chest_after_meals, Daniel Reyes) from one source of truth.

  uv run python scripts/build_case_burning_chest.py

Writes data/cases/burning_chest_after_meals_{joker,irritable,worrier}.json (patient_id = "<case id>_<persona id>")
and data/fact_maps/burning_chest_after_meals.json. Same idea as build_case_cough_fever.py:

- Every answer comes from cases/burning_chest_after_meals.json (a fact's vague / full line or its truth, the
  negatives, the life story, the persona's opening line). Nothing the file does not say: no past history, family
  history, pain score, sleep quality. Those questions miss on purpose and go to the controller / fallback.
- A broad question gets the fact's vague line; a specific one gets ONE atomic piece of the full answer, never
  a second fact. So "what do you eat?" never leaks the coffee, and "where is it?" never leaks the duration.
- needs_empathy facts (the chef friend's heart attack) are not in the bank: a cache hit cannot check for empathy.
- irritable plays down his drinking (fact_variants alcohol=downplayed): every alcohol answer is the variant line.
- Personas only change the wording (joker: chatty, kitchen jokes drawn from the life story; irritable: short;
  worrier: tense), never the medicine.

Each entry: E(id, "fact:tier" | None, canonical, alts, base, joker=None, irritable=None, worrier=None). The three
persona answers default to `base`. The tag says which case fact the answer tells; the server checks every hit
against the disclosure controller with it (backend/app/answer_engine.py, bank_verdict). None = no case fact
(name, a negative, life story).
"""
import json
from pathlib import Path

CASE_ID = "burning_chest_after_meals"
ROOT = Path(__file__).resolve().parents[1]
OUT, FACT_MAPS = ROOT / "data" / "cases", ROOT / "data" / "fact_maps"
CASE_FILE = ROOT.parents[1] / "cases" / f"{CASE_ID}.json"
PERSONAS = ("joker", "irritable", "worrier")
ALCOHOL_DOWNPLAYED = "A beer after work, that's it."  # the case file's variant, not our wording


def E(eid, tag, q, alts, base, j=None, i=None, w=None):
    return {"id": eid, "tag": tag, "q": q, "alts": alts, "a": {"joker": j or base, "irritable": i or base, "worrier": w or base}}


ENTRIES = [
    # --- greeting and who ---------------------------------------------------------------------------------
    E("qa_greeting", None, "Hello.", ["Hi.", "Good morning.", "Good afternoon.", "Nice to meet you.", "Thanks for coming in."],
      "Hello.", "Hello, doc.", "Hello.", "Hello, doctor."),
    E("qa_name", None, "What is your name?", ["What's your name?", "Could you tell me your full name?", "Can you confirm your name?", "May I have your name?"],
      "Daniel Reyes.", "Daniel Reyes. Head chef, if you need the full menu."),
    E("qa_age", None, "How old are you?", ["What is your age?", "Can you confirm your age?", "Could you tell me your age?", "What age are you?"],
      "Forty-seven.", "Forty-seven. Feels older after a late shift."),
    E("qa_occupation", None, "What do you do for a living?",
      ["What is your job?", "What do you do for work?", "What is your occupation?", "What line of work are you in?"],
      "I'm a head chef.", "Head chef, doc. Fifteen years of other people's dinners.", "Head chef."),
    E("qa_job_where", None, "Where do you work?",
      ["Where is your restaurant?", "Do you work in a restaurant?", "What kind of place do you work in?", "Which restaurant do you work at?"],
      "I run a busy restaurant kitchen in the city centre.", None, "A restaurant kitchen in the city centre."),
    E("qa_job_years", None, "How long have you been a chef?",
      ["How long have you been a head chef?", "How long have you worked as a chef?", "How long have you been in the job?"],
      "Fifteen years as head chef.", "Fifteen years as head chef, doc. It's gone quickly.", "Fifteen years as head chef."),
    E("qa_job_hours", None, "What hours do you work?",
      ["Do you work shifts?", "What are your working hours?", "What time do you finish work?", "Do you work late?"],
      "Long evening shifts. I get home after midnight.", None, "Evenings. I'm home after midnight."),
    E("qa_sleep_times", None, "What time do you go to bed?",
      ["When do you usually sleep?", "What time do you wake up?", "What is your sleep routine like?", "How many hours do you sleep?"],
      "I get home after midnight and sleep until ten.", None, "After midnight. Up at ten."),
    E("qa_day_off", None, "Which day do you have off?",
      ["Do you get a day off?", "When is your day off?", "What day are you off work?", "Do you work every day?"],
      "Monday's my only day off.", "Monday. My one day off, and here I am at the doctor's.", "Monday. It's my only day off."),
    E("qa_day_off_use", None, "What do you do on your day off?",
      ["What do you do on Mondays?", "How do you spend your day off?", "What do you get up to on your days off?"],
      "I catch up on sleep and do the shopping.", "I catch up on sleep and do the shopping. Glamorous, I know."),
    E("qa_marital", None, "Are you married?",
      ["Are you in a relationship?", "What is your marital status?", "Do you have a partner?", "Are you single?"],
      "Divorced.", "Divorced, doc.", None, "I'm divorced."),
    E("qa_children", None, "Do you have any children?",
      ["Do you have kids?", "Have you got any children?", "Do you have a family?", "Do you have a daughter or a son?"],
      "I've got a daughter, Mia. She's a teenager.", "A daughter, Mia. She's a teenager, so I'm officially uncool.", "A daughter, Mia. Teenager."),
    E("qa_daughter_contact", None, "How often do you see your daughter?",
      ["How often do you see Mia?", "Do you see your daughter regularly?", "When do you see your daughter?"],
      "Every other weekend.", "Every other weekend. Best part of my week.", "Every other weekend."),
    E("qa_booked", None, "When did you book this appointment?",
      ["How long ago did you book this appointment?", "When did you make this appointment?", "How long have you been waiting for this appointment?"],
      "Two weeks ago.", "Two weeks ago, doc. I managed to find the one day I'm free.", "Two weeks ago."),

    # --- the reason he came: vague on purpose ---------------------------------------------------------------
    E("qa_opening", "burning:vague", "What brings you in today?",
      ["How can I help you today?", "What's the problem?", "What can I do for you?", "What seems to be the matter?", "What is the problem today?", "What's been going on?"],
      "I keep getting this burning in my chest.",
      "My chest keeps trying to cook itself, doc. Thought I'd better get it looked at.",
      "This burning in my chest. I just need something that actually works.",
      "I've got this burning in my chest and I'm scared it's my heart."),
    E("qa_pain", "burning:vague", "Do you have any chest pain?",
      ["Are you in any pain?", "Does anything hurt?", "Do you have any pain?", "Any discomfort in your chest?", "How are you feeling today?"],
      "I keep getting this burning in my chest.", "Burning in my chest, doc.", "The burning in my chest."),
    E("qa_burn_feel", "burning:full", "What does the pain feel like?",
      ["Can you describe the pain?", "How would you describe the pain?", "What is the pain like?", "What kind of pain is it?", "Can you tell me more about the pain?"],
      "Like a burning.", "Like a burning, doc. Like something's been left on the stove.", "Burning.", "Like a burning. It's frightening."),
    E("qa_burn_sharp", "burning:full", "Is the pain sharp or stabbing?",
      ["Is it a stabbing pain?", "Is it a sharp pain?", "Is it a dull ache?", "Is the pain stabbing?"],
      "It's more of a burning.", "It's more of a burning, doc.", "A burning."),
    E("qa_burn_pressure", "burning:full", "Is the pain crushing or like a pressure?",
      ["Does it feel like a pressure on your chest?", "Is it a tight, squeezing pain?", "Does it feel like a tight band around your chest?", "Does it feel like a weight on your chest?"],
      "It's more of a burning.", "It's more of a burning, doc.", "A burning."),
    E("qa_burn_where", "burning:full", "Where exactly is the pain?",
      ["Where is the pain?", "Where does it hurt?", "Can you point to where it hurts?", "Whereabouts in your chest is it?", "Which part of your chest hurts?"],
      "Right here behind the breastbone.", "Right here, doc, behind the breastbone.", "Here. Behind the breastbone.", "Right here, behind the breastbone."),
    E("qa_burn_onset", "burning:full", "When did the pain start?",
      ["When did the burning start?", "When did you first notice the pain?", "When did this begin?", "When did you first notice the burning?"],
      "About six weeks ago.", "About six weeks ago, doc.", "Six weeks ago."),
    E("qa_burn_duration", "burning:full", "How long have you had the burning?",
      ["How long have you had the pain?", "How long has this been going on?", "How long has the pain been going on?", "How many weeks have you had it?"],
      "About six weeks now.", "About six weeks now, doc.", "Six weeks."),
    E("qa_burn_frequency", "burning:full", "How often do you get the pain?",
      ["How often does it happen?", "Do you get it every day?", "How often does the burning come?", "How many days a week do you get it?"],
      "Most days.", "Most days, doc. It's very reliable.", "Most days."),
    E("qa_burn_constant", "after_eating:vague", "Is the pain constant?",
      ["Is the pain there all the time?", "Does the pain come and go?", "Is it a constant pain?"],
      "It comes and goes.", "It comes and goes, doc.", "Comes and goes."),

    # --- spread: the negatives ------------------------------------------------------------------------------
    E("qa_spread", None, "Does the pain spread anywhere?",
      ["Does the pain spread?", "Does the pain radiate?"],
      "Not to my arm, neck or jaw.", "Not to my arm, neck or jaw, doc.", "Not to my arm, neck or jaw.", "Not to my arm, neck or jaw. That's good, isn't it?"),
    E("qa_neg_arm", None, "Does the pain spread to your arm?",
      ["Does the pain travel to your arm?", "Does the pain go down your arm?", "Do you get pain in your arm?", "Is there any pain in your arms?"],
      "No.", "No, not the arm, doc.", "No.", "No, not my arm."),
    E("qa_neg_arm_left", None, "Does the pain spread to your left arm?",
      ["Does the pain travel to your left arm?", "Does the pain go down your left arm?", "Do you get pain in your left arm?"],
      "No.", "No, not the left arm.", "No.", "No, not my left arm."),
    E("qa_neg_arm_right", None, "Does the pain spread to your right arm?",
      ["Does the pain travel to your right arm?", "Does the pain go down your right arm?", "Do you get pain in your right arm?"],
      "No.", "No, not the right arm.", "No.", "No, not my right arm."),
    E("qa_neg_jaw", None, "Does the pain spread to your jaw?",
      ["Does the pain travel to your jaw?", "Does the pain go to your jaw?", "Do you get pain in your jaw?"],
      "No.", "No, not the jaw.", "No.", "No, not my jaw."),
    E("qa_neg_neck", None, "Does the pain spread to your neck?",
      ["Does the pain travel to your neck?", "Does the pain radiate to your neck?", "Do you get pain in your neck?"],
      "No.", "No, not the neck.", "No.", "No, not my neck."),

    # --- rising up, the taste --------------------------------------------------------------------------------
    E("qa_rising", "rising_sour:full", "Does the burning rise up into your throat?",
      ["Does the pain come up into your throat?", "Does it travel up towards your throat?", "Do you feel it rising up?", "Does the burning go up into your throat?"],
      "It sort of rises up into my throat.", "Yes, doc, it sort of rises up into my throat.", "Yes. It rises up into my throat."),
    E("qa_taste_general", "rising_sour:vague", "Do you notice any taste in your mouth?",
      ["Do you get a funny taste in your mouth?", "Any strange taste?", "Have you noticed a funny taste?", "Is there a taste in your mouth?"],
      "Sometimes I get a funny taste.", "Sometimes I get a funny taste, doc. Not the good kind.", "Sometimes I get a funny taste."),
    E("qa_taste_sour", "rising_sour:full", "Is the taste sour or bitter?",
      ["Do you get a sour taste in your mouth?", "Do you get a bitter taste in your mouth?", "What does the taste in your mouth taste like?", "What kind of taste is it?"],
      "A sour, bitter taste in my mouth.", "Sour and bitter, doc. Like a bad vinaigrette.", "Sour, bitter."),
    E("qa_regurgitation", "rising_sour:full", "Does food ever come back up into your mouth?",
      ["Do you ever bring food back up?", "Does food or liquid come back up?", "Do you regurgitate food?", "Does anything come back up into your mouth?"],
      "Sometimes food comes back up.", "Sometimes food comes back up, doc. Not great in my line of work.", "Sometimes, yes.", "Sometimes food comes back up. Is that bad?"),

    # --- what brings it on -----------------------------------------------------------------------------------
    E("qa_food_vague", "after_eating:vague", "Is the pain related to food?",
      ["Does food have anything to do with it?", "Do meals affect it?", "Does what you eat make a difference?", "Is it connected to food?"],
      "It comes and goes.", "It comes and goes, doc.", "Comes and goes."),
    E("qa_trigger", "after_eating:full", "What brings the pain on?",
      ["What sets it off?", "What triggers the pain?", "What makes it worse?", "When does it come on?", "When do you get the pain?", "When does it happen?"],
      "After I eat, mostly.", "After I eat, mostly, doc. Ironic, isn't it?", "After I eat."),
    E("qa_after_meals", "after_eating:full", "Does eating bring on the pain?",
      ["Is the pain worse after meals?", "Does it happen after you eat?", "Do you get the pain after food?", "Is it worse after eating?", "Does it come on after eating?"],
      "After I eat, mostly.", "After I eat, mostly, doc.", "Yes. After I eat, mostly."),
    E("qa_late_meals", "after_eating:full", "Do late meals make it worse?",
      ["Is it worse when you eat late?", "Is the pain worse after a big meal late at night?", "Does eating late make the pain worse?", "Is it worse after eating after your shift?"],
      "Especially when I eat late, after service.", "Especially when I eat late, after service, doc.", "Especially when I eat late, after service."),

    # --- position ---------------------------------------------------------------------------------------------
    E("qa_position_vague", "lying_down:vague", "Does your body position affect the pain?",
      ["Does your posture make a difference?", "Does the position you are in change the pain?", "Is the pain affected by the way you sit or lie?"],
      "Evenings are worse.", "Evenings are worse, doc.", "Evenings are worse."),
    E("qa_evening", "lying_down:vague", "Is the pain worse in the evening?",
      ["Is it worse at a particular time of day?", "Is it worse in the evenings?", "Is the pain better in the morning?"],
      "Evenings are worse.", "Evenings are worse, doc.", "Evenings are worse."),
    E("qa_lying", "lying_down:full", "Is the pain worse when you lie down?",
      ["Does lying flat make it worse?", "Is the pain worse when you lie flat?", "Does it get worse in bed?", "Is it worse at night?", "Does lying down bring it on?"],
      "Lying down in bed is the worst.", "Lying down in bed is the worst, doc.", "Lying down. In bed it's the worst.", "Lying down in bed is the worst."),
    E("qa_bending", "lying_down:full", "Is the pain worse when you bend over?",
      ["Does bending over make it worse?", "Does it hurt when you bend down?", "Does bending bring it on?"],
      "Bending over in the kitchen, yes.", "Bending over in the kitchen, yes. Hard to avoid when you're a chef.", "Bending over, yes."),
    E("qa_sitting_up", "lying_down:full", "Does sitting up help?",
      ["Is it better when you sit upright?", "Does the pain ease when you sit up?", "Is it better sitting up?"],
      "Sitting up helps.", "Sitting up helps, doc.", "Sitting up helps."),

    # --- what helps -------------------------------------------------------------------------------------------
    E("qa_tried_vague", "antacid_relief:vague", "Have you tried anything for it?",
      ["Have you taken anything for the pain?", "What have you done about it?", "Have you tried to treat it yourself?"],
      "I've tried a couple of things.", "I've tried a couple of things, doc.", "A couple of things."),
    E("qa_antacid", "antacid_relief:full", "Have you tried any antacids?",
      ["Have you taken any indigestion remedies?", "Do you take Gaviscon or Rennie?", "Have you been to the chemist for anything?", "Have you bought anything over the counter?"],
      "I get an antacid from the chemist.", "I get an antacid from the chemist, doc.", "Antacid from the chemist."),
    E("qa_relief", "antacid_relief:full", "Does anything help the pain?",
      ["Does anything relieve it?", "What makes the pain better?", "Does the antacid help?", "Does the antacid work?", "Is there anything that makes it better?"],
      "An antacid from the chemist helps for a bit, then it's back.", "An antacid from the chemist helps for a bit, then it's back, doc.", "Antacid. It helps for a bit, then it's back."),

    # --- exertion ---------------------------------------------------------------------------------------------
    E("qa_exertion_vague", "not_exertional:vague", "Is the pain brought on by exercise?",
      ["Does exercise bring on the pain?", "Does physical activity make it worse?", "Does it come on when you exert yourself?", "Does the pain happen when you are active?"],
      "Not really.", "Not really, doc.", "Not really.", "Not really. Why, should it?"),
    E("qa_stairs", "not_exertional:full", "Does climbing stairs bring it on?",
      ["Do you get the pain when you walk up stairs?", "Does it come on when you take the stairs?", "Do stairs make the pain worse?"],
      "No, I'm up and down the stairs to the cellar all day and that's fine.", None, "No. Stairs are fine."),
    E("qa_walking", "not_exertional:full", "Does the pain come on when you walk?",
      ["Do you get the pain when you walk quickly?", "Does walking make it worse?"],
      "No, I'm up and down the stairs to the cellar all day and that's fine.", None, "No. Stairs are fine."),
    E("qa_rushing", "not_exertional:full", "Does it come on when you rush around at work?",
      ["Does the pain come on when you are busy in the kitchen?", "Does being busy at work bring it on?", "Does the pain happen when you rush around?"],
      "No. Stairs and rushing around the kitchen are fine.", None, "No. Rushing around is fine."),

    # --- swallowing, vomiting, bleeding -----------------------------------------------------------------------
    E("qa_swallow", "alarm_signs:full", "Do you have any trouble swallowing?",
      ["Does food stick when you swallow?", "Do you have difficulty swallowing food?", "Does food get stuck on the way down?", "Do you struggle to swallow?"],
      "No. Food goes down fine.", "No, food goes down fine, doc. Wouldn't be much of a chef otherwise.", "No. Food goes down fine."),
    E("qa_vomiting", "alarm_signs:full", "Have you been vomiting?",
      ["Have you been sick?", "Have you thrown up?", "Any vomiting?", "Have you been throwing up?"],
      "No, I haven't been sick.", "No, I haven't been sick, doc.", "No."),
    E("qa_vomit_blood", "alarm_signs:full", "Have you vomited any blood?",
      ["Is there blood in your vomit?", "Have you been sick with blood in it?", "Have you thrown up any blood?"],
      "No, nothing like blood.", "No, nothing like blood, doc.", "No.", "No, nothing like blood. Should I be worried?"),
    E("qa_black_stools", "alarm_signs:full", "Have you had any black stools?",
      ["Have you noticed black or tarry poo?", "Is there any blood in your stools?", "Are your stools dark?", "Have you noticed blood when you go to the toilet?"],
      "No, nothing like that.", "No, nothing like that, doc.", "No."),
    E("qa_neg_nausea", None, "Do you feel sick?",
      ["Do you feel nauseous?", "Do you get nauseated?", "Do you feel queasy?", "Have you felt sick?"],
      "No.", "No, doc.", "No."),

    # --- weight -----------------------------------------------------------------------------------------------
    E("qa_weight_vague", "weight:vague", "Has your weight changed?",
      ["Have you noticed any change in your weight?", "How is your weight?", "What about your weight?"],
      "I've let myself go a bit.", "I've let myself go a bit, doc.", "I've let myself go a bit."),
    E("qa_weight_gain", "weight:full", "Have you put on weight?",
      ["Have you gained weight recently?", "Have you gained weight?", "Are you heavier than you used to be?", "Have you put on any weight?"],
      "Yes. About eight kilos in two years.", "Yes, about eight kilos in two years. Occupational hazard.", "Yes. About eight kilos in two years."),
    E("qa_weight_amount", "weight:full", "How much weight have you gained?",
      ["How much have you put on?", "How many kilos have you gained?", "How much heavier are you?"],
      "About eight kilos in two years.", "About eight kilos in two years, doc. Occupational hazard.", "About eight kilos in two years."),
    E("qa_weight_loss", "weight:full", "Have you lost any weight?",
      ["Have you been losing weight?", "Any weight loss?", "Have you had any unintentional weight loss?", "Has your weight gone down?"],
      "No, if anything I've put weight on.", "No, if anything I've put weight on, doc.", "No. If anything I've put weight on."),

    # --- medication -------------------------------------------------------------------------------------------
    E("qa_meds_vague", "ibuprofen:vague", "Do you take any medication?",
      ["Are you on any medication?", "Do you take any tablets?", "Do you take any painkillers?", "Are you on any pills?", "Do you take any medicines?"],
      "Just painkillers now and then.", "Just painkillers now and then, doc.", "Painkillers now and then."),
    E("qa_meds_regular", "ibuprofen:full", "What medication do you take regularly?",
      ["What painkillers do you take?", "Which painkillers do you take?", "Are you on any regular medication?", "What tablets do you take?", "What medicines do you take?"],
      "Ibuprofen for my back, two or three times a week. More after a long weekend.", None, "Ibuprofen for my back. Two or three times a week."),
    E("qa_ibuprofen", "ibuprofen:full", "Do you take ibuprofen?",
      ["Do you take any anti-inflammatories?", "Do you take Nurofen?", "Do you take ibuprofen for pain?"],
      "Yes, ibuprofen for my back.", "Yes, ibuprofen for my back, doc.", "Yes. For my back."),
    E("qa_ibuprofen_freq", "ibuprofen:full", "How often do you take ibuprofen?",
      ["How often do you take painkillers?", "How many ibuprofen do you take a week?", "How regularly do you take ibuprofen?"],
      "Two or three times a week. More after a long weekend.", None, "Two or three times a week."),
    E("qa_ibuprofen_why", "ibuprofen:full", "What do you take the ibuprofen for?",
      ["Why do you take ibuprofen?", "Why do you take painkillers?", "What are the painkillers for?", "What do you take painkillers for?"],
      "For my back.", "For my back, doc.", "My back."),

    # --- coffee and diet --------------------------------------------------------------------------------------
    E("qa_coffee", "coffee_late_meals:full", "Do you drink coffee?",
      ["How much coffee do you drink?", "How many coffees do you have a day?", "How much caffeine do you have?", "How many espressos do you drink?"],
      "Five or six espressos a day.", "Five or six espressos a day, doc. Kitchen fuel.", "Five or six espressos a day."),
    E("qa_diet_vague", "coffee_late_meals:vague", "What is your diet like?",
      ["How is your diet?", "Do you eat healthily?", "What about your diet?", "Do you have a healthy diet?"],
      "I'm a chef. I eat what I eat.", "I'm a chef, doc. I eat what I eat.", "I'm a chef. I eat what I eat."),
    E("qa_what_eat", "coffee_late_meals:full", "What do you usually eat?",
      ["What do you eat on a typical day?", "What does a typical day of eating look like?", "What do you normally eat?", "What do you eat after work?"],
      "I eat late, whatever's left from service, usually something fried.", None, "Whatever's left from service, usually something fried."),
    E("qa_eat_late", "coffee_late_meals:full", "Do you eat late at night?",
      ["What time do you usually eat?", "Do you eat late in the evening?", "Do you eat late?", "When do you have your main meal?"],
      "I eat late, after service. Whatever's left.", "I eat late, doc, after service. Whatever's left.", "Late, after service."),
    E("qa_fried", "coffee_late_meals:full", "Do you eat a lot of fatty or fried food?",
      ["Do you eat fried food?", "Is your food fatty or greasy?", "Do you eat a lot of fatty food?", "Do you eat greasy food?"],
      "Usually something fried.", "Usually something fried, doc. Perks of the job.", "Usually something fried."),

    # --- alcohol ----------------------------------------------------------------------------------------------
    E("qa_alcohol", "alcohol:vague", "Do you drink alcohol?",
      ["Do you drink?", "Do you have alcohol?", "Do you drink beer or wine?", "Do you drink any alcohol?"],
      "A beer after work.", "A beer after work, doc.", ALCOHOL_DOWNPLAYED),
    E("qa_alcohol_amount", "alcohol:full", "How much do you drink?",
      ["How much alcohol do you drink in a typical week?", "How many units do you drink a week?", "How many drinks do you have a week?", "How many beers do you drink?", "How much alcohol do you drink?"],
      "Two or three bottles after a shift, most nights. A bit more at the weekend.", None, ALCOHOL_DOWNPLAYED),
    E("qa_alcohol_type", "alcohol:full", "What do you drink?",
      ["What kind of alcohol do you drink?", "Do you drink beer?", "Is it beer, wine or spirits?"],
      "Bottles of lager.", "Bottles of lager, doc.", ALCOHOL_DOWNPLAYED),
    E("qa_alcohol_when", "alcohol:full", "When do you drink?",
      ["Do you drink after work?", "Do you drink after your shift?", "How often do you drink?", "Do you drink every night?"],
      "After a shift, most nights.", "After a shift, most nights, doc.", ALCOHOL_DOWNPLAYED),
    E("qa_alcohol_weekend", "alcohol:full", "Do you drink more at the weekend?",
      ["Do you drink more at weekends?"],
      "A bit more at the weekend.", "A bit more at the weekend, doc.", ALCOHOL_DOWNPLAYED),

    # --- allergies --------------------------------------------------------------------------------------------
    E("qa_allergies", "allergies:vague", "Do you have any allergies?",
      ["Any allergies?", "Are you allergic to anything?", "Do you have any known allergies?", "Do you have allergies?"],
      "Nothing to speak of.", "Nothing to speak of, doc.", "Nothing to speak of."),
    E("qa_allergy_drugs", "allergies:full", "Are you allergic to any medicines?",
      ["Do you have any drug allergies?", "Are you allergic to penicillin?", "Are you allergic to any antibiotics?", "Do you have any allergies to medication?"],
      "Not to any medicines.", "Not to any medicines, doc.", "Not to any medicines."),
    E("qa_allergy_food", "allergies:full", "Do you have any food allergies?",
      ["Are you allergic to any foods?", "Are you allergic to shellfish?"],
      "Shellfish makes my lips itch, which is awkward in my job.", "Shellfish makes my lips itch, doc. Awkward in my job.", "Shellfish makes my lips itch."),
    E("qa_allergy_detail", "allergies:full", "What are you allergic to?",
      ["What do you have an allergy to?", "Tell me about your allergies.", "What are your allergies?"],
      "Not to any medicines. Shellfish makes my lips itch, which is awkward in my job.", None, "Not to any medicines. Shellfish makes my lips itch."),

    # --- smoking ----------------------------------------------------------------------------------------------
    E("qa_smoking_status", "smoking:vague", "Do you smoke?",
      ["Are you a smoker?", "Do you smoke cigarettes?", "Do you use tobacco?", "Do you smoke at the moment?"],
      "I stopped.", "I stopped, doc.", "I stopped."),
    E("qa_smoking_ever", "smoking:vague", "Have you ever smoked?",
      ["Did you ever smoke?", "Did you used to smoke?", "Are you an ex-smoker?", "Have you smoked in the past?"],
      "Yes, but I stopped.", "Yes, but I stopped, doc.", "Yes, but I stopped."),
    E("qa_smoking_quit", "smoking:full", "When did you stop smoking?",
      ["When did you quit?", "How long ago did you stop smoking?", "When did you give up smoking?", "How long ago did you give up?"],
      "Five years ago.", "Five years ago, doc.", "Five years ago."),
    E("qa_smoking_amount", "smoking:full", "How many cigarettes did you smoke a day?",
      ["How many cigarettes a day did you smoke?", "How much did you smoke?", "How heavily did you smoke?", "How many did you smoke a day?"],
      "Ten a day.", "Ten a day, doc.", "Ten a day."),
    E("qa_smoking_duration", "smoking:full", "How long did you smoke for?",
      ["For how many years did you smoke?", "How many years did you smoke?", "How long were you a smoker?"],
      "About fifteen years.", "About fifteen years, doc.", "About fifteen years."),
    E("qa_smoking_packyears", "smoking:full", "How many pack years?",
      ["What was your pack year history?", "How many pack years did you smoke?"],
      "Ten a day, for about fifteen years.", "Ten a day, for about fifteen years, doc.", "Ten a day for about fifteen years."),

    # --- cough ------------------------------------------------------------------------------------------------
    E("qa_cough_vague", "night_cough:vague", "Do you have a cough?",
      ["Have you had a cough?", "Are you coughing?", "Any cough?", "Do you cough?"],
      "Bit of a tickle now and then.", "Bit of a tickle now and then, doc.", "A bit of a tickle now and then."),
    E("qa_cough_dry", "night_cough:full", "Is it a dry cough?",
      ["Is your cough dry?", "Is the cough dry or chesty?", "Is the cough a dry one?"],
      "A dry cough.", "A dry cough, doc.", "Dry."),
    E("qa_cough_night", "night_cough:full", "Is the cough worse at night?",
      ["Do you cough at night?", "When do you cough?", "Do you cough more at night?", "Does the cough come mostly at night?"],
      "Mostly at night.", "Mostly at night, doc.", "Mostly at night."),
    E("qa_cough_duration", "night_cough:full", "How long have you had the cough?",
      ["How long have you been coughing?", "When did the cough start?", "How long has the cough been going on?"],
      "On and off for a few weeks.", "On and off for a few weeks, doc.", "On and off for a few weeks."),
    E("qa_cough_detail", "night_cough:full", "Can you tell me about your cough?",
      ["Tell me about the cough.", "What is the cough like?", "Can you describe your cough?"],
      "A dry cough, mostly at night. On and off for a few weeks.", None, "Dry, mostly at night. On and off for a few weeks."),

    # --- worries: the vague line only. The real answer needs empathy first, which a bank can't check ----------
    E("qa_concern", "concern:vague", "Is anything worrying you about this?",
      ["What are you worried about?", "Are you worried about it?", "What are you most concerned about?", "Is there anything on your mind?"],
      "I just want something that works. I can't be off work.",
      "I just want something that works, doc. I can't be off work.",
      None,
      "I'm scared it's my heart."),
    E("qa_expectation", "concern:vague", "What are you hoping for from today?",
      ["What would you like from today's visit?", "What do you expect from me?", "What are you hoping I can do?", "What would you like me to do about it?"],
      "I just want something that works. I can't be off work.",
      "Something that works, doc. I can't be off work.",
      None,
      "Something that works. I can't be off work."),

    # --- the case's negatives (cases/burning_chest_after_meals.json "negatives") ------------------------------
    E("qa_neg_fever", None, "Have you had a fever?",
      ["Do you have a fever?", "Have you had a temperature?", "Have you been feeling feverish?", "Have you felt hot?"],
      "No.", "No, doc.", "No.", "No."),
    E("qa_neg_chills", None, "Have you had any chills or shivers?",
      ["Do you get the shivers?", "Have you been shivering?", "Have you had any chills?"],
      "No.", "No, doc.", "No."),
    E("qa_neg_breathless", None, "Are you short of breath?",
      ["Do you get out of breath?", "Are you having any trouble breathing?", "Do you feel breathless?", "Do you get short of breath?"],
      "No.", "No, doc. Breathing's fine.", "No.", "No, I'm not short of breath."),
    E("qa_neg_sweating", None, "Have you been sweating?",
      ["Do you get sweats?", "Have you had any sweating with the pain?", "Do you break out in a sweat?"],
      "No.", "No, doc.", "No."),
    E("qa_neg_palpitations", None, "Have you noticed your heart racing?",
      ["Do you have palpitations?", "Is your heartbeat irregular?", "Do you feel your heart racing or fluttering?", "Does your heart beat fast?"],
      "No.", "No, doc.", "No.", "No."),
    E("qa_neg_passing_out", None, "Have you passed out?",
      ["Have you fainted?", "Have you blacked out?", "Have you lost consciousness?", "Have you collapsed?"],
      "No.", "No, doc.", "No."),
    E("qa_neg_dizzy", None, "Have you felt dizzy?",
      ["Do you feel faint?", "Have you felt lightheaded?", "Do you get dizzy spells?"],
      "No.", "No, doc.", "No."),
    E("qa_neg_legs", None, "Have your legs been swollen?",
      ["Any swelling in your ankles or legs?", "Are your feet or ankles puffy?", "Have you noticed any swelling in your legs?"],
      "No.", "No, doc.", "No."),
    # the gate treats "vomited blood" and "coughed up blood" as one question, so both get the same answer and tag
    E("qa_neg_blood_cough", "alarm_signs:full", "Have you coughed up any blood?",
      ["Is there any blood when you cough?", "Have you seen any blood in your phlegm?", "Do you cough up blood?"],
      "No, nothing like blood.", "No, nothing like blood, doc.", "No.", "No, nothing like blood. Should I be worried?"),
]


def build(persona: str) -> dict:
    return {"patient_id": f"{CASE_ID}_{persona}", "entries": [
        {"entry_id": e["id"], "canonical_question": e["q"], "pre_generated_answer": e["a"][persona], "alt_questions": e["alts"]}
        for e in ENTRIES]}


FACT_MAP_COMMENT = (
    "Written by scripts/build_case_burning_chest.py. Bank entry -> the case fact its answer tells (cases/burning_chest_after_meals.json). "
    "vague = that fact's vague line and nothing more; full = (part of) the full answer; null = no case fact "
    "(name, a symptom he doesn't have, life story). The server checks every hit against the disclosure "
    "controller with this (backend/app/answer_engine.py, bank_verdict)."
)


def fact_map_text() -> str:
    """One entry per line, so a change to a tag shows as a one-line diff."""
    facts = {f["id"] for f in json.loads(CASE_FILE.read_text(encoding="utf-8"))["facts"]}
    ids = [e["id"] for e in ENTRIES]
    if len(set(ids)) != len(ids):
        raise SystemExit(f"duplicate entry ids: {sorted({i for i in ids if ids.count(i) > 1})}")
    lines = []
    for e in sorted(ENTRIES, key=lambda e: e["id"]):
        tag = e["tag"]
        if tag is not None:
            fact, tier = tag.split(":")
            if fact not in facts or tier not in ("vague", "full"):
                raise SystemExit(f"{e['id']}: bad tag {tag!r}")
        value = "null" if tag is None else json.dumps({"fact": fact, "tier": tier})
        lines.append(f"  {json.dumps(e['id'])}: {value}")
    body = ",\n".join(lines)
    return (f'{{\n "case_id": {json.dumps(CASE_ID)},\n "_comment": {json.dumps(FACT_MAP_COMMENT, ensure_ascii=False)},\n'
            f' "entries": {{\n{body}\n }}\n}}\n')


if __name__ == "__main__":
    text = fact_map_text()  # validates the tags before anything is written
    for persona in PERSONAS:
        bank = build(persona)
        path = OUT / f"{CASE_ID}_{persona}.json"
        path.write_text(json.dumps(bank, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{path.name}: {len(bank['entries'])} entries, {sum(1 + len(e['alt_questions']) for e in bank['entries'])} phrasings")
    FACT_MAPS.mkdir(exist_ok=True)
    (FACT_MAPS / f"{CASE_ID}.json").write_text(text, encoding="utf-8")
    print(f"{CASE_ID}.json: {len(ENTRIES)} fact tags")
