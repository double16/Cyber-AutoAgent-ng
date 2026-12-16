"""Execution-scoped private resources, shared by nested workers and cleaned on every exit."""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass
class TaskResources:
    values: dict[str, Any] = field(default_factory=dict)
    cleanup: ExitStack = field(default_factory=ExitStack)


_resources: ContextVar[TaskResources | None] = ContextVar("task_resources", default=None)


def current_task_resources() -> TaskResources | None:
    """Return the current execution's resources without creating an implicit scope."""
    return _resources.get()


@contextmanager
def task_resource_scope():
    """Retain resources across retries/nested workers and finalize them even on cancellation."""
    if _resources.get() is not None:
        yield
        return
    resources = TaskResources()
    token = _resources.set(resources)
    try:
        with resources.cleanup:
            yield
    finally:
        _resources.reset(token)
