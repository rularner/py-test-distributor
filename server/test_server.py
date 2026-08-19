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

    def test_retry_that_fails_again_is_finalized_as_failed_not_requeued_again(self):
        "a second failure on the retry attempt should finalize, not requeue a third time"
        with patch.object(testing_server, 'retry_mode', 'same'):
            client.post("/runs", json={'name': 'run_double_fail', 'tests': ['a']})
            client.get("/runs/run_double_fail/tests", params={'runner_id': 'r1'})
            client.post(
                "/runs/run_double_fail/tests/a",
                json={'duration': 1, 'success': False, 'runner_id': 'r1'},
            )

            response = client.get("/runs/run_double_fail/tests", params={'runner_id': 'r1'})
            assert response.json() == {'status': 'run', 'test': 'a'}

            client.post(
                "/runs/run_double_fail/tests/a",
                json={'duration': 2, 'success': False, 'runner_id': 'r1'},
            )

            response = client.get("/runs/run_double_fail/tests", params={'runner_id': 'r1'})

        assert response.json() == {'status': 'done', 'test': None}
        result = testing_server.run_dict['run_double_fail'].test_results['a']
        assert result.success is False
        assert result.intermittent is False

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
