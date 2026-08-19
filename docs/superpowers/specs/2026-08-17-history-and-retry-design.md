# Historical test tracking, priority scheduling, and flaky-test retry

Status: approved for planning
Date: 2026-08-17

## Purpose

Implement both items from the README's "Future features" section:

1. Track test durations in a backend database and use them to prioritize
   handing out the longest-running tests first, so runners tend to finish at
   the same time.
2. Re-run a failed test a second time on a different runner; if it passes,
   log the original attempt as intermittent and treat the test as passed.

Both features are **optional** and off by default, controlled by server
environment variables. With none of them set, the server behaves exactly as
it does today.

## Non-goals

- No configurable retry count beyond one retry (two attempts total).
- No run-count-based retention for history (days only).
- No UI or reporting surface for history data beyond what's needed to drive
  prioritization.
- No timeout-based "give up waiting for another runner" behavior beyond the
  `fail` retry mode described below — there is no background scheduler in
  this project, and none is being added.

## 1. History store

### Interface (`server/history_store.py`)

A `HistoryStore` abstract base class, the single "selection point" for
picking a backend:

```python
class HistoryStore(ABC):
    @abstractmethod
    def record_result(self, test_name: str, duration: int, outcome: str) -> None:
        ' outcome is one of "success", "failure", "intermittent" '

    @abstractmethod
    def average_durations(self, test_names: list[str]) -> dict[str, float]:
        ' Average duration of past *successful* attempts, keyed by test name.
          Names with no recorded successful attempts are omitted. '
```

`build_history_store_from_env() -> HistoryStore | None` reads:
- `DISTRIBUTOR_DB_PATH` — if unset, returns `None` (no persistence, current
  behavior).
- `DISTRIBUTOR_DB_RETENTION_DAYS` — default `30`.

To add a different backend, implement `HistoryStore` and change this one
factory function to construct it.

### Implementation (`server/sqlite_history_store.py`)

`SqliteHistoryStore(db_path, retention_days, now=datetime.utcnow)` — stdlib
`sqlite3`, one connection per call (matches the project's existing
lightweight/synchronous style; no connection pooling).

Schema:

```sql
CREATE TABLE IF NOT EXISTS test_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    test_name TEXT NOT NULL,
    duration INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_test_results_test_name ON test_results(test_name);
CREATE INDEX IF NOT EXISTS idx_test_results_recorded_at ON test_results(recorded_at);
```

`record_result` inserts a row and deletes rows with `recorded_at` older than
`retention_days` (computed from the injected `now`, for testability).

`average_durations` runs `SELECT test_name, AVG(duration) FROM test_results
WHERE outcome = 'success' AND test_name IN (...) GROUP BY test_name`.

## 2. Prioritization

In `create_run` (`POST /runs`), when a run is first created (not on a
matching repost), build the initial queue ordered so tests are served
**longest-average-duration first**, with tests that have no history data
treated as highest priority (`float('inf')`) — unknown risk is treated as
worst case:

```python
def _ordered_queue(tests: list[str]) -> list[QueuedTest]:
    if history_store is None:
        ordering = tests
    else:
        durations = history_store.average_durations(tests)
        ordering = sorted(tests, key=lambda t: durations.get(t, float('inf')), reverse=True)
    return [QueuedTest(name=t) for t in ordering]
```

`test_queue` becomes a list of `QueuedTest` (see below) ordered so index 0
is served next (`pop(0)`), replacing the current `list[str]` + `.pop()`
(which pops the end, in submission order — arbitrary today).

## 3. Retry protocol

### Runner identity

The client gains a **runner id**: a random id generated once per pytest
process (`client/pytest_plugin.py`, at `pytest_configure` time), distinct
from the shared `--distributor_run_id`. It identifies "this specific runner
instance" and is sent on every poll and every result report.

### Data model (`server/testing_server.py`)

```python
class QueuedTest(BaseModel):
    name: str
    excluded_runner_id: str | None = None   # set only on a requeued retry

class TestAttempt(BaseModel):
    runner_id: str
    duration: int
    success: bool

class TestResultSubmission(BaseModel):
    ' What a runner posts back '
    duration: int
    success: bool
    runner_id: str

class TestResult(BaseModel):
    ' What a run's finalized results contain '
    duration: int
    success: bool
    intermittent: bool = False

class TestRunInternal(BaseModel):
    name: str
    initial_tests: list[str]
    test_queue: list[QueuedTest]
    test_results: dict[str, TestResult]
    attempts: dict[str, list[TestAttempt]] = {}

class NextTestResponse(BaseModel):
    status: Literal['run', 'wait', 'done']
    test: str | None = None
```

### `GET /runs/{run_id}/tests?runner_id=...`

Tri-state response instead of test-name-or-null:

1. If every initial test has a finalized result: `{"status": "done"}`.
2. Scan `test_queue` in order for the first entry whose
   `excluded_runner_id` is not this runner's id (or is `None`). If found,
   pop and return it: `{"status": "run", "test": "..."}`.
3. Otherwise, if the queue is non-empty (everything left is excluded for
   this runner):
   - `DISTRIBUTOR_RETRY_MODE=same`: pop the first entry and hand it back to
     this runner anyway.
   - `DISTRIBUTOR_RETRY_MODE=fail`: finalize every remaining queued entry as
     a failure immediately (using its last recorded attempt), clear the
     queue, then re-check for `done`; otherwise `wait`.
4. Otherwise (queue empty, run not done): `{"status": "wait"}` — the client
   sleeps briefly and polls again. This is why polling can't stop early:
   another runner's retry may still be pending.

This is why a tri-state response is required at all: with multiple
runners, a runner whose local queue view is empty must keep polling,
because a pending retry might specifically be waiting for *it*.

### `POST /runs/{run_id}/tests/{test_id}` (body: `TestResultSubmission`)

```
attempts = run.attempts.setdefault(test_id, [])
attempts.append(TestAttempt(runner_id, duration, success))

if success:
    finalize(test_id, success=True,
             intermittent=any(not a.success for a in attempts[:-1]))
    return

if retry_mode == 'off' or len(attempts) >= 2:
    finalize(test_id, success=False, intermittent=False)
    return

# first failure, retries enabled — requeue, excluded from this runner
run.test_queue.append(QueuedTest(name=test_id, excluded_runner_id=runner_id))
```

`finalize(test_id, success, intermittent)`:
- Writes `run.test_results[test_id] = TestResult(duration, success, intermittent)`.
- If a history store is configured, records every attempt for this test:
  the last attempt as `'success'`/`'failure'` per its own outcome; any
  earlier failed attempt is recorded as `'intermittent'` if the final
  outcome was a success, otherwise `'failure'`.

`DISTRIBUTOR_RETRY_MODE` (server env var): `off` (default) | `fail` |
`same`.

## 4. Client changes

`client/testing_client.py`:
- `TestRun` takes a `runner_id` and includes it as a query param on every
  `GET .../tests` call and in the JSON body of every `POST .../tests/{id}`
  call (`TestResultSubmission` shape).
- The `TestList.__next__` poll loop interprets the tri-state response:
  `done` → `StopIteration`; `wait` → sleep (small constant, injectable for
  tests) and retry; `run` → return the `Test`.

`client/pytest_plugin.py`:
- Generates a `runner_id` (`randint`, same approach previously used for the
  now-removed random run id) once in `pytest_configure`, alongside the
  existing `run_id` from `--distributor_run_id`. Passed through to
  `TestDistributor` → `TestRun`.

## 5. Testing plan (TDD, one behavior at a time)

- `server/sqlite_history_store` tests: record + query, retention pruning
  with an injected clock, `average_durations` ignoring non-success rows.
- `server/history_store` tests: factory returns `None` with no env var, a
  configured store otherwise.
- `server/testing_server` tests (extending `server/test_server.py`):
  regression test for `retry_mode=off` (today's single-attempt behavior);
  `fail` mode finalizing a self-excluded retry as failed; `same` mode
  handing a retry back to the same runner; a different runner claiming an
  excluded retry and the result coming back `intermittent=True`; `wait`
  when the queue is empty but the run isn't done; `done` once all tests are
  finalized; prioritization ordering via a monkeypatched history store.
- `client/test_client.py`: update existing fixtures to the new response
  shape; add a test for the `wait` → `run` poll loop (monkeypatched sleep).
- `tests/test_integration.py`: two real `TestRun` clients with distinct
  runner ids sharing a run, one failing and the other succeeding on retry.
- `tests/test_pytest_plugin.py`: end-to-end test with a test body that
  fails on its first execution and passes on its second, using a temp
  marker file to track invocation count across the two real pytest
  subprocesses (sharing `--distributor_run_id`, with
  `DISTRIBUTOR_RETRY_MODE=same` on the live test server).

## Open risk

The scheduling logic in `GET /runs/{run_id}/tests` (steps 1-4 above) is the
highest-complexity, highest-bug-risk part of this design. It should be
implemented and tested in small, independent steps (one `retry_mode`
branch at a time) rather than as one large change.
