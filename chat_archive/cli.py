"""CLI 入口：scan / serve / search / files / show / stats / sources。"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from . import __version__
from .sources import (discover, PARSERS, content_title_of, session_id_of,
                      merge_segments)
from .classify import (classify_category, classify_topic, classify_status,
                       extract_tags, is_weak_title, CATEGORY_NAMES)
from .cards import build_card, user_intent_text, CARD_VERSION
from .store import Store, DB_VERSION

DEFAULT_DB = Path(__file__).resolve().parent.parent / 'data' / 'archive.db'


# ---------------------------------------------------------------- scan

def cmd_scan(args):
    store = Store(args.db)
    only = set(args.source.split(',')) if args.source else None
    sources = discover(only)
    # 库结构版本 / 卡片规则版本变化 → 自动全量重建（否则增量会跳过已索引会话，
    # 旧表也拿不到新列，upsert 会批量报「no column named」）
    if (store.get_meta('db_version') != DB_VERSION
            or store.get_meta('card_version') != CARD_VERSION):
        args.full = True
    if args.full:
        store.clear_all()
        store.set_meta('db_version', DB_VERSION)
        store.set_meta('card_version', CARD_VERSION)

    # 预分组：同一 session 的多个文件（Codex 续跑会话）合并为一场对话。
    # 指纹 = 全段 mtime 之和——任一段变动即重新合并；raw_path 记首段路径。
    groups = {}  # cid -> {'source', 'label', 'segs': [(path, mtime)]}
    for name, label, paths in sources:
        for path in paths:
            try:
                mtime = int(path.stat().st_mtime)
            except OSError:
                continue
            cid = name + ':' + session_id_of(path, name)
            g = groups.setdefault(
                cid, {'source': name, 'label': label, 'segs': []})
            g['segs'].append((path, mtime))

    known = store.raw_mtime_map()
    t0 = time.time()
    counts = {}  # source -> [new, skip, fail, all]
    done = 0

    for cid, g in groups.items():
        src = g['source']
        c = counts.setdefault(src, [0, 0, 0, 0])
        c[3] += 1
        # 文件名以时间戳开头，排序即时序
        segs = sorted(g['segs'])
        fp = sum(m for _, m in segs)
        first_path = str(segs[0][0])
        if not args.full and known.get(first_path) == fp:
            c[1] += 1
            continue
        convos, failed = [], False
        for p, _m in segs:
            try:
                pc = PARSERS[src](p)
            except Exception as e:  # 单文件失败不中断整体扫描
                print(f'  [warn] {p.name}: {e}', file=sys.stderr)
                failed = True
                break
            if pc:
                convos.append(pc)
        if failed:
            c[2] += 1
            continue
        if not convos:
            c[1] += 1  # 空会话（只有 session_meta 等，无消息）计为跳过
            continue
        convo = merge_segments(convos)
        convo['raw_path'] = first_path
        convo['raw_mtime'] = fp
        # 打标 + 结论卡片（标题命中权重加倍：标题是分类的最强信号）
        user_text = ' '.join(
            t for r, t in convo['messages'] if r == 'user')[:6000]
        text_for_rules = convo['title'] + ' ' + convo['title'] + ' ' + user_text
        # 内容标题：从第一条真实用户消息蒸馏——ai-title 可能是任务名
        # （如「运行日志查询脚本任务」），原样展示等于没归档。
        # 挖不到合格结果时回退原标题，弱标题与非弱标题都走同一逻辑
        convo['title_weak'] = is_weak_title(convo['title'])
        convo['content_title'] = content_title_of(
            convo['messages'], fallback=convo['title'],
            title_weak=convo['title_weak'])
        convo['category'] = classify_category(text_for_rules)
        convo['topic'] = classify_topic(text_for_rules)
        convo['msg_count'] = sum(
            1 for r, _ in convo['messages'] if r == 'user')
        convo['status'] = classify_status(
            ' '.join(t for r, t in convo['messages'] if r == 'assistant'),
            convo['msg_count'])
        card = build_card(convo['messages'], convo['title'])
        convo.update(q=card['q'], c=card['c'], f=card['f'], v=card['v'],
                     summary=card['summary'], card_source=card['source'])
        convo['tags'] = extract_tags(text_for_rules, convo['category'],
                                     convo['topic'], convo['files'])
        convo['user_text'] = user_intent_text(convo['messages'])
        try:
            store.upsert(convo)
            c[0] += 1
        except Exception as e:
            print(f'  [warn] {first_path}: {e}', file=sys.stderr)
            c[2] += 1
        done += 1
        if done % 100 == 0:
            print(f'  已处理 {done}/{len(groups)} 场 ...', flush=True)
            store.conn.commit()
    store.conn.commit()

    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    store.set_meta('last_scan', now)
    store.set_meta('scan_count',
                   str(int(store.get_meta('scan_count', '0')) + 1))
    store.close()

    print(f'\n扫描完成（{time.time() - t0:.1f}s）· {now}')
    for name, label, _paths in sources:
        if name in counts:
            n_new, n_skip, n_fail, n_all = counts[name]
            print(f'  {label:<12} 新增 {n_new:>4} / 跳过 {n_skip:>4} / '
                  f'失败 {n_fail:>2} / 共 {n_all}')
    s = Store(args.db).stats()
    print(f'索引库共 {s["total"]} 场对话，涉及文件 {s["files"]} 个'
          f'（{args.db}）')
    return 0


# ---------------------------------------------------------------- search

def _fmt_time(epoch):
    if not epoch:
        return '-'
    return datetime.fromtimestamp(epoch).strftime('%m-%d %H:%M')


def cmd_search(args):
    store = Store(args.db)
    rows = store.search(args.query, limit=args.limit)
    if not rows:
        print('没有命中。试试 file:类名 / type:排查 / tag:工单 语法。')
        return 1
    print(f'命中 {len(rows)} 场：\n')
    for r in rows:
        cat = CATEGORY_NAMES.get(r['category'], r['category'])
        print(f"  [{r['id'].split(':')[0]:>9}] {_fmt_time(r['updated_at'])}  "
              f"{cat:<4} {r['title']}")
        brief = r['summary'] or r['c'] or r['f'] or ''
        if brief:
            print(f"             └ {brief[:80]}")
    return 0


# ---------------------------------------------------------------- files

def cmd_files(args):
    store = Store(args.db)
    if args.path:
        rows = store.convos_by_file(args.path, limit=args.limit)
        print(f'与「{args.path}」相关的对话 {len(rows)} 场：\n')
        for r in rows:
            print(f"  [{r['id'].split(':')[0]:>9}] "
                  f"{_fmt_time(r['updated_at'])}  {r['title']}")
        return 0
    rows = store.files_index(args.query, limit=args.limit)
    print(f'高频涉及文件 Top {len(rows)}：\n')
    for r in rows:
        print(f"  {r['n']:>3} 场  {r['path']}")
    return 0


# ---------------------------------------------------------------- show

def cmd_show(args):
    store = Store(args.db)
    row = _find_convo(store, args.id)
    if not row:
        print(f'找不到 id 以 「{args.id}」 开头的对话')
        return 1
    files = store.files_of(row['id'])
    print(f"\n{row['title']}")
    print(f"  来源     {row['source']}  ({row['session_id']})")
    print(f"  空间     {row['space']}   {row['cwd'] or ''}")
    print(f"  时间     {datetime.fromtimestamp(row['updated_at'])}"
          f"   轮次 {row['msg_count']}   工具调用 {row['tool_count']}")
    print(f"  类型     {CATEGORY_NAMES.get(row['category'], row['category'])}"
          f"   主题 {row['topic'] or '待归类'}   状态 {row['status']}")
    print(f"  标签     {' '.join(row['tags'])}")
    print(f"  原文     {row['raw_path']}")
    for label, key in (('问题', 'q'), ('根因', 'c'), ('修复', 'f'),
                       ('验证', 'v')):
        if row[key]:
            print(f'  {label}  {row[key]}')
    if files:
        print(f"  涉及文件 {len(files)} 个：")
        for f in files[:20]:
            print(f'    - {f}')
    print()
    return 0


# ---------------------------------------------------------------- open

def _find_convo(store, id_prefix):
    for cand in store.list(limit=100000):
        if cand['id'].startswith(id_prefix) or \
                cand['id'].split(':')[-1].startswith(id_prefix):
            return cand
    return None


def cmd_open(args):
    """跳回原对话：WorkBuddy 深链 / codex·claude 终端恢复 / Finder 兜底。"""
    import subprocess
    from .opener import resume_command, open_in_terminal
    store = Store(args.db)
    row = _find_convo(store, args.id)
    if not row:
        print(f'找不到 id 以 「{args.id}」 开头的对话')
        return 1
    if row['source'] == 'workbuddy':
        # WorkBuddy 注册了 workbuddy:// scheme，主进程 navigateToSession
        # 用的就是 workbuddy://chat/<sessionId>
        url = 'workbuddy://chat/' + row['session_id']
        subprocess.run(['open', url], check=False)
        print(f'已请求打开 WorkBuddy 对话：{row["title"]}')
        print(f'  深链 {url}')
    elif row['source'] in ('codex', 'claude'):
        # 终端 CLI 无 URL scheme，改用会话恢复命令拼 Terminal 唤起
        cmd = resume_command(row['source'], row['cwd'], row['session_id'])
        ok, msg = open_in_terminal(cmd)
        print(f'{"已" if ok else "未能"}在 Terminal 恢复对话：{row["title"]}')
        print(f'  命令 {cmd}')
        print('  ' + msg + ('' if ok else '，可手动复制上面的命令执行'))
    else:
        path = row['raw_path']
        if Path(path).exists():
            subprocess.run(['open', '-R', path], check=False)
            print(f'已在 Finder 显示原文文件：{path}')
        else:
            subprocess.run(['open', str(Path(path).parent)], check=False)
            print(f'原文文件已不存在，已打开所在目录：{Path(path).parent}')
    return 0


# ---------------------------------------------------------------- stats

def cmd_stats(args):
    store = Store(args.db)
    s = store.stats()
    print(f"\n索引库：{args.db}")
    print(f"  对话总数   {s['total']}")
    print(f"  涉及文件   {s['files']}")
    print(f"  最近扫描   {store.get_meta('last_scan', '从未扫描')}")
    print(f"  库文件大小 {store.db_size() / 1024:.0f} KB\n")
    for title, key in (('来源', 'by_source'), ('类型', 'by_category'),
                       ('状态', 'by_status'), ('主题', 'by_topic')):
        items = sorted(s[key].items(), key=lambda kv: -kv[1])
        name_map = {'debug': '排查', 'dev': '开发', 'ops': '运维',
                    'release': '上线评估', 'doc': '文档', 'other': '待归类',
                    'resolved': '已解决', 'followup': '待跟进',
                    'open': '进行中'}
        parts = [f"{name_map.get(k, k)} {v}" for k, v in items]
        print(f"  {title:<4} {' · '.join(parts)}")
    print(f"\n  空间 Top：")
    for k, v in sorted(s['by_space'].items(), key=lambda kv: -kv[1])[:10]:
        print(f"    {v:>4}  {k}")
    return 0


# ---------------------------------------------------------------- serve

def cmd_serve(args):
    from .server import serve
    store = Store(args.db)
    if store.stats()['total'] == 0:
        print('索引库为空，先执行一次 scan。\n')
    # 端口被占用时自动顺延到下一个可用端口（本地工具常见：忘了关旧实例）
    httpd, port = None, args.port
    for candidate in range(args.port, args.port + 11):
        try:
            httpd = serve(store, host=args.host, port=candidate)
            port = candidate
            break
        except OSError:
            continue
    if httpd is None:
        print(f'端口 {args.port}~{args.port + 10} 都被占用了，'
              f'用 --port 换个端口再试。')
        return 1
    if port != args.port:
        print(f'（端口 {args.port} 已被占用，已自动使用 {port}）')
    url = f'http://{args.host}:{port}'
    print(f'chat-archive v{__version__} 已启动：{url}')
    print(f'  索引库 {args.db}（{store.stats()["total"]} 场对话）')
    print('  按 Ctrl+C 停止。')
    # 机器可读行：Electron 壳从 stdout 解析实际监听地址（端口被占用会自动顺延）
    print(f'CHAT_ARCHIVE_LISTENING {url}', flush=True)
    if args.open:
        import subprocess
        subprocess.run(['open', url], check=False)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n已停止。')
    finally:
        httpd.server_close()
        store.close()
    return 0


# ---------------------------------------------------------------- main

def build_parser():
    p = argparse.ArgumentParser(
        prog='chat-archive',
        description='本地 AI 对话归档检索工具（CLI + 本地网页）')
    p.add_argument('--version', action='version',
                   version=f'chat-archive {__version__}')
    p.add_argument('--db', default=str(DEFAULT_DB),
                   help=f'索引库路径（默认 {DEFAULT_DB}）')
    sub = p.add_subparsers(dest='cmd', required=True)

    sp = sub.add_parser('scan', help='扫描本地 Agent 会话并建立索引')
    sp.add_argument('--source', help='只扫指定来源，逗号分隔：'
                                      'workbuddy,codex,claude')
    sp.add_argument('--full', action='store_true',
                    help='清空重建（默认按 mtime 增量）')
    sp.set_defaults(func=cmd_scan)

    sp = sub.add_parser('search', help='全文搜索（支持 file:/type:/tag: 语法）')
    sp.add_argument('query')
    sp.add_argument('--limit', type=int, default=30)
    sp.set_defaults(func=cmd_search)

    sp = sub.add_parser('files', help='文件反查 / 高频文件列表')
    sp.add_argument('path', nargs='?',
                    help='文件名或路径片段，反查涉及它的对话')
    sp.add_argument('--query', help='按文件名过滤列表')
    sp.add_argument('--limit', type=int, default=50)
    sp.set_defaults(func=cmd_files)

    sp = sub.add_parser('show', help='查看一场对话的详情卡片')
    sp.add_argument('id', help='会话 id 前缀')
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser('open', help='跳回原对话（WorkBuddy 深链 / codex·claude 终端恢复）')
    sp.add_argument('id', help='会话 id 前缀')
    sp.set_defaults(func=cmd_open)

    sp = sub.add_parser('stats', help='索引库概览')
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser('serve', help='启动本地网页')
    sp.add_argument('--host', default='127.0.0.1')
    sp.add_argument('--port', type=int, default=8765)
    sp.add_argument('--open', action='store_true', help='同时打开浏览器')
    sp.set_defaults(func=cmd_serve)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
