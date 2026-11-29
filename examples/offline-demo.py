"""Run the saved-job workflow with synthetic data in a new temporary home."""
import json
import argparse
import os
from pathlib import Path
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", action="store_true", help="Print a compact shortlist; no private data")
    args = parser.parse_args()
    home = Path(tempfile.mkdtemp(prefix="job-agent-demo-"))
    os.environ["JOB_AGENT_HOME"] = str(home)
    (home / "config.yaml").write_text(
        "collect:\n  keywords: [Agent]\n  cities: [上海]\n"
        "scoring:\n  key_source: env\n  resume_path: $JOB_AGENT_HOME/resume.md\n",
        encoding="utf-8",
    )
    from job_agent.store import Store
    from job_agent.service.read_tools import search_jobs
    from job_agent.service.dashboard import generate

    with Store() as store:
        store.upsert_job(
            platform="boss", platform_job_id="offline-demo",
            title="Agent developer", company="Demo company",
            city="上海", salary="10-20K", jd="Requirements: Python and SQL",
            url="https://example.invalid/job",
        )
    result = search_jobs(query="Agent")
    output = generate(str(home / "dashboard.html"))
    if args.summary:
        item = result["items"][0]
        print("Jobs: " + str(result["total"]))
        print(item["title"])
        print(item["company"] + " · " + item["city"])
        print("Dashboard: " + ("ready" if Path(output).is_file() else "missing"))
        return
    print(json.dumps({"saved_jobs": result["total"], "jobs": [
        {k: item[k] for k in ("title", "company", "city")}
        for item in result["items"]
    ]}, ensure_ascii=False))
    print("Dashboard: " + str(output))
    print("Local dashboard ready: " + str(Path(output).is_file()).lower())


if __name__ == "__main__":
    main()
