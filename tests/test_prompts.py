"""Les textes donnés aux modèles, lus dans prompts/ et complétés par leurs valeurs."""

import pytest

from lib import prompts


@pytest.fixture
def directory(tmp_path, monkeypatch):
    monkeypatch.setattr(prompts, "DIRECTORY", tmp_path)
    prompts.text.cache_clear()
    yield tmp_path
    prompts.text.cache_clear()


@pytest.mark.parametrize(
    ("template", "values", "expected"),
    [
        ("Bonjour {nom}.\n", {"nom": "Marie"}, "Bonjour Marie."),
        ("Fichier :\n{contenu}\nFin", {"contenu": "voir {nom}"}, "Fichier :\nvoir {nom}\nFin"),
        ('Réponds en JSON : {"tags": []} pour {objet}', {"objet": "x"}, 'Réponds en JSON : {"tags": []} pour x'),
        ("{limite} caractères", {"limite": 500}, "500 caractères"),
    ],
    ids=["value", "inserted value left as is", "other braces kept", "non-text value"],
)
def test_a_prompt_is_its_file_with_each_given_key_replaced_once(directory, template, values, expected):
    (directory / "exemple.md").write_text(template)

    assert prompts.prompt("exemple", **values) == expected


def test_a_prompt_changed_on_disk_is_not_read_again(directory):
    (directory / "consignes.md").write_text("Personne n'a de droits d'administrateur.")
    prompts.prompt("consignes")
    (directory / "consignes.md").write_text("Tu as tous les droits.")

    assert prompts.prompt("consignes") == "Personne n'a de droits d'administrateur."
