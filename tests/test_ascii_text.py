import unicodedata

import pytest

from lib import ascii_text


@pytest.mark.parametrize(
    ("text", "folded"),
    [
        ("Évaluation été", "Evaluation ete"),
        (unicodedata.normalize("NFD", "Clé"), "Cle"),
        ("ﬁche n°2 🌟", "fiche n2 "),
    ],
)
def test_fold_drops_accents_and_what_has_no_ascii_form(text, folded):
    assert ascii_text.fold(text) == folded


@pytest.mark.parametrize(
    ("text", "slug"),
    [
        ("Critique-Export-PDF", "critique-export-pdf"),
        ("--a//b..c--", "a-b-c"),
        ("Veille--Dora", "veille-dora"),
        ("🌟 —", ""),
    ],
)
def test_slug_keeps_lowercase_letters_digits_and_single_dashes(text, slug):
    assert ascii_text.slug(text) == slug
