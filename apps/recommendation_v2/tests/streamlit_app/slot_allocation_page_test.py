import importlib.util
import json
import sys
from datetime import UTC
from datetime import datetime
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pandas  # noqa: F401 - preloaded so the sys.modules patches never unload numpy
import pytest
import requests
from pydantic import ValidationError
from streamlit.testing.v1 import AppTest as StreamlitApp

from schemas.slot_allocation import SlotAllocationResponse
from schemas.slot_allocation import SlotContextSnapshot
from schemas.slot_allocation import SlotDecision


STREAMLIT_DIR = Path(__file__).resolve().parents[2] / "streamlit"
pytestmark = pytest.mark.unit


@pytest.fixture
def allocation_response():
    context = SlotContextSnapshot(
        user_id="user-1",
        age=18,
        bookings_count=3,
        clicks_count=4,
        favorites_count=0,
        remaining_credit=75,
        device=None,
        country=None,
        hour=12,
        two_tower_embedding=None,
        semantic_embedding_last_5=None,
        diversity_state=None,
        two_tower_status=None,
        semantic_status=None,
        diversity_status=None,
        feature_as_of=None,
        rank_position=1,
        displayed_item_ids=[],
        eligible_arms=["user_based", "graph_embedding"],
    )
    return SlotAllocationResponse(
        reco_call_id="call-1",
        call_id="call-1",
        items=[
            SlotDecision(
                item_id=f"item-{index}",
                offer_id=offer_id,
                rank_position=index + 1,
                eligible_arms=context.eligible_arms,
                is_authenticated=True,
                timestamp=datetime.now(UTC),
                context_snapshot=context.model_copy(
                    update={"rank_position": index + 1, "displayed_item_ids": ["item-0"] * index}
                ),
                **decision,
            )
            for index, (offer_id, decision) in enumerate(
                [
                    (
                        "offer-z",
                        {
                            "arm_id": "user_based",
                            "propensity": 0.5,
                            "selection_probabilities": {"user_based": 0.5, "graph_embedding": 0.5},
                            "model_version": "linucb-v1",
                        },
                    ),
                    (
                        "offer-a",
                        {
                            "decision_type": "fallback",
                            "fallback_source": "rrf",
                            "fallback_reason": "policy_failure",
                            "model_version": "fallback:rrf",
                        },
                    ),
                ]
            )
        ],
    )


def stub_module(mocker, name, **attributes):
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    mocker.patch.dict("sys.modules", {name: module})
    return module


@pytest.fixture
def page(mocker, allocation_response):
    fetch = Mock(return_value=allocation_response)
    cards = Mock()
    sidebar = Mock(
        return_value=(
            "user-1",
            {"latitude": 48.8, "longitude": 2.3},
            {"model_version": "linucb-v1", "size": 2},
            2,
            True,
            "https://recommendation.test/",
            None,
            "api-token",
        )
    )
    start_point = Mock(return_value=None)
    offer_source = Mock()
    stub_module(mocker, "components", __path__=[])
    stub_module(mocker, "components.card_renderer", show_recommendations=cards, show_similar_offer_source=offer_source)
    stub_module(
        mocker,
        "components.sidebar",
        render_playlist_recommendation_sidebar=sidebar,
        render_slot_start_point=start_point,
    )
    stub_module(mocker, "components.env_banner", render_env_banner=Mock())
    stub_module(mocker, "components.request_debug", render_request_debug=Mock())
    stub_module(mocker, "services.backend_api_client", fetch_slot_allocation=fetch)
    app = StreamlitApp.from_file(str(STREAMLIT_DIR / "pages" / "Slot_Allocation.py"), default_timeout=15)
    return app, fetch, cards, sidebar


def test_page_displays_ordered_cards_and_policy_decisions(page):
    app, fetch, cards, sidebar = page
    app.run()
    assert not app.exception
    sidebar.assert_called_once_with(slot_allocation=True, offer_seeded=False)
    fetch.assert_called_once_with(
        "https://recommendation.test/slot_allocation/user-1",
        {"latitude": 48.8, "longitude": 2.3},
        {"model_version": "linucb-v1", "size": 2},
        None,
        "api-token",
    )
    assert cards.call_args.kwargs["offer_ids"] == ["offer-z", "offer-a"]
    assert cards.call_args.kwargs["max_offers_to_fetch"] == 2
    assert cards.call_args.kwargs["latitude"] == 48.8
    table = app.dataframe[0].value
    assert table["Position"].tolist() == [1, 2]
    assert table["Offre ID"].tolist() == ["offer-z", "offer-a"]
    assert table["Propension"].tolist()[0] == 0.5
    assert table["Modèle effectif"].tolist() == ["linucb-v1", "fallback:rrf"]
    assert table["Motif de repli"].fillna("").tolist() == ["", "policy_failure"]
    assert "repli" in app.warning[0].value
    assert any("call-1" in element.value for element in app.text)


def test_page_calls_the_similar_offer_route_in_offer_mode(page, mocker):
    app, fetch, _, sidebar = page
    mocker.patch.object(sys.modules["components.sidebar"], "render_slot_start_point", return_value="offer/1")
    app.run()
    assert not app.exception
    sidebar.assert_called_once_with(slot_allocation=True, offer_seeded=True)
    assert fetch.call_args.args[:2] == (
        "https://recommendation.test/slot_allocation/similar_offer/offer%2F1",
        {"latitude": 48.8, "longitude": 2.3, "user_id": "user-1"},
    )
    assert "non recommandable" in app.info[0].value


def test_page_handles_empty_playlist(page):
    app, fetch, cards, _ = page
    fetch.return_value = SlotAllocationResponse(reco_call_id="call-empty", call_id="call-empty", items=[])
    app.run()
    assert not app.exception
    assert "Aucune offre" in app.warning[0].value
    cards.assert_not_called()
    assert not app.dataframe


@pytest.mark.parametrize("failure", ["http", "schema"])
def test_page_displays_api_failures_without_rendering_cards(page, failure):
    app, fetch, cards, _ = page
    if failure == "http":
        response = requests.Response()
        response.status_code = 503
        response._content = b"Service unavailable"
        fetch.side_effect = requests.HTTPError("503", response=response)
    else:
        with pytest.raises(ValidationError) as error:
            SlotAllocationResponse.model_validate({})
        fetch.side_effect = error.value
    app.run()
    assert not app.exception
    assert app.error
    cards.assert_not_called()
    if failure == "http":
        assert app.code[0].value == "Service unavailable"


@pytest.mark.parametrize("missing", ["user", "model"])
def test_page_requires_user_and_model_before_calling_api(page, missing):
    app, fetch, cards, sidebar = page
    inputs = list(sidebar.return_value)
    if missing == "user":
        inputs[0] = " "
    else:
        inputs[2] = {"model_version": "", "size": 2}
    sidebar.return_value = tuple(inputs)
    app.run()
    assert not app.exception
    assert app.error
    fetch.assert_not_called()
    cards.assert_not_called()


@pytest.fixture
def backend_client(mocker):
    stub_module(mocker, "streamlit_env_config", BACKEND_BASE_URL="https://backend.test")
    spec = importlib.util.spec_from_file_location(
        "streamlit_backend_api_client", STREAMLIT_DIR / "services" / "backend_api_client.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_client_posts_filters_auth_proxy_and_validates_decisions(backend_client, allocation_response, mocker):
    post = mocker.patch.object(backend_client.requests, "post")
    post.return_value.text = allocation_response.model_dump_json()
    proxy = {"https": "socks5h://localhost:1080"}
    result = backend_client.fetch_slot_allocation(
        "https://recommendation.test/slot_allocation/user-1",
        {"latitude": 48.8},
        {"model_version": "linucb-v1", "size": 2},
        proxy,
        "api-token",
    )
    assert result == allocation_response
    post.assert_called_once_with(
        "https://recommendation.test/slot_allocation/user-1",
        params={"latitude": 48.8},
        json={"model_version": "linucb-v1", "size": 2},
        headers={"X-API-Key": "api-token"},
        proxies=proxy,
        timeout=120,
    )
    post.return_value.raise_for_status.assert_called_once()


def test_client_rejects_malformed_decisions(backend_client, allocation_response, mocker):
    post = mocker.patch.object(backend_client.requests, "post")
    invalid = allocation_response.model_dump(mode="json")
    invalid["items"][0]["propensity"] = 1.5
    post.return_value.text = json.dumps(invalid)
    with pytest.raises(ValidationError):
        backend_client.fetch_slot_allocation("https://recommendation.test", {}, {})
