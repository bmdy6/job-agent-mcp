import unittest
from unittest.mock import patch

from job_agent import notify
from job_agent.config import TelegramSettings
from job_agent.monitor.overdue import digest_text


class DigestLinks(unittest.TestCase):
    def test_links(self):
        base = 'https://www.zhipin.com/web/geek/chat?id='
        rows = [(True, i, f'12-20 10:00 简历 · A & <公司> {i}', f'{base}{i}&source=0')
                for i in range(14)]
        rows.append((True, 15, '缺失', 'https://example.org/'))
        body, links = digest_text(rows)
        self.assertEqual(len(links), 14)
        self.assertIn('缺失', body)
        with patch('job_agent.notify.post', return_value={'ok': True}) as post:
            result = notify.send_one(TelegramSettings(chat_id='test'), '待回复', body, durable=False,
                                     resolve_secret=lambda name: 'test', telegram_links=links)
        self.assertTrue(result['success'])
        payload = post.call_args.args[1]
        self.assertEqual(payload['parse_mode'], 'HTML')
        self.assertEqual(payload['text'].count('<a href='), 14)
        self.assertIn('13&amp;source=0">14. 12-20 10:00 简历 · A &amp; &lt;公司&gt; 13</a>', payload['text'])
        self.assertNotIn('example.org', payload['text'])
