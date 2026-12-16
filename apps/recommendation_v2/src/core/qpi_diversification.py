from core.diversification import _group_offers_by_attribute
from schemas.enriched_offer import EnrichedRecommendableOffer
from services.logger import logger


QPI_MAXIMUM_OFFERS_PER_ANSWER = 3


def _interleave_offer_blocks_by_attribute(
    offers: list[EnrichedRecommendableOffer], attribute_name: str, block_size: int
) -> list[EnrichedRecommendableOffer]:
    """
    Groups offers by `attribute_name`, splits each group into blocks of `block_size` offers,
    then interleaves the blocks Round-Robin. Groups keep their first-appearance order and
    offers keep their order within each group.

    Example Schema (block_size=2):
        Group A: [A1, A2, A3]
        Group B: [B1, B2, B3]
        Group C: [C1]

        Output sequence: A1 -> A2 -> B1 -> B2 -> C1 -> A3 -> B3

    Args:
        offers (list[EnrichedRecommendableOffer]): The offers to interleave (order matters).
        attribute_name (str): The attribute to group by. Offers missing it fall back to 'OTHER'.
        block_size (int): The number of consecutive offers taken from a group in each block.

    Returns:
        list[EnrichedRecommendableOffer]: A single, flat list alternating blocks of each group.
    """
    offer_groups = _group_offers_by_attribute(offers, attribute_name)
    blocks_by_group = [
        [group[start : start + block_size] for start in range(0, len(group), block_size)]
        for group in offer_groups.values()
    ]

    interleaved_result: list[EnrichedRecommendableOffer] = []
    for block_index in range(max((len(blocks) for blocks in blocks_by_group), default=0)):
        for blocks in blocks_by_group:
            if block_index < len(blocks):
                interleaved_result.extend(blocks[block_index])

    return interleaved_result


def apply_qpi_offer_diversification(
    offers: list[EnrichedRecommendableOffer], qpi_answer_by_item_id: dict[str, str]
) -> list[EnrichedRecommendableOffer]:
    """
    Tags each offer with its QPI answer, then alternates blocks of at most 3 offers per answer
    (e.g. 3 romances -> 3 metal -> 3 mangas -> 3 romances -> ...) so that every answer is
    represented at the top of the playlist, whatever the number of offers retrieved per answer.

    Args:
        offers (list[EnrichedRecommendableOffer]): The resolved QPI offers, in retrieval order.
        qpi_answer_by_item_id (dict[str, str]): The QPI answer of each item_id (e.g. {"A": "MANGAS"}).

    Returns:
        list[EnrichedRecommendableOffer]: The diversified playlist ready to be truncated and returned.
    """
    for offer in offers:
        offer.qpi_answer = qpi_answer_by_item_id.get(offer.item_id)

    diversified_offers = _interleave_offer_blocks_by_attribute(
        offers, attribute_name="qpi_answer", block_size=QPI_MAXIMUM_OFFERS_PER_ANSWER
    )

    logger.debug(
        "🧩 QPI diversification applied.",
        extra={
            "input_offers": len(offers),
            "output_offers": len(diversified_offers),
            "offers_per_answer": {k: len(v) for k, v in _group_offers_by_attribute(offers, "qpi_answer").items()},
        },
    )

    return diversified_offers
