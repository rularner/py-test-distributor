"""Tests for the HistoryStore interface."""
from unittest import TestCase

from server.history_store import HistoryStore


class HistoryStoreInterfaceTests(TestCase):
    """HistoryStore is an interface; it should not be directly instantiable."""

    def test_history_store_cannot_be_instantiated_directly(self):
        """Instantiating the abstract base class should raise TypeError"""
        with self.assertRaises(TypeError):
            HistoryStore()  # pylint: disable=abstract-class-instantiated
