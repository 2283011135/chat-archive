"""本地 HTTP 服务：JSON API + 内置网页（http.server，仅标准库）。

只绑定 127.0.0.1，原文与索引均在本机。
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

WEB_DIR = Path(__file__).resolve().parent.parent / 'web'


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode('utf-8')


class Handler(BaseHTTPRequestHandler):
    store = None  # 由 serve() 注入
    server_version = 'ChatArchive/0.1'

    def log_message(self, fmt, *args):  # 静默默认访问日志
        pass

    # ---------------------------------------------------------- helpers

    def _send_json(self, obj, code=200):
        body = _json_bytes(obj)
        self.send_response(code)
        self.send_header('Content-Type',
                         'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _cors(self):
        # Electron 浮层以 file:// 加载，origin 为 null，需要显式放行
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')

    def _send_file(self, path: Path, content_type: str):
        try:
            body = path.read_bytes()
        except OSError:
            self._send_json({'error': 'not found'}, 404)
            return
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _params(self):
        return {k: v[0] for k, v in
                parse_qs(urlparse(self.path).query).items()}

    # ---------------------------------------------------------- routes

    def do_GET(self):
        path = urlparse(self.path).path
        p = self._params()
        st = self.store

        if path == '/' or path == '/index.html':
            self._send_file(WEB_DIR / 'index.html', 'text/html; charset=utf-8')
        elif path == '/api/stats':
            s = st.stats()
            s['last_scan'] = st.get_meta('last_scan')
            s['db_size'] = st.db_size()
            s['scan_count'] = st.get_meta('scan_count', '0')
            self._send_json(s)
        elif path == '/api/conversations':
            rows = st.list(
                space=p.get('space'), topic=p.get('topic'),
                category=p.get('type'), status=p.get('status'),
                starred=p.get('star') == '1',
                followup=p.get('followup') == '1',
                limit=int(p.get('limit', 300)),
                offset=int(p.get('offset', 0)))
            self._send_json({'items': rows, 'total': len(rows)})
        elif path == '/api/search':
            r = st.search_full(
                p.get('q', ''), space=p.get('space'),
                category=p.get('type'),
                limit=int(p.get('limit', 200)))
            self._send_json({'items': r['items'], 'total': len(r['items']),
                             'fallback': r['fallback'],
                             'query': p.get('q', '')})
        elif path == '/api/msg-search':
            # 消息级搜索（微信式）：命中消息 + 所属会话，前端截窗口高亮
            r = st.msg_search(p.get('q', ''),
                              limit=int(p.get('limit', 40)))
            self._send_json(r)
        elif path == '/api/messages':
            # 命中消息的上下文预览（点击消息结果后展开前后几条）
            rows = st.messages_around(
                p.get('convo_id', ''), int(p.get('seq', 0)),
                window=int(p.get('window', 2)))
            self._send_json({'items': rows})
        elif path.startswith('/api/convo/'):
            # 会话 id 形如 source:session_id，冒号会被前端 encodeURIComponent
            # 编成 %3A，urlparse 不解码 path，必须手动 unquote 再查库
            cid = unquote(path[len('/api/convo/'):])
            row = st.get(cid)
            if not row:
                self._send_json({'error': 'not found'}, 404)
                return
            row['files'] = st.files_of(cid)
            self._send_json(row)
        elif path == '/api/files':
            self._send_json({
                'items': st.files_index(p.get('q'),
                                        limit=int(p.get('limit', 300)))})
        elif path == '/api/file-convos':
            rows = st.convos_by_file(p.get('path', ''),
                                     limit=int(p.get('limit', 100)))
            self._send_json({'items': rows, 'total': len(rows)})
        elif path == '/api/sources':
            from .sources import discover
            out = []
            for name, label, paths in discover():
                out.append({'name': name, 'label': label,
                            'files': len(paths),
                            'root': str(paths[0].parents[1]) if paths else None})
            self._send_json({'items': out})
        else:
            self._send_json({'error': 'not found'}, 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get('Content-Length') or 0)
        try:
            body = json.loads(self.rfile.read(length) or b'{}')
        except json.JSONDecodeError:
            body = {}
        if path.startswith('/api/convo/') and path.endswith('/star'):
            cid = unquote(path[len('/api/convo/'):-len('/star')])
            row = self.store.get(cid)
            if not row:
                self._send_json({'error': 'not found'}, 404)
                return
            starred = bool(body.get('starred'))
            self.store.set_star(cid, starred)
            self._send_json({'ok': True, 'starred': starred})
        elif path.startswith('/api/convo/') and path.endswith('/card'):
            # 人工编辑结论卡片（写回索引库，扫描不再覆盖）
            cid = unquote(path[len('/api/convo/'):-len('/card')])
            row = self.store.get(cid)
            if not row:
                self._send_json({'error': 'not found'}, 404)
                return
            fields = {k: body.get(k, '') for k in ('q', 'c', 'f', 'v', 'summary')}
            self.store.update_card(cid, fields)
            self._send_json({'ok': True})
        elif path == '/api/batch':
            # 批量操作：star / unstar / category
            action = body.get('action')
            ids = body.get('ids') or []
            if not ids:
                self._send_json({'error': 'empty ids'}, 400)
                return
            if action in ('star', 'unstar'):
                self.store.batch_set_star(ids, action == 'star')
            elif action == 'category':
                cat = body.get('value')
                if cat not in ('debug', 'dev', 'ops', 'release', 'doc', 'other'):
                    self._send_json({'error': 'bad category'}, 400)
                    return
                self.store.batch_set_category(ids, cat)
            else:
                self._send_json({'error': 'bad action'}, 400)
                return
            self._send_json({'ok': True, 'affected': len(ids)})
        elif path == '/api/open':
            # 跳回原对话：WorkBuddy 返回深链由前端跳转，codex/claude 在此唤起终端
            from .opener import resume_command, open_in_terminal
            row = self.store.get(body.get('id', ''))
            if not row:
                self._send_json({'error': 'not found'}, 404)
                return
            if row['source'] == 'workbuddy':
                self._send_json({
                    'action': 'deeplink',
                    'url': 'workbuddy://chat/' + row['session_id']})
            elif row['source'] in ('codex', 'claude'):
                cmd = resume_command(row['source'], row['cwd'],
                                     row['session_id'])
                ok, msg = open_in_terminal(cmd)
                self._send_json({'action': 'terminal', 'ok': ok,
                                 'command': cmd, 'message': msg})
            else:
                self._send_json({'action': 'none',
                                 'message': '未知来源：' + str(row['source'])})
        else:
            self._send_json({'error': 'not found'}, 404)


def serve(store, host='127.0.0.1', port=8765):
    Handler.store = store
    httpd = ThreadingHTTPServer((host, port), Handler)
    return httpd
