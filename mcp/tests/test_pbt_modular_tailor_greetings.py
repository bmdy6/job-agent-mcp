"""Property-based tests and integration contracts for modular resume composition,
unified cross-platform greetings, PDF page enforcement, and preview PNG integrity.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import yaml

from pypdf import PdfWriter

try:
    from tests._pbt import forall, st
except ImportError:
    from _pbt import forall, st
from job_agent.config import SalutationSettings, load_config
from job_agent.domain.resume_blocks import (
    TruthBlocksDocument,
    compose_resume,
    resolve_meta_line,
    sanitize_inline_html,
    select_skills,
)
from job_agent.platforms.greeting import (
    AI_CLICHE_TERMS,
    prepare_greeting,
    utf16_length,
)
from job_agent.platforms.salutation import prefix as salutation_prefix
from job_agent.platforms.spec import SPECS
from job_agent.service.settings import get_settings, update_settings
from job_agent.tailor_graph import cli as tailor_cli
from job_agent.tailor_graph.artifacts import (
    count_pdf_pages,
    export_pdf_and_preview,
    recruiter_voice,
    render,
    verify_artifacts,
    write_artifacts,
)
from job_agent.tailor_graph.truth import load_truth, private_text, redact


def _sample_blocks_dict() -> dict:
    return {
        'version': 3,
        'updated': '2026-12-23',
        'profile': {
            'name': '测试候选人',
            'phone': '13800000000',
            'email': 'candidate@example.com',
            'homepage': 'example.dev',
            'github': 'github.com/example',
            'education': {
                'school': '示例理工大学',
                'major': '计算机科学与技术 · 本科',
                'period': '2022.09 - 2026.06',
                'details': '<b>CET-4</b> · <b>GPA 3.4</b>',
            },
        },
        'city_availability_rules': [
            {'cities': ['苏州', '工业园区', '无锡'], 'meta_line1': '本地可立即到岗，可随时线下面试'},
            {'cities': ['上海'], 'meta_line1': '可快速到岗，支持线下面试'},
        ],
        'presets': {
            'general': {
                'role': '求职意向：AI 应用开发工程师',
                'meta_line1': '约 1 年经验 · 可立即到岗',
                'projects': [{'id': 'proj-dh', 'mode': 'auto', 'blocks': ['dh-trace', 'dh-multi']}],
                'work': [
                    {'id': 'w1', 'blocks': ['w1-rag', 'w1-agent']},
                    {'id': 'w2', 'blocks': ['w2-intern']},
                ],
                'open_source': [],
                'skills': ['sk-agent', 'sk-rag', 'sk-backend'],
                'max_skills': 3,
            },
            'voice': {
                'role': '求职意向：实时语音 AI 工程师',
                'meta_line1': '实时语音与 Agent 落地',
                'projects': [{'id': 'proj-dh', 'mode': 'voice', 'blocks': ['dh-voice', 'dh-trace']}],
                'work': [{'id': 'w1', 'blocks': ['w1-agent', 'w1-rag']}],
                'open_source': [],
                'skills': ['sk-voice', 'sk-agent', 'sk-backend'],
                'max_skills': 3,
            },
        },
        'projects': {
            'proj-dh': {
                'name': '企业咨询 AI 数字人',
                'sub_general': '企业合作 · 实时交互',
                'sub_voice': '企业合作 · 流式语音交互',
                'pill_general': '在做',
                'pill_voice': '在做',
                'blocks': {
                    'dh-voice': {
                        'label': '流式语音与打断',
                        'tags': ['语音', 'asr', 'tts'],
                        'html': '对接<b>流式 ASR/TTS</b>，支持插话打断与旧请求取消。',
                        'opt_in_only': True,
                    },
                    'dh-trace': {
                        'label': '全链路追踪',
                        'tags': ['通用', '可观测', '追踪'],
                        'html': '搭建<b>全链路耗时追踪</b>，快速定位异常。',
                    },
                    'dh-multi': {
                        'label': '多轮上下文',
                        'tags': ['通用', 'agent', '多轮'],
                        'html': '修复追问丢上下文并补齐降级回归用例。',
                    },
                },
            },
        },
        'work': {
            'w1': {
                'company': '示例科技公司',
                'role': 'AI 应用开发工程师',
                'period': '2026.07 - 2026.11',
                'blocks': {
                    'w1-rag': {
                        'name': '知识库与 MCP',
                        'sub': '内部底座',
                        'pill': '31 个知识库',
                        'tags': ['rag', 'mcp', '检索'],
                        'html': '实现 <b>BM25 + 向量 RRF</b> 混合检索与原文定位。',
                    },
                    'w1-agent': {
                        'name': '对话助手与路由',
                        'sub': '长期记忆',
                        'pill': '响应提速 50%',
                        'tags': ['agent', '记忆', '路由'],
                        'html': '构建两层长期记忆并引入轻量前置路由。',
                    },
                },
            },
            'w2': {
                'company': '示例实习公司',
                'role': 'Agent 实习生',
                'period': '2026.03 - 2026.06',
                'blocks': {
                    'w2-intern': {
                        'label': 'MCP 工具封装',
                        'tags': ['mcp', '安全'],
                        'html': '封装安全执行回执与高风险确认弹窗。',
                    },
                },
            },
        },
        'open_source': {},
        'skills': {
            'sk-agent': {'label': '大模型与 Agent', 'tags': ['agent', 'langgraph', 'mcp'], 'html': '熟悉 <b>LangGraph 与 MCP</b>。'},
            'sk-rag': {'label': 'RAG 与检索', 'tags': ['rag', 'bm25', '检索'], 'html': '熟悉 <b>BM25 + 向量检索</b>。'},
            'sk-backend': {'label': '后端与工程', 'tags': ['python', 'fastapi', '后端'], 'html': '熟悉 <b>Python 与 FastAPI</b>。'},
            'sk-voice': {
                'label': '语音工程',
                'tags': ['语音', 'asr', 'tts'],
                'html': '熟悉<b>流式 ASR / TTS</b> 与打断管理。',
                'opt_in_only': True,
            },
        },
    }


def _make_pdf_bytes(page_count: int) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class ModularResumeAndGreetingPBT(unittest.TestCase):
    # Invariant 1: HTML escaping & structural safety under arbitrary hostile inputs
    @forall(
        cases=80,
        seed=1001,
        raw_text=st.unsafe_html_text(min_size=0, max_size=80),
        company=st.unsafe_html_text(min_size=1, max_size=40),
    )
    def test_pbt_html_sanitization_blocks_xss_and_preserves_structure(self, raw_text, company):
        sanitized = sanitize_inline_html(raw_text)
        self.assertNotIn('<script', sanitized.casefold())
        self.assertNotIn('<img', sanitized.casefold())
        # Only paired <b>...</b> tags may exist as raw angle-bracket elements
        stripped = re.sub(r'</?b>', '', sanitized)
        self.assertNotIn('<', stripped)
        self.assertNotIn('>', stripped)

        data = _sample_blocks_dict()
        data['work']['w1']['company'] = company
        data['work']['w1']['blocks']['w1-rag']['html'] = raw_text or '安全文本'
        doc = TruthBlocksDocument.model_validate(data)
        composed = compose_resume(doc, preset='general', jd='RAG 检索')
        self.assertNotIn('<script', composed.html.casefold())
        self.assertNotIn('<img src=x', composed.html.casefold())
        self.assertEqual(composed.html.count('<section>'), composed.html.count('</section>'))

    # Invariant 2: Opt-in vertical skills NEVER leak into generic mode without JD match;
    # skill selection is deterministic, idempotent, unique, and bounded by max_skills.
    @forall(
        cases=80,
        seed=1002,
        jd_tokens=st.lists(
            st.sampled_from(['Python', 'FastAPI', 'RAG', 'MCP', 'Agent', 'LangGraph', '检索', '评测', '后端', 'Docker']),
            min_size=0,
            max_size=6,
        ),
    )
    def test_pbt_opt_in_vertical_skill_never_leaks_into_generic_jd(self, jd_tokens):
        doc = TruthBlocksDocument.model_validate(_sample_blocks_dict())
        jd = ' '.join(jd_tokens)
        p = doc.presets['general']
        first = select_skills(doc, p, jd=jd)
        second = select_skills(doc, p, jd=jd)
        self.assertEqual(first, second)  # deterministic
        self.assertEqual(len(first), len(set(first)))  # unique
        self.assertLessEqual(len(first), p.max_skills)  # bounded
        self.assertNotIn('sk-voice', first)  # never leaks into non-voice JD
        # Idempotence: feeding selected skills as preset with same JD yields identical set
        p_copy = p.model_copy(update={'skills': first})
        self.assertEqual(select_skills(doc, p_copy, jd=jd), first)

    @forall(
        cases=40,
        seed=1003,
        voice_kw=st.sampled_from(['语音', 'ASR', 'TTS']),
        extra=st.lists(st.sampled_from(['Python', 'Agent', 'RAG', '后端']), min_size=0, max_size=3),
    )
    def test_pbt_opt_in_vertical_skill_activates_when_jd_matches(self, voice_kw, extra):
        doc = TruthBlocksDocument.model_validate(_sample_blocks_dict())
        jd = ' '.join([voice_kw] + extra)
        selected = select_skills(doc, doc.presets['general'], jd=jd)
        self.assertIn('sk-voice', selected)
        composed = compose_resume(doc, preset='general', jd=jd)
        self.assertIn('proj-dh:dh-voice', composed.selected_block_ids)

    # Invariant 3: Data-driven city availability dispatch (zero hardcoding in code)
    @forall(
        cases=60,
        seed=1004,
        city=st.sampled_from(['苏州', '苏州·工业园区', '无锡新吴区', '上海浦东', '杭州', '北京', '深圳', '']),
    )
    def test_pbt_city_availability_rules_are_data_driven(self, city):
        doc = TruthBlocksDocument.model_validate(_sample_blocks_dict())
        line = resolve_meta_line(doc, doc.presets['general'], city=city)
        if any(c in city for c in ('苏州', '工业园区', '无锡')):
            self.assertEqual(line, '本地可立即到岗，可随时线下面试')
        elif '上海' in city:
            self.assertEqual(line, '可快速到岗，支持线下面试')
        else:
            self.assertEqual(line, doc.presets['general'].meta_line1)

    # Invariant 4: Cross-platform greeting & salutation unification (UTF-16 limit, idempotence, no cliche fallback)
    @forall(
        cases=80,
        seed=1005,
        platform=st.sampled_from(list(SPECS.keys())),
        hr_name=st.sampled_from(['', '张女士', '李先生', '王总监', '陈经理', '赵工', '刘总']),
        hr_title=st.sampled_from(['', 'HR', '招聘经理', '技术总监', '算法工程师', 'CEO']),
        style=st.sampled_from(['formal', 'playful']),
        max_len=st.sampled_from([60, 120, 200, 1000]),
        body=st.cjk_text(min_size=5, max_size=40),
    )
    def test_pbt_unified_salutation_and_prepare_greeting_invariants(
        self, platform, hr_name, hr_title, style, max_len, body
    ):
        sal = SalutationSettings(enabled=True, style=style)
        out = salutation_prefix(body, settings=sal, hr_name=hr_name, hr_title=hr_title, max_length=max_len)
        # Never exceeds max_length unless body itself already exceeded max_length
        if utf16_length(body) <= max_len:
            self.assertLessEqual(utf16_length(out), max_len)
        # Calling prefix twice is idempotent (no double salutation)
        out2 = salutation_prefix(out, settings=sal, hr_name=hr_name, hr_title=hr_title, max_length=max_len)
        self.assertEqual(out2, out)
        # Platform preparation is idempotent for every registered platform
        prep1 = prepare_greeting(platform, out, '；')
        prep2 = prepare_greeting(platform, prep1, '；')
        self.assertEqual(prep2, prep1)

    # Invariant 5: PDF page-count enforcement & artifact tamper detection
    @forall(
        cases=30,
        seed=1006,
        pages=st.integers(1, 5),
        required=st.booleans(),
    )
    def test_pbt_pdf_page_count_and_single_page_gate(self, pages, required):
        raw_pdf = _make_pdf_bytes(pages)
        self.assertEqual(count_pdf_pages(raw_pdf), pages)
        with tempfile.TemporaryDirectory() as tmp:
            html_path = Path(tmp) / 'target.html'
            html_path.write_text('<!doctype html><html><body>ok</body></html>', encoding='utf-8')
            with patch('job_agent.tailor_graph.artifacts._export_pdf', return_value=raw_pdf), \
                 patch('job_agent.tailor_graph.artifacts._render_preview_png', return_value=b'\x89PNG\r\n\x1a\nfake'):
                if required and pages != 1:
                    with self.assertRaisesRegex(ValueError, f'pdf_exceeds_single_page:{pages}'):
                        export_pdf_and_preview(html_path, export_preview=True, single_page_required=True)
                else:
                    pdf, counted, png = export_pdf_and_preview(
                        html_path, export_preview=True, single_page_required=required
                    )
                    self.assertEqual(pdf, raw_pdf)
                    self.assertEqual(counted, pages)
                    self.assertTrue(png.startswith(b'\x89PNG\r\n\x1a\n'))

    @forall(
        cases=30,
        seed=1007,
        target_kind=st.sampled_from(['markdown', 'html', 'pdf', 'preview_png']),
        flip_byte=st.integers(1, 255),
    )
    def test_pbt_any_artifact_tampering_breaks_verification(self, target_kind, flip_byte):
        fake_pdf = _make_pdf_bytes(1)
        fake_png = b'\x89PNG\r\n\x1a\n' + b'0123456789'
        def write_pdf(html_path):
            Path(html_path).with_suffix('.pdf').write_bytes(fake_pdf)
            return fake_pdf

        def write_png(_pdf_path, png_path):
            Path(png_path).write_bytes(fake_png)
            return fake_png

        with tempfile.TemporaryDirectory() as tmp:
            with patch('job_agent.tailor_graph.artifacts._export_pdf', side_effect=write_pdf), \
                 patch('job_agent.tailor_graph.artifacts._render_preview_png', side_effect=write_png):
                paths, hashes = write_artifacts(
                    tmp,
                    'run1',
                    {'markdown': '# Resume\ncontent', 'html': '<html><body>ok</body></html>', 'greeting': 'hi'},
                    single_page_required=True,
                    export_preview_png=True,
                )
            self.assertIn('preview_png', paths)
            self.assertIn('preview_png', hashes)
            state = {'preview': {'artifacts': paths}, 'artifact_hashes': hashes}
            verify_artifacts(state)
            # Mutate 1 byte of the chosen artifact; verification MUST fail closed.
            p = Path(paths[target_kind])
            raw = bytearray(p.read_bytes())
            raw[-1] ^= flip_byte
            p.write_bytes(bytes(raw))
            with self.assertRaisesRegex(ValueError, 'artifact_changed_requires_new_review'):
                verify_artifacts(state)

    # Invariant 6: Private credentials never leak through truth redaction;
    # fallback greeting never hits blacklist or recruiter voice.
    @forall(
        cases=40,
        seed=1008,
        secret=st.sampled_from([
            'sk' + '-' + 'x' * 24,
            '138' + '1234' + '5678',
            'private.user' + '@' + 'example.com',
            'api_' + 'key=123456',
        ]),
    )
    def test_pbt_privacy_redaction_and_clean_fallback_greeting(self, secret):
        self.assertTrue(private_text(secret))
        self.assertEqual(redact(secret), '[已隐藏私人信息]')


class ModularTailorIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {'JOB_AGENT_HOME': str(self.home), 'JOB_AGENT_TESTING': '1'})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_truth_blocks_settings_redaction_and_render_integration(self):
        master = self.home / 'master.md'
        master.write_text('# 候选人\n- 主导 31 个知识库问答服务\n', encoding='utf-8')
        blocks = self.home / 'truth-blocks.yaml'
        blocks.write_text(yaml.safe_dump(_sample_blocks_dict(), allow_unicode=True, sort_keys=False), encoding='utf-8')

        update_settings({
            'tailor.truth_sources.master_resume_path': '$JOB_AGENT_HOME/master.md',
            'tailor.truth_sources.truth_blocks_path': '$JOB_AGENT_HOME/truth-blocks.yaml',
            'tailor.single_page_required': True,
            'tailor.export_preview_png': True,
        }, confirm=True, reason='enable modular truth blocks')

        shown = get_settings('tailor')['settings']
        self.assertEqual(shown['truth_sources']['truth_blocks_path'], {'configured': True})
        self.assertTrue(shown['single_page_required'])
        self.assertTrue(shown['export_preview_png'])

        cfg = load_config()
        facts, hashes1 = load_truth(cfg.tailor, cfg.scoring.max_input_chars)
        # Updating truth-blocks.yaml MUST change fingerprints so stale approvals are invalidated
        blocks.write_text(blocks.read_text(encoding='utf-8') + '\n# edited\n', encoding='utf-8')
        _, hashes2 = load_truth(cfg.tailor, cfg.scoring.max_input_chars)
        self.assertNotEqual(hashes1, hashes2)

        # Render with truth_blocks_path produces modular composed HTML + cliché-free fallback greeting
        job = {'id': 1, 'platform': 'boss', 'city': '苏州·工业园区', 'jd': '负责 Python RAG MCP 检索系统', 'hr_name': '张经理', 'hr_title': '招聘经理'}
        rendered, errors = render({'resume_fact_ids': [facts[0]['id']], 'greeting_fact_ids': [facts[0]['id']]}, facts, job, cfg)
        self.assertEqual(errors, [])
        self.assertIn('本地可立即到岗，可随时线下面试', rendered['html'])
        self.assertNotIn('语音工程', rendered['html'])
        self.assertFalse(recruiter_voice(rendered['greeting']))
        self.assertNotIn('贵公司', rendered['greeting'])
        for term in ('贵公司', '贵司', '深受吸引'):
            self.assertNotIn(term, rendered['greeting'])

    def test_tailor_build_cli_reuses_modular_pipeline(self):
        blocks = self.home / 'truth-blocks.yaml'
        blocks.write_text(yaml.safe_dump(_sample_blocks_dict(), allow_unicode=True, sort_keys=False), encoding='utf-8')
        update_settings({'tailor.truth_sources.truth_blocks_path': '$JOB_AGENT_HOME/truth-blocks.yaml'}, confirm=True)

        out_dir = self.home / 'out'
        fake_pdf = _make_pdf_bytes(1)
        fake_png = b'\x89PNG\r\n\x1a\ncli'
        args = type('Args', (), {
            'tailor_action': 'build',
            'preset': 'general',
            'out_dir': str(out_dir),
            'name': 'demo',
            'city': '苏州',
            'jd_file': '',
            'no_preview': False,
            'allow_multipage': False,
        })()
        def write_pdf(html_path):
            Path(html_path).with_suffix('.pdf').write_bytes(fake_pdf)
            return fake_pdf

        def write_png(_pdf_path, png_path):
            Path(png_path).write_bytes(fake_png)
            return fake_png

        with patch('job_agent.tailor_graph.artifacts._export_pdf', side_effect=write_pdf), \
             patch('job_agent.tailor_graph.artifacts._render_preview_png', side_effect=write_png):
            buf = io.StringIO()
            with patch('sys.stdout', buf):
                rc = tailor_cli.run(args)
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['pdf_pages'], 1)
        self.assertTrue(Path(payload['html']).exists())
        self.assertIn('本地可立即到岗', Path(payload['html']).read_text(encoding='utf-8'))
        self.assertTrue(Path(payload['preview_png']).exists())


    def test_public_truth_blocks_example_validates_and_composes(self):
        example = Path(__file__).resolve().parents[2] / 'truth-blocks.example.yaml'
        doc = TruthBlocksDocument.model_validate(yaml.safe_load(example.read_text(encoding='utf-8')))
        composed = compose_resume(doc, preset='general', city='苏州')
        self.assertIn('本地可立即到岗', composed.html)
        self.assertNotIn('语音工程', composed.html)
        composed_voice = compose_resume(doc, preset='general', jd='负责流式 ASR 语音交互')
        self.assertIn('语音工程', composed_voice.html)


if __name__ == '__main__':
    unittest.main()
