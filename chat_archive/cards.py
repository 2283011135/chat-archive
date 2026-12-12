"""结论卡片提取（规则版，不调用 LLM）。

从助手消息中抽取「问题 / 根因 / 修复 / 验证」四段；
抽不到时退化为「最后一条较长助手消息的摘要」。
card_source 记录提取方式：rule（规则命中）/ summary（兜底摘要）/ none。
"""
from __future__ import annotations

import re

from .sources import strip_system_context, _SUMMARY_RE

_PATTERNS = {
    'q': (r'问题[是为:：]\s*(.+)', r'现象[是为:：]\s*(.+)'),
    'c': (r'根因[是为:：]\s*(.+)', r'原因[是为:：]\s*(.+)',
          r'定位到[::]\s*(.+)', r'问题出在\s*(.+)'),
    'f': (r'修复[是为:：]\s*(.+)', r'改法[是为:：]\s*(.+)',
          r'解决方案[是为:：]\s*(.+)', r'修复方案[是为:：]?\s*(.+)',
          r'解决[是为:：]\s*(.+)'),
    'v': (r'验证[是为:：]\s*(.+)', r'复测[::]\s*(.+)', r'实测[::]\s*(.+)',
          r'回归[::]\s*(.+)'),
}

# 卡片规则版本：cli scan 时若与索引库里记录的不一致，自动全量重建
CARD_VERSION = '5'

_SENT_SPLIT = re.compile(r'[。\n；;]')
_MD_NOISE = re.compile(r'[#*`>|]+')
_CJK_RE = re.compile(r'[\u4e00-\u9fff]')
# 承接/连接词开头的句子是碎片（「是的，只差 2 个」），不是结论
_FRAGMENT_START = re.compile(
    r'^(是的|对|但是|但|而且|所以|然后|不过|其实|这个|那个|也就是|即|'
    r'另外|还有|接下来|下面|上面|这里|那里)[，,。:：\s]')
# 结论性语标记：兜底摘要优先捞含这些词的句子（比末条消息更接近「结论」）
_CONCLUSION_MARKS = ('最终', '结论', '归结', '因此', '原因是', '根因是',
                     '已修复', '解决了', '已定位', '确认是', '问题在',
                     '定为', '即最终')


def _title_tokens(title: str) -> set:
    """标题的中文二元组 + 英文词，用于给候选句打相关性分。"""
    low = (title or '').lower()
    cjk = _CJK_RE.findall(low)
    toks = {a + b for a, b in zip(cjk, cjk[1:])}
    toks |= set(w for w in re.findall(r'[a-z0-9_]{3,}', low))
    return toks


def _all_matches(patterns, lines):
    out = []
    for idx, ln in enumerate(lines):
        for pat in patterns:
            m = re.search(pat, ln)
            if m:
                s = m.group(1).strip()
                head = _SENT_SPLIT.split(s)[0].strip()
                s = head or s
                s = _MD_NOISE.sub('', s).strip()
                # 太短的碎片、连接词承接句不是结论
                if s and len(s) >= 10 and not _FRAGMENT_START.match(s):
                    out.append((idx, s[:300]))
                    break  # 每行每个字段只取一个候选
    return out


def _score_candidate(idx, total, s, title_tokens) -> float:
    """标题相关性 + 位置靠后（结论多在尾部）+ 长度适中 - 不完整句惩罚。"""
    score = 0.0
    for t in title_tokens:
        if t in s:
            score += 2.0
    if total > 1:
        score += 1.5 * (idx / (total - 1))
    n = len(s)
    if 15 <= n <= 200:
        score += 1.0
    elif n > 200:
        score += 0.4
    if s.endswith(('：', ':')):
        score -= 1.0
    return score


def _best_match(patterns, lines, title_tokens) -> str:
    """长会话多子话题都会出现「根因：」，用打分选最像本场结论的那条。"""
    cands = _all_matches(patterns, lines)
    if not cands:
        return ''
    total = len(lines)
    best, best_score = '', -1e9
    for idx, s in cands:
        sc = _score_candidate(idx, total, s, title_tokens)
        if sc > best_score:
            best, best_score = s, sc
    return best


def build_card(messages, title: str = ''):
    """messages: [(role, text)] → {'q','c','f','v','summary','source'}"""
    assistant_lines = [ln for ln in
                       '\n'.join(t for r, t in messages if r == 'assistant')
                       .splitlines() if ln.strip()]
    title_tokens = _title_tokens(title)
    card = {k: _best_match(v, assistant_lines, title_tokens)
            for k, v in _PATTERNS.items()}

    if any(card.values()):
        summary = card['c'] or card['f'] or card['q'] or ''
        card['summary'] = summary[:200]
        card['source'] = 'rule'
        return card

    # 兜底一：全文捞「结论性句子」（散落的 因此/结论/已修复），
    # 比无脑取末条助手消息更接近本场结论
    total_lines = len(assistant_lines)
    best, best_sc = '', -1e9
    for idx, ln in enumerate(assistant_lines):
        for seg in _SENT_SPLIT.split(ln):
            seg = _MD_NOISE.sub('', seg).strip()
            if len(seg) < 12 or _FRAGMENT_START.match(seg):
                continue
            if not any(m in seg for m in _CONCLUSION_MARKS):
                continue
            sc = _score_candidate(idx, total_lines, seg[:300], title_tokens)
            if sc > best_sc:
                best, best_sc = seg, sc
    if best:
        card['summary'] = best[:200]
        card['source'] = 'summary'
        return card

    # 兜底二：最后一条较长的助手消息，去 markdown 噪音后截断
    cand = [t.strip() for r, t in messages
            if r == 'assistant' and len(t.strip()) > 40]
    summary = ''
    if cand:
        s = _MD_NOISE.sub(' ', cand[-1])
        summary = ' '.join(s.split())[:200]
    card['summary'] = summary
    card['source'] = 'summary' if summary else 'none'
    return card


def user_intent_text(messages, limit=2000) -> str:
    """用户侧真实输入拼接（FTS 索引用，承载搜索意图）。

    跳过系统上下文与压缩摘要消息——后者是 agent 产物，会挤占索引用量。
    """
    parts = []
    for role, text in messages:
        if role != 'user':
            continue
        t = strip_system_context(text)
        t = ' '.join(t.split())
        if t and not _SUMMARY_RE.match(t):
            parts.append(t)
    return ' '.join(parts)[:limit]
