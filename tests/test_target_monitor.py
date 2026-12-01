"""Target monitor retry and terminal failure tests."""

from types import SimpleNamespace

import pytest

from modules.utils.target_monitor import TargetMonitor, TargetUnavailableError


class NoWait:
    def wait(self, delay):
        return False


def test_recovers_after_failed_probe():
    target = SimpleNamespace(target_id="one")
    calls = []

    def validate(targets):
        calls.append(targets)
        return [SimpleNamespace(target_id="one", status="fail" if len(calls) == 1 else "pass")]

    monitor = TargetMonitor([target], validate=validate)
    monitor.stopped = NoWait()
    monitor.check()
    assert len(calls) == 2
    monitor.checkpoint()


def test_terminal_failure_and_gate():
    failures = []
    result = SimpleNamespace(target_id="one", target="host", status="fail", reason="offline")
    monitor = TargetMonitor(
        [SimpleNamespace(target_id="one")], validate=lambda _: [result], on_failure=lambda: failures.append(True)
    )
    monitor.stopped = NoWait()
    with pytest.raises(TargetUnavailableError, match="offline"):
        monitor.check()
    assert failures == [True]
    with pytest.raises(TargetUnavailableError):
        monitor.checkpoint()


def test_invalid_interval():
    with pytest.raises(ValueError):
        TargetMonitor([], interval=0)


def test_start_stop():
    monitor = TargetMonitor([], interval=100)
    monitor.start()
    monitor.close()
    assert not monitor.thread.is_alive()


@pytest.mark.parametrize("interval", [float("inf"), float("nan"), -1])
def test_rejects_nonfinite_interval(interval):
    with pytest.raises(ValueError):
        TargetMonitor([], interval=interval)


def test_monitor_fault_is_terminal():
    def broken(_):
        raise OSError("resolver failed")

    monitor = TargetMonitor([], validate=broken)
    with pytest.raises(TargetUnavailableError, match="resolver failed"):
        monitor.check()
    assert monitor.ready.is_set()


def test_hook_blocks_tools_after_failure():
    from modules.utils.target_monitor import TargetAvailabilityHook

    monitor = TargetMonitor([])
    monitor.failure = TargetUnavailableError("offline")
    hook = TargetAvailabilityHook(monitor)
    event = SimpleNamespace(invocation_state={}, cancel_tool=None)
    with pytest.raises(TargetUnavailableError):
        hook.before_tool(event)
    assert event.cancel_tool
    assert event.invocation_state["request_state"]["stop_event_loop"]


def test_retry_checks_only_failed_target_and_emits_recovery():
    targets = [SimpleNamespace(target_id="a"), SimpleNamespace(target_id="b")]
    calls, events, suspects = [], [], []

    def validate(current):
        calls.append([target.target_id for target in current])
        return [
            SimpleNamespace(
                target_id=target.target_id, status="fail" if target.target_id == "a" and len(calls) == 1 else "pass"
            )
            for target in current
        ]

    monitor = TargetMonitor(targets, validate=validate, emit=events.append, on_suspect=lambda: suspects.append(True))
    monitor.stopped = NoWait()
    monitor.check()
    assert calls == [["a", "b"], ["a"]]
    assert suspects == [True]
    assert [event["status"] for event in events] == ["retrying", "pass", "pass"]


def test_close_during_retry_and_background_failure():
    result = SimpleNamespace(target_id="a", target="host", status="fail", reason="offline")
    monitor = TargetMonitor([SimpleNamespace(target_id="a")], validate=lambda _: [result])
    monitor.stopped.set()
    monitor.check()
    assert monitor.failure is None
    assert monitor.ready.is_set()

    monitor = TargetMonitor([], interval=0.001, validate=lambda _: (_ for _ in ()).throw(OSError("failed")))
    monitor.start()
    monitor.thread.join(timeout=1)
    assert not monitor.thread.is_alive()
    assert monitor.failure is not None


def test_gate_holds_completion_until_retry_recovers():
    import threading

    entered, release, completed = threading.Event(), threading.Event(), threading.Event()
    calls = []
    recovered = []

    def validate(_):
        calls.append(True)
        if len(calls) == 1:
            entered.set()
            assert release.wait(1)
        return []

    monitor = TargetMonitor([], validate=validate, on_recovered=lambda: recovered.append(True))
    checking = threading.Thread(target=monitor.check)
    checking.start()
    assert entered.wait(1)
    waiter = threading.Thread(target=lambda: (monitor.checkpoint(), completed.set()))
    waiter.start()
    assert not completed.wait(0.02)
    release.set()
    checking.join(1)
    waiter.join(1)
    assert completed.is_set()
    assert recovered == [True]


def test_hook_registration_and_success():
    from unittest.mock import Mock

    from strands.hooks import BeforeToolCallEvent

    from modules.utils.target_monitor import TargetAvailabilityHook

    hook = TargetAvailabilityHook(TargetMonitor([]))
    registry = Mock()
    hook.register_hooks(registry)
    registry.add_callback.assert_called_once_with(BeforeToolCallEvent, hook.before_tool)
    event = SimpleNamespace(cancel_tool=None)
    hook.before_tool(event)
    assert event.cancel_tool is None
