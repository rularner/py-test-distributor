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
