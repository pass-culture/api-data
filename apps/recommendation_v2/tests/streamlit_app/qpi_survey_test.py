"""Unit tests for the pure QPI workflow helpers of the Streamlit app (`streamlit/services/qpi_survey.py`)."""

import importlib.util
from pathlib import Path


# `streamlit/services` would clash with `src/services` on `sys.path`: load the module by file path.
_MODULE_PATH = Path(__file__).resolve().parents[2] / "streamlit" / "services" / "qpi_survey.py"
_spec = importlib.util.spec_from_file_location("streamlit_qpi_survey", _MODULE_PATH)
assert _spec is not None
assert _spec.loader is not None
qpi_survey = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(qpi_survey)


QUESTIONS = [
    {
        "id": "SORTIES",
        "title": "Sorties",
        "answers": [
            {"id": "FESTIVAL", "title": "Festival", "sub_question": "FESTIVALS"},
            {"id": "SPECTACLE", "title": "Spectacle", "sub_question": "SPECTACLES"},
            {"id": "CINEMA", "title": "Cinéma", "sub_question": None},
        ],
    },
    {"id": "FESTIVALS", "title": "Festivals", "answers": [{"id": "FESTIVAL_MUSIQUE", "title": "Musique"}]},
    {"id": "SPECTACLES", "title": "Spectacles", "answers": [{"id": "SPECTACLE_CIRQUE", "title": "Cirque"}]},
    {"id": "LIVRES", "title": "Livres", "answers": [{"id": "ROMANS", "title": "Romans"}]},
    {"id": "MUSIQUES", "title": "Musiques", "answers": [{"id": "RAP", "title": "Rap"}]},
]


class TestUserTest:
    def test_hardcoded_test_user(self):
        assert qpi_survey.TEST_USER_EMAIL == "test-qpi+e2e@example.com"
        assert qpi_survey.TEST_USER_PASSWORD == "user@AZERTY123"


class BuildQuestionQueueTest:
    def test_only_root_questions_without_selection(self):
        assert qpi_survey.build_question_queue(QUESTIONS, {}) == ["SORTIES", "LIVRES", "MUSIQUES"]

    def test_sub_questions_inserted_after_parent_in_answer_order(self):
        selections = {"SORTIES": ["SPECTACLE", "FESTIVAL"]}
        assert qpi_survey.build_question_queue(QUESTIONS, selections) == [
            "SORTIES",
            "FESTIVALS",
            "SPECTACLES",
            "LIVRES",
            "MUSIQUES",
        ]

    def test_answer_without_sub_question_adds_nothing(self):
        assert qpi_survey.build_question_queue(QUESTIONS, {"SORTIES": ["CINEMA"]}) == ["SORTIES", "LIVRES", "MUSIQUES"]


class BuildAnswersPayloadTest:
    def test_skipped_and_orphaned_sub_questions_are_dropped(self):
        selections = {
            "SORTIES": ["CINEMA"],
            # FESTIVAL was deselected from SORTIES: this sub-question is no longer reachable.
            "FESTIVALS": ["FESTIVAL_MUSIQUE"],
            "LIVRES": [],
            "MUSIQUES": ["RAP"],
        }
        assert qpi_survey.build_answers_payload(QUESTIONS, selections) == {
            "answers": [
                {"questionId": "SORTIES", "answerIds": ["CINEMA"]},
                {"questionId": "MUSIQUES", "answerIds": ["RAP"]},
            ]
        }

    def test_reachable_sub_question_is_sent(self):
        selections = {"SORTIES": ["FESTIVAL"], "FESTIVALS": ["FESTIVAL_MUSIQUE"]}
        assert qpi_survey.build_answers_payload(QUESTIONS, selections) == {
            "answers": [
                {"questionId": "SORTIES", "answerIds": ["FESTIVAL"]},
                {"questionId": "FESTIVALS", "answerIds": ["FESTIVAL_MUSIQUE"]},
            ]
        }

    def test_everything_skipped(self):
        assert qpi_survey.build_answers_payload(QUESTIONS, {}) == {"answers": []}
