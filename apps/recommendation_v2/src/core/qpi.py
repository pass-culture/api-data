from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.qpi_gtl_mapping import QpiGtlMapping


async def resolve_gtl_labels_from_backend_names(db: AsyncSession, backend_names: list[str]) -> list[str]:
    """
    Resolves the Titelive GTL labels associated with a list of backend names.

    Used to translate the backend names into the `gtl_label` values expected by the Vertex AI retrieval filters.

    Args:
        db (AsyncSession): The active asynchronous database session (recommendation DB).
        backend_names (list[str]): Backend names to resolve.

    Returns:
        list[str]: The distinct, resolved `gtl_label` values matching the given `backend_names`.
            Backend names with no resolved GTL label are silently skipped.
    """
    if not backend_names:
        return []

    statement = (
        select(QpiGtlMapping.gtl_label)
        .where(QpiGtlMapping.backend_name.in_(backend_name for backend_name in backend_names))
        .where(QpiGtlMapping.gtl_label.is_not(None))
        .distinct()
    )
    result = await db.execute(statement)
    return [gtl_label for (gtl_label,) in result.all()]


async def resolve_qpi_gtl_labels(
    db: AsyncSession, user_id: str, qpi_answers: list[dict[str, str | list[str]]] | None
) -> list[str]:
    """
    Resolves the QPI (Quiz de Préférences Initial) answers sent by the client into Titelive GTL labels.

    Args:
        db (AsyncSession): The active asynchronous database session (recommendation DB).
        user_id (str): The unique identifier of the user, used for logging context.
        qpi_answers (list[dict[str, str | list[str]]] | None): The raw QPI answers sent by the client,
            or None if the client did not send any.

    Returns:
        list[str]: The resolved GTL labels, or an empty list if no QPI answers were provided.
    """
    if qpi_answers is None:
        logger.info(
            "No QPI answers provided by the client; skipping QPI GTL labels resolution.",
            extra={"user_id": user_id},
        )
        return []

    backend_names = [
        answer_id
        for record in qpi_answers
        if record["question_id"] in ("MUSIQUES", "LIVRES")
        for answer_id in record["answer_ids"]
    ]
    gtl_labels = await resolve_gtl_labels_from_backend_names(db, backend_names)
    return gtl_labels


