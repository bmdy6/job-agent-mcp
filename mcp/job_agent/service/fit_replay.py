"""Offline eligibility comparison. Never sets up a browser, model or delivery queue."""
import json
from collections import Counter
from job_agent.domain.fit import FitPolicy, screen
from job_agent.engine.tiering import evaluate
from job_agent.store.scoring import scores
from job_agent.store.readonly import snapshot


def compare(store, config, policy):
    native = scores(store)
    current = config.engine
    proposed = current.model_copy(update={'fit': policy})
    for job in store.list_jobs():
        platform = current.platforms.get(job['platform'])
        disabled = 'disabled' if not platform or not platform.enabled else None
        before = disabled or screen(job, current)
        after = disabled or screen(job, proposed)
        score = native.get(job['id'], {}).get('score')
        source = 'native'
        if score is None:
            score = job.get('legacy_score') or None
            source = 'legacy' if score is not None else 'missing'
        tier = evaluate(job, config.tiering, base_score=score)
        yield dict(id=job['id'], before=before, after=after, source=source,
                   match_score=score, tier_score=tier['tier_score'], breakdown=tier['score_breakdown'])


if __name__ == '__main__':
    import sys
    from job_agent.config import load_config
    policy = FitPolicy.model_validate_json(sys.stdin.read())
    with snapshot() as store:
        rows = list(compare(store, load_config(), policy))
    print(json.dumps({'before': Counter(r['before'] or 'pass' for r in rows),
                      'after': Counter(r['after'] or 'pass' for r in rows),
                      'rows': rows}, ensure_ascii=False))
