from decimal import Decimal
from typing import Annotated, Any, TypeVar
from uuid import UUID

from sqlalchemy import BigInteger, FetchedValue, ForeignKey, Integer, Numeric, SmallInteger, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import mapped_column

from app.utils.token_encryption import EncryptedText

T = TypeVar("T")

# Pre-defined indexes
Indexed = Annotated[T, mapped_column(index=True)]
PrimaryKey = Annotated[T, mapped_column(primary_key=True)]
PKAutoIncrement = Annotated[
    T,
    mapped_column(primary_key=True, autoincrement=True),
]  # use for composite integer primary keys (single PK int will have it auto enabled)
Unique = Annotated[T, mapped_column(unique=True)]

# Relationship types
type OneToMany[T] = list[T]
type ManyToOne[T] = T
type OneToOne[T] = T

# Custom types
json_binary = Annotated[list[dict[str, Any]], mapped_column(JSONB)]
json_object = Annotated[dict[str, Any], mapped_column(JSONB)]
int_zero = Annotated[int, mapped_column(server_default=text("0"))]
bigint_zero = Annotated[int, mapped_column(BigInteger, server_default=text("0"))]
smallint = Annotated[int, mapped_column(SmallInteger)]
# Numbered on insert by the triggers in app/models/short_ids.py
short_id_int = Annotated[int, mapped_column(Integer, server_default=FetchedValue())]
short_id_small = Annotated[int, mapped_column(SmallInteger, server_default=FetchedValue())]
bool_true = Annotated[bool, mapped_column(server_default=text("true"))]
bool_false = Annotated[bool, mapped_column(server_default=text("false"))]
email = Annotated[str, mapped_column(String)]
str_10 = Annotated[str, mapped_column(String(10))]
str_32 = Annotated[str, mapped_column(String(32))]
str_50 = Annotated[str, mapped_column(String(50))]
str_64 = Annotated[str, mapped_column(String(64))]
str_100 = Annotated[str, mapped_column(String(100))]
str_255 = Annotated[str, mapped_column(String(255))]
numeric_5_2 = Annotated[Decimal, mapped_column(Numeric(5, 2))]
numeric_6_3 = Annotated[Decimal, mapped_column(Numeric(6, 3))]
numeric_10_3 = Annotated[Decimal, mapped_column(Numeric(10, 3))]
numeric_10_2 = Annotated[Decimal, mapped_column(Numeric(10, 2))]
numeric_15_5 = Annotated[Decimal, mapped_column(Numeric(15, 5))]
numeric_unbounded = Annotated[Decimal, mapped_column(Numeric)]
# A provider secret (OAuth token, webhook secret): plaintext or encrypted in the row, always the secret on the model.
# Deferred, decrypted on access: a secret that doesn't decrypt fails only what reads it, not listing or disconnecting.
encrypted_secret = Annotated[str, mapped_column(EncryptedText, deferred=True)]
# The OAuth token pair: one group, so reading either loads both in one query
encrypted_token = Annotated[str, mapped_column(EncryptedText, deferred=True, deferred_group="tokens")]
# Values written to the unbounded columns are rounded here: GPS keeps ~1 cm, float noise stays out of the rows.
SERIES_VALUE_SCALE = 7

# Custom foreign keys
FKDeveloper = Annotated[UUID, mapped_column(ForeignKey("developer.id", ondelete="SET NULL"))]
FKApplication = Annotated[UUID, mapped_column(ForeignKey("application.id", ondelete="CASCADE"))]
FKUser = Annotated[UUID, mapped_column(ForeignKey("user.id", ondelete="CASCADE"))]
FKEventRecord = Annotated[
    UUID,
    mapped_column(ForeignKey("event_record.id", ondelete="CASCADE"), primary_key=True),
]
FKEventRecordRef = Annotated[
    UUID,
    mapped_column(ForeignKey("event_record.id", ondelete="CASCADE")),
]
FKDataSource = Annotated[
    UUID,
    mapped_column(ForeignKey("data_source.id", ondelete="CASCADE")),
]
FKUserConnection = Annotated[
    UUID | None,
    mapped_column(ForeignKey("user_connection.id", ondelete="SET NULL"), nullable=True),
]
FKSeriesTypeDefinition = Annotated[
    int,
    mapped_column(ForeignKey("series_type_definition.id", ondelete="RESTRICT")),
]
FKSyncRun = Annotated[
    UUID,
    mapped_column(ForeignKey("sync_run.id", ondelete="CASCADE"), primary_key=True),
]
