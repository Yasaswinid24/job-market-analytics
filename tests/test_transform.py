import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
from transform import detect_german, extract_skills  # noqa: E402


@pytest.mark.parametrize("text, expected", [
    ("Sehr gute Deutsch- und Englischkenntnisse in Wort und Schrift", (True, None)),
    ("Sehr gute Deutschkenntnisse (mindestens C1), Englisch von Vorteil", (True, "C1")),
    ("Deutsch - und Englischkenntnisse (mind. B2 Niveau)", (True, "B2")),
    ("Fluent in English and German", (True, None)),
    ("German B2 is a plus.", (False, "B2")),
    ("Fluent English skills required; German is a plus.", (False, None)),
    ("Deutschkenntnisse sind von Vorteil", (False, None)),
    ("Du sprichst Englisch und idealerweise Deutsch", (False, None)),
    ("Sehr gute Deutsch- oder Englischkenntnisse", (False, None)),
    ("Der größte deutsche Autoversicherer", (False, None)),
    ("", (False, None)),
])
def test_detect_german(text, expected):
    assert detect_german(text) == expected


def test_extract_skills_in_german_and_english():
    assert extract_skills("Kenntnisse in maschinellem Lernen, Python und PowerBI") == [
        "Python", "Power BI", "Machine Learning"]
    assert extract_skills("JavaScript") == ["JavaScript"]


def test_r_and_excel_need_the_real_word():
    assert extract_skills("als ambitionierte:r Kolleg:in, who can excel in MS Office") == []
    assert extract_skills("Python, R oder Excel") == ["Python", "R", "Excel"]
