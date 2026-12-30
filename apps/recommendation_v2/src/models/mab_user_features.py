from datetime import datetime

import sqlalchemy.orm as sa_orm
from sqlalchemy import ARRAY
from sqlalchemy import DateTime
from sqlalchemy import Double
from sqlalchemy import Text
from sqlalchemy.dialects.postgresql import JSONB

from models.base import Base


class MabUserFeatures(Base):
    """Subset of the data-gcp `public.mab_user_features` table used for serving."""

    __tablename__ = "mab_user_features"

    user_id: sa_orm.Mapped[str] = sa_orm.mapped_column(Text, primary_key=True)
    feature_as_of_timestamp: sa_orm.Mapped[datetime | None] = sa_orm.mapped_column(DateTime(timezone=True))
    two_tower_embedding: sa_orm.Mapped[list[float] | None] = sa_orm.mapped_column(ARRAY(Double))
    two_tower_status: sa_orm.Mapped[str | None] = sa_orm.mapped_column(Text)
    semantic_embedding_last_5: sa_orm.Mapped[list[float] | None] = sa_orm.mapped_column(ARRAY(Double))
    semantic_status: sa_orm.Mapped[str | None] = sa_orm.mapped_column(Text)
    diversity_state: sa_orm.Mapped[dict | None] = sa_orm.mapped_column(JSONB)
    diversity_status: sa_orm.Mapped[str | None] = sa_orm.mapped_column(Text)
