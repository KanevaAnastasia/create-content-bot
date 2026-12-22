from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import quiet_mode
from app.models import Base, BotUser


def _factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        db.add(
            BotUser(
                telegram_id=305928305,
                normalized_username=quiet_mode.QUIET_MODE_OWNER_USERNAME,
                display_name="Owner",
                role="admin",
                is_active=True,
                quiet_mode_enabled=True,
            )
        )
        db.commit()
    return factory


def _owner(factory):
    with factory() as db:
        return db.execute(select(BotUser)).scalar_one()


def test_automation_starts_at_next_moscow_midnight_without_changing_current_state():
    factory = _factory()
    before_midnight = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)

    assert quiet_mode.enable_automatic_quiet_mode_from_next_midnight(
        now=before_midnight,
        session_factory=factory,
    )
    armed = _owner(factory)
    assert armed.quiet_mode_enabled is True
    assert armed.quiet_mode_auto_generation_target == 0

    result = quiet_mode.reset_automatic_quiet_mode_cycle(
        now=datetime(2026, 10, 31, 21, 0, tzinfo=timezone.utc),
        target=11,
        session_factory=factory,
    )
    reset = _owner(factory)
    assert result["changed"] is True
    assert reset.quiet_mode_enabled is False
    assert reset.quiet_mode_auto_cycle_date.isoformat() == "2026-11-01"
    assert reset.quiet_mode_auto_generation_target == 11
    assert reset.quiet_mode_auto_generation_count == 0


def test_successful_generations_close_quiet_mode_at_target_and_stop_counting():
    factory = _factory()
    midnight = datetime(2026, 10, 31, 21, 0, tzinfo=timezone.utc)
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=midnight, session_factory=factory)
    quiet_mode.reset_automatic_quiet_mode_cycle(now=midnight, target=11, session_factory=factory)

    for expected in range(1, 11):
        result = quiet_mode.record_automatic_quiet_mode_generation(now=midnight, session_factory=factory)
        assert result == {"counted": True, "count": expected, "target": 11, "closed": False}

    result = quiet_mode.record_automatic_quiet_mode_generation(now=midnight, session_factory=factory)
    assert result == {"counted": True, "count": 11, "target": 11, "closed": True}
    assert _owner(factory).quiet_mode_enabled is True

    ignored = quiet_mode.record_automatic_quiet_mode_generation(now=midnight, session_factory=factory)
    assert ignored == {"counted": False, "reason": "not_accepting_generations"}
    assert _owner(factory).quiet_mode_auto_generation_count == 11


def test_midnight_delay_uses_moscow_time():
    now = datetime(2026, 10, 31, 20, 59, 30, tzinfo=timezone.utc)
    assert quiet_mode.seconds_until_next_moscow_midnight(now) == 30.0


def test_next_daily_target_range_is_ten_to_fourteen(monkeypatch):
    factory = _factory()
    midnight = datetime(2026, 10, 31, 21, 0, tzinfo=timezone.utc)
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=midnight, session_factory=factory)
    monkeypatch.setattr(quiet_mode.random, "randint", lambda minimum, maximum: maximum)

    result = quiet_mode.reset_automatic_quiet_mode_cycle(now=midnight, session_factory=factory)

    assert (quiet_mode.QUIET_MODE_GENERATION_MIN, quiet_mode.QUIET_MODE_GENERATION_MAX) == (10, 14)
    assert result["generation_target"] == 14


def test_automatic_quiet_mode_status_reports_current_count_and_target():
    factory = _factory()
    midnight = datetime(2026, 10, 31, 21, 0, tzinfo=timezone.utc)
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=midnight, session_factory=factory)
    quiet_mode.reset_automatic_quiet_mode_cycle(now=midnight, target=12, session_factory=factory)
    quiet_mode.record_automatic_quiet_mode_generation(now=midnight, session_factory=factory)

    status = quiet_mode.automatic_quiet_mode_status(now=midnight, session_factory=factory)

    assert status is not None
    assert status["automatic_enabled"] is True
    assert status["quiet_mode_enabled"] is False
    assert status["generation_count"] == 1
    assert status["generation_target"] == 12


def test_daily_limit_increases_at_november_15_moscow_midnight(monkeypatch):
    factory = _factory()
    before = datetime(2026, 11, 14, 20, 59, 59, tzinfo=timezone.utc)
    after = datetime(2026, 11, 14, 21, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(quiet_mode.random, "randint", lambda minimum, maximum: maximum)
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=before, session_factory=factory)
    quiet_mode.reset_automatic_quiet_mode_cycle(now=before, session_factory=factory)
    assert quiet_mode.automatic_quiet_mode_status(now=before, session_factory=factory)["generation_target"] == 14

    assert quiet_mode.ensure_automatic_quiet_mode_cycle(now=after, session_factory=factory)
    assert quiet_mode.automatic_quiet_mode_status(now=after, session_factory=factory)["generation_target"] == 18
    for count in range(1, 19):
        result = quiet_mode.record_automatic_quiet_mode_generation(now=after, session_factory=factory)
        assert result == {"counted": True, "count": count, "target": 18, "closed": count == 18}

    later = datetime(2026, 11, 16, 21, 0, tzinfo=timezone.utc)
    assert quiet_mode.automatic_quiet_mode_status(now=later, session_factory=factory)["generation_target"] == 18


def test_daily_minimum_increases_from_ten_to_fourteen_at_moscow_midnight(monkeypatch):
    factory = _factory()
    before = datetime(2026, 11, 14, 20, 59, 59, tzinfo=timezone.utc)
    after = datetime(2026, 11, 14, 21, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(quiet_mode.random, "randint", lambda minimum, maximum: minimum)
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=before, session_factory=factory)
    quiet_mode.reset_automatic_quiet_mode_cycle(now=before, session_factory=factory)
    assert quiet_mode.automatic_quiet_mode_status(now=before, session_factory=factory)["generation_target"] == 10
    assert quiet_mode.automatic_quiet_mode_status(now=after, session_factory=factory)["generation_target"] == 14


def test_adjust_daily_limit_keeps_usage_and_reopens_only_after_exhaustion():
    factory = _factory()
    now = datetime(2026, 12, 3, 10, tzinfo=timezone.utc)
    owner = SimpleNamespace(
        user_id=_owner(factory).id, role="admin",
        normalized_username=quiet_mode.QUIET_MODE_OWNER_USERNAME,
    )
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=now, session_factory=factory)
    quiet_mode.reset_automatic_quiet_mode_cycle(now=now, target=14, session_factory=factory)
    quiet_mode.record_automatic_quiet_mode_generation(now=now, session_factory=factory)

    adjust = quiet_mode.adjust_automatic_quiet_mode_target
    adjust(owner, -30, now=now, session_factory=factory)
    row = _owner(factory)
    assert (row.quiet_mode_auto_generation_count, row.quiet_mode_auto_generation_target) == (1, 1)
    assert row.quiet_mode_enabled is True

    adjust(owner, 5, now=now, session_factory=factory)
    row = _owner(factory)
    assert (row.quiet_mode_auto_generation_count, row.quiet_mode_auto_generation_target) == (1, 6)
    assert row.quiet_mode_enabled is False

    with factory() as db:
        db.get(BotUser, owner.user_id).quiet_mode_enabled = True
        db.commit()
    adjust(owner, 2, now=now, session_factory=factory)
    row = _owner(factory)
    assert row.quiet_mode_auto_generation_target == 8
    assert row.quiet_mode_enabled is True


def test_adjust_daily_limit_at_midnight_is_preserved_by_automatic_check(monkeypatch):
    factory = _factory()
    before = datetime(2026, 12, 2, 20, 59, tzinfo=timezone.utc)
    after = datetime(2026, 12, 2, 21, tzinfo=timezone.utc)
    owner = SimpleNamespace(
        user_id=_owner(factory).id, role="admin",
        normalized_username=quiet_mode.QUIET_MODE_OWNER_USERNAME,
    )
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=before, session_factory=factory)
    monkeypatch.setattr(quiet_mode.random, "randint", lambda minimum, maximum: minimum)
    quiet_mode.adjust_automatic_quiet_mode_target(owner, 3, now=after, session_factory=factory)
    assert not quiet_mode.ensure_automatic_quiet_mode_cycle(now=after, session_factory=factory)
    assert _owner(factory).quiet_mode_auto_generation_target == 17


def test_five_guest_generations_per_moscow_day():
    factory = _factory()
    before = datetime(2026, 12, 22, 20, 59, tzinfo=timezone.utc)
    midnight = datetime(2026, 12, 22, 21, tzinfo=timezone.utc)
    tomorrow = datetime(2026, 12, 23, 21, tzinfo=timezone.utc)
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=before, session_factory=factory)
    quiet_mode.reset_automatic_quiet_mode_cycle(now=before, target=15, session_factory=factory)
    for count in range(1, 6):
        result = quiet_mode.record_automatic_quiet_mode_generation(now=midnight, session_factory=factory)
        assert result == {"counted": True, "count": count, "target": 5, "closed": count == 5}
    assert not quiet_mode.record_automatic_quiet_mode_generation(now=midnight, session_factory=factory)["counted"]
    assert _owner(factory).quiet_mode_auto_generation_count == 5
    status = quiet_mode.automatic_quiet_mode_status(now=tomorrow, session_factory=factory)
    assert status["generation_target"] == 5
    assert status["generation_count"] == 0
    assert status["quiet_mode_enabled"] is False


def test_december_24_quota_stays_closed_until_new_year_in_moscow():
    factory = _factory()
    before = datetime(2026, 12, 23, 20, 59, 59, tzinfo=timezone.utc)
    start = datetime(2026, 12, 23, 21, tzinfo=timezone.utc)
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=before, session_factory=factory)
    assert quiet_mode.ensure_automatic_quiet_mode_cycle(now=start, session_factory=factory)
    for count in range(1, 6):
        result = quiet_mode.record_automatic_quiet_mode_generation(now=start, session_factory=factory)
        assert result == {"counted": True, "count": count, "target": 5, "closed": count == 5}

    for day in range(24, 31):
        midnight = datetime(2026, 12, day, 21, tzinfo=timezone.utc)
        assert not quiet_mode.ensure_automatic_quiet_mode_cycle(now=midnight, session_factory=factory)
        assert not quiet_mode.reset_automatic_quiet_mode_cycle(now=midnight, session_factory=factory)["changed"]
        assert not quiet_mode.record_automatic_quiet_mode_generation(now=midnight, session_factory=factory)["counted"]

    last_second = datetime(2026, 12, 31, 20, 59, 59, tzinfo=timezone.utc)
    status = quiet_mode.automatic_quiet_mode_status(now=last_second, session_factory=factory)
    assert status["quiet_mode_enabled"] is True
    assert status["generation_count"] == status["generation_target"] == 5

    new_year = datetime(2026, 12, 31, 21, tzinfo=timezone.utc)
    status = quiet_mode.automatic_quiet_mode_status(now=new_year, session_factory=factory)
    assert status["quiet_mode_enabled"] is False
    assert status["generation_count"] == 0
    assert status["generation_target"] == 1
    result = quiet_mode.record_automatic_quiet_mode_generation(now=new_year, session_factory=factory)
    assert result == {"counted": True, "count": 1, "target": 1, "closed": True}
    assert not quiet_mode.record_automatic_quiet_mode_generation(now=new_year, session_factory=factory)["counted"]
    next_day = datetime(2027, 1, 1, 21, tzinfo=timezone.utc)
    status = quiet_mode.automatic_quiet_mode_status(now=next_day, session_factory=factory)
    assert status["generation_count"] == 0
    assert status["generation_target"] == 1
    assert status["quiet_mode_enabled"] is False


def test_guest_limit_is_one_after_missed_new_year_reset_and_on_later_resets():
    factory = _factory()
    before = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=before, session_factory=factory)
    later = datetime(2027, 1, 4, 9, tzinfo=timezone.utc)
    result = quiet_mode.record_automatic_quiet_mode_generation(now=later, session_factory=factory)
    assert result == {"counted": True, "count": 1, "target": 1, "closed": True}
    midnight = datetime(2027, 1, 31, 21, tzinfo=timezone.utc)
    result = quiet_mode.reset_automatic_quiet_mode_cycle(now=midnight, session_factory=factory)
    assert result == {"changed": True, "cycle_date": "2027-02-01", "generation_target": 1}


def test_missed_midnight_keeps_remaining_december_24_quota():
    factory = _factory()
    start = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
    later = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
    quiet_mode.enable_automatic_quiet_mode_from_next_midnight(now=start, session_factory=factory)
    quiet_mode.reset_automatic_quiet_mode_cycle(now=start, session_factory=factory)
    for _ in range(4):
        quiet_mode.record_automatic_quiet_mode_generation(now=start, session_factory=factory)
    result = quiet_mode.record_automatic_quiet_mode_generation(now=later, session_factory=factory)
    assert result == {"counted": True, "count": 5, "target": 5, "closed": True}
