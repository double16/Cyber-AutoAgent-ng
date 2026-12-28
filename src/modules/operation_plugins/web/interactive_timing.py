"""Measured task-local latency credit with a hard elapsed ceiling."""

from strands.hooks import AfterModelCallEvent, BeforeModelCallEvent, HookProvider


class InteractiveTimingHook(HookProvider):
    """Credit executor inference using the same clock as tool dispatch."""

    def __init__(self, budget):
        self.budget = budget

    def register_hooks(self, registry):
        registry.add_callback(BeforeModelCallEvent, self.before)
        registry.add_callback(AfterModelCallEvent, self.after)

    def before(self, event):
        self.budget.begin_wait()

    def after(self, event):
        self.budget.end_wait()
