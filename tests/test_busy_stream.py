"""libsql answers "Stream already in use" when another request is mid-statement on the same stream. The statement did not run,
so every query, script and commit on the connection wrapper asks again a moment later instead of failing the request."""
import pytest
from types import SimpleNamespace

from harness import load_backend


class FlakyConn:
    def __init__(self, busy_times, message="Hrana: `stream error: Stream already in use`"):
        self.busy, self.message, self.calls = busy_times, message, []

    def _go(self, name):
        self.calls.append(name)
        if self.busy:
            self.busy -= 1
            raise ValueError(self.message)
        return f"{name} ok"

    def execute(self, sql, params=()): return self._go("execute")
    def executescript(self, sql): return self._go("executescript")
    def commit(self): return self._go("commit")
    def close(self): self.calls.append("close")


def wrapper(mod, busy_times, message=None):
    mod.time = SimpleNamespace(sleep=lambda s: None, time=mod.time.time)
    inner = FlakyConn(busy_times, **({"message": message} if message else {}))
    return mod._DBConnWrapper(inner), inner


@pytest.mark.parametrize("call", [lambda c: c.execute("SELECT 1"), lambda c: c.executescript("x"), lambda c: c.commit()])
def test_a_busy_stream_is_retried_for_queries_scripts_and_commits(call):
    mod = load_backend("new")
    conn, inner = wrapper(mod, 3)
    assert call(conn).endswith("ok")
    assert len(inner.calls) == 4


def test_a_stream_that_stays_busy_eventually_raises():
    mod = load_backend("new")
    conn, inner = wrapper(mod, 100)
    with pytest.raises(ValueError):
        conn.execute("SELECT 1")
    assert len(inner.calls) == mod._DBConnWrapper.BUSY_TRIES


def test_other_errors_are_not_retried_and_stream_not_found_is_left_to_the_caller():
    mod = load_backend("new")
    for message in ("no such table: users", "Hrana: `api error: stream not found: abc`"):
        conn, inner = wrapper(mod, 5, message)
        with pytest.raises(ValueError):
            conn.execute("SELECT 1")
        assert len(inner.calls) == 1
