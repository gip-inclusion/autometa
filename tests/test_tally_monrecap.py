from datetime import UTC, datetime, timedelta

from lib.tally_monrecap import (
    filter_new,
    format_response,
    format_submission,
    query_start,
    submission_time,
)

# Questions représentatives du vrai formulaire, dont le champ caché avec l'e-mail
QUESTIONS = {
    "xX94Bd": {"id": "xX94Bd", "type": "TEXTAREA", "title": "Un commentaire, une suggestion, une belle histoire ?"},
    "XxvEad": {"id": "XxvEad", "type": "RATING", "title": "Chances de recommander Mon Récap (0-10)"},
    "xX4dRr": {"id": "xX4dRr", "type": "HIDDEN_FIELDS", "title": ""},
}


def make_sub(submitted_at: str, responses: list[dict] | None = None) -> dict:
    return {"submittedAt": submitted_at, "responses": responses or []}


class TestQueryStart:
    def test_with_cursor_returns_day_before(self):
        cursor = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
        assert query_start(cursor) == "2026-11-19"

    def test_no_cursor_returns_30_days_ago(self):
        result = query_start(None)
        parsed = datetime.fromisoformat(result).date()
        today = datetime.now(UTC).date()
        assert today - timedelta(days=31) <= parsed <= today


class TestSubmissionTime:
    def test_submitted_at(self):
        sub = {"submittedAt": "2026-11-25T10:30:00Z"}
        t = submission_time(sub)
        assert t == datetime(2026, 11, 25, 10, 30, tzinfo=UTC)

    def test_created_at_fallback(self):
        sub = {"createdAt": "2026-11-01T08:00:00+00:00"}
        t = submission_time(sub)
        assert t == datetime(2026, 11, 1, 8, 0, tzinfo=UTC)

    def test_missing_timestamp(self):
        assert submission_time({"responses": []}) is None


class TestFormatResponse:
    def test_allowed_question_with_text(self):
        response = {"questionId": "xX94Bd", "answer": "Très utile !"}
        result = format_response(response, QUESTIONS)
        assert result == "**Un commentaire, une suggestion, une belle histoire ?** : Très utile !"

    def test_hidden_email_field_blocked(self):
        response = {"questionId": "xX4dRr", "answer": "user@example.com"}
        assert format_response(response, QUESTIONS) is None

    def test_unknown_question_id_blocked(self):
        response = {"questionId": "UNKNOWN99", "answer": "quelque chose"}
        assert format_response(response, QUESTIONS) is None

    def test_empty_answer(self):
        response = {"questionId": "xX94Bd", "answer": ""}
        assert format_response(response, QUESTIONS) is None

    def test_none_answer(self):
        response = {"questionId": "xX94Bd", "answer": None}
        assert format_response(response, QUESTIONS) is None

    def test_empty_list_answer(self):
        response = {"questionId": "XxvEad", "answer": []}
        assert format_response(response, QUESTIONS) is None

    def test_list_answer_joined(self):
        response = {"questionId": "XxvEad", "answer": ["Oui", "Non"]}
        result = format_response(response, QUESTIONS)
        assert result == "**Chances de recommander Mon Récap (0-10)** : Oui, Non"

    def test_no_title_uses_answer_only(self):
        response = {"questionId": "lbVK5o", "answer": "Contenu libre"}
        result = format_response(response, {})
        assert result == "Contenu libre"


class TestFormatSubmission:
    def test_includes_index_date_and_allowed_responses(self):
        sub = {
            "submittedAt": "2026-11-25T10:30:00Z",
            "responses": [
                {"questionId": "xX94Bd", "answer": "Super outil !"},
                {"questionId": "xX4dRr", "answer": "user@example.com"},
            ],
        }
        result = format_submission(1, 3, sub, QUESTIONS)
        assert "Réponse 1/3" in result
        assert "2026-11-25 10:30 UTC" in result
        assert "Super outil !" in result
        assert "user@example.com" not in result

    def test_email_never_appears_in_output(self):
        sub = {
            "submittedAt": "2026-11-25T10:30:00Z",
            "responses": [
                {"questionId": "xX4dRr", "answer": {"email": "secret@example.com", "type": "email"}},
            ],
        }
        result = format_submission(1, 1, sub, QUESTIONS)
        assert "secret@example.com" not in result
        assert "@" not in result

    def test_missing_timestamp(self):
        sub = {"responses": [{"questionId": "xX94Bd", "answer": "Utile"}]}
        result = format_submission(2, 5, sub, QUESTIONS)
        assert "Réponse 2/5" in result
        assert "date inconnue" in result


class TestFilterNew:
    def test_no_cursor_returns_all(self):
        subs = [make_sub("2026-11-01T10:00:00Z"), make_sub("2026-11-15T10:00:00Z")]
        assert filter_new(subs, None) == subs

    def test_keeps_newer_than_cursor(self):
        cursor = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
        subs = [
            make_sub("2026-11-05T10:00:00Z"),
            make_sub("2026-11-10T00:00:00Z"),  # égal → exclu
            make_sub("2026-11-15T10:00:00Z"),
        ]
        result = filter_new(subs, cursor)
        assert len(result) == 1
        assert result[0]["submittedAt"] == "2026-11-15T10:00:00Z"

    def test_missing_timestamp_excluded(self):
        subs = [{"responses": []}]
        assert filter_new(subs, datetime(2026, 1, 1, tzinfo=UTC)) == []


class TestMain:
    def test_no_new_submissions_prints_message(self, mocker, capsys):
        cursor = datetime(2026, 11, 25, 0, 0, tzinfo=UTC)
        mocker.patch("lib.tally_monrecap._read_cursor", return_value=cursor)
        write_cursor = mocker.patch("lib.tally_monrecap._write_cursor")

        cls = mocker.patch("lib.tally_monrecap.TallyClient")
        inst = cls.return_value.__enter__.return_value
        inst.get_form.return_value = {"name": "Mon formulaire"}
        inst.list_submissions.return_value = {"questions": [], "submissions": []}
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
        inst.list_submissions.return_value = {
            "questions": [
                {"id": "xX94Bd", "type": "TEXTAREA", "title": "Un commentaire"},
                {"id": "xX4dRr", "type": "HIDDEN_FIELDS", "title": ""},
            ],
        }
        inst.iter_submissions.return_value = iter([
            make_sub(
                "2026-11-25T14:00:00Z",
                [
                    {"questionId": "xX94Bd", "answer": "Très utile !"},
                    {"questionId": "xX4dRr", "answer": {"email": "user@example.com", "type": "email"}},
                ],
            ),
            make_sub(
                "2026-11-26T09:00:00Z",
                [{"questionId": "xX94Bd", "answer": "Super outil"}],
            ),
        ])

        from lib.tally_monrecap import main

        main()

        out = capsys.readouterr().out
        assert "Questionnaire satisfaction" in out
        assert "Nouvelles réponses complètes" in out
        assert ": 2" in out
        assert "Très utile !" in out
        assert "user@example.com" not in out
        write_cursor.assert_called_once()
        assert write_cursor.call_args[0][0] == datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
