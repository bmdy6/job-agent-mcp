"""Execute both checked-in quickstarts in fresh homes, then query real stdio MCP."""
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[2]


class QuickstartTest(unittest.IsolatedAsyncioTestCase):
    def test_platform_levels_match_runtime_declarations(self):
        from job_agent.platforms.spec import SPECS
        for name in ('docs/quickstart.md', 'docs/en/quickstart.md'):
            rows = dict(re.findall(r'^\| `([^`]+)` \| (verified|experimental|blocked) \|',
                                   (ROOT / name).read_text(), re.M))
            self.assertEqual(rows, {key: spec.delivery_maturity for key, spec in SPECS.items()})

    def test_readme_capability_matrices_match_quickstart_and_runtime(self):
        from job_agent.platforms.spec import SPECS
        matrices = []
        for name in ('README.md', 'README.zh-CN.md', 'docs/en/quickstart.md'):
            rows = re.findall(r'^\| (?:BOSS|Zhilian|51job|Nowcoder|Liepin) .*$', (ROOT / name).read_text(), re.M)
            self.assertEqual(len(rows), 5)
            for row in rows:
                platform = re.search(r'`([^`]+)`', row)[1]
                self.assertEqual(row.split('|')[-2].strip(), SPECS[platform].delivery_maturity)
            matrices.append(rows)
        self.assertEqual(matrices[0], matrices[1])
        self.assertEqual(matrices[0], matrices[2])

    async def test_both_languages_reach_empty_local_mcp_without_live_services(self):
        for language in ('docs/quickstart.md', 'docs/en/quickstart.md'):
            with self.subTest(language=language), tempfile.TemporaryDirectory() as tmp:
                scratch = Path(tmp)
                text = (ROOT / language).read_text()
                blocks = re.findall(r'<!-- ci-quickstart -->\s*```sh\n(.*?)```', text, re.S)
                self.assertEqual(len(blocks), 4)
                # Use the existing locked interpreter; uv cache/network bootstrap is
                # covered by ci-checks. This shim refuses every other uv command.
                shim = scratch / 'bin'
                shim.mkdir()
                uv = shim / 'uv'
                uv.write_text('#!' + sys.executable + '\n'
                    'import os, sys\n'
                    'assert sys.argv[1:5] == ["run", "--project", "mcp", "--frozen"]\n'
                    'args = sys.argv[5:]\n'
                    'assert args[0] in ("python", "job-agent")\n'
                    'cmd = [sys.executable] + (args[1:] if args[0] == "python" else '
                    '["-m", "job_agent.cli"] + args[1:])\n'
                    'os.execv(sys.executable, cmd)\n')
                uv.chmod(0o700)
                # No inherited credentials, client settings or production home.
                home = scratch / 'home'
                home.mkdir()
                env = {'HOME': str(home), 'TMPDIR': tmp, 'JOB_AGENT_TESTING': '1',
                       'JOB_AGENT_HOME': str(scratch / 'initial'),
                       'PATH': str(shim) + os.pathsep + os.defpath,
                       'PYTHONPATH': str(ROOT / 'mcp'), 'PYTHONUTF8': '1'}
                # Refuse any accidental network call in the documented subprocesses
                # and in the generated stdio launcher without replacing its code.
                (shim / 'sitecustomize.py').write_text(
                    'import sys\n'
                    'def guard(event, args):\n'
                    '    if event in ("socket.connect", "socket.getaddrinfo"):\n'
                    '        raise RuntimeError("quickstart must stay offline")\n'
                    'sys.addaudithook(guard)\n')
                env['PYTHONPATH'] = str(shim) + os.pathsep + env['PYTHONPATH']
                code = '\n'.join(blocks) + '\nprintf "%s" "$JOB_AGENT_HOME" > "$HOME/selected-home"\n'
                run = subprocess.run(['bash', '-euo', 'pipefail', '-c', code],
                    cwd=ROOT, env=env, capture_output=True, text=True, timeout=90)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertIn('"saved_jobs": 1', run.stdout)
                self.assertIn('Local dashboard ready: true', run.stdout)
                data = Path((home / 'selected-home').read_text())
                self.assertTrue((data / 'collect-dry-run.sqlite3').is_file())
                with sqlite3.connect(data / 'jobs.sqlite3') as db:
                    self.assertEqual(db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 0)
                clients = json.loads((data / 'mcp-clients.json').read_text())
                self.assertEqual(clients['codex'], clients['claude'])
                params = StdioServerParameters(**clients['codex'], env={**env, 'JOB_AGENT_HOME': str(data)})
                async with stdio_client(params) as (reader, writer):
                    async with ClientSession(reader, writer) as client:
                        await client.initialize()
                        names = {tool.name for tool in (await client.list_tools()).tools}
                        self.assertTrue({'setup_check', 'search_jobs', 'funnel_stats'} <= names)
                        async def call(name, arguments):
                            result = await client.call_tool(name, arguments)
                            self.assertFalse(result.isError, result.content)
                            return result.structuredContent
                        setup = await call('setup_check', {})
                        self.assertTrue(setup['capabilities']['local_query']['ready'])
                        self.assertEqual((await call('search_jobs', {'query': 'Agent'}))['total'], 0)
                        funnel = await call('funnel_stats', {})
                        self.assertEqual(funnel['total']['applied'], 0)
                        self.assertEqual(funnel['total']['replied'], 0)
                self.assertFalse((home / '.job-agent').exists())
                self.assertFalse((home / 'Library').exists())
