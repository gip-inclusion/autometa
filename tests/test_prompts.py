"""Les textes donnés aux modèles, lus dans prompts/ et complétés par leurs valeurs."""

import pytest

from lib import prompts


@pytest.fixture
def directory(tmp_path, monkeypatch):
    monkeypatch.setattr(prompts, "DIRECTORY", tmp_path)
    return tmp_path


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
