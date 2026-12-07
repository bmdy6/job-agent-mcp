"""Synthetic offline history: more than one page, overlap, bounds and isolation."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from job_agent.browser.base import FakePage, FakeSpace
from job_agent.monitor.delta import ConversationCursor
from job_agent.monitor.repository import ingest
from job_agent.platforms.nowcoder import messages as nc
from job_agent.platforms.maimai import messages as mm
from job_agent.platforms.nowcoder.pages import Unverified as NCUnverified
from job_agent.platforms.maimai.pages import Unverified as MMUnverified
from job_agent.platforms.nowcoder.replies import ReplySource as NCSource
from job_agent.platforms.maimai.replies import ReplySource as MMSource
from job_agent.store import SQLiteDeliveryStore


class PaginationTests(unittest.TestCase):
    def case(self, platform, count, previous=None, overlap=False, bad=False, repeated=False):
        size = 20 if platform == 'nowcoder' else 10
        latest = count
        row = ({'id':42,'jobId':2,'hrId':3,'latestMsg':{'id':latest,'createTime':count*1000},'unreadCount':1}
               if platform == 'nowcoder' else {'id':42,'badge':1,'status_timestamp':count,
                   'latest_dialog':{'id':latest},'u2':{'company':'Fixture','position':'HR'}})
        roster = ({'status':200,'code':0,'data':{'datas':[row],'totalCount':1,'totalPage':1}}
                  if platform == 'nowcoder' else {'status':200,'result':'ok','messages':[row],'count':1,'hasmore':0})
        anchors=[]
        def evaluate(script):
            if '.guard' in script:return {'logged_in':True}
            if '.chat_ready' in script:return {'observed':True}
            if '.roster' in script:return roster
            import re
            anchor = int(re.search(r'preId=(\d+)',script).group(1) if platform == 'nowcoder'
                         else re.search(r"set\('before_did','(\d+)'\)",script).group(1))
            anchors.append(anchor)
            end = count if repeated or anchor == 0 else anchor-1
            if overlap and anchor and not repeated:end = anchor
            ids = range(end,max(0,end-size),-1)
            items = ([{'id':i,'conversationId':43 if bad and anchor else 42,'sender':3,
                       'createTime':i*1000,'content':'synthetic'} for i in ids]
                     if platform == 'nowcoder' else [{'id':i,'mid':43 if bad and anchor else 42,
                         'type':123,'is_me':0,'crtimestamp':i,'text':'synthetic'} for i in ids])
            return ({'status':200,'code':0,'owner_id':5,'conversation_id':'42','data':{'messageList':items}}
                    if platform == 'nowcoder' else {'status':200,'result':'ok','dialogues':items})
        page=FakePage('synthetic');page.evaluate=Mock(side_effect=evaluate)
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        store=SQLiteDeliveryStore(Path(temp.name)/'db');self.addCleanup(store.close)
        store.save_monitor_conversations(platform,0,[])
        if previous:
            from job_agent.platforms.base import ConversationSummary
            store.save_monitor_conversations(platform,0,[ConversationSummary('42',str(previous),0)])
        cursor=ConversationCursor(store,platform,24)
        source=NCSource() if platform == 'nowcoder' else MMSource()
        return source, FakeSpace('synthetic',pages=[page]), cursor, store, anchors, page

    def test_multi_page_ingestion_overlap_dedup_and_watermark(self):
        for platform,count,previous in [('nowcoder',48,5),('maimai',27,3)]:
            for overlap in (False,True):
                with self.subTest(platform=platform,overlap=overlap):
                    source,space,cursor,store,anchors,page=self.case(platform,count,previous,overlap)
                    events=source.fetch(space,since=0,cursor=cursor)
                    ingest(store,platform,events,cursor=cursor)
                    ids={r['message_id'] for r in store.list_replies()}
                    # Includes the already seen boundary; persistence dedup remains authoritative.
                    self.assertTrue({f'42:{i}' for i in range(previous+1,count+1)} <= ids)
                    self.assertEqual(len(ids),len(store.list_replies()))
                    self.assertGreater(len(anchors),1)
                    self.assertEqual(store.monitor_conversations(platform)['42']['last_message_id'],str(count))
                    self.assertEqual(ingest(store,platform,events),0)
                    self.assertTrue(page.closed)

    def test_seen_watermark_stops_full_page_without_extra_request(self):
        for platform,count,previous in [('nowcoder',60,45),('maimai',30,25)]:
            source,space,cursor,store,anchors,_=self.case(platform,count,previous)
            source.fetch(space,since=0,cursor=cursor)
            self.assertEqual(len(anchors),1)

    def test_full_last_page_then_empty_and_watermark_on_fifth_page(self):
        for platform,size in [('nowcoder',20),('maimai',10)]:
            source,space,cursor,store,anchors,_=self.case(platform,size*2)
            self.assertEqual(len(source.fetch(space,since=0,cursor=cursor)),size*2)
            self.assertEqual(len(anchors),3)
            source,space,cursor,store,anchors,_=self.case(platform,size*5,previous=2)
            source.fetch(space,since=0,cursor=cursor)
            self.assertEqual(len(anchors),5)
            self.assertIn('42',cursor.pending)

    def test_api_failure_on_later_page_never_acknowledges(self):
        from job_agent.browser.base import RiskControl
        from job_agent.platforms.maimai.pages import LoginRequired
        for platform,count,error in [('nowcoder',45,RiskControl),('maimai',23,LoginRequired)]:
            source,space,cursor,store,anchors,page=self.case(platform,count)
            evaluate=page.evaluate.side_effect
            def fail_later(script):
                if '.messages' in script and anchors:
                    return {'status':200,'code':1125} if platform == 'nowcoder' else {'status':401}
                return evaluate(script)
            page.evaluate.side_effect=fail_later
            with self.assertRaises(error):source.fetch(space,since=0,cursor=cursor)
            self.assertNotIn('42',cursor.pending)
            self.assertTrue(page.closed)

    def test_exhaustion_and_backfill_boundary(self):
        for platform,count in [('nowcoder',45),('maimai',23)]:
            source,space,cursor,store,anchors,_=self.case(platform,count)
            self.assertEqual(len(source.fetch(space,since=0,cursor=cursor)),count)
            self.assertEqual(len(anchors),3)
            source,space,cursor,store,anchors,_=self.case(platform,count)
            events=source.fetch(space,since=count-5,cursor=cursor)
            self.assertEqual(len(events),5)
            self.assertEqual(len(anchors),1)

    def test_repeated_page_or_limit_never_acknowledges_partial_history(self):
        for platform,count in [('nowcoder',150),('maimai',80)]:
            for repeated in (False,True):
                source,space,cursor,store,anchors,page=self.case(platform,count,repeated=repeated)
                with self.subTest(platform=platform,repeated=repeated),self.assertRaises(NCUnverified if platform == 'nowcoder' else MMUnverified):
                    source.fetch(space,since=0,cursor=cursor)
                self.assertNotIn('42',cursor.pending)
                self.assertLessEqual(len(anchors),5)
                self.assertTrue(page.closed)

    def test_later_page_cross_conversation_never_acknowledges(self):
        for platform,count in [('nowcoder',45),('maimai',23)]:
            source,space,cursor,store,anchors,page=self.case(platform,count,bad=True)
            if platform == 'nowcoder':
                with self.assertLogs('job_agent.platforms.nowcoder.replies',level='WARNING'):
                    self.assertEqual(source.fetch(space,since=0,cursor=cursor),[])
            else:
                with self.assertRaises(MMUnverified):source.fetch(space,since=0,cursor=cursor)
            self.assertNotIn('42',cursor.pending)
            self.assertTrue(page.closed)

    def test_pagination_arguments_are_validated(self):
        for module in (nc,mm):
            for value in (-1,True,'bad'):
                with self.assertRaises(ValueError):module.messages_js('42',value)
