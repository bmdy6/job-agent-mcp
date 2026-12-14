"""One bounded, shared vocabulary for manual and daily delivery notifications."""
from datetime import datetime, timedelta
from job_agent.platforms.spec import PLATFORM_LABELS

DETAIL_MARK = '—— 明细 ——'
STATUS_LABELS = {'sent':'成功','unverified':'不明','failed':'失败','skipped':'跳过','pending':'待续'}
STATUS_MARKS = {'sent':'✅','unverified':'⚠️','failed':'❌'}
REASON_LABELS = {
    'fit_blocked': '岗位不符合当前筛选条件',
    'followup_ineligible': '已不符合跟进条件',
    'platform_busy':'平台正忙，稍后继续', 'disabled':'平台未启用',
    'daily_limit':'今日额度已用完', 'hourly_limit':'本小时额度已用完', 'outside_hours':'不在投递时段',
    'cooldown':'近期已投同一公司/HR/岗位', 'job_unavailable':'岗位已关闭',
    'job_closed':'岗位已下架，不占额度', 'freshness_unknown':'岗位新鲜度尚未确认，等待复查',
    'account_type':'账号类型不符', 'session_unknown':'登录状态未知', 'already_applied':'原站显示已投过',
    'login_required':'未登录', 'risk_control':'原站风控', 'task_space':'浏览器空间不可用',
    'ego_cli_unavailable':'Ego CLI 不可执行', 'ego_connection_error':'Ego 连接失败',
    'ego_startup_failed':'Ego Lite 启动失败', 'browser_error':'浏览器检查失败',
    'page_timeout':'浏览器页面超时', 'unexpected_redirect':'页面跳转异常',
    'attachment':'附件不匹配', 'precheck_error':'发送前检查失败，未发送',
    'not_implemented':'平台未支持', 'resume_flow_unverified':'正式简历流程尚未验收',
    'resume_attachment_required':'缺少明确配置附件', 'interrupted':'执行中断，结果未知',
    'receipt_unknown':'已执行，未拿到原站回执', 'application_confirmed_greeting_unknown':'原站已确认申请，招呼语未确认',
    'application_confirmed_attachment_unknown':'原站申请已确认，附件未确认',
    'effect_error':'执行中出错，结果未知', 'not_started':'发送前拦下，未发送',
    'ops_deep_suspended':'运维深度处理暂停，待复核恢复',
    'platform_paused':'平台已暂停，待核实原因',
    'agency_identity_unverified':'猎头/代招身份未验收，已排除重复挑选',
    'risk_control_paused':'原站风控暂停，需本人处理', 'login_paused':'登录暂停，需本人处理',
    'consecutive_unverified_stop':'连续投递失败，本批次停止该平台',
    'collection_error_or_previous_batch_stop':'采集或此前批次异常，本轮暂停',
    'unverified_cooldown':'结果不明冷却中', 'unverified_daily_stop':'今日不明结果达上限，明天继续',
    'delivery_disabled':'本轮未启用投递','platform_disabled':'平台未启用',
    'no_eligible_candidates':'没有符合条件的候选', 'no_confirmed_receipt':'尚未取得成功回执',
    'collection_timeout':'采集超时', 'delivery_pending':'有岗位待续', 'stopped':'已停止',
    'collection_busy_or_stopped':'采集正忙或已停止', 'collection_error':'采集异常',
    'company_excluded':'公司在排除名单', 'salary_floor_too_high':'起薪高于上限',
    'title_excluded':'岗位名在排除名单','jd_excluded':'JD 含排除词','known_cooldown':'近期已投过',
    'company_cooldown':'同公司近期已投递或有沟通',
    'attempted_pending':'待处理快照已有尝试标记', 'legacy_filtered':'历史筛除',
}
LEGACY_REASONS = {
    '原站明确显示岗位不存在/已下架':'job_unavailable', '当日额度已用完':'daily_limit',
    '原站显示已投递/已沟通':'already_applied',
    '原站申请已成功，招呼语回执未确认（不重投）':'application_confirmed_greeting_unknown',
}
PENDING_REASONS = {'platform_busy','daily_limit','hourly_limit','outside_hours','disabled',
                   'resume_flow_unverified','resume_attachment_required','freshness_unknown'}
SKIP_REASONS = {'cooldown','job_unavailable','job_closed','already_applied','not_started','agency_identity_unverified','legacy_filtered'}


def reason_label(code):
    return REASON_LABELS.get(LEGACY_REASONS.get(code,code),'其他原因（见 dashboard）')


def clean(value):
    return ' '.join(str(value or '').split())


def job_line(item):
    status=item.get('status')
    if status not in STATUS_MARKS:
        return None
    head='｜'.join(clean(item.get(k)) or '未提供' for k in ('company','title','salary','city'))
    reason=reason_label(item['reason']) if item.get('reason') else ('原因未记录（见 dashboard）' if status=='failed' else '')
    return f'{STATUS_MARKS[status]} {head} — {STATUS_LABELS[status]}' + (f'：{reason}' if reason else '')


def utf16(text):
    return len(text.encode('utf-16-le'))//2


def bounded_details(title, lines, details):
    """Keep whole detail rows and reserve the exact omitted-row footer."""
    base='\n'.join(lines)
    kept=[]
    for line in details:
        candidate=kept+[line]
        omitted=len(details)-len(candidate)
        suffix=f'\n其余 {omitted} 条见 dashboard' if omitted else ''
        if utf16(title+'\n\n'+base+'\n'+'\n'.join(candidate)+suffix)>4050:
            break
        kept=candidate
    omitted=len(details)-len(kept)
    text=base+('\n'+'\n'.join(kept) if kept else '')
    if omitted:
        text+=f'\n其余 {omitted} 条见 dashboard'
    return text


from job_agent.textfmt import FENCE as TABLE_FENCE, width, pad, table, kv, clip


def short_reason(code):
    # Table cells keep the first clause: 平台正忙，稍后继续 -> 平台正忙.
    return reason_label(code).split('，')[0]


def status_title(state, errors, pending, next_resume_at, dry_run, today_success, kind='投递', today_receipts=None, partial=False):
    # Completion and error marks differ from detail marks so rows stay countable.
    if dry_run:
        head='🧪 模拟（未投递）'
    elif partial:
        head='⚠️ 部分完成'
    elif errors:
        head='🔴 出错'
    elif state=='unverified':
        head='🟠 待核验'
    elif pending or state=='deferred':
        head='🕒 推迟，等下次触发继续'
        if next_resume_at:
            when=datetime.fromisoformat(next_resume_at)
            now=datetime.now(when.tzinfo)
            head=f'🕒 推迟，{when:%H:%M} 自动继续' if when.date()==now.date() else f'🕒 推迟到 {when:%m-%d %H:%M} 继续'
    else:
        head='🟢 完成'
    if kind == '每日投递':
        total = '、'.join(f'{PLATFORM_LABELS.get(p, p)} '+(f"招呼 {v['greeting_confirmed']}" if v['action_id']=='greeting' else f"申请 {v['application_confirmed']}") for p,v in today_receipts.items()) if today_receipts is not None else '未记录'
        return f'📮 {kind} {head}｜今日累计 '+(total or '无已记录动作')
    total='、'.join(f'{PLATFORM_LABELS.get(p,"其他平台")} {n}' for p,n in (today_success or {}).items())
    return f'📮 {kind} {head}｜今日成功 '+(total or ('0' if today_success is not None else '未记录'))


# What a success means differs per platform; shown only for platforms that had one.
SUCCESS_MEANING = {'boss':'沟通回执，不等于简历送达', 'liepin':'正式简历回执', '51job':'指定附件回执已确认，未发送招呼语'}


def receipt_labels(counts):
    labels = []
    for platform, item in (counts or {}).items():
        label = PLATFORM_LABELS.get(platform, '其他平台')
        if item['action_id'] == 'greeting':
            labels.append(f"{label} 招呼已确认 {item['greeting_confirmed']}（不代表申请或简历送达），结果不明 {item['uncertain']}")
        else:
            text = (f"{label} 正式申请已确认 {item['application_confirmed']}，完整回执 {item['complete_receipts']}，"
                    f"申请已确认但完整回执不明 {item['partial']}，申请结果不明 {item['uncertain']}")
            from job_agent.platforms.spec import spec_for
            spec = spec_for(platform)
            if spec.supports_application_receipt:
                text += f"，招呼已确认 {item['greeting_confirmed']}"
            if spec.requires_attachment_for_resume:
                text += f"，指定附件已确认 {item['attachment_confirmed']}"
            labels.append(text)
    return labels or ['无已记录动作']


def render(stats, *, state='completed', today_success=None, next_resume_at=None, items=(), legacy_details=(), dry_run=False, extra_lines=(), kind='投递', today_receipts=None, round_receipts=None, receipt_date=None, receipt_timezone=None):
    pending=sum(s.get('pending',0) for s in stats.values())
    errors=state in {'failed','interrupted'} or any(s.get('execution_error') or s.get('failed') for s in stats.values())
    blocking={'risk_control','login_required','space_unavailable','task_space','risk_control_paused','login_paused'}
    halted=any(blocking.intersection(s.get('reasons', {})) or
               any(s.get(k) in blocking for k in ('stop_reason','resume_block_reason','execution_error'))
               for s in stats.values())
    errors=errors or halted
    partial=(errors and not halted and state not in {'failed','interrupted'}
             and sum(s.get('sent',0) for s in stats.values())>0
             and all(not s.get('execution_error') and
                     s.get('failed',0)<=s.get('reasons',{}).get('precheck_error',0) for s in stats.values()))
    if not errors and not pending and any(s.get('unverified',0) for s in stats.values()):
        state='unverified'
    title=status_title(state, errors, pending, next_resume_at, dry_run, today_success, kind, today_receipts, partial=partial)
    rows=[];empty=[]
    for p,s in stats.items():
        label=PLATFORM_LABELS.get(p,'其他平台')
        holds=list(dict.fromkeys(s[k] for k in ('stop_reason','resume_block_reason') if s.get(k)))
        active=any(s.get(k,0) for k in STATUS_LABELS) or s.get('execution_error')
        if not active and not holds:
            empty.append(label)
            continue
        notes=[short_reason(h) for h in holds]
        if s.get('failed'):
            notes.append(f"失败 {s['failed']}")
        for status in ('unverified','pending','skipped'):
            n=s.get(status,0)
            reasons=s.get('reasons_by_status',{}).get(status)
            if reasons is None:
                reasons={k:v for k,v in s.get('reasons',{}).items() if
                         (LEGACY_REASONS.get(k,k) in PENDING_REASONS if status=='pending' else LEGACY_REASONS.get(k,k) in SKIP_REASONS
                          if status=='skipped' else LEGACY_REASONS.get(k,k) not in PENDING_REASONS|SKIP_REASONS)}
            if n and reasons:
                notes.extend(f'{short_reason(k)} {v}' for k,v in sorted(reasons.items(),key=lambda kv:-kv[1])[:2])
        notes=list(dict.fromkeys(notes))[:2]
        rows.append([label,s.get('sent',0),s.get('unverified',0),s.get('skipped',0),s.get('pending',0),'、'.join(notes)])
    lines=[]
    if kind == '每日投递':
        date = ' '.join(str(v) for v in (receipt_date, receipt_timezone) if v)
        lines.append('今日累计'+(f'（{date}）' if date else '')+'：'+('；'.join(receipt_labels(today_receipts)) if today_receipts is not None else '未记录'))
        lines.append('本轮：'+('；'.join(receipt_labels(round_receipts)) if round_receipts is not None else '未记录'))
    if kind == '每日投递' and today_receipts is None and today_success:
        lines.append('旧版今日成功（平台原有回执口径，申请拆分未知）：' +
                     '、'.join(f'{PLATFORM_LABELS.get(p,p)} {n}' for p,n in today_success.items()))
    if rows:
        if kind == '每日投递':
            for platform, sent, unverified, skipped, pending, notes in rows:
                counts = [f'{label} {count}' for label, count in (
                    ('成功', sent), ('不明', unverified), ('跳过', skipped), ('待续', pending)) if count]
                lines.append(' · '.join([platform, *counts] if counts else [platform, notes]))
                if counts and notes:
                    lines.append(f'说明：{notes}')
        else:
            lines.extend(table(['平台','成功','不明','跳过','待续','说明'],rows,numeric={1,2,3,4}))
    if empty:lines.append('本轮无动作：'+'、'.join(empty))
    partial_reasons = {'application_confirmed_greeting_unknown', 'application_confirmed_attachment_unknown'}
    meaning = []
    for p, s in stats.items():
        if s.get('sent') and p in SUCCESS_MEANING:
            detail = ('原站申请已确认，招呼语/附件以明细为准'
                      if partial_reasons.intersection(s.get('reasons_by_status', {}).get('sent', s.get('reasons', {}))) else SUCCESS_MEANING[p])
            meaning.append(f'{PLATFORM_LABELS[p]} 成功＝{detail}')
    if meaning:lines.append('口径：'+'；'.join(meaning))
    lines.extend(extra_lines)
    if any(item.get('_tailor') for item in items):
        lines.append('S 级定制：target.pdf 仍需本人手动上传；本批次未上传定制 PDF，平台回执不证明该 PDF 已送达。')
    lines.append(DETAIL_MARK)
    details=[line for item in items if (line:=job_line(item))]
    if not items:
        details=[line for line in legacy_details if line.startswith(('✅ ','⚠️ ','❌ '))]
    return title,bounded_details(title,lines,details)


def collection_lines(platforms):
    """Collection round as one table; stop reasons in Chinese."""
    if not platforms:
        return ['本轮没有启用的采集平台']
    rows = []
    for platform, stats in platforms.items():
        notes = []
        if stats.get('error'):
            notes.append(short_reason(stats['error']))
        if stats.get('detail_abort_reason') == 'consecutive_detail_errors':
            notes.append('详情连续失败，已停止')
        elif stats.get('detail_degraded'):
            notes.append('详情采集异常')
        if timeouts := stats.get('detail_timeouts'):
            notes.append(f'详情超时 {timeouts} 次')
        rows.append([PLATFORM_LABELS.get(platform, '其他平台'), stats.get('new', 0), stats.get('refreshed', 0),
                     stats.get('filtered', 0), stats.get('pages', 0), '；'.join(notes)])
    return table(['平台','新增','刷新','过滤','页面','停止'],rows,numeric={1,2,3,4})


def next_resume(config, stats, now, *, hourly_times=None):
    """Earliest policy-eligible time; pending receipts themselves are never replayed."""
    from zoneinfo import ZoneInfo
    candidates=[]
    for p,s in stats.items():
        if not s.get('pending') or p not in config.engine.platforms:continue
        cfg=config.engine.platforms[p]
        if not cfg.enabled or s.get('stop_reason'):continue
        policy=cfg.rate_policy()
        if policy.hourly_limit==0 or policy.daily_limit==0:continue
        current=now.astimezone(ZoneInfo(policy.timezone))
        reasons={LEGACY_REASONS.get(k,k) for k in s.get('reasons',{})}
        if 'daily_limit' in reasons:current=(current+timedelta(days=1)).replace(hour=0,minute=0,second=0,microsecond=0)
        if 'hourly_limit' in reasons:
            times=sorted(t for t in (hourly_times or {}).get(p,[]) if now.timestamp()-3600<t<=now.timestamp())
            due=(times[len(times)-policy.hourly_limit]+3600) if len(times)>=policy.hourly_limit else now.timestamp()
            current=max(current,datetime.fromtimestamp(due,current.tzinfo))
        # Shared policy's allowed() handles timezone and overnight windows.
        for _ in range(2881):
            if policy.allowed(current.timestamp()):break
            current=(current+timedelta(minutes=1)).replace(second=0,microsecond=0)
        if policy.allowed(current.timestamp()):candidates.append(current)
    return min(candidates).isoformat() if candidates else None


def today_success_counts(store, now=None):
    """Distinct confirmed jobs today, including earlier rounds; never count unknowns."""
    from job_agent.store.reporting import success_counts
    return success_counts(store.connection,now or datetime.now().astimezone())
