"""Execution resources are protocol-neutral and finalized on all exits."""

import asyncio

import pytest

from modules.utils.task_resources import current_task_resources, task_resource_scope


@pytest.mark.parametrize("error", [None, RuntimeError, asyncio.CancelledError])
def test_nested_resources_share_lifetime_and_restore_context(error):
    callbacks = []
    assert current_task_resources() is None
    try:
        with task_resource_scope():
            resources = current_task_resources()
            resources.values["opaque"] = object()
            resources.cleanup.callback(callbacks.append, "closed")
            with task_resource_scope():
                assert current_task_resources() is resources
            assert not callbacks
            if error:
                raise error()
    except (RuntimeError, asyncio.CancelledError):
        assert error is not None
    assert callbacks == ["closed"]
    assert current_task_resources() is None


def test_cleanup_exception_still_resets_scope():
    def fail():
        raise OSError("cleanup failed")

    with pytest.raises(OSError, match="cleanup failed"), task_resource_scope():
        current_task_resources().cleanup.callback(fail)
    assert current_task_resources() is None
