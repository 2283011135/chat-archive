"""数据源发现与解析。

支持三类本地 Agent 会话文件（均为只读扫描，原文不出本机）：
- workbuddy: ~/.workbuddy/projects/<encoded-cwd>/<session>.jsonl
- codex:      ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl
- claude:     ~/.claude/projects/<encoded-cwd>/<session>.jsonl

每个解析器输出统一结构：
{
  'source': 'workbuddy' | 'codex' | 'claude',
  'session_id': str,
  'title': str,
  'cwd': str | None,
  'space': str,                # 空间名 = cwd 的 basename
  'started_at': int | None,    # epoch 秒
  'updated_at': int | None,
  'messages': [(role, text)],  # role: user / assistant
  'files': [str],              # 会话涉及的文件路径（相对 cwd 优先）
  'tool_count': int,
  'raw_path': str,
}
"""
from __future__ import annotations

import json
import re
from pathlib import Path

HOME = Path.home()

# agent 注入的系统上下文块（真实用户输入在剥离后提取）。
# 注意：user_query 是「真实用户输入」的包裹层，不能整块删——只去标签留内容；
# previous_* 是上一轮历史回放，实测从不单独出现（必与 user_query 同在），可整块删。
_SYS_BLOCK_RE = re.compile(
    r'<(system-reminder|environment_context|user_instructions|skills_instructions|'
    r'identity_context|user_info|craft_mode|additional-data|additional_data|'
    r'task-notification|current_time|memory_and_skills_reminder|cb_summary|'
    r'conversation_history_summary|'
    r'previous_tool_call|previous_assistant_message|previous_user_message)'
    r'[^>]*>.*?</\1>',
    re.S | re.IGNORECASE)
_USER_QUERY_TAG_RE = re.compile(r'</?user_query>', re.IGNORECASE)
# Codex 把 AGENTS.md 全文注入为首条 user 消息（140+ 场中招），
# 结构自闭合：# AGENTS.md instructions for <路径>\n\n<INSTRUCTIONS>…</INSTRUCTIONS>
_AGENTS_MD_RE = re.compile(
    r'#\s*AGENTS\.md instructions for .*?</INSTRUCTIONS>',
    re.S | re.IGNORECASE)
_AGENTS_MD_HEAD_RE = re.compile(r'^\s*#\s*AGENTS\.md instructions for ', re.I)
# Codex 首条消息的注入结构：
#   # Context from my IDE setup: … ## Open tabs: …      （IDE 上下文）
#   # Files mentioned by the user: … ## a.sql: docs/a.sql （文件列举）
#   ## My request for Codex: …                          （真实提问）
# 有请求头时它总在最后——直接截到请求头，两个注入区一并去掉
_CODEX_REQUEST_RE = re.compile(r'^[ \t]*##[ \t]*My request for Codex[ \t]*:',
                               re.M | re.IGNORECASE)
_CODEX_CTX_RE = re.compile(
    r'^[ \t]*#[ \t]*(?:Context from my IDE setup|Files (?:mentioned|pasted) '
    r'by the user)[ \t]*:.*?(?=^#[ \t]|\Z)', re.S | re.M | re.IGNORECASE)
_TAGLINE_RE = re.compile(r'^\s*</?[a-zA-Z][\w.:-]*(\s[^>]*)?/?>\s*$')
_IMAGE_RE = re.compile(r'<image_local_path>[^<]*</image_local_path>', re.S)
# agent 的上下文压缩摘要消息（不是用户真实输入，不能当标题/索引用）
_SUMMARY_RE = re.compile(r'^\s*(summary of the (conversation|chat|session)'
                         r'|previous conversation summary'
                         r'|conversation summary)', re.IGNORECASE)

# 文件路径识别（用于从工具调用参数里反查涉及文件）
_PATH_RE = re.compile(
    r'(?:[\w.@+-]+/)*[\w.@+-]+\.(?:java|kt|xml|sql|tsx?|jsx?|vue|py|go|rb|'
    r'properties|ya?ml|json|sh|md|html?|css|tf|gradle|pom|cmd|ps1)\b')
_PATH_KEYS = ('file_path', 'path', 'paths', 'notebook_path', 'filename',
              'command', 'cmd', 'pattern', 'glob')


def _iter_jsonl(path: Path):
    """逐行流式读取，容忍坏行。"""
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return


def _text_of(content) -> str:
    """统一提取文本：str / [{'type':..., 'text':...}] / 混合。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict):
                t = c.get('text')
                if isinstance(t, str):
                    parts.append(t)
            elif isinstance(c, str):
                parts.append(c)
        return ''.join(parts)
    return ''


# strip_system_context 的触发词：消息里一个都不含时无需跑重正则
# （消息级索引对全量消息调用它，快速通道能把扫描耗时压回原量级）
_STRIP_TRIGGERS = (
    '<system-reminder', '<user_query', '<environment_context',
    '<user_instructions', '<skills_instructions', '<identity_context',
    '<user_info', '<craft_mode', '<additional-data', '<additional_data',
    '<task-notification', '<current_time', '<memory_and_skills_reminder',
    '<cb_summary', '<conversation_history_summary>',
    '<previous_tool_call', '<previous_assistant_message',
    '<previous_user_message', '<image_local_path', '# agents.md',
    '## my request')


def strip_system_context(text: str) -> str:
    """剥离 agent 注入的系统上下文，保留用户真实输入。

    `<user_query>` 是真实提问的包裹层：先去标签留内容，再删系统块。
    Codex 的 AGENTS.md 注入消息整条删除（截断时收不到 </INSTRUCTIONS>，
    但开头特征在，同样说明整条都是指令而非用户输入）。
    """
    if not text:
        return ''
    low = text.lower()
    if not any(t in low for t in _STRIP_TRIGGERS):
        return text
    t = _USER_QUERY_TAG_RE.sub('\n', text)
    t = _SYS_BLOCK_RE.sub('', t)
    t = _AGENTS_MD_RE.sub('', t)
    if _AGENTS_MD_HEAD_RE.match(t):
        return ''
    m = _CODEX_REQUEST_RE.search(t)
    t = t[m.end():] if m else _CODEX_CTX_RE.sub('', t)
    t = _IMAGE_RE.sub('', t)
    lines = [ln for ln in t.splitlines() if not _TAGLINE_RE.match(ln)]
    return '\n'.join(lines).strip()


def _collect_paths(value, out: list):
    """递归收集工具调用参数里的文件路径。"""
    if isinstance(value, str):
        out.extend(_PATH_RE.findall(value))
    elif isinstance(value, list):
        for v in value:
            _collect_paths(v, out)
    elif isinstance(value, dict):
        for k, v in value.items():
            _collect_paths(v, out)


def _paths_from_arguments(raw) -> list:
    out: list = []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            _collect_paths(raw, out)
            return out
    _collect_paths(raw, out)
    return out


def _relativize(paths, cwd):
    """绝对路径转相对 cwd，去重保序。"""
    seen, out = set(), []
    prefix = (str(cwd) + '/') if cwd else None
    for p in paths:
        p = (p or '').strip().rstrip('.,;:')
        if not p or p in seen or len(p) < 4:
            continue
        seen.add(p)
        if prefix and p.startswith(prefix):
            p = p[len(prefix):]
        out.append(p)
    return out


def _iso_to_epoch(s):
    if not isinstance(s, str) or not s:
        return None
    try:
        from datetime import datetime, timezone
        t = s.replace('Z', '+00:00')
        dt = datetime.fromisoformat(t)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def _first_user_text(messages):
    """取第一条有信息量的真实用户消息作为标题候选。

    「开始新对话」这类默认短消息（<8 字）跳过，避免当标题；
    「Summary of the conversation…」是 agent 的上下文压缩产物，同样跳过；
    全是短消息时退回到第一条。
    """
    fallback = ''
    for role, text in messages:
        if role != 'user':
            continue
        t = _clean_msg(text)
        if not t or _SUMMARY_RE.match(t):
            continue
        if _cjk_len(t) >= 8 or len(t) >= 16:
            return _trim_title(t)
        if not fallback:
            fallback = t
    return fallback


def first_user_text(messages):
    """公开版：第一条有信息量的真实用户消息（内容标题的来源）。"""
    return _first_user_text(messages)


_XML_TAG_RE = re.compile(r'<[^>]{1,200}>')
_MD_NOISE_RE = re.compile(r'[#*`>|_~]+')
# markdown 链接 [文本](url) 收成文本（标题里 [url](url) 双写很吵）
_MD_LINK_RE = re.compile(r'\[([^\]]{1,120})\]\([^)]{1,300}\)')
_TOOL_NOISE_RE = re.compile(r'^\S{4,}\s+\S+\s+completed\b')
_SUMMARY_BOILER_RE = re.compile(
    r'^Summary of the conversation.*?"\s*"\s*\.?', re.S)
# 用户消息里的附件/技能引用前缀：@image#1:Clipboard_Screenshot.png 之类，
# 不剥掉会吃掉内容标题的截断预算（真实意图被挤到 48 字之外）
_ATTACH_RE = re.compile(
    r'@(?:images?|files?|folders?|docs?|pdfs?|scenes?|skills?|audios?|videos?|'
    r'long-?texts?)\s*[#@]?\s*\d*\s*'
    r'(?:[:：]\s*(?:"[^"\n]{1,60}"|[^\s，。！？；、,<>（）()]{1,80}))?')
# @docs/ 这种目录级引用只删标记本身——斜杠后紧跟的就是真实提问，
# 若按文件名规则吃掉后面内容会把整段问题吞了
_ATTACH_DIR_RE = re.compile(
    r'@(?:images?|files?|folders?|docs?|pdfs?|scenes?|skills?|audios?|videos?'
    r'|long-?texts?)/')
# 三段以上的绝对路径压成最后两段：/Users/.../doc/release-notes/draft
# → release-notes/draft（路径头部对「在讲什么」没有信息量）。
# 只挡 : 和 / 前字符——正好放过 https:// 的双斜杠和 file:/ 前缀；
# 中文紧贴的路径（分析/Users/…）仍要压缩，所以不能用 \w（Python 的 \w 含中文）
_LONG_PATH_RE = re.compile(r'(?<![:/])(?:/[\w.@+\-\u4e00-\u9fff]+){3,}')
# URL 整体掩码后再压路径：否则 https://host/a/b/c 的 path 段会被啃成
# https://hostc（域名后的路径对标题有信息量，不能丢）
_URL_RE = re.compile(r'(?:https?|file)://[^\s，。！？；、,<>（）()]+')
# 标题里的 URL：整体是噪音（会吃掉 48 字截断预算，把真实意图挤出去），
# 但末段路径常有信息量：…/portal/order/reintroduce → reintroduce
_URL_TAIL_RE = _URL_RE
# 斜杠命令前缀：s/ 请基于…、/init 之类（WorkBuddy/Codex 的快捷指令）
_SLASH_CMD_RE = re.compile(r'^\s*(?:/[a-zA-Z][\w-]{0,19}|[a-zA-Z]{1,2}/)(?=\s|$)')
# 粘贴进来的日志/堆栈：当标题没有信息量（「2026-10-12 15:17:07.384 ERROR…」）
_LOG_NOISE_RE = re.compile(
    r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}|\bERROR\b|\bException\b|'
    r'\bTraceback\b|Caused by|^\s*at\s+[\w$.]+\(|\bSEVERE\b')
# 领域词：问句里出现说明「这场在讲正事」，标题适配度加分
_TITLE_DOMAIN_WORDS = (
    '工单', '退货', '审批', '推送', '接口', '价目表', '客户', '订单', '发票',
    '登录', '账号', '数据库', '配置', '部署', '迁移', '索引', '文档', '权限',
    '消息', '待办', '流程', '节点', '缓存', '事务', '导出', '导入', '统计',
    '查询', '页面', '服务', '报错', '启动', '环境', '生产', '字段', '定时',
    '脚本', '日志', '上线', '回滚', '分支', '打包', '注册', '搜索', '浮层',
    '红字', '蓝字', '提现', '签到', '地址', '编码',
)


def _drop_urls(s: str) -> str:
    """标题用：URL 换成末段路径（有信息量时保留，否则丢弃）。"""
    def repl(m):
        tail = m.group(0).rstrip('/').rsplit('/', 1)[-1]
        tail = tail.split('?')[0].split('#')[0]
        if len(tail) >= 3 and re.search(r'[a-zA-Z]', tail):
            return tail
        return ' '
    return _URL_TAIL_RE.sub(repl, s)


def _shorten_paths(s: str) -> str:
    urls: list = []

    def mask(m):
        urls.append(m.group(0))
        return f'\ue000{len(urls) - 1}\ue001'

    def repl(m):
        segs = [x for x in m.group(0).split('/') if x]
        return '/'.join(segs[-2:])

    t = _URL_RE.sub(mask, s)
    t = _LONG_PATH_RE.sub(repl, t)

    def unmask(m):
        return urls[int(m.group(1))]

    return re.sub(r'\ue000(\d+)\ue001', unmask, t)


def _trim_title(s: str, limit: int = 48) -> str:
    """按句子边界截断：窗口内找得到句号就断在句末，否则硬截加省略号。"""
    if len(s) <= limit:
        return s
    window = s[:limit]
    floor = max(int(limit * 0.6), 8)
    for i in range(len(window) - 1, floor - 1, -1):
        if window[i] in '。！？；!?;':
            return window[:i]
    return window + '…'

# 功能词二元组（关键词挖掘时剔除，保留领域词如 部署/回滚/灰度）
_STOP_BIGRAMS = set('''我们 你们 他们 这个 那个 一下 可以 是不 不是 现在 已经
然后 如果 或者 但是 所以 因为 什么 怎么 为什 么原 时候 一个 这样 那样 来的
来了 我已 经帮 你看 让我 我先 我再 这是 那是 也就 就是 还说 不需 需要 必须
能够 应该 可能 正在 继续 完成 成功 失败 问题 好的 是的 对的 收到 明白 了解
稍等 下面 上面 接下 首先 其次 最后 另外 此外 例如 比如 包括 通过 根据 按照
关于 对于 由于 虽然 尽管 即使 无论 不管 只要 只有 除了 除非 既然 要是 一是
二是 三是 文件 脚本 运行 执行 结果 输出 输入 点击 打开 查看 修改 新增 删除
返回 开始 结束 当前 目前 以上 以下 以及 及其 之后 之前 同时 并且 而且 或者
还是 只有 只是 就是 这样 那样 怎么 怎样 如何 是否 能不能 可不可以'''.split())


def _cjk_len(s: str) -> int:
    return len(re.findall(r'[\u4e00-\u9fff]', s))


def _mine_content_title(text: str, topn: int = 3) -> str:
    """关键词挖掘：从全文提取高频领域二元组，拼成内容标题。

    任务型对话（跑脚本、自动签到）没有用户问句，意图散在摘要里；
    高频二元组（如 部署/回滚/灰度）是「这场在讲什么」最稳的信号。
    """
    cjk = re.findall(r'[\u4e00-\u9fff]', text)
    bigrams = [a + b for a, b in zip(cjk, cjk[1:])
               if a + b not in _STOP_BIGRAMS]
    if not bigrams:
        return ''
    from collections import Counter
    cnt = Counter(bigrams)
    freq = {g: n for g, n in cnt.items() if n >= 3}
    if not freq:
        return ''
    first_pos = {}
    for i, g in enumerate(bigrams):
        if g in freq and g not in first_pos:
            first_pos[g] = i
    picked, used = [], set()
    for g in sorted(freq, key=lambda g: (-freq[g], first_pos[g])):
        if len(picked) >= topn:
            break
        # 与已选词共享汉字＝重叠二元组噪音（如 指引·引指·植引），跳过
        if any(c in used for c in g):
            continue
        picked.append(g)
        used.update(g)
    picked.sort(key=lambda g: first_pos[g])
    # 相邻在原文中的才直接拼接，否则用 · 分隔
    out, last = '', None
    for g in picked:
        if last is not None and first_pos[g] == last + 1:
            out += g
        else:
            out += ('·' if out else '') + g
        last = first_pos[g] + 1
    return out[:24]


def _clean_msg(text: str) -> str:
    """剥系统上下文 + 去斜杠命令/附件引用/URL/长路径/标签/markdown 噪音
    + 压平空白。用于内容标题提取与挖词的用户消息清洗。"""
    s = strip_system_context(text)
    s = _ATTACH_DIR_RE.sub(' ', s)
    s = _SLASH_CMD_RE.sub('', s)
    s = _ATTACH_RE.sub(' ', s)
    s = _drop_urls(s)
    s = _shorten_paths(s)
    s = _MD_LINK_RE.sub(r'\1', s)
    s = _XML_TAG_RE.sub(' ', s)
    s = _MD_NOISE_RE.sub(' ', s)
    return ' '.join(s.split())


def _title_ok(mined: str) -> bool:
    """挖词结果是否合格：非空且够长（短词是退化信号，不如用原标题）。"""
    return bool(mined) and len(mined) >= 10


def _question_score(s: str, limit: int = 48) -> int:
    """候选问句的标题适配度打分：按「截断后实际展示的标题」算。

    问句/领域词加分；日志堆栈重罚；承接词开头轻罚（「那能否…」离开
    上下文读不懂）。返回 ≤0 表示不如不用。
    """
    t = _trim_title(s, limit)
    n, cjk = len(t), _cjk_len(t)
    if cjk < 8:
        return -1
    score = 0
    if 8 <= n <= 70:
        score += 3
    elif n > 100:
        score -= 2
    if any(w in t for w in _TITLE_DOMAIN_WORDS):
        score += 2
    if '？' in t or '?' in t:
        score += 2
    if _LOG_NOISE_RE.search(t):
        score -= 5
    if t[:1] in '那这个就是说对好的嗯呃啊':
        score -= 1
    return score


def content_title_of(messages, limit=48, fallback='', title_weak=False):
    """内容标题：回答「这场对话实际在讲什么」。

    三层兜底：
    1. 所有真实用户问句里打分挑最优（首问未必是主线——某场
       首问是「本地 admin 服务启动不起来」，正题在后面）；
    2. 对话摘要里挖掘关键词（任务型对话没有问句时）；
    3. 全文关键词挖掘（兜底）。
    挖不到合格结果时回退原标题——原标题再弱也强于「退款」
    「指引·引指·植引」这类退化关键词。
    """
    # 层 1：挑一条最像主题的用户问句
    best, best_score = '', 0
    for role, text in messages:
        if role != 'user':
            continue
        s = _clean_msg(text)
        if s.startswith('Summary of the conversation'):
            continue  # 摘要是层 2 的活
        if _cjk_len(s) < 8 or _TOOL_NOISE_RE.match(s):
            continue
        if len(s) > 500:
            # 长消息多半是粘贴的日志/上下文，直接截断没信息量，挖关键词
            mined = _mine_content_title(s)
            if _title_ok(mined):
                return mined
            continue
        sc = _question_score(s, limit)
        if sc > best_score:
            best, best_score = s, sc
    if best:
        return _trim_title(best, limit)

    # 层 2：摘要关键词挖掘
    for role, text in messages:
        if role != 'user':
            continue
        s = strip_system_context(text)
        if s.startswith('Summary of the conversation'):
            mined = _mine_content_title(_SUMMARY_BOILER_RE.sub('', s))
            if _title_ok(mined):
                return mined

    # 层 3：全文关键词挖掘（用户消息先清洗，避免系统上下文污染词频）
    parts, total = [], 0
    for role, text in messages:
        t = _clean_msg(text) if role == 'user' else (text or '')
        if not t:
            continue
        parts.append(t)
        total += len(t)
        if total > 20000:
            break
    mined = _mine_content_title(' '.join(parts))
    if _title_ok(mined):
        return mined
    # 回退：原标题（清洗后截断）
    fb = _clean_msg(fallback)
    return _trim_title(fb or fallback, limit)


def _fallback_title(user_text: str) -> str:
    t = ' '.join((user_text or '').split())
    if len(t) > 42:
        t = t[:42] + '…'
    return t or '（无标题对话）'


def _space_of(cwd, path: Path):
    if cwd:
        return Path(cwd).name or path.parent.name
    return path.parent.name


def _pack(source, session_id, title, cwd, started_at, updated_at,
          messages, files, tool_count, path):
    return {
        'source': source,
        'session_id': session_id,
        'title': title,
        'cwd': cwd,
        'space': _space_of(cwd, path),
        'started_at': started_at,
        'updated_at': updated_at,
        'messages': messages,
        'files': files,
        'tool_count': tool_count,
        'raw_path': str(path),
    }


# ---------------------------------------------------------------- workbuddy

def parse_workbuddy(path: Path):
    """~/.workbuddy/projects/<encoded>/<session>.jsonl"""
    session_id = path.stem
    ai_title = None
    cwd = None
    first_ts = last_ts = None
    messages, files = [], []
    tool_count = 0

    for o in _iter_jsonl(path):
        ts = o.get('timestamp')
        if isinstance(ts, (int, float)):
            ts = int(ts)
            first_ts = ts if first_ts is None else min(first_ts, ts)
            last_ts = ts if last_ts is None else max(last_ts, ts)
        t = o.get('type')
        if t == 'ai-title':
            v = (o.get('aiTitle') or '').strip()
            if v:
                ai_title = v
            cwd = cwd or o.get('cwd')
        elif t == 'session-meta':
            cwd = cwd or o.get('cwd')
        elif t == 'message':
            cwd = cwd or o.get('cwd')
            role = o.get('role')
            text = _text_of(o.get('content'))
            if role in ('user', 'assistant') and text and text.strip():
                messages.append((role, text))
        elif t == 'function_call':
            tool_count += 1
            files.extend(_paths_from_arguments(o.get('arguments')))
        elif t == 'file-history-snapshot':
            snap = o.get('snapshot') or {}
            files.extend((snap.get('trackedFileBackups') or {}).keys())

    if not messages and not ai_title:
        return None
    title = ai_title or _fallback_title(_first_user_text(messages))
    return _pack('workbuddy', session_id, title, cwd,
                 first_ts // 1000 if first_ts else None,
                 last_ts // 1000 if last_ts else None,
                 messages, _relativize(files, cwd), tool_count, path)


# ---------------------------------------------------------------- codex

def parse_codex(path: Path):
    """~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl"""
    session_id = None
    cwd = None
    ts0 = ts1 = None
    messages, files = [], []
    tool_count = 0

    for o in _iter_jsonl(path):
        ts_iso = o.get('timestamp')
        t = o.get('type')
        if t == 'session_meta':
            p = o.get('payload') or {}
            session_id = session_id or p.get('session_id') or path.stem
            cwd = cwd or p.get('cwd')
            ts0 = ts0 or _iso_to_epoch(p.get('timestamp')) or _iso_to_epoch(ts_iso)
        elif t == 'response_item':
            p = o.get('payload') or {}
            pt = p.get('type')
            if pt == 'message':
                role = p.get('role')
                if role in ('user', 'assistant'):
                    text = _text_of(p.get('content'))
                    if text and text.strip():
                        messages.append((role, text))
            elif pt in ('function_call', 'custom_tool_call'):
                tool_count += 1
                args = p.get('arguments') if p.get('arguments') is not None else p.get('input')
                files.extend(_paths_from_arguments(args))
        e = _iso_to_epoch(ts_iso)
        if e:
            ts1 = e if ts1 is None else max(ts1, e)

    if not messages:
        return None
    title = _fallback_title(_first_user_text(messages))
    return _pack('codex', session_id or path.stem, title, cwd,
                 ts0, ts1 or ts0, messages,
                 _relativize(files, cwd), tool_count, path)


# ---------------------------------------------------------------- claude

def parse_claude(path: Path):
    """~/.claude/projects/<encoded>/<session>.jsonl"""
    session_id = path.stem
    cwd = None
    ts0 = ts1 = None
    messages, files = [], []
    tool_count = 0

    for o in _iter_jsonl(path):
        t = o.get('type')
        ts = o.get('timestamp')
        e = _iso_to_epoch(ts) if isinstance(ts, str) else (
            int(ts) // 1000 if isinstance(ts, (int, float)) else None)
        if e:
            ts0 = e if ts0 is None else min(ts0, e)
            ts1 = e if ts1 is None else max(ts1, e)
        if t not in ('user', 'assistant'):
            continue
        cwd = cwd or o.get('cwd')
        msg = o.get('message') or {}
        role = msg.get('role') or t
        content = msg.get('content')
        text = _text_of(content)
        if isinstance(content, list):
            for blk in content:
                if isinstance(blk, dict) and blk.get('type') == 'tool_use':
                    tool_count += 1
                    _collect_paths(blk.get('input'), files)
        if role in ('user', 'assistant') and text and text.strip():
            messages.append((role, text))

    if not messages:
        return None
    title = _fallback_title(_first_user_text(messages))
    return _pack('claude', session_id, title, cwd, ts0, ts1,
                 messages, _relativize(files, cwd), tool_count, path)


# ---------------------------------------------------------------- 发现

# (name, label, root, glob)
SOURCES = [
    ('workbuddy', 'WorkBuddy', HOME / '.workbuddy' / 'projects', '*/*.jsonl'),
    ('codex', 'Codex', HOME / '.codex' / 'sessions', '*/*/*/rollout-*.jsonl'),
    ('claude', 'Claude Code', HOME / '.claude' / 'projects', '*/*.jsonl'),
]

PARSERS = {
    'workbuddy': parse_workbuddy,
    'codex': parse_codex,
    'claude': parse_claude,
}


def discover(only=None):
    """返回 [(name, label, [paths])]；only 为来源名集合时过滤。"""
    result = []
    for name, label, root, pattern in SOURCES:
        if only and name not in only:
            continue
        paths = sorted(root.glob(pattern)) if root.exists() else []
        result.append((name, label, paths))
    return result


def session_id_of(path: Path, source: str) -> str:
    """轻量取 session id（不做完整解析）。

    Codex 续跑会话：session_meta 里的 session_id 是最初那场的 id，
    文件名里的 UUID 只是「本段」的 id——按它分组会把一场对话拆成多场。
    """
    if source == 'codex':
        for i, o in enumerate(_iter_jsonl(path)):
            if i > 30:
                break
            if o.get('type') == 'session_meta':
                sid = (o.get('payload') or {}).get('session_id')
                if sid:
                    return sid
    return path.stem


def merge_segments(convos: list) -> dict:
    """合并同一 session 的多个文件（Codex 续跑：每段只含新轮次）。

    实测 57 个 Codex 会话跨多个 rollout 文件；按文件拆行会让「最后一段」
    覆盖整场——会话开场的真实提问（内容标题的唯一来源）随之丢失。
    合并后：消息按文件名顺序拼接、文件取并集、工具数求和、时间取首尾。
    raw_path / raw_mtime 由调用方按组重写（首段路径 + 全段 mtime 和）。
    """
    if len(convos) == 1:
        return convos[0]
    base = dict(convos[0])
    msgs = []
    for c in convos:
        msgs.extend(c['messages'])
    files, seen = [], set()
    for c in convos:
        for f in c['files']:
            if f not in seen:
                seen.add(f)
                files.append(f)
    starts = [c['started_at'] for c in convos if c['started_at']]
    ends = [c['updated_at'] for c in convos if c['updated_at']]
    base['messages'] = msgs
    base['files'] = files
    base['tool_count'] = sum(c['tool_count'] for c in convos)
    base['started_at'] = min(starts) if starts else None
    base['updated_at'] = max(ends) if ends else None
    if base['source'] != 'workbuddy':
        # 非 WorkBuddy 没有 ai-title，标题从合并后的完整消息重新蒸馏
        base['title'] = _fallback_title(_first_user_text(msgs))
    return base
