"""Persistent local approval workflow and delivery index; no sending capabilities."""
from contextlib import AbstractContextManager
import fcntl
import hashlib
import json
import os
import sqlite3
from typing import Any, TypedDict
import uuid

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import StateGraph, START, END
from langgraph.types import Command, interrupt
from job_agent.config import job_agent_home
from job_agent.engine.tiering import evaluate
from job_agent.tailor_graph.truth import load_truth, resolve_path, redact
from job_agent.tailor_graph.artifacts import render, write_artifacts, verify_artifacts, preview, recruiter_voice
from job_agent.tailor_graph.client import RoutedClient


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class TailorState(TypedDict, total=False):
    id: str
    job: dict
    facts: list[dict]
    source_hashes: list[str]
    tiering: dict
    analysis: dict
    selection: Any
    rendered: dict
    errors: list[str]
    feedback: list[str]
    revisions: int
    max_revisions: int
    status: str
    deliverable: bool
    preview: dict
    artifact_hashes: dict


class TailorWorkflow(AbstractContextManager):
    def __init__(self, config, *, client=None):
        self.config = config.model_copy(deep=True)
        self.client = client
        self.home = job_agent_home()/'tailor-state'
        self.root = resolve_path(self.config.tailor.output_dir)
        self.policy_hash = digest({'tailor': config.tailor.model_dump(), 'tiering': config.tiering.model_dump(), 'salutation': config.greetings.salutation.model_dump(),
                                   'limits': {p: v.greeting_max_length for p, v in config.engine.platforms.items()}})

    def __enter__(self):
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = self.home/'workflow.lock'
        db_path = self.home/'state.sqlite3'
        if lock_path.is_symlink() or db_path.is_symlink() or self.home.is_symlink():
            raise ValueError('tailor_state_symlink')
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        self.lock = os.fdopen(fd, 'r+')
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise ValueError('tailor_workflow_already_running') from None
        try:
            fd = os.open(db_path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(fd)
            self.db = sqlite3.connect(db_path, check_same_thread=False)
            self.db.execute('CREATE TABLE IF NOT EXISTS tailor_runs (id TEXT PRIMARY KEY, job_id INTEGER NOT NULL, fingerprint TEXT NOT NULL UNIQUE, policy_hash TEXT NOT NULL, initial_json TEXT NOT NULL)')
            self.db.execute('CREATE TABLE IF NOT EXISTS tailor_summaries (run_id TEXT PRIMARY KEY REFERENCES tailor_runs(id), summary_json TEXT NOT NULL)')
            self.db.execute('CREATE TABLE IF NOT EXISTS tailor_deliveries (run_id TEXT PRIMARY KEY REFERENCES tailor_runs(id), batch_token TEXT NOT NULL, database_path TEXT NOT NULL, status TEXT NOT NULL)')
            self.db.commit()
            builder = StateGraph(TailorState)
            for name in ('load_truth_sources', 'analyze_jd', 'tailor_artifacts', 'critic_grounding', 'human_review_gate'):
                builder.add_node(name, getattr(self, name))
            builder.add_edge(START, 'load_truth_sources')
            builder.add_edge('load_truth_sources', 'analyze_jd')
            builder.add_edge('analyze_jd', 'tailor_artifacts')
            builder.add_edge('tailor_artifacts', 'critic_grounding')
            builder.add_conditional_edges('critic_grounding', self._after_critic,
                                          {'revise': 'tailor_artifacts', 'review': 'human_review_gate', 'stop': END})
            builder.add_edge('human_review_gate', END)
            self.graph = builder.compile(checkpointer=SqliteSaver(self.db))
            for row in self.db.execute('SELECT id FROM tailor_runs WHERE id NOT IN (SELECT run_id FROM tailor_summaries)').fetchall():
                self._save_summary(row[0])
            return self
        except BaseException:
            if hasattr(self, 'db'):
                self.db.close()
            self.lock.close()
            raise

    def __exit__(self, *args):
        self.db.close()
        self.lock.close()

    def _graph_config(self, ident):
        return {'configurable': {'thread_id': ident}, 'recursion_limit': 50}

    def _invoke(self, value, ident):
        # Explicitly suppress inherited LangSmith tracing of private source facts.
        from langsmith import tracing_context
        with tracing_context(enabled=False):
            try:
                return self.graph.invoke(value, self._graph_config(ident))
            finally:
                self._save_summary(ident)

    def _save_summary(self, ident):
        from job_agent.service.tailor import project_run
        state = self._state(ident).values
        if not state:
            state = json.loads(self.db.execute('SELECT initial_json FROM tailor_runs WHERE id=?', (ident,)).fetchone()[0])
        summary = project_run(ident, state)
        delivery = self.db.execute('SELECT batch_token,status FROM tailor_deliveries WHERE run_id=?', (ident,)).fetchone()
        if delivery:
            summary.update(batch_token=delivery[0], delivery_status=delivery[1])
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO tailor_summaries VALUES(?,?)', (ident, json.dumps(summary, ensure_ascii=False)))

    def delivery_link(self, ident):
        row = self.db.execute('SELECT batch_token,database_path,status FROM tailor_deliveries WHERE run_id=?', (ident,)).fetchone()
        return dict(zip(('batch_token', 'database_path', 'status'), row)) if row else None

    def check_delivery_available(self, ident, store):
        link = self.delivery_link(ident)
        if not link:
            return
        if link['status'] == 'pending' and link['database_path'] == str(store.path):
            try:
                if store.get_batch(link['batch_token'])['status'] == 'pending':
                    return
            except KeyError:
                pass
        raise ValueError('tailor_run_already_bound:' + link['status'] + ':' + link['batch_token'])

    def link_delivery(self, ident, token, store):
        self.check_delivery_available(ident, store)
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO tailor_deliveries VALUES(?,?,?,?)', (ident, token, str(store.path), 'pending'))
            self._save_summary(ident)

    def delivery_result(self, ident, status):
        with self.db:
            self.db.execute('UPDATE tailor_deliveries SET status=? WHERE run_id=?', (status, ident))
            self._save_summary(ident)

    def _verify_review(self, ident, state):
        row = self.db.execute('SELECT policy_hash FROM tailor_runs WHERE id=?', (ident,)).fetchone()
        if row[0] != self.policy_hash:
            raise ValueError('tailor_policy_changed_requires_new_review')
        _, hashes = load_truth(self.config.tailor, self.config.scoring.max_input_chars)
        if hashes != state['source_hashes']:
            raise ValueError('truth_sources_changed_requires_new_review')
        verify_artifacts(state)

    def approved_for_delivery(self, ident):
        state = self._state(ident).values
        if state.get('status') != 'approved' or state.get('deliverable') is not True:
            raise ValueError('tailor_run_requires_approval')
        self._verify_review(ident, state)
        from pathlib import Path
        pdf = state.get('preview', {}).get('artifacts', {}).get('pdf')
        if not pdf or Path(pdf).name != 'target.pdf' or not state.get('artifact_hashes', {}).get('pdf'):
            raise ValueError('tailor_verified_pdf_required')
        return state

    def _state(self, ident):
        if not self.db.execute('SELECT 1 FROM tailor_runs WHERE id=?', (ident,)).fetchone():
            raise ValueError('tailor_run_not_found')
        return self.graph.get_state(self._graph_config(ident))

    def _public(self, ident):
        state = self._state(ident).values
        row = self.db.execute('SELECT job_id FROM tailor_runs WHERE id=?', (ident,)).fetchone()
        return {'id': ident, 'job_id': row[0], 'status': state.get('status', 'running'),
                'deliverable': state.get('deliverable', False), 'revisions': max(0, state.get('revisions', 0)),
                'preview': state.get('preview', {}), 'feedback': [redact(v) for v in state.get('feedback', [])],
                'delivery': self.delivery_link(ident)}

    def list(self):
        return [self._public(row[0]) for row in self.db.execute('SELECT id FROM tailor_runs ORDER BY rowid DESC').fetchall()]

    def run(self, job, *, base_score=None):
        if not self.config.tailor.enabled:
            raise ValueError('tailor_disabled')
        if not job.get('id') or job.get('deleted_at'):
            raise ValueError('owned_active_job_required')
        if len((job.get('jd') or '').strip()) < 40:
            return {'job_id': job['id'], 'status': 'skipped', 'reason': 'missing_jd', 'deliverable': False}
        job = {k: job.get(k) for k in ('id', 'platform', 'platform_job_id', 'url', 'title', 'company', 'jd', 'city',
                                      'salary', 'hr_name', 'hr_title', 'hr_activity', 'hr_activity_raw', 'legacy_score',
                                      'company_type', 'company_intro')}
        facts, source_hashes = load_truth(self.config.tailor, self.config.scoring.max_input_chars)
        fingerprint = digest({'job': job, 'policy': self.policy_hash, 'sources': source_hashes, 'base_score': base_score})
        row = self.db.execute('SELECT id FROM tailor_runs WHERE fingerprint=?', (fingerprint,)).fetchone()
        if row:
            ident = row[0]
            state = self._state(ident)
            if state.values.get('status') not in {'pending_approval', 'approved', 'rejected', 'blocked'}:
                initial = self.db.execute('SELECT initial_json FROM tailor_runs WHERE id=?', (ident,)).fetchone()[0]
                self._invoke(None if state.values else json.loads(initial), ident)
            return self._public(ident)
        ident = uuid.uuid4().hex
        initial = {'id': ident, 'job': job, 'facts': facts, 'source_hashes': source_hashes,
                   'tiering': evaluate(job, self.config.tiering, base_score=base_score),
                   'status': 'running', 'deliverable': False, 'revisions': -1,
                   'max_revisions': self.config.tailor.max_revisions, 'feedback': []}
        self.db.execute('INSERT INTO tailor_runs VALUES(?,?,?,?,?)',
                        (ident, int(job['id']), fingerprint, self.policy_hash, json.dumps(initial, ensure_ascii=False)))
        self.db.commit()
        self._invoke(initial, ident)
        return self._public(ident)

    def _review(self, ident, action, feedback=''):
        snapshot = self._state(ident)
        state = snapshot.values
        if state.get('status') == 'approved' and action == 'approve':
            self._verify_review(ident, state)
            return self._public(ident)
        if state.get('status') != 'pending_approval' or snapshot.next != ('human_review_gate',):
            raise ValueError('tailor_run_not_pending_approval')
        if action == 'approve':
            self._verify_review(ident, state)
        if not isinstance(feedback, str) or len(feedback) > 2000:
            raise ValueError('feedback_too_long')
        self._invoke(Command(resume={'action': action, 'feedback': redact(feedback)}), ident)
        return self._public(ident)

    def approve(self, ident):
        return self._review(ident, 'approve')

    def reject(self, ident, feedback=''):
        return self._review(ident, 'reject', feedback)

    def _call(self, stage, state, data):
        client = self.client or RoutedClient(self.config, state['id'])
        return client(stage, data)

    def load_truth_sources(self, state):
        facts, hashes = load_truth(self.config.tailor, self.config.scoring.max_input_chars)
        if hashes != state['source_hashes']:
            raise ValueError('truth_sources_changed_requires_new_run')
        return {'facts': facts}

    def analyze_jd(self, state):
        analysis = self._call('analyze_jd', state, {'job': state['job'], 'tiering': state['tiering'], 'facts': state['facts']})
        ids = {f['id'] for f in state['facts']}
        if (not isinstance(analysis, dict) or set(analysis) != {'requirements', 'matches', 'gaps'}
                or any(not isinstance(analysis[k], list) for k in analysis)
                or any(not isinstance(v, str) for k in ('requirements', 'gaps') for v in analysis[k])
                or any(not isinstance(m, dict) or m.get('fact_id') not in ids or not isinstance(m.get('requirement'), str)
                       for m in analysis['matches'])):
            raise ValueError('tailor_analysis_invalid')
        return {'analysis': analysis}

    def tailor_artifacts(self, state):
        platform = self.config.engine.platforms.get(state['job'].get('platform'))
        previous = {'greeting': state.get('rendered', {}).get('greeting', '')}
        selection = self._call('tailor_artifacts', state, {'facts': state['facts'], 'analysis': state['analysis'], 'job': state['job'],
                               'feedback': state['feedback'], 'previous_artifacts': previous,
                               'greeting_max_length': platform.greeting_max_length if platform and platform.greeting_max_length else 200})
        rendered, errors = render(selection, state['facts'], state['job'], self.config,
                                  client=lambda stage, data: self._call(stage, state, data),
                                  feedback=state['feedback'], previous_artifacts=previous)
        return {'selection': selection, 'rendered': rendered, 'errors': errors, 'revisions': state['revisions']+1}

    def critic_grounding(self, state):
        errors = list(state['errors'])
        greeting = state['rendered'].get('greeting', '')
        if greeting and (recruiter_voice(greeting) or '我' not in greeting):
            errors.append('必须以求职者第一人称“我”介绍自己，禁止 HR/招聘方口吻；请重写招呼语')
        if not errors:
            review = self._call('critic_grounding', state, {'facts': state['facts'], 'analysis': state['analysis'], 'job': state['job'],
                                'selection': state['selection'], 'artifacts': {'greeting': greeting}})
            if (not isinstance(review, dict) or type(review.get('passed')) is not bool
                    or not isinstance(review.get('feedback'), list) or any(not isinstance(v, str) for v in review['feedback'])):
                errors.append('Critic must return passed boolean and feedback list')
            elif not review['passed']:
                errors.extend(review['feedback'] or ['Critic rejected; revise selected facts'])
        if errors:
            return {'feedback': [redact(v) for v in errors][:20],
                    'status': 'blocked' if state['revisions'] >= state['max_revisions'] else 'running', 'deliverable': False}
        paths, hashes = write_artifacts(
            self.root,
            state['id'],
            state['rendered'],
            single_page_required=self.config.tailor.single_page_required,
            export_preview_png=self.config.tailor.export_preview_png,
        )
        return {'feedback': [], 'status': 'pending_approval', 'preview': preview(state, paths), 'artifact_hashes': hashes}

    def _after_critic(self, state):
        return 'review' if state['status'] == 'pending_approval' else 'stop' if state['status'] == 'blocked' else 'revise'

    def human_review_gate(self, state):
        decision = interrupt({'id': state['id'], 'status': 'pending_approval', 'preview': state['preview'],
                              'instruction': 'Explicit CLI approve/reject required. No messages will be sent.'})
        if not isinstance(decision, dict) or decision.get('action') not in {'approve', 'reject'}:
            raise ValueError('explicit_approve_or_reject_required')
        approved = decision['action'] == 'approve'
        return {'status': 'approved' if approved else 'rejected', 'deliverable': approved,
                'feedback': [redact(decision.get('feedback', ''))] if decision.get('feedback') else []}
