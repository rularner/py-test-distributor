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

    # pylint: disable-next=unsupported-binary-operation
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
