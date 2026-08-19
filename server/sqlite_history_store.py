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
        '''
        Average duration of past successful attempts for the given test names.

        Averages every recorded name and filters in Python rather than binding
        one SQL parameter per name: SQLITE_MAX_VARIABLE_NUMBER is 999 on many
        builds, and distributing a 1000+ test suite is the normal case here.
        The table is retention-bounded, so the full scan stays cheap.
        '''
        if not test_names:
            return {}
        wanted = set(test_names)
        with self.__connection() as connection:
            rows = connection.execute(
                'SELECT test_name, AVG(duration) FROM test_results '
                "WHERE outcome = 'success' "
                'GROUP BY test_name'
            ).fetchall()
        return {name: average for name, average in rows if name in wanted}
