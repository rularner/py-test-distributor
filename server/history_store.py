"""Interface for persisting historical test outcomes."""
import os
from abc import ABC, abstractmethod


class HistoryStore(ABC):
    ' Interface a datastore must implement to back test-history tracking. '

    @abstractmethod
    def record_result(self, test_name: str, duration: int, outcome: str) -> None:
        ' Record one test attempt. outcome is "success", "failure", or "intermittent". '

    @abstractmethod
    def average_durations(self, test_names: list[str]) -> dict[str, float]:
        ' Average duration of past successful attempts, keyed by test name. '


def build_history_store_from_env() -> 'HistoryStore | None':
    ' Build the configured HistoryStore from env vars, or None if unset. '
    db_path = os.environ.get('DISTRIBUTOR_DB_PATH')
    if not db_path:
        return None
    # pylint: disable=import-outside-toplevel,cyclic-import
    from .sqlite_history_store import SqliteHistoryStore
    retention_days = int(os.environ.get('DISTRIBUTOR_DB_RETENTION_DAYS', '30'))
    return SqliteHistoryStore(db_path, retention_days=retention_days)
