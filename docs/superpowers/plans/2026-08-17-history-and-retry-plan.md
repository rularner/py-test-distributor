# History Tracking, Priority Scheduling, and Flaky-Test Retry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement both README "Future features": persist historical test durations to prioritize the longest tests first, and retry a failed test once on a different runner, logging a redeemed failure as intermittent.

**Architecture:** A pluggable `HistoryStore` interface (with a stdlib-`sqlite3` default implementation) records per-test duration/outcome history and feeds queue ordering. The server/client polling protocol becomes tri-state (`run`/`wait`/`done`) and runner-identity-aware so a failed test can be requeued and preferentially served to a different runner, with all of this optional and off by default via environment variables.

**Tech Stack:** Python 3.11+, FastAPI/Pydantic v2, stdlib `sqlite3`, pytest (incl. `pytester`), `unittest.mock`.

**Spec:** `docs/superpowers/specs/2026-08-17-history-and-retry-design.md`

## Global Constraints

- No new dependencies — `sqlite3` is stdlib; everything else uses what's already in `requirements.txt`.
- Config is env vars only, read server-side: `DISTRIBUTOR_DB_PATH`, `DISTRIBUTOR_DB_RETENTION_DAYS` (default `30`), `DISTRIBUTOR_RETRY_MODE` (`off`/`fail`/`same`, default `off`).
- Retention is days-only (no run-count mode). Retry is single-retry only (max 2 attempts total, no configurable count).
- Every optional feature must default to today's exact behavior when unconfigured (no `DISTRIBUTOR_DB_PATH` ⇒ no persistence/prioritization; `DISTRIBUTOR_RETRY_MODE=off` ⇒ single attempt, immediate finalize).
- Follow TDD throughout: write the failing test, watch it fail for the right reason, write minimal code, watch it pass.
- After each task, run `pylint <changed .py files>` and `flake8 <changed .py files>` (project already gates CI on both — see `.pylintrc`) and fix any findings before committing.
- The server/client protocol change (Tasks 4-5) will leave `client/`, `tests/test_integration.py` red between Task 4 and the end of Task 5 — this is called out explicitly in those tasks and resolved by the end of Task 5.

---

### Task 1: History store interface

**Files:**
- Create: `server/history_store.py`
- Test: `server/test_history_store.py`

**Interfaces:**
- Produces: `HistoryStore` (ABC) with abstract methods `record_result(self, test_name: str, duration: int, outcome: str) -> None` and `average_durations(self, test_names: list[str]) -> dict[str, float]`.

- [ ] **Step 1: Write the failing test**

```python
' Tests for the HistoryStore interface. '
from unittest import TestCase

from server.history_store import HistoryStore


class HistoryStoreInterfaceTests(TestCase):
    ' HistoryStore is an interface; it should not be directly instantiable. '

    def test_history_store_cannot_be_instantiated_directly(self):
        ' Instantiating the abstract base class should raise TypeError '
        with self.assertRaises(TypeError):
            HistoryStore()
```

Save as `server/test_history_store.py`.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest server/test_history_store.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'server.history_store'` (or ImportError).

- [ ] **Step 3: Write minimal implementation**

```python
' Interface for persisting historical test outcomes. '
from abc import ABC, abstractmethod


class HistoryStore(ABC):
    ' Interface a datastore must implement to back test-history tracking. '

    @abstractmethod
    def record_result(self, test_name: str, duration: int, outcome: str) -> None:
        ' Record one test attempt. outcome is "success", "failure", or "intermittent". '

    @abstractmethod
    def average_durations(self, test_names: list[str]) -> dict[str, float]:
        ' Average duration of past successful attempts, keyed by test name. '
```

Save as `server/history_store.py`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest server/test_history_store.py -v`
Expected: PASS

- [ ] **Step 5: Lint and commit**

Run: `pylint server/history_store.py server/test_history_store.py` and `flake8 server/history_store.py server/test_history_store.py` — fix any findings.

```bash
git add server/history_store.py server/test_history_store.py
git commit -m "Add HistoryStore interface for pluggable test-history persistence"
```

---

### Task 2: SQLite history store implementation

**Files:**
- Create: `server/sqlite_history_store.py`
- Test: `server/test_sqlite_history_store.py`

**Interfaces:**
- Consumes: `HistoryStore` from `server/history_store.py` (Task 1).
- Produces: `SqliteHistoryStore(db_path: str, retention_days: int = 30, now: Callable[[], datetime] = <utcnow>)`, a `HistoryStore` implementation.

- [ ] **Step 1: Write the failing tests**

```python
' Tests for SqliteHistoryStore. '
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from server.sqlite_history_store import SqliteHistoryStore


class SqliteHistoryStoreTests(TestCase):
    ' Behavior of the SQLite-backed history store. '

    def setUp(self):
        ' Use a fresh temp directory per test. '
        self._tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self._tmp_dir, ignore_errors=True)
        self.db_path = os.path.join(self._tmp_dir, 'history.sqlite')

    def test_average_durations_returns_average_of_successful_attempts(self):
        ' average_durations should average outcome="success" rows '
        store = SqliteHistoryStore(self.db_path)
        store.record_result('test_a', duration=10, outcome='success')
        store.record_result('test_a', duration=20, outcome='success')

        assert store.average_durations(['test_a']) == {'test_a': 15.0}

    def test_average_durations_ignores_failure_and_intermittent_rows(self):
        ' Non-success outcomes should not affect the average '
        store = SqliteHistoryStore(self.db_path)
        store.record_result('test_a', duration=999, outcome='failure')
        store.record_result('test_a', duration=999, outcome='intermittent')
        store.record_result('test_a', duration=10, outcome='success')

        assert store.average_durations(['test_a']) == {'test_a': 10.0}

    def test_average_durations_omits_names_with_no_history(self):
        ' A test name with no recorded rows should not appear in the result '
        store = SqliteHistoryStore(self.db_path)
        store.record_result('test_a', duration=10, outcome='success')

        assert store.average_durations(['test_a', 'test_never_run']) == {'test_a': 10.0}

    def test_record_result_prunes_rows_past_retention_window(self):
        ' Rows older than retention_days should be gone after the next write '
        clock = {'now': datetime(2026, 1, 1, tzinfo=timezone.utc)}
        store = SqliteHistoryStore(self.db_path, retention_days=7, now=lambda: clock['now'])

        store.record_result('test_a', duration=10, outcome='success')
        clock['now'] += timedelta(days=8)
        store.record_result('test_b', duration=20, outcome='success')

        assert store.average_durations(['test_a', 'test_b']) == {'test_b': 20.0}
```

Save as `server/test_sqlite_history_store.py`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/test_sqlite_history_store.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'server.sqlite_history_store'`.

- [ ] **Step 3: Write minimal implementation**

```python
' SQLite-backed implementation of HistoryStore. '
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator

from .history_store import HistoryStore

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS test_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    test_name TEXT NOT NULL,
    duration INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_test_results_test_name ON test_results(test_name);
CREATE INDEX IF NOT EXISTS idx_test_results_recorded_at ON test_results(recorded_at);
'''


def _utcnow() -> datetime:
    ' Default clock: the current UTC time. '
    return datetime.now(timezone.utc)


class SqliteHistoryStore(HistoryStore):
    ' Persists test history to a local SQLite file. '

    def __init__(self, db_path: str, retention_days: int = 30,
                 now: Callable[[], datetime] = _utcnow):
        ' Open (creating if needed) the SQLite file at db_path. '
        self.__db_path = db_path
        self.__retention_days = retention_days
        self.__now = now
        with self.__connection() as connection:
            connection.executescript(_SCHEMA)

    @contextmanager
    def __connection(self) -> Iterator[sqlite3.Connection]:
        ' Open a connection for one unit of work, committing and closing after. '
        connection = sqlite3.connect(self.__db_path)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def record_result(self, test_name: str, duration: int, outcome: str) -> None:
        ' Insert one attempt and prune anything past the retention window. '
        with self.__connection() as connection:
            connection.execute(
                'INSERT INTO test_results (test_name, duration, outcome, recorded_at) '
                'VALUES (?, ?, ?, ?)',
                (test_name, duration, outcome, self.__now().isoformat()),
            )
            cutoff = self.__now() - timedelta(days=self.__retention_days)
            connection.execute(
                'DELETE FROM test_results WHERE recorded_at < ?',
                (cutoff.isoformat(),),
            )

    def average_durations(self, test_names: list[str]) -> dict[str, float]:
        ' Average duration of past successful attempts for the given test names. '
        if not test_names:
            return {}
        placeholders = ','.join('?' * len(test_names))
        with self.__connection() as connection:
            rows = connection.execute(
                'SELECT test_name, AVG(duration) FROM test_results '
                f"WHERE outcome = 'success' AND test_name IN ({placeholders}) "
                'GROUP BY test_name',
                test_names,
            ).fetchall()
        return dict(rows)
```

Save as `server/sqlite_history_store.py`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/test_sqlite_history_store.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Lint and commit**

Run: `pylint server/sqlite_history_store.py server/test_sqlite_history_store.py` and `flake8 server/sqlite_history_store.py server/test_sqlite_history_store.py` — fix any findings.

```bash
git add server/sqlite_history_store.py server/test_sqlite_history_store.py
git commit -m "Add SQLite-backed HistoryStore implementation"
```

---

### Task 3: History store factory

**Files:**
- Modify: `server/history_store.py` (append factory function)
- Test: `server/test_history_store.py` (append test class)

**Interfaces:**
- Consumes: `SqliteHistoryStore` from `server/sqlite_history_store.py` (Task 2).
- Produces: `build_history_store_from_env() -> HistoryStore | None` — the single selection point for picking a backend.

- [ ] **Step 1: Write the failing tests**

Append to `server/test_history_store.py`:

```python
import os
import shutil
import tempfile
from unittest.mock import patch

from server.history_store import build_history_store_from_env
from server.sqlite_history_store import SqliteHistoryStore


class BuildHistoryStoreFromEnvTests(TestCase):
    ' Behavior of the env-var-driven store factory. '

    def setUp(self):
        self._tmp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self._tmp_dir, ignore_errors=True)
        self.db_path = os.path.join(self._tmp_dir, 'history.sqlite')

    @patch.dict(os.environ, {}, clear=True)
    def test_returns_none_when_db_path_unset(self):
        ' No DISTRIBUTOR_DB_PATH means history tracking stays disabled '
        assert build_history_store_from_env() is None

    def test_returns_sqlite_store_when_db_path_set(self):
        ' A configured DISTRIBUTOR_DB_PATH should build a SqliteHistoryStore '
        with patch.dict(os.environ, {'DISTRIBUTOR_DB_PATH': self.db_path}, clear=True):
            store = build_history_store_from_env()
        assert isinstance(store, SqliteHistoryStore)
```

(Add the `import os`, `shutil`, `tempfile`, and `unittest.mock.patch` imports to the top of `server/test_history_store.py` alongside the existing `from unittest import TestCase`.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/test_history_store.py -v`
Expected: FAIL with `ImportError: cannot import name 'build_history_store_from_env'`.

- [ ] **Step 3: Write minimal implementation**

Append to `server/history_store.py`:

```python
import os


def build_history_store_from_env() -> 'HistoryStore | None':
    ' Build the configured HistoryStore from env vars, or None if unset. '
    db_path = os.environ.get('DISTRIBUTOR_DB_PATH')
    if not db_path:
        return None
    from .sqlite_history_store import SqliteHistoryStore  # pylint: disable=import-outside-toplevel
    retention_days = int(os.environ.get('DISTRIBUTOR_DB_RETENTION_DAYS', '30'))
    return SqliteHistoryStore(db_path, retention_days=retention_days)
```

(Move the `import os` to the top of the file alongside the `abc` import. The local `sqlite_history_store` import stays inside the function to avoid a circular import between `history_store.py` and `sqlite_history_store.py` — `sqlite_history_store.py` imports `HistoryStore` from this module at its own top level.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/test_history_store.py -v`
Expected: PASS

- [ ] **Step 5: Lint and commit**

Run: `pylint server/history_store.py server/test_history_store.py` and `flake8 server/history_store.py server/test_history_store.py` — fix any findings (the local import will likely need the `# pylint: disable=import-outside-toplevel` shown above; add `,cyclic-import` to the same disable comment if pylint flags that too).

```bash
git add server/history_store.py server/test_history_store.py
git commit -m "Add env-var-driven factory for selecting a HistoryStore backend"
```

---

### Task 4: Server protocol foundation (tri-state polling, runner ids)

**Files:**
- Modify: `server/testing_server.py` (full rewrite of models and the three endpoints)
- Modify: `server/test_server.py` (update existing tests to the new contract, add new ones)

**Interfaces:**
- Consumes: `build_history_store_from_env` from `server/history_store.py` (Task 3); `HistoryStore` from `server/history_store.py` (Task 1, for the test fake).
- Produces: `NextTestResponse(status: Literal['run','wait','done'], test: str | None)`, `TestResultSubmission(duration: int, success: bool, runner_id: str)`, `TestResult(duration: int, success: bool, intermittent: bool = False)`, `QueuedTest(name: str, excluded_runner_id: str | None = None)`, `TestAttempt(runner_id: str, duration: int, success: bool)`. `GET /runs/{run_id}/tests` now requires a `runner_id` query param and returns the tri-state body instead of a bare test name or `null`. `POST /runs/{run_id}/tests/{test_id}` now requires `runner_id` in its JSON body. Module-level `history_store` (built once at import). This task implements only the single-attempt (`retry_mode` not yet referenced) path — every result finalizes immediately, matching today's behavior, just wrapped in the new shapes.

This task will leave `client/test_client.py`, `tests/test_integration.py`, and `tests/test_pytest_plugin.py` failing — they're fixed in Task 5. Only `server/test_server.py` needs to pass at the end of this task.

- [ ] **Step 1: Write the failing tests**

Replace the body of `server/test_server.py` with:

```python
"""
Server that keeps track of which tests to run next.
"""

from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from . import testing_server
from .history_store import HistoryStore

client = TestClient(testing_server.app)


class FakeHistoryStore(HistoryStore):
    ' In-memory HistoryStore for tests: records calls, returns preset averages. '

    def __init__(self, averages: dict[str, float] | None = None):
        self.averages = averages or {}
        self.recorded = []

    def record_result(self, test_name, duration, outcome):
        self.recorded.append((test_name, duration, outcome))

    def average_durations(self, test_names):
        return {name: value for name, value in self.averages.items() if name in test_names}


class UnitTests(TestCase):
    "Initial unit tests"

    def test_base_server(self):
        "See if server works with easy requests"
        response = client.post(
            "/runs",
            json={
                'name': 'run_1',
                'tests': ['test_a']
            },
        )
        assert response.status_code == 200

        response = client.get(
            "/runs/run_1/tests",
            params={'runner_id': 'runner_1'},
        )
        assert response.status_code == 200
        assert response.json() == {'status': 'run', 'test': 'test_a'}

        response = client.post(
            "/runs/run_1/tests/test_a",
            json={
                "duration": 200,
                "success": True,
                "runner_id": "runner_1",
            },
        )
        assert response.status_code == 200

        response = client.get(
            "/runs/run_1/tests",
            params={'runner_id': 'runner_1'},
        )
        assert response.json() == {'status': 'done', 'test': None}

    def test_reposting_same_run_is_a_noop(self):
        "Posting the same run name with the same tests twice should not error"
        payload = {'name': 'run_repost', 'tests': ['test_a', 'test_b']}
        first = client.post("/runs", json=payload)
        assert first.status_code == 200

        second = client.post("/runs", json=payload)
        assert second.status_code == 200

    def test_reposting_same_run_with_different_tests_conflicts(self):
        "Posting the same run name with a different test list should 400"
        client.post("/runs", json={'name': 'run_conflict', 'tests': ['test_a']})

        response = client.post("/runs", json={'name': 'run_conflict', 'tests': ['test_b']})
        assert response.status_code == 400

    def test_next_test_waits_when_queue_empty_but_run_incomplete(self):
        "Polling with nothing left queued, but not all tests finalized, should wait"
        client.post("/runs", json={'name': 'run_wait', 'tests': ['a', 'b']})
        client.get("/runs/run_wait/tests", params={'runner_id': 'r1'})
        client.get("/runs/run_wait/tests", params={'runner_id': 'r1'})

        response = client.get("/runs/run_wait/tests", params={'runner_id': 'r1'})
        assert response.json() == {'status': 'wait', 'test': None}

    def test_retry_mode_off_finalizes_on_first_failure(self):
        "With retries disabled (the default), a failed test is not requeued"
        client.post("/runs", json={'name': 'run_off', 'tests': ['a']})
        client.get("/runs/run_off/tests", params={'runner_id': 'r1'})

        client.post(
            "/runs/run_off/tests/a",
            json={'duration': 5, 'success': False, 'runner_id': 'r1'},
        )

        response = client.get("/runs/run_off/tests", params={'runner_id': 'r1'})
        assert response.json() == {'status': 'done', 'test': None}
        result = testing_server.run_dict['run_off'].test_results['a']
        assert result.success is False
        assert result.intermittent is False

    def test_finalized_result_is_recorded_to_history_store_when_configured(self):
        "A configured history store should receive a record for each finalized test"
        store = FakeHistoryStore()
        with patch.object(testing_server, 'history_store', store):
            client.post("/runs", json={'name': 'run_history', 'tests': ['a']})
            client.get("/runs/run_history/tests", params={'runner_id': 'r1'})
            client.post(
                "/runs/run_history/tests/a",
                json={'duration': 42, 'success': True, 'runner_id': 'r1'},
            )

        assert store.recorded == [('a', 42, 'success')]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/test_server.py -v`
Expected: FAIL — `test_base_server` fails first, since `next_test` doesn't yet accept `runner_id` or return the tri-state shape (existing implementation still returns a bare string/`None`, and `TestResult` doesn't accept `runner_id`). Other new tests fail similarly.

- [ ] **Step 3: Write minimal implementation**

Replace `server/testing_server.py` with:

```python
'''
This class creates a Python server that accepts tests being posted
'''
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import uvicorn

from .history_store import build_history_store_from_env

app = FastAPI()

history_store = build_history_store_from_env()


class TestRunExternal(BaseModel):
    ' Information we accept from clients about test runs '
    name: str
    tests: list[str]


class TestResultSubmission(BaseModel):
    ' What a runner posts back about a test it just ran '
    duration: int
    success: bool
    runner_id: str


class TestResult(BaseModel):
    ' A finalized result for one test '
    duration: int
    success: bool
    intermittent: bool = False


class QueuedTest(BaseModel):
    ' An entry waiting to be handed out. excluded_runner_id is set only on a retry. '
    name: str
    excluded_runner_id: str | None = None


class TestAttempt(BaseModel):
    ' One reported attempt at running a test '
    runner_id: str
    duration: int
    success: bool


class TestRunInternal(BaseModel):
    ' Internal information about test runs '
    name: str
    initial_tests: list[str]
    test_queue: list[QueuedTest]
    test_results: dict[str, TestResult]
    attempts: dict[str, list[TestAttempt]] = {}


class NextTestResponse(BaseModel):
    ' Response to a poll for the next test to run '
    status: Literal['run', 'wait', 'done']
    test: str | None = None


class Test(BaseModel):
    ' What we keep about individual tests '
    name: str


run_dict = {}
running_dict = {}
previous_test_runs = {}


def _run_complete(run: TestRunInternal) -> bool:
    ' A run is complete once every initial test has a finalized result. '
    return set(run.test_results) == set(run.initial_tests)


def _finalize(run: TestRunInternal, test_name: str, intermittent: bool) -> None:
    ' Record the final result for a test and log its attempt history. '
    attempts = run.attempts[test_name]
    last = attempts[-1]
    run.test_results[test_name] = TestResult(
        duration=last.duration, success=last.success, intermittent=intermittent)
    if history_store is None:
        return
    for attempt in attempts[:-1]:
        history_store.record_result(
            test_name, attempt.duration, 'intermittent' if last.success else 'failure')
    history_store.record_result(
        test_name, last.duration, 'success' if last.success else 'failure')


@app.post("/runs")
async def create_run(test_run: TestRunExternal):
    " Set up a new test run "
    if test_run.name in run_dict:
        if run_dict[test_run.name].initial_tests != test_run.tests:
            return JSONResponse(
                status_code=400,
                content={
                    "Error": "Test list do not match previous post"
                },
            )
    else:
        run_dict[test_run.name] = TestRunInternal(
            name=test_run.name,
            initial_tests=test_run.tests,
            test_queue=[QueuedTest(name=name) for name in test_run.tests],
            test_results={}
        )


@app.get("/runs/{run_id}/tests")
async def next_test(run_id: str, runner_id: str) -> NextTestResponse:
    " Return the next test for this runner, or tell it to wait or stop "
    run = run_dict[run_id]
    if _run_complete(run):
        return NextTestResponse(status='done')

    eligible_index = next(
        (i for i, queued in enumerate(run.test_queue)
         if queued.excluded_runner_id != runner_id),
        None,
    )
    if eligible_index is not None:
        queued = run.test_queue.pop(eligible_index)
        return NextTestResponse(status='run', test=queued.name)

    return NextTestResponse(status='wait')


@app.post("/runs/{run_id}/tests/{test_id}")
async def test_response(run_id: str, test_id: str, submission: TestResultSubmission):
    " Notify about the current test result "
    run = run_dict[run_id]
    attempts = run.attempts.setdefault(test_id, [])
    attempts.append(TestAttempt(
        runner_id=submission.runner_id, duration=submission.duration, success=submission.success))

    if submission.success:
        _finalize(run, test_id, intermittent=len(attempts) > 1)
        return

    _finalize(run, test_id, intermittent=False)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/test_server.py -v`
Expected: PASS (7 tests)

- [ ] **Step 5: Lint and commit**

Run: `pylint server/testing_server.py server/test_server.py` and `flake8 server/testing_server.py server/test_server.py` — fix any findings.

```bash
git add server/testing_server.py server/test_server.py
git commit -m "Rework server protocol to tri-state, runner-aware polling"
```

Note for the next task: `client/`, `tests/test_integration.py`, and `tests/test_pytest_plugin.py` are expected to fail right now — Task 5 fixes them.

---

### Task 5: Client and plugin protocol catch-up

**Files:**
- Modify: `client/testing_client.py`
- Modify: `client/pytest_plugin.py`
- Modify: `client/test_client.py`
- Modify: `tests/test_integration.py`

**Interfaces:**
- Consumes: the server contract from Task 4 (`GET .../tests?runner_id=...` → `{status, test}`; `POST .../tests/{id}` body needs `runner_id`).
- Produces: `TestRun(base_url, run_id, tests, runner_id)` (now 4 required args); `TestDistributor(base_url, run_id, runner_id)` (now 3 required args).

- [ ] **Step 1: Write the failing tests**

Replace `client/test_client.py` with:

```python
' Tests for testing client '
from unittest import TestCase
from unittest.mock import patch

import responses

from . import testing_client


class UnitTests(TestCase):
    ' Simple tests for test client'
    def setUp(self):
        ' Setup for all tests '
        responses.add(responses.POST, 'http://localhost:8080/runs')

        for next_test in ['a', 'b', 'c']:
            responses.add(responses.GET,
                          'http://localhost:8080/runs/run_1/tests',
                          json={'status': 'run', 'test': next_test},
                          )
        responses.add(responses.GET,
                      'http://localhost:8080/runs/run_1/tests',
                      json={'status': 'done', 'test': None},
                      )

    @responses.activate
    def test_client_iterates_through_tests(self):
        ' Test client iteration '
        test_run = testing_client.TestRun(
            'http://localhost:8080/',
            'run_1',
            ['a', 'b', 'c'],
            'runner_1',
        )
        self.assertEqual(['a', 'b', 'c'],
                         [test.name for test in list(test_run.test_run())]
                         )

    @responses.activate
    def test_client_reports_failures(self):
        ' Test client failure reporting '
        responses.add(responses.POST, 'http://localhost:8080/runs/run_1/tests/a')
        test_run = testing_client.TestRun('http://localhost:8080/', 'run_1', ['a'], 'runner_1')
        [test1, _, _] = list(test_run.test_run())
        assert test1.name == 'a'
        test1.fail(duration=5, reason='boom')

    @responses.activate
    def test_client_reports_success(self):
        ' Test client success reporting '
        responses.add(responses.POST, 'http://localhost:8080/runs/run_1/tests/a')

        test_run = testing_client.TestRun(
            'http://localhost:8080/', 'run_1', ['a', 'b', 'c'], 'runner_1')
        [test1, _, _] = list(test_run.test_run())
        assert test1.name == 'a'
        test1.success(duration=5)

    @responses.activate
    def test_client_polls_again_after_wait_status(self):
        ' A "wait" response should cause the client to poll again rather than stop '
        responses.add(responses.GET,
                      'http://localhost:8080/runs/run_wait/tests',
                      json={'status': 'wait', 'test': None},
                      )
        responses.add(responses.GET,
                      'http://localhost:8080/runs/run_wait/tests',
                      json={'status': 'run', 'test': 'a'},
                      )
        responses.add(responses.GET,
                      'http://localhost:8080/runs/run_wait/tests',
                      json={'status': 'done', 'test': None},
                      )

        with patch('client.testing_client.time.sleep', return_value=None) as mock_sleep:
            test_run = testing_client.TestRun(
                'http://localhost:8080/', 'run_wait', ['a'], 'runner_1')
            seen = [test.name for test in list(test_run.test_run())]

        assert seen == ['a']
        mock_sleep.assert_called_once()
```

Replace `tests/test_integration.py` with:

```python
'''
End-to-end tests that run the real client against a real, live server.

No mocks: these exist specifically to catch client/server contract
mismatches (wrong URLs, wrong payload encoding, wrong response shapes)
that per-component unit tests with mocked HTTP can miss.
'''
from client import testing_client
from server import testing_server


def test_client_runs_all_tests_and_reports_results(live_server):
    ' A client should receive every queued test exactly once and be able to report results '
    test_run = testing_client.TestRun(live_server, 'integration_run', ['a', 'b', 'c'], 'runner_1')

    seen = []
    for test in test_run.test_run():
        seen.append(test.name)
        if test.name == 'b':
            test.fail(duration=1, reason='expected failure')
        else:
            test.success(duration=1)

    assert {'a', 'b', 'c'} == set(seen)

    results = testing_server.run_dict['integration_run'].test_results
    assert {'a', 'b', 'c'} == set(results.keys())
    assert results['a'].success
    assert not results['b'].success
    assert results['c'].success


def test_reconnecting_to_same_run_shares_the_queue(live_server):
    ' A second client joining the same run should not re-create it or duplicate tests '
    first = testing_client.TestRun(live_server, 'shared_run', ['a', 'b'], 'runner_1')
    second = testing_client.TestRun(live_server, 'shared_run', ['a', 'b'], 'runner_2')

    first_test = next(iter(first.test_run()))
    first_test.success(duration=1)

    second_test = next(iter(second.test_run()))
    second_test.success(duration=1)

    assert first_test.name == 'a'
    assert second_test.name == 'b'
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest client/test_client.py tests/test_integration.py -v`
Expected: FAIL — `TestRun()` calls are missing the new required `runner_id` argument (`TypeError`), and the mocked JSON shapes don't match what the current client expects.

- [ ] **Step 3: Write minimal implementation**

Replace `client/testing_client.py` with:

```python
'''
This is the base client class for the Distributed Test Runner.
It manages the list of tests, reporting on their result, and getting the next test.

Classes:
    Test
    TestRun
'''
import time
from typing import List
import requests

_POLL_INTERVAL_SECONDS = 0.1


class Test:
    ' Class for an individual test '
    def __init__(self, name: str, test_run: 'TestRun'):
        ' Set up a test '
        self.name = name
        self.test_run = test_run

    def success(self, duration: int) -> None:
        ' Indicate a test succeeded'
        response = requests.post(
            self.test_run.url + "/tests/" + self.name,
            json={
                'success': True,
                'duration': duration,
                'runner_id': self.test_run.runner_id,
            },
            timeout=5,
        )
        response.raise_for_status()

    def fail(self, duration: int, reason: str = None) -> None:
        ' Indicate a test failed '
        response = requests.post(
            self.test_run.url + "/tests/" + self.name,
            json={
                'success': False,
                'duration': duration,
                'reason': reason,
                'runner_id': self.test_run.runner_id,
            },
            timeout=5,
        )
        response.raise_for_status()


class TestRun:
    ' Class for a test run '
    def __init__(self,
                 base_url: str,
                 run_id: str,
                 tests: List[str],
                 runner_id: str):
        ' Initialize a new test run '
        self.base_url = base_url.rstrip('/')
        self.id = run_id
        self.runner_id = runner_id
        response = requests.post(
            self.base_url + "/runs",
            json={'name': run_id,
                  'tests': tests},
            timeout=5,
        )
        response.raise_for_status()

    @property
    def url(self) -> str:
        ' Get the URL to use '
        return self.base_url + "/runs/" + self.id

    def test_run(self) -> list[Test]:
        ' Return a list of tests to run '
        test_run_base = self

        class TestList(list):
            ' Fake list to return tests'
            def __iter__(self):
                ' Fake init '
                return self

            def __next__(self) -> Test:
                ' Get the next test to run, waiting out any "wait" responses '
                while True:
                    response = requests.get(
                        test_run_base.url + "/tests",
                        params={'runner_id': test_run_base.runner_id},
                        timeout=5,
                    )
                    response.raise_for_status()
                    body = response.json()
                    if body['status'] == 'done':
                        raise StopIteration
                    if body['status'] == 'run':
                        return Test(body['test'], test_run_base)
                    time.sleep(_POLL_INTERVAL_SECONDS)
        return TestList()
```

Modify `client/pytest_plugin.py`:

```python
' PyTest plugin '
from random import randint

from pytest import Session, mark, CallInfo, Parser, Config
from . import testing_client


def pytest_addoption(parser: Parser):
    ' Add configuration options. '
    group = parser.getgroup("terminal reporting", "reporting", after="general")
    group._addoption(  # pylint: disable=protected-access
        '--distributor_url', action="store", dest="distributor_url",
        help=(
            "Test distributor server URL"
        )
    )
    group._addoption(  # pylint: disable=protected-access
        '--distributor_run_id', action="store", dest="distributor_run_id",
        help=(
            "Shared run id. Runners started with the same --distributor_url and "
            "--distributor_run_id pull from the same test queue. Required to "
            "enable the distributor; without it, --distributor_url is ignored "
            "and pytest runs normally."
        )
    )


@mark.trylast
def pytest_configure(config: Config):
    ' Configure the plugin.'
    if (config.option.distributor_url and config.option.distributor_run_id
            and config.pluginmanager.hasplugin('testdistributor')):
        runner_id = str(randint(0, 2**31 - 1))
        test_distributor = TestDistributor(
            config.option.distributor_url, config.option.distributor_run_id, runner_id)
        config.pluginmanager.register(test_distributor, 'test_distributor')


class TestDistributor():
    ' Class to manage tests in pytest. '
    def __init__(self, base_url: str, run_id: str, runner_id: str):
        ' Initialize. '
        self.__current_test = None
        self.__base_url = base_url
        self.__run_id = run_id
        self.__runner_id = runner_id

    def pytest_runtestloop(self, session: Session) -> bool:
        ' Run tests in whatever order the distributor hands them out '
        test_run = testing_client.TestRun(self.__base_url,
                                          self.__run_id,
                                          [item.name for item in session.items],
                                          self.__runner_id)
        name_to_items = {item.name: item for item in session.items}

        for remote_test in test_run.test_run():
            self.__current_test = remote_test
            item = name_to_items[remote_test.name]
            item.config.hook.pytest_runtest_protocol(item=item, nextitem=None)
            if session.shouldfail or session.shouldstop:
                break
        return True

    def pytest_runtest_makereport(self, call: CallInfo[None]):
        ' Report the result of the test that just ran back to the distributor '
        if call.when != 'call' or self.__current_test is None:
            return
        if call.excinfo is None:
            self.__current_test.success(int(call.duration))
        else:
            self.__current_test.fail(int(call.duration), reason=str(call.excinfo.value))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest client server tests -v`
Expected: PASS — full suite green again (client, server, tests/test_integration.py, and tests/test_pytest_plugin.py all pass, since the plugin now sends a valid runner_id against the Task 4 server contract).

- [ ] **Step 5: Lint and commit**

Run: `pylint client/testing_client.py client/pytest_plugin.py client/test_client.py tests/test_integration.py` and the equivalent `flake8` — fix any findings.

```bash
git add client/testing_client.py client/pytest_plugin.py client/test_client.py tests/test_integration.py
git commit -m "Update client and plugin for the tri-state, runner-aware protocol"
```

---

### Task 6: Priority scheduling

**Files:**
- Modify: `server/testing_server.py` (`create_run`, new `_ordered_queue` helper)
- Modify: `server/test_server.py` (add one test)

**Interfaces:**
- Consumes: `history_store.average_durations` (Task 1/3); `QueuedTest` (Task 4); `FakeHistoryStore` test helper (Task 4).
- Produces: `_ordered_queue(tests: list[str]) -> list[QueuedTest]`, used by `create_run`.

- [ ] **Step 1: Write the failing test**

Append to the `UnitTests` class in `server/test_server.py`:

```python
    def test_create_run_orders_queue_by_longest_known_duration_first(self):
        "When a history store is configured, longer tests should be served first"
        fake_store = FakeHistoryStore({'slow': 100.0, 'fast': 1.0})
        with patch.object(testing_server, 'history_store', fake_store):
            client.post(
                "/runs",
                json={'name': 'run_priority', 'tests': ['fast', 'slow', 'unknown']},
            )

            order = []
            for _ in range(3):
                response = client.get(
                    "/runs/run_priority/tests", params={'runner_id': 'r1'})
                order.append(response.json()['test'])

        assert order == ['unknown', 'slow', 'fast']
```

(`FakeHistoryStore` already exists in this file from Task 4; a name with no entry in `averages` is correctly omitted by its `average_durations`, matching `HistoryStore`'s contract.)

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest server/test_server.py -v -k test_create_run_orders_queue_by_longest_known_duration_first`
Expected: FAIL — `order` comes back as `['fast', 'slow', 'unknown']` (today's plain insertion order), not `['unknown', 'slow', 'fast']`.

- [ ] **Step 3: Write minimal implementation**

In `server/testing_server.py`, add the helper (near the top, after the model definitions and `run_dict`/`running_dict`/`previous_test_runs` globals):

```python
def _ordered_queue(tests: list[str]) -> list[QueuedTest]:
    ' Order tests longest-average-duration first; unknown duration counts as longest. '
    if history_store is None:
        ordering = tests
    else:
        durations = history_store.average_durations(tests)
        ordering = sorted(tests, key=lambda name: durations.get(name, float('inf')), reverse=True)
    return [QueuedTest(name=name) for name in ordering]
```

Change `create_run`'s `test_queue=[QueuedTest(name=name) for name in test_run.tests]` line to:

```python
            test_queue=_ordered_queue(test_run.tests),
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/test_server.py -v`
Expected: PASS (all tests, including the new one)

- [ ] **Step 5: Lint and commit**

Run: `pylint server/testing_server.py server/test_server.py` and `flake8 server/testing_server.py server/test_server.py` — fix any findings.

```bash
git add server/testing_server.py server/test_server.py
git commit -m "Order new run queues by longest known test duration first"
```

---

### Task 7: Retry modes

**Files:**
- Modify: `server/testing_server.py` (`next_test`, `test_response`)
- Modify: `server/test_server.py` (add tests)

**Interfaces:**
- Consumes: `_finalize`, `QueuedTest.excluded_runner_id`, `TestAttempt` (Task 4); `FakeHistoryStore` (Task 4).
- Produces: module-level `retry_mode` (`os.environ.get('DISTRIBUTOR_RETRY_MODE', 'off')`), read by `next_test` and `test_response`.

- [ ] **Step 1: Write the failing tests**

Append to the `UnitTests` class in `server/test_server.py`:

```python
    def test_retry_mode_fail_finalizes_self_excluded_retry_as_failed(self):
        "fail mode should give up rather than wait forever for another runner"
        with patch.object(testing_server, 'retry_mode', 'fail'):
            client.post("/runs", json={'name': 'run_fail', 'tests': ['a']})
            client.get("/runs/run_fail/tests", params={'runner_id': 'r1'})
            client.post(
                "/runs/run_fail/tests/a",
                json={'duration': 1, 'success': False, 'runner_id': 'r1'},
            )

            response = client.get("/runs/run_fail/tests", params={'runner_id': 'r1'})

        assert response.json() == {'status': 'done', 'test': None}
        result = testing_server.run_dict['run_fail'].test_results['a']
        assert result.success is False
        assert result.intermittent is False

    def test_retry_mode_same_hands_retry_back_to_the_same_runner(self):
        "same mode should retry on the same runner rather than finalize as failed"
        with patch.object(testing_server, 'retry_mode', 'same'):
            client.post("/runs", json={'name': 'run_same', 'tests': ['a']})
            client.get("/runs/run_same/tests", params={'runner_id': 'r1'})
            client.post(
                "/runs/run_same/tests/a",
                json={'duration': 1, 'success': False, 'runner_id': 'r1'},
            )

            response = client.get("/runs/run_same/tests", params={'runner_id': 'r1'})
            assert response.json() == {'status': 'run', 'test': 'a'}

            client.post(
                "/runs/run_same/tests/a",
                json={'duration': 2, 'success': True, 'runner_id': 'r1'},
            )

        result = testing_server.run_dict['run_same'].test_results['a']
        assert result.success is True
        assert result.intermittent is True

    def test_different_runner_can_claim_a_retried_test(self):
        "A retry should be offered to a different runner before any fail/same fallback"
        with patch.object(testing_server, 'retry_mode', 'fail'):
            client.post("/runs", json={'name': 'run_retry', 'tests': ['a']})
            client.get("/runs/run_retry/tests", params={'runner_id': 'r1'})
            client.post(
                "/runs/run_retry/tests/a",
                json={'duration': 1, 'success': False, 'runner_id': 'r1'},
            )

            response = client.get("/runs/run_retry/tests", params={'runner_id': 'r2'})
            assert response.json() == {'status': 'run', 'test': 'a'}

            client.post(
                "/runs/run_retry/tests/a",
                json={'duration': 2, 'success': True, 'runner_id': 'r2'},
            )

        result = testing_server.run_dict['run_retry'].test_results['a']
        assert result.success is True
        assert result.intermittent is True

    def test_intermittent_history_records_first_failure_as_intermittent(self):
        "history should record the redeemed first attempt as intermittent, not failure"
        store = FakeHistoryStore()
        with patch.object(testing_server, 'history_store', store), \
                patch.object(testing_server, 'retry_mode', 'same'):
            client.post("/runs", json={'name': 'run_hist_retry', 'tests': ['a']})
            client.get("/runs/run_hist_retry/tests", params={'runner_id': 'r1'})
            client.post(
                "/runs/run_hist_retry/tests/a",
                json={'duration': 1, 'success': False, 'runner_id': 'r1'},
            )
            client.get("/runs/run_hist_retry/tests", params={'runner_id': 'r1'})
            client.post(
                "/runs/run_hist_retry/tests/a",
                json={'duration': 2, 'success': True, 'runner_id': 'r1'},
            )

        assert store.recorded == [('a', 1, 'intermittent'), ('a', 2, 'success')]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest server/test_server.py -v`
Expected: FAIL on the four new tests — `test_response` currently finalizes every failure immediately (no requeue), and `next_test` has no self-excluded fallback, so a failed test never comes back to any runner.

- [ ] **Step 3: Write minimal implementation**

In `server/testing_server.py`, add near the top (with the other imports):

```python
import os
```

Add near `history_store = build_history_store_from_env()`:

```python
retry_mode = os.environ.get('DISTRIBUTOR_RETRY_MODE', 'off')
```

In `next_test`, insert the self-excluded fallback between the eligible-scan block and the final `return NextTestResponse(status='wait')`:

```python
    if run.test_queue:
        if retry_mode == 'same':
            queued = run.test_queue.pop(0)
            return NextTestResponse(status='run', test=queued.name)
        for queued in run.test_queue:
            _finalize(run, queued.name, intermittent=False)
        run.test_queue.clear()
        if _run_complete(run):
            return NextTestResponse(status='done')

    return NextTestResponse(status='wait')
```

In `test_response`, replace the final two lines (`_finalize(run, test_id, intermittent=False)` for the failure case) with:

```python
    if retry_mode == 'off' or len(attempts) >= 2:
        _finalize(run, test_id, intermittent=False)
        return

    run.test_queue.append(QueuedTest(name=test_id, excluded_runner_id=submission.runner_id))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest server/test_server.py -v`
Expected: PASS (all tests)

- [ ] **Step 5: Lint and commit**

Run: `pylint server/testing_server.py server/test_server.py` and `flake8 server/testing_server.py server/test_server.py` — fix any findings.

```bash
git add server/testing_server.py server/test_server.py
git commit -m "Add fail/same retry modes for re-running a failed test on another runner"
```

---

### Task 8: End-to-end flaky-retry regression test

**Files:**
- Modify: `tests/test_pytest_plugin.py`

**Interfaces:**
- Consumes: the full retry pipeline from Tasks 4-7, exercised through the real pytest plugin and a real (in-process, threaded) server via the existing `live_server` fixture (`tests/conftest.py`).

- [ ] **Step 1: Write the failing test**

Append to `tests/test_pytest_plugin.py`:

```python
FLAKY_TEST = '''
import os

MARKER = {marker!r}


def test_flaky():
    if not os.path.exists(MARKER):
        open(MARKER, 'w').close()
        assert False, 'fails on first attempt only'
    assert True
'''


def test_flaky_test_is_retried_and_passes_with_retry_mode_same(
        pytester, live_server, tmp_path, monkeypatch):
    ' A test that fails once and passes on retry should finalize as passed and intermittent '
    monkeypatch.setattr(testing_server, 'retry_mode', 'same')
    marker = tmp_path / 'attempted'
    pytester.makepyfile(FLAKY_TEST.format(marker=str(marker)))

    result = pytester.runpytest_subprocess(
        '--distributor_url', live_server,
        '--distributor_run_id', 'flaky_run',
    )

    result.assert_outcomes(passed=1, failed=1)

    run = testing_server.run_dict['flaky_run']
    assert run.test_results['test_flaky'].success is True
    assert run.test_results['test_flaky'].intermittent is True
```

(`testing_server` is already imported at the top of this file. `monkeypatch` and `tmp_path` are built-in pytest fixtures — no new imports needed.)

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_pytest_plugin.py -v -k test_flaky_test_is_retried_and_passes_with_retry_mode_same`
Expected: FAIL — with `retry_mode` still `'off'` by default, the first failure finalizes immediately; `run.test_results['test_flaky'].success` is `False`, not `True`.

Note: this step should already pass once run against the code from Tasks 4-7 with `retry_mode` correctly monkeypatched — if it fails for a *different* reason (e.g. an import error, or the marker file logic), fix that first before treating this as confirming a real gap. The monkeypatch line itself is what's "new" here; the retry mechanics were already implemented and tested in Task 7.

- [ ] **Step 3: Confirm implementation (no server/client changes expected)**

No production code changes should be needed for this task — it is a regression test proving Tasks 4-7 work together through the real plugin. If the test fails for a reason other than a missing monkeypatch, stop and re-examine the relevant task (do not patch around it here).

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_pytest_plugin.py -v`
Expected: PASS (all tests in the file)

Then run the full suite to confirm no regressions: `pytest client server tests -v`
Expected: PASS

- [ ] **Step 5: Lint and commit**

Run: `pylint tests/test_pytest_plugin.py` and `flake8 tests/test_pytest_plugin.py` — fix any findings.

```bash
git add tests/test_pytest_plugin.py
git commit -m "Add end-to-end regression test for flaky-test retry via the real plugin"
```

---

### Task 9: Documentation

**Files:**
- Modify: `README.md`
- Modify: `README.rst`

**Interfaces:**
- None (docs only).

- [ ] **Step 1: Update `README.md`**

Replace the "Future features" section (the two bullets about a backend database and re-running failed tests) with a description of the now-implemented behavior. Add this content after the existing "Running the tests" section, replacing "Future features":

```markdown
## Optional: test history, priority scheduling, and flaky-test retry

These are off by default; the server behaves exactly as described above
until you set the relevant environment variable(s).

- `DISTRIBUTOR_DB_PATH=/path/to/history.sqlite` — records each test's
  duration and outcome to a local SQLite file (retained for
  `DISTRIBUTOR_DB_RETENTION_DAYS`, default `30`). Once set, new runs are
  queued with the longest-average-duration tests served first (a test with
  no history yet is treated as the longest, since its runtime is unknown),
  so multiple runners tend to finish around the same time. The storage
  backend is pluggable — see `server/history_store.py`.
- `DISTRIBUTOR_RETRY_MODE=same` or `DISTRIBUTOR_RETRY_MODE=fail` — retries a
  failed test once. The server offers the retry to a different runner
  first if one is available; `same` falls back to giving it to the same
  runner rather than waiting forever, while `fail` finalizes it as failed
  instead of waiting. A test that fails once and then passes on retry is
  recorded as passed, with `intermittent=True` on its result (and in
  history, if `DISTRIBUTOR_DB_PATH` is set). Note: pytest's own terminal
  summary still shows the original failed attempt too, since pytest itself
  isn't aware of the retry — the distributor's own `test_results` (or the
  history store) is the authoritative pass/fail record when retries are
  enabled.
```

- [ ] **Step 2: Update `README.rst`**

Append a short paragraph after the existing bullet list in `README.rst`:

```rst
Optional history tracking, priority scheduling, and flaky-test retry are
available via ``DISTRIBUTOR_DB_PATH``, ``DISTRIBUTOR_DB_RETENTION_DAYS``,
and ``DISTRIBUTOR_RETRY_MODE`` server environment variables — see
``README.md`` for details. All are off by default.
```

- [ ] **Step 3: Verify**

Run the full suite one more time to confirm nothing was broken by the docs-only change: `pytest client server tests -q`
Expected: PASS

- [ ] **Step 4: Commit**

```bash
git add README.md README.rst
git commit -m "Document history tracking, priority scheduling, and retry config"
```
