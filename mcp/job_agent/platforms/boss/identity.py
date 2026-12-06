"""Durable agency-layout quarantine; no approval or send capability."""
import hashlib
import json

# Bump only after the agency/client chat identity contract is explicitly accepted.
AGENCY_IDENTITY_REVIEW_REVISION = 1
AGENCY_REASON = 'agency_identity_unverified'


def identity_digest(job):
    keys=('platform','platform_job_id','company','title','hr_id','hr_name')
    return hashlib.sha256(json.dumps([job.get(k,'') for k in keys],ensure_ascii=False).encode()).hexdigest()


def agency_evidence(job, detail):
    return json.dumps({'detail':detail,'agency_identity':{
        'identity_digest':identity_digest(job),
        'review_revision':AGENCY_IDENTITY_REVIEW_REVISION}},ensure_ascii=False)


def agency_quarantined(job, detail):
    """Only a known identity/review revision change grants another precheck."""
    try:
        proof=json.loads(detail)['agency_identity']
        digest=proof['identity_digest']; revision=proof['review_revision']
        if (not isinstance(digest,str) or len(digest)!=64
                or any(c not in '0123456789abcdef' for c in digest)
                or type(revision) is not int or not 1<=revision<=AGENCY_IDENTITY_REVIEW_REVISION):
            return True
        return digest==identity_digest(job) and revision==AGENCY_IDENTITY_REVIEW_REVISION
    except (ValueError,TypeError,KeyError):
        return True
