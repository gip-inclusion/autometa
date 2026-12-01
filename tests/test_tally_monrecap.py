from datetime import UTC, datetime, timedelta

import pytest

from lib.tally_monrecap import (
    _filter_new,
    _format_field,
    _format_submission,
    _is_pii,
    _start_date,
    _submission_time,
)


def make_sub(submitted_at: str, fields: list[dict] | None = None) -> dict:
    return {"submittedAt": submitted_at, "fields": fields or []}


class TestStartDate:
    def test_with_cursor_returns_day_before(self):
        cursor = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
        assert _start_date(cursor) == "2026-11-19"

    def test_no_cursor_returns_30_days_ago(self):
        result = _start_date(None)
        parsed = datetime.fromisoformat(result).date()
        today = datetime.now(UTC).date()
        assert today - timedelta(days=31) <= parsed <= today


class TestSubmissionTime:
    def test_submitted_at(self):
        sub = {"submittedAt": "2026-11-25T10:30:00Z"}
        t = _submission_time(sub)
        assert t == datetime(2026, 11, 25, 10, 30, tzinfo=UTC)

    def test_created_at_fallback(self):
        sub = {"createdAt": "2026-11-01T08:00:00+00:00"}
        t = _submission_time(sub)
        assert t == datetime(2026, 11, 1, 8, 0, tzinfo=UTC)

    def test_missing_timestamp(self):
        assert _submission_time({"fields": []}) is None


class TestIsPii:
    @pytest.mark.parametrize(
        ("label", "q_type", "expected"),
        [
            ("Email", "", True),
            ("Votre e-mail", "", True),
            ("", "INPUT_EMAIL", True),
            ("", "INPUT_PHONE", True),
            ("Nom de votre structure", "", True),
            ("Organisation", "", True),
            ("Société", "", True),
            ("Ce que vous avez apprécié", "TEXTAREA", False),
            ("Note globale", "RATING", False),
            ("Fréquence d'utilisation", "MULTIPLE_CHOICE", False),
        ],
    )
    def test_is_pii(self, label, q_type, expected):
        assert _is_pii(label, q_type) is expected


class TestFormatField:
    def test_pii_field_skipped(self):
        assert _format_field({"label": "Email", "type": "INPUT_EMAIL", "value": "x@y.com"}) is None

    def test_pii_label_skipped(self):
        assert _format_field({"label": "Votre structure", "type": "INPUT_TEXT", "value": "Mairie"}) is None

    def test_empty_value_skipped(self):
        assert _format_field({"label": "Commentaire", "type": "TEXTAREA", "value": ""}) is None

    def test_none_value_skipped(self):
        assert _format_field({"label": "Commentaire", "type": "TEXTAREA", "value": None}) is None

    def test_empty_list_skipped(self):
        assert _format_field({"label": "Choix", "type": "MULTIPLE_CHOICE", "value": []}) is None

    def test_normal_text_field(self):
        field = {"label": "Ce que vous avez apprécié", "type": "TEXTAREA", "value": "Très facile à utiliser"}
        assert _format_field(field) == "**Ce que vous avez apprécié** : Très facile à utiliser"

    def test_multiple_choice_joined(self):
        field = {"label": "Fréquence", "type": "MULTIPLE_CHOICE", "value": ["Hebdomadaire", "Mensuel"]}
        assert _format_field(field) == "**Fréquence** : Hebdomadaire, Mensuel"

    def test_no_label_uses_value_only(self):
        field = {"label": "", "type": "TEXTAREA", "value": "Contenu libre"}
        assert _format_field(field) == "Contenu libre"


class TestFormatSubmission:
    def test_includes_index_date_and_non_pii_fields(self):
        sub = {
            "submittedAt": "2026-11-25T10:30:00Z",
            "fields": [
                {"label": "Note", "type": "RATING", "value": 5},
                {"label": "Email", "type": "INPUT_EMAIL", "value": "x@y.com"},
                {"label": "Commentaire", "type": "TEXTAREA", "value": "Super outil !"},
            ],
        }
        result = _format_submission(1, 3, sub)
        assert "Réponse 1/3" in result
        assert "2026-11-25 10:30 UTC" in result
        assert "**Note** : 5" in result
        assert "**Commentaire** : Super outil !" in result
        assert "x@y.com" not in result

    def test_missing_timestamp(self):
        sub = {"fields": [{"label": "Note", "type": "RATING", "value": 4}]}
        result = _format_submission(2, 5, sub)
        assert "Réponse 2/5" in result
        assert "date inconnue" in result


class TestFilterNew:
    def test_no_cursor_returns_all(self):
        subs = [make_sub("2026-11-01T10:00:00Z"), make_sub("2026-11-15T10:00:00Z")]
        assert _filter_new(subs, None) == subs

    def test_keeps_newer_than_cursor(self):
        cursor = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
        subs = [
            make_sub("2026-11-05T10:00:00Z"),
            make_sub("2026-11-10T00:00:00Z"),  # equal → excluded
            make_sub("2026-11-15T10:00:00Z"),
        ]
        result = _filter_new(subs, cursor)
        assert len(result) == 1
        assert result[0]["submittedAt"] == "2026-11-15T10:00:00Z"

    def test_missing_timestamp_excluded(self):
        subs = [{"fields": []}]
        assert _filter_new(subs, datetime(2026, 1, 1, tzinfo=UTC)) == []


class TestMain:
    def test_no_new_submissions_prints_message(self, mocker, capsys):
        cursor = datetime(2026, 11, 25, 0, 0, tzinfo=UTC)
        mocker.patch("lib.tally_monrecap._read_cursor", return_value=cursor)
        write_cursor = mocker.patch("lib.tally_monrecap._write_cursor")

        cls = mocker.patch("lib.tally_monrecap.TallyClient")
        inst = cls.return_value.__enter__.return_value
        inst.get_form.return_value = {"name": "Mon formulaire"}
        inst.iter_submissions.return_value = iter([make_sub("2026-11-20T10:00:00Z")])

        from lib.tally_monrecap import main

        main()

        out = capsys.readouterr().out
        assert "Aucune nouvelle réponse" in out
        write_cursor.assert_not_called()

    def test_new_submissions_printed_and_cursor_updated(self, mocker, capsys):
        cursor = datetime(2026, 11, 20, 0, 0, tzinfo=UTC)
        mocker.patch("lib.tally_monrecap._read_cursor", return_value=cursor)
        write_cursor = mocker.patch("lib.tally_monrecap._write_cursor")

        cls = mocker.patch("lib.tally_monrecap.TallyClient")
        inst = cls.return_value.__enter__.return_value
        inst.get_form.return_value = {"name": "Questionnaire satisfaction"}
        inst.iter_submissions.return_value = iter([
            make_sub(
                "2026-11-25T14:00:00Z",
                [{"label": "Avis", "type": "TEXTAREA", "value": "Très utile !"}],
            ),
            make_sub(
                "2026-11-26T09:00:00Z",
                [{"label": "Note", "type": "RATING", "value": 5}],
            ),
        ])

        from lib.tally_monrecap import main

        main()

        out = capsys.readouterr().out
        assert "Questionnaire satisfaction" in out
        assert "2 réponse(s)" in out or "2 nouvelles réponses" in out or "Nouvelles réponses" in out
        assert "Très utile !" in out
        write_cursor.assert_called_once()
        called_cursor = write_cursor.call_args[0][0]
        assert called_cursor == datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
