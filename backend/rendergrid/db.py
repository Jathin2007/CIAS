from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from rendergrid.config import get_settings


class Base(DeclarativeBase):
    pass


_settings = get_settings()
# Small pool: this runs on a 16 GB laptop next to other workloads.
engine = create_engine(_settings.database_url, pool_size=5, max_overflow=5, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
