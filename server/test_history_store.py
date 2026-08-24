"""Tests for the HistoryStore interface."""
import os
import shutil
import tempfile
from unittest import TestCase
from unittest.mock import patch

from server.history_store import HistoryStore, build_history_store_from_env
from server.sqlite_history_store import SqliteHistoryStore


class HistoryStoreInterfaceTests(TestCase):
    """HistoryStore is an interface; it should not be directly instantiable."""

    def test_history_store_cannot_be_instantiated_directly(self):
        """Instantiating the abstract base class should raise TypeError"""
        with self.assertRaises(TypeError):
            HistoryStore()  # pylint: disable=abstract-class-instantiated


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
