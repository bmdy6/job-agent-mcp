import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_agent.engine.adapters import FakeAdapter
from job_agent.engine.models import Job, Status, Reason
from job_agent.engine.preflight import FakePreflight
from job_agent.engine.queue import DeliveryEngine
from job_agent.engine.spaces import FakeTaskSpaces
from job_agent.store import SQLiteDeliveryStore
from job_agent.config.engine import EngineSettings
from job_agent.platforms.greeting import apply_hr_salutation


class UnifiedGreetingTest(unittest.TestCase):
    def test_inheritance(self):
        cfg = EngineSettings(default_greeting='长' * 300, short_greeting='简短问候', platforms={
            'boss': {'greeting_max_length': 1000}, 'zhilian': {'greeting_max_length': 200}})
        self.assertEqual(cfg.platforms['boss'].greeting, '长' * 300)
        self.assertEqual(cfg.platforms['zhilian'].greeting, '简短问候')
        self.assertEqual(EngineSettings.model_validate(cfg.model_dump()), cfg)

    def test_legacy_and_override(self):
        cfg = EngineSettings(default_greeting='默认', platforms={'boss': {'greeting': '原文'}})
        self.assertEqual(cfg.platforms['boss'].greeting, '原文')
        self.assertFalse(cfg.prepend_hr_name)
        self.assertEqual(EngineSettings(greeting='旧文').platforms['boss'].greeting, '旧文')
        self.assertEqual(EngineSettings(default_greeting='默认', platforms={
            'boss': {'greeting_mode': 'none'}}).platforms['boss'].greeting, '')

    def test_salutation(self):
        self.assertEqual(apply_hr_salutation('很高兴认识您', ' 张主管 '), '张经理您好，很高兴认识您')
        for name in ('', 'HR', 'hr', '招聘者', '招聘专员', '未知', '匿名', '管理员', '系统', '名' * 11, '张123', 'https://a.cn'):
            with self.subTest(name=name):
                self.assertEqual(apply_hr_salutation('正文', name), '您好，正文')
        self.assertEqual(apply_hr_salutation('正文', '张主管', max_length=7), '正文')
        self.assertEqual(apply_hr_salutation('正文', '张主管', max_length=8), '张经理您好，正文')
        for text in ('您好，正文', '张经理您好，正文'):
            self.assertEqual(apply_hr_salutation(text, '张主管'), '张经理您好，正文')


class QueueGreetingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = SQLiteDeliveryStore(Path(temp.name) / 'queue.sqlite3')
        self.addCleanup(self.store.close)
        self.settings = EngineSettings(prepend_hr_name=True, platforms={
            'boss': dict(enabled=True, greeting='很高兴认识您', greeting_max_length=100, interval_seconds=0)})
        self.adapter = FakeAdapter()
        self.engine = DeliveryEngine(self.store, self.settings, {'boss': self.adapter},
                                     FakePreflight(), FakeTaskSpaces(), sleep=lambda _: None)
        self.job = Job('boss', 'hr-greeting', 'https://example.invalid/job')
        self.engine.enqueue([self.job])
        self.store.upsert_job(platform='boss', platform_job_id=self.job.job_id, hr_name='张主管')

    def test_real_job_uses_stored_hr_name_before_attempt(self):
        self.assertFalse(hasattr(self.job, 'extra'))
        self.assertEqual(self.store.identity(self.job)['hr_name'], '张主管')

        def salutation(*args, **kwargs):
            record = self.store.records()[0]
            self.assertEqual(record.status, Status.PENDING)
            self.assertIsNone(record.attempted_at)
            return apply_hr_salutation(*args, **kwargs)

        with patch('job_agent.engine.queue.apply_hr_salutation', side_effect=salutation) as prepare:
            self.engine.run()
        prepare.assert_called_once()
        self.assertEqual(self.adapter.greetings, ['张经理您好，很高兴认识您'])
        self.assertEqual(self.store.records()[0].status, Status.SENT)

    def test_greeting_preparation_errors_do_not_record_an_attempt(self):
        for target in ('execution_greeting', 'apply_hr_salutation'):
            with self.subTest(target=target):
                if target == 'execution_greeting':
                    mocked = patch.object(self.store, target, side_effect=ValueError('formatting failed'))
                else:
                    mocked = patch('job_agent.engine.queue.' + target, side_effect=ValueError('formatting failed'))
                with mocked:
                    self.engine.run()
                record = self.store.records()[0]
                self.assertEqual(record.status, Status.FAILED)
                self.assertEqual(record.reason, Reason.PRECHECK_ERROR)
                self.assertIsNone(record.attempted_at)
                self.assertNotIn('send_greeting', self.adapter.calls)
                self.assertFalse(self.store.connection.execute('SELECT 1 FROM delivery_attempts').fetchone())
                self.store.update(self.job, Status.PENDING, Reason.NONE)

    def test_stored_title_is_used_even_when_name_is_already_available(self):
        self.store.upsert_job(platform='boss', platform_job_id=self.job.job_id, hr_name='李先生', hr_title='CEO')
        self.engine.run()
        self.assertEqual(self.adapter.greetings, ['李总您好，很高兴认识您'])
