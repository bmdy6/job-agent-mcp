"""Narrow CLI dispatch, kept outside the shared main command implementation."""
import json
import os
import re
import time
from job_agent.config import load_config, job_agent_home
from job_agent.store import Store
from job_agent.ops.check import render
from job_agent.ops.controller import lock, run_check, reminder, poll, drain, Controller


def add_parser(sub):
    parser=sub.add_parser('ops',help='Deterministic self-check and local repair controller')
    action=parser.add_subparsers(dest='ops_action',required=True)
    check=action.add_parser('check')
    check.add_argument('--no-push',action='store_true')
    action.add_parser('poll')
    action.add_parser('replies')
    action.add_parser('status')
    action.add_parser('reconcile-uncertain', help='Reconcile trusted existing effects using GET only; never retry mutations')
    release=action.add_parser('release-local-pr',help='Archive a held receipt after verifying the old worker stopped')
    release.add_argument('number',type=int)
    release.add_argument('--head',required=True)
    release.add_argument('--confirm-worker-stopped',action='store_true',required=True)
    ledger=action.add_parser('incidents')
    ledger.add_argument('--owner',choices=['auto-ops','codex-deep','user'])
    ledger.add_argument('--open',action='store_true',dest='opened')


def run(args):
    config=load_config(); home=job_agent_home()
    exit_code=0
    with lock(home) as acquired:
        if not acquired:
            if args.ops_action=='reconcile-uncertain':
                print(json.dumps({'status':'held','reason':'controller_busy'}))
                return os.EX_TEMPFAIL
            return 0
        with Store(home/'jobs.sqlite3') as store:
            at=time.time()
            if args.ops_action=='release-local-pr':
                if args.number<1 or not re.fullmatch('[a-f0-9]{40}',args.head):
                    raise ValueError('Expected positive PR number and full stored head SHA')
                Controller(store,config,home).release_local_receipt(args.number,args.head)
                print(json.dumps({'status':'released','number':args.number}))
                return 0
            if args.ops_action=='reconcile-uncertain':
                result=Controller(store,config,home).reconcile_uncertain(at)
                print(json.dumps(result))
                return os.EX_TEMPFAIL if result['status'] in ('partial','held') else 0
            if args.ops_action=='incidents':
                from job_agent.ops import incidents
                from job_agent.ops.controller import state
                from job_agent.textfmt import table
                rows=incidents.rows(state(store),args.owner,args.opened)
                print('\n'.join(table(['指纹','负责人','状态','平台','原因码','次数','Issue','Issue 归属核对','PR'],
                    [(r['fingerprint'],r['owner'],r['status'],r['platform'],r['reason_code'],str(r['count']),
                      f"{r['issue_repository'] or '?'}#{r['issue']}" if r['issue'] else '-',
                      r['issue_binding_error'] or '-',str(r['pr'] or '-')) for r in rows])))
                return 0
            if args.ops_action=='check':
                report=run_check(store,config,home,at,push=not args.no_push)
                print(render(report))
                if config.ops.enabled: Controller(store,config,home).tick(at,report)
            elif args.ops_action=='replies':
                from job_agent.ops.replies import pending,render as reply_table
                rows=pending(store,config)
                print(reply_table(rows))
                reminder(store,config,at)
            elif args.ops_action=='poll':
                result=poll(store,config,home,at)
                if result['status']=='partial': exit_code=os.EX_TEMPFAIL
                if os.environ.get('JOB_AGENT_OPS_SCHEDULED')!='1':
                    print(json.dumps(result))
            else:
                from job_agent.ops.controller import state
                # Never print private paths, subprocess logs or freeform API responses.
                data=state(store)
                output={fp:{k:i[k] for k in ('phase','failed_repairs','attempts','issue','issue_repository','issue_binding_error','pr','gate','merge_sha','remote_error','reconciliation','released_sha') if k in i}
                        for fp,i in data['items'].items()}
                output['last_remote_pass']=data.get('last_remote_pass',{})
                output['local_prs']={key:{k:v[k] for k in ('phase','head','base','rounds','ci','review','repository','repository_unverified') if k in v}
                                     for key,v in data.get('local_prs',{}).items()}
                for fp, item in data['items'].items():
                    if 'linear_sync' in item:
                        output[fp]['linear_sync'] = item['linear_sync']['status']
                print(json.dumps(output))
            if not (args.ops_action=='check' and args.no_push): drain(store,config)
    return exit_code
