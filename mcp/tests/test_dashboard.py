from state_helpers import read_state_file, write_state_file
"""Offline dashboard: actual SQLite snapshots, privacy and shared metric contracts."""
import asyncio
from datetime import datetime
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from job_agent.config import load_config
from job_agent.store import Store
from job_agent.store.signals import save_classification
from job_agent.service import read_tools
from job_agent.service.dashboard import collect, generate
from job_agent.dashboard_html import render

NOW = datetime(2026, 11, 26, 12, tzinfo=ZoneInfo('Asia/Shanghai'))


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.remote_assets = []
        self.metrics = {}
        self.metric = None
        self.div_depth = 0
        self.metrics_depth = None
        self.heading_in_metrics = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'div':
            self.div_depth += 1
            if attrs.get('class') == 'metrics':
                self.metrics_depth = self.div_depth
        if tag == 'h2' and self.metrics_depth is not None:
            self.heading_in_metrics = True
        if 'data-metric' in attrs:
            self.metric = attrs['data-metric']
        for name in ('href', 'src', 'action', 'poster', 'srcset'):
            if name in attrs:
                if tag == 'a' and name == 'href':
                    self.links.append(attrs[name])
                else:
                    self.remote_assets.append(attrs[name])

    def handle_endtag(self, tag):
        if tag == 'div':
            if self.div_depth == self.metrics_depth:
                self.metrics_depth = None
            self.div_depth -= 1
        if tag == 'strong':
            self.metric = None

    def handle_data(self, data):
        if self.metric:
            self.metrics[self.metric] = data


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'JOB_AGENT_HOME': str(self.home)}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        (self.home / 'config.yaml').write_text('engine:\n  backend: own\n  timezone: Asia/Shanghai\n  platforms:\n    boss:\n      daily_limit: 7\n')
        with Store() as store:
            self.a = store.upsert_job(platform='boss', platform_job_id='a', company='甲 公司', title='<工程师>', url='https://example.invalid/job', salary='20-30K', city='上海')
            self.b = store.upsert_job(platform='zhilian', platform_job_id='b', company='乙公司', legacy_status='sent')
            self.old = store.upsert_job(platform='liepin', platform_job_id='old', company='旧公司', legacy_status='sent')
            self.bad = store.upsert_job(platform='51job', platform_job_id='bad', company='失败公司', url='javascript:alert(1)')
            store.record_delivery(self.a, status='sent', greeting='您好', created_at='2026-11-25T16:01:00Z')
            store.record_delivery(self.a, status='sent', greeting='您好', created_at='2026-11-26T01:00:00Z')
            store.record_delivery(self.b, status='sent', kind='legacy_event', created_at='2026-11-25T15:59:00Z')
            store.record_delivery(self.bad, status='unverified', created_at='2026-11-26T00:00:00Z')
            for i in range(2):
                reply = store.add_reply(self.a, message_id=f'in{i}', direction='inbound', body='面试' + '字' * 38 + '私密后缀<script>alert(1)</script>', occurred_at=f'2026-11-26T0{i+2}:00:00Z', chat_url='https://example.invalid/chat')
                save_classification(store, reply, dict(category='interview', confidence=1, source='rule', time_text='明天', form='online'))
            store.add_reply(self.a, message_id='out', direction='outbound', body='OUTBOUND_SECRET')
            store.add_reply(self.b, message_id='system', direction='system', body='SYSTEM_SECRET')
            store.add_reply(self.b, message_id='synthetic', direction='inbound', body='SYNTHETIC_SECRET', id_origin='source_history')
            store.pause_platform('boss', 'risk_control')
            store.connection.execute('INSERT INTO delivery_attempts VALUES(?,?)', (self.a, NOW.timestamp() - 300))
            store.connection.execute('CREATE TABLE operation_rate(platform TEXT,scope TEXT,at REAL)')
            store.connection.execute('INSERT INTO operation_rate VALUES(?,?,?)', ('boss', 'delivery', NOW.timestamp() - 300))
        write_state_file(self.home / 'monitor-runtime.json', json.dumps({'state': 'running', 'last_poll_at': NOW.timestamp(), 'last_success_at': NOW.timestamp(), 'result': {'platforms': {'boss': {'status': 'risk_control_paused', 'reason_code': 'risk_control', 'stage': 'fetch'}, 'zhilian': {'status': 'login_paused', 'reason_code': 'login_required'}}}}))

    def data(self):
        with read_tools.snapshot() as store:
            return collect(store, load_config(), self.home, now=NOW)

    def test_cli_forwards_explicit_redaction(self):
        from job_agent.cli import main
        with patch('job_agent.service.dashboard.generate', return_value='demo.html') as export, patch('builtins.print'):
            self.assertEqual(main(['dashboard', '--redact', '--out', 'demo.html']), 0)
            export.assert_called_once_with('demo.html', redact=True)

    def test_population_is_built_once_per_dashboard(self):
        with patch.object(read_tools, 'funnel_population', wraps=read_tools.funnel_population) as population:
            data = self.data()
        population.assert_called_once()
        self.assertEqual(data['funnel']['total'], read_tools.funnel_stats()['total'])

    def test_public_demo_masks_all_visible_identity_and_preserves_input(self):
        data = self.data()
        private = render(data)
        public = render(data, redact=True)
        for secret in ('甲 公司', '乙公司', '旧公司', '失败公司', '&lt;工程师&gt;',
                       'https://example.invalid', '面试字'):
            self.assertNotIn(secret, public)
        self.assertEqual(Document(public).links, [])
        self.assertIn('公开演示 · 已脱敏', public)
        self.assertEqual(Document(private).metrics, Document(public).metrics)
        self.assertEqual(render(data), private)
        output = generate(self.home / 'public.html', now=NOW, redact=True)
        self.assertEqual(Path(output).read_text(), public)

    def test_action_center_precedes_metrics_and_diagnostics_are_collapsed(self):
        html = render(self.data())
        self.assertLess(html.index('行动中心'), html.index('class="metrics"'))
        self.assertIn('job-agent resume-platform boss', html)
        self.assertIn('job-agent doctor --live-probe --platform zhilian', html)
        for title in ('自动运维', '招呼语版本效果', '模型调用与费用'):
            self.assertIn('<details><summary>' + title + '</summary>', html)

    def test_metrics_share_funnel_and_greeting_contract(self):
        data = self.data()
        expected = read_tools.funnel_stats()
        self.assertEqual(data['funnel']['total'], expected['total'])
        self.assertEqual(data['greetings'], expected['greeting_stats'])
        self.assertEqual(data['companies'], 3)
        self.assertEqual(data['today'], 1)
        doc = Document(render(data))
        self.assertEqual(doc.metrics, dict(applied='3', companies='3', today='1', replied='1', interview_invited='1', reply_rate='33.3%'))
        self.assertEqual(data['undated']['applied'], 1)
        self.assertEqual(sum(r['replied'] for r in data['trend']), 1)
        self.assertEqual(len(data['trend']), 14 * 4)
        self.assertEqual(data['platforms'][0]['used'], 1)
        self.assertEqual(data['platforms'][0]['limit'], 7)
        self.assertEqual(data['platforms'][0]['pause'], 'risk_control')
        self.assertEqual(data['platforms'][1]['pause'], 'login_required')
        self.assertEqual(data['heartbeat'], {})

    def test_private_offline_escaped_document_and_readonly_snapshot(self):
        path = self.home / 'jobs.sqlite3'
        before = path.read_bytes()
        with patch('socket.create_connection', side_effect=AssertionError('offline only')):
            output = generate(self.home / 'nested' / 'report.html', now=NOW)
        self.assertEqual(path.read_bytes(), before)
        html = Path(output).read_text()
        doc = Document(html)
        self.assertFalse(doc.heading_in_metrics, 'Content sections must be outside the metric grid')
        self.assertEqual(doc.div_depth, 0, 'HTML divs must be balanced')
        self.assertEqual(doc.remote_assets, [])
        self.assertTrue(set(doc.links) <= {'https://example.invalid/job', 'https://example.invalid/chat'})
        self.assertNotIn('url(', html)
        self.assertNotIn('<script', html)
        for secret in ('私密后缀', 'OUTBOUND_SECRET', 'SYSTEM_SECRET', 'SYNTHETIC_SECRET', 'javascript:'):
            self.assertNotIn(secret, html)
        self.assertIn('&lt;工程师&gt;', html)
        self.assertIn('沟通回执', html)
        self.assertIn('面试邀约', html)
        self.assertIn('样本不足', html)
        self.assertEqual(Path(output).stat().st_mode & 0o777, 0o600)
        with read_tools.snapshot() as store:
            with self.assertRaises(sqlite3.OperationalError):
                store.connection.execute("DELETE FROM jobs")

    def test_output_cannot_overwrite_inputs_missing_db_never_created(self):
        for filename in ('jobs.sqlite3', 'config.yaml', 'monitor-runtime.json'):
            with self.assertRaises(ValueError):
                generate(self.home / filename)
        alias = self.home / 'alias.html'
        alias.hardlink_to(self.home / 'jobs.sqlite3')
        with self.assertRaises(ValueError):
            generate(alias)
        (self.home / 'jobs.sqlite3').unlink()
        with self.assertRaises(sqlite3.OperationalError):
            generate()
        self.assertFalse((self.home / 'jobs.sqlite3').exists())
        self.assertFalse((self.home / 'dashboard.html').exists())

    def test_empty_database_and_missing_runtime(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'JOB_AGENT_HOME': tmp}):
            with Store():
                pass
            output = generate(now=NOW)
            html = Path(output).read_text()
            doc = Document(html)
            self.assertEqual(doc.metrics['applied'], '0')
            self.assertEqual(doc.metrics['reply_rate'], '—')
            self.assertIn('暂无投递记录', html)
            self.assertIn('暂无 HR 回复', html)
            self.assertIn('monitor_missing', html)
            self.assertIn('First run', html)
            for command in ('job-agent doctor --pretty', 'job-agent collect --once --dry-run --platform boss', 'job-agent status'):
                self.assertIn(command, html)

    def test_local_events_and_prior_invitation_still_share_funnel_population(self):
        with Store() as store:
            # A later uncertain queue result must not erase an existing invitation.
            store.connection.execute("INSERT INTO delivery_queue(job_id,status) VALUES(?,'unverified')", (self.a,))
            store.record_delivery(self.a, status='unverified', created_at='2026-11-26T04:00:00Z')
            ident = store.upsert_job(platform='boss', platform_job_id='manual', company='甲 公司')
            event = dict(job_id=str(ident), event='manual_applied', time='2026-11-25T16:00:00Z', platform='boss')
            for i in range(2):
                store.connection.execute('INSERT INTO source_history VALUES(?,?,?,?,?)',
                    (f'manual-{i}',ident,'job_agent_application_event',json.dumps(event),event['time']))
        data = self.data()
        self.assertEqual(data['funnel']['total'], read_tools.funnel_stats()['total'])
        self.assertEqual(data['funnel']['total']['applied'], 4)
        self.assertEqual(data['funnel']['total']['interview_invited'], 1)
        self.assertEqual(data['companies'], 3)
        self.assertEqual(data['today'], 2)
        item = next(r for r in data['deliveries'] if r['job']['id'] == str(ident))
        self.assertEqual(item['status'], 'recorded_applied')
        self.assertEqual(sum(r['applied'] for r in data['trend']), 3)

    def test_quota_uses_rate_policy_and_monitor_recovery(self):
        config = load_config()
        config.engine.platforms['boss'].rate.daily_limit = 11
        config.engine.platforms['boss'].rate.timezone = 'UTC'
        with Store() as store:
            # UTC yesterday, although it is today in Shanghai.
            store.connection.execute('INSERT INTO delivery_attempts VALUES(?,?)',
                (self.a, datetime.fromisoformat('2026-11-25T16:00:00+00:00').timestamp()))
            store.connection.execute("INSERT INTO operation_rate VALUES('boss','delivery',?)", (NOW.timestamp()-60,))
        write_state_file(self.home/'monitor-runtime.json', json.dumps({'state':'running','last_poll_at':NOW.timestamp()-3600,
            'result':{'platforms':{'boss':{'status':'ok','stage':'complete','reason_code':'ok'}}}}))
        with read_tools.snapshot() as store:
            data = collect(store, config, self.home, now=NOW)
        self.assertEqual(data['platforms'][0]['limit'], 11)
        self.assertEqual(data['platforms'][0]['used'], 2)
        self.assertEqual(data['platforms'][0]['pause'], 'risk_control')
        self.assertIn('monitor_stale', data['heartbeat'])

    def test_legacy_snapshot_time_is_never_used_as_send_date(self):
        with Store() as store:
            store.record_delivery(self.old, status='sent', kind='legacy_snapshot', created_at=NOW.isoformat())
        data = self.data()
        self.assertEqual(data['today'], 1)
        self.assertEqual(data['undated']['applied'], 1)
        item = next(r for r in data['deliveries'] if r['job']['id'] == str(self.old))
        self.assertIsNone(item['time'])

    def test_schema_mismatch_and_symlink_cannot_damage_inputs(self):
        output = self.home/'alias.html'
        output.symlink_to(self.home/'config.yaml')
        with self.assertRaises(ValueError):
            generate(output)
        with sqlite3.connect(self.home/'jobs.sqlite3') as db:
            db.execute('PRAGMA user_version=999')
        with self.assertRaises(ValueError):
            generate()
        self.assertFalse((self.home/'dashboard.html').exists())

    def test_mcp_stdio_returns_generated_path_without_http(self):
        import sys
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def run():
            params = StdioServerParameters(command=sys.executable,
                args=['-m', 'job_agent.server'], env=dict(os.environ))
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    tool = next(t for t in (await client.list_tools()).tools if t.name == 'dashboard')
                    self.assertFalse(tool.annotations.readOnlyHint)
                    self.assertFalse(tool.annotations.openWorldHint)
                    response = await client.call_tool('dashboard', {'out':str(self.home/'stdio.html')})
                    self.assertFalse(response.isError)
                    return response.structuredContent
        result = asyncio.run(run())
        self.assertTrue(Path(result['path']).is_file())
        self.assertEqual(Path(result['path']).name, 'stdio.html')

    def test_cli_and_mcp_generate_local_file(self):
        import job_agent.cli as cli
        import job_agent.server as server
        with patch('job_agent.cli._setup_logging') as logging_setup, patch('builtins.print') as output:
            self.assertEqual(cli.main(['dashboard', '--out', str(self.home / 'cli.html')]), 0)
            logging_setup.assert_not_called()
        self.assertEqual(json.loads(output.call_args.args[0])['path'], str(self.home / 'cli.html'))
        result = asyncio.run(server.mcp.call_tool('dashboard', {}))[1]
        self.assertEqual(result['path'], str((self.home / 'dashboard.html').resolve()))
        self.assertTrue(Path(result['path']).is_file())

    def test_extended_dashboard_pending_categories_roles_and_ops(self):
        with Store() as store:
            for message_id, body in [('reject1','经验不足'), ('reject2','经验不足')]:
                reply = store.add_reply(self.b, message_id=message_id, direction='inbound', body=body,
                                        occurred_at='2026-11-26T03:00:00Z')
                save_classification(store, reply, dict(category='rejection', confidence=1, source='rule',time_text='',form='unknown'))
            store.upsert_job(platform='boss', platform_job_id='legacy_rejection', legacy_status='rejected')
            store.add_reply(self.a, message_id='answered', direction='outbound', body='SECRET_ANSWER', occurred_at='2026-11-26T04:00:00Z')
            question = store.add_reply(self.bad, message_id='ask', direction='inbound', body='请回答以下问题，经验不足不符合要求' + '字'*40 + 'PRIVATE_TAIL', occurred_at='2026-11-26T04:00:01Z')
            save_classification(store, question, dict(category='rejection', confidence=1,source='rule',time_text='',form='unknown'))
            store.save_run('ops_check', dict(started_at=NOW.timestamp(), deployment_health='healthy', database_check='ok',
                problems=[dict(platform='boss',reason_code='browser_error',count=3,user_required=False,body='PRIVATE_OPS_BODY')]))
            store.save_run('ops_state', dict(items={'id':dict(phase='queued',task='PRIVATE_TASK')}))
        with patch('job_agent.ops.replies.suggest', side_effect=AssertionError('dashboard cannot suggest replies')):
            data = self.data()
            html = render(data)
        self.assertEqual(data['reply_details']['categories']['rejection'], 1)
        self.assertEqual(data['reply_details']['categories']['interview'], 1)
        self.assertEqual(data['reply_details']['categories']['question'], 1)
        self.assertEqual(data['reply_details']['pending'][0]['category'], 'question')
        self.assertEqual(data['reply_details']['rejections'], {'experience': 1, 'unknown': 1})
        self.assertEqual(data['reply_details']['pending_count'], 1)
        self.assertEqual(data['reply_details']['invitations'][0]['company'], '甲 公司')
        self.assertEqual(data['reply_details']['invitation_count'], 1)
        self.assertEqual(sum(r['applied'] for r in data['roles']), data['funnel']['total']['applied'])
        self.assertEqual(data['selection']['采集总数'], 5)
        self.assertEqual(data['ops']['phases'], {'queued':1})
        for secret in ('PRIVATE_TAIL','SECRET_ANSWER','PRIVATE_OPS_BODY','PRIVATE_TASK'):
            self.assertNotIn(secret, html)
        self.assertGreater(html.index('自动运维'), html.index('招呼语版本效果'))

    def test_complete_funnel_and_platform_rate_are_independent_of_greeting_cohorts(self):
        with Store() as store:
            ident = store.upsert_job(platform='boss', platform_job_id='second-sent', title='工程师')
            store.record_delivery(ident, status='sent', greeting='不同版本的招呼语', created_at='2026-11-26T04:00:00Z')
        data = self.data()
        html = render(data)
        self.assertEqual(len([g for g in data['greetings']['platform_groups'] if g['platform']=='boss']), 2)
        funnel = html.split('<h2>全量求职漏斗</h2>', 1)[1].split('<h3>各平台投递与回复率</h3>', 1)[0]
        ordered = [funnel.index(f'<td>{label}</td>') for label in ('采集总数','初筛通过','AI评分','人工确认','投递','回复','面试邀约')]
        self.assertEqual(ordered, sorted(ordered))
        platform_table = html.split('<h3>各平台投递与回复率</h3>', 1)[1].split('</table>', 1)[0]
        self.assertIn('<tr><td>BOSS</td><td>2</td><td>1</td><td>1</td><td>50.0%</td></tr>', platform_table)
        self.assertIn('<tr><td>前程无忧</td><td>0</td><td>0</td><td>0</td><td>—</td></tr>', platform_table)

    def test_bottom_ops_receipts_counts_and_deployment(self):
        previous_sha = 'a'*40
        deployed_sha = 'b'*40
        pending_sha = 'c'*40
        with Store() as store:
            store.add_reply(self.bad, message_id='needs-answer', direction='inbound', body='请回答以下问题', occurred_at=NOW.isoformat())
            store.save_run('ops_check', dict(started_at=NOW.timestamp(), deployment_health='healthy',
                database_check='ok', platforms=[dict(platform='boss', sent=3, unknown=2, failed=1,
                    attempts=6, disabled_reason='PRIVATE_DISABLED_REASON')]))
            store.save_run('ops_state', dict(items={
                'active':dict(issue=41,pr=42,phase='awaiting_pr',task='PRIVATE_TASK'),
                'previous':dict(issue=11,pr=12,phase='resolved',merge_sha=previous_sha,deployed_at=NOW.timestamp()-200),
                'deployed':dict(issue=21,pr=22,phase='resolved',merge_sha=deployed_sha,deployed_at=NOW.timestamp()-100),
                'pending':dict(issue=51,pr=52,phase='deploying',merge_sha=pending_sha,deployed_at=NOW.timestamp()-50)},
                local_prs={'42':dict(phase='ready',task='PRIVATE_LOCAL_TASK'), '90':dict(phase='repairing'),
                    '12':dict(phase='ready'),'not-a-number':dict(phase='ready')},
                auto_merges={pending_sha:dict(merged_at=NOW.timestamp()-10)}))
        data = self.data()
        ops = data['ops']
        self.assertEqual(ops['counts'], [dict(platform='boss', sent=3, unknown=2, failed=1)])
        self.assertEqual(ops['deployed_sha'], deployed_sha)
        self.assertEqual(ops['task_count'],3)
        self.assertEqual(ops['tasks'][1],dict(issue=41,pr=42,phase='awaiting_pr',local_phase='ready'))
        self.assertEqual(ops['tasks'][2],dict(issue=None,pr=90,phase=None,local_phase='repairing'))
        html = render(data)
        before_ops, bottom = html.split('<h2>自动运维</h2>',1)
        self.assertIn('今日投递自检', bottom)
        self.assertIn('2026-11-26 12:00', bottom)
        self.assertIn(deployed_sha,bottom)
        self.assertNotIn(pending_sha,bottom)
        self.assertIn('<tr><td>BOSS</td><td>3</td><td>2</td><td>1</td></tr>',bottom)
        self.assertIn(f'<tr><td>{"#" + str(41)}</td><td>{"#" + str(42)}</td><td>awaiting_pr</td><td>ready</td></tr>',bottom)
        self.assertIn('待本人回复 1',bottom)
        self.assertNotIn('各平台状态',before_ops)
        self.assertNotIn('心跳状态',before_ops)
        self.assertIn('各平台状态',bottom)
        self.assertIn('心跳状态',bottom)
        self.assertIn('招呼语版本效果',before_ops)
        for value in ('PRIVATE_TASK','PRIVATE_LOCAL_TASK','PRIVATE_DISABLED_REASON','<td>' + '#' + str(12) + '</td>'):
            self.assertNotIn(value,bottom)
        data['now'] = NOW.replace(day=27)
        stale = render(data).split('<h2>自动运维</h2>',1)[1]
        self.assertIn('上次投递自检（日期见上）',stale)
        self.assertNotIn('今日投递自检',stale)
        self.assertIn('2026-11-26 12:00',stale)

    def test_role_types_merge_titles_and_preserve_application_denominator(self):
        with Store() as store:
            first = store.upsert_job(platform='boss', platform_job_id='ai-first', title='AI应用开发工程师')
            second = store.upsert_job(platform='boss', platform_job_id='ai-second', title='Agent开发工程师')
            store.record_delivery(first, status='sent', created_at=NOW.isoformat())
            store.record_delivery(second, status='sent', created_at=NOW.isoformat())
            store.add_reply(first, message_id='reply-ai', direction='inbound', body='请提供简历', occurred_at=NOW.isoformat())
        data = self.data()
        roles = {r['role']:r for r in data['roles']}
        self.assertEqual(roles['AI 应用 / Agent / LLM'], dict(role='AI 应用 / Agent / LLM', applied=2,replied=1,rate=0.5))
        self.assertIn('其他岗位', roles)
        self.assertIn('未知岗位', roles)
        self.assertEqual(sum(r['applied'] for r in roles.values()), data['funnel']['total']['applied'])
        self.assertIn('<h2>各岗位类型回复率</h2>',render(data))

    def test_last_successful_deployment_survives_new_merge_on_same_item(self):
        successful = 'd'*40
        later_merge = 'e'*40
        earlier = NOW.timestamp()-100
        with Store() as store:
            store.save_run('ops_check',dict(started_at=NOW.timestamp(),deployment_health='failed'))
            for phase in ('deploying','held'):
                store.save_run('ops_state',dict(items={'same':dict(phase=phase, merge_sha=later_merge,
                    deployed_at=earlier, last_failure='deployment_failed')},
                    auto_merges={later_merge:dict(merged_at=NOW.timestamp()-50)},
                    last_deployment=dict(sha=successful,deployed_at=earlier,health='healthy')),
                    run_id='ops:state')
                with self.subTest(phase=phase):
                    data = self.data()
                    self.assertEqual(data['ops']['deployed_sha'],successful)
                    self.assertEqual(data['ops']['deployed_at'].timestamp(),earlier)
                    self.assertEqual(data['ops']['deployment'],'failed')
                    bottom = render(data).split('<h2>自动运维</h2>',1)[1]
                    self.assertIn(successful,bottom)
                    self.assertNotIn(later_merge,bottom)
                    self.assertIn('自检部署状态 failed',bottom)
