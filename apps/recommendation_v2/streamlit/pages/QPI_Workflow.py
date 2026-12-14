"""
"Parcours QPI (local)" page for the Streamlit Recommendation Application.

Guided, end-to-end test of the QPI (cultural survey) -> playlist recommendation flow
against a local `pass-culture-main` backend (`pcapi`, Flask), see
`docs/qpi_gtl_labels_test_protocol.md`. Each step is locked until the previous one passed:

0. Prerequisites: pcapi API, Redis (required by signin), PostgreSQL and the local recommendation
   API are up, and pcapi is configured to call the latter (see `services/pcapi_env.py`).
1. Test user: a single hardcoded user (`TEST_USER_EMAIL`, pcapi's default test password),
   automatically reused if it exists or created otherwise — nothing to choose or type.
2. Automatic signin with that user, with a "Se reconnecter" button to refresh the JWT
   (also done automatically when pcapi answers 401).
3. QPI: questions from `GET cultural_survey/questions` rendered as tiles, one question per
   screen (sub-questions only appear when their parent answer is selected), then answers
   automatically submitted to `POST cultural_survey/answers`.
4. Recommendation: `POST recommendation/playlist` with `isQpi=true`.

The page intentionally exposes no generic route caller: it only drives this exact flow, with
the same HTTP routes as the mobile app.
"""

import re
import subprocess
import sys
from pathlib import Path

import requests

import streamlit as st


# Ensure internal imports from 'src' work smoothly (location presets are shared with the
# other pages, see components/sidebar.py).
sys.path.append(str(Path(__file__).resolve().parent.parent.parent / "src"))

# isort: split
from components.card_renderer import show_recommendations
from components.qpi_tiles import render_question_tiles
from components.request_debug import render_request_debug
from services.local_infra_checks import get_pcapi_redis_url
from services.local_infra_checks import get_recommendation_api_url
from services.local_infra_checks import is_postgres_up
from services.local_infra_checks import is_recommendation_api_up
from services.local_infra_checks import is_redis_up
from services.pass_culture_main_location import LOCAL_SETTINGS_PATH
from services.pass_culture_main_location import get_pass_culture_main_dir
from services.pass_culture_main_location import get_pass_culture_main_dir_error
from services.pass_culture_main_location import get_pcapi_dir
from services.pass_culture_main_location import pick_directory
from services.pass_culture_main_location import save_pass_culture_main_dir
from services.pcapi_client import QPI_PLAYLIST_BODY
from services.pcapi_client import QPI_PLAYLIST_PATH
from services.pcapi_client import build_pcapi_url
from services.pcapi_client import get_cultural_survey_questions
from services.pcapi_client import get_qpi_playlist
from services.pcapi_client import is_pcapi_up
from services.pcapi_client import post_cultural_survey_answers
from services.pcapi_client import signin
from services.pcapi_database import get_pcapi_database_url
from services.pcapi_database import get_user_qpi_answers
from services.pcapi_env import EXPECTED_LOCAL_RECOMMENDATION_API_URL
from services.pcapi_env import check_recommendation_env
from services.pcapi_env import load_pcapi_env
from services.pcapi_process_manager import create_or_get_test_user
from services.pcapi_process_manager import is_pcapi_dir_available
from services.pcapi_process_manager import read_log_tail
from services.pcapi_process_manager import start_pcapi
from services.pcapi_process_manager import stop_pcapi
from services.qpi_survey import TEST_USER_EMAIL
from services.qpi_survey import TEST_USER_PASSWORD
from services.qpi_survey import build_answers_payload
from services.qpi_survey import build_question_queue

from utils.location_presets import PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING


PCAPI_BASE_URL = "http://localhost:5001"
DOCKER_COMPOSE_COMMAND = "docker compose -f docker-compose-backend.yml up --detach postgres postgres-test redis"

# Session state keys, namespaced to avoid collisions with the other pages.
KEY_CHECKS = "qpi_wf_checks"
KEY_PASS_CULTURE_MAIN_DIR_INPUT = "qpi_wf_pass_culture_main_dir_input"
KEY_PASS_CULTURE_MAIN_DIR_ERROR = "qpi_wf_pass_culture_main_dir_error"
KEY_PCAPI_PROCESS = "qpi_wf_pcapi_process"
KEY_USER = "qpi_wf_user"
KEY_USER_ERROR = "qpi_wf_user_error"
KEY_ACCESS_TOKEN = "qpi_wf_access_token"
KEY_SIGNIN_ERROR = "qpi_wf_signin_error"
KEY_SESSION_EXPIRED_NOTICE = "qpi_wf_session_expired_notice"
KEY_QUESTIONS = "qpi_wf_questions"
KEY_SELECTIONS = "qpi_wf_selections"
KEY_QUESTION_INDEX = "qpi_wf_question_index"
KEY_SUBMITTED_PAYLOAD = "qpi_wf_submitted_payload"
KEY_SUBMIT_ERROR = "qpi_wf_submit_error"
KEY_PLAYLIST_RESPONSE = "qpi_wf_playlist_response"
KEY_PLAYLIST_LOCATION = "qpi_wf_playlist_location"

SURVEY_KEYS = (KEY_QUESTIONS, KEY_SELECTIONS, KEY_QUESTION_INDEX, KEY_SUBMITTED_PAYLOAD, KEY_SUBMIT_ERROR)


class SessionExpiredError(Exception):
    """Raised when pcapi answers 401: the short-lived JWT (~15 min) has expired."""


def main():
    st.set_page_config(page_title="Parcours QPI (local)", layout="wide")

    st.title("🧭 Parcours QPI (local) — pass-culture-main (pcapi)")
    st.markdown(
        "Teste de bout en bout le parcours **QPI → playlist de recommandation** sur un `pcapi` local "
        f"(`{PCAPI_BASE_URL}`). Chaque étape est débloquée par la précédente. "
        "Voir `docs/qpi_gtl_labels_test_protocol.md`."
    )

    with st.sidebar:
        st.header("Géolocalisation")
        latitude, longitude = _render_geolocation_section()
        st.markdown("---")
        _render_stored_qpi_answers_section()

    if not _render_prerequisites_step():
        return
    st.markdown("---")
    if not _render_user_step():
        return
    st.markdown("---")
    if not _render_signin_step():
        return
    st.markdown("---")
    try:
        if not _render_survey_step():
            return
        st.markdown("---")
        _render_recommendation_step(latitude, longitude)
    except SessionExpiredError:
        # Dropping the token triggers an automatic signin (step 2); the QPI progress is kept.
        st.session_state.pop(KEY_ACCESS_TOKEN, None)
        st.session_state[KEY_SESSION_EXPIRED_NOTICE] = True
        st.rerun()


# ---------------------------------------------------------------------------
# Step 0 — prerequisites
# ---------------------------------------------------------------------------


def _run_checks() -> dict[str, bool]:
    recommendation_env_checks = check_recommendation_env(load_pcapi_env())
    checks = {
        "pcapi": is_pcapi_up(PCAPI_BASE_URL),
        "redis": is_redis_up(),
        "postgres": is_postgres_up(),
        "recommendation_api": is_recommendation_api_up(),
        "pcapi_env": all(env_check.is_ok for env_check in recommendation_env_checks if env_check.is_required),
    }
    st.session_state[KEY_CHECKS] = checks
    return checks


def _render_prerequisites_step() -> bool:
    """Show the local infra status and pcapi's recommendation config. Returns True when everything is OK."""
    st.subheader("0. Prérequis")

    if not _render_pass_culture_main_dir_section():
        return False

    checks = st.session_state.get(KEY_CHECKS) or _run_checks()
    if st.button("🔄 Revérifier"):
        checks = _run_checks()

    col_pcapi, col_redis, col_postgres, col_recommendation_api = st.columns(4)
    with col_pcapi:
        _render_check("API pcapi", is_ok=checks["pcapi"], caption=f"`GET {PCAPI_BASE_URL}/health/api`")
    with col_redis:
        _render_check("Redis", is_ok=checks["redis"], caption=f"`{get_pcapi_redis_url()}` — requis pour le signin")
    with col_postgres:
        _render_check(
            "PostgreSQL",
            is_ok=checks["postgres"],
            caption=f"`{_mask_password(get_pcapi_database_url())}` — requis pour créer l'utilisateur",
        )
    with col_recommendation_api:
        _render_check(
            "API reco locale",
            is_ok=checks["recommendation_api"],
            caption=f"`GET {get_recommendation_api_url()}/` — appelée par pcapi pour la playlist",
        )
    st.caption(f"URLs lues dans `{get_pcapi_dir()}/.env.development` surchargé par `.env.local.secret`, comme pcapi.")

    if not (checks["redis"] and checks["postgres"]):
        st.info(
            "Démarrer PostgreSQL et Redis (installation native, ou via Docker) :\n\n"
            f"```bash\ncd {get_pass_culture_main_dir()}\n{DOCKER_COMPOSE_COMMAND}\n```"
        )
    if not checks["recommendation_api"]:
        st.info(
            "Démarrer l'API de recommandation locale :\n\n```bash\ncd api-data/apps/recommendation_v2\nmake start\n```"
        )

    _render_pcapi_env_checks(is_ok=checks["pcapi_env"])
    _render_pcapi_launcher(is_up=checks["pcapi"])

    return all(checks.values())


def _render_pass_culture_main_dir_section() -> bool:
    """Where the local `pass-culture-main` repo is. Returns True when the path is a valid checkout."""
    pass_culture_main_dir = get_pass_culture_main_dir()
    path_error = get_pass_culture_main_dir_error(pass_culture_main_dir)

    # Seeded through session state (not `value=`) so the folder picker callback can overwrite it.
    if KEY_PASS_CULTURE_MAIN_DIR_INPUT not in st.session_state:
        st.session_state[KEY_PASS_CULTURE_MAIN_DIR_INPUT] = str(pass_culture_main_dir or "")

    with st.expander(
        f"{'✅' if path_error is None else '❌'} Repo pass-culture-main : `{pass_culture_main_dir or 'non renseigné'}`",
        expanded=path_error is not None,
    ):
        st.text_input(
            "Chemin du repo pass-culture-main",
            key=KEY_PASS_CULTURE_MAIN_DIR_INPUT,
            placeholder="/Users/<moi>/Projects/pass-culture-main",
            help=f"Enregistré dans `{LOCAL_SETTINGS_PATH.name}` (dossier `streamlit/`, gitignoré).",
        )
        col_browse, col_save = st.columns(2)
        with col_browse:
            st.button(
                "📂 Parcourir…",
                key="qpi-wf-browse-pass-culture-main-dir",
                on_click=_browse_pass_culture_main_dir,
                width="stretch",
            )
        with col_save:
            st.button(
                "💾 Enregistrer",
                key="qpi-wf-save-pass-culture-main-dir",
                on_click=_save_pass_culture_main_dir,
                width="stretch",
            )
        input_error = st.session_state.get(KEY_PASS_CULTURE_MAIN_DIR_ERROR)
        if input_error:
            st.error(input_error)
        elif path_error:
            st.error(path_error)

    return path_error is None


def _browse_pass_culture_main_dir() -> None:
    """Fill the path input from the OS folder picker, then save it right away if it's valid."""
    current_input = st.session_state.get(KEY_PASS_CULTURE_MAIN_DIR_INPUT, "").strip()
    try:
        chosen_dir = pick_directory(Path(current_input).expanduser() if current_input else None)
    except RuntimeError as error:
        st.session_state[KEY_PASS_CULTURE_MAIN_DIR_ERROR] = f"{error} — saisissez le chemin à la main."
        return
    if chosen_dir is None:
        return
    st.session_state[KEY_PASS_CULTURE_MAIN_DIR_INPUT] = str(chosen_dir)
    _save_pass_culture_main_dir()


def _save_pass_culture_main_dir() -> None:
    raw_input = st.session_state.get(KEY_PASS_CULTURE_MAIN_DIR_INPUT, "").strip()
    new_dir = Path(raw_input).expanduser().resolve() if raw_input else None
    path_error = get_pass_culture_main_dir_error(new_dir)
    if path_error or new_dir is None:
        st.session_state[KEY_PASS_CULTURE_MAIN_DIR_ERROR] = path_error
        return
    previous_dir = get_pass_culture_main_dir()
    save_pass_culture_main_dir(new_dir)
    if previous_dir is None or previous_dir.resolve() != new_dir:
        _reset_workflow_for_new_pass_culture_main_dir()
    st.session_state[KEY_PASS_CULTURE_MAIN_DIR_INPUT] = str(new_dir)
    st.session_state.pop(KEY_PASS_CULTURE_MAIN_DIR_ERROR, None)


def _reset_workflow_for_new_pass_culture_main_dir() -> None:
    """Another repo means another config/DB: redo every step (a pcapi launched from here is kept to be stopped)."""
    for key in list(st.session_state):
        if isinstance(key, str) and key.startswith("qpi_wf_") and key != KEY_PCAPI_PROCESS:
            del st.session_state[key]


def _render_pcapi_env_checks(*, is_ok: bool) -> None:
    """Show the pcapi variables needed to call the local recommendation API."""
    with st.expander(
        f"{'✅' if is_ok else '❌'} Config pcapi → API reco locale (`.env.local.secret`)", expanded=not is_ok
    ):
        for env_check in check_recommendation_env(load_pcapi_env()):
            icon = "✅" if env_check.is_ok else ("❌" if env_check.is_required else "⚠️")
            st.markdown(
                f"{icon} `{env_check.name}` = `{env_check.current_value or '(absent)'}` "
                f"— attendu : `{env_check.expected_value}`"
            )
        if not is_ok:
            st.markdown(
                f"Ajouter dans `{get_pcapi_dir()}/.env.local.secret`, puis **redémarrer pcapi** "
                "(les fichiers `.env` ne sont lus qu'au démarrage) :"
            )
            st.code(
                f"RECOMMENDATION_BACKEND=pcapi.connectors.recommendation.HttpBackend\n"
                f"RECOMMENDATION_API_AUTHENTICATION_TOKEN=local\n"
                f"RECOMMENDATION_API_URL={EXPECTED_LOCAL_RECOMMENDATION_API_URL}\n"
                f"ENABLE_EMAIL_CONFIRMATION_BYPASS=1",
                language="bash",
            )


def _mask_password(url: str) -> str:
    return re.sub(r"://([^:/@]+):[^@]+@", r"://\1:***@", url)


def _render_check(label: str, *, is_ok: bool, caption: str) -> None:
    if is_ok:
        st.success(f"✅ {label}")
    else:
        st.error(f"❌ {label}")
    st.caption(caption)


def _render_pcapi_launcher(*, is_up: bool) -> None:
    """One-click start/stop of a local `pcapi` process (Postgres/Redis must already run)."""
    managed_process = st.session_state.get(KEY_PCAPI_PROCESS)
    is_managed_running = managed_process is not None and managed_process.poll() is None

    if managed_process is not None and is_managed_running and st.button("🛑 Arrêter pcapi"):
        stop_pcapi(managed_process)
        del st.session_state[KEY_PCAPI_PROCESS]
        _run_checks()
        st.rerun()

    if not is_up and not is_managed_running:
        if is_pcapi_dir_available():
            if st.button("🚀 Démarrer pcapi", type="primary"):
                st.session_state[KEY_PCAPI_PROCESS] = start_pcapi()
                st.rerun()
        else:
            st.info(
                "Démarrer pcapi dans un terminal dédié :\n\n"
                f"```bash\ncd {get_pcapi_dir()}\nsource .venv/bin/activate\ncommand python src/pcapi/app.py\n```"
            )

    if managed_process is not None:
        if not is_up:
            st.caption("pcapi démarre… cliquez sur **🔄 Revérifier** dans quelques secondes.")
        with st.expander("📜 Logs pcapi (processus lancé depuis cette page)", expanded=not is_up):
            st.button("🔄 Rafraîchir les logs")
            st.code(read_log_tail() or "(pas encore de logs)", language=None)


# ---------------------------------------------------------------------------
# Step 1 — test user
# ---------------------------------------------------------------------------


def _render_user_step() -> bool:
    """Automatically get or create the hardcoded test user. Returns True once it exists."""
    st.subheader("1. Utilisateur de test")

    user = st.session_state.get(KEY_USER)
    if user:
        status = "créé" if user["created"] else "existant, réutilisé"
        st.success(f"👤 **{user['email']}** (id `{user['id']}`, {status}).")
        return True

    if not is_pcapi_dir_available():
        st.error(f"Virtualenv pcapi introuvable (`{get_pcapi_dir()}/.venv`) : impossible de créer l'utilisateur.")
        return False

    # Errors are kept in session state so that a failure isn't retried on every rerun.
    user_error = st.session_state.get(KEY_USER_ERROR)
    if user_error is None:
        with st.spinner(f"Récupération / création de {TEST_USER_EMAIL} via `flask shell`…"):
            try:
                st.session_state[KEY_USER] = create_or_get_test_user(TEST_USER_EMAIL)
            except (OSError, RuntimeError, TimeoutError, subprocess.SubprocessError) as error:
                st.session_state[KEY_USER_ERROR] = str(error)
        st.rerun()

    st.error(f"Échec de la récupération / création de {TEST_USER_EMAIL}.")
    st.code(user_error, language=None)
    st.button("🔄 Réessayer", key="qpi-wf-retry-user", on_click=st.session_state.pop, args=(KEY_USER_ERROR, None))
    return False


# ---------------------------------------------------------------------------
# Step 2 — signin
# ---------------------------------------------------------------------------


def _render_signin_step() -> bool:
    """Automatically sign in as the test user. Returns True once a JWT is available.

    A "Se reconnecter" button refreshes the short-lived JWT (~15 min) without losing the QPI progress.
    """
    st.subheader("2. Connexion")

    if st.session_state.get(KEY_ACCESS_TOKEN) is None:
        signin_error = st.session_state.get(KEY_SIGNIN_ERROR)
        if signin_error is None:
            _signin()
            st.rerun()
        st.error(f"Échec de la connexion de {TEST_USER_EMAIL}.")
        st.code(signin_error, language=None)
        st.caption("Vérifiez que Redis tourne (étape 0) : il est obligatoire pour le signin.")
        st.button(
            "🔄 Réessayer", key="qpi-wf-retry-signin", on_click=st.session_state.pop, args=(KEY_SIGNIN_ERROR, None)
        )
        return False

    expired_notice = st.session_state.pop(KEY_SESSION_EXPIRED_NOTICE, None)
    if expired_notice:
        st.info("⏱ Le token avait expiré (401) : reconnexion automatique effectuée, relancez votre dernière action.")
    col_status, col_refresh = st.columns([4, 1])
    with col_status:
        st.success(f"🔓 Connecté en tant que **{TEST_USER_EMAIL}**.")
    with col_refresh:
        st.button("🔄 Se reconnecter", width="stretch", help="Rafraîchit le token JWT (~15 min).", on_click=_signin)
    return True


def _signin() -> None:
    """Sign in as the test user and store the JWT (or the error) in session state."""
    st.session_state.pop(KEY_ACCESS_TOKEN, None)
    st.session_state.pop(KEY_SIGNIN_ERROR, None)
    try:
        response = signin(PCAPI_BASE_URL, TEST_USER_EMAIL, TEST_USER_PASSWORD)
    except requests.exceptions.RequestException as error:
        st.session_state[KEY_SIGNIN_ERROR] = f"{error}\n\n{_error_body(error)}"
        return
    st.session_state[KEY_ACCESS_TOKEN] = response["accessToken"]


# ---------------------------------------------------------------------------
# Step 3 — QPI wizard
# ---------------------------------------------------------------------------


def _render_survey_step() -> bool:
    """One question per screen, then automatic submission. Returns True once submitted."""
    st.subheader("3. Questionnaire QPI")

    questions = _load_questions()
    if questions is None:
        return False

    if st.session_state.get(KEY_SUBMITTED_PAYLOAD) is not None:
        _render_submitted_summary(questions)
        return True

    selections: dict[str, list[str]] = st.session_state.setdefault(KEY_SELECTIONS, {})
    queue = build_question_queue(questions, selections)
    question_index = st.session_state.setdefault(KEY_QUESTION_INDEX, 0)

    if question_index >= len(queue):
        return _submit_answers(questions)

    questions_by_id = {question["id"]: question for question in questions}
    question = questions_by_id[queue[question_index]]
    is_last_question = question_index == len(queue) - 1

    st.progress((question_index + 1) / len(queue), text=f"Question {question_index + 1} / {len(queue)}")
    st.markdown(f"#### {question['title']}")
    st.caption(f"`{question['id']}` — sélection multiple, cliquez sur une tuile pour la (dé)sélectionner.")
    render_question_tiles(question, KEY_SELECTIONS)

    col_previous, col_skip, col_next = st.columns(3)
    with col_previous:
        st.button(
            "⬅️ Précédent",
            width="stretch",
            disabled=question_index == 0,
            on_click=_go_to_question,
            args=(question_index - 1,),
        )
    with col_skip:
        st.button("⏭️ Passer", width="stretch", on_click=_skip_question, args=(question["id"], question_index))
    with col_next:
        st.button(
            "✅ Terminer et soumettre" if is_last_question else "Suivant ➡️",
            type="primary",
            width="stretch",
            on_click=_go_to_question,
            args=(question_index + 1,),
        )
    return False


def _load_questions() -> list[dict] | None:
    if st.session_state.get(KEY_QUESTIONS) is None:
        with st.spinner("Chargement des questions (GET cultural_survey/questions)…"):
            try:
                st.session_state[KEY_QUESTIONS] = get_cultural_survey_questions(
                    PCAPI_BASE_URL, st.session_state[KEY_ACCESS_TOKEN]
                )
            except requests.exceptions.RequestException as error:
                _raise_if_session_expired(error)
                st.error(f"Impossible de charger les questions QPI : {error}")
                _render_error_body(error)
                st.button("🔄 Réessayer")
                return None
    return st.session_state[KEY_QUESTIONS]


def _go_to_question(question_index: int) -> None:
    st.session_state[KEY_QUESTION_INDEX] = max(question_index, 0)


def _skip_question(question_id: str, question_index: int) -> None:
    # Clearing the answers also drops the sub-questions they opened from the queue.
    st.session_state[KEY_SELECTIONS].pop(question_id, None)
    _go_to_question(question_index + 1)


def _submit_answers(questions: list[dict]) -> bool:
    payload = build_answers_payload(questions, st.session_state[KEY_SELECTIONS])

    if st.session_state.get(KEY_SUBMIT_ERROR) is None:
        with st.spinner("Soumission des réponses (POST cultural_survey/answers)…"):
            try:
                post_cultural_survey_answers(PCAPI_BASE_URL, st.session_state[KEY_ACCESS_TOKEN], payload)
            except requests.exceptions.RequestException as error:
                _raise_if_session_expired(error)
                st.session_state[KEY_SUBMIT_ERROR] = f"{error}\n\n{_error_body(error)}"
            else:
                st.session_state[KEY_SUBMITTED_PAYLOAD] = payload
                st.rerun()

    st.error("Échec de la soumission des réponses QPI.")
    st.code(st.session_state[KEY_SUBMIT_ERROR], language=None)
    col_retry, col_back = st.columns(2)
    with col_retry:
        st.button("🔄 Réessayer", on_click=_clear_submit_error)
    with col_back:
        st.button("⬅️ Revenir au questionnaire", on_click=_back_to_last_question)
    return False


def _clear_submit_error() -> None:
    st.session_state.pop(KEY_SUBMIT_ERROR, None)


def _back_to_last_question() -> None:
    _clear_submit_error()
    queue = build_question_queue(st.session_state[KEY_QUESTIONS], st.session_state[KEY_SELECTIONS])
    _go_to_question(len(queue) - 1)


def _render_submitted_summary(questions: list[dict]) -> None:
    payload = st.session_state[KEY_SUBMITTED_PAYLOAD]
    st.success("📨 Réponses QPI soumises (POST cultural_survey/answers → 204).")
    if not payload["answers"]:
        st.warning("Toutes les questions ont été passées : aucune réponse envoyée.")

    titles_by_question_id = {question["id"]: question["title"] for question in questions}
    answer_titles = {answer["id"]: answer["title"] for question in questions for answer in question["answers"]}
    for answer in payload["answers"]:
        st.markdown(
            f"- **{titles_by_question_id.get(answer['questionId'], answer['questionId'])}** : "
            + ", ".join(answer_titles.get(answer_id, answer_id) for answer_id in answer["answerIds"])
        )
    with st.expander("Payload envoyé"):
        st.json(payload)

    if st.button("🔁 Recommencer le QPI"):
        _reset_survey()
        st.rerun()


# ---------------------------------------------------------------------------
# Step 4 — playlist recommendation
# ---------------------------------------------------------------------------


def _render_recommendation_step(latitude: float | None, longitude: float | None) -> None:
    st.subheader("4. Playlist de recommandation basée sur le QPI")
    st.caption(
        '`POST /native/v1/recommendation/playlist` avec `{"isQpi": true}`'
        + (
            f" et la géolocalisation de la barre latérale (lat={latitude}, lon={longitude})."
            if latitude is not None
            else "."
        )
    )

    # The playlist depends on the location: a new location means a new playlist, not stale distances.
    if st.session_state.get(KEY_PLAYLIST_LOCATION) != (latitude, longitude):
        st.session_state.pop(KEY_PLAYLIST_RESPONSE, None)

    if st.button("✨ Obtenir la playlist QPI", type="primary"):
        with st.spinner("Appel en cours…"):
            try:
                response = get_qpi_playlist(PCAPI_BASE_URL, st.session_state[KEY_ACCESS_TOKEN], latitude, longitude)
            except requests.exceptions.RequestException as error:
                st.error(f"Erreur lors de l'appel : {error}")
                return
        if response.status_code == requests.codes.unauthorized:
            raise SessionExpiredError
        st.session_state[KEY_PLAYLIST_RESPONSE] = response
        st.session_state[KEY_PLAYLIST_LOCATION] = (latitude, longitude)

    response = st.session_state.get(KEY_PLAYLIST_RESPONSE)
    if response is not None:
        _render_playlist_response(response, latitude, longitude, 20)


def _render_playlist_response(
    response: requests.Response, latitude: float | None, longitude: float | None, max_offers_to_fetch: int
) -> None:
    response_json = _safe_json(response)
    reco_params = response_json.get("params") if isinstance(response_json, dict) else None
    reco_params = reco_params if isinstance(reco_params, dict) else {}

    render_request_debug(
        method="POST",
        url=build_pcapi_url(PCAPI_BASE_URL, QPI_PLAYLIST_PATH),
        query_params=(
            {"latitude": latitude, "longitude": longitude} if latitude is not None and longitude is not None else None
        ),
        body=QPI_PLAYLIST_BODY,
    )

    status_color = "#4caf50" if response.ok else "#f44336"
    st.markdown(
        f"""
        <div style="display: flex; gap: 24px; align-items: center; background-color: #f8f9fa;
        padding: 12px 16px; border-radius: 8px; border: 1px solid #e9ecef; margin: 12px 0; color: #1f2937;">
            <div style="font-size: 14px;">
                <b>Statut :</b>
                <span style="color:{status_color}; font-weight:700;">{response.status_code}</span>
            </div>
            <div style="font-size: 14px;"><b>⏱ Temps d'exécution :</b> {response.elapsed.total_seconds():.2f}s</div>
            <div style="font-size: 14px;"><b>⚙️ Origine :</b> {_format_param(reco_params.get("recoOrigin"))}</div>
            <div style="font-size: 14px;"><b>🧠 Modèle :</b> {_format_param(reco_params.get("modelOrigin"))}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    with st.expander("Réponse brute", expanded=not response.ok):
        st.json(response_json)

    offer_ids = response_json.get("playlistRecommendedOffers") if isinstance(response_json, dict) else None
    if offer_ids:
        show_recommendations(
            offer_ids=offer_ids,
            max_offers_to_fetch=max_offers_to_fetch,
            latitude=latitude,
            longitude=longitude,
            title="Recommandations QPI",
        )
    elif response.ok:
        st.info("Aucune offre recommandée dans la réponse.")


# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------


def _render_geolocation_section() -> tuple[float | None, float | None]:
    """Geolocation preset picker, reusing the same cities as the other Streamlit pages."""
    location_mode = st.radio(
        "Mode de localisation",
        ["Sans géolocalisation", "Ville prédéfinie", "Coordonnées manuelles"],
        index=1,
    )

    if location_mode == "Ville prédéfinie":
        preset_names = [loc.value for loc in PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING]
        selected_city = st.selectbox("Sélectionnez une ville", preset_names)
        selected_key = next(
            key for key in PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING if key.value == selected_city
        )
        latitude, longitude = PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING[selected_key]
        return latitude, longitude

    if location_mode == "Coordonnées manuelles":
        latitude = st.number_input("Latitude", value=48.8566, format="%.4f")
        longitude = st.number_input("Longitude", value=2.3522, format="%.4f")
        return latitude, longitude

    return None, None


def _render_stored_qpi_answers_section() -> None:
    """Show the test user's QPI answers as stored in pcapi's Postgres (`user_cultural_survey`).

    No native HTTP route returns this data: `qpi_answers` is only read server-side by
    `/native/v1/recommendation/playlist` (when `isQpi=true`).
    """
    st.subheader("Réponses QPI enregistrées (base pcapi)")

    user = st.session_state.get(KEY_USER)
    if not user:
        st.caption("Disponible une fois l'utilisateur de test récupéré / créé (étape 1).")
        return

    if st.button("🔍 Afficher les réponses QPI"):
        try:
            answers = get_user_qpi_answers(user["email"])
        except OSError as error:
            st.error(f"Impossible de se connecter à la base pcapi : {error}")
            return

        if answers is None:
            st.warning(f"Aucun utilisateur trouvé avec l'email {user['email']}.")
        elif not answers:
            st.info("Cet utilisateur n'a pas encore rempli le questionnaire QPI (`answers` vide).")
        else:
            st.json(answers)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _reset_survey() -> None:
    for key in (*SURVEY_KEYS, KEY_PLAYLIST_RESPONSE, KEY_PLAYLIST_LOCATION):
        st.session_state.pop(key, None)


def _raise_if_session_expired(error: requests.exceptions.RequestException) -> None:
    response = getattr(error, "response", None)
    if response is not None and response.status_code == requests.codes.unauthorized:
        raise SessionExpiredError from error


def _error_body(error: requests.exceptions.RequestException) -> str:
    response = getattr(error, "response", None)
    return response.text if response is not None else ""


def _render_error_body(error: requests.exceptions.RequestException) -> None:
    response = getattr(error, "response", None)
    if response is not None:
        st.json(_safe_json(response))


def _format_param(value: str | None) -> str:
    return str(value).capitalize() if value else "—"


def _safe_json(response: requests.Response) -> dict | list | str:
    """Return the parsed JSON body, or the raw text if it isn't valid JSON (e.g. empty 204 body)."""
    try:
        return response.json()
    except ValueError:
        return response.text


if __name__ == "__main__":
    main()
