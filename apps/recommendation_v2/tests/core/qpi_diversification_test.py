from core.qpi_diversification import apply_qpi_offer_diversification

from tests.factories.schemas import EnrichedRecommendableOfferFactory


def _offers(*item_ids):
    return [EnrichedRecommendableOfferFactory.build(offer_id=item_id, item_id=item_id) for item_id in item_ids]


def test_qpi_diversification_alternates_blocks_of_three_offers_per_answer():
    # Same search_group_name for every offer: grouping must rely on the QPI answer only
    offers = [
        EnrichedRecommendableOfferFactory.build(offer_id=item_id, item_id=item_id, search_group_name="LIVRES")
        for item_id in ["r1", "r2", "r3", "r4", "r5", "r6", "r7", "m1", "m2", "k1", "k2", "k3", "k4"]
    ]
    answers = {
        **dict.fromkeys(["r1", "r2", "r3", "r4", "r5", "r6", "r7"], "ROMANCE"),
        **dict.fromkeys(["m1", "m2"], "METAL"),
        **dict.fromkeys(["k1", "k2", "k3", "k4"], "MANGAS"),
    }

    result = apply_qpi_offer_diversification(offers, answers)

    assert [offer.item_id for offer in result] == [
        "r1", "r2", "r3", "m1", "m2", "k1", "k2", "k3", "r4", "r5", "r6", "k4", "r7",
    ]  # fmt: skip
    assert {offer.item_id: offer.qpi_answer for offer in result} == answers


def test_qpi_diversification_keeps_offers_without_answer():
    result = apply_qpi_offer_diversification(_offers("a1", "x", "a2"), {"a1": "A", "a2": "A"})

    assert [offer.item_id for offer in result] == ["a1", "a2", "x"]
    assert result[-1].qpi_answer is None


def test_qpi_diversification_handles_empty_list():
    assert apply_qpi_offer_diversification([], {}) == []
