"""Transport recovery is bounded and never replays a GitHub mutation."""
import subprocess
import unittest
from unittest.mock import Mock, patch
from job_agent.ops.github import GitHub, GitHubCommandError


class GitHubReadRetries(unittest.TestCase):
    def error(self, stderr='Get "https://api.github.com/user": EOF'):
        return subprocess.CalledProcessError(1, ['gh', 'api'], stderr=stderr)

    def test_read_recovers_from_two_eof_failures_with_bounded_backoff(self):
        runner=Mock(side_effect=[self.error(),self.error(),subprocess.CompletedProcess([],0,'{"id":18}')])
        with patch('time.sleep') as sleep:
            self.assertEqual(GitHub('owner/repo',runner=runner).api('/user'),{'id':18})
        self.assertEqual(runner.call_count,3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list],[1,2])

    def test_read_exhaustion_remains_fail_closed(self):
        runner=Mock(side_effect=self.error())
        with patch('time.sleep'), self.assertRaises(GitHubCommandError) as caught:
            GitHub('owner/repo',runner=runner).api('issues')
        self.assertEqual(runner.call_count,3)
        self.assertEqual(caught.exception.method,'GET')

    def test_mutations_and_http_errors_are_never_retried(self):
        for method,stderr in [('POST','unexpected EOF'),('PUT','EOF'),('PATCH','EOF'),
                              ('DELETE','EOF'),('GET','Forbidden (HTTP 403)')]:
            with self.subTest(method=method,stderr=stderr):
                runner=Mock(side_effect=self.error(stderr))
                with patch('time.sleep') as sleep, self.assertRaises(GitHubCommandError):
                    GitHub('owner/repo',runner=runner).api('issues',method=method)
                self.assertEqual(runner.call_count,1)
                sleep.assert_not_called()

    def test_default_method_with_input_is_an_implicit_mutation_not_a_read(self):
        runner=Mock(side_effect=self.error('EOF'))
        with patch('time.sleep') as sleep, self.assertRaises(GitHubCommandError):
            GitHub('owner/repo',runner=runner).api('issues',data={'title':'test'})
        self.assertEqual(runner.call_count,1)
        self.assertIn('--input',runner.call_args.args[0])
        sleep.assert_not_called()

    def test_transport_and_malformed_response_are_classified_at_adapter_only(self):
        from job_agent.ops.github import GitHubRemoteError
        responses=[OSError('private transport'),subprocess.TimeoutExpired('gh',60),
                   subprocess.CompletedProcess([],0,'not-json'),
                   subprocess.CompletedProcess([],0,'null')]
        for response in responses:
            with self.subTest(response=type(response).__name__):
                runner=Mock(side_effect=response) if isinstance(response,Exception) else Mock(return_value=response)
                with self.assertRaises(GitHubRemoteError) as caught:
                    GitHub('owner/repo',runner=runner).api('issues')
                self.assertNotIn('private',str(caught.exception))
                self.assertEqual(runner.call_count,1)
