"""SQLite 存储 + FTS5 全文索引。

中文检索关键点：FTS5 默认 unicode61 分词把连续中文当一个整体 token，
搜「工单」命中不了「工单退回后仍可查的异常」。因此自建 n-gram 索引列：
中文按「单字 + 相邻二字」切分，英文数字按词切分，查询侧同样切分后 AND 匹配。
"""
from __future__ import annotations

import functools
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

from .pinyin import expand_tokens
from .sources import strip_system_context

DB_VERSION = '12'

SCHEMA = '''
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  session_id TEXT,
  title TEXT,
  content_title TEXT,
  title_weak INTEGER DEFAULT 0,
  space TEXT,
  cwd TEXT,
  topic TEXT,
  category TEXT,
  status TEXT,
  summary TEXT,
  q TEXT, c TEXT, f TEXT, v TEXT,
  card_source TEXT,
  tags TEXT,
  msg_count INTEGER DEFAULT 0,
  tool_count INTEGER DEFAULT 0,
  file_count INTEGER DEFAULT 0,
  started_at INTEGER,
  updated_at INTEGER,
  starred INTEGER DEFAULT 0,
  raw_path TEXT UNIQUE,
  raw_mtime INTEGER DEFAULT 0,
  indexed_at INTEGER
);
CREATE VIRTUAL TABLE IF NOT EXISTS convos_fts USING fts5(
  convo_id UNINDEXED,
  ngrams,
  tokenize = 'unicode61'
);
-- 消息级索引：微信式搜索的基建。一条消息一行，同 n-gram 分词。
-- text 列 UNINDEXED：只存不建索引，供展示与上下文；MATCH 走 ngrams 列
-- （unicode61 会把连续中文当一个整 token，必须像 convos_fts 一样预切分）
CREATE VIRTUAL TABLE IF NOT EXISTS msgs_fts USING fts5(
  convo_id UNINDEXED,
  seq UNINDEXED,
  role UNINDEXED,
  text UNINDEXED,
  ngrams,
  tokenize = 'unicode61'
);
CREATE TABLE IF NOT EXISTS convo_files (
  convo_id TEXT,
  path TEXT,
  PRIMARY KEY (convo_id, path)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_files_path ON convo_files(path);
CREATE INDEX IF NOT EXISTS idx_conv_space ON conversations(space);
CREATE INDEX IF NOT EXISTS idx_conv_topic ON conversations(topic);
CREATE INDEX IF NOT EXISTS idx_conv_updated ON conversations(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_conv_category ON conversations(category);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);
'''

_CJK_RE = re.compile(r'[\u4e00-\u9fff]')
_WORD_RE = re.compile(r'[a-z0-9_@./+-]{2,}')


def tokenize(text: str) -> list:
    """中文单字+bigram、英文按词，全部小写。"""
    if not text:
        return []
    low = text.lower()
    tokens = _WORD_RE.findall(low)
    cjk = _CJK_RE.findall(low)
    tokens.extend(cjk)
    tokens.extend(a + b for a, b in zip(cjk, cjk[1:]))
    return tokens


def fts_query(q: str, joiner: str = ' AND ') -> str:
    """把用户查询串转成 FTS5 MATCH 表达式（默认 AND，防注入）。"""
    tokens = tokenize(q)
    if not tokens:
        return ''
    seen, parts = set(), []
    for t in tokens:
        if t in seen:
            continue
        seen.add(t)
        parts.append('"' + t.replace('"', '') + '"')
    return joiner.join(parts)


def _synchronized(fn):
    """HTTP 服务是多线程的，SQLite 连接跨线程用需要加锁。"""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)
    return wrapper


class Store:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------ 写入

    # 单条消息入库上限：系统上下文剥离后绝大多数消息 <2K，超过的多是
    # 超长粘贴（日志/SQL），截断不影响检索主体
    MSG_TEXT_CAP = 12000

    def _msg_rows(self, cid: str, convo: dict):
        """会话消息 → 索引行。剥系统上下文（previous_* 回放/注入块）后写，
        空消息跳过；seq 用原消息下标，供上下文定位。"""
        rows = []
        for i, (role, text) in enumerate(convo.get('messages') or []):
            t = ' '.join(strip_system_context(text or '').split())
            if len(t) < 2:
                continue
            rows.append((cid, i, role, t[:self.MSG_TEXT_CAP]))
        return rows

    @_synchronized
    def upsert(self, convo: dict):
        """convo: sources._pack 的输出 + classify/cards 结果 + files。

        人工编辑过的卡片（card_source='manual'）不被扫描覆盖——
        用户改过的结论优先于规则提取。
        """
        cid = convo['source'] + ':' + convo['session_id']
        ngrams = ' '.join(tokenize(' '.join([
            convo.get('title') or '',
            convo.get('content_title') or '',
            convo.get('summary') or '',
            convo.get('q') or '', convo.get('c') or '',
            convo.get('f') or '', convo.get('v') or '',
            ' '.join(convo.get('tags') or []),
            ' '.join(convo.get('files') or []),
            convo.get('space') or '', convo.get('topic') or '',
            convo.get('user_text') or '',
        ])))
        # 人工编辑保护：已手改的卡片四段不覆盖
        q, c, f, v = convo['q'], convo['c'], convo['f'], convo['v']
        summary, card_source = convo['summary'], convo['card_source']
        old = self.conn.execute(
            'SELECT card_source, q, c, f, v, summary FROM conversations '
            'WHERE id=?', (cid,)).fetchone()
        if old and old['card_source'] == 'manual' and card_source != 'manual':
            q, c, f, v = old['q'], old['c'], old['f'], old['v']
            summary, card_source = old['summary'], 'manual'

        cur = self.conn
        cur.execute('''
            INSERT INTO conversations
              (id, source, session_id, title, content_title, title_weak,
               space, cwd, topic, category,
               status, summary, q, c, f, v, card_source, tags,
               msg_count, tool_count, file_count, started_at, updated_at,
               starred, raw_path, raw_mtime, indexed_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
              title=excluded.title, content_title=excluded.content_title,
              title_weak=excluded.title_weak,
              space=excluded.space, cwd=excluded.cwd,
              topic=excluded.topic, category=excluded.category,
              status=excluded.status, summary=excluded.summary,
              q=excluded.q, c=excluded.c, f=excluded.f, v=excluded.v,
              card_source=excluded.card_source, tags=excluded.tags,
              msg_count=excluded.msg_count, tool_count=excluded.tool_count,
              file_count=excluded.file_count, started_at=excluded.started_at,
              updated_at=excluded.updated_at, raw_mtime=excluded.raw_mtime,
              indexed_at=excluded.indexed_at
        ''', (
            cid, convo['source'], convo['session_id'], convo['title'],
            convo.get('content_title'), 1 if convo.get('title_weak') else 0,
            convo['space'], convo['cwd'], convo['topic'], convo['category'],
            convo['status'], summary, q, c, f, v, card_source,
            ' '.join(convo.get('tags') or []),
            convo['msg_count'], convo['tool_count'],
            len(convo.get('files') or []),
            convo['started_at'], convo['updated_at'],
            convo['raw_path'], convo['raw_mtime'], int(time.time()),
        ))
        cur.execute('DELETE FROM convos_fts WHERE convo_id = ?', (cid,))
        cur.execute('INSERT INTO convos_fts (convo_id, ngrams) VALUES (?,?)',
                    (cid, ngrams))
        cur.execute('DELETE FROM msgs_fts WHERE convo_id = ?', (cid,))
        cur.executemany(
            'INSERT INTO msgs_fts (convo_id, seq, role, text, ngrams) '
            'VALUES (?,?,?,?,?)',
            [(c, s, r, t, ' '.join(tokenize(t)))
             for c, s, r, t in self._msg_rows(cid, convo)])
        cur.execute('DELETE FROM convo_files WHERE convo_id = ?', (cid,))
        cur.executemany(
            'INSERT OR IGNORE INTO convo_files (convo_id, path) VALUES (?,?)',
            [(cid, p) for p in (convo.get('files') or [])])
        return cid

    @_synchronized
    def update_card(self, cid: str, fields: dict):
        """人工编辑结论卡片（card_source 置 manual，扫描不再覆盖）。"""
        sets, args = [], []
        for k in ('q', 'c', 'f', 'v', 'summary'):
            if k in fields:
                sets.append(f'{k}=?')
                args.append(fields[k])
        sets.append("card_source='manual'")
        args.append(cid)
        self.conn.execute(
            f'UPDATE conversations SET {", ".join(sets)} WHERE id=?', args)
        self.conn.commit()

    @_synchronized
    def batch_set_star(self, ids, starred: bool):
        self.conn.executemany(
            'UPDATE conversations SET starred=? WHERE id=?',
            [(1 if starred else 0, i) for i in ids])
        self.conn.commit()

    @_synchronized
    def batch_set_category(self, ids, category: str):
        self.conn.executemany(
            'UPDATE conversations SET category=? WHERE id=?',
            [(category, i) for i in ids])
        self.conn.commit()

    @_synchronized
    def set_star(self, cid: str, starred: bool):
        self.conn.execute(
            'UPDATE conversations SET starred=? WHERE id=?',
            (1 if starred else 0, cid))
        self.conn.commit()

    @_synchronized
    def set_meta(self, key: str, value: str):
        self.conn.execute(
            'INSERT INTO meta(key,value) VALUES(?,?) '
            'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
            (key, value))
        self.conn.commit()

    @_synchronized
    def get_meta(self, key: str, default=None):
        row = self.conn.execute(
            'SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return row['value'] if row else default

    @_synchronized
    def raw_mtime_map(self):
        return {r['raw_path']: r['raw_mtime']
                for r in self.conn.execute(
                    'SELECT raw_path, raw_mtime FROM conversations')}

    @_synchronized
    def clear_all(self):
        # 全量重建：DROP 后按最新 SCHEMA 重建（加列时旧表拿不到新列）
        self.conn.executescript(
            'DROP TABLE IF EXISTS conversations; '
            'DROP TABLE IF EXISTS convos_fts; '
            'DROP TABLE IF EXISTS msgs_fts; '
            'DROP TABLE IF EXISTS convo_files;')
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------ 查询

    _COLS = ('id, source, session_id, title, content_title, title_weak, '
             'space, cwd, topic, category, status, summary, q, c, f, v, '
             'card_source, tags, msg_count, tool_count, file_count, '
             'started_at, updated_at, starred, raw_path')

    def _row(self, r):
        d = dict(r)
        d['tags'] = (d.get('tags') or '').split()
        d['starred'] = bool(d.get('starred'))
        d['title_weak'] = bool(d.get('title_weak'))
        return d

    @_synchronized
    def get(self, cid: str):
        r = self.conn.execute(
            f'SELECT {self._COLS} FROM conversations WHERE id=?',
            (cid,)).fetchone()
        return self._row(r) if r else None

    @_synchronized
    def files_of(self, cid: str):
        return [r['path'] for r in self.conn.execute(
            'SELECT path FROM convo_files WHERE convo_id=? '
            'ORDER BY path', (cid,))]

    @_synchronized
    def list(self, space=None, topic=None, category=None, status=None,
             starred=False, followup=False, limit=200, offset=0):
        sql = f'SELECT {self._COLS} FROM conversations WHERE 1=1'
        args = []
        if space:
            sql += ' AND space=?'
            args.append(space)
        if topic:
            sql += ' AND topic=?'
            args.append(topic)
        if category:
            sql += ' AND category=?'
            args.append(category)
        if status:
            sql += ' AND status=?'
            args.append(status)
        if starred:
            sql += ' AND starred=1'
        if followup:
            sql += " AND status='followup'"
        sql += ' ORDER BY updated_at DESC LIMIT ? OFFSET ?'
        args += [limit, offset]
        return [self._row(r) for r in self.conn.execute(sql, args)]

    def search(self, query, space=None, category=None, limit=100):
        """兼容旧调用方：只返回行列表。"""
        return self.search_full(query, space, category, limit)['items']

    @_synchronized
    def search_full(self, query, space=None, category=None, limit=100):
        """支持语法：file:xxx / type:xxx / tag:xxx / space:xxx + 自由词。

        返回 {'items', 'fallback'}；fallback='or' 表示 AND 全词零命中、
        已自动放宽为「任一命中」。拼音查询在此展开。
        """
        file_q = type_q = tag_q = space_q = None
        words = []
        for tok in (query or '').split():
            low = tok.lower()
            if low.startswith('file:'):
                file_q = tok[5:]
            elif low.startswith('type:'):
                type_q = tok[5:]
            elif low.startswith('tag:'):
                tag_q = tok[4:]
            elif low.startswith('space:'):
                space_q = tok[6:]
            elif tok:
                words.append(tok)
        # 拼音扩展：gd / gongdan → 工单（领域词典，无命中的词原样保留）
        words = expand_tokens(words)
        if space and not space_q:
            space_q = space
        if category and not type_q:
            type_q = category

        sql = f'SELECT {self._COLS} FROM conversations WHERE 1=1'
        args = []
        if space_q:
            sql += ' AND space LIKE ?'
            args.append(f'%{space_q}%')
        if type_q:
            names = {v.lower(): k for k, v in
                     {'debug': '排查', 'dev': '开发', 'ops': '运维',
                      'release': '上线评估', 'doc': '文档'}.items()}
            cat = type_q.lower()
            if cat in names:
                sql += ' AND category=?'
                args.append(names[cat])
            else:
                sql += ' AND (category LIKE ? OR tags LIKE ?)'
                args += [f'%{type_q}%', f'%{type_q}%']
        if tag_q:
            sql += ' AND tags LIKE ?'
            args.append(f'%{tag_q}%')
        if file_q:
            sql += (' AND id IN (SELECT convo_id FROM convo_files '
                    'WHERE path LIKE ?)')
            args.append(f'%{file_q}%')
        sql += ' ORDER BY updated_at DESC LIMIT ?'

        fallback = None
        if words:
            match = fts_query(' '.join(words))
            rows = self._run_match(sql, match, args, limit)
            if not rows and len(words) > 1:
                # 多词 AND 零命中 → 放宽为 OR（比空结果有用）
                match = fts_query(' '.join(words), ' OR ')
                rows = self._run_match(sql, match, args, limit)
                if rows:
                    fallback = 'or'
        else:
            rows = self._run_match(sql, '', args, limit)
        return {'items': [self._row(r) for r in rows],
                'fallback': fallback}

    def _run_match(self, sql, match, args, limit):
        if match:
            full = sql.replace(
                ' WHERE 1=1',
                ' WHERE 1=1 AND id IN (SELECT convo_id FROM convos_fts '
                'WHERE convos_fts MATCH ?)', 1)
            return list(self.conn.execute(full, [match] + args + [limit]))
        return list(self.conn.execute(sql, args + [limit]))

    # -------------------------------------------------- 消息级搜索（微信式）

    # 单个会话最多展示几条命中消息，防止长篇对话刷屏
    MAX_HITS_PER_CONVO = 3

    @_synchronized
    def msg_search(self, query, limit=40):
        """消息级全文搜索：返回命中消息 + 所属会话信息。

        与 search_full 同一套查询解析（拼音扩展、AND→OR 兜底）；
        items 每项含 convo_id/seq/role/text + 会话标题/时间/来源，
        前端负责截取窗口与高亮。terms 回传高亮词表（含拼音展开）。
        """
        words = []
        for tok in (query or '').split():
            low = tok.lower()
            if low.startswith(('file:', 'type:', 'tag:', 'space:')):
                continue  # 会话级语法对消息级搜索无意义
            if tok:
                words.append(tok)
        words = expand_tokens(words)
        out = {'items': [], 'total': 0, 'fallback': None,
               'terms': words, 'query': query or ''}
        if not words:
            return out

        sql = ('SELECT m.convo_id AS convo_id, m.seq AS seq, '
               'm.role AS role, m.text AS text, '
               'c.title AS title, c.content_title AS content_title, '
               'c.title_weak AS title_weak, c.updated_at AS updated_at, '
               'c.source AS source '
               'FROM msgs_fts m JOIN conversations c ON c.id = m.convo_id '
               # FTS5 的 MATCH 只认表名不认别名（WHERE m MATCH 会报 no such column）
               'WHERE msgs_fts MATCH ? ORDER BY c.updated_at DESC, m.seq')

        def run(match_expr):
            return list(self.conn.execute(
                sql + ' LIMIT ?', [match_expr, limit * 8]))

        rows = run(fts_query(' '.join(words)))
        if not rows and len(words) > 1:
            rows = run(fts_query(' '.join(words), ' OR '))
            if rows:
                out['fallback'] = 'or'
        # 跨会话轮询打散：先取每场第一条命中、再第二条……否则最新会话的
        # 几条命中会刷满整个列表（微信的搜索结果也是各聊天交替出现）
        by_convo = {}
        for r in rows:
            by_convo.setdefault(r['convo_id'], []).append(r)
        items = []
        for depth in range(self.MAX_HITS_PER_CONVO):
            for rs in by_convo.values():
                if depth < len(rs):
                    items.append(dict(rs[depth]))
                    if len(items) >= limit:
                        break
            if len(items) >= limit:
                break
        out['items'] = items
        out['total'] = len(items)
        return out

    @_synchronized
    def messages_around(self, cid, seq, window=2):
        """取某条消息前后各 window 条（点命中消息后的上下文预览）。"""
        rows = list(self.conn.execute(
            'SELECT seq, role, text FROM msgs_fts WHERE convo_id=? '
            'AND seq BETWEEN ? AND ? ORDER BY seq',
            (cid, seq - window, seq + window)))
        return [dict(r) for r in rows]

    @_synchronized
    def files_index(self, q=None, limit=200):
        """文件 → 涉及它的会话数（反查入口）。"""
        sql = ('SELECT path, COUNT(*) AS n FROM convo_files')
        args = []
        if q:
            sql += ' WHERE path LIKE ?'
            args.append(f'%{q}%')
        sql += ' GROUP BY path ORDER BY n DESC, path LIMIT ?'
        args.append(limit)
        return [dict(r) for r in self.conn.execute(sql, args)]

    @_synchronized
    def convos_by_file(self, path_q, limit=50):
        rows = self.conn.execute(
            f'SELECT {self._COLS} FROM conversations '
            'WHERE id IN (SELECT convo_id FROM convo_files WHERE path LIKE ?) '
            'ORDER BY updated_at DESC LIMIT ?',
            (f'%{path_q}%', limit)).fetchall()
        return [self._row(r) for r in rows]

    @_synchronized
    def stats(self):
        total = self.conn.execute(
            'SELECT COUNT(*) AS n FROM conversations').fetchone()['n']
        by_source = {r['source']: r['n'] for r in self.conn.execute(
            'SELECT source, COUNT(*) AS n FROM conversations GROUP BY source')}
        by_category = {r['category']: r['n'] for r in self.conn.execute(
            'SELECT category, COUNT(*) AS n FROM conversations '
            'GROUP BY category')}
        by_topic = {r['topic'] or '待归类': r['n'] for r in self.conn.execute(
            'SELECT topic, COUNT(*) AS n FROM conversations GROUP BY topic')}
        by_space = {r['space']: r['n'] for r in self.conn.execute(
            'SELECT space, COUNT(*) AS n FROM conversations GROUP BY space')}
        by_status = {r['status']: r['n'] for r in self.conn.execute(
            'SELECT status, COUNT(*) AS n FROM conversations GROUP BY status')}
        files = self.conn.execute(
            'SELECT COUNT(DISTINCT path) AS n FROM convo_files').fetchone()['n']
        return {'total': total, 'by_source': by_source,
                'by_category': by_category, 'by_topic': by_topic,
                'by_space': by_space, 'by_status': by_status,
                'files': files}

    def db_size(self):
        try:
            return os.path.getsize(self.db_path)
        except OSError:
            return 0

    def close(self):
        self.conn.close()
