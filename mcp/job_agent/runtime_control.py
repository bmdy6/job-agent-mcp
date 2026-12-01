"""Leaf runtime-control contract and mode decision; no persistence or effects."""


# Structural injection contract; default persistence belongs to store, not policy.
from typing import Protocol


class RuntimeControl(Protocol):
    def allowed(self, task: str) -> bool: ...
    def hold(self, task: str) -> dict | None: ...


def mode_allowed(mode, task):
    return mode == 'running' or (mode == 'only_reply' and task == 'monitor')
