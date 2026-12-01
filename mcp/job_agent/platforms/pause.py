"""Public status projection of durable pauses; never changes their state."""


PAUSED_STATUSES = frozenset({'risk_control_paused', 'login_paused', 'ops_deep_suspended', 'platform_paused'})


def pause_status(reason):
    if reason in {'risk_control', 'unexpected_redirect', 'risk_control_paused'}:
        return 'risk_control_paused'
    if reason in {'login_required', 'login_paused'}:
        return 'login_paused'
    if reason == 'ops_deep_suspended':
        return reason
    return 'platform_paused'
