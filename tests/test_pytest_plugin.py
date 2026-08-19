'''
End-to-end test for client/pytest_plugin.py: runs a real pytest subprocess
with --distributor_url pointed at a live server, and checks that tests were
actually routed through the distributor and their results reported back.
'''
from server import testing_server

SAMPLE_TESTS = '''
def test_one():
    assert True


def test_two():
    assert False
'''


def test_distributor_plugin_runs_tests_and_reports_results(pytester, live_server):
    ' --distributor_url plus --distributor_run_id should route tests through the real server '
    pytester.makepyfile(SAMPLE_TESTS)

    result = pytester.runpytest_subprocess(
        '--distributor_url', live_server,
        '--distributor_run_id', 'run_a',
    )

    result.assert_outcomes(passed=1, failed=1)

    run = testing_server.run_dict['run_a']
    assert run.test_results['test_one'].success is True
    assert run.test_results['test_two'].success is False


def test_distributor_run_id_option_names_the_shared_run(pytester, live_server):
    ' --distributor_run_id should be used as the run name '
    pytester.makepyfile(SAMPLE_TESTS)

    pytester.runpytest_subprocess(
        '--distributor_url', live_server,
        '--distributor_run_id', 'shared_run',
    )

    assert list(testing_server.run_dict.keys()) == ['shared_run']


def test_distributor_plugin_skips_server_without_run_id(pytester, live_server):
    ' Without --distributor_run_id, pytest should run normally and never contact the server '
    pytester.makepyfile(SAMPLE_TESTS)

    result = pytester.runpytest_subprocess('--distributor_url', live_server)

    result.assert_outcomes(passed=1, failed=1)
    assert not testing_server.run_dict


SKIP_AND_PASS_TESTS = '''
import pytest


def test_passing():
    assert True


@pytest.mark.skip(reason='deliberately skipped')
def test_skipped():
    raise AssertionError('should never run')
'''


def test_skipped_test_reports_a_result_and_does_not_hang_the_run(pytester, live_server):
    '''
    A @pytest.mark.skip test never reaches the call phase, but the plugin must
    still post exactly one result for it or the run never reaches "done" and
    every runner polls "wait" forever.
    '''
    pytester.makepyfile(SKIP_AND_PASS_TESTS)

    result = pytester.runpytest_subprocess(
        '--distributor_url', live_server,
        '--distributor_run_id', 'skip_run',
        timeout=20,
    )

    result.assert_outcomes(passed=1, skipped=1)

    run = testing_server.run_dict['skip_run']
    assert set(run.test_results) == {'test_passing', 'test_skipped'}
    assert run.test_results['test_passing'].success is True
    assert run.test_results['test_skipped'].success is True


OUTCOME_VARIETY_TESTS = '''
import pytest


def test_inline_skip():
    pytest.skip('skipped from inside the test body')


@pytest.mark.xfail(reason='known broken')
def test_xfailing():
    assert False


@pytest.mark.xfail(reason='fixed but still marked')
def test_xpassing():
    assert True


def test_real_failure():
    assert False
'''


def test_skips_and_xfails_are_not_reported_as_failures(pytester, live_server):
    ' Only genuine failures should be posted as failures; skips/xfails/xpasses are successes '
    pytester.makepyfile(OUTCOME_VARIETY_TESTS)

    result = pytester.runpytest_subprocess(
        '--distributor_url', live_server,
        '--distributor_run_id', 'outcome_run',
        timeout=20,
    )

    result.assert_outcomes(skipped=1, xfailed=1, xpassed=1, failed=1)

    results = testing_server.run_dict['outcome_run'].test_results
    assert set(results) == {
        'test_inline_skip', 'test_xfailing', 'test_xpassing', 'test_real_failure'}
    assert results['test_inline_skip'].success is True
    assert results['test_xfailing'].success is True
    assert results['test_xpassing'].success is True
    assert results['test_real_failure'].success is False


FIXTURE_ERROR_TESTS = '''
import pytest


@pytest.fixture
def broken_setup():
    raise RuntimeError('setup blew up')


@pytest.fixture
def broken_teardown():
    yield
    raise RuntimeError('teardown blew up')


def test_setup_error(broken_setup):
    assert True


def test_teardown_error(broken_teardown):
    assert True
'''


def test_setup_and_teardown_errors_are_reported_as_failures(pytester, live_server):
    ' Failures outside the call phase must still produce exactly one failed result each '
    pytester.makepyfile(FIXTURE_ERROR_TESTS)

    result = pytester.runpytest_subprocess(
        '--distributor_url', live_server,
        '--distributor_run_id', 'fixture_run',
        timeout=20,
    )

    result.assert_outcomes(passed=1, errors=2)

    results = testing_server.run_dict['fixture_run'].test_results
    assert set(results) == {'test_setup_error', 'test_teardown_error'}
    assert results['test_setup_error'].success is False
    assert results['test_teardown_error'].success is False


FLAKY_TEST = '''
import os

MARKER = {marker!r}


def test_flaky():
    if not os.path.exists(MARKER):
        open(MARKER, 'w').close()
        assert False, 'fails on first attempt only'
    assert True
'''


def test_flaky_test_is_retried_and_passes_with_retry_mode_same(
        pytester, live_server, tmp_path, monkeypatch):
    ' A test that fails once and passes on retry should finalize as passed and intermittent '
    monkeypatch.setattr(testing_server, 'retry_mode', 'same')
    marker = tmp_path / 'attempted'
    pytester.makepyfile(FLAKY_TEST.format(marker=str(marker)))

    result = pytester.runpytest_subprocess(
        '--distributor_url', live_server,
        '--distributor_run_id', 'flaky_run',
    )

    result.assert_outcomes(passed=1, failed=1)

    run = testing_server.run_dict['flaky_run']
    assert run.test_results['test_flaky'].success is True
    assert run.test_results['test_flaky'].intermittent is True
