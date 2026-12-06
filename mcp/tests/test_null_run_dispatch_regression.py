"""Absent run identities remain bound to a single durable dispatch."""
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from job_agent.config import Settings
from job_agent.service import llm_usage, model_requests


class NullRunDispatchTests(unittest.TestCase):
    def test_null_run_can_dispatch_once_without_matching_another_run(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, JOB_AGENT_HOME=home):
            config = Settings()
            transport = Mock(return_value=({'usage': {'prompt_tokens': 1, 'completion_tokens': 1}}, {}))
            request = model_requests.ModelRequest(
                config, 'scoring', None, transport=transport, key='synthetic')
            call_id, reason = request.reserve()
            self.assertTrue(call_id)
            self.assertEqual(reason, '')

            wrong_run = model_requests.ModelRequest(
                config, 'scoring', 'different-run', call_id=call_id,
                transport=transport, key='synthetic')
            with self.assertRaisesRegex(ValueError, 'already_dispatched'):
                wrong_run.complete({})
            transport.assert_not_called()

            request.complete({})
            self.assertEqual(request.usage['run_id'], '')
            with llm_usage.ledger() as db:
                row = db.execute('SELECT status, run_id FROM calls WHERE id=?', (call_id,)).fetchone()
            self.assertEqual(row['status'], 'completed')
            self.assertEqual(row['run_id'], '')

            rebuilt = model_requests.ModelRequest(
                config, 'scoring', None, call_id=call_id,
                transport=transport, key='synthetic')
            for replay in (request, rebuilt):
                with self.assertRaisesRegex(ValueError, 'already_dispatched'):
                    replay.complete({})
            transport.assert_called_once()
