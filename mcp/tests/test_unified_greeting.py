import unittest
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
        self.assertEqual(apply_hr_salutation('很高兴认识您', ' 张主管 '), '张主管您好，很高兴认识您')
        for name in ('', 'HR', 'hr', '招聘者', '招聘专员', '未知', '匿名', '管理员', '系统', '名' * 11, '张123', 'https://a.cn'):
            with self.subTest(name=name):
                self.assertEqual(apply_hr_salutation('正文', name), '正文')
        self.assertEqual(apply_hr_salutation('正文', '张主管', max_length=7), '正文')
        self.assertEqual(apply_hr_salutation('正文', '张主管', max_length=8), '张主管您好，正文')
        for text in ('您好，正文', '张主管您好，正文'):
            self.assertEqual(apply_hr_salutation(text, '张主管'), text)
