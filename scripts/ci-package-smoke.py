"""Read-only checks against an installed wheel, without importing the checkout."""
import asyncio
import importlib
import json
import os
import sqlite3
import sys
import tempfile
from importlib import resources
import pkgutil
from pathlib import Path

import job_agent


async def stdio_query(home):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    parameters = StdioServerParameters(command=sys.executable, args=['-I', '-m', 'job_agent.server'],
        env={**os.environ, 'JOB_AGENT_HOME': str(home), 'JOB_AGENT_TESTING': '1'})
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            assert len(tools) == 40
            assert next(t for t in tools if t.name == 'search_jobs').annotations.readOnlyHint
            result = await client.call_tool('search_jobs', {'query': 'Synthetic installed'})
            assert not result.isError
            assert result.structuredContent['total'] == 1
            assert result.structuredContent['items'][0]['company'] == 'Synthetic company'


def installed_query():
    from job_agent.store import Store
    with tempfile.TemporaryDirectory(prefix='job-agent-package-') as directory:
        home = Path(directory)
        os.environ['JOB_AGENT_HOME'] = directory
        (home/'config.yaml').write_text('notify: {enabled: false}\n')
        with Store() as store:
            store.upsert_job(platform='boss', platform_job_id='installed',
                             title='Synthetic installed', company='Synthetic company')
        def snapshot():
            with sqlite3.connect(f'file:{home / "jobs.sqlite3"}?mode=ro', uri=True) as db:
                return [line for line in db.iterdump()
                        if not line.startswith('INSERT INTO "events"')]
        before = snapshot()
        asyncio.run(asyncio.wait_for(stdio_query(home), timeout=30))
        assert snapshot() == before, 'Read-only MCP changed business data'
        with sqlite3.connect(f'file:{home / "jobs.sqlite3"}?mode=ro', uri=True) as db:
            audits = [json.loads(row[0]) for row in db.execute('SELECT summary FROM events')]
        assert len(audits) == 1 and audits[0]['tool'] == 'search_jobs'
        assert audits[0]['parameters'] == {'count': 1, 'fields': {
            'query': {'characters': len('Synthetic installed')}}}
        assert 'Synthetic' not in json.dumps(audits), 'Audit exposed raw arguments/results'
    print('Installed stdio: 40 tools, synthetic read query, unchanged business database')


def main():
    source = Path(__file__).resolve().parents[1] / 'mcp'
    installed = Path(job_agent.__file__).resolve()
    if installed.is_relative_to(source):
        raise RuntimeError('Smoke test imported the checkout instead of the installed wheel')
    modules = sorted(module.name for module in pkgutil.walk_packages(
        job_agent.__path__, prefix='job_agent.'))
    for name in modules:
        importlib.import_module(name)
    # These resources are read at runtime; successful Python imports alone do
    # not prove setuptools included them in the distribution.
    required = {
        'job_agent.browser': ['humanize.js'],
        'job_agent.service': ['prompts/reply_classification.txt'],
        'job_agent': ['prompts/scoring.md', 'prompts/followup.md',
                      'prompts/draft_reply.md', 'prompts/vocabulary.json',
                      'prompts/reply_classification.md', 'prompts/styles.yaml',
                      'prompts/fallback.md', 'prompts/greeting.md'],
    }
    for package, paths in required.items():
        for path in paths:
            if not resources.files(package).joinpath(path).read_text(encoding='utf-8').strip():
                raise RuntimeError(f'Empty packaged resource: {package}/{path}')
    print(f'Imported {len(modules)} installed modules; all required resources are readable')
    installed_query()


if __name__ == '__main__':
    main()
