"""The single, idempotent recruiter-addressing policy; no identity persistence."""
import re


COMPOUND_SURNAMES = set(('欧阳 上官 司马 诸葛 皇甫 令狐 慕容 司徒 司空 长孙 宇文 夏侯 尉迟 公孙 东方 '
    '南宫 端木 百里 独孤 西门 东郭 闻人 赫连 仲孙 拓跋 第五 公羊 澹台 申屠 钟离 濮阳 太叔 公冶 宗政').split())
# A name-shaped phrase alone is insufficient (e.g. 未知信息). Require a known surname.
SURNAMES = set('赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛'
    '奚范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍史唐费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康'
    '伍余元卜顾孟平黄和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁杜阮蓝闵'
    '席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍虞万支柯昝管卢莫经房裘缪干解应宗'
    '丁宣贲邓郁单杭洪包诸左石崔吉龚程嵇邢滑裴陆荣翁荀羊甄曲封芮羿储靳汲邴糜松井段富巫乌焦巴'
    '弓牧隗山谷车侯宓蓬全郗班仰秋仲伊宫宁仇栾暴甘钭厉戎祖武符刘景詹束龙叶幸司韶郜黎蓟薄印宿白'
    '怀蒲邰从鄂索咸籍赖卓蔺屠蒙池乔阴胥能苍双闻莘党翟谭贡劳逄姬申扶堵冉宰郦雍郤璩桑桂濮牛寿'
    '通边扈燕冀郏浦尚农温别庄晏柴瞿阎充慕连茹习艾鱼容向古易慎戈廖庾终暨居衡步都耿满弘匡国文寇'
    '广禄阙东欧殳沃利蔚越夔隆师巩厍聂晁勾敖融冷訾辛阚那简饶空曾毋沙乜养鞠须丰巢关蒯相查后荆'
    '红游竺权逯盖益桓公肖岳帅缑亢况訾牟佘佟言福仝楚闫')
SUFFIXES = re.compile(r'(?:联合创始人|创始人|合伙人|董事长|副总裁|总裁|首席|负责人|老板|院长|所长|部长|主任|厂长|校长|架构师|招聘专员|招聘者|总经理|副总经理|总监|经理|主管|先生|女士|小姐|老师|组长|猎头|顾问|专员|人事|招聘|HRBP|HRD|HRM|HR|总)$', re.I)
GENERIC = re.compile(r'HR|CEO|招聘|人事|助手|未知|匿名|管理|系统|专员|顾问|猎头|负责人|老板|经理|总监|主管|组长|老师|先生|女士|小姐', re.I)
SENIOR = re.compile(r'(?<![a-z])(?:CEO|CTO|COO|CFO|CIO|CPO|Founder|SVP|EVP|VP|HRD|HRM)(?![a-z])|'
    r'创始人|合伙人|董事长|总裁|总经理|总监|总|首席|负责人|老板|院长|所长|部长|主任|厂长|校长|架构师', re.I)
TECHNICAL_TITLE = re.compile(r'工程师|研发|算法|开发|技术专家|程序员|研究员')
TECHNICAL_SUFFIX = re.compile(
    r'(?:初级|中级|高级|资深)?(?:软件|硬件|前端|后端|全栈|测试|运维|数据|技术|研发|算法|开发)*'
    rf'(?:{TECHNICAL_TITLE.pattern})$')
NON_TECHNICAL = re.compile(r'(?<![a-z])HR|招聘|人事|行政|销售|市场', re.I)
OPENING = re.compile(
    r'^\s*(?:(?:[\u4e00-\u9fff]{1,4}(?:总监|经理|主管|先生|女士|总))?您好'
    r'|[\u4e00-\u9fff]{1,2}工你好|你好)')
SEPARATORS = re.compile(r'^[，,！!。\s]*')


def _surname(name):
    # Strip known suffixes first, then reject generic/nickname prose.
    while True:
        stripped = SUFFIXES.sub('', name).strip()
        if stripped == name:
            break
        name = stripped
    if not re.fullmatch(r'[\u4e00-\u9fff]{1,4}', name) or GENERIC.search(name):
        return ''
    if name[:2] in COMPOUND_SURNAMES:
        return name[:2]
    return name[0] if name[0] in SURNAMES else ''


def prefix(text, identity='', settings=None, *, hr_name='', hr_title='', max_length=0):
    """Normalize all leading salutations, then add one surname/title address.

    title_priority remains loadable for config compatibility; seniority follows
    the common policy rather than gender or an adapter-specific priority list.
    Length uses UTF-16 like the platform editors; the body is never truncated.
    """
    if settings is not None and not settings.enabled:
        return text
    if isinstance(identity, dict):
        hr_name = hr_name or identity.get('hr_name', '')
        hr_title = hr_title or identity.get('hr_title', '')
        identity = ''
    parts = re.split(r'\s*[|｜·・]\s*', hr_name or identity or '')
    name = parts[0].strip()
    # Only the final field is a title; the middle field can be a company name.
    title = hr_title or (parts[-1] if len(parts) > 1 else '')
    surname = _surname(name)
    suffix = SUFFIXES.search(name)
    senior = name.endswith('总') or SENIOR.search(title) or (suffix and SENIOR.search(suffix[0]))
    playful = settings is not None and settings.style == 'playful'
    engineer = False
    if (playful and not senior and settings.playful_engineer_template
            and not NON_TECHNICAL.search(title) and not NON_TECHNICAL.search(name)):
        technical_suffix = TECHNICAL_SUFFIX.search(name)
        if technical_suffix:
            surname = _surname(name[:technical_suffix.start()].strip())
        engineer = bool(technical_suffix or TECHNICAL_TITLE.search(title))
    formal_address = (surname + ('总' if senior else '经理') + '您好，'
                      if surname else (settings.default if settings is not None else '您好，'))
    address = formal_address
    if playful:
        if senior and surname:
            address = settings.playful_senior_template.format(surname=surname)
        elif engineer and surname:
            address = settings.playful_engineer_template.format(surname=surname)
        elif not senior and re.search(r'(?:女士|小姐)$', name):
            address = settings.playful_female_template.format(surname=surname)
        elif not senior and name.endswith('先生') and surname:
            address = settings.playful_male_template.format(surname=surname)
        elif surname:
            address = settings.playful_neutral_template.format(surname=surname)
        else:
            address = settings.playful_default
    body = text
    # Include the source full name to repair greetings produced by the old engine.
    source = re.compile(r'^\s*' + re.escape(name) + r'您好') if surname else None
    while True:
        if body.startswith(address):
            body = body[len(address):]
            continue
        if body.startswith(formal_address):
            body = body[len(formal_address):]
            continue
        match = OPENING.match(body) or (source.match(body) if source else None)
        if not match:
            break
        body = SEPARATORS.sub('', body[match.end():])
    result = address + body
    from job_agent.platforms.greeting import utf16_length
    if max_length > 0 and utf16_length(result) > max_length:
        result = formal_address + body
    return result if max_length <= 0 or utf16_length(result) <= max_length else body
