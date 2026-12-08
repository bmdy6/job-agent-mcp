"""Pure HTML/SVG renderer; no assets, JavaScript, network or hidden private payload."""
from html import escape
from urllib.parse import urlsplit
from job_agent.platforms.spec import PLATFORM_LABELS

PLATFORMS = {**PLATFORM_LABELS, 'zhilian': '智联招聘', '51job': '前程无忧'}
STATUS = {'sent': '成功', 'replied': '已回复', 'resume_sent': '简历已发',
          'needs_resume': '待补简历', 'follow_up_sent': '已跟进', 'pending': '待续',
          'failed': '失败', 'unverified': '回执未确认', 'skipped': '已跳过',
          'rejected': '已拒绝', 'approved': '已确认', 'recorded_applied': '已记录投递'}
MONITOR = {'ok': '正常', 'running': '运行中', 'login_paused': '未登录，已暂停',
           'login_required': '未登录', 'risk_control_paused': '风控暂停',
           'platform_paused': '平台暂停', 'unknown': '未记录', 'disabled': '未启用',
           'browser_error': '浏览器异常', 'platform_busy': '平台占用',
           'rate_deferred': '等待频率限制', 'empty': '暂无新消息'}
CATEGORIES = {'interview': '面试邀约', 'resume_request': '索要简历', 'rejection': '拒绝',
              'question': '询问', 'other': '其他', 'unclassified': '待分类'}
CSS = '''
:root{--paper:#f4f2ec;--surface:#fffefa;--ink:#23332f;--muted:#5f6c65;--line:#d7dcd3;--accent:#176d5c;--wash:#e7eee6}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:1440px;margin:auto;padding:32px}header{border-top:5px solid var(--accent);padding:20px 0 24px;display:flex;align-items:center;justify-content:space-between;gap:16px}h1{font-size:30px;line-height:1.3;letter-spacing:.04em;margin:6px 0}h2{font-size:19px;margin:0 0 16px}h3{font-size:15px;margin:0 0 8px}p{margin:8px 0}.eyebrow{font-size:12px;letter-spacing:.14em;color:var(--accent);font-weight:700}.muted,small{color:var(--muted)}.stamp{text-align:right;font-size:12px}.tag{display:inline-block;border:1px solid var(--line);padding:3px 10px;border-radius:4px;background:var(--surface)}
.metrics{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));border-block:1px solid var(--line);margin-bottom:24px;background:var(--surface)}.metric{padding:20px 16px;border-right:1px solid var(--line)}.metric:last-child{border:0}.metric strong{display:block;font-size:32px;line-height:1.4;font-variant-numeric:tabular-nums;color:var(--accent)}.metric span{font-size:12px;color:var(--muted)}
section{background:var(--surface);border:1px solid var(--line);border-radius:4px;padding:24px;margin-bottom:24px;min-width:0}.split{display:grid;grid-template-columns:1fr 1.4fr;gap:24px}.split section{margin-bottom:0}.split{margin-bottom:24px}.note{font-size:12px;color:var(--muted)}.section-head{display:flex;align-items:baseline;justify-content:space-between;gap:16px;flex-wrap:wrap}.section-head h2{margin-bottom:12px}
.charts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}.chart{min-width:0}.chart svg{width:100%;display:block}.gridline{stroke:var(--line);stroke-width:1}.axis{fill:var(--muted);font-size:10px}.applied{fill:var(--accent)}.reply-line{fill:none;stroke:var(--ink);stroke-width:2;stroke-dasharray:4 3}.reply-dot{fill:var(--surface);stroke:var(--ink);stroke-width:1.5}.legend{display:flex;gap:16px;font-size:12px;color:var(--muted)}.legend i{display:inline-block;width:14px;height:8px;background:var(--accent);margin-right:6px}.legend .dash{height:0;border-top:2px dashed var(--ink);background:none;vertical-align:middle}
.ops code{overflow-wrap:anywhere}.ops td,.ops th{padding:6px 12px}.ops h3{margin-top:16px}.heartbeat{border-top:1px solid var(--line);margin-top:20px;padding-top:12px;font-size:12px}.heartbeat p{margin:4px 0}
.scroll{overflow:auto;max-width:100%}table{width:100%;border-collapse:collapse;font-size:12px;text-align:left}caption{text-align:left;color:var(--muted);padding-bottom:8px}th{color:var(--muted);font-weight:500;background:var(--paper);white-space:nowrap}td,th{padding:12px;border-bottom:1px solid var(--line);vertical-align:top}td{overflow-wrap:anywhere;min-width:72px}td.company,td.title{min-width:120px;max-width:220px}.nowrap{white-space:nowrap}a{color:var(--accent);text-underline-offset:3px}a:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:4px}.empty{color:var(--muted);padding:20px 0}.excerpt{max-width:340px;min-width:160px}.pill{padding:2px 6px;background:var(--wash);border-radius:3px;white-space:nowrap}details{margin-top:12px}summary{cursor:pointer;color:var(--accent);font-size:12px;min-height:24px}footer{color:var(--muted);font-size:12px;padding-bottom:16px}
.action-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}.action-card{padding:18px;background:var(--wash);border-radius:10px;display:flex;flex-direction:column;gap:6px}.action-card strong{font-size:36px;line-height:1.2;font-variant-numeric:tabular-nums}.recovery{padding:12px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}.attention{border-top:3px solid var(--accent)}.first-run code{overflow-wrap:anywhere}section{border-radius:12px}summary{font-size:14px;font-weight:600;padding:8px 0}details>h2{margin-top:12px}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--paper:#151c20;--surface:#1e282c;--ink:#e3ece8;--muted:#b1c2ba;--line:#3c4d48;--accent:#8dd9c2;--wash:#2a3b35}}
@media(max-width:600px){.action-grid{grid-template-columns:1fr}.action-card strong{font-size:28px}}
@media(max-width:1024px){.split{grid-template-columns:1fr}}
@media(max-width:600px){main{padding:16px}header{align-items:flex-start;flex-direction:column;padding:16px 0}.stamp{text-align:left}h1{font-size:26px}.metrics{grid-template-columns:repeat(3,minmax(0,1fr))}.metric{padding:12px 8px;border-bottom:1px solid var(--line)}.metric strong{font-size:25px}.metric:nth-child(3n){border-right:0}.metric:nth-child(n+4){border-bottom:0}section{padding:16px;margin-bottom:16px}.split{gap:16px;margin-bottom:16px}.charts{grid-template-columns:1fr}h2{font-size:17px}}
'''


def e(value):
    return escape(str(value if value is not None else '—'), quote=True)


def platform(value):
    return e(PLATFORMS.get(value, value))


def rate(value):
    return f'{value:.1%}' if value is not None else '—'


def time_text(value, zone):
    from zoneinfo import ZoneInfo
    return value.astimezone(ZoneInfo(zone)).strftime('%m-%d %H:%M') if value else '时间未知'


def link(url, label):
    try:
        parsed = urlsplit(url or '')
        safe = parsed.scheme in {'http', 'https'} and parsed.hostname and not parsed.username and not parsed.password
    except ValueError:
        safe = False
    return f'<a href="{e(url)}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">{e(label)} ↗</a>' if safe else '—'


def table(headers, rows, empty):
    if not rows:
        return f'<p class="empty">{e(empty)}</p>'
    return '<div class="scroll" tabindex="0" role="region" aria-label="可横向滚动的数据表"><table><thead><tr>' + ''.join(f'<th scope="col">{e(h)}</th>' for h in headers) + '</tr></thead><tbody>' + ''.join('<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>' for row in rows) + '</tbody></table></div>'


def trend_chart(rows, name):
    maximum = max(1, *(max(r['applied'], r['replied']) for r in rows))
    y = lambda value: 132 - value / maximum * 100
    parts = [f'<svg viewBox="0 0 350 160" role="img" aria-label="{e(name)}近14天投递与回复趋势">']
    for value in sorted({0, maximum // 2, maximum}):
        parts.append(f'<line class="gridline" x1="28" x2="340" y1="{y(value)}" y2="{y(value)}"/><text class="axis" x="2" y="{y(value)+4}">{value}</text>')
    points = []
    for i, row in enumerate(rows):
        x = 39 + i * 23
        label = f"{row['date']} · 投递 {row['applied']} · 回复 {row['replied']}"
        parts.append(f'<rect class="applied" x="{x-5}" y="{y(row["applied"])}" width="10" height="{132-y(row["applied"])}"><title>{e(label)}</title></rect>')
        points.append(f'{x},{y(row["replied"])}')
        if i in (0, 4, 9, 13):
            parts.append(f'<text class="axis" text-anchor="middle" x="{x}" y="153">{row["date"][5:].replace("-", "/")}</text>')
    parts.append(f'<polyline class="reply-line" points="{" ".join(points)}"/>')
    for i, row in enumerate(rows):
        parts.append(f'<circle class="reply-dot" cx="{39+i*23}" cy="{y(row["replied"])}" r="2.5"><title>{e(row["date"])} · 回复 {row["replied"]}</title></circle>')
    return ''.join(parts) + '</svg>'


def render_ops(data):
    ops = data['ops']
    zone = data['timezone']
    from zoneinfo import ZoneInfo
    check = ops['check_time'].astimezone(ZoneInfo(zone)) if ops['check_time'] else None
    current = check and check.date() == data['now'].date() and check <= data['now']
    check_text = check.strftime('%Y-%m-%d %H:%M') if check else '暂无自检'
    counts_caption = '今日投递自检' if current else '上次投递自检（日期见上）'
    parts = ['<section class="ops"><h2>自动运维</h2><p>运维 ' + ('已启用' if ops['enabled'] else '未启用') +
        ' · 自动合并 ' + ('已启用' if ops['auto_merge'] else '未启用') +
        ' · 待本人回复 ' + str(data['reply_details']['pending_count']) + '</p><p>最近自检 ' + e(check_text) +
        ' · 数据库 ' + e(ops['database']) + ' · 自检部署状态 ' + e(ops['deployment']) + '</p>']
    if ops['deployed_sha']:
        parts.append('<p>最近记录的成功部署 <code>' + e(ops['deployed_sha']) + '</code> · ' + e(ops['deployed_at'].astimezone(ZoneInfo(zone)).strftime('%Y-%m-%d %H:%M')) + '</p>')
    else:
        parts.append('<p>暂无自动运维部署版本记录</p>')
    parts.append('<h3>' + counts_caption + '</h3>' + table(['平台','成功','不明','失败'],
        [[platform(r['platform']),e(r['sent']),e(r['unknown']),e(r['failed'])] for r in ops['counts']], '暂无投递自检记录'))
    for owner in ('auto-ops','codex-deep','user'):
        entries=[r for r in ops.get('incidents',[]) if r['owner']==owner]
        parts.append('<h3>待处理问题 · '+e(owner)+' · '+str(len(entries))+'</h3>'+table(
            ['指纹','平台','原因码','状态','次数','Issue','PR'],
            [[e(r['fingerprint']),platform(r['platform']),e(r['reason_code']),e(r['status']),str(r['count']),
              e(r.get('issue')),e(r.get('pr'))] for r in entries],'暂无待处理问题'))
    tasks = ops['tasks']
    parts.append(f'<h3>事项及 PR 记录 · {ops["task_count"]}</h3>' + table(['Issue','PR','修复阶段','本地检查阶段'],
        [[e('#'+str(r['issue']) if r['issue'] else None),e('#'+str(r['pr']) if r['pr'] else None),
         e(r['phase']),e(r['local_phase'])] for r in tasks], '暂无未结束的事项或本地 PR 记录') +
        '<p class="note">最多 10 条，来自本地运维记录。PR 是否仍开放未实时核验。</p>')
    parts.append('<details><summary>问题与运行状态</summary>' +
        table(['平台','原因码','次数','需本人处理'], [[platform(r['platform']),e(r['reason']),str(r['count']),
        '是' if r['user_required'] else '否'] for r in ops['problems']], '暂无自检问题记录') +
        table(['修复阶段','任务数'], [[e(k),str(v)] for k,v in sorted(ops['phases'].items())], '暂无运维任务记录'))
    parts.append('<h3>各平台状态</h3><p class="note">状态文件的最后记录，含额度预留 / 尝试。</p>')
    rows=[]
    for row in data['platforms']:
        pause = {'risk_control':'风控暂停', 'login_required':'未登录，已暂停'}.get(row['pause'], '已暂停：'+row['pause'] if row['pause'] else '无暂停记录')
        rows.append([platform(row['platform']),e('已启用' if row['enabled'] else '未启用投递'),
            e(f'{row["used"]} / {row["limit"] if row["limit"] is not None else "不限"}'), e(pause),
            e(MONITOR.get(row['monitor_status'],row['monitor_status'])),e(row['stage']+' / '+row['reason_code']),
            e(time_text(row['last_poll'],zone)),e(time_text(row['last_success'],zone))])
    parts.append(table(['平台','投递','今日额度','暂停','最近监听','阶段 / 原因码','最近轮询','最近成功'],rows,'暂无平台状态记录'))
    parts.append('<div class="heartbeat"><b>心跳状态</b>')
    if data['heartbeat']:
        for code, message in data['heartbeat'].items():
            parts.append(f'<p>{e(code)} · {e(message)}</p>')
    else:
        parts.append('<p>正常 · 最近轮询在心跳阈值内</p>')
    parts.append('<p class="note">复用现有心跳判断；本页面只读取状态，不发送告警。</p></div></details></section>')
    return ''.join(parts)


def redacted_data(data):
    """Copy the projection and remove identifying free text before HTML rendering."""
    hidden = {'company', 'title', 'salary', 'city', 'excerpt', 'time_text', 'greeting_version',
              'hr_name', 'description', 'jd', 'body', 'question', 'match_points', 'pdf_path', 'pdf_sha256', 'batch_token'}
    def mask(value):
        if isinstance(value, dict):
            return {key: ('' if key.endswith('url') else '已隐藏' if key in hidden else mask(item))
                    for key, item in value.items()}
        if isinstance(value, list):
            return [mask(item) for item in value]
        return value
    return mask(data)


def recovery_hint(row):
    reason = row['pause'] or row['reason_code']
    if reason in {'login_required', 'login_paused'}:
        return '本人在原站完成登录，再显式运行 job-agent doctor --live-probe --platform ' + row['platform']
    if row['pause']:
        return '本人在原站解决风控或异常跳转后，运行 job-agent resume-platform ' + row['platform']
    return '先运行 job-agent doctor --pretty；本人检查原站与 Ego Lite，勿自动重试或重投'


def action_center(data):
    pending = data['reply_details']['pending_count']
    blocked = [r for r in data['platforms'] if r['pause'] or r['monitor_status'] in
               {'browser_error', 'login_required', 'login_paused', 'risk_control_paused', 'platform_paused'}]
    parts = ['<section class="attention" aria-labelledby="attention-title"><div class="section-head">'
             '<h2 id="attention-title">行动中心 / Attention Needed</h2><span class="tag">只读快照 · 不会发送</span></div><div class="action-grid">',
             f'<article class="action-card"><span>待本人回复 / Pending HR replies</span><strong>{pending}</strong><small>在下方「待本人回复」查看问题</small></article>',
             f'<article class="action-card"><span>今天投递岗位</span><strong>{data["today"]}</strong><small>按岗位去重，沿用已记录漏斗口径</small></article>',
             f'<article class="action-card"><span>需恢复的平台</span><strong>{len(blocked)}</strong><small>恢复前先处理原站原因</small></article></div>']
    for row in blocked:
        parts.append('<p class="recovery"><b>' + platform(row['platform']) + '</b> · ' + e(row['pause'] or row['reason_code']) + '<br>' + e(recovery_hint(row)) + '</p>')
    if not blocked:
        parts.append('<p class="note">暂无已记录的平台阻塞；登录状态需显式探测，未知状态不表示可投递。</p>')
    parts.append('</section>')
    if data['selection'].get('采集总数', 0) == 0 and not data['deliveries']:
        parts.append('<section class="first-run"><h2>从第一个岗位开始 / First run</h2><p>岗位池还是空的。先检查本地能力，再用隔离演练熟悉流程。</p><ol>'
                     '<li><code>job-agent doctor --pretty</code> — 查看能力和下一步</li>'
                     '<li><code>job-agent collect --once --dry-run --platform boss</code> — 合成岗位写入独立演练库</li>'
                     '<li><code>job-agent status</code> — 查看本地状态（真实岗位池仍为空）</li></ol>'
                     '<p class="note">真实采集需先配置关键词、城市并授权平台；投递需单独审核确认。</p></section>')
    return ''.join(parts)


def render(data, *, redact=False):
    if redact:
        data = redacted_data(data)

    totals = data['funnel']['total']
    zone = data['timezone']
    metrics = [('applied', '累计投递岗位', totals['applied']), ('companies', '累计投递公司', data['companies']),
               ('today', '今天投递', data['today']), ('replied', 'HR 回复岗位', totals['replied']),
               ('interview_invited', '面试邀约岗位', totals['interview_invited']), ('reply_rate', '回复率', rate(totals['reply_rate']))]
    parts = ['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
             '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">',
             '<meta name="referrer" content="no-referrer"><title>求职数据看板</title><style>', CSS, '</style></head><body><main>',
             '<header><div><div class="eyebrow">JOB AGENT / 求职记录</div><h1>求职数据看板</h1><p class="muted">投递、回应与下一次机会</p></div>',
             f'<div class="stamp"><span class="tag">静态数据快照</span><p>生成于 {e(data["now"].strftime("%Y-%m-%d %H:%M"))}<br>{e(zone)} · 重新生成以更新数据</p></div></header>', action_center(data), '<div class="metrics">']
    for key, label, value in metrics:
        parts.append(f'<div class="metric"><span>{label}</span><strong data-metric="{key}">{e(value)}</strong></div>')
    selection = data['selection']
    stages = [(label, selection.get(label)) for label in ('采集总数','初筛通过','AI评分','人工确认')]
    stages.extend((label, totals[key]) for label, key in [('投递','applied'),('回复','replied'),('面试邀约','interview_invited')])
    parts.append('</div><div class="split"><section><h2>全量求职漏斗</h2>' + table(['阶段','岗位数'],
        [[e(label), e(value)] for label,value in stages], '暂无记录') +
        '<p class="note">沿用漏斗的历史兼容口径，累计各阶段，阶段之间不要求逐级递减。</p>')
    groups = {g['key']: g for g in data['funnel']['groups']}
    rows = []
    for p in dict.fromkeys([*PLATFORMS, *groups]):
        group = groups.get(p, {})
        rows.append([platform(p), *(str(group.get(key, 0)) for key in ('applied','replied','interview_invited')), rate(group.get('reply_rate'))])
    parts.append('<h3>各平台投递与回复率</h3>' + table(['平台','投递','回复','面试邀约','回复率'], rows, '暂无记录') +
        '<p class="note">按岗位去重。BOSS 的成功是「沟通回执」，不等于简历送达；其他平台也以已有回执为准。面试邀约均待本人确认。</p></section><section><div class="section-head"><h2>近 14 天，每天的进展</h2><div class="legend"><span><i></i>投递</span><span><i class="dash"></i>回复</span></div></div><div class="charts">')
    for p in dict.fromkeys(r['platform'] for r in data['trend']):
        rows = [r for r in data['trend'] if r['platform'] == p]
        parts.append(f'<div class="chart"><h3>{platform(p)}</h3>{trend_chart(rows, PLATFORMS.get(p,p))}</div>')
    undated = data['undated']
    parts.append(f'</div><p class="note">按首次已知投递 / 首次已知回复日期去重，使用 {e(zone)}。缺少日期：投递 {undated["applied"]} 个、回复 {undated["replied"]} 个；不计入每日趋势和今天数字。</p>')
    parts.append('<details><summary>查看每日精确数值</summary>' + table(['日期', '平台', '投递', '回复'], [[e(r['date']),platform(r['platform']),str(r['applied']),str(r['replied'])] for r in data['trend']], '') + '</details></section></div>')
    parts.append('<section><h2>各岗位类型回复率</h2>' + table(['岗位类型','投递','回复','回复率'],
        [[e(r['role']), str(r['applied']), str(r['replied']), rate(r['rate'])] for r in data['roles']], '暂无投递') +
        '<p class="note">按原站标题关键词近似分类，每个已投递岗位计入一类；无法匹配归为其他，空标题归为未知。</p></section>')
    tailor_rows = []
    labels = {'pending_approval': '待人工审批', 'approved': '已批准待投', 'blocked': '阻断',
              'rejected': '已驳回', 'delivered': '已投递', 'attempted': '已尝试，需核验', 'running': '生成中'}
    for run in data.get('tailor_runs', []):
        status = run.get('delivery_status') if run.get('delivery_status') in {'delivered', 'attempted'} else run['status']
        ident = run['run_id']
        command = ('job-agent tailor approve ' + ident if status == 'pending_approval' else
                   'job-agent tailor deliver --id ' + ident if status == 'approved' and not run.get('batch_token') else
                   'job-agent tailor deliver --confirm ' + run['batch_token'] if status == 'approved' else 'job-agent tailor list')
        points = run.get('match_points', [])
        reasons = points if isinstance(points, str) else '；'.join(str(p) for p in points)
        reasons += f' · 匹配事实 {run.get("matched_facts", 0)} · 缺口 {run.get("gaps_count", 0)}'
        tailor_rows.append([f'<span class="pill">{e(labels.get(status, "状态未知"))}</span>', platform(run['platform']),
            e(run['company']), e(run['title']), e(run['city']), e(run['salary']),
            e(str(run.get('tier') or '未知') + ' · ' + str(run.get('tier_score', '未知')) + '分'),
            e(reasons), e(str(run.get('greeting_length', 0))+'字'),
            e('target.pdf 已生成，需手动上传' if run.get('pdf_ready') else 'target.pdf 未就绪'), '<code>'+e(command)+'</code>'])
    parts.append('<section><h2>定制待审与放行</h2>' + table(
        ['状态','平台','公司','岗位','城市','薪资','分层 / 分数','匹配理由','招呼语长度','PDF','下一步 CLI'],
        tailor_rows, '暂无定制记录') + '<p class="note">S 级优先展示；审批仅本地放行，投递须先预览再确认。target.pdf 需手动上传，平台回执不证明定制 PDF 已送达。</p></section>')
    details = data['reply_details']
    reasons = {'experience': '经验 / 年限', 'education': '学历 / 专业', 'position_filled': '招聘结束 / 暂停',
               'salary': '薪资 / 预算', 'location': '地点 / 通勤', 'unknown': '未说明或无法确认'}
    parts.append('<div class="split"><section><h2>HR 回复分类</h2>' + table(['分类','岗位数'],
        [[e(CATEGORIES.get(k,'待分类')),str(v)] for k,v in sorted(details['categories'].items())], '暂无完整 HR 回复') +
        '<p class="note">同一个岗位可出现在多个分类，每个分类内部去重；仅完整原站入站消息。</p></section>' +
        '<section><h2>拒绝原因</h2>' + table(['原文明确提及','岗位数'],
        [[e(reasons.get(k,reasons['unknown'])),str(v)] for k,v in sorted(details['rejections'].items())], '暂无拒绝记录') +
        '<p class="note">按每个岗位最后一条已分类拒绝消息的有限规则统计；不明确、多重匹配、仅有历史拒绝状态的归入未知。</p></section></div>')
    parts.append(f'<section id="pending-replies"><h2>待本人回复 · {details["pending_count"]}</h2>' + table(['平台','公司','岗位','回复分类','问题摘要','链接'],
        [[platform(r['platform']),e(r['company']),e(r['title']),e(CATEGORIES.get(r['category'],'待分类')),e(r['excerpt']),link(r['chat_url'],'聊天')] for r in details['pending']], '暂无待本人回复') +
        '<p class="note">最多展示 30 个岗位，仅含前 40 字；有更新的出站消息或后续拒绝的旧问题不再待回复。</p></section>')
    forms = {'online': '线上', 'onsite': '现场', 'phone': '电话', 'unknown': '未确认'}
    parts.append(f'<section><h2>已记录面试邀约 · {details["invitation_count"]}</h2>' + table(['时间','平台','公司','岗位','邀约摘要','原文时间','形式','链接'],
        [[e(time_text(r['time'],zone)),platform(r['platform']),e(r['company']),e(r['title']),e(r['excerpt']),e(r['time_text']),e(forms.get(r['form'],'未确认')),link(r['chat_url'],'聊天')] for r in details['invitations']], '暂无已记录面试邀约') +
        '<p class="note">最多展示 30 个岗位，保留最后一次已记录邀约；时间与形式来自分类证据，是否接受待本人确认。</p></section>')
    rows = []
    for r in data['deliveries']:
        j = r['job']
        label = '沟通回执' if j['platform'] == 'boss' and r['status'] == 'sent' else STATUS.get(r['status'], '未知结果')
        rows.append([e(time_text(r['time'],zone)),platform(j['platform']),e(j['company']),e(j['title']),e(j['salary']),e(j['city']),f'<span class="pill">{e(label)}</span>',link(j['url'],'岗位')])
    parts.append('<section><div class="section-head"><h2>最近投递</h2><span class="note">每个岗位最近一条结果 · 最多 50 条</span></div>' + table(['时间','平台','公司','岗位','薪资','城市','结果','链接'],rows,'暂无投递记录') + '</section>')
    rows = []
    for r in data['replies']:
        j = r['job']
        rows.append([e(time_text(r['time'],zone)),platform(j['platform']),e(j['company']),e(j['title']),e(CATEGORIES.get(r['category'],'待分类')),f'<div class="excerpt">{e(r["excerpt"])}{" <small>（摘要）</small>" if r["is_excerpt"] else ""}</div>',link(r['chat_url'],'聊天')])
    parts.append('<section><div class="section-head"><h2>最近 HR 回复</h2><span class="note">最多 30 条 · 正文仅保留前 40 字</span></div>' + table(['时间','平台','公司','岗位','回复分类','正文摘要','链接'],rows,'暂无 HR 回复') + '</section>')
    usage_rows = [[e('当天' if window=='today' else '最近7天'),
        e({'scoring':'评分','greetings':'招呼语','reply_classification':'回复分类','draft_reply':'回复建议'}[purpose]),
        str(row['calls']),str(row['prompt_tokens']),str(row['cached_input_tokens']),str(row['completion_tokens']),e(row['cost_text'])]
        for window,values in data.get('llm_usage',{}).items() for purpose,row in values.items()]
    parts.append('<section><h2>模型调用与费用</h2>'+table(['范围','用途','调用次数','输入 token','缓存输入 token','输出 token','费用'],usage_rows,'暂无模型调用')+'</section>')
    greetings = data['greetings']
    def interval(value):
        return '—' if value is None else f'{rate(value[0])}–{rate(value[1])}'
    rows = [[platform(g['platform']),e(g.get('label', ''))+' · '+e(g['greeting_version'][:19]),str(g['applied']),str(g['replied']),str(g['interview_invited']),rate(g['reply_rate']),interval(g['reply_ci95']),e(g['assessment'])] for g in greetings['platform_groups']]
    parts.append('<section><h2>招呼语版本效果</h2><p class="note">'+e(greetings['advice'])+'</p>' + table(['平台','版本','投递样本','回复','面试邀约','回复率','回复率 95% 区间','判断'],rows,'样本不足 · 暂无成功投递的招呼语样本') + f'<p class="note">最低样本数 {greetings["min_samples"]}；{e(greetings["semantics"])}</p></section>')
    ab = greetings.get('ab_comparison', {})
    rows = [[platform(g['platform']) if 'platform' in g else '总体', e(g['label']),
             str(g['applied']), str(g['replied']), str(g['interview_invited']),
             e(f'{g["avg_length"]:.1f} / {g["min_length"]}–{g["max_length"]}'),
             rate(g['reply_rate']), rate(g['interview_rate']), rate(g['reply_to_interview_rate']),
             interval(g['reply_ci95']), interval(g['interview_ci95']), e(g['assessment'])]
            for g in [*ab.get('overall', []), *ab.get('by_platform', [])]]
    parts.append('<section><h2>招呼语 A/B 转化率对比（884字详版 vs 350字一屏精炼版）</h2>' + table(
        ['范围','版本','投递','回复','面试邀约','平均字数 / 范围','回复率','面试率','回复转面试率','回复 Wilson 95%','面试 Wilson 95%','判断'],
        rows, '暂无成功投递样本') + '<p class="note">按实际正文长度分组；空正文单独统计。平台、岗位、观察时长不同，不能据此认定因果或版本优劣。</p></section>')
    parts.append(render_ops(data))
    parts.append('<footer>累计数字复用 funnel_stats；HR 回复数表示回复过的岗位数，不是消息条数。公司名按现有规则归一化去重，缺失名称不计。趋势只分配已有日期，不使用采集或导入时间。<br>个人求职数据 · HTML 快照 · 页面不自动联网；点击岗位或聊天链接后会打开对应网站。</footer></main></body></html>')
    document = ''.join(parts)
    import re
    collapsed = {'各岗位类型回复率', 'HR 回复分类', '拒绝原因', '模型调用与费用', '招呼语版本效果', '自动运维', '全量求职漏斗'}
    def fold(match):
        opening, title, body = match.groups()
        if title not in collapsed:
            return match.group(0)
        return opening + '<details><summary>' + title + '</summary><h2>' + title + '</h2>' + body + '</details></section>'
    document = re.sub(r'(<section[^>]*>)<h2>([^<]+)</h2>(.*?)</section>', fold, document, flags=re.S)
    if redact:
        document = document.replace('静态数据快照', '公开演示 · 已脱敏')
    return document
