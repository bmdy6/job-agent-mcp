"""Compatibility entry point for persisted runtime control."""
from job_agent.store.runtime_control import MODES, CONTROL_KIND, CONTROL_ID, mode, set_mode
from job_agent.runtime_control import mode_allowed


def allowed(task, store=None):
    return mode_allowed(mode(store), task)


def hold(task, store=None):
    value = mode(store)
    return None if mode_allowed(value, task) else {'status':'deferred', 'reason_code':'automation_' + value}
