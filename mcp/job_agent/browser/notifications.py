"""Opt-in Telegram transport for driver lifecycle events; no page contents."""
import job_agent.notify as notify


def space_alert(settings, name, event):
    if settings is None or not settings.enabled:
        return
    from job_agent.textfmt import kv
    labels = {
        'ego_launch_failed': ('拉起 Ego Lite 失败', '已停止本次操作'),
        'ego_ready_timeout': ('等待 Ego Lite 就绪超时', '已停止本次操作'),
        'recreated': ('空间丢失，已按名称重建', '旧页面操作不会重放；结果不明的投递仍要核对'),
        'unavailable': ('空间控制权不可用', '已停止保活；检查后手动重启，不会自动接管'),
        'keepalive_failed': ('空间保活失败', '未重放页面动作；检查 Ego Lite 连接'),
    }
    failed = False
    for channel in settings.channels.values():
        if channel.enabled and channel.type == 'telegram':
            problem, action = labels[event]
            outcome = notify.send_one(channel, '⚠️ job-agent 浏览器告警',
                                      kv([('空间', name), ('问题', problem), ('原因码', event), ('处理', action)]),topic='alert',notify_settings=settings)
            failed |= not outcome['success']
    if failed:
        raise RuntimeError('Telegram browser alert failed')
