import importlib.util
import json
from pathlib import Path
import unittest

SCRIPTS = Path(__file__).parents[1] / 'scripts'
spec = importlib.util.spec_from_file_location('review_contract', SCRIPTS / 'review_contract.py')
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


class ContractTests(unittest.TestCase):
    def test_linear_bot_requires_exact_bot_identity_and_same_repository(self):
        pr = {'author_association': 'NONE', 'user': {'login': 'linear-code[bot]', 'type': 'Bot'},
              'head': {'repo': {'full_name': 'owner/repo'}}}
        self.assertTrue(contract.trusted_author(pr, 'owner/repo'))
        pr['head']['repo']['full_name'] = 'external/fork'
        self.assertFalse(contract.trusted_author(pr, 'owner/repo'))
        pr['head']['repo']['full_name'] = 'owner/repo'
        pr['user']['type'] = 'User'
        self.assertFalse(contract.trusted_author(pr, 'owner/repo'))
        pr['user'] = {'login': 'arbitrary[bot]', 'type': 'Bot'}
        self.assertFalse(contract.trusted_author(pr, 'owner/repo'))

    def test_findings_must_have_known_shape_and_real_changed_path(self):
        finding = dict(priority=2, path='mcp/job_agent/example.py', line=12,
                       title='Wrong condition', detail='A concrete trigger and consequence')
        value = contract.parse_findings(json.dumps({'findings': [finding]}), {finding['path']})
        self.assertEqual(value, [finding])
        for bad in [dict(finding, priority=True), dict(finding, line=0),
                    dict(finding, path='../../private'), dict(finding, title='')]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                contract.parse_findings(json.dumps({'findings': [bad]}), {finding['path']})
        with self.assertRaises(ValueError):
            contract.parse_findings('not JSON', set())
        self.assertEqual(contract.parse_findings('{"findings":[]}', set()), [])

    def test_result_is_bound_to_head_and_untrusted_markers_are_rejected(self):
        sha = 'a' * 40
        body = contract.result_marker(sha, 'b' * 40, [])
        result = contract.read_result(body, sha, 'b' * 40)
        self.assertEqual(result['findings'], [])
        self.assertIsNone(contract.read_result(body, 'c' * 40, 'b' * 40))
        self.assertIsNone(contract.read_result(body, sha, 'c' * 40))
        self.assertIsNone(contract.read_result('prefix ' + body, sha, 'b' * 40))


if __name__ == '__main__':
    unittest.main()
