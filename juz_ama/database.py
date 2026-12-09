from pathlib import Path

from sqlalchemy import CheckConstraint, ForeignKey, Text, URL, create_engine, select
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.pool import NullPool

from juz_ama.application import BackendUnavailable
from juz_ama.config import DatabaseConfig
from juz_ama.domain import Surah

DATABASE_ERRORS = (SQLAlchemyError, ValueError, RuntimeError)


class CatalogBase(DeclarativeBase):
    pass


class SurahRecord(CatalogBase):
    __tablename__ = "juz_amma_surahs"
    __table_args__ = (
        CheckConstraint("number BETWEEN 78 AND 114"),
        CheckConstraint("size_bytes > 0"),
    )

    number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(Text)
    arabic_name: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text, unique=True)
    object_key: Mapped[str] = mapped_column(Text, unique=True)
    size_bytes: Mapped[int]

    def to_domain(self) -> Surah:
        return Surah(
            number=self.number,
            name=self.name,
            arabic_name=self.arabic_name,
            slug=self.slug,
            object_key=self.object_key,
            size_bytes=self.size_bytes,
        )


class SearchTermRecord(CatalogBase):
    __tablename__ = "juz_amma_search_terms"

    term: Mapped[str] = mapped_column(Text, primary_key=True)
    number: Mapped[int] = mapped_column(ForeignKey(SurahRecord.number), primary_key=True)


def catalog_engine(config: DatabaseConfig, *, read_only: bool = True) -> Engine:
    if config.remote:
        url = make_url(config.uri).set(drivername="sqlite+libsql")
        return create_engine(
            url.update_query_dict({"secure": "true"}),
            connect_args={"auth_token": config.auth_token},
            poolclass=NullPool,
        )
    return create_engine(
        URL.create(
            "sqlite+pysqlite",
            database=Path(config.uri).resolve().as_uri(),
            query={"mode": "ro" if read_only else "rwc", "uri": "true"},
        )
    )


class SQLAlchemySurahCatalog:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def list(self, term: str | None = None) -> list[Surah]:
        statement = select(SurahRecord).order_by(SurahRecord.number)
        if term is not None:
            matches = select(SearchTermRecord.number).where(
                SearchTermRecord.term.bool_op("GLOB")(term + "*")
            )
            statement = statement.where(SurahRecord.number.in_(matches))
        try:
            with Session(self._engine) as session:
                return [record.to_domain() for record in session.scalars(statement)]
        except DATABASE_ERRORS as error:
            raise BackendUnavailable("Catalog unavailable") from error

    def get(self, number: int) -> Surah | None:
        if not 78 <= number <= 114:
            return None
        try:
            with Session(self._engine) as session:
                record = session.get(SurahRecord, number)
                return record.to_domain() if record is not None else None
        except DATABASE_ERRORS as error:
            raise BackendUnavailable("Catalog unavailable") from error
