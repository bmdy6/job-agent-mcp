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
    build = actions.add_parser('build', help='Assemble one-page resume HTML/PDF/PNG from modular truth blocks')
    build.add_argument('--preset', default='general')
    build.add_argument('--out-dir', required=True)
    build.add_argument('--name', default='resume')
    build.add_argument('--city', default='')
    build.add_argument('--jd-file', default='')
    build.add_argument('--no-preview', action='store_true')
    build.add_argument('--allow-multipage', action='store_true')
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
        if args.tailor_action == 'build':
            from pathlib import Path
            from job_agent.domain.resume_blocks import compose_resume, extract_avatar_data_uri
            from job_agent.service.settings import atomic_write
            from job_agent.tailor_graph.artifacts import export_pdf_and_preview
            from job_agent.tailor_graph.truth import load_truth_blocks, resume_template
            sources = config.tailor.truth_sources
            doc, _ = load_truth_blocks(sources, config.scoring.max_input_chars)
            if doc is None:
                raise ValueError('truth_blocks_not_configured')
            template = resume_template(sources, config.scoring.max_input_chars)
            jd_text = Path(args.jd_file).expanduser().read_text(encoding='utf-8') if args.jd_file else ''
            composed = compose_resume(
                doc,
                preset=args.preset,
                jd=jd_text,
                city=args.city,
                avatar_uri=extract_avatar_data_uri(template),
            )
            out_dir = Path(args.out_dir).expanduser().resolve()
            out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            md_path = out_dir / f'{args.name}.md'
            html_path = out_dir / f'{args.name}.html'
            atomic_write(md_path, composed.markdown.encode('utf-8'))
            atomic_write(html_path, composed.html.encode('utf-8'))
            pdf, pages, png = export_pdf_and_preview(
                html_path,
                export_preview=not args.no_preview,
                single_page_required=not args.allow_multipage,
            )
            print(json.dumps({
                'ok': True,
                'preset': composed.preset,
                'selected_skills': list(composed.selected_skills),
                'selected_block_ids': list(composed.selected_block_ids),
                'markdown': str(md_path),
                'html': str(html_path),
                'pdf': str(html_path.with_suffix('.pdf')) if pdf is not None else '',
                'pdf_pages': pages,
                'preview_png': str(out_dir / f'{args.name}-preview.png') if png is not None else '',
            }, ensure_ascii=False))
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
