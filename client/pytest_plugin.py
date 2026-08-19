' PyTest plugin '
from random import randint

from pytest import Session, mark, Parser, Config, TestReport
from . import testing_client


def pytest_addoption(parser: Parser):
    ' Add configuration options. '
    group = parser.getgroup("terminal reporting", "reporting", after="general")
    group._addoption(  # pylint: disable=protected-access
        '--distributor_url', action="store", dest="distributor_url",
        help=(
            "Test distributor server URL"
        )
    )
    group._addoption(  # pylint: disable=protected-access
        '--distributor_run_id', action="store", dest="distributor_run_id",
        help=(
            "Shared run id. Runners started with the same --distributor_url and "
            "--distributor_run_id pull from the same test queue. Required to "
            "enable the distributor; without it, --distributor_url is ignored "
            "and pytest runs normally."
        )
    )


@mark.trylast
def pytest_configure(config: Config):
    ' Configure the plugin.'
    if (config.option.distributor_url and config.option.distributor_run_id
            and config.pluginmanager.hasplugin('testdistributor')):
        runner_id = str(randint(0, 2**31 - 1))
        test_distributor = TestDistributor(
            config.option.distributor_url, config.option.distributor_run_id, runner_id)
        config.pluginmanager.register(test_distributor, 'test_distributor')


class TestDistributor():
    ' Class to manage tests in pytest. '
    def __init__(self, base_url: str, run_id: str, runner_id: str):
        ' Initialize. '
        self.__current_test = None
        self.__phase_durations = {}
        self.__failure_reason = None
        self.__failed = False
        self.__base_url = base_url
        self.__run_id = run_id
        self.__runner_id = runner_id

    def pytest_runtestloop(self, session: Session) -> bool:
        ' Run tests in whatever order the distributor hands them out '
        test_run = testing_client.TestRun(self.__base_url,
                                          self.__run_id,
                                          [item.name for item in session.items],
                                          self.__runner_id)
        name_to_items = {item.name: item for item in session.items}

        for remote_test in test_run.test_run():
            self.__start_test(remote_test)
            item = name_to_items[remote_test.name]
            try:
                item.config.hook.pytest_runtest_protocol(item=item, nextitem=None)
            except BaseException as error:  # pylint: disable=broad-exception-caught
                # An aborted protocol (interrupt, internal error) still owes the
                # distributor a result, or every other runner waits on it forever.
                self.__record_failure(f'{type(error).__name__}: {error}')
                raise
            finally:
                self.__report_current_test()
            if session.shouldfail or session.shouldstop:
                break
        return True

    def pytest_runtest_logreport(self, report: TestReport):
        '''
        Accumulate the per-phase reports for the test currently handed out.

        pytest calls this once per phase (setup/call/teardown) with its final
        classification already applied, so skips (marker or in-body) and
        xfail/xpass land here as non-failures rather than raw exceptions.
        '''
        if self.__current_test is None:
            return
        self.__phase_durations[report.when] = report.duration
        if report.failed:
            self.__record_failure(str(report.longrepr))

    def __record_failure(self, reason: str) -> None:
        ' Mark the current test failed, keeping the reason from the first failing phase. '
        if self.__failed:
            return
        self.__failed = True
        self.__failure_reason = reason

    def __start_test(self, remote_test: testing_client.Test) -> None:
        ' Begin accumulating phase reports for a newly handed-out test. '
        self.__current_test = remote_test
        self.__phase_durations = {}
        self.__failure_reason = None
        self.__failed = False

    def __report_current_test(self) -> None:
        ' Post exactly one aggregated result for the test that just ran. '
        remote_test = self.__current_test
        self.__current_test = None
        if remote_test is None:
            return
        duration = self.__phase_durations.get('call')
        if duration is None:
            duration = sum(self.__phase_durations.values())
        if self.__failed:
            remote_test.fail(int(duration), reason=self.__failure_reason)
        else:
            remote_test.success(int(duration))
