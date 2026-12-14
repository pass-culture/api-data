"""
Clickable tile grid for one cultural survey (QPI) question.

Each answer is a full-width button: "primary" when selected, "secondary" otherwise.
Clicking a tile toggles the answer in `st.session_state[selections_key][question_id]`.
"""

import streamlit as st


TILES_PER_ROW = 3

TILES_STYLE = """
<style>
.st-key-qpi-tiles button {
    min-height: 96px;
    white-space: normal;
}
</style>
"""


def _toggle_answer(selections_key: str, question_id: str, answer_id: str) -> None:
    selections: dict[str, list[str]] = st.session_state[selections_key]
    selected_answer_ids = selections.get(question_id, [])
    if answer_id in selected_answer_ids:
        selections[question_id] = [selected_id for selected_id in selected_answer_ids if selected_id != answer_id]
    else:
        selections[question_id] = [*selected_answer_ids, answer_id]


def render_question_tiles(question: dict, selections_key: str) -> None:
    """Render the answers of `question` as a grid of toggleable tiles.

    Args:
        question: A question from `GET /native/v1/cultural_survey/questions`.
        selections_key: `st.session_state` key holding `{question_id: [answer_id, ...]}`.
    """
    st.markdown(TILES_STYLE, unsafe_allow_html=True)
    selected_answer_ids = set(st.session_state[selections_key].get(question["id"], []))
    answers = question["answers"]

    with st.container(key="qpi-tiles"):
        for row_start in range(0, len(answers), TILES_PER_ROW):
            columns = st.columns(TILES_PER_ROW)
            for column, answer in zip(columns, answers[row_start : row_start + TILES_PER_ROW], strict=False):
                is_selected = answer["id"] in selected_answer_ids
                label = f"{'✅ ' if is_selected else ''}**{answer['title']}**"
                if answer.get("subtitle"):
                    label += f"  \n{answer['subtitle']}"
                if answer.get("sub_question"):
                    label += "  \n_↳ ouvre une sous-question_"
                with column:
                    st.button(
                        label,
                        key=f"qpi-tile-{question['id']}-{answer['id']}",
                        type="primary" if is_selected else "secondary",
                        width="stretch",
                        on_click=_toggle_answer,
                        args=(selections_key, question["id"], answer["id"]),
                    )
