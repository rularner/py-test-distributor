'''
End-to-end tests that run the real client against a real, live server.

No mocks: these exist specifically to catch client/server contract
mismatches (wrong URLs, wrong payload encoding, wrong response shapes)
that per-component unit tests with mocked HTTP can miss.
'''
from client import testing_client
from server import testing_server


def test_client_runs_all_tests_and_reports_results(live_server):
    ' A client should receive every queued test exactly once and be able to report results '
    test_run = testing_client.TestRun(live_server, 'integration_run', ['a', 'b', 'c'], 'runner_1')

    seen = []
    for test in test_run.test_run():
        seen.append(test.name)
        if test.name == 'b':
            test.fail(duration=1, reason='expected failure')
        else:
            test.success(duration=1)

    assert {'a', 'b', 'c'} == set(seen)

    results = testing_server.run_dict['integration_run'].test_results
    assert {'a', 'b', 'c'} == set(results.keys())
    assert results['a'].success
    assert not results['b'].success
    assert results['c'].success


def test_reconnecting_to_same_run_shares_the_queue(live_server):
    ' A second client joining the same run should not re-create it or duplicate tests '
    first = testing_client.TestRun(live_server, 'shared_run', ['a', 'b'], 'runner_1')
    second = testing_client.TestRun(live_server, 'shared_run', ['a', 'b'], 'runner_2')

    first_test = next(iter(first.test_run()))
    first_test.success(duration=1)

    second_test = next(iter(second.test_run()))
    second_test.success(duration=1)

    assert first_test.name == 'a'
    assert second_test.name == 'b'


def test_failed_test_is_retried_on_a_different_runner(live_server, monkeypatch):
    '''
    Two real clients sharing a run: the first fails the only test, the second
    picks up the retry over real HTTP and succeeds it. This is the one path
    that exercises a real requests-based client against a real 'wait'/retry
    response rather than a mocked one.
    '''
    monkeypatch.setattr(testing_server, 'retry_mode', 'fail')

    first = testing_client.TestRun(live_server, 'cross_runner_run', ['a'], 'runner_1')
    second = testing_client.TestRun(live_server, 'cross_runner_run', ['a'], 'runner_2')

    first_test = next(iter(first.test_run()))
    assert first_test.name == 'a'
    first_test.fail(duration=1, reason='fails on runner_1')

    second_test = next(iter(second.test_run()))
    assert second_test.name == 'a'
    second_test.success(duration=2)

    result = testing_server.run_dict['cross_runner_run'].test_results['a']
    assert result.success is True
    assert result.intermittent is True

    # Both clients should now be told the run is over rather than waiting forever.
    assert next(iter(first.test_run()), None) is None
    assert next(iter(second.test_run()), None) is None
