import sqlite3
import threading

import pytest

from jaew_lite import credits
from jaew_lite.db import connect
from jaew_lite.jobs import create_draft
from jaew_lite.pricing import DEMO_TRIAL_GRANT


def _job(conn, shop="s"):
    return create_draft(conn, shop, "uploads/x.jpg").id


def _types(conn, job_id):
    return [r["entry_type"] for r in credits.ledger_for(conn, job_id=job_id)]


def test_trial_grant_is_once_per_shop(conn):
    assert credits.ensure_trial(conn, "s") is True
    assert credits.ensure_trial(conn, "s") is False
    assert credits.balance(conn, "s") == credits.Balance(available=DEMO_TRIAL_GRANT, held=0)


def test_grant_requires_reason_and_positive_amount(conn):
    with pytest.raises(ValueError):
        credits.grant(conn, "s", 5, key="k1", reason="  ", actor="admin")
    with pytest.raises(ValueError):
        credits.grant(conn, "s", 0, key="k2", reason="r", actor="admin")
    assert credits.grant(conn, "s", 5, key="k3", reason="demo top-up", actor="admin")
    assert not credits.grant(conn, "s", 5, key="k3", reason="demo top-up", actor="admin")  # same key
    assert credits.balance(conn, "s").available == 5


def test_reserve_then_capture(conn):
    credits.grant(conn, "s", 10, key="g", reason="r", actor="t")
    job = _job(conn)
    assert credits.reserve(conn, "s", job, 3)
    assert credits.balance(conn, "s") == credits.Balance(available=7, held=3)
    assert credits.consume(conn, "s", job)
    assert credits.balance(conn, "s") == credits.Balance(available=7, held=0)
    # Capturing again, or releasing after capture, does nothing.
    assert not credits.consume(conn, "s", job)
    assert not credits.release(conn, "s", job, "late failure")
    assert _types(conn, job) == ["RESERVE", "CONSUME"]


def test_reserve_then_refund(conn):
    credits.grant(conn, "s", 10, key="g", reason="r", actor="t")
    job = _job(conn)
    credits.reserve(conn, "s", job, 2)
    assert credits.release(conn, "s", job, "AI edit failed")
    assert credits.balance(conn, "s") == credits.Balance(available=10, held=0)
    assert not credits.release(conn, "s", job, "again")
    assert not credits.consume(conn, "s", job)
    assert _types(conn, job) == ["RESERVE", "RELEASE"]


def test_double_confirm_reserves_once(conn):
    credits.grant(conn, "s", 10, key="g", reason="r", actor="t")
    job = _job(conn)
    assert credits.reserve(conn, "s", job, 3) is True
    assert credits.reserve(conn, "s", job, 3) is False
    assert credits.balance(conn, "s").available == 7
    assert _types(conn, job) == ["RESERVE"]


def test_insufficient_credits(conn):
    credits.grant(conn, "s", 2, key="g", reason="r", actor="t")
    job = _job(conn)
    with pytest.raises(credits.InsufficientCredits) as exc:
        credits.reserve(conn, "s", job, 3)
    assert (exc.value.available, exc.value.needed) == (2, 3)
    assert _types(conn, job) == []


def test_concurrent_reserves_cannot_overspend(conn, settings):
    """Two confirms racing on different connections: only what the balance covers succeeds."""
    credits.grant(conn, "s", 3, key="g", reason="r", actor="t")
    jobs = [_job(conn), _job(conn)]
    results: list[str] = []
    barrier = threading.Barrier(2)

    def worker(job_id: int) -> None:
        c = connect(settings.database_path)
        try:
            barrier.wait()
            credits.reserve(c, "s", job_id, 3)
            results.append("ok")
        except credits.InsufficientCredits:
            results.append("insufficient")
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(j,)) for j in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["insufficient", "ok"]
    assert credits.balance(conn, "s") == credits.Balance(available=0, held=3)


def test_ledger_is_append_only(conn):
    credits.grant(conn, "s", 5, key="g", reason="r", actor="t")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE credit_ledger SET amount = 500")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM credit_ledger")
