import random
from collections import defaultdict
from enum import StrEnum

from schemas.enriched_offer import EnrichedRecommendableOffer
from services.logger import logger


PRIMARY_MIXING_FEATURE = "search_group_name"
QPI_MAXIMUM_OFFERS_PER_ANSWER = 3
DEFAULT_SUB_MIXING_CONFIG = {
    "LIVRES": "gtl_id",
}


class GroupMergeStrategy(StrEnum):
    """Strategy used to flatten grouped offers back into a single list."""

    ROUND_ROBIN = "round_robin"
    SEQUENTIAL = "sequential"


# ==============================================================================
# SHARED HELPERS
# ==============================================================================


def _group_offers_by_attribute(
    offers: list[EnrichedRecommendableOffer], attribute_name: str
) -> dict[str, list[EnrichedRecommendableOffer]]:
    """
    Groups a flat list of offers into a dictionary based on a specific attribute.

    Args:
        offers (list[EnrichedRecommendableOffer]): The list of offers to group.
        attribute_name (str): The name of the attribute to use as the grouping key
                              (e.g., 'search_group_name' or 'gtl_id').

    Returns:
        dict[str, list[EnrichedRecommendableOffer]]: A dictionary where keys are the attribute values
                                              and values are lists of matching offers.
                                              Defaults to the key 'OTHER' if the attribute is missing.
    """
    grouped_offers = defaultdict(list)

    for offer in offers:
        # Fallback to 'OTHER' if the targeted feature is None or an empty string
        group_key = getattr(offer, attribute_name, "OTHER") or "OTHER"
        grouped_offers[group_key].append(offer)

    return dict(grouped_offers)


def _sort_group_keys_by_priority(offer_groups: dict[str, list[EnrichedRecommendableOffer]]) -> list[str]:
    """
    Sorts group keys by priority, used by every group-merging strategy to decide which
    group should be favored first in the output.

    Priority order:
        1. By the number of items in the group (descending)
        2. By the maximum item_score found within the group (descending)

    Args:
        offer_groups (dict[str, list[EnrichedRecommendableOffer]]): The grouped offers to prioritize.

    Returns:
        list[str]: The group keys, ordered from highest to lowest priority.
    """
    return sorted(
        offer_groups.keys(),
        key=lambda key: (len(offer_groups[key]), max(offer.item_score or 0 for offer in offer_groups[key])),
        reverse=True,
    )


# ==============================================================================
# MERGE STRATEGY — ROUND-ROBIN
# ==============================================================================


def _interleave_offer_groups_round_robin(
    offer_groups: dict[str, list[EnrichedRecommendableOffer]],
) -> list[EnrichedRecommendableOffer]:
    """
    Merges multiple grouped lists of offers using a Round-Robin algorithm.

    This ensures diversity in the final playlist by preventing multiple items
    from the same group from appearing consecutively. Groups are prioritized
    using `_sort_group_keys_by_priority`.

    Example Schema:
        Group A (Size 3): [A1, A2, A3]
        Group B (Size 2): [B1, B2]
        Group C (Size 1): [C1]

        Output sequence: A1 -> B1 -> C1 -> A2 -> B2 -> A3

    Args:
        offer_groups (dict[str, list[EnrichedRecommendableOffer]]): The grouped offers to interleave.

    Returns:
        list[EnrichedRecommendableOffer]: A single, flat, diversified list of offers.
    """
    interleaved_result = []

    # Initialize buckets based on the sorted priority
    active_buckets = [offer_groups[key] for key in _sort_group_keys_by_priority(offer_groups)]

    # Round-Robin extraction: take the first item of each bucket sequentially
    while active_buckets:
        for bucket in list(active_buckets):
            if not bucket:
                active_buckets.remove(bucket)
                continue

            # Pop the first element of the current bucket and append it to the result
            interleaved_result.append(bucket.pop(0))

    return interleaved_result


# ==============================================================================
# MERGE STRATEGY — SEQUENTIAL
# ==============================================================================


def _concatenate_offer_groups_sequential(
    offer_groups: dict[str, list[EnrichedRecommendableOffer]],
) -> list[EnrichedRecommendableOffer]:
    """
    Merges multiple grouped lists of offers by concatenating each group in full, one after
    another, instead of interleaving them. Offers sharing the same feature value therefore
    stay contiguous in the output. Groups are prioritized using `_sort_group_keys_by_priority`,
    same as `_interleave_offer_groups_round_robin`.

    Example Schema:
        Group A (Size 3): [A1, A2, A3]
        Group B (Size 2): [B1, B2]
        Group C (Size 1): [C1]

        Output sequence: A1 -> A2 -> A3 -> B1 -> B2 -> C1

    Args:
        offer_groups (dict[str, list[EnrichedRecommendableOffer]]): The grouped offers to concatenate.

    Returns:
        list[EnrichedRecommendableOffer]: A single, flat list of offers, grouped sequentially by feature.
    """
    return [offer for key in _sort_group_keys_by_priority(offer_groups) for offer in offer_groups[key]]


# ==============================================================================
# DIVERSIFICATION
# ==============================================================================


def _merge_offer_groups(
    offer_groups: dict[str, list[EnrichedRecommendableOffer]],
    merge_strategy: GroupMergeStrategy,
) -> list[EnrichedRecommendableOffer]:
    """
    Dispatches to the configured group-merging strategy.

    Args:
        offer_groups (dict[str, list[EnrichedRecommendableOffer]]): The grouped offers to merge.
        merge_strategy (GroupMergeStrategy): ROUND_ROBIN interleaves groups item-by-item;
                                             SEQUENTIAL concatenates each group in full.

    Returns:
        list[EnrichedRecommendableOffer]: A single, flat list of offers.
    """
    if merge_strategy == GroupMergeStrategy.SEQUENTIAL:
        return _concatenate_offer_groups_sequential(offer_groups)
    return _interleave_offer_groups_round_robin(offer_groups)


def apply_offer_diversification(
    offers: list[EnrichedRecommendableOffer],
    sub_mixing_configuration: dict[str, str] | None = None,
    *,
    should_shuffle_initial_list: bool = False,
    merge_strategy: GroupMergeStrategy = GroupMergeStrategy.ROUND_ROBIN,
) -> list[EnrichedRecommendableOffer]:
    """
    Applies business rules to ensure the final recommendation playlist is diverse.

    This acts as the main entry point for the diversification phase. It performs
    both a primary category mixing (e.g., mixing Books with Movies) and an optional
    sub-mixing for specific categories (e.g., mixing Manga with Sci-Fi within Books),
    then merges the groups back into a flat list using `merge_strategy`.

    Args:
        offers (list[EnrichedRecommendableOffer]): The ranked list of offers.
        sub_mixing_configuration (dict[str, str] | None): Mapping of category to its sub-feature.
                                                          Defaults to DEFAULT_SUB_MIXING_CONFIG.
        should_shuffle_initial_list (bool): If True, randomly shuffles offers before grouping.
                                            Defaults to False.
        merge_strategy (GroupMergeStrategy): ROUND_ROBIN (default) interleaves groups item-by-item;
                                             SEQUENTIAL concatenates each group in full.

    Returns:
        list[EnrichedRecommendableOffer]: The diversified playlist ready to be truncated and returned.
    """
    if not offers:
        return []

    # --- 1. Initial Entropy / Shuffling ---
    if should_shuffle_initial_list:
        offers = list(offers)
        random.shuffle(offers)

    configuration = sub_mixing_configuration if sub_mixing_configuration is not None else DEFAULT_SUB_MIXING_CONFIG

    # --- 2. Primary Grouping ---
    primary_offer_groups = _group_offers_by_attribute(offers, PRIMARY_MIXING_FEATURE)

    logger.debug(
        "🎨 Diversification: primary grouping done.",
        extra={
            "input_offers": len(offers),
            "group_count": len(primary_offer_groups),
            "groups": {k: len(v) for k, v in primary_offer_groups.items()},
        },
    )

    # --- 3. Sub-mixing Phase (Specific Categories) ---
    for category, sub_attribute in configuration.items():
        if category in primary_offer_groups:
            # Extract the specific category (e.g., 'LIVRES')
            category_specific_offers = primary_offer_groups[category]

            # Group it by its sub-feature (e.g., 'gtl_id')
            sub_grouped_offers = _group_offers_by_attribute(category_specific_offers, sub_attribute)

            # Merge the sub-groups back using the configured strategy
            primary_offer_groups[category] = _merge_offer_groups(sub_grouped_offers, merge_strategy)

    # --- 4. Final Global Merge ---
    final_diversified_playlist = _merge_offer_groups(primary_offer_groups, merge_strategy)

    logger.debug(
        "✅ Diversification completed.",
        extra={"input_offers": len(offers), "output_offers": len(final_diversified_playlist)},
    )

    return final_diversified_playlist


# ==============================================================================
# QPI DIVERSIFICATION
# ==============================================================================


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
