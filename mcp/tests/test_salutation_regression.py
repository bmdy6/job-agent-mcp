"""Synthetic recruiter identities and repeated preparation across delivery layers."""
import unittest

from pydantic import ValidationError

from job_agent.config import SalutationSettings
from job_agent.platforms.greeting import apply_hr_salutation, utf16_length
from job_agent.platforms.salutation import prefix


class SalutationRegression(unittest.TestCase):
    def test_names_and_seniority(self):
        for identity, expected in [
            ('吕嘉雄 | 示例机构 | 招聘者', '吕经理'),
            ('李先生 | 示例机构 | CEO', '李总'),
            ('王总', '王总'), ('张女士 · HRBP', '张经理'),
            ('赵明', '赵经理'), ('王总明', '王经理'),
            ('李先生 | 示例总监机构 | 招聘者', '李经理'), ('李总监', '李总'), ('张主任', '张总'), ('欧阳明 · 总监', '欧阳总'),
        ]:
            with self.subTest(identity=identity):
                self.assertEqual(prefix('介绍一下我自己。', identity), expected + '您好，介绍一下我自己。')

    def test_compound_surnames(self):
        for surname in ('欧阳 上官 司马 诸葛 皇甫 令狐 慕容 司徒 司空 长孙 宇文 夏侯 尉迟 公孙 东方 '
                        '南宫 端木 百里 独孤 西门 东郭 闻人 赫连 仲孙 拓跋 第五').split():
            with self.subTest(surname=surname):
                self.assertEqual(prefix('正文', surname + '明'), surname + '经理您好，正文')

    def test_title_upgrade_and_suffixes(self):
        titles = ('CEO CTO COO CFO CIO CPO Founder 创始人 联合创始人 合伙人 董事长 总裁 副总裁 VP SVP EVP '
                  '总经理 副总经理 总监 总 HRD HRM 首席 负责人 老板 院长 所长 部长 主任 厂长 校长 架构师').split()
        for title in titles:
            with self.subTest(title=title):
                self.assertEqual(apply_hr_salutation('正文', '李先生', hr_title=title), '李总您好，正文')
        for suffix in ('先生', '女士', '小姐', '经理', '主管', '老师', 'HR', 'hr', '招聘', '招聘者'):
            with self.subTest(suffix=suffix):
                self.assertEqual(prefix('正文', '王' + suffix), '王经理您好，正文')

    def test_unsafe_or_generic_identity_uses_neutral_address(self):
        for name in ('', 'Alice', 'HR', 'hr', 'HRBP', 'CEO', '招聘者', '招聘专员', '小助手',
                     '未知', '未知信息', '匿名', '管理员', '系统', '负责人', '王123', 'https://example.invalid',
                     '张三www.example.invalid', '人事', '经理', '主管', '顾问', '王小助手'):
            with self.subTest(name=name):
                self.assertEqual(prefix('正文', name), '您好，正文')

    def test_repeated_old_and_new_prefixes_are_normalized(self):
        for opening in ('', '您好，', '你好! ', '您好，吕嘉雄您好，', '吕经理您好，',
                        '您好，吕经理您好，', '吕经理您好，吕经理您好，', '吕先生您好！\n'):
            with self.subTest(opening=opening):
                once = apply_hr_salutation(opening + '正文', '吕嘉雄', hr_title='招聘者')
                self.assertEqual(once, '吕经理您好，正文')
                self.assertEqual(prefix(once, '吕嘉雄 | 招聘者'), once)
        self.assertEqual(prefix('李先生您好，李总您好，正文', '李先生 | CEO'), '李总您好，正文')

    def test_switch_and_utf16_capacity_never_truncate_body(self):
        self.assertEqual(prefix('正文', '李明', SalutationSettings(enabled=False)), '正文')
        self.assertEqual(apply_hr_salutation('😀正文', '李明', max_length=9), '😀正文')
        self.assertEqual(apply_hr_salutation('😀正文', '李明', max_length=10), '李经理您好，😀正文')

    def test_custom_neutral_default_is_also_idempotent(self):
        settings = SalutationSettings(default='早上好，')
        once = prefix('正文', 'Alice', settings)
        self.assertEqual(prefix(once, 'Alice', settings), once)

    def test_style_validation_and_formal_default(self):
        settings = SalutationSettings()
        self.assertEqual(settings.style, 'formal')
        for identity in ('王女士', '徐先生 | HR', '吕嘉雄 | 招聘者', '李先生 | CEO', '招聘者'):
            with self.subTest(identity=identity):
                self.assertEqual(prefix('您好，正文', identity, settings), prefix('您好，正文', identity))
        self.assertEqual(SalutationSettings(style='playful').style, 'playful')
        with self.assertRaises(ValidationError):
            SalutationSettings(style='invalid')

    def test_playful_addresses_and_idempotency(self):
        settings = SalutationSettings(style='playful')
        for identity, address in [
            ('李先生 | CEO', '李总您好，2段实习1段全职，能直接上手干活！'),
            ('王女士 | 创始人', '王总您好，2段实习1段全职，能直接上手干活！'),
            ('王女士', 'HR姐姐看看我！2段实习1段全职，能直接上手干活，'),
            ('林小姐 | HRBP', 'HR姐姐看看我！2段实习1段全职，能直接上手干活，'),
            ('徐先生 | HR', '徐哥徐哥，你的KPI来了！2段实习1段全职，能直接上手干活，'),
            ('吕嘉雄 | 招聘者', '吕经理您好，您的AI应用候选人已就位，2段实习1段全职，能直接上手干活，'),
            ('招聘者', '您好，您的AI应用候选人已就位，2段实习1段全职，能直接上手干活，'),
        ]:
            for opening in ('', '您好，', '你好，', identity.split(' | ')[0] + '您好，'):
                # Generic identities have no legacy name-based address.
                if identity == '招聘者' and opening == '招聘者您好，':
                    continue
                with self.subTest(identity=identity, opening=opening):
                    once = prefix(opening + '正文', identity, settings)
                    self.assertEqual(once, address + '正文')
                    self.assertEqual(prefix(once, identity, settings), once)

    def test_playful_seniority_always_precedes_gender(self):
        settings = SalutationSettings(style='playful')
        for title in ('CEO', 'CTO', '创始人', '总监', '总裁', '负责人', '老板'):
            for name in ('李先生', '王女士'):
                with self.subTest(title=title, name=name):
                    self.assertEqual(prefix('正文', settings=settings, hr_name=name, hr_title=title),
                                     name[0] + '总您好，2段实习1段全职，能直接上手干活！正文')

    def test_playful_custom_templates(self):
        settings = SalutationSettings(
            style='playful', playful_senior_template='{surname}总好！',
            playful_female_template='{surname}姐姐好！', playful_male_template='{surname}哥好！',
            playful_neutral_template='{surname}经理好！', playful_default='招聘团队好！',
            default='早上好，',
        )
        for identity, address in [('李先生 | CEO', '李总好！'), ('王女士', '王姐姐好！'),
                                  ('徐先生', '徐哥好！'), ('吕嘉雄', '吕经理好！'),
                                  ('招聘者', '招聘团队好！')]:
            with self.subTest(identity=identity):
                once = prefix('正文', identity, settings)
                self.assertEqual(once, address + '正文')
                self.assertEqual(prefix(once, identity, settings), once)
        self.assertEqual(prefix('早上好，正文', '招聘者', settings), '招聘团队好！正文')
        self.assertEqual(prefix('您好，正文', '王女士', settings.model_copy(update={'enabled': False})),
                         '您好，正文')

    def test_playful_engineer_titles_and_name_suffixes(self):
        settings = SalutationSettings(style='playful')
        for name, title, surname in [
            ('严女士', '高级软件工程师', '严'), ('张先生', '算法工程师', '张'),
            ('周女士', '研发工程师', '周'), ('吴先生', '开发工程师', '吴'),
            ('陈先生', '后端开发', '陈'), ('孙女士', '前端开发', '孙'),
            ('赵女士', '技术专家', '赵'), ('王女士后端开发', '', '王'),
            ('欧阳明高级软件工程师', '', '欧阳'),
        ]:
            with self.subTest(name=name, title=title):
                once = prefix('你好，正文', settings=settings, hr_name=name, hr_title=title)
                self.assertEqual(once, surname + '工你好，正文')
                self.assertEqual(prefix(once, settings=settings, hr_name=name, hr_title=title), once)
        self.assertEqual(prefix('正文', '高级软件工程师', settings), settings.playful_default + '正文')

    def test_playful_engineer_yields_to_seniority_and_excludes_nontechnical_titles(self):
        settings = SalutationSettings(style='playful')
        for title in ('技术总监', '研发总监', 'cto', '架构师'):
            with self.subTest(title=title):
                self.assertEqual(prefix('正文', '李先生', settings, hr_title=title),
                                 settings.playful_senior_template.format(surname='李') + '正文')
        for name, title in [('许女士', '人事主管'), ('孟女士', '人事经理'),
                            ('周女士', '研发招聘专员'), ('孙女士', '研发hrbp'),
                            ('吴女士', '研发行政助理'), ('郑女士', '销售工程师'),
                            ('王女士', '市场开发')]:
            with self.subTest(name=name, title=title):
                self.assertEqual(prefix('正文', name, settings, hr_title=title),
                                 settings.playful_female_template.format(surname=name[0]) + '正文')

    def test_empty_playful_engineer_template_uses_existing_fallbacks(self):
        settings = SalutationSettings(style='playful', playful_engineer_template='')
        for name, template in [('严女士', settings.playful_female_template),
                               ('张先生', settings.playful_male_template),
                               ('王明', settings.playful_neutral_template)]:
            with self.subTest(name=name):
                self.assertEqual(prefix(f' {name[0]}工你好！正文', name, settings, hr_title='算法工程师'),
                                 template.format(surname=name[0]) + '正文')

    def test_custom_playful_engineer_template_and_utf16_fallback(self):
        settings = SalutationSettings(style='playful', playful_engineer_template='{surname}工你好，很高兴认识你！')
        identity = '张先生 | 算法工程师'
        body = '😀正文'
        playful = '张工你好，很高兴认识你！' + body
        formal = '张经理您好，' + body
        for limit, expected in [(utf16_length(playful), playful),
                                (utf16_length(formal), formal), (utf16_length(formal) - 1, body)]:
            with self.subTest(limit=limit):
                self.assertEqual(prefix(body, identity, settings, max_length=limit), expected)
                self.assertEqual(prefix(playful, identity, settings, max_length=limit), expected)
                self.assertEqual(prefix(expected, identity, settings, max_length=limit), expected)

    def test_playful_utf16_fallback(self):
        settings = SalutationSettings(style='playful')
        body = '😀正文'
        playful = prefix(body, '徐先生', settings)
        formal = '徐经理您好，' + body
        for limit, expected in [(0, playful), (-1, playful), (utf16_length(playful), playful),
                                (utf16_length(playful) - 1, formal), (utf16_length(formal), formal),
                                (utf16_length(formal) - 1, body), (1, body)]:
            with self.subTest(limit=limit):
                once = prefix('您好，' + body, '徐先生', settings, max_length=limit)
                self.assertEqual(once, expected)
                self.assertEqual(prefix(once, '徐先生', settings, max_length=limit), once)
