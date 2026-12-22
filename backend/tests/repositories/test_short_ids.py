from datetime import datetime, timezone
from uuid import uuid4

import pytest
from psycopg.errors import ForeignKeyViolation
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models import DataSource, SeriesSample, User
from app.models.short_ids import SOURCE_SHORT_ID_MAX, USER_SHORT_ID_MAX
from app.repositories.data_point_series_repository import DataPointSeriesRepository
from app.schemas.enums import SERIES_TYPE_DEFINITIONS, SeriesType, get_series_type_id
from app.schemas.model_crud.activities import TimeSeriesSampleCreate
from tests.factories import DataSourceFactory, UserFactory


def next_user_short_id(db: Session) -> int:
    return db.execute(text("SELECT next_user_short_id FROM instance_settings WHERE id = 1")).scalar_one()


def set_next_user_short_id(db: Session, value: int) -> None:
    UserFactory()
    db.execute(text("UPDATE instance_settings SET next_user_short_id = :value WHERE id = 1"), {"value": value})


def set_next_source_short_id(db: Session, user: User, value: int) -> None:
    db.execute(text('UPDATE "user" SET next_source_short_id = :value WHERE id = :id'), {"value": value, "id": user.id})
    db.expire(user)


class TestUserShortIds:
    def test_users_are_numbered_one_after_another(self, db: Session) -> None:
        first, second, third = UserFactory(), UserFactory(), UserFactory()

        assert [second.short_id - first.short_id, third.short_id - second.short_id] == [1, 1]
        assert next_user_short_id(db) == third.short_id + 1

    def test_a_rolled_back_user_returns_its_number(self, db: Session) -> None:
        before = UserFactory().short_id
        with db.begin_nested() as savepoint:
            UserFactory()
            savepoint.rollback()

        assert UserFactory().short_id == before + 1

    def test_numbers_continue_below_zero_after_the_maximum(self, db: Session) -> None:
        set_next_user_short_id(db, USER_SHORT_ID_MAX)

        assert [UserFactory().short_id for _ in range(3)] == [USER_SHORT_ID_MAX, -1, -2]

    def test_the_last_negative_number_is_handed_out_and_then_none(self, db: Session) -> None:
        set_next_user_short_id(db, -USER_SHORT_ID_MAX - 1)
        assert UserFactory().short_id == -USER_SHORT_ID_MAX - 1

        with pytest.raises(DBAPIError, match="user short ids are exhausted"), db.begin_nested():
            UserFactory()

    def test_a_given_short_id_is_kept_and_takes_no_number(self, db: Session) -> None:
        UserFactory()
        before = next_user_short_id(db)

        assert UserFactory(short_id=-1_000_000).short_id == -1_000_000
        assert next_user_short_id(db) == before


class TestDataSourceShortIds:
    def test_sources_are_numbered_per_user_from_zero(self, db: Session) -> None:
        alice, bob = UserFactory(), UserFactory()

        alice_sources = [DataSourceFactory(user=alice).short_id for _ in range(3)]
        bob_sources = [DataSourceFactory(user=bob).short_id for _ in range(2)]

        assert alice_sources == [0, 1, 2]
        assert bob_sources == [0, 1]

    def test_a_deleted_source_number_is_not_reused(self, db: Session) -> None:
        user = UserFactory()
        DataSourceFactory(user=user)
        db.delete(DataSourceFactory(user=user))
        db.flush()

        assert DataSourceFactory(user=user).short_id == 2

    def test_a_rolled_back_source_returns_its_number(self, db: Session) -> None:
        user = UserFactory()
        with db.begin_nested() as savepoint:
            DataSourceFactory(user=user)
            savepoint.rollback()

        assert DataSourceFactory(user=user).short_id == 0

    def test_numbers_continue_below_zero_after_the_maximum(self, db: Session) -> None:
        user = UserFactory()
        set_next_source_short_id(db, user, SOURCE_SHORT_ID_MAX)

        assert [DataSourceFactory(user=user).short_id for _ in range(3)] == [SOURCE_SHORT_ID_MAX, -1, -2]

    def test_a_user_out_of_numbers_gets_no_new_source(self, db: Session) -> None:
        user = UserFactory()
        set_next_source_short_id(db, user, -SOURCE_SHORT_ID_MAX - 1)
        assert DataSourceFactory(user=user).short_id == -SOURCE_SHORT_ID_MAX - 1

        with pytest.raises(DBAPIError, match="data source short ids are exhausted"), db.begin_nested():
            DataSourceFactory(user=user)

    def test_sources_created_in_one_batch_get_distinct_numbers(self, db: Session) -> None:
        user = UserFactory()
        samples = [
            TimeSeriesSampleCreate(
                user_id=user.id,
                source="apple_health_sdk",
                device_model=f"Watch{n}",
                recorded_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
                value=n,
                series_type=SeriesType.steps,
            )
            for n in range(3)
        ]

        DataPointSeriesRepository(SeriesSample).bulk_create(db, samples)

        assert sorted(db.scalars(select(DataSource.short_id).where(DataSource.user_id == user.id))) == [0, 1, 2]


class TestSeriesSampleShortIds:
    def test_a_written_sample_carries_the_short_ids_of_its_user_source_and_type(self, db: Session) -> None:
        user = UserFactory()
        DataSourceFactory(user=user)
        sample = TimeSeriesSampleCreate(
            user_id=user.id,
            source="oura",
            recorded_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            value=10,
            series_type=SeriesType.steps,
        )

        DataPointSeriesRepository(SeriesSample).bulk_create(db, [sample])

        row = db.query(SeriesSample).one()
        source = db.get(DataSource, row.data_source_id)
        assert source is not None
        assert (row.user_short_id, row.source_short_id, row.type_short_id) == (
            user.short_id,
            source.short_id,
            get_series_type_id(SeriesType.steps),
        )
        assert source.short_id == 1

    def test_a_sample_written_alone_carries_its_short_ids(self, db: Session) -> None:
        user = UserFactory()
        sample = TimeSeriesSampleCreate(
            user_id=user.id,
            source="oura",
            recorded_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            value=10,
            series_type=SeriesType.steps,
        )

        DataPointSeriesRepository(SeriesSample).create(db, sample)

        row = db.query(SeriesSample).one()
        assert (row.user_short_id, row.source_short_id, row.type_short_id) == (
            user.short_id,
            0,
            get_series_type_id(SeriesType.steps),
        )

    def test_an_update_fills_the_short_ids_of_a_row_written_before_them(self, db: Session) -> None:
        user = UserFactory()
        sample = TimeSeriesSampleCreate(
            user_id=user.id,
            source="oura",
            recorded_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            value=10,
            series_type=SeriesType.steps,
        )
        repo = DataPointSeriesRepository(SeriesSample)
        repo.bulk_create(db, [sample])
        db.execute(text("UPDATE series_sample SET user_short_id = NULL, source_short_id = NULL, type_short_id = NULL"))

        repo.bulk_create(db, [sample.model_copy(update={"value": 11})])

        row = db.query(SeriesSample).populate_existing().one()
        assert (row.user_short_id, row.source_short_id) == (user.short_id, 0)

    def test_a_sample_of_a_source_deleted_meanwhile_fails_instead_of_vanishing(self, db: Session) -> None:
        repo = DataPointSeriesRepository(SeriesSample)
        row = repo._StagingRow(
            data_source_id=uuid4(),
            recorded_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            zone_offset=None,
            window_seconds=None,
            value=1,
            series_type_definition_id=get_series_type_id(SeriesType.steps),
        )

        with pytest.raises(ForeignKeyViolation), db.begin_nested():
            repo._insert_data_points(db, [row], {})

    def test_every_series_type_id_fits_the_smallint_type_column(self) -> None:
        assert all(0 <= type_id <= SOURCE_SHORT_ID_MAX for type_id, _, _ in SERIES_TYPE_DEFINITIONS)
