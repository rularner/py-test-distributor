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
