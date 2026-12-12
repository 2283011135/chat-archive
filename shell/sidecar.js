// Python 后端 sidecar：拉起本地 HTTP 服务 / 执行重扫描。
// 后端是纯标准库 Python，任何 3.8+ 解释器都能跑；这里按优先级探测。
const { spawn, execFile } = require('child_process');
const fs = require('fs');
const path = require('path');
const { app } = require('electron');

// chat-archive 仓库根（chat_archive 包的上层目录）。
// 开发态（shell/ 下直接 electron .）__dirname/.. 即仓库根；
// 打包进 ChatArchive.app 后 __dirname 落在 Contents/Resources/app 里，
// 依次回退：环境变量 → 开发态相对路径 → 构建时写入的绝对根 →
// 相对 .app 往上六级（.app 通常就在 <仓库>/shell/build/ 下，项目整体
// 搬迁也能找到）
function resolveProjectRoot() {
  const envRoot = process.env.CHAT_ARCHIVE_ROOT;
  if (envRoot && fs.existsSync(path.join(envRoot, 'chat_archive'))) return envRoot;
  const here = path.resolve(__dirname, '..');
  if (fs.existsSync(path.join(here, 'chat_archive'))) return here;
  const embedded = (require('./package.json') || {}).chatArchiveRoot;
  if (embedded && fs.existsSync(path.join(embedded, 'chat_archive'))) return embedded;
  const rel = path.resolve(__dirname, '../../../../..');
  if (fs.existsSync(path.join(rel, 'chat_archive'))) return rel;
  return here; // 兜底：让后端自己报「找不到包」，错误更直观
}

const PROJECT_ROOT = resolveProjectRoot();
const DEFAULT_PORT = 8791;
const STARTUP_TIMEOUT = 30000;
// 打包态索引库落 userData：.app 包内只读且升级会被整体覆盖，放包里必然丢库
const PACKAGED_DB = app.isPackaged
  ? path.join(app.getPath('userData'), 'archive.db') : null;
const SPAWN_ENV = {
  ...process.env,
  PYTHONUTF8: '1',
  PYTHONIOENCODING: 'utf-8',
  PYTHONDONTWRITEBYTECODE: '1',
};

// CLI 参数：--db 是顶层参数，必须排在子命令之前才被 argparse 认到
function cliArgs(sub, extra) {
  const args = ['-m', 'chat_archive.cli'];
  if (PACKAGED_DB) args.push('--db', PACKAGED_DB);
  args.push(sub, ...(extra || []));
  return args;
}

function candidatePythons() {
  const list = [];
  if (process.env.CHAT_ARCHIVE_PYTHON) list.push(process.env.CHAT_ARCHIVE_PYTHON);
  list.push('python3'); // PATH 解析
  list.push('/usr/bin/python3'); // macOS CLT
  ['/Applications/ServBay/script/alias/python3', '/opt/homebrew/bin/python3']
    .forEach(p => { if (fs.existsSync(p)) list.push(p); });
  return list;
}

function works(bin) {
  return new Promise(resolve => {
    execFile(bin, ['--version'], (err, stdout, stderr) => {
      resolve(!err && /Python 3/.test(stdout + stderr));
    });
  });
}

async function resolvePython(cached) {
  if (cached && fs.existsSync(cached) && await works(cached)) return cached;
  for (const bin of candidatePythons()) {
    if (await works(bin)) return bin;
  }
  return null;
}

class Sidecar {
  constructor(state) {
    this.state = state;
    this.proc = null;
    this.baseUrl = null;
    this.scanning = false;
  }

  // 启动 HTTP 服务；解析 stdout 里的 CHAT_ARCHIVE_LISTENING 行拿真实端口
  start() {
    return resolvePython(this.state.get('pythonPath')).then(py => {
      if (!py) {
        throw new Error('找不到可用的 Python 3。请安装 Python 3，或用环境变量 '
          + 'CHAT_ARCHIVE_PYTHON 指定解释器路径。');
      }
      this.state.set('pythonPath', py);
      this.proc = spawn(py, cliArgs('serve', ['--host', '127.0.0.1',
        '--port', String(DEFAULT_PORT)]), { cwd: PROJECT_ROOT, env: SPAWN_ENV });
      return new Promise((resolve, reject) => {
        let settled = false;
        const done = (fn, arg) => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          fn(arg);
        };
        const timer = setTimeout(() => done(reject,
          new Error('后端启动超时（30s）')), STARTUP_TIMEOUT);
        let buf = '';
        this.proc.stdout.on('data', d => {
          buf += d.toString();
          const m = buf.match(/CHAT_ARCHIVE_LISTENING (\S+)/);
          if (m) {
            this.baseUrl = m[1];
            done(resolve, this.baseUrl);
          }
        });
        this.proc.stderr.on('data', d =>
          process.stderr.write('[sidecar] ' + d.toString()));
        this.proc.on('exit', code => {
          this.baseUrl = null;
          done(reject, new Error('后端进程提前退出，code=' + code));
        });
      });
    });
  }

  // 重扫描（阻塞直至完成）；后端与 HTTP 服务各自开库连接，SQLite 自行加锁
  scan() {
    if (this.scanning) return Promise.resolve({ ok: false, reason: 'busy' });
    this.scanning = true;
    const py = this.state.get('pythonPath') || 'python3';
    return new Promise(resolve => {
      const p = spawn(py, cliArgs('scan'), { cwd: PROJECT_ROOT, env: SPAWN_ENV });
      let out = '';
      p.stdout.on('data', d => { out += d.toString(); });
      p.stderr.on('data', d => { out += d.toString(); });
      p.on('exit', code => {
        this.scanning = false;
        resolve({ ok: code === 0, code, output: out.slice(-3000) });
      });
    });
  }

  stop() {
    if (this.proc) {
      this.proc.kill('SIGTERM');
      this.proc = null;
    }
    this.baseUrl = null;
  }
}

module.exports = { Sidecar };
