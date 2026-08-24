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
