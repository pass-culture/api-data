"""Visualize the source-first playlist and its per-slot policy decisions."""

import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests
from pydantic import ValidationError

import streamlit as st


sys.path.append(str(Path(__file__).resolve().parents[2] / "src"))

from components.card_renderer import show_recommendations
from components.env_banner import render_env_banner
from components.request_debug import render_request_debug
from components.sidebar import render_playlist_recommendation_sidebar
from services.backend_api_client import fetch_slot_allocation


def main():
    st.set_page_config(page_title="Allocation par source", layout="wide")
    st.title("🎰 Playlist - Allocation par source")
    st.markdown(
        "À chaque position, la politique choisit une source puis prend son premier item disponible. "
        "Une même source peut être choisie plusieurs fois de suite."
    )
    user_id, params, payload, max_offers, run_fetch, api_base_url, proxies, api_token = (
        render_playlist_recommendation_sidebar(slot_allocation=True)
    )
    render_env_banner(api_base_url)
    if not run_fetch:
        return
    if not user_id.strip() or not payload["model_version"]:
        st.error("Veuillez renseigner un identifiant utilisateur et une version du modèle.")
        return

    api_url = f"{api_base_url.rstrip('/')}/slot_allocation/{quote(user_id.strip(), safe='')}"
    render_request_debug(method="POST", url=api_url, query_params=params, body=payload, proxies=proxies)
    with st.spinner("Construction de la playlist, position par position..."):
        start = time.perf_counter()
        try:
            response = fetch_slot_allocation(api_url, params, payload, proxies, api_token)
        except requests.exceptions.RequestException as error:
            st.error(f"Erreur lors de l'appel de l'API : {error}")
            if error.response is not None:
                st.code(error.response.text, language=None)
            return
        except ValidationError as error:
            st.error(f"Réponse de l'API invalide : {error}")
            return
        elapsed = time.perf_counter() - start

    st.caption(f"Temps d'exécution : {elapsed:.2f}s")
    st.text(f"call_id : {response.call_id}")
    st.text(f"Politique demandée : {payload['model_version']}")
    if not response.items:
        st.warning("Aucune offre n'a été retournée par les sources disponibles.")
        return

    fallback_count = sum(item.decision_type == "fallback" for item in response.items)
    if fallback_count:
        st.warning(f"{fallback_count} position(s) utilisent la politique de repli.")

    st.subheader("Décisions par position")
    st.caption("Positions affichées à partir de 1 ; rank_position suit le même contrat dans la réponse API.")
    st.dataframe(
        [
            {
                "Position": item.rank_position,
                "Item ID": item.item_id,
                "Offre ID": item.offer_id,
                "Source": item.arm_id,
                "Sources éligibles": ", ".join(item.eligible_arms),
                "Propension": item.propensity,
                "Modèle effectif": item.model_version,
                "Motif de repli": item.fallback_reason,
            }
            for item in response.items
        ],
        hide_index=True,
        width="stretch",
    )
    with st.expander("Réponse complète et contextes envoyés au modèle"):
        st.json(response.model_dump(mode="json"))

    show_recommendations(
        offer_ids=[item.offer_id for item in response.items],
        max_offers_to_fetch=max_offers,
        latitude=params.get("latitude"),
        longitude=params.get("longitude"),
        title="Playlist allouée par source",
    )


if __name__ == "__main__":
    main()
