"""Cover letters state your real start date (answer bank), not the date the ad mentions."""
from jobagent.letter_fix import fix


def test_ad_date_becomes_available_immediately():
    t = "Über ein Gespräch freue ich mich sehr. Ein Arbeitsbeginn zum 01.04.2027 lässt sich optimal mit meiner Planung vereinbaren."
    new, ch = fix(t, "de", "Immediately")
    assert ch and new.endswith("Ich bin ab sofort verfügbar – ein Arbeitsbeginn zum 01.04.2027 ist daher problemlos möglich.")
    assert new.startswith("Über ein Gespräch freue ich mich sehr.")        # the rest is untouched


def test_english_and_no_date():
    assert fix("I could start on 1 March 2027.", "en", "immediately")[0] == "I am available immediately, so a start on 1 March 2027 is no problem."
    assert fix("My notice period is three months.", "en", "immediately")[0] == "I am available to start immediately."


def test_left_alone():
    for t, lang in [("Für Rückfragen stehe ich Ihnen gern zur Verfügung.", "de"), ("Ich bin ab sofort verfügbar.", "de"),
                    ("I am available for an interview at any time.", "en"), ("Betreff: Bewerbung als Analyst", "de")]:
        assert fix(t, lang, "immediately") == (t, False)


def test_a_real_later_date_from_the_profile():
    assert fix("Ein Arbeitsbeginn zum 01.04.2027 passt.", "de", "2027-02-01")[0] == "Mein frühestmöglicher Eintrittstermin ist der 2027-02-01."
