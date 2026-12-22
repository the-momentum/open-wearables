from collections.abc import Iterator
from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy import UUID as SQL_UUID
from sqlalchemy import Date, DateTime, Engine, String, Text, create_engine, func, inspect
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    declared_attr,
    mapped_column,
    sessionmaker,
)

from app.config import settings
from app.schemas.auth import ConnectionStatus, LiveSyncMode, SDKTokenOrigin, TokenType
from app.schemas.enums import (
    AggregationMethod,
    ComputedBy,
    DataGranularity,
    HealthScoreCategory,
    PeriodKind,
    ProviderName,
    SdkBatchStatus,
)
from app.schemas.model_crud.user_management import InvitationStatus
from app.schemas.sync_status import SyncScope, SyncSource, SyncStatus
from app.utils.mappings_meta import AutoRelMeta
from app.utils.token_encryption import EncryptedText

engine = create_engine(
    settings.db_uri,
    pool_pre_ping=True,
    pool_size=20,
    max_overflow=30,
    pool_timeout=30,
    pool_recycle=3600,
)


def _prepare_sessionmaker(engine: Engine) -> sessionmaker:
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


class BaseDbModel(DeclarativeBase, metaclass=AutoRelMeta):
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    @declared_attr.directive
    def __tablename__(self) -> str:
        return self.__name__.lower()

    @property
    def id_str(self) -> str:
        identity = inspect(self).identity
        if identity is None:
            raise ValueError(f"{type(self).__name__} has no identity before it is flushed")
        return f"{identity[0]}"

    def __repr__(self) -> str:
        state = inspect(self)
        fields = []
        for col in state.mapper.columns:
            if isinstance(col.type, EncryptedText):
                # A provider secret: left out unless loaded (loading would decrypt it, which can fail), and masked
                if col.key in state.unloaded:
                    continue
                fields.append(f"{col.key}={'***' if getattr(self, col.key) is not None else None}")
            else:
                fields.append(f"{col.key}={repr(getattr(self, col.key, None))}")
        return f"<{self.__class__.__name__}({', '.join(fields)})>"

    type_annotation_map = {
        str: Text,
        UUID: SQL_UUID,
        date: Date,
        datetime: DateTime(timezone=True),
        ConnectionStatus: String(64),
        LiveSyncMode: String(32),
        DataGranularity: String(32),
        InvitationStatus: String(50),
        ProviderName: String(50),
        HealthScoreCategory: String(32),
        TokenType: String(64),
        SDKTokenOrigin: String(32),
        AggregationMethod: String(32),
        PeriodKind: String(32),
        ComputedBy: String(32),
        SyncSource: String(32),
        SyncScope: String(32),
        SyncStatus: String(32),
        SdkBatchStatus: String(32),
    }


SessionLocal = _prepare_sessionmaker(engine)


def _get_db_dependency() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    except Exception as exc:
        db.rollback()
        raise exc
    finally:
        db.close()


DbSession = Annotated[Session, Depends(_get_db_dependency)]
