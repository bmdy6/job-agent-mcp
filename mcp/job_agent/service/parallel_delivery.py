"""Bounded platform workers under one coordinator-owned delivery queue lock."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import copy_context
import signal
import threading

from job_agent.engine.models import Reason, Status
from job_agent.lifecycle import Terminated
from job_agent.store import SQLiteDeliveryStore


class _WorkerStore(SQLiteDeliveryStore):
    @contextmanager
    def exclusive(self):
        # Only constructed below, while the coordinator holds the real flock.
        # reserve_effect uses BEGIN IMMEDIATE on every worker connection: the
        # company check and durable interrupted marker commit before sending.
        # This also covers different roles/recruiters on different platforms.
        yield


def run_confirmed(store, config, tokens, *, notify=False, daily=False,
                  should_stop=lambda: False, checkpoint=None, old_cutoff=None):
    """Execute already bound batches; isolate failures and join before releasing ownership.

    Tokens sharing a platform run in the same worker, never concurrently. The
    immutable engine config is unchanged; task-space names are runtime handles.
    """
    from job_agent.service.deliver import _run_confirmed
    from job_agent.observability import report_error
    groups = {}
    for token in tokens:
        if store.get_batch(token)['status'] != 'confirmed':
            raise ValueError('Parallel delivery requires confirmed batches')
        for platform in sorted({j.platform for j in store.execution_jobs(token)}):
            groups.setdefault(platform, []).append(token)
    errors = {}
    path, dry_run = store.path, store.dry_run
    stop = threading.Event()
    terminated = False

    def stopping():
        return stop.is_set() or should_stop()

    def terminate(*_):
        nonlocal terminated
        terminated = True
        stop.set()

    def worker(platform, batches):
        failures = {}
        with _WorkerStore(path, dry_run=dry_run) as owned:
            if checkpoint is not None:
                owned.result_notification_hook = lambda: checkpoint(owned)
            for token in batches:
                if stopping():
                    break
                try:
                    _run_confirmed(owned, config, token, notify=notify, daily=daily,
                                   should_stop=stopping, platform=platform,
                                   task_space_name=f'{config.engine.task_space_name}-{platform}',
                                   old_cutoff=old_cutoff)
                except Exception as error:
                    report_error(error, platform=platform, stage='delivery', alert=not owned.dry_run)
                    failures[token] = error
                    # Preserve every committed effect/receipt. Only untouched jobs
                    # become precheck failures if setup or cleanup escaped the engine.
                    jobs = set(owned.execution_jobs(token))
                    code = getattr(error, 'code', '')
                    if code in {'risk_control', 'unexpected_redirect'}:
                        owned.pause_platform(platform, code)
                    reason = {'risk_control': Reason.RISK_CONTROL, 'login_required': Reason.LOGIN_REQUIRED,
                              'task_space': Reason.TASK_SPACE, 'space_unavailable': Reason.TASK_SPACE}.get(code, Reason.PRECHECK_ERROR)
                    for record in owned.records():
                        if record.job in jobs and record.job.platform == platform and record.status == Status.PENDING:
                            owned.update(record.job, Status.FAILED, reason, error_detail=type(error).__name__)
                    break
        return failures

    main = threading.current_thread() is threading.main_thread()
    with store.exclusive():
        previous = signal.signal(signal.SIGTERM, terminate) if main else None
        pool = ThreadPoolExecutor(max_workers=config.delivery.max_parallel_platforms,
                                  thread_name_prefix='delivery')
        try:
            futures = {pool.submit(copy_context().run, worker, p, batches): (p, batches)
                       for p, batches in groups.items()}
            for future in as_completed(futures):
                platform, batches = futures[future]
                try:
                    failures = future.result()
                except Exception as error:
                    # Connection/setup failure must not cancel healthy workers.
                    report_error(error, platform=platform, stage='delivery', alert=not store.dry_run)
                    failures = {token: error for token in batches}
                for token, error in failures.items():
                    errors.setdefault(token, error)
        finally:
            stop.set()
            try:
                pool.shutdown(wait=True, cancel_futures=True)
            finally:
                if main:
                    signal.signal(signal.SIGTERM, previous)
        if terminated:
            raise Terminated()
    return errors


def confirm_batches(store, config, tokens, *, should_stop=lambda: False, checkpoint=None, old_cutoff=None):
    """Daily batches with different attachments share the same bounded dispatcher."""
    from job_agent.service.deliver import _bind_batch
    from job_agent.service.automation import allowed
    if not allowed('delivery'):
        return {}
    errors = {}
    bound = []
    for token in tokens:
        if should_stop():
            break
        try:
            _bind_batch(store, config, token, daily=True)
            bound.append(token)
        except Exception as error:
            errors[token] = error
    errors.update(run_confirmed(store, config, bound, daily=True,
                                should_stop=should_stop, checkpoint=checkpoint, old_cutoff=old_cutoff))
    for token in bound:
        jobs = set(store.execution_jobs(token))
        if all(r.status != Status.PENDING for r in store.records() if r.job in jobs):
            store.complete_batch(token)
    return errors
