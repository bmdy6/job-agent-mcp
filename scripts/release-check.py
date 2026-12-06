"""Prepare a verified core release locally; never uploads or deploys."""
import argparse
from email.parser import BytesParser
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile


def check_version(tag, version, changelog):
    if not re.fullmatch(r'v\d+\.\d+\.\d+', tag) or tag != 'v' + version:
        raise ValueError('Tag must exactly match the product version')
    if not re.search(r'^## ' + re.escape(version) + r'(?:\s|$)', changelog, re.M):
        raise ValueError('Version needs a CHANGELOG entry')


def artifact_hash(path, version):
    if path.suffix == '.whl':
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if n.endswith('.dist-info/METADATA')]
            if len(names) != 1:
                raise ValueError('Expected one wheel metadata record')
            metadata = archive.read(names[0])
    else:
        with tarfile.open(path) as archive:
            names = [n for n in archive.getnames() if n.count('/') == 1 and n.endswith('/PKG-INFO')]
            if len(names) != 1:
                raise ValueError('Expected one sdist metadata record')
            metadata = archive.extractfile(names[0]).read()
    fields = BytesParser().parsebytes(metadata)
    if fields['Name'] != 'job-agent-mcp' or fields['Version'] != version:
        raise ValueError('Artifact identity does not match tag')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def artifacts_in(directory):
    return sorted([*directory.glob('*.whl'), *directory.glob('*.tar.gz')])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--output', type=Path, required=True, help='New directory outside checkout')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    def git(*argv):
        return subprocess.check_output(['git', *argv], cwd=root, text=True).strip()
    if not os.environ.get('JOB_AGENT_HOME') or os.environ.get('JOB_AGENT_TESTING') != '1':
        raise ValueError('Use temporary JOB_AGENT_HOME and JOB_AGENT_TESTING=1')
    version = re.search(r'^__version__ = "([^"]+)"',
                        (root / 'mcp/job_agent/__init__.py').read_text(), re.M)[1]
    check_version(args.tag, version, (root / 'mcp/CHANGELOG.md').read_text())
    commit = git('rev-parse', 'HEAD')
    if git('rev-parse', '--verify', f'refs/tags/{args.tag}^{{commit}}') != commit:
        raise ValueError('Tag does not identify checked-out commit')
    if git('status', '--porcelain', '--untracked-files=all'):
        raise ValueError('Release checkout must be clean')
    if args.output.resolve().is_relative_to(root) or args.output.exists():
        raise ValueError('Output must be new and outside checkout')
    spec = importlib.util.spec_from_file_location('ci_checks', root / 'scripts/ci-checks.py')
    ci = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ci)
    with tempfile.TemporaryDirectory(prefix='job-agent-release-') as tmp:
        scratch = Path(tmp)
        env = {k: v for k, v in os.environ.items() if k not in {'PYTHONPATH', 'PYTHONHOME'}}
        subprocess.run(['uv', 'build', '--project', 'mcp', '--out-dir', str(scratch / 'dist')],
                       cwd=root, env=env, check=True)
        ci.package_smoke(root, scratch, None, env)
        # Reuse I05's documented offline tasks against each installed artifact.
        code = ci.offline_blocks(root)
        for name in ('wheel', 'sdist'):
            executable = scratch / (name + '-venv') / 'bin'
            installed_code = code.replace('uv run --project mcp python', str(executable / 'python'))
            installed_code = installed_code.replace('uv run --project mcp job-agent', str(executable / 'job-agent'))
            subprocess.run(['bash', '-euo', 'pipefail', '-c', installed_code +
                            '\ntest -s "$JOB_AGENT_HOME/dashboard.html"'],
                           cwd=scratch, env=env, check=True, timeout=90)
        artifacts = artifacts_in(scratch / 'dist')
        hashes = {p.name: artifact_hash(p, version) for p in artifacts}
        (args.output / 'dist').mkdir(parents=True)
        for artifact in artifacts:
            shutil.copyfile(artifact, args.output / 'dist' / artifact.name)
    (args.output / 'SHA256SUMS').write_text(''.join(f'{v}  {k}\n' for k, v in hashes.items()))
    (args.output / 'release.json').write_text(json.dumps({
        'tag': args.tag, 'version': version, 'commit': commit, 'sha256': hashes,
        'evidence_date': '2026-12-01', 'offline_package_smoke': 'passed',
        'live_sites': 'not tested', 'independent_rehearsal': 'maintainer must attach before upload',
    }, indent=2) + '\n')


if __name__ == '__main__':
    main()
