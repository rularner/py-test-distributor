"""Interface for persisting historical test outcomes."""
from abc import ABC, abstractmethod


class HistoryStore(ABC):
    """Interface a datastore must implement to back test-history tracking."""

    @abstractmethod
    def record_result(self, test_name: str, duration: int, outcome: str) -> None:
        """Record one test attempt. outcome is "success", "failure", or "intermittent"."""

    @abstractmethod
    def average_durations(self, test_names: list[str]) -> dict[str, float]:
        """Average duration of past successful attempts, keyed by test name."""
