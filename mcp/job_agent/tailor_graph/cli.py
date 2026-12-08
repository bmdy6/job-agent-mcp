"""Local CLI review commands. Approval only marks an artifact as deliverable."""
import json


def add_parser(sub):
    parser = sub.add_parser('tailor', help='Generate/review artifacts; explicit deliver preview and confirmation')
    actions = parser.add_subparsers(dest='tailor_action', required=True)
    execute = actions.add_parser('run')
    execute.add_argument('--job-id', type=int, required=True)
    actions.add_parser('list')
    delivery = actions.add_parser('deliver')
    mode = delivery.add_mutually_exclusive_group(required=True)
    mode.add_argument('--id', action='append', dest='ids', help='Approved run ID; repeat for a batch')
    mode.add_argument('--confirm', metavar='TOKEN')
    delivery.add_argument('--database', help='Explicit isolated database required for dry-run')
    delivery.add_argument('--notify', action='store_true', help='Live confirmation only')
    for name in ('approve', 'reject'):
        action = actions.add_parser(name)
        action.add_argument('id')
        if name == 'reject':
            action.add_argument('--feedback', default='')


def run(args):
    from job_agent.config import load_config
    from job_agent.service.read_tools import snapshot
    from job_agent.store.scoring import scores
    from job_agent.tailor_graph import TailorWorkflow
    try:
        config = load_config()
        if args.tailor_action == 'deliver':
            from job_agent.store import SQLiteDeliveryStore
            from job_agent.service.tailor import delivery_preview
            from job_agent.service.deliver import confirm
            if args.ids and args.notify:
                raise ValueError('Preview cannot notify')
            with SQLiteDeliveryStore(args.database, dry_run=config.engine.dry_run) as store:
                if args.ids:
                    print(json.dumps(delivery_preview(store, config, args.ids), ensure_ascii=False))
                else:
                    if not store.get_batch(args.confirm)['greetings'].get('_tailor'):
                        raise ValueError('Tailor batch required')
                    print(confirm(store, config, args.confirm, notify=args.notify))
            return 0
        if args.tailor_action == 'run':
            with snapshot() as store:
                job = store.get_job(args.job_id)
                base = scores(store).get(args.job_id, {}).get('score')
            if job is None:
                raise ValueError('owned_job_not_found')
        with TailorWorkflow(config) as flow:
            if args.tailor_action == 'run':
                result = flow.run(job, base_score=base)
            elif args.tailor_action == 'list':
                result = {'runs': flow.list()}
            elif args.tailor_action == 'approve':
                result = flow.approve(args.id)
            else:
                result = flow.reject(args.id, feedback=args.feedback)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception:
        # Sources, model/provider exceptions and absolute source paths stay private.
        print(json.dumps({'ok': False, 'reason': 'Tailor command failed; check opt-in, truth sources and pending review state locally'}))
        return 1
