"""
Backend Local Tests Page for the Streamlit Recommendation Application.

A generic tester for the local `pass-culture-main` backend (`pcapi`, Flask):
sign in to get a JWT, then call any `/native/v1/...` route (query params + JSON
body) and inspect the raw response. Covers the generic flow described in
`docs/backend_testing_guide.md`, with ready-made presets for the QPI -> GTL
labels protocol described in `docs/qpi_gtl_labels_test_protocol.md`.

This page does NOT seed users or run `flask shell` scripts: it only drives the
real HTTP API (signin, cultural survey questions/answers, recommendation
routes...), so it exercises the exact same code path as the mobile app.
"""

import json
import re
import sys
from pathlib import Path

import requests

import streamlit as st


# Ensure internal imports from 'src' work smoothly (location presets are shared with the
# other pages, see components/sidebar.py).
sys.path.append(str(Path(__file__).resolve().parent.parent.parent / "src"))

# isort: split
from components.card_renderer import show_recommendations
from components.card_renderer import show_similar_offer_source
from services.pcapi_client import call_route
from services.pcapi_client import signin
from services.pcapi_database import get_user_qpi_answers
from services.pcapi_process_manager import is_pcapi_dir_available
from services.pcapi_process_manager import read_log_tail
from services.pcapi_process_manager import start_pcapi
from services.pcapi_process_manager import stop_pcapi

from utils.location_presets import PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING


DEFAULT_PCAPI_URL = "http://localhost:5001"
DEFAULT_TEST_EMAIL = "qpi_test4@example.com"
DEFAULT_TEST_PASSWORD = "user@AZERTY123"

# (label, method, path, query_params_json, body_json)
ROUTE_PRESETS: dict[str, tuple[str, str, str, str]] = {
    "Personnalisé": ("GET", "", "{}", "{}"),
    "Questions QPI (GET cultural_survey/questions)": (
        "GET",
        "/native/v1/cultural_survey/questions",
        "{}",
        "{}",
    ),
    "Soumettre réponses QPI (POST cultural_survey/answers)": (
        "POST",
        "/native/v1/cultural_survey/answers",
        "{}",
        json.dumps(
            {
                "answers": [
                    {"questionId": "LIVRES", "answerIds": ["ROMANS", "PHILOSOPHIE", "SOCIETE"]},
                    {"questionId": "MUSIQUES", "answerIds": ["RAP", "METAL", "CLASSIQUE", "FILMS"]},
                ]
            },
            indent=2,
            ensure_ascii=False,
        ),
    ),
    "Playlist recommandation — isQpi=true (POST recommendation/playlist)": (
        "POST",
        "/native/v1/recommendation/playlist",
        "{}",
        json.dumps({"isQpi": True}, indent=2),
    ),
    "Playlist recommandation — défaut (POST recommendation/playlist)": (
        "POST",
        "/native/v1/recommendation/playlist",
        "{}",
        json.dumps({}, indent=2),
    ),
    "Offres similaires (GET recommendation/similar_offers/{offer_id})": (
        "GET",
        "/native/v1/recommendation/similar_offers/1",
        "{}",
        "{}",
    ),
}


def main():
    st.set_page_config(page_title="Backend Local Tests", layout="wide")

    st.title("🧪 Backend Local Tests — pass-culture-main (pcapi)")
    st.markdown(
        "Authentifiez-vous sur une instance locale de `pcapi` puis appelez n'importe quelle "
        "route `/native/v1/...`. Voir [`backend_testing_guide.md`]"
        "(https://github.com/pass-culture/pass-culture-main) pour le protocole générique, "
        "et `qpi_gtl_labels_test_protocol.md` pour le cas QPI → GTL labels."
    )

    with st.sidebar:
        st.header("Géolocalisation")
        latitude, longitude = _render_geolocation_section()
        st.markdown("---")
        _render_qpi_answers_section()

    pcapi_base_url = st.text_input("URL de base de pcapi", value=DEFAULT_PCAPI_URL)

    _render_pcapi_launcher_section(pcapi_base_url)
    st.markdown("---")
    _render_auth_section(pcapi_base_url)
    st.markdown("---")
    _render_request_builder_section(pcapi_base_url, latitude, longitude)


def _is_pcapi_up(pcapi_base_url: str) -> bool:
    """Quick health check against `GET /health/api` (no auth required)."""
    try:
        response = requests.get(f"{pcapi_base_url.rstrip('/')}/health/api", timeout=2)
        return response.ok
    except requests.exceptions.RequestException:
        return False


def _render_pcapi_launcher_section(pcapi_base_url: str) -> None:
    """Status + optional one-click start/stop of a local `pcapi` process.

    Requires PostgreSQL/Redis to already be running (via
    `docker compose -f docker-compose-backend.yml up --detach postgres postgres-test redis`),
    which is NOT managed by this page — only the Flask process itself is started/stopped here.
    """
    st.subheader("0. pcapi (pass-culture-main/api)")

    managed_process = st.session_state.get("pcapi_managed_process")
    is_up = _is_pcapi_up(pcapi_base_url)

    col_status, col_action = st.columns([3, 1])
    with col_status:
        if is_up:
            st.success(f"✅ pcapi répond sur {pcapi_base_url}")
        else:
            st.warning(f"⚠️ pcapi ne répond pas sur {pcapi_base_url}")

    with col_action:
        if managed_process is not None and managed_process.poll() is None:
            if st.button("🛑 Arrêter pcapi"):
                stop_pcapi(managed_process)
                del st.session_state["pcapi_managed_process"]
                st.rerun()
        elif not is_up and is_pcapi_dir_available() and st.button("🚀 Démarrer pcapi", type="primary"):
            st.session_state["pcapi_managed_process"] = start_pcapi()
            st.rerun()

    if not is_up:
        with st.expander("Démarrage manuel (si le bouton ci-dessus est indisponible)"):
            st.markdown(
                "Nécessite PostgreSQL/Redis déjà démarrés (une fois par session) :\n\n"
                "```bash\n"
                "cd pass-culture-main\n"
                "docker compose -f docker-compose-backend.yml up --detach postgres postgres-test redis\n"
                "```\n\n"
                "Puis, dans un terminal dédié :\n\n"
                "```bash\n"
                "cd pass-culture-main/api\n"
                "source .venv/bin/activate\n"
                "command python src/pcapi/app.py\n"
                "```\n\n"
                "Voir [`backend_testing_guide.md`](./backend_testing_guide.md#2-lancer-les-apis) "
                "pour le détail."
            )

    if managed_process is not None:
        with st.expander("📜 Logs pcapi (processus lancé depuis cette page)", expanded=not is_up):
            st.button("🔄 Rafraîchir les logs")
            st.code(read_log_tail() or "(pas encore de logs)", language=None)


def _render_auth_section(pcapi_base_url: str) -> None:
    """Sign-in form: obtains a JWT and stores it in `st.session_state`."""
    st.subheader("1. Authentification")

    access_token = st.session_state.get("pcapi_access_token")
    signed_in_email = st.session_state.get("pcapi_signed_in_email")

    if access_token:
        st.success(f"Connecté en tant que **{signed_in_email}**.")
        if st.button("Se déconnecter"):
            st.session_state.pop("pcapi_access_token", None)
            st.session_state.pop("pcapi_signed_in_email", None)
            st.rerun()
        return

    col_email, col_password = st.columns(2)
    with col_email:
        email = st.text_input("Email", value=DEFAULT_TEST_EMAIL)
    with col_password:
        password = st.text_input("Mot de passe", value=DEFAULT_TEST_PASSWORD, type="password")

    if st.button("Se connecter (signin)", type="primary"):
        with st.spinner("Connexion en cours..."):
            try:
                response = signin(pcapi_base_url, email, password)
            except requests.exceptions.RequestException as error:
                st.error(f"Échec de la connexion : {error}")
                if getattr(error, "response", None) is not None:
                    st.json(_safe_json(error.response))
                return

        st.session_state.pcapi_access_token = response.get("accessToken")
        st.session_state.pcapi_signed_in_email = email
        st.rerun()


def _render_qpi_answers_section() -> None:
    """Show the signed-in user's raw QPI / cultural survey answers, read directly from the
    local pcapi Postgres database (`user_cultural_survey` table).

    There is no native HTTP route returning this data: `qpi_answers` is only read
    server-side by `/native/v1/recommendation/playlist` (when `isQpi=true`) to build the
    request sent to the recommendation API, and never included in the JSON response.
    """
    st.subheader("2. Réponses QPI enregistrées (base pcapi)")

    signed_in_email = st.session_state.get("pcapi_signed_in_email")
    if not signed_in_email:
        st.caption("Connectez-vous (section 1) pour afficher les réponses QPI enregistrées en base.")
        return

    if st.button("🔍 Afficher les réponses QPI"):
        try:
            answers = get_user_qpi_answers(signed_in_email)
        except OSError as error:
            st.error(f"Impossible de se connecter à la base pcapi : {error}")
            return

        if answers is None:
            st.warning(f"Aucun utilisateur trouvé avec l'email {signed_in_email}.")
        elif not answers:
            st.info("Cet utilisateur n'a pas encore rempli le questionnaire QPI (`answers` vide).")
        else:
            st.json(answers)


def _render_geolocation_section() -> tuple[float | None, float | None]:
    """Geolocation preset picker, reusing the same cities as the other Streamlit pages.

    Returns:
        Tuple of (latitude, longitude), or (None, None) if geolocation is disabled.
    """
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
        st.caption(f"📍 lat={latitude}, lon={longitude}")
        return latitude, longitude

    if location_mode == "Coordonnées manuelles":
        latitude = st.number_input("Latitude", value=48.8566, format="%.4f")
        longitude = st.number_input("Longitude", value=2.3522, format="%.4f")
        return latitude, longitude

    return None, None


def _render_request_builder_section(pcapi_base_url: str, latitude: float | None, longitude: float | None) -> None:
    """Generic request builder: method, path, query params, JSON body."""
    st.subheader("2. Appeler une route")

    preset_label = st.selectbox("Préréglage", options=list(ROUTE_PRESETS.keys()))
    preset_method, preset_path, preset_query, preset_body = ROUTE_PRESETS[preset_label]

    col_method, col_path = st.columns([1, 4])
    with col_method:
        method = st.selectbox(
            "Méthode",
            options=["GET", "POST", "PUT", "PATCH", "DELETE"],
            index=["GET", "POST", "PUT", "PATCH", "DELETE"].index(preset_method),
        )
    with col_path:
        path = st.text_input("Chemin", value=preset_path, placeholder="/native/v1/...")

    query_params_text = st.text_area("Query params (JSON)", value=preset_query, height=80)
    body_text = st.text_area("Body (JSON)", value=preset_body, height=150, disabled=method in ("GET", "DELETE"))

    max_offers_to_fetch = st.number_input("Nombre d'offres maximum à afficher", min_value=1, max_value=60, value=20)

    access_token = st.session_state.get("pcapi_access_token")
    use_token = st.checkbox("Utiliser le token du compte connecté", value=bool(access_token), disabled=not access_token)

    if st.button("Envoyer", type="primary", disabled=not path):
        _execute_and_display_request(
            pcapi_base_url,
            method,
            path,
            query_params_text=query_params_text,
            body_text=body_text,
            latitude=latitude,
            longitude=longitude,
            use_token=use_token,
            max_offers_to_fetch=max_offers_to_fetch,
        )


def _execute_and_display_request(
    pcapi_base_url: str,
    method: str,
    path: str,
    *,
    query_params_text: str,
    body_text: str,
    latitude: float | None,
    longitude: float | None,
    use_token: bool,
    max_offers_to_fetch: int,
) -> None:
    """Parse the request builder inputs, call the route, and render the response."""
    try:
        query_params = json.loads(query_params_text or "{}")
        json_body = json.loads(body_text or "{}") if method not in ("GET", "DELETE") else None
    except json.JSONDecodeError as error:
        st.error(f"JSON invalide : {error}")
        return

    if latitude is not None and longitude is not None:
        query_params["latitude"] = latitude
        query_params["longitude"] = longitude

    access_token = st.session_state.get("pcapi_access_token")

    source_offer_id = _extract_source_offer_id(path)
    if source_offer_id:
        with st.spinner("Récupération de l'offre source..."):
            show_similar_offer_source(offer_id=source_offer_id, title="Offre source")

    with st.spinner("Appel en cours..."):
        try:
            response = call_route(
                pcapi_base_url,
                method=method,
                path=path,
                access_token=access_token if use_token else None,
                query_params=query_params or None,
                json_body=json_body,
            )
        except requests.exceptions.RequestException as error:
            st.error(f"Erreur lors de l'appel : {error}")
            return

    _render_response(response, latitude, longitude, max_offers_to_fetch)


def _extract_source_offer_id(path: str) -> str | None:
    """Extract the offer ID from a `.../similar_offers/{offer_id}` route path, if any."""
    match = re.search(r"similar_offers/(\w+)", path)
    return match.group(1) if match else None


def _render_response(
    response: requests.Response, latitude: float | None, longitude: float | None, max_offers_to_fetch: int
) -> None:
    status_color = "#4caf50" if response.ok else "#f44336"
    st.markdown(
        f"""
        <div style="display: flex; gap: 24px; align-items: center; background-color: #f8f9fa;
        padding: 12px 16px; border-radius: 8px; border: 1px solid #e9ecef; margin: 12px 0; color: #1f2937;">
            <div style="font-size: 14px;">
                <b>Statut :</b>
                <span style="color:{status_color}; font-weight:700;">{response.status_code}</span>
            </div>
            <div style="font-size: 14px;"><b>⏱ Temps :</b> {response.elapsed.total_seconds():.2f}s</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    response_json = _safe_json(response)
    st.json(response_json)

    _render_offer_cards(response_json, latitude, longitude, max_offers_to_fetch)


def _render_offer_cards(
    response_json: dict | list | str, latitude: float | None, longitude: float | None, max_offers_to_fetch: int
) -> None:
    """Render offer cards for any well-known offer-ID list found in the response.

    Supports the shapes returned by the recommendation routes (pcapi serializes JSON keys
    in camelCase, see `HttpBodyModel.model_config.alias_generator`):
    - `{"playlistRecommendedOffers": [...]}` (playlist route)
    - `{"results": [...]}` (similar_offers route)
    - `{"playlists": [{"title": ..., "results": [...]}, ...]}` (offer_page_playlists route)
    """
    if not isinstance(response_json, dict):
        return

    st.markdown("---")

    if response_json.get("playlistRecommendedOffers"):
        show_recommendations(
            offer_ids=response_json["playlistRecommendedOffers"],
            max_offers_to_fetch=max_offers_to_fetch,
            latitude=latitude,
            longitude=longitude,
            title="Recommandations",
        )
        return

    if response_json.get("results"):
        show_recommendations(
            offer_ids=response_json["results"],
            max_offers_to_fetch=max_offers_to_fetch,
            latitude=latitude,
            longitude=longitude,
            title="Résultats",
        )
        return

    playlists = response_json.get("playlists")
    if isinstance(playlists, list):
        for playlist in playlists:
            offer_ids = playlist.get("results", [])
            if not offer_ids:
                continue
            show_recommendations(
                offer_ids=offer_ids,
                max_offers_to_fetch=max_offers_to_fetch,
                latitude=latitude,
                longitude=longitude,
                title=playlist.get("title", "Playlist"),
            )


def _safe_json(response: requests.Response) -> dict | list | str:
    """Return the parsed JSON body, or the raw text if it isn't valid JSON (e.g. empty 204 body)."""
    try:
        return response.json()
    except ValueError:
        return response.text


if __name__ == "__main__":
    main()
