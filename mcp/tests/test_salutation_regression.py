"""Synthetic recruiter identities and repeated preparation across delivery layers."""
import unittest

from job_agent.config import SalutationSettings
from job_agent.platforms.greeting import apply_hr_salutation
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
