"""Offline chat sending after an independently confirmed application."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_adapters_boss_zhilian as fixtures
from job_agent.browser.base import FakePage, PageTimeout
from job_agent.config import Settings
from job_agent.config.engine import EngineSettings
from job_agent.platforms.zhilian import pages, receipt_reader
from job_agent.service.greeting_generation import generate


class ZhilianSendMessage(unittest.TestCase):
    stamp = '2026-12-07T10:00:00+08:00'

    def make(self, text='介绍自己。' * 100):
        helper = fixtures.Adapters()
        adapter, page = helper.make(helper.cases[1])
        adapter.settings = {'greeting_mode': 'send_message', 'greeting_max_length': 1000}
        row = dict(jobNumber=adapter.job.job_id, sessionId='synthetic-session', companyName='Company', jobTitle='Role')
        chat = FakePage('chat', {
            'zhilian.state': {}, 'zhilian.list': {'rows': [row]},
            'zhilian.select_existing_session': True,
            'zhilian.composer': {'session': dict(row), 'ready': True, 'value': ''},
            'zhilian.messages': {'messages': []},
        })
        original_fill = chat.fill
        def fill(selector, value, **kwargs):
            original_fill(selector, value, **kwargs)
            chat.responses['zhilian.composer']['value'] = value
        chat.fill = fill
        adapter.space._pages.append(chat)
        return adapter, page, chat, text

    def test_full_text_sent_once_only_after_application_confirmation(self):
        adapter, page, chat, text = self.make()
        adapter.send_greeting(text)
        self.assertFalse(any(a[0] == 'fill' for a in chat.actions))
        with patch.object(receipt_reader, 'read_application', return_value=self.stamp) as application, \
             patch.object(receipt_reader, 'read_greeting', return_value=True) as greeting:
            self.assertTrue(adapter.confirm_receipt())
            self.assertTrue(adapter.confirm_receipt())
        self.assertEqual(application.call_count, 1)
        self.assertEqual(greeting.call_args.args[1]['greeting'], text)
        self.assertEqual([a for a in chat.actions if a[0] == 'fill'], [('fill', pages.INPUT, text)])
        self.assertEqual([a for a in chat.actions if a[0] == 'press'], [('press', 'Enter')])
        self.assertEqual([a for a in page.actions if a[0] == 'click'], [('click', pages.START)])
        self.assertTrue(chat.closed)

    def test_application_unknown_never_opens_chat(self):
        adapter, page, chat, text = self.make()
        adapter.send_greeting(text)
        with patch.object(receipt_reader, 'read_application', return_value=None), \
             patch.object(receipt_reader, 'read_greeting') as greeting:
            self.assertFalse(adapter.confirm_receipt())
            greeting.assert_not_called()
        self.assertEqual(chat.actions, [])

    def test_chat_failures_keep_application_and_never_replay(self):
        for failure in ('fill', 'send', 'receipt', 'identity', 'draft', 'readback', 'selection', 'ambiguous'):
            with self.subTest(failure=failure):
                adapter, page, chat, text = self.make()
                if failure == 'fill': chat.fill = lambda *a, **kw: (_ for _ in ()).throw(PageTimeout('fixture'))
                if failure == 'send': chat.press = lambda *a: (_ for _ in ()).throw(PageTimeout('fixture'))
                if failure == 'identity': chat.responses['zhilian.composer']['session']['jobNumber'] = 'other'
                if failure == 'draft': chat.responses['zhilian.composer']['value'] = 'existing draft'
                if failure == 'readback': chat.fill = lambda *a, **kw: None
                if failure == 'selection': chat.responses['zhilian.select_existing_session'] = False
                if failure == 'ambiguous': chat.responses['zhilian.list']['rows'] *= 2
                adapter.send_greeting(text)
                with patch.object(receipt_reader, 'read_application', return_value=self.stamp), \
                     patch.object(receipt_reader, 'read_greeting', side_effect=PageTimeout('fixture')):
                    self.assertFalse(adapter.confirm_receipt())
                    self.assertFalse(adapter.confirm_receipt())
                self.assertEqual(adapter.application_receipt_at, self.stamp)
                with self.assertRaises(pages.PlatformStateError): adapter.send_greeting(text)
                self.assertEqual(sum(a[0] == 'click' for a in page.actions), 1)
                self.assertLessEqual(sum(a[0] == 'fill' for a in chat.actions), 1)
                if failure in ('identity', 'draft', 'readback', 'selection', 'ambiguous'):
                    self.assertFalse(any(a[0] == 'press' for a in chat.actions))

    def test_mode_specific_utf16_limits(self):
        for mode, maximum, text, valid in [
            ('send_message', 1000, '😀' * 500, True),
            ('send_message', 1000, '😀' * 501, False),
            ('send_message', 300, '文' * 301, False),
            ('platform_default', 1000, '文' * 201, False),
            ('platform_default', 200, '文' * 200, True),
        ]:
            with self.subTest(mode=mode, maximum=maximum, valid=valid):
                adapter, page, _, _ = self.make()
                adapter.settings.update(greeting_mode=mode, greeting_max_length=maximum)
                if valid: adapter.send_greeting(text)
                else:
                    with self.assertRaises(ValueError): adapter.send_greeting(text)
                    self.assertFalse(any(a[0] == 'click' for a in page.actions))

    def test_default_copy_and_newlines_equal_boss(self):
        text = '介绍自己。\n' + '项目经历。' * 170
        config = Settings(engine=dict(default_greeting=text, short_greeting='简短介绍。', platforms={
            name: dict(enabled=True, greeting_mode='send_message', greeting_max_length=1000)
            for name in ('boss', 'zhilian')}))
        outputs = [generate(dict(platform=name), config)[0] for name in ('boss', 'zhilian')]
        self.assertEqual(outputs, [text, text])
        self.assertEqual(config.engine.greeting_selection('zhilian')['selected_variant'], 'default')
        self.assertEqual(EngineSettings().platforms['zhilian'].greeting_mode, 'platform_default')
        self.assertEqual(EngineSettings.model_validate(config.engine.model_dump()), config.engine)
        with self.assertRaises(ValueError):
            EngineSettings(platforms={'zhilian': dict(greeting_mode='platform_default', greeting_max_length=201)})

    def test_queue_preserves_partial_outcome_without_reapplication(self):
        from job_agent.engine.models import Status, Reason
        from job_agent.engine.queue import DeliveryEngine
        from job_agent.engine.preflight import FakePreflight
        from job_agent.engine.spaces import FakeTaskSpaces
        from job_agent.store import SQLiteDeliveryStore
        for outcome in ('missing', 'send_timeout', PageTimeout('fixture'), pages.RiskControl('fixture'), pages.LoginRequired('fixture')):
            with self.subTest(outcome=str(outcome)):
                adapter, page, chat, text = self.make()
                adapter.close()
                page.closed = False
                adapter.space._pages.insert(0, page)
                with tempfile.TemporaryDirectory() as home, SQLiteDeliveryStore(Path(home) / 'queue.sqlite3') as store:
                    settings = EngineSettings(platforms={'zhilian': dict(enabled=True, greeting=text,
                        greeting_mode='send_message', greeting_max_length=1000, interval_seconds=0)})
                    engine = DeliveryEngine(store, settings, {'zhilian': adapter}, FakePreflight(), FakeTaskSpaces())
                    engine.enqueue([adapter.job])
                    store.prepare_run(settings.model_dump())
                    open_job = adapter.open_job
                    def opened(job, space):
                        open_job(job, space)
                        adapter.bind_identity(dict(platform='zhilian', platform_job_id=job.job_id,
                                                   company='Company', title='Role'))
                    adapter.open_job = opened
                    # Exercise the actual delivery path with the concrete offline adapter.
                    if outcome == 'send_timeout':
                        chat.press = lambda *a: (_ for _ in ()).throw(PageTimeout('fixture'))
                    result = dict(return_value=False) if outcome in ('missing', 'send_timeout') else dict(side_effect=outcome)
                    with patch.object(receipt_reader, 'read_application', return_value=self.stamp), \
                         patch.object(receipt_reader, 'read_greeting', **result):
                        engine._deliver(adapter.job, settings.platforms['zhilian'], 'test')
                    record = store.records()[0]
                    self.assertEqual((record.status, record.reason), (Status.SENT, Reason.APPLICATION_CONFIRMED))
                    self.assertIn(self.stamp, record.error_detail)
                    self.assertEqual(adapter.application_receipt_at, self.stamp)

                    self.assertEqual(list(engine._rounds(lambda: False)), [])
                    self.assertEqual(sum(a[0] == 'click' for a in page.actions), 1)

    def test_actual_sent_message_is_verified_by_existing_reader(self):
        adapter, page, chat, text = self.make()
        adapter.send_greeting(text)
        session = dict(chat.responses['zhilian.composer']['session'])
        outgoing = dict(session=session, msg=dict(idServer='synthetic-message', fromMe=True,
            flow='out', type='text', sendState='success', body=text, time=time.time()))
        receipt = FakePage('receipt', {
            'zhilian.state': {}, 'zhilian.list': {'rows': [session]},
            'zhilian.select_existing_session': True, 'zhilian.messages': {'messages': [outgoing]}})
        adapter.space._pages.append(receipt)
        with patch.object(receipt_reader, 'read_application', return_value=self.stamp):
            self.assertTrue(adapter.confirm_receipt())
        self.assertTrue(receipt.closed)
        self.assertEqual(sum(a[0] == 'press' for a in chat.actions), 1)

    def test_existing_exact_text_including_pending_is_never_sent_again(self):
        for state in ('success', 'pending', 'failed'):
            with self.subTest(state=state):
                adapter, page, chat, text = self.make()
                session = chat.responses['zhilian.composer']['session']
                chat.responses['zhilian.messages'] = {'messages': [dict(session=session,
                    msg=dict(fromMe=True, flow='out', body=text, sendState=state))]}
                adapter.send_greeting(text)
                with patch.object(receipt_reader, 'read_application', return_value=self.stamp), \
                     patch.object(receipt_reader, 'read_greeting', return_value=state == 'success'):
                    self.assertEqual(adapter.confirm_receipt(), state == 'success')
                self.assertFalse(any(a[0] in ('fill', 'press') for a in chat.actions))

    def test_identity_change_after_fill_blocks_send(self):
        adapter, page, chat, text = self.make()
        fill = chat.fill
        def changed(*args, **kwargs):
            fill(*args, **kwargs)
            chat.responses['zhilian.composer']['session']['sessionId'] = 'other'
        chat.fill = changed
        adapter.send_greeting(text)
        with patch.object(receipt_reader, 'read_application', return_value=self.stamp):
            self.assertFalse(adapter.confirm_receipt())
        self.assertEqual(adapter.application_receipt_at, self.stamp)
        self.assertFalse(any(a[0] == 'press' for a in chat.actions))

    def test_multiline_insert_has_no_send_key_until_full_readback(self):
        adapter, page, chat, _ = self.make()
        text = '完整介绍。\n项目经历。'
        adapter.send_greeting(text)
        with patch.object(receipt_reader, 'read_application', return_value=self.stamp), \
             patch.object(receipt_reader, 'read_greeting', return_value=True):
            self.assertTrue(adapter.confirm_receipt())
        self.assertIn(('fill', pages.INPUT, text, 'insert_text'), chat.actions)
        self.assertEqual([a for a in chat.actions if a[0] == 'press'], [('press', 'Enter')])

    def test_uncertain_application_click_never_enters_chat(self):
        adapter, page, chat, text = self.make()
        click = page.click
        def unknown(selector):
            click(selector)
            raise PageTimeout('synthetic acknowledgement loss')
        page.click = unknown
        with self.assertRaises(PageTimeout): adapter.send_greeting(text)
        with self.assertRaises(pages.PlatformStateError): adapter.send_greeting(text)
        self.assertEqual(chat.actions, [])
        self.assertEqual(sum(a[0] == 'click' for a in page.actions), 1)

    def test_boss_and_zhilian_share_the_same_final_address(self):
        from job_agent.config import SalutationSettings
        helper = fixtures.Adapters()
        boss, page = helper.make(helper.cases[0])
        expected = '李总您好，介绍自己。'
        boss.salutation = SalutationSettings()
        page.responses['boss.salutation'] = '李先生 | CEO'
        page.responses['#chat-input'] = expected
        boss.send_greeting('您好，介绍自己。')
        zhilian, page, chat, _ = self.make()
        zhilian.salutation = SalutationSettings()
        page.responses['publisher-seo-card'] = dict(hr_name='李先生', hr_title='CEO')
        zhilian.send_greeting('您好，介绍自己。')
        self.assertEqual(boss.greeting, expected)
        self.assertEqual(zhilian.greeting, expected)
        with patch.object(receipt_reader, 'read_application', return_value=self.stamp), \
             patch.object(receipt_reader, 'read_greeting', return_value=True):
            self.assertTrue(zhilian.confirm_receipt())
        self.assertIn(('fill', pages.INPUT, expected), chat.actions)

    def test_884_unit_default_does_not_require_configuring_unused_platforms(self):
        for short in ('', '简短介绍。'):
            with self.subTest(short=bool(short)):
                settings = EngineSettings(default_greeting='文' * 884, short_greeting=short,
                    platforms={name: dict(enabled=True, greeting_mode='send_message', greeting_max_length=1000)
                               for name in ('boss', 'zhilian')})
                self.assertEqual(settings.platforms['zhilian'].greeting, '文' * 884)
                self.assertEqual(settings.platforms['boss'].greeting, '文' * 884)
                self.assertEqual(settings.greeting_selection('zhilian')['selected_variant'], 'default')
                self.assertEqual(EngineSettings.model_validate(settings.model_dump()), settings)
