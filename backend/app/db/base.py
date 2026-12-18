from datetime import datetime, timezone
import uuid
from sqlalchemy import JSON, DateTime
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase


def generate_id() -> str:
    return str(uuid.uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


JSONType = JSON().with_variant(postgresql.JSONB(astext_type=None), "postgresql")
TimestampTZ = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass
