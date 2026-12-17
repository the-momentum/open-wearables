"""Tests for the sync status service.

Verifies persistence (Redis history & runs), terminal-event Svix
dispatch, and the SSE replay/streaming generator.
"""

import json
import threading
import time
from collections.abc import Callable, Generator
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
import time_machine

import app.services.sync_status_service as sync_status_service
from app.constants.celery_tasks import CeleryTask
from app.integrations.redis_client import get_redis_client
from app.schemas.sync_status import SyncScope, SyncSource, SyncStage, SyncStatus, SyncStatusEvent


@pytest.fixture
def user_id() -> str:
    return str(uuid4())


def _build_event(
    user_id: str,
    *,
    stage: SyncStage = SyncStage.STARTED,
    status: SyncStatus = SyncStatus.IN_PROGRESS,
    run_id: str | None = None,
) -> SyncStatusEvent:
    return SyncStatusEvent(
        run_id=run_id or sync_status_service.new_run_id(),
        user_id=user_id,
        provider="garmin",
        source=SyncSource.PULL,
        stage=stage,
        status=status,
    )


class TestEmitAndPersist:
    def test_emit_persists_event_in_recent_list(self, user_id: str) -> None:
        event = _build_event(user_id)
        sync_status_service.emit(event)

        recent = sync_status_service.get_recent_events(user_id)
        assert len(recent) == 1
        assert recent[0].run_id == event.run_id
        assert recent[0].user_id == event.user_id

    def test_get_recent_events_returns_newest_first(self, user_id: str) -> None:
        first = _build_event(user_id)
        second = _build_event(user_id)
        sync_status_service.emit(first)
        sync_status_service.emit(second)

        recent = sync_status_service.get_recent_events(user_id, limit=10)
        assert [e.run_id for e in recent] == [second.run_id, first.run_id]

    def test_recent_list_is_capped(self, user_id: str) -> None:
        with patch.object(sync_status_service, "MAX_RECENT_EVENTS", 5):
            for _ in range(8):
                sync_status_service.emit(_build_event(user_id))
            recent = sync_status_service.get_recent_events(user_id, limit=20)
            assert len(recent) == 5

    def test_run_summaries_aggregate_per_run(self, user_id: str) -> None:
        run_id = sync_status_service.new_run_id()
        sync_status_service.emit(_build_event(user_id, run_id=run_id, stage=SyncStage.STARTED))
        sync_status_service.emit(
            _build_event(user_id, run_id=run_id, stage=SyncStage.PROCESSING),
        )
        sync_status_service.emit(
            _build_event(
                user_id,
                run_id=run_id,
                stage=SyncStage.COMPLETED,
                status=SyncStatus.SUCCESS,
            ),
        )

        summaries = sync_status_service.get_run_summaries(user_id)
        assert len(summaries) == 1
        summary = summaries[0]
        assert summary.run_id == run_id
        assert summary.stage == SyncStage.COMPLETED.value
        assert summary.status == SyncStatus.SUCCESS.value


class _InlineThread:
    """Run the dispatched work on the calling thread.

    ``emit_event`` hands the outgoing webhook to a daemon thread, so the mocks
    are still pending when a test asserts on them. Running the target inline
    keeps the dispatch observable as soon as ``emit_sync_completed`` returns.
    """

    def __init__(
        self,
        target: Callable[..., None],
        args: tuple[object, ...] = (),
        kwargs: dict[str, object] | None = None,
        daemon: bool | None = None,
        **_ignored: object,
    ) -> None:
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self) -> None:
        self._target(*self._args, **self._kwargs)


class TestTerminalSvixDispatch:
    @pytest.fixture
    def mock_outgoing(self) -> Generator[dict[str, object], None, None]:
        threading_shim = SimpleNamespace(Thread=_InlineThread, Event=threading.Event)
        with (
            patch("app.services.sync_status_service.threading", threading_shim),
            patch("app.services.outgoing_webhooks.events.on_sync_started", autospec=True) as started,
            patch("app.services.outgoing_webhooks.events.on_sync_completed", autospec=True) as completed,
            patch("app.services.outgoing_webhooks.events.on_sync_failed", autospec=True) as failed,
        ):
            yield {"started": started, "completed": completed, "failed": failed}

    def test_started_dispatches_outgoing_started(
        self,
        user_id: str,
        mock_outgoing: dict[str, object],
    ) -> None:
        sync_status_service.emit_sync_started(user_id, "garmin", SyncSource.PULL, run_id="run_a")
        mock_outgoing["started"].assert_called_once()

    def test_completed_dispatches_outgoing_completed(
        self,
        user_id: str,
        mock_outgoing: dict[str, object],
    ) -> None:
        sync_status_service.emit_sync_completed(user_id, "garmin", SyncSource.PULL, run_id="run_b")
        mock_outgoing["completed"].assert_called_once()

    def test_completed_forwards_the_run_window(
        self,
        user_id: str,
        mock_outgoing: dict[str, object],
    ) -> None:
        with patch("celery.current_app", autospec=True):
            sync_status_service.emit_sync_completed(
                user_id,
                "oura",
                SyncSource.PULL,
                run_id="run_w",
                window_start=datetime(2026, 12, 1, tzinfo=timezone.utc),
                window_end=datetime(2026, 12, 8, tzinfo=timezone.utc),
            )

        kwargs = mock_outgoing["completed"].call_args.kwargs
        assert kwargs["window_start"] == "2026-12-01T00:00:00+00:00"
        assert kwargs["window_end"] == "2026-12-08T00:00:00+00:00"

    @pytest.mark.parametrize(("scope", "rolls_up"), [(SyncScope.HISTORICAL, True), (SyncScope.LIVE, False)])
    def test_a_finished_history_sync_rolls_up_right_away(
        self,
        user_id: str,
        mock_outgoing: dict[str, object],
        scope: SyncScope,
        rolls_up: bool,
    ) -> None:
        with patch("celery.current_app", autospec=True) as celery_app:
            sync_status_service.emit_sync_completed(user_id, "garmin", SyncSource.PULL, run_id="run_h", scope=scope)

        assert celery_app.send_task.called is rolls_up
        if rolls_up:
            celery_app.send_task.assert_called_once_with(CeleryTask.ROLL_UP_QUEUED_DAYS, retry=False)

    def test_failed_dispatches_outgoing_failed(
        self,
        user_id: str,
        mock_outgoing: dict[str, object],
    ) -> None:
        sync_status_service.emit_sync_failed(user_id, "garmin", SyncSource.PULL, run_id="run_c", error="boom")
        mock_outgoing["failed"].assert_called_once()

    def test_progress_does_not_fire_outgoing_webhook(
        self,
        user_id: str,
        mock_outgoing: dict[str, object],
    ) -> None:
        sync_status_service.emit_sync_progress(user_id, "garmin", SyncSource.PULL, run_id="run_d")
        for mock in mock_outgoing.values():
            mock.assert_not_called()


class TestStreamUserEvents:
    def test_stream_replays_recent_events(self, user_id: str) -> None:
        sync_status_service.emit(_build_event(user_id))
        sync_status_service.emit(_build_event(user_id))

        gen = sync_status_service.stream_user_events(user_id, replay_last=2)
        chunks: list[str] = []
        # First chunk is the connect comment, then two replayed events
        for _ in range(3):
            chunks.append(next(gen))

        assert chunks[0].startswith(":")  # connected comment
        assert "event: sync.status" in chunks[1]
        assert "event: sync.status" in chunks[2]

    def test_stream_forwards_published_events(self, user_id: str) -> None:
        stop = threading.Event()
        gen = sync_status_service.stream_user_events(user_id, replay_last=0, stop_event=stop)
        # Drain initial connect comment
        next(gen)

        # Publish from another "process"
        run_id = sync_status_service.new_run_id()
        sync_status_service.emit(_build_event(user_id, run_id=run_id))

        chunk: str | None = None
        deadline = time.time() + 3.0
        while time.time() < deadline:
            value = next(gen)
            if "event: sync.status" in value:
                chunk = value
                break
        stop.set()

        assert chunk is not None
        # The data line carries JSON
        data_lines = [line[len("data: ") :] for line in chunk.splitlines() if line.startswith("data: ")]
        assert data_lines
        decoded = json.loads(data_lines[0])
        assert decoded["run_id"] == run_id


class TestEmitResilientToRedisFailure:
    def test_emit_swallows_redis_errors(self, user_id: str) -> None:
        with patch.object(sync_status_service, "get_redis_client", autospec=True) as mock:
            mock.side_effect = RuntimeError("redis down")
            # Should not raise
            sync_status_service.emit(_build_event(user_id))


class TestRedisHistoryTtl:
    def test_keys_have_expiry_set(self, user_id: str) -> None:
        sync_status_service.emit(_build_event(user_id))
        client = get_redis_client()
        ttl = client.ttl(f"sync:status:user:{user_id}:recent")
        assert ttl is not None
        assert int(ttl) > 0


class TestRunIndexIsBounded:
    """The run index is trimmed on write and read newest-first, so it cannot grow forever."""

    def test_runs_older_than_the_retention_window_are_dropped(self, user_id: str) -> None:
        client = get_redis_client()
        runs_key = sync_status_service._user_runs_key(user_id)
        stale = time.time() - sync_status_service.HISTORY_TTL_SECONDS - 60
        client.zadd(runs_key, {"pull_ancient": stale})

        sync_status_service.emit(_build_event(user_id))

        assert client.zscore(runs_key, "pull_ancient") is None
        assert client.zcard(runs_key) == 1

    def test_only_the_newest_runs_are_read(self, user_id: str) -> None:
        run_ids = [sync_status_service.new_run_id() for _ in range(5)]
        for run_id in run_ids:
            sync_status_service.emit(_build_event(user_id, run_id=run_id))

        summaries = sync_status_service.get_run_summaries(user_id, limit=2)

        assert [s.run_id for s in summaries] == run_ids[-1:-3:-1]

    def test_global_index_is_capped(self, user_id: str) -> None:
        with patch.object(sync_status_service, "MAX_INDEXED_RUNS", 3):
            for _ in range(5):
                sync_status_service.emit(_build_event(user_id))

        assert get_redis_client().zcard(sync_status_service._ALL_RUNS_KEY) == 3

    def test_expired_run_keys_are_skipped(self, user_id: str) -> None:
        """A run whose own key aged out leaves the index without breaking the read."""
        gone = sync_status_service.new_run_id()
        sync_status_service.emit(_build_event(user_id, run_id=gone))
        alive = _build_event(user_id)
        sync_status_service.emit(alive)
        get_redis_client().delete(sync_status_service._run_key(gone))

        summaries = sync_status_service.get_run_summaries(user_id)

        assert [s.run_id for s in summaries] == [alive.run_id]


class TestAllRunSummaries:
    """The admin view reads one global index instead of scanning Redis for users."""

    def test_runs_of_all_users_are_merged_newest_first(self) -> None:
        events = []
        with time_machine.travel(datetime.now(timezone.utc), tick=False) as traveller:
            for _ in range(3):
                events.append(_build_event(str(uuid4())))
                traveller.shift(timedelta(seconds=1))
        for event in events:
            sync_status_service.emit(event)

        summaries = sync_status_service.get_all_run_summaries(limit=2)

        assert [s.run_id for s in summaries] == [events[2].run_id, events[1].run_id]

    def test_does_not_scan_the_keyspace(self, user_id: str) -> None:
        sync_status_service.emit(_build_event(user_id))

        with patch.object(type(get_redis_client()), "scan", autospec=True, side_effect=AssertionError("SCAN used")):
            assert len(sync_status_service.get_all_run_summaries()) == 1

    def test_filters_walk_past_the_first_chunk(self, user_id: str) -> None:
        wanted = _build_event(user_id, stage=SyncStage.COMPLETED, status=SyncStatus.SUCCESS)
        sync_status_service.emit(wanted)
        with patch.object(sync_status_service, "_RUN_READ_CHUNK", 2):
            for _ in range(5):
                sync_status_service.emit(_build_event(user_id))

            summaries = sync_status_service.get_all_run_summaries(limit=1, status_filter=SyncStatus.SUCCESS.value)

        assert [s.run_id for s in summaries] == [wanted.run_id]

    def test_user_filter_reads_only_that_user(self, user_id: str) -> None:
        mine = _build_event(user_id)
        sync_status_service.emit(mine)
        sync_status_service.emit(_build_event(str(uuid4())))

        summaries = sync_status_service.get_all_run_summaries(user_id_filter=user_id)

        assert [s.run_id for s in summaries] == [mine.run_id]

    def test_started_at_is_recovered_for_terminal_events(self, user_id: str) -> None:
        run_id = sync_status_service.new_run_id()
        sync_status_service.emit_sync_started(user_id, "garmin", SyncSource.PULL, run_id=run_id)
        sync_status_service.emit_sync_completed(user_id, "garmin", SyncSource.PULL, run_id=run_id)

        [summary] = sync_status_service.get_all_run_summaries()

        assert summary.stage == SyncStage.COMPLETED.value
        assert summary.started_at is not None

    def test_terminal_only_run_does_not_read_recent_events(self, user_id: str) -> None:
        run_id = sync_status_service.new_run_id()
        sync_status_service.emit_sync_completed(user_id, "garmin", SyncSource.WEBHOOK, run_id=run_id)

        with patch.object(type(get_redis_client()), "lrange", autospec=True, side_effect=AssertionError("LRANGE used")):
            [summary] = sync_status_service.get_all_run_summaries()

        assert summary.started_at is None
