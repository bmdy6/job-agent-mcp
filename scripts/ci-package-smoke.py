"""Read-only checks against an installed wheel, without importing the checkout."""
import importlib
from importlib import resources
import pkgutil
from pathlib import Path

import job_agent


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


if __name__ == '__main__':
    main()
