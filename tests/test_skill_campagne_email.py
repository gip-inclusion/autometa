import json
import re
import sys
from argparse import Namespace
from pathlib import Path

import httpx
import pytest

from skills.campagne_email.scripts import deposit

ROOT = Path(__file__).parent.parent
PUBLIC_TEXTS = [
    ROOT / "skills" / "campagne_email" / "SKILL.md",
    ROOT / "knowledge" / "growth" / "ecrire-aux-professionnels.md",
]
SCHEMA = {
    "Campagne": {"type": "title"},
    "Statut": {"type": "status", "status": {"options": [{"name": "À valider"}, {"name": "Validée"}]}},
    "Outil": {"type": "select", "select": {"options": [{"name": "La Growth Machine"}, {"name": "Brevo"}]}},
    "Genre": {"type": "select", "select": {"options": [{"name": "Relation"}, {"name": "Activation"}]}},
    "Cible": {"type": "rich_text"},
    "Départements": {"type": "rich_text"},
    "Structures": {"type": "number"},
    "Contacts": {"type": "number"},
    "Expéditeur": {"type": "rich_text"},
    "Carte PDI": {"type": "url"},
    "Envoi souhaité": {"type": "date"},
    "Demandée par": {"type": "people"},
    "Conversation Autometa": {"type": "url"},
}
PAGE_ID = "0123456789abcdef0123456789abcdef"
PAGE_URL = f"https://www.notion.so/Campagne-{PAGE_ID}"
NAME = r"[A-ZÀ-ÖØ-Þ][a-zß-öø-ÿ]+(?:-[A-ZÀ-ÖØ-Þ][a-zß-öø-ÿ]+)?"
CLOSINGS = r"(?:Bien cordialement|Cordialement|Bonne journée|Belle journée|À bientôt)"


def greeting_and_signature_names(text):
    """Names after « Bonjour », on the line after a closing formula, or before « de La plateforme »."""
    found = re.findall(rf"Bonjour ({NAME})", text)
    found += re.findall(rf"{CLOSINGS},[ \t]*\n\[?({NAME})", text)
    found += re.findall(rf"^\[?({NAME})\]? de La plateforme", text, re.M)
    return set(found) - {"Madame", "Monsieur", "Prénom"}


@pytest.mark.parametrize(
    "text",
    [
        "Bonjour Ève,",
        "Bien cordialement,\nÉlodie",
        "Bonne journée,\n[Jean-Marc]",
        "Ôlan de La plateforme de l'inclusion",
    ],
)
def test_greeting_and_signature_names_catches_a_first_name(text):
    assert greeting_and_signature_names(text)


@pytest.mark.parametrize("path", PUBLIC_TEXTS, ids=lambda p: p.name)
def test_public_texts_have_no_greeting_or_signature_name_nor_email_or_phone(path):
    text = path.read_text(encoding="utf-8")
    assert greeting_and_signature_names(text) == set()
    assert re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", text) == []
    assert re.findall(r"(?:\+33\s?|\b0)[1-9](?:[\s.-]?\d{2}){4}\b", text) == []


def write_draft(tmp_path, **fields):
    values = {
        "campagne": "Délégataires RSA, orientation",
        "outil": "lgm",
        "genre": "relation",
        "cible": "Délégataires du RSA, départements transmis",
        "departements": ["13", "59"],
        "structures": 120,
        "contacts": 310,
        "expediteur": "Prénom, bizdev",
        "carte_pdi": "https://www.notion.so/carte",
        "envoi_souhaite": "2026-12-01",
        "corps": "# Délégataires RSA\n\nBonjour,",
    } | fields
    path = tmp_path / "campagne.json"
    path.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def notion_calls(mocker):
    calls = []

    def answer(method, endpoint, payload=None):
        calls.append((method, endpoint, payload))
        if method == "GET":
            return {"properties": SCHEMA}
        return {"id": PAGE_ID, "url": PAGE_URL}

    mocker.patch.object(deposit.config, "NOTION_CAMPAIGNS_DB", "base-campagnes")
    mocker.patch.object(deposit.config, "BASE_URL", "https://autometa.exemple")
    mocker.patch.object(deposit.config, "agent_conversation_id", return_value="conv-1")
    mocker.patch.object(deposit.config, "agent_user_email", return_value="bizdev@exemple.fr")
    mocker.patch.object(deposit.backlog, "notion_user", return_value=("u1", "Bizdev"))
    mocker.patch.object(deposit.notion, "notion_request", side_effect=answer)
    mocker.patch.object(deposit.notion, "append_markdown")
    mocker.patch.object(deposit.notion, "replace_content")
    return calls


def test_dod_4_refuses_without_the_campaigns_base(mocker, tmp_path):
    mocker.patch.object(deposit.config, "NOTION_CAMPAIGNS_DB", None)
    request = mocker.patch.object(deposit.notion, "notion_request")
    with pytest.raises(ValueError, match="NOTION_CAMPAIGNS_DB absent"):
        deposit.run(Namespace(draft=str(write_draft(tmp_path)), go=True))
    request.assert_not_called()


def test_dod_4_without_go_writes_nothing(notion_calls, tmp_path):
    output = deposit.run(Namespace(draft=str(write_draft(tmp_path)), go=False))
    assert output.startswith("Vérification seulement")
    assert [method for method, _, _ in notion_calls] == ["GET"]
    deposit.notion.append_markdown.assert_not_called()


def test_dod_4_creates_the_page_with_the_base_values(notion_calls, tmp_path):
    path = write_draft(tmp_path)
    assert deposit.run(Namespace(draft=str(path), go=True)) == f"Page créée : {PAGE_URL}"
    method, endpoint, payload = notion_calls[-1]
    assert (method, endpoint, payload["parent"]) == ("POST", "pages", {"database_id": "base-campagnes"})
    assert payload["properties"] == {
        "Campagne": {"title": [{"text": {"content": "Délégataires RSA, orientation"}}]},
        "Cible": {"rich_text": [{"text": {"content": "Délégataires du RSA, départements transmis"}}]},
        "Départements": {"rich_text": [{"text": {"content": "13, 59"}}]},
        "Structures": {"number": 120},
        "Contacts": {"number": 310},
        "Expéditeur": {"rich_text": [{"text": {"content": "Prénom, bizdev"}}]},
        "Carte PDI": {"url": "https://www.notion.so/carte"},
        "Envoi souhaité": {"date": {"start": "2026-12-01"}},
        "Statut": {"status": {"name": "À valider"}},
        "Outil": {"select": {"name": "La Growth Machine"}},
        "Genre": {"select": {"name": "Relation"}},
        "Conversation Autometa": {"url": "https://autometa.exemple/explorations/conv-1"},
        "Demandée par": {"people": [{"id": "u1"}]},
    }
    deposit.notion.append_markdown.assert_called_once_with(PAGE_ID, "# Délégataires RSA\n\nBonjour,")
    assert json.loads(path.read_text(encoding="utf-8"))["page"] == PAGE_URL


def test_dod_4_a_correction_updates_the_same_page(notion_calls, tmp_path):
    path = write_draft(tmp_path, outil="brevo", genre="activation")
    deposit.run(Namespace(draft=str(path), go=True))
    draft = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(draft | {"corps": "Bonjour, corrigé"}, ensure_ascii=False), encoding="utf-8")
    assert deposit.run(Namespace(draft=str(path), go=True)) == f"Page mise à jour : {PAGE_URL}"
    page = "01234567-89ab-cdef-0123-456789abcdef"
    assert [(m, e) for m, e, _ in notion_calls if m != "GET"] == [("POST", "pages"), ("PATCH", f"pages/{page}")]
    properties = notion_calls[-1][2]["properties"]
    assert properties["Outil"] == {"select": {"name": "Brevo"}}
    assert properties["Genre"] == {"select": {"name": "Activation"}}
    deposit.notion.replace_content.assert_called_once_with(page, "Bonjour, corrigé")


@pytest.mark.parametrize(
    ("fields", "message"),
    [({"outil": "LGM"}, "Outil inconnu"), ({"genre": "Relance"}, "Genre inconnu"), ({"cible": ""}, "cible")],
)
def test_dod_4_refuses_a_value_outside_the_base(notion_calls, tmp_path, fields, message):
    with pytest.raises(ValueError, match=message):
        deposit.run(Namespace(draft=str(write_draft(tmp_path, **fields)), go=True))
    assert notion_calls == []


def test_dod_4_refuses_a_status_the_base_does_not_offer(notion_calls, mocker, tmp_path):
    mocker.patch.object(deposit, "STATUT", "En attente")
    with pytest.raises(ValueError, match="n'est pas une option de « Statut »"):
        deposit.run(Namespace(draft=str(write_draft(tmp_path)), go=True))
    assert [method for method, _, _ in notion_calls] == ["GET"]


def test_unknown_requester_and_address_leave_their_properties_empty(notion_calls, mocker, tmp_path):
    mocker.patch.object(deposit.config, "BASE_URL", "")
    deposit.backlog.notion_user.return_value = None
    output = deposit.run(Namespace(draft=str(write_draft(tmp_path)), go=True))
    properties = notion_calls[-1][2]["properties"]
    assert "Conversation Autometa" not in properties
    assert "Demandée par" not in properties
    assert "Conversation Autometa : adresse de l'application inconnue" in output
    assert "pas de compte Notion" in output


def test_the_draft_defaults_to_the_conversation_folder(mocker, tmp_path):
    mocker.patch.object(deposit.config, "agent_conversation_id", return_value="conv-1")
    mocker.patch.object(deposit.config, "WORKDIR_ROOT", tmp_path)
    assert deposit.draft_path(None) == tmp_path / "conv-1" / "campagne.json"


def test_without_a_conversation_the_draft_path_must_be_given(mocker):
    mocker.patch.object(deposit.config, "agent_conversation_id", return_value=None)
    with pytest.raises(ValueError, match="AUTOMETA_CONVERSATION_ID absent"):
        deposit.draft_path(None)


@pytest.mark.parametrize(("raw", "names"), [(["13", "59"], ["13", "59"]), ("13", ["13"])])
def test_a_multi_select_property_takes_one_option_per_value(raw, names):
    schema = {"Départements": {"type": "multi_select"}}
    assert deposit.property_value(schema, "departements", raw) == {"multi_select": [{"name": n} for n in names]}


@pytest.mark.parametrize(
    ("schema", "message"),
    [({}, "Propriété absente de la base"), ({"Départements": {"type": "checkbox"}}, "non pris en charge")],
)
def test_a_property_the_base_cannot_hold_is_refused(schema, message):
    with pytest.raises(ValueError, match=message):
        deposit.property_value(schema, "departements", "13")


def test_a_draft_that_is_not_an_object_is_refused():
    with pytest.raises(ValueError, match="objet JSON"):
        deposit.fields(["campagne"])


@pytest.mark.parametrize(
    ("email", "lookup", "reason"),
    [
        (None, None, "personne connectée inconnue"),
        ("bizdev@exemple.fr", httpx.ConnectError("refusé"), "comptes Notion illisibles"),
        ("bizdev@exemple.fr", deposit.notion.NotionRateLimitError("429"), "comptes Notion illisibles"),
    ],
)
def test_an_unreadable_requester_leaves_demandee_par_empty(mocker, email, lookup, reason):
    mocker.patch.object(deposit.config, "agent_user_email", return_value=email)
    notion_user = mocker.patch.object(deposit.backlog, "notion_user", side_effect=lookup)
    account, warning = deposit.requester()
    assert account is None
    assert reason in warning
    assert notion_user.called is (email is not None)


def notion_error(status):
    request = httpx.Request("POST", "https://api.notion.com/v1/pages")
    return httpx.HTTPStatusError("erreur", request=request, response=httpx.Response(status, text="indisponible"))


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ValueError("Outil inconnu"), "Refusé, rien n'est écrit : Outil inconnu"),
        (notion_error(502), "Notion répond 502 : indisponible"),
        (httpx.ConnectTimeout("délai"), "Notion ne répond pas"),
        (deposit.notion.NotionRateLimitError("429"), "Notion limite les appels"),
    ],
)
def test_the_script_turns_each_failure_into_a_message(mocker, monkeypatch, error, message):
    monkeypatch.setattr(sys, "argv", ["deposit", "campagne.json", "--go"])
    mocker.patch.object(deposit, "run", side_effect=error)
    with pytest.raises(SystemExit, match=message):
        deposit.main()


def test_the_script_prints_what_run_returns(mocker, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["deposit", "campagne.json"])
    run = mocker.patch.object(deposit, "run", return_value="Vérification seulement")
    deposit.main()
    assert capsys.readouterr().out == "Vérification seulement\n"
    assert run.call_args.args[0].draft == "campagne.json"
    assert run.call_args.args[0].go is False
