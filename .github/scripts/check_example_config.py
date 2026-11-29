"""Parse the public example with the production loader, using only a temp home."""
import os
from pathlib import Path
import shutil
import tempfile

with tempfile.TemporaryDirectory(prefix='job-agent-config-ci-') as home:
    os.environ['JOB_AGENT_TESTING'] = '1'
    os.environ['JOB_AGENT_HOME'] = home
    shutil.copyfile(Path(__file__).resolve().parents[2] / 'config.example.yaml', Path(home) / 'config.yaml')
    from job_agent.config import load_config
    load_config()
print('Public example configuration loads in an isolated temporary home.')
