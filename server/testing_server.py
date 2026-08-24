'''
This class creates a Python server that accepts tests being posted
'''
import logging
import os
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import uvicorn

from .history_store import build_history_store_from_env

app = FastAPI()

logger = logging.getLogger(__name__)

VALID_RETRY_MODES = ('off', 'fail', 'same')


def _validate_retry_mode(value: str) -> str:
    ' Return value if it names a supported retry mode, otherwise raise ValueError. '
    if value not in VALID_RETRY_MODES:
        raise ValueError(
            "DISTRIBUTOR_RETRY_MODE must be one of "
            f"{', '.join(repr(mode) for mode in VALID_RETRY_MODES)} (got {value!r})")
    return value


history_store = build_history_store_from_env()
retry_mode = _validate_retry_mode(os.environ.get('DISTRIBUTOR_RETRY_MODE', 'off'))


class TestRunExternal(BaseModel):
    ' Information we accept from clients about test runs '
    name: str
    tests: list[str]


class TestResultSubmission(BaseModel):
    ' What a runner posts back about a test it just ran '
    duration: int
    success: bool
    runner_id: str


class TestResult(BaseModel):
    ' A finalized result for one test '
    duration: int
    success: bool
    intermittent: bool = False


class QueuedTest(BaseModel):
    ' An entry waiting to be handed out. excluded_runner_id is set only on a retry. '
    name: str
    # pylint: disable-next=unsupported-binary-operation
    excluded_runner_id: str | None = None


class TestAttempt(BaseModel):
    ' One reported attempt at running a test '
    runner_id: str
    duration: int
    success: bool


class TestRunInternal(BaseModel):
    ' Internal information about test runs '
    name: str
    initial_tests: list[str]
    test_queue: list[QueuedTest]
    test_results: dict[str, TestResult]
    attempts: dict[str, list[TestAttempt]] = {}


class NextTestResponse(BaseModel):
    ' Response to a poll for the next test to run '
    status: Literal['run', 'wait', 'done']
    # pylint: disable-next=unsupported-binary-operation
    test: str | None = None


class Test(BaseModel):
    ' What we keep about individual tests '
    name: str


run_dict = {}
running_dict = {}
previous_test_runs = {}


def _ordered_queue(tests: list[str]) -> list[QueuedTest]:
    '''
    Order tests longest-average-duration first; unknown duration counts as longest.

    History is a best-effort optimization, so a degraded store falls back to
    plain insertion order rather than failing the run.
    '''
    ordering = tests
    if history_store is not None:
        try:
            durations = history_store.average_durations(tests)
            ordering = sorted(
                tests, key=lambda name: durations.get(name, float('inf')), reverse=True)
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                'History store lookup failed; falling back to insertion order', exc_info=True)
            ordering = tests
    return [QueuedTest(name=name) for name in ordering]


def _run_complete(run: TestRunInternal) -> bool:
    ' A run is complete once every initial test has a finalized result. '
    return set(run.test_results) == set(run.initial_tests)


def _finalize(run: TestRunInternal, test_name: str, intermittent: bool) -> None:
    ' Record the final result for a test and log its attempt history. '
    attempts = run.attempts[test_name]
    last = attempts[-1]
    run.test_results[test_name] = TestResult(
        duration=last.duration, success=last.success, intermittent=intermittent)
    if history_store is None:
        return
    try:
        for attempt in attempts[:-1]:
            history_store.record_result(
                test_name, attempt.duration, 'intermittent' if last.success else 'failure')
        history_store.record_result(
            test_name, last.duration, 'success' if last.success else 'failure')
    except Exception:  # pylint: disable=broad-except
        logger.warning(
            'History store write failed for %s; result recorded without history',
            test_name, exc_info=True)


@app.post("/runs")
async def create_run(test_run: TestRunExternal):
    " Set up a new test run "
    if test_run.name in run_dict:
        if run_dict[test_run.name].initial_tests != test_run.tests:
            return JSONResponse(
                status_code=400,
                content={
                    "Error": "Test list do not match previous post"
                },
            )
    else:
        run_dict[test_run.name] = TestRunInternal(
            name=test_run.name,
            initial_tests=test_run.tests,
            test_queue=_ordered_queue(test_run.tests),
            test_results={}
        )


@app.get("/runs/{run_id}/tests")
async def next_test(run_id: str, runner_id: str) -> NextTestResponse:
    " Return the next test for this runner, or tell it to wait or stop "
    run = run_dict[run_id]
    if _run_complete(run):
        return NextTestResponse(status='done')

    eligible_index = next(
        (i for i, queued in enumerate(run.test_queue)
         if queued.excluded_runner_id != runner_id),
        None,
    )
    if eligible_index is not None:
        queued = run.test_queue.pop(eligible_index)
        return NextTestResponse(status='run', test=queued.name)

    if run.test_queue:
        if retry_mode == 'same':
            queued = run.test_queue.pop(0)
            return NextTestResponse(status='run', test=queued.name)
        for queued in run.test_queue:
            _finalize(run, queued.name, intermittent=False)
        run.test_queue.clear()
        if _run_complete(run):
            return NextTestResponse(status='done')

    return NextTestResponse(status='wait')


@app.post("/runs/{run_id}/tests/{test_id}")
async def test_response(run_id: str, test_id: str, submission: TestResultSubmission):
    " Notify about the current test result "
    run = run_dict[run_id]
    attempts = run.attempts.setdefault(test_id, [])
    attempts.append(TestAttempt(
        runner_id=submission.runner_id, duration=submission.duration, success=submission.success))

    if submission.success:
        _finalize(run, test_id, intermittent=len(attempts) > 1)
        return

    if retry_mode == 'off' or len(attempts) >= 2:
        _finalize(run, test_id, intermittent=False)
        return

    run.test_queue.append(QueuedTest(name=test_id, excluded_runner_id=submission.runner_id))

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
