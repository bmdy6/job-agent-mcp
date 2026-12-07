"""No browser traffic: counters and durable platform lock starvation."""
import json
import unittest
from unittest.mock import patch

import test_monitor
from test_monitor import Source, event
from job_agent.browser.platform_lock import platform_lock
from job_agent.service import heartbeat
from job_agent.store.state import read_run
from job_agent.browser.base import FakePage, FakeSpace
from job_agent.monitor import Monitor, MonitorSettings
from job_agent.platforms.nowcoder.replies import ReplySource
from test_nowcoder_monitor import ROW, PAYLOAD, MSG


class ObservabilityTests(unittest.TestCase):
    setUp=test_monitor.MonitorTests.setUp
    monitor=test_monitor.MonitorTests.monitor

    def test_zero_events_and_filtered_events_have_distinct_counts(self):
        monitor=self.monitor([Source('boss')])
        row=monitor.poll_once()['platforms']['boss']
        self.assertEqual(row['fetched_events'],0)
        self.assertEqual(row['dropped_or_unmatched'],0)
        source=Source('boss',[event(),event(),event(message='bad',job='unmatched')])
        row=self.monitor([source]).poll_once()['platforms']['boss']
        self.assertEqual((row['fetched_events'],row['ingested_events'],row['dropped_or_unmatched']),(3,1,2))
        state=self.store.monitor_state()['boss']['last_poll_summary']
        self.assertEqual(state['fetched_events'],3)
        self.assertEqual(state['listed_conversations'],0)
        self.assertNotIn('原文',json.dumps(state))

    def test_selected_conversation_without_events_is_not_labelled_no_new_messages(self):
        from job_agent.platforms.base import ConversationSummary
        class EmptySelectedSource(Source):
            def fetch(self,space,*,since=None,cursor=None):
                cursor.select(ConversationSummary('synthetic','1',1))
                return []
        row=self.monitor([EmptySelectedSource('boss')]).poll_once()['platforms']['boss']
        self.assertEqual(row['detail'],'已读取会话但无事件')
        self.assertEqual(row['selected'],1)
        self.assertEqual(self.store.monitor_state()['boss']['last_poll_summary']['selected'],1)

    def test_busy_survives_restart_reports_heartbeat_and_clears_after_success(self):
        now=1800000000.
        source=Source('boss')
        cfg=self.config;cfg.daily.enabled=False
        with patch('job_agent.monitor.poller.time.time',return_value=now) as clock, \
             patch('job_agent.config.monitor.in_hours',return_value=True),platform_lock('boss'):
            row=self.monitor([source]).poll_once()['platforms']['boss']
            self.assertFalse(row['busy_starved'])
            self.assertEqual(row['busy_since'],now)
            clock.return_value=now+3600
            row=self.monitor([source]).poll_once()['platforms']['boss']
            self.assertTrue(row['busy_starved'])
            self.assertEqual(row['busy_count'],2)
            self.assertEqual(row['consecutive_failures'],0)
            self.assertEqual(source.calls,[])
            state=self.store.monitor_state()
            self.store.save_run('monitor',dict(state='running',last_success_at=now+3600,platforms=state))
            found=heartbeat.problems(cfg,self.home,now+3600)
            self.assertIn('busy_starved',found['monitor_boss'])
            self.assertTrue(read_run('monitor',self.home)['platforms']['boss']['busy_starved'])
        row=self.monitor([source]).poll_once()['platforms']['boss']
        self.assertFalse(row['busy_starved'])
        self.assertIsNone(row['busy_since'])
        self.assertEqual(row['busy_count'],0)
        self.assertEqual(len(source.calls),1)

    def test_busy_does_not_repeat_lock_attempts_before_normal_cadence(self):
        now=1800000000.
        source=Source('boss');monitor=self.monitor([source])
        with patch('job_agent.monitor.poller.time.time',return_value=now) as clock,platform_lock('boss'):
            monitor.poll_once(scheduled=True)
            clock.return_value+=1
            row=monitor.poll_once(scheduled=True)['platforms']['boss']
            self.assertEqual(row['status'],'not_due')
            self.assertEqual(monitor.state['boss']['busy_count'],1)

    def test_raw_messages_and_parse_failures_survive_zero_parsed_events(self):
        for sender, failures in [(0,0),(999,1)]:
            with self.subTest(sender=sender):
                self.store.save_monitor_conversations('nowcoder',0,[])
                data={**MSG,'data':{'messageList':[{**MSG['data']['messageList'][0],'sender':sender}]}}
                page=FakePage('synthetic',{'nowcoder.guard':{'logged_in':True},
                    'nowcoder.roster':{**PAYLOAD,'data':{**PAYLOAD['data'],'datas':[{**ROW,'unreadCount':1}]}},
                    'nowcoder.messages':data})
                self.browser.spaces['job-agent 监听']=FakeSpace('job-agent 监听',pages=[page])
                monitor=Monitor(self.browser,[ReplySource()],self.store,self.config,
                                MonitorSettings(platforms=['nowcoder']))
                with patch('job_agent.platforms.nowcoder.replies.log.warning'):
                    row=monitor.poll_once()['platforms']['nowcoder']
                self.assertEqual(row['listed_conversations'],1)
                self.assertEqual(row['raw_messages'],1)
                self.assertEqual(row['fetched_events'],0)
                self.assertEqual(row['ingested_events'],0)
                self.assertEqual(row['dropped_or_unmatched'],1)
                self.assertEqual(row['parse_failures'],failures)
                self.assertEqual(row['detail'],'解析或过滤后无事件')
                summary=self.store.monitor_state()['nowcoder']['last_poll_summary']
                self.assertEqual(summary['parse_failures'],failures)
                self.assertNotIn('岗位沟通',str(summary))
