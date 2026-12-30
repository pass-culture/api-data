"""
Sidebar component for the Streamlit Application.

Presents form inputs to construct parameters and payload for the recommendation API.
"""

from datetime import datetime
from datetime import time

import folium
import pandas as pd
from geopy.geocoders import Nominatim
from services.database_service import get_random_offer
from services.database_service import get_random_user
from services.database_service import get_user_metadata
from streamlit_env_config import REMOTE_API_TOKEN
from streamlit_env_config import REMOTE_API_URL
from streamlit_env_config import REMOTE_API_VARIANT_URLS
from streamlit_env_config import is_local_api_url
from streamlit_folium import st_folium

import streamlit as st
from config.settings import FASTAPI_SERVER_PORT
from config.settings import SWAGGER_UI_EXAMPLE_OFFER_ID
from config.settings import SWAGGER_UI_EXAMPLE_USER_ID
from schemas.playlist_recommendation import CategoryEnum
from schemas.playlist_recommendation import SearchGroupNameEnum
from schemas.playlist_recommendation import SubcategoryEnum
from schemas.similar_offer import SimilarOfferModelChoices
from utils.location_presets import PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING


MAIN_LABEL = "main (default)"


def _render_api_url_input(default_url: str | None = None) -> tuple[str, dict | None, str | None]:
    """Render the API connection block in the sidebar.

    Displays:
    - API base URL input (always visible, pre-filled from REMOTE_API_URL env var if set)
    - API variant radio selector (only if REMOTE_API_VARIANT_URLS is set, e.g. A/B/C/D test variants)
    - API token input (only if URL is remote)
    - SOCKS5 proxy input (only if URL is remote)

    Returns:
        tuple: (api_url, proxies dict or None, api_token or None)
    """
    if default_url is None:
        default_url = f"http://localhost:{FASTAPI_SERVER_PORT}"

    remote_main_url = REMOTE_API_URL or default_url

    # Variant selector is rendered first so it updates api_base_url
    # in session_state before the URL text_input reads it.
    if REMOTE_API_VARIANT_URLS:
        _render_api_variant_selector(remote_main_url, REMOTE_API_VARIANT_URLS)

    # --- API URL ---
    st.markdown("**URL de l'API**")
    api_url = st.text_input(
        "URL de base de l'API FastAPI",
        value=st.session_state.get("api_base_url", remote_main_url),
        help="Ex: http://localhost:8080 ou https://mon-api.example.com",
        label_visibility="collapsed",
        placeholder="http://localhost:8080",
    )
    st.session_state.api_base_url = api_url

    if is_local_api_url(api_url):
        st.session_state.api_token = ""
        return api_url, None, None

    # --- Remote-only fields ---

    # Token
    st.markdown("**Token API**")
    api_token = st.text_input(
        "Token API",
        value=st.session_state.get("api_token", REMOTE_API_TOKEN),
        help="Requis pour les APIs distantes. Passé en query param `?token=`.",
        label_visibility="collapsed",
        placeholder="mon-token-secret",
        type="password",
    )
    st.session_state.api_token = api_token

    # SOCKS5 proxy
    st.markdown("**Proxy SOCKS5 (optionnel)**")
    socks_proxy = st.text_input(
        "Proxy SOCKS5",
        value=st.session_state.get("socks_proxy", "socks5h://localhost:1080"),
        help="Laissez vide si inutile. Ex: socks5h://localhost:1080 (tunnel SSH via gcloud).",
        label_visibility="collapsed",
        placeholder="socks5h://localhost:1080",
    )
    st.session_state.socks_proxy = socks_proxy

    proxies = None
    if socks_proxy.strip():
        proxies = {"http": socks_proxy.strip(), "https": socks_proxy.strip()}

    return st.session_state.api_base_url, proxies, api_token.strip() or None


def _render_api_variant_selector(remote_main_url: str, remote_variant_urls: dict[str, str]) -> None:
    """Render the main/variants radio selector and update the API URL in session state.

    Args:
        remote_main_url: The base URL of the main (default) API deployment.
        remote_variant_urls: Mapping of variant name to base URL (e.g. A/B/C/D test variants).
    """
    url_by_label = {MAIN_LABEL: remote_main_url, **remote_variant_urls}
    st.markdown("**Variante de l'API**")
    selected_label = st.radio(
        "Variante de l'API",
        list(url_by_label),
        horizontal=True,
        label_visibility="collapsed",
        key="api_variant_selector",
    )

    # Always sync the URL with the currently selected variant
    st.session_state.api_base_url = url_by_label[selected_label]


def _render_user_metadata_toggle(user_id: str) -> None:
    """
    Renders a toggle that, when enabled, fetches and displays the full EnrichedUser
    database record for the currently selected user_id as a table.

    Primarily used to debug the geolocation fallback logic (e.g. checking whether
    a user has a subscription latitude/longitude registered) directly from the
    Streamlit sidebar, without querying BigQuery manually.

    Args:
        user_id (str): The currently selected user's UUID, read from session state.
    """
    should_display_user_metadata = st.toggle("🔍 Afficher les métadonnées utilisateur", key="show_user_metadata")
    if not should_display_user_metadata:
        return

    if not user_id:
        st.info("Aucun identifiant utilisateur renseigné.")
        return

    with st.spinner("Chargement des métadonnées..."):
        user_metadata = get_user_metadata(user_id)

    if user_metadata is None:
        st.warning(f"Utilisateur `{user_id}` introuvable dans la base de données.")
        return

    # Human-readable French labels for each raw EnrichedUser field name
    field_label_by_key = {
        "user_id": "User ID",
        "booking_cnt": "Réservations",
        "consult_offer": "Consultations",
        "has_added_offer_to_favorites": "Favoris",
        "user_theoretical_remaining_credit": "Crédit restant (€)",
        "user_deposit_initial_amount": "Dépôt initial (€)",
        "user_birth_date": "Date de naissance",
        "user_deposit_creation_date": "Date de dépôt",
        "user_subscription_latitude": "Latitude (département)",
        "user_subscription_longitude": "Longitude (département)",
        "user_is_embedded": "Embeddé (Two-Tower)",
    }

    metadata_table_rows = [
        {"Champ": field_label_by_key.get(field_key, field_key), "Valeur": str(value) if value is not None else "—"}
        for field_key, value in user_metadata.items()
    ]
    st.dataframe(pd.DataFrame(metadata_table_rows), use_container_width=True, hide_index=True)


def render_slot_start_point() -> str | None:
    """
    Displays the slot allocation starting point selector.

    Returns:
    - str | None: the input offer ID (possibly empty) in similar offer mode, None in user mode.
    """
    with st.sidebar:
        start_point = st.radio("Point de départ", ["Utilisateur", "Offre (similaires)"], horizontal=True)
        if start_point == "Utilisateur":
            return None

        st.markdown("**Sélection de l'offre**")
        st.session_state.slot_offer_id = st.text_input(
            "Identifiant de l'offre source",
            value=st.session_state.get("slot_offer_id", SWAGGER_UI_EXAMPLE_OFFER_ID),
            label_visibility="collapsed",
            placeholder="26429343",
        )
        _render_random_offer_button(session_key="slot_offer_id")
        return st.session_state.slot_offer_id.strip()


def render_playlist_recommendation_sidebar(*, slot_allocation: bool = False, offer_seeded: bool = False) -> tuple:
    """
    Displays the sidebar and gathers inputs from the user for the playlist recommendation.

    `offer_seeded` restricts the filters to those of the similar offer slot allocation route.

    Returns:
    - tuple: (user_id, params dict, payload dict, max_offers_to_fetch,
              run_fetch_boolean, api_base_url, proxies, api_token)
    """
    with st.sidebar:
        st.header("1. Paramètres de la Requête")

        api_base_url, proxies, api_token = _render_api_url_input()

        st.divider()

        # User identification
        st.markdown("**Sélection de l'utilisateur**")
        user_id_input = st.text_input(
            "Identifiant utilisateur",
            value=st.session_state.get("user_id", SWAGGER_UI_EXAMPLE_USER_ID),
            help="UUID de l'utilisateur",
            label_visibility="collapsed",
        )
        st.session_state.user_id = user_id_input

        _render_random_user_buttons()

        _render_user_metadata_toggle(st.session_state.user_id)

        st.divider()

        user_id = st.session_state.user_id

        # Geolocation selection
        latitude, longitude = _render_geolocation_inputs()

        # Payload Configuration Blocks
        st.subheader("Filtres et Options (Payload)")
        payload = (
            _render_similar_offer_filters()
            if offer_seeded
            else _render_playlist_recommendation_payload_filters(include_qpi=not slot_allocation)
        )

        if slot_allocation:
            st.subheader("Politique d'allocation")
            payload["model_version"] = st.text_input(
                "Version du modèle",
                value="",
                placeholder="linucb-v1",
            ).strip()
            payload["device"] = st.text_input("Appareil (device)", value="", placeholder="ios").strip() or None
            payload["country"] = st.text_input("Pays (country)", value="", placeholder="FR").strip() or None
            payload["is_authenticated"] = st.checkbox("Utilisateur authentifié (is_authenticated)", value=False)

        # Display and action
        st.subheader("Options d'Affichage")
        max_offers_to_fetch = st.number_input(
            "Nombre d'offres maximum à récupérer", min_value=1, max_value=20 if slot_allocation else 60, value=20
        )
        if slot_allocation:
            payload["size"] = max_offers_to_fetch

        run_btn = st.button("🚀 Obtenir les Recommandations", type="primary")

        # Mapping properties
        params = {}
        if latitude is not None and longitude is not None:
            params["latitude"] = latitude
            params["longitude"] = longitude

        return user_id, params, payload, max_offers_to_fetch, run_btn, api_base_url, proxies, api_token


def render_similar_offer_sidebar() -> tuple:
    """
    Displays the sidebar and gathers inputs from the user for similar offers.

    Returns:
    - tuple: (offer_id, retrieval_model, user_id, params dict, payload dict, max_offers_to_fetch,
              run_fetch_boolean, api_base_url, proxies, api_token)
    """
    with st.sidebar:
        st.header("1. Paramètres de la Requête")

        api_base_url, proxies, api_token = _render_api_url_input()

        st.divider()

        # Offer identification
        st.markdown("**Sélection de l'offre**")
        offer_id_input = st.text_input(
            "Identifiant de l'offre source",
            value=st.session_state.get("similar_offer_id", SWAGGER_UI_EXAMPLE_OFFER_ID),
            help="ID de l'offre (MongoID) pour laquelle chercher des similaires",
            label_visibility="collapsed",
            placeholder="26429343",
        )
        st.session_state.similar_offer_id = offer_id_input

        _render_random_offer_button()

        st.divider()

        # Model selection
        st.subheader("Modèle de Similarité")
        retrieval_model = st.selectbox(
            "Sélectionnez le modèle de similarité à utiliser",
            [e.value for e in SimilarOfferModelChoices],
            index=1,
        )

        # Optional user identification
        st.markdown("**Utilisateur (optionnel)**")
        user_id_input = st.text_input(
            "Identifiant utilisateur",
            value=st.session_state.get("similar_offer_user_id", ""),
            help="UUID de l'utilisateur pour personnaliser les similaires (optionnel)",
            label_visibility="collapsed",
            placeholder="Laisser vide pour ignorer",
        )
        st.session_state.similar_offer_user_id = user_id_input

        _render_random_user_buttons(session_key="similar_offer_user_id")

        st.divider()

        offer_id = st.session_state.similar_offer_id
        user_id = st.session_state.similar_offer_user_id or None

        # Geolocation selection
        latitude, longitude = _render_geolocation_inputs()

        # Payload Configuration Blocks
        st.subheader("Filtres")
        payload = _render_similar_offer_filters()

        # Display and action
        st.subheader("Options d'Affichage")
        max_offers_to_fetch = st.number_input(
            "Nombre d'offres maximum à récupérer", min_value=1, max_value=20, value=20
        )

        run_btn = st.button("🚀 Rechercher des Similaires", type="primary")

        # Mapping properties
        params = {}
        if latitude is not None and longitude is not None:
            params["latitude"] = latitude
            params["longitude"] = longitude

        return (
            offer_id,
            retrieval_model,
            user_id,
            params,
            payload,
            max_offers_to_fetch,
            run_btn,
            api_base_url,
            proxies,
            api_token,
        )


def render_offer_page_playlists_sidebar() -> tuple:
    """
    Displays the sidebar and gathers inputs from the user for offer_page_playlists.

    Returns:
    - tuple: (offer_id, user_id, params dict, max_offers_to_fetch,
              run_fetch_boolean, api_base_url, proxies, api_token)
    """
    with st.sidebar:
        st.header("1. Paramètres de la Requête")

        api_base_url, proxies, api_token = _render_api_url_input()

        st.divider()

        # Offer identification
        st.markdown("**Sélection de l'offre**")
        offer_id_input = st.text_input(
            "Identifiant de l'offre source",
            value=st.session_state.get("opp_offer_id", SWAGGER_UI_EXAMPLE_OFFER_ID),
            help="ID de l'offre (MongoID) affichée sur la page offre",
            label_visibility="collapsed",
            placeholder="26429343",
        )
        st.session_state.opp_offer_id = offer_id_input

        _render_random_offer_button(session_key="opp_offer_id")

        st.divider()

        # Optional user identification
        st.markdown("**Utilisateur (optionnel)**")
        user_id_input = st.text_input(
            "Identifiant utilisateur",
            value=st.session_state.get("opp_user_id", ""),
            help="UUID de l'utilisateur pour personnaliser les playlists (optionnel)",
            label_visibility="collapsed",
            placeholder="Laisser vide pour ignorer",
        )
        st.session_state.opp_user_id = user_id_input

        _render_random_user_buttons(session_key="opp_user_id")

        st.divider()

        offer_id = st.session_state.opp_offer_id
        user_id = st.session_state.opp_user_id or None

        # Geolocation selection
        latitude, longitude = _render_geolocation_inputs()

        # Display and action
        st.subheader("Options d'Affichage")
        max_offers_to_fetch = st.number_input(
            "Nombre d'offres maximum à récupérer par playlist", min_value=1, max_value=20, value=20
        )

        run_btn = st.button("🚀 Obtenir les Playlists", type="primary")

        # Mapping properties
        params = {}
        if latitude is not None and longitude is not None:
            params["latitude"] = latitude
            params["longitude"] = longitude

        return (
            offer_id,
            user_id,
            params,
            max_offers_to_fetch,
            run_btn,
            api_base_url,
            proxies,
            api_token,
        )


def _render_random_user_buttons(session_key: str = "user_id"):
    """Renders buttons to fetch a random 'warm' or 'cold start' user."""
    col1, col2 = st.columns(2)
    with col1:
        if st.button("🎲 Actif", use_container_width=True, key=f"btn_active_{session_key}"):
            with st.spinner("Recherche d'un utilisateur actif..."):
                uid = get_random_user(is_cold_start=False)
                if uid:
                    st.session_state[session_key] = uid
                    st.rerun()
                else:
                    st.toast("Aucun utilisateur actif trouvé", icon="❌")
    with col2:
        if st.button("🎲 Cold Start", use_container_width=True, key=f"btn_cold_{session_key}"):
            with st.spinner("Recherche d'un utilisateur cold start..."):
                uid = get_random_user(is_cold_start=True)
                if uid:
                    st.session_state[session_key] = uid
                    st.rerun()
                else:
                    st.toast("Aucun utilisateur cold start trouvé", icon="❌")


def _render_random_offer_button(session_key: str = "similar_offer_id"):
    """Renders a button to fetch a random offer from the database."""
    if st.button("🎲 Offre aléatoire", use_container_width=True, key=f"btn_random_offer_{session_key}"):
        with st.spinner("Recherche d'une offre aléatoire..."):
            oid = get_random_offer()
            if oid:
                st.session_state[session_key] = oid
                st.rerun()
            else:
                st.toast("Aucune offre trouvée", icon="❌")


def _render_geolocation_inputs() -> tuple:
    """
    Displays geolocation methodologies and computes latitude/longitude.

    Returns:
    - tuple: (latitude float, longitude float)
    """
    st.subheader("Géolocalisation")
    location_mode = st.radio(
        "Mode de localisation",
        [
            "Sans géolocalisation",
            "Ville prédéfinie",
            "Saisie Adresse / Code postal",
            "Point sur une carte",
            "Coordonnées manuelles",
        ],
        index=1,
    )

    latitude, longitude = None, None

    if location_mode == "Ville prédéfinie":
        preset_names = [loc.value for loc in PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING]
        selected_city_val = st.selectbox("Sélectionnez une ville", preset_names)

        # Find numeric coordinates based on enum matching
        selected_key = next(
            k for k in PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING if k.value == selected_city_val
        )
        latitude, longitude = PRESET_LOCATION_TO_GEOGRAPHIC_COORDINATES_MAPPING[selected_key]

    elif location_mode == "Saisie Adresse / Code postal":
        address_input = st.text_input(
            "Saisissez une adresse, un code postal ou une ville", placeholder="ex: 75001 Paris"
        )

        if address_input:
            geolocator = Nominatim(user_agent="pass_culture_reco_v2_proxy")
            with st.spinner("Recherche des coordonnées..."):
                try:
                    location = geolocator.geocode(address_input, country_codes="FR")
                    if location:
                        st.success(f"📍 {location.address}")
                        latitude = location.latitude
                        longitude = location.longitude
                    else:
                        st.error("Aucune position trouvée.")
                except Exception as e:
                    st.error(f"Erreur de géocodage: {e}")

    elif location_mode == "Point sur une carte":
        st.write("Cliquez n'importe où sur la carte pour récupérer les coordonnées.")
        map_instance = folium.Map(location=[46.6033, 1.8883], zoom_start=5)
        map_instance.add_child(folium.LatLngPopup())

        map_data = st_folium(map_instance, height=400, use_container_width=True)
        if map_data and map_data.get("last_clicked"):
            lat = map_data["last_clicked"]["lat"]
            lng = map_data["last_clicked"]["lng"]
            st.success(f"📍 Mémorisé : Lat {lat:.4f} / Lon {lng:.4f}")
            latitude, longitude = lat, lng

    elif location_mode == "Coordonnées manuelles":
        latitude = st.number_input("Latitude", value=48.8566, format="%.4f")
        longitude = st.number_input("Longitude", value=2.3522, format="%.4f")

    return latitude, longitude


def _render_playlist_recommendation_payload_filters(*, include_qpi: bool = True) -> dict:
    """Renders the expanders for filtering options and builds the json payload."""
    with st.expander("Contraintes Temporelles"):
        start_date_val = st.date_input("Date de début", value=None)
        end_date_val = st.date_input("Date de fin", value=None)
        is_event = st.selectbox("Événement", [None, True, False])

    with st.expander("Contraintes Contextuelles & Format"):
        is_duo = st.selectbox("Duo", [None, True, False])
        is_restrained = st.selectbox("Restreint", [True, False, None], index=0)
        is_digital = st.selectbox("Numérique", [None, True, False])
        is_qpi = st.checkbox("is_qpi (Quiz de pratiques Initial)", value=False) if include_qpi else False

    with st.expander("Contraintes Financières"):
        price_min = st.number_input("Prix Minimum", value=None, min_value=0.0)
        price_max = st.number_input("Prix Maximum", value=None, max_value=150.0)

    with st.expander("Filtres Catégoriels"):
        categories = st.multiselect("Catégories", [e.value for e in CategoryEnum])
        subcategories = st.multiselect("Sous-catégories", [e.value for e in SubcategoryEnum])
        search_group_names = st.multiselect("Groupes de recherche", [e.value for e in SearchGroupNameEnum])

    # Assemble Payload Configuration Dictionary
    payload = {}
    if start_date_val:
        payload["startDate"] = datetime.combine(start_date_val, time.min).isoformat()
    if end_date_val:
        payload["endDate"] = datetime.combine(end_date_val, time.max).isoformat()
    if is_event is not None:
        payload["isEvent"] = is_event
    if is_duo is not None:
        payload["isDuo"] = is_duo
    if is_restrained is not None:
        payload["isRestrained"] = is_restrained
    if is_digital is not None:
        payload["isDigital"] = is_digital
    if is_qpi:
        payload["isQpi"] = is_qpi
    if price_min is not None:
        payload["priceMin"] = price_min
    if price_max is not None:
        payload["priceMax"] = price_max
    if categories:
        payload["categories"] = categories
    if subcategories:
        payload["subcategories"] = subcategories
    if search_group_names:
        payload["searchGroupNames"] = search_group_names

    return payload


def _render_similar_offer_filters() -> dict:
    """Renders the expanders for filtering options and builds the json payload for similar offers."""
    with st.expander("Filtres Catégoriels"):
        categories = st.multiselect("Catégories", [e.value for e in CategoryEnum])
        subcategories = st.multiselect("Sous-catégories", [e.value for e in SubcategoryEnum])
        search_group_names = st.multiselect("Groupes de recherche", [e.value for e in SearchGroupNameEnum])

    payload = {}
    if categories:
        payload["categories"] = categories
    if subcategories:
        payload["subcategories"] = subcategories
    if search_group_names:
        payload["searchGroupNames"] = search_group_names

    return payload
