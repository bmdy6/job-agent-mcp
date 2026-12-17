import unittest

from job_agent.platforms.nowcoder import messages, pages
from tests.test_nowcoder_monitor import MSG, ROW


class DictMessageTests(unittest.TestCase):
    def events(self, content, sender=3, stamp=1000000):
        message = {'id': 4, 'sender': sender, 'createTime': stamp, 'content': content}
        data = {**MSG, 'data': {'messageList': [message]}}
        return messages.events(data, ROW)

    def test_dict_text_from_hr_and_owner(self):
        for sender, direction in [(3, 'incoming'), (5, 'outgoing')]:
            with self.subTest(sender=sender):
                events = self.events({'textMsg': {'text': '岗位沟通'}, 'richTextMsg': None}, sender)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].direction, direction)
                self.assertEqual(events[0].body, '岗位沟通')

    def test_system_job_card_is_skipped(self):
        for sender in (0, '0'):
            with self.subTest(sender=sender):
                self.assertEqual(self.events({'jobCardMsg': {'jobId': 2}, 'textMsg': None}, sender), [])

    def test_known_content_variants(self):
        cases = [
            ({'resumeExchangeMsg': {}}, '[请求交换简历]'),
            ({'examInviteMsg': {'title': '在线测评'}}, '[笔试/测评邀请] 在线测评'),
            ({'examInviteMsg': {'text': '请参加'}}, '[笔试/测评邀请] 请参加'),
            ({'examInviteMsg': {}}, '[笔试/测评邀请]'),
            ({'imageMsg': {}}, '[图片消息]'),
            ({'emojiMsg': {}}, '[表情消息]'),
            ({'resumeMsg': {}}, '[简历消息]'),
            ({'linkMsg': {'title': '详情', 'url': 'https://example.com'}}, '详情'),
            ({'linkMsg': {'url': 'https://example.com'}}, 'https://example.com'),
            ({'linkMsg': {}}, '[链接消息]'),
            ({'richTextMsg': {'text': '富文本'}}, '富文本'),
            ({'richTextMsg': {'content': '正文'}}, '正文'),
            ({'msgWithOption': {'text': '选项'}}, '选项'),
            ({'msgWithOption': {'content': '内容'}}, '内容'),
            ('旧格式', '旧格式'),
        ]
        for content, expected in cases:
            with self.subTest(content=content):
                self.assertEqual(self.events(content)[0].body, expected)

    def test_revoked_and_system_messages_are_skipped(self):
        for content in ({'revokeMsg': {}}, {'systemMsg': {}}):
            with self.subTest(content=content):
                self.assertEqual(self.events(content), [])

    def test_invalid_sender_still_rejected(self):
        for sender in (8, None, True, {}, 'unknown'):
            with self.subTest(sender=sender):
                with self.assertRaises(pages.Unverified):
                    self.events({'textMsg': {'text': '正文'}}, sender)

    def test_invalid_content_still_rejected(self):
        for content in ({}, {'textMsg': None}, {'textMsg': {'text': 1}}, {'unknown': {}}, None, 1,
                        {'linkMsg': {'title': 1}}):
            with self.subTest(content=content):
                with self.assertRaises(pages.Unverified):
                    self.events(content)

    def test_invalid_timestamp_still_rejected(self):
        for stamp in (None, True, '1000000', 0, -1, float('nan'), float('inf')):
            for sender in (3, 0):
                with self.subTest(stamp=stamp, sender=sender):
                    with self.assertRaises(pages.Unverified):
                        self.events({'jobCardMsg': {}}, sender, stamp)

    def test_rich_text_list_single_and_multiple_segments(self):
        single = {'richTextMsg': {'richTextList': [
            {'text': '  请了解岗位详情  ', 'color': '蓝色', 'router': '详情页'},
        ]}}
        self.assertEqual(self.events(single)[0].body, '请了解岗位详情')

        multi = {'richTextMsg': {'richTextList': [
            {'text': '  欢迎了解', 'color': None},
            {'text': '研发岗位', 'color': '蓝色'},
            {'text': None},
            {'color': '黑色'},
            {'text': '，可预约沟通。  '},
        ]}}
        self.assertEqual(self.events(multi)[0].body, '欢迎了解研发岗位，可预约沟通。')

    def test_rich_text_direct_text_keeps_precedence(self):
        content = {'richTextMsg': {'text': '原有正文', 'richTextList': []}}
        self.assertEqual(self.events(content)[0].body, '原有正文')

    def test_invalid_rich_text_list_rejected_without_fallback(self):
        for bad in (
            {'richTextMsg': {'richTextList': []}},
            {'richTextMsg': {'richTextList': None}},
            {'richTextMsg': {'richTextList': '正文'}},
            {'richTextMsg': {'richTextList': [{'text': '   '}]}},
            {'richTextMsg': {'richTextList': [None]}},
            {'richTextMsg': {'richTextList': [{'text': 123}]}},
            {'richTextMsg': {'richTextList': []}, 'imageMsg': {}},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(pages.Unverified):
                    self.events(bad)
