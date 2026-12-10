"""
Pure (Streamlit-free) helpers for the "Parcours QPI (local)" page.

Holds the hardcoded test user (email, default password) and the
cultural survey (QPI) tree logic, so that they can be unit tested without a
running Streamlit app or pcapi backend.

The QPI is a tree, as returned by `GET /native/v1/cultural_survey/questions`:
some answers carry a `sub_question` (e.g. SORTIES/FESTIVAL -> FESTIVALS) that is
only asked when that answer is selected, exactly like in the mobile app.
"""

# Single hardcoded test user: nothing to choose, so nothing to get wrong.
TEST_USER_EMAIL = "test-qpi+e2e@example.com"
# Matches `pcapi.settings.TEST_DEFAULT_PASSWORD`, the password set by pcapi's user factories.
TEST_USER_PASSWORD = "user@AZERTY123"


def get_root_question_ids(questions: list[dict]) -> list[str]:
    """IDs of the questions that are not the `sub_question` of any answer, in API order."""
    sub_question_ids = {
        answer["sub_question"] for question in questions for answer in question["answers"] if answer.get("sub_question")
    }
    return [question["id"] for question in questions if question["id"] not in sub_question_ids]


def build_question_queue(questions: list[dict], selections: dict[str, list[str]]) -> list[str]:
    """Ordered list of question IDs to ask, given the answers selected so far.

    Root questions are asked in API order; a sub-question is inserted right after its
    parent question, only if the answer opening it is currently selected.
    """
    questions_by_id = {question["id"]: question for question in questions}
    queue: list[str] = []

    def _visit(question_id: str) -> None:
        if question_id in queue or question_id not in questions_by_id:
            return
        queue.append(question_id)
        selected_answer_ids = set(selections.get(question_id, []))
        for answer in questions_by_id[question_id]["answers"]:
            sub_question_id = answer.get("sub_question")
            if sub_question_id and answer["id"] in selected_answer_ids:
                _visit(sub_question_id)

    for root_question_id in get_root_question_ids(questions):
        _visit(root_question_id)
    return queue


def build_answers_payload(questions: list[dict], selections: dict[str, list[str]]) -> dict:
    """Body for `POST /native/v1/cultural_survey/answers`.

    Only questions still reachable in the tree (see `build_question_queue`) and with at
    least one selected answer are sent: skipped questions and orphaned sub-questions
    (whose parent answer was deselected) are dropped.
    """
    return {
        "answers": [
            {"questionId": question_id, "answerIds": list(selections[question_id])}
            for question_id in build_question_queue(questions, selections)
            if selections.get(question_id)
        ]
    }
