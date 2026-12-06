"""Concise job context extracted locally, without model calls or inferred facts."""
import re


_REST_DAYS = (
    ('双休', r'双休|周末双休|做五休二|五天工作制|双休日'),
    ('大小周', r'大小周'), ('单休', r'单休'), ('排班/轮休', r'排班|轮休'),
)
_SCHEDULE = (
    ('弹性工作', r'弹性工作|弹性打卡|不打卡'),
    ('远程办公', r'远程办公|居家办公|全远程|\bRemote\b'),
    ('混合办公', r'混合办公|部分远程'),
    ('六险一金', r'六险一金'), ('五险一金', r'五险一金'),
    ('补充医疗', r'补充医疗'), ('年终奖', r'年终奖'),
)
_SALARY_MONTHS = re.compile(
    r'(?<!\d)(1[0-9]|2[0-4])(?:\s*([-~～–—至到])\s*(1[0-9]|2[0-4]))?'
    r'\s*(?:薪|个?月(?:薪资|工资|薪酬))')


def _salary_structure(text):
    tags = []
    for match in _SALARY_MONTHS.finditer(text):
        tag = match[1] + (match[2] + match[3] if match[3] else '') + '薪'
        if tag not in tags:
            tags.append(tag)
    if not tags and '年底双薪' in text:
        tags.append('13薪')
    return ' / '.join(tags)


_TECH = (
    ('Agent', r'\bagents?\b|智能体'), ('LLM/大模型', r'\bLLMs?\b|大模型'),
    ('RAG', r'\bRAG\b'), ('LangChain/LangGraph', r'\b(?:LangChain|LangGraph)\b'),
    ('MCP', r'\bMCP\b'), ('Python', r'\bPython\b'), ('FastAPI', r'\bFastAPI\b'),
    ('Java', r'\bJava\b'), ('Go', r'\b(?:Go|Golang)\b'),
    ('微调/SFT', r'微调|\bSFT\b'), ('向量库/Milvus/ES', r'向量库|向量数据库|\b(?:Milvus|ES|Elasticsearch)\b'),
    ('多模态', r'多模态'), ('Dify/Coze', r'\b(?:Dify|Coze)\b'),
    ('K8s/Docker', r'\b(?:K8s|Kubernetes|Docker)\b'),
)
_HEADER = re.compile(r'^(?:岗位职责|工作职责|工作内容|职位描述|岗位描述|职责描述|任职要求|岗位要求|职位要求|福利待遇|薪资福利)\s*[:：]?\s*')
_BULLET = re.compile(r'^\s*(?:[-*•·●]+|[（(]?\d+[）).、：:]|[一二三四五六七八九十]+[、.])\s*')


def _snippet(jd):
    lines = []
    for raw in jd.splitlines():
        line = _BULLET.sub('', raw.strip())
        line = _HEADER.sub('', line)
        line = _BULLET.sub('', line).strip()
        if line:
            lines.append(re.sub(r'\s+', ' ', line))
    # Prefer an explicit responsibility to an introduction or benefits line.
    line = next((line for line in lines if re.search(r'负责|参与|开发|设计|搭建|维护|优化|实现', line)),
                lines[0] if lines else '')
    return line[:99] + '…' if len(line) > 100 else line


def job_context_rows(job: dict) -> list[tuple[str, str]]:
    """Return supplied metadata, with an explicit rest-day status even without a JD."""
    values = {key: str(job.get(key) or '').strip()
              for key in ('salary', 'city', 'experience', 'education', 'jd')}
    rows = []
    salary_structure = _salary_structure(values['jd'])
    if salary_structure and not _salary_structure(values['salary']):
        if values['salary']:
            values['salary'] += f'（{salary_structure}）'
        else:
            rows.append(('薪资结构', salary_structure))
    for key, label in (('salary', '薪资'), ('city', '城市')):
        if values[key]:
            rows.append((label, values[key]))
    requirements = [values[key] for key in ('experience', 'education') if values[key]]
    if requirements:
        rows.append(('要求', ' / '.join(requirements)))
    jd = values['jd']
    rest_days = [label for label, pattern in _REST_DAYS if re.search(pattern, jd, re.I)]
    rows.append(('是否双休', rest_days[0] if len(rest_days) == 1 else '不确定'))
    if jd:
        tags = [label for label, pattern in _SCHEDULE if re.search(pattern, jd, re.I)]
        hours = re.findall(r'(?<!\d)(?:[01]?\d|2[0-3])[:：][0-5]\d\s*[-–—~～至到]\s*(?:[01]?\d|2[0-3])[:：][0-5]\d|[朝早]九晚六', jd)
        tags.extend(dict.fromkeys(re.sub(r'\s+', '', hour) for hour in hours))
        if tags:
            rows.append(('作息/福利', ' / '.join(tags)))
        tech = [label for label, pattern in _TECH if re.search(pattern, jd, re.I)][:6]
        summary = ('[' + ' / '.join(tech) + '] ' if tech else '') + _snippet(jd)
        if summary:
            rows.append(('岗位要点', summary))
    return rows
