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
from components.card_renderer import show_similar_offer_source
from components.env_banner import render_env_banner
from components.request_debug import render_request_debug
from components.sidebar import render_playlist_recommendation_sidebar
from components.sidebar import render_slot_start_point
from services.backend_api_client import fetch_slot_allocation

from schemas.slot_allocation import SlotAllocationResponse


def main():
    st.set_page_config(page_title="Allocation par source", layout="wide")
    st.title("🎰 Playlist - Allocation par source")
    st.markdown(
        "À chaque position, la politique choisit une source puis prend son premier item disponible. "
        "Une même source peut être choisie plusieurs fois de suite."
    )
    offer_id = render_slot_start_point()
    offer_seeded = offer_id is not None
    user_id, params, payload, max_offers, run_fetch, api_base_url, proxies, api_token = (
        render_playlist_recommendation_sidebar(slot_allocation=True, offer_seeded=offer_seeded)
    )
    render_env_banner(api_base_url)
    if offer_id:
        show_similar_offer_source(offer_id=offer_id, title="Offre source")
    if not run_fetch:
        return
    if not user_id.strip() or not payload["model_version"]:
        st.error("Veuillez renseigner un identifiant utilisateur et une version du modèle.")
        return
    if offer_seeded and not offer_id:
        st.error("Veuillez renseigner un identifiant d'offre.")
        return

    base_url = f"{api_base_url.rstrip('/')}/slot_allocation"
    if offer_seeded:
        api_url = f"{base_url}/similar_offer/{quote(offer_id, safe='')}"
        params = {**params, "user_id": user_id.strip()}
    else:
        api_url = f"{base_url}/{quote(user_id.strip(), safe='')}"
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
    render_allocation(response, payload["model_version"], offer_seeded=offer_seeded)
    if response.items:
        show_recommendations(
            offer_ids=[item.offer_id for item in response.items],
            max_offers_to_fetch=max_offers,
            latitude=params.get("latitude"),
            longitude=params.get("longitude"),
            title="Playlist allouée par source",
        )


def render_allocation(response: SlotAllocationResponse, model_version: str, *, offer_seeded: bool) -> None:
    """Display the per-position decisions of an allocation."""
    st.text(f"call_id : {response.call_id}")
    st.text(f"Politique demandée : {model_version}")
    if not response.items:
        st.warning("Aucune offre n'a été retournée par les sources disponibles.")
        return

    if offer_seeded:
        seed = response.items[0].context_snapshot
        if seed.input_item_id:
            st.text(f"Item source : {seed.input_item_id} ({seed.input_search_group_name or 'groupe inconnu'})")
        else:
            st.info("Offre non recommandable : aucune source n'est éligible, seuls les tops sont utilisés.")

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


if __name__ == "__main__":
    main()
