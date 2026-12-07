"""Approval-only tailoring; graph dependencies load only when explicitly used."""
__all__ = ['TailorWorkflow']


def __getattr__(name):
    if name == 'TailorWorkflow':
        from job_agent.tailor_graph.workflow import TailorWorkflow
        return TailorWorkflow
    raise AttributeError(name)
