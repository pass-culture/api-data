from datetime import datetime

import sqlalchemy.orm as sa_orm
from sqlalchemy import ARRAY
from sqlalchemy import JSON
from sqlalchemy import Boolean
from sqlalchemy import DateTime
from sqlalchemy import Float
from sqlalchemy import Integer
from sqlalchemy import String

from models.base import Base


class EnrichedUser(Base):
    __tablename__ = "enriched_user_mv"

    user_id: sa_orm.Mapped[str] = sa_orm.mapped_column(String(256), primary_key=True)

    booking_cnt: sa_orm.Mapped[int] = sa_orm.mapped_column(Integer)
    consult_offer: sa_orm.Mapped[int] = sa_orm.mapped_column(Integer)
    has_added_offer_to_favorites: sa_orm.Mapped[int] = sa_orm.mapped_column(Integer)
    user_birth_date: sa_orm.Mapped[datetime | None] = sa_orm.mapped_column(DateTime(timezone=False))
    user_deposit_creation_date: sa_orm.Mapped[datetime | None] = sa_orm.mapped_column(DateTime(timezone=False))
    user_deposit_initial_amount: sa_orm.Mapped[float] = sa_orm.mapped_column(Float)
    user_theoretical_remaining_credit: sa_orm.Mapped[float] = sa_orm.mapped_column(Float)
    user_department_code: sa_orm.Mapped[str | None] = sa_orm.mapped_column(String(3), nullable=True)
    user_subscription_latitude: sa_orm.Mapped[float | None] = sa_orm.mapped_column(Float, nullable=True)
    user_subscription_longitude: sa_orm.Mapped[float | None] = sa_orm.mapped_column(Float, nullable=True)
    user_is_embedded: sa_orm.Mapped[bool] = sa_orm.mapped_column(Boolean)
    device: sa_orm.Mapped[str | None] = sa_orm.mapped_column(String(128), nullable=True)
    country: sa_orm.Mapped[str | None] = sa_orm.mapped_column(String(8), nullable=True)
    two_tower_embedding: sa_orm.Mapped[list[float] | None] = sa_orm.mapped_column(
        ARRAY(Float), nullable=True
    )
    semantic_embedding_last_5: sa_orm.Mapped[list[float] | None] = sa_orm.mapped_column(
        ARRAY(Float), nullable=True
    )
    diversity_state: sa_orm.Mapped[dict | None] = sa_orm.mapped_column(JSON, nullable=True)
