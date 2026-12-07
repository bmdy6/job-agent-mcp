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

    def test_revoked_and_job_card_are_skipped(self):
        for content in ({'revokeMsg': {}}, {'jobCardMsg': {}}):
            with self.subTest(content=content):
                self.assertEqual(self.events(content), [])

    def test_single_rich_text_segment(self):
        for color, router in [(None, None), ('蓝色', '详情页')]:
            with self.subTest(color=color, router=router):
                content = {'richTextMsg': {'richTextList': [
                    {'text': '  请了解岗位详情  ', 'color': color, 'router': router},
                ]}}
                events = self.events(content)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].body, '请了解岗位详情')
                self.assertEqual(events[0].direction, 'incoming')

    def test_multiple_rich_text_segments(self):
        content = {'richTextMsg': {'richTextList': [
            {'text': '  欢迎了解', 'color': None, 'router': None},
            {'text': '研发岗位', 'color': '蓝色', 'router': '岗位详情'},
            {'text': '，可预约 沟通。  ', 'color': None, 'router': '预约页'},
        ]}}
        self.assertEqual(self.events(content)[0].body, '欢迎了解研发岗位，可预约 沟通。')

    def test_rich_text_with_other_message_keys_none(self):
        content = {
            'textMsg': None,
            'msgWithOption': None,
            'examInviteMsg': None,
            'resumeExchangeMsg': None,
            'resumeMsg': None,
            'linkMsg': None,
            'imageMsg': None,
            'emojiMsg': None,
            'revokeMsg': None,
            'jobCardMsg': None,
            'richTextMsg': {'richTextList': [
                {'text': '你好，', 'color': None, 'router': None},
                {'text': '欢迎沟通。', 'color': '黑色', 'router': '会话页'},
            ]},
        }
        self.assertEqual(self.events(content)[0].body, '你好，欢迎沟通。')

    def test_rich_text_allows_none_and_missing_text_segments(self):
        content = {'richTextMsg': {'richTextList': [
            {'text': None, 'color': None, 'router': None},
            {'text': '岗位'},
            {'color': '蓝色', 'router': '详情页'},
            {'text': '沟通'},
            {'text': None},
        ]}}
        self.assertEqual(self.events(content)[0].body, '岗位沟通')

    def test_direct_text_fields_keep_precedence(self):
        for key in ('richTextMsg', 'msgWithOption'):
            for field in ('text', 'content'):
                with self.subTest(key=key, field=field):
                    content = {key: {field: '原有正文', 'richTextList': []}}
                    self.assertEqual(self.events(content)[0].body, '原有正文')

    def test_invalid_rich_text_list_shape_is_rejected(self):
        for segments in ([], None, {}, '正文', 1, True, ({'text': '正文'},)):
            with self.subTest(segments=segments):
                with self.assertRaises(pages.Unverified):
                    self.events({'richTextMsg': {'richTextList': segments}})

    def test_empty_rich_text_body_is_rejected(self):
        for segments in ([{'text': ''}], [{'text': '  '}, {'text': '\n\t'}],
                         [{'text': None}], [{}], [{'text': None}, {}, {'text': ' '}]):
            with self.subTest(segments=segments):
                with self.assertRaises(pages.Unverified):
                    self.events({'richTextMsg': {'richTextList': segments}})

    def test_non_dict_rich_text_segment_is_rejected(self):
        for segment in (None, '正文', [], 1, True):
            with self.subTest(segment=segment):
                with self.assertRaises(pages.Unverified):
                    self.events({'richTextMsg': {'richTextList': [{'text': '正文'}, segment]}})

    def test_non_string_rich_text_segment_text_is_rejected(self):
        for text in (1, True, [], {}):
            with self.subTest(text=text):
                with self.assertRaises(pages.Unverified):
                    self.events({'richTextMsg': {'richTextList': [
                        {'text': '有效正文'}, {'text': text},
                    ]}})

    def test_invalid_rich_text_does_not_fall_back_to_other_messages(self):
        with self.assertRaises(pages.Unverified):
            self.events({'richTextMsg': {'richTextList': []}, 'imageMsg': {}})

    def test_rich_text_list_is_not_supported_for_msg_with_option(self):
        with self.assertRaises(pages.Unverified):
            self.events({'msgWithOption': {'richTextList': [{'text': '正文'}]}})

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
