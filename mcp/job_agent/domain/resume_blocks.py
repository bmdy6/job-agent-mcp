"""Pure, data-driven modular resume truth-blocks schema, JD composer, and A4 HTML renderer.

Zero hardcoding of personal identity, cities, or executable paths: all content,
presets, city availability rules, and opt-in vertical skill tags come from the
validated TruthBlocksDocument YAML.
"""
from __future__ import annotations

from dataclasses import dataclass
import html
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class EducationBlock(_Strict):
    school: str = Field(min_length=1)
    major: str = Field(min_length=1)
    period: str = Field(min_length=1)
    details: str = ''


class ProfileBlock(_Strict):
    name: str = Field(min_length=1)
    phone: str = ''
    email: str = ''
    homepage: str = ''
    github: str = ''
    education: EducationBlock


class CityAvailabilityRule(_Strict):
    cities: list[str] = Field(min_length=1)
    meta_line1: str = Field(min_length=1)


class ProjectItemBlock(_Strict):
    label: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    html: str = Field(min_length=1)
    opt_in_only: bool = False


class ProjectGroup(_Strict):
    name: str = Field(min_length=1)
    sub_general: str = ''
    sub_voice: str = ''
    pill_general: str = ''
    pill_voice: str = ''
    blocks: dict[str, ProjectItemBlock] = Field(min_length=1)


class WorkItemBlock(_Strict):
    name: str = ''
    sub: str = ''
    pill: str = ''
    label: str = ''
    tags: list[str] = Field(default_factory=list)
    html: str = Field(min_length=1)
    opt_in_only: bool = False


class WorkGroup(_Strict):
    company: str = Field(min_length=1)
    role: str = Field(min_length=1)
    period: str = Field(min_length=1)
    blocks: dict[str, WorkItemBlock] = Field(min_length=1)


class OpenSourceBlock(_Strict):
    name: str = Field(min_length=1)
    sub: str = ''
    pill: str = ''
    tags: list[str] = Field(default_factory=list)
    html: str = Field(min_length=1)


class SkillBlock(_Strict):
    label: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    html: str = Field(min_length=1)
    opt_in_only: bool = False


class PresetProjectRef(_Strict):
    id: str = Field(min_length=1)
    mode: Literal['general', 'voice', 'auto'] = 'general'
    blocks: list[str] = Field(min_length=1)


class PresetWorkRef(_Strict):
    id: str = Field(min_length=1)
    blocks: list[str] = Field(min_length=1)


class ResumePreset(_Strict):
    role: str = Field(min_length=1)
    meta_line1: str = Field(min_length=1)
    projects: list[PresetProjectRef] = Field(default_factory=list)
    work: list[PresetWorkRef] = Field(default_factory=list)
    open_source: list[str] = Field(default_factory=list)
    skills: list[str] = Field(min_length=1)
    max_skills: int = Field(default=4, ge=1, le=8)


class TruthBlocksDocument(_Strict):
    version: int = Field(default=3, ge=1)
    updated: str = ''
    profile: ProfileBlock
    city_availability_rules: list[CityAvailabilityRule] = Field(default_factory=list)
    presets: dict[str, ResumePreset] = Field(min_length=1)
    projects: dict[str, ProjectGroup] = Field(default_factory=dict)
    work: dict[str, WorkGroup] = Field(default_factory=dict)
    open_source: dict[str, OpenSourceBlock] = Field(default_factory=dict)
    skills: dict[str, SkillBlock] = Field(min_length=1)

    @model_validator(mode='after')
    def validate_references(self) -> 'TruthBlocksDocument':
        for preset_name, preset in self.presets.items():
            for pref in preset.projects:
                if pref.id not in self.projects:
                    raise ValueError(f'Preset {preset_name} references unknown project {pref.id}')
                for bid in pref.blocks:
                    if bid not in self.projects[pref.id].blocks:
                        raise ValueError(f'Preset {preset_name} references unknown project block {pref.id}.{bid}')
            for wref in preset.work:
                if wref.id not in self.work:
                    raise ValueError(f'Preset {preset_name} references unknown work {wref.id}')
                for bid in wref.blocks:
                    if bid not in self.work[wref.id].blocks:
                        raise ValueError(f'Preset {preset_name} references unknown work block {wref.id}.{bid}')
            for oid in preset.open_source:
                if oid not in self.open_source:
                    raise ValueError(f'Preset {preset_name} references unknown open_source {oid}')
            for sid in preset.skills:
                if sid not in self.skills:
                    raise ValueError(f'Preset {preset_name} references unknown skill {sid}')
        return self


_BOLD_RE = re.compile(r'<b>(.*?)</b>', flags=re.S | re.I)


def sanitize_inline_html(raw: str) -> str:
    """Escape all HTML except explicit paired <b>...</b> emphasis spans."""
    parts: list[str] = []
    pos = 0
    for match in _BOLD_RE.finditer(raw):
        parts.append(html.escape(raw[pos:match.start()], quote=True))
        parts.append('<b>' + html.escape(match.group(1), quote=True) + '</b>')
        pos = match.end()
    parts.append(html.escape(raw[pos:], quote=True))
    return ''.join(parts)


def strip_inline_html(raw: str) -> str:
    return re.sub(r'</?b>', '', raw, flags=re.I)


def _jd_terms(jd: str) -> set[str]:
    return set(re.findall(r'[a-z][a-z0-9+#.-]+|[\u4e00-\u9fff]{2}', (jd or '').casefold()))


def _relevance(tags: list[str], body: str, terms: set[str]) -> int:
    if not terms:
        return 0
    tag_hits = sum(2 for tag in tags if tag.casefold() in terms or any(t in tag.casefold() for t in terms if len(t) >= 2))
    plain = strip_inline_html(body).casefold()
    text_hits = sum(1 for term in terms if term in plain)
    return tag_hits + text_hits


def resolve_meta_line(doc: TruthBlocksDocument, preset: ResumePreset, city: str = '') -> str:
    city_clean = (city or '').strip()
    if city_clean:
        for rule in doc.city_availability_rules:
            if any(c and c in city_clean for c in rule.cities):
                return rule.meta_line1
    return preset.meta_line1


def select_skills(doc: TruthBlocksDocument, preset: ResumePreset, jd: str = '') -> list[str]:
    """Select and deterministically order skills from truth blocks.

    Opt-in vertical skills (opt_in_only=True) are never leaked into generic output
    unless explicitly listed in the preset OR directly matched by JD tags.
    """
    terms = _jd_terms(jd)
    base_ids = list(dict.fromkeys(preset.skills))
    if not terms:
        return [sid for sid in base_ids if sid in doc.skills][:preset.max_skills]

    # Eligible pool: preset skills + any opt-in skill whose explicit tags hit the JD.
    candidates: list[str] = list(base_ids)
    matched_opt_in: set[str] = set()
    for sid, skill in doc.skills.items():
        if skill.opt_in_only:
            tag_hit = any(tag.casefold() in terms for tag in skill.tags)
            if tag_hit:
                matched_opt_in.add(sid)
                if sid not in candidates:
                    candidates.append(sid)
            continue
        if sid not in candidates and _relevance(skill.tags, skill.html, terms) > 0:
            candidates.append(sid)

    order_index = {sid: idx for idx, sid in enumerate(candidates)}
    ranked = sorted(
        candidates,
        key=lambda sid: (
            0 if sid in matched_opt_in else 1,
            -_relevance(doc.skills[sid].tags, doc.skills[sid].html, terms),
            order_index[sid],
        ),
    )
    return ranked[:preset.max_skills]


@dataclass(frozen=True)
class ComposedResume:
    preset: str
    meta_line1: str
    selected_skills: tuple[str, ...]
    selected_block_ids: tuple[str, ...]
    markdown: str
    html: str


def extract_avatar_data_uri(template_html: str) -> str:
    if not template_html:
        return ''
    match = re.search(r'src="(data:image/[^"]+)"', template_html)
    return match.group(1) if match else ''


def compose_resume(
    doc: TruthBlocksDocument,
    *,
    preset: str = 'general',
    jd: str = '',
    city: str = '',
    avatar_uri: str = '',
) -> ComposedResume:
    if preset not in doc.presets:
        raise ValueError(f'Unknown resume preset: {preset}')
    p = doc.presets[preset]
    terms = _jd_terms(jd)
    meta_line1 = resolve_meta_line(doc, p, city=city)
    skill_ids = select_skills(doc, p, jd=jd)

    selected_block_ids: list[str] = list(skill_ids)
    md_lines: list[str] = [
        f'# {doc.profile.name} · {p.role}',
        meta_line1,
        '',
        '## 专业技能',
    ]

    skill_lis: list[str] = []
    for sid in skill_ids:
        sk = doc.skills[sid]
        skill_lis.append(f'<li><b>{html.escape(sk.label, quote=True)}</b>：{sanitize_inline_html(sk.html)}</li>')
        md_lines.append(f'- {sk.label}：{strip_inline_html(sk.html)}')

    proj_parts: list[str] = []
    if p.projects:
        md_lines.extend(['', '## 项目经历'])
    for pref in p.projects:
        grp = doc.projects[pref.id]
        mode = pref.mode
        if mode == 'auto':
            voice_opt = any(
                blk.opt_in_only and any(t.casefold() in terms for t in blk.tags)
                for blk in grp.blocks.values()
            )
            mode = 'voice' if voice_opt else 'general'
        sub = grp.sub_voice if mode == 'voice' and grp.sub_voice else grp.sub_general
        pill = grp.pill_voice if mode == 'voice' and grp.pill_voice else grp.pill_general
        block_ids = list(dict.fromkeys(pref.blocks))
        if terms:
            # Swap in matching opt-in project block when mode resolved to voice/auto and keep size bounded.
            opt_in_hits = [
                bid for bid, blk in grp.blocks.items()
                if blk.opt_in_only and bid not in block_ids and any(t.casefold() in terms for t in blk.tags)
            ]
            if opt_in_hits:
                block_ids = (opt_in_hits + block_ids)[:len(block_ids)]
            idx_map = {bid: idx for idx, bid in enumerate(block_ids)}
            block_ids = sorted(
                block_ids,
                key=lambda bid: (-_relevance(grp.blocks[bid].tags, grp.blocks[bid].html, terms), idx_map[bid]),
            )
        lis: list[str] = []
        md_lines.append(f'### {grp.name}｜{sub}（{pill}）')
        for bid in block_ids:
            blk = grp.blocks[bid]
            selected_block_ids.append(f'{pref.id}:{bid}')
            lis.append(f'<li><b>{html.escape(blk.label, quote=True)}</b>：{sanitize_inline_html(blk.html)}</li>')
            md_lines.append(f'- {blk.label}：{strip_inline_html(blk.html)}')
        proj_parts.append(
            '<div class="item">'
            f'  <div class="t"><div class="n">{html.escape(grp.name, quote=True)}<span>{html.escape(sub, quote=True)}</span></div>'
            f'  <div class="r">{html.escape(pill, quote=True)}</div></div>'
            f'  <ul class="indent">{"".join(lis)}</ul>'
            '</div>'
        )

    work_parts: list[str] = []
    if p.work:
        md_lines.extend(['', '## 工作经历'])
    for wref in p.work:
        grp = doc.work[wref.id]
        block_ids = list(dict.fromkeys(wref.blocks))
        if terms and len(block_ids) > 1:
            idx_map = {bid: idx for idx, bid in enumerate(block_ids)}
            block_ids = sorted(
                block_ids,
                key=lambda bid: (-_relevance(grp.blocks[bid].tags, grp.blocks[bid].html, terms), idx_map[bid]),
            )
        header = (
            '<div class="job">'
            f'<div><span class="co">{html.escape(grp.company, quote=True)}</span>'
            f'<span class="ti">{html.escape(grp.role, quote=True)}</span></div>'
            f'<span class="dt">{html.escape(grp.period, quote=True)}</span>'
            '</div>'
        )
        md_lines.append(f'### {grp.company}｜{grp.role} · {grp.period}')
        first = grp.blocks[block_ids[0]]
        if first.pill:
            cards: list[str] = []
            for bid in block_ids:
                blk = grp.blocks[bid]
                selected_block_ids.append(f'{wref.id}:{bid}')
                cards.append(
                    '<div class="item">'
                    f'  <div class="t"><div class="n">{html.escape(blk.name, quote=True)}<span>{html.escape(blk.sub, quote=True)}</span></div>'
                    f'  <div class="r">{html.escape(blk.pill, quote=True)}</div></div>'
                    f'  <p>{sanitize_inline_html(blk.html)}</p>'
                    '</div>'
                )
                md_lines.append(f'- {blk.name}（{blk.pill}）：{strip_inline_html(blk.html)}')
            work_parts.append(f'<div class="work-group">{header}<div class="cards">{"".join(cards)}</div></div>')
        else:
            lis = []
            for bid in block_ids:
                blk = grp.blocks[bid]
                selected_block_ids.append(f'{wref.id}:{bid}')
                if blk.label:
                    lis.append(f'<li><b>{html.escape(blk.label, quote=True)}</b>：{sanitize_inline_html(blk.html)}</li>')
                    md_lines.append(f'- {blk.label}：{strip_inline_html(blk.html)}')
                else:
                    lis.append(f'<li>{sanitize_inline_html(blk.html)}</li>')
                    md_lines.append(f'- {strip_inline_html(blk.html)}')
            work_parts.append(f'<div class="work-group compact">{header}<ul>{"".join(lis)}</ul></div>')

    oss_section = ''
    if p.open_source:
        md_lines.extend(['', '## 开源代表作'])
        cards = []
        for oid in dict.fromkeys(p.open_source):
            blk = doc.open_source[oid]
            selected_block_ids.append(f'oss:{oid}')
            cards.append(
                '<div class="item">'
                f'  <div class="t"><div class="n">{html.escape(blk.name, quote=True)}<span>{html.escape(blk.sub, quote=True)}</span></div>'
                f'  <div class="r">{html.escape(blk.pill, quote=True)}</div></div>'
                f'  <p>{sanitize_inline_html(blk.html)}</p>'
                '</div>'
            )
            md_lines.append(f'- {blk.name}（{blk.pill}）：{strip_inline_html(blk.html)}')
        oss_section = f'<section><h2>开源代表作</h2><div class="cards">{"".join(cards)}</div></section>'

    edu = doc.profile.education
    md_lines.extend([
        '',
        '## 教育背景',
        f'- {edu.school}｜{edu.major} · {edu.period}',
        f'- {strip_inline_html(edu.details)}',
    ])

    contact_parts: list[str] = []
    if doc.profile.phone:
        contact_parts.append(f'电话 {html.escape(doc.profile.phone, quote=True)}')
    if doc.profile.email:
        contact_parts.append(f'邮箱 {html.escape(doc.profile.email, quote=True)}')
    link_parts: list[str] = []
    if doc.profile.homepage:
        hp = html.escape(doc.profile.homepage, quote=True)
        link_parts.append(f'个人主页 <a href="https://{hp}">{hp}</a>')
    if doc.profile.github:
        gh = html.escape(doc.profile.github, quote=True)
        link_parts.append(f'GitHub <a href="https://{gh}">{gh}</a>')
    meta_rows = [html.escape(meta_line1, quote=True)]
    if contact_parts:
        meta_rows.append(' &nbsp;·&nbsp; '.join(contact_parts))
    if link_parts:
        meta_rows.append(' &nbsp;·&nbsp; '.join(link_parts))
    img_tag = f'<img src="{html.escape(avatar_uri, quote=True)}" alt="">' if avatar_uri else ''

    rendered_html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{html.escape(doc.profile.name, quote=True)} · {html.escape(p.role, quote=True)}</title>
<style>
@page {{ size: A4; margin: 10mm 14mm 10mm; }}
:root {{ --ink: #1c1f24; --sub: #5b626c; --accent: #1f4e79; --tint: #eef3f8; }}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{ height: 277mm; }}
body {{
  font-family: "PingFang SC", "Hiragino Sans GB", -apple-system, sans-serif;
  color: var(--ink); font-size: 9.15pt; line-height: 1.54;
  -webkit-print-color-adjust: exact; print-color-adjust: exact;
  display: flex; flex-direction: column; justify-content: space-between;
}}
b {{ font-weight: 600; color: rgb(16, 20, 24); }}
.head {{ display: flex; justify-content: space-between; align-items: flex-start; }}
.head h1 {{ font-size: 25pt; font-weight: 700; line-height: 1.1; letter-spacing: 2px; display: inline-block; }}
.head .role {{ font-size: 12.6pt; font-weight: 700; color: var(--accent); margin-left: 11px; }}
.head .meta {{ color: #3d434b; margin-top: 6px; line-height: 1.72; font-size: 9.4pt; }}
.head img {{ width: 23.5mm; height: 31.3mm; object-fit: cover; border-radius: 2px; }}
section {{ width: 100%; }}
h2 {{ font-size: 11.4pt; font-weight: 700; color: var(--accent); border-bottom: 1.4px solid var(--accent); padding-bottom: 2.5px; margin-bottom: 7px; letter-spacing: 0.4px; }}
ul {{ list-style: none; }}
li {{ position: relative; padding-left: 12px; margin-bottom: 4.5px; text-align: justify; }}
li:last-child {{ margin-bottom: 0; }}
li::before {{ content: ""; position: absolute; left: 1.5px; top: 0.65em; width: 4.2px; height: 4.2px; border-radius: 50%; background: var(--accent); }}
ul.indent {{ padding-left: 10px; margin-top: 4px; }}
.job {{ display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 5px; }}
.job .co {{ font-weight: 700; font-size: 10.4pt; }}
.job .ti {{ font-weight: 700; color: var(--accent); margin-left: 9px; font-size: 9.6pt; }}
.job .dt {{ color: var(--sub); font-size: 8.85pt; white-space: nowrap; }}
.cards {{ display: flex; flex-direction: column; gap: 8px; }}
.item {{ break-inside: avoid; }}
.item .t {{ display: flex; justify-content: space-between; align-items: baseline; border-left: 3px solid var(--accent); padding-left: 8px; margin-bottom: 3px; }}
.item .t .n {{ font-weight: 700; font-size: 9.9pt; }}
.item .t .n span {{ font-weight: 400; color: var(--sub); font-size: 8.8pt; margin-left: 7px; }}
.item .t .r {{ font-weight: 600; color: var(--accent); background: var(--tint); padding: 0.5px 8px; border-radius: 3px; font-size: 8.6pt; white-space: nowrap; }}
.item p {{ padding-left: 11px; text-align: justify; }}
.work-group.compact {{ margin-top: 9px; }}
.work-group.compact .job {{ margin-bottom: 3px; }}
.edu-details {{ margin-top: 2px; color: #32383f; font-size: 9.1pt; }}
a {{ color: inherit; text-decoration: none; }}
</style>
</head>
<body>
<header class="head">
  <div>
    <h1>{html.escape(doc.profile.name, quote=True)}</h1><span class="role">{html.escape(p.role, quote=True)}</span>
    <div class="meta">{'<br>'.join(meta_rows)}</div>
  </div>
  {img_tag}
</header>
<section><h2>专业技能</h2><ul>{"".join(skill_lis)}</ul></section>
<section><h2>项目经历</h2>{"".join(proj_parts)}</section>
<section><h2>工作经历</h2>{"".join(work_parts)}</section>
{oss_section}
<section>
  <h2>教育背景</h2>
  <div class="job" style="margin-bottom:2px">
    <div><span class="co">{html.escape(edu.school, quote=True)}</span><span class="ti">{html.escape(edu.major, quote=True)}</span></div>
    <span class="dt">{html.escape(edu.period, quote=True)}</span>
  </div>
  <div class="edu-details">{sanitize_inline_html(edu.details)}</div>
</section>
</body>
</html>
"""
    return ComposedResume(
        preset=preset,
        meta_line1=meta_line1,
        selected_skills=tuple(skill_ids),
        selected_block_ids=tuple(selected_block_ids),
        markdown='\n'.join(md_lines) + '\n',
        html=rendered_html,
    )
