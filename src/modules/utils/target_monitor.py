"""Operation-owned periodic target checks using the startup validation policy."""

import math
import threading
from collections.abc import Callable

from strands.hooks import HookProvider

from modules.utils.target_validation import validate_operation_targets


class TargetUnavailableError(RuntimeError):
    """A registered operation target failed all availability attempts."""


class TargetMonitor:
    """Latch failures and gate controller progress while retrying failed probes."""

    def __init__(
        self,
        targets,
        *,
        interval=60.0,
        validate=None,
        on_failure: Callable[[], None] = lambda: None,
        on_suspect: Callable[[], None] = lambda: None,
        on_recovered: Callable[[], None] = lambda: None,
        emit=lambda event: None,
    ):
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("Target check interval must be positive")
        self.targets = tuple(targets)
        self.interval = interval
        self.validate = validate or validate_operation_targets
        self.on_failure = on_failure
        self.on_suspect = on_suspect
        self.on_recovered = on_recovered
        self.emit = emit
        self.failure = None
        self.stopped = threading.Event()
        self.ready = threading.Event()
        self.ready.set()
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, name="target-availability", daemon=True)

    def start(self):
        self.thread.start()

    def checkpoint(self):
        self.ready.wait()
        if self.failure is not None:
            raise self.failure

    def check(self):
        with self.lock:
            self.checkpoint()
            self.ready.clear()
            try:
                failed = self.targets
                for attempt in range(3):
                    results = self.validate(failed)
                    failures = {result.target_id: result for result in results if result.status == "fail"}
                    for result in results:
                        self.emit(
                            {
                                "type": "target_availability",
                                "target_id": result.target_id,
                                "target": getattr(result, "target", result.target_id),
                                "status": "retrying"
                                if result.status == "fail" and attempt < 2
                                else "unavailable"
                                if result.status == "fail"
                                else result.status,
                                "attempt": attempt + 1,
                                "reason": getattr(result, "reason", ""),
                            }
                        )
                    if not failures:
                        self.on_recovered()
                        return
                    if attempt == 0:
                        self.on_suspect()
                    failed = tuple(target for target in failed if target.target_id in failures)
                    if attempt < 2:
                        if self.stopped.wait((5, 10)[attempt]):
                            return
                    else:
                        self.failure = TargetUnavailableError(
                            "Target unavailable: "
                            + "; ".join(f"{result.target}: {result.reason}" for result in failures.values())
                        )
                        self.on_failure()
            except TargetUnavailableError:
                raise
            except Exception as error:
                self.failure = TargetUnavailableError(f"Target availability monitor failed: {error}")
                self.on_failure()
            finally:
                self.ready.set()
        self.checkpoint()

    def _run(self):
        while not self.stopped.wait(self.interval):
            try:
                self.check()
            except TargetUnavailableError:
                return

    def close(self):
        self.stopped.set()
        if self.thread.ident is not None:
            self.thread.join()


class TargetAvailabilityHook(HookProvider):
    """Gate agent calls against operation-owned availability state."""

    def __init__(self, monitor):
        self.monitor = monitor

    def register_hooks(self, registry):
        from strands.hooks import BeforeToolCallEvent

        registry.add_callback(BeforeToolCallEvent, self.before_tool)

    def before_tool(self, event):
        try:
            self.monitor.checkpoint()
        except TargetUnavailableError:
            event.cancel_tool = "Operation terminated: registered target unavailable"
            state = event.invocation_state.setdefault("request_state", {})
            if isinstance(state, dict):
                state["stop_event_loop"] = True
            raise
