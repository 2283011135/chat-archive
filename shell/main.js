// chat-archive Electron 壳：常驻浮层 + 托盘 + 主界面。
// 只做窗口与进程管理，检索/分类/卡片全部逻辑在 chat_archive（Python sidecar）。
const { app, BrowserWindow, Tray, Menu, globalShortcut, shell, screen,
         nativeImage, dialog, ipcMain } = require('electron');
const fs = require('fs');
const path = require('path');
const { State } = require('./state');
const { Sidecar } = require('./sidecar');

// 全局唤起快捷键。默认 ⌃⌥K：Control 开头的组合在 macOS 上基本留给
// 终端/Emacs，IDEA 等工具不会占用；与快捷键冲突时可环境变量覆盖。
//  Agent/用户在 macOS 常用开发工具默认绑定外的冷门组合
const SHORTCUT = process.env.CHAT_ARCHIVE_HOTKEY || 'Control+Alt+K';
const FALLBACK = 'Control+Shift+K';
const SHORTCUT_LABEL = '⌃⌥K';
const OVERLAY_SIZE = { w: 660, h: 480 };
const AUTO_SCAN_CHECK_MS = 5 * 60 * 1000; // 每 5 分钟检查一次索引新鲜度
// 主窗口 titleBarStyle=hiddenInset：macOS 保留左上角红绿灯（约占 78px），
// 网页 topbar 需让位；同时把顶部条变成窗口拖拽区（搜索框与按钮除外）。
// 声明必须 !important：页面自带 .topbar{padding:0 16px} 同优先级会盖掉注入样式
const SHELL_TOPBAR_CSS = `
  .topbar { padding-left: 84px !important; -webkit-app-region: drag; }
  .topbar .search-wrap, .topbar .top-actions, .topbar .top-actions * {
    -webkit-app-region: no-drag;
  }`;

let state = null;
let sidecar = null;
let mainWin = null;
let overlayWin = null;
let tray = null;
let quitting = false;

const ICON = path.join(__dirname, 'assets', 'icon.png');
const TRAY_ICON = path.join(__dirname, 'assets', 'trayIcon.png');
const OVERLAY_HTML = path.join(__dirname, 'overlay', 'overlay.html');

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWin) { mainWin.show(); mainWin.focus(); }
    showOverlay();
  });
  bootstrap();
}

function bootstrap() {
  app.whenReady().then(async () => {
    state = new State().load();
    buildTray();
    registerShortcuts();
    try {
      await sidecarStart();
    } catch (e) {
      // 最常见原因：项目目录被整体移动，.app 内嵌的仓库根失效
      dialog.showErrorBox('chat-archive 后端启动失败',
        e.message + '\n\n如果这是打包后的 ChatArchive.app，且 chat-archive '
        + '项目目录被移动过：\n'
        + '  1. 设环境变量 CHAT_ARCHIVE_ROOT 指向仓库根目录；或\n'
        + '  2. 回到 shell/ 目录重跑 tools/build_app.sh 重新打包。');
      app.quit();
      return;
    }
    // 深链定位：open=会话 / q=搜索词 / msg=消息序号（消息级搜索跳转）
    createMainWindow(process.env.CHAT_ARCHIVE_TEST_OPEN || null,
      process.env.CHAT_ARCHIVE_TEST_QUERY || null,
      process.env.CHAT_ARCHIVE_TEST_OPEN_MSG != null
        ? +process.env.CHAT_ARCHIVE_TEST_OPEN_MSG : null);
    createOverlay();
    if (state.get('showOverlayOnStart')) setTimeout(showOverlay, 500);
    registerIpc();
    applyLoginItem();
    maybeTestShot();
    startAutoScan();
  });

  app.on('before-quit', () => {
    quitting = true;
    globalShortcut.unregisterAll();
    if (sidecar) sidecar.stop();
  });
  // 托盘常驻：关完所有窗口也不退出
  app.on('window-all-closed', () => {});
  app.on('activate', () => {
    if (mainWin) { mainWin.show(); mainWin.focus(); }
  });
}

function sidecarStart() {
  sidecar = new Sidecar(state);
  return sidecar.start().then(url => {
    console.log('[shell] 后端就绪：' + url);
    return url;
  });
}

// ---------------------------------------------------------------- 自动增量扫描

function startAutoScan() {
  setInterval(maybeAutoScan, AUTO_SCAN_CHECK_MS).unref?.();
}

function maybeAutoScan() {
  if (!state.get('autoScan') || !sidecar || sidecar.scanning) return;
  fetch(sidecar.baseUrl + '/api/stats')
    .then(r => r.json())
    .then(s => {
      // 0 是合法阈值（总是过期），不能用 || 兜底（会把 0 吞成默认值）
      const raw = process.env.CHAT_ARCHIVE_AUTOSCAN_MINUTES
        ?? state.get('autoScanMinutes');
      const staleMin = (raw === '' || raw == null) ? 30 : Number(raw);
      const last = s.last_scan ? new Date(s.last_scan.replace(' ', 'T'))
        : new Date(0);
      const ageMin = (Date.now() - last.getTime()) / 60000;
      if (ageMin >= staleMin) {
        console.log(`[shell] 索引已 ${Math.floor(ageMin)} 分钟未更新，自动增量扫描`);
        doRescan();
      }
    })
    .catch(() => {}); // 后端偶尔抖动不影响主流程，下次唤起还会查
}

// ---------------------------------------------------------------- 主界面

function createMainWindow(openId, query, msgSeq) {
  mainWin = new BrowserWindow({
    width: 1280, height: 860, minWidth: 960, minHeight: 600,
    icon: ICON,
    backgroundColor: '#f2f4f7',
    titleBarStyle: 'hiddenInset',
    show: false,
    webPreferences: {
      // 与浮层共用同一 preload：网页里的 workbuddy:// 深链经
      // chatShell.openExternal 走 IPC，避免 Electron 直接导航未知协议
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
    },
  });
  mainWin.once('ready-to-show', () => mainWin.show());
  mainWin.on('close', e => {
    if (!quitting) { e.preventDefault(); mainWin.hide(); } // 关窗=隐藏，托盘还在
  });
  // 浮层跳转可带 open（会话）/ q（搜索词）/ msg（消息序号）三个参数
  const qs = new URLSearchParams();
  if (openId) qs.set('open', openId);
  if (query) qs.set('q', query);
  if (msgSeq != null) qs.set('msg', String(msgSeq));
  const suffix = qs.toString() ? '?' + qs.toString() : '';
  // 注入壳模式样式：让位左上角红绿灯 + topbar 可拖拽（浏览器模式不生效）
  // 必须等 dom-ready，loadURL 后立刻 insertCSS 会被随后的文档替换丢弃
  mainWin.webContents.on('dom-ready', () => {
    mainWin.webContents.insertCSS(SHELL_TOPBAR_CSS);
  });
  mainWin.loadURL(sidecar.baseUrl + '/' + suffix);
  return mainWin;
}

function revealMain(openId, query, msgSeq) {
  if (!mainWin) createMainWindow(openId, query, msgSeq);
  else {
    const qs = new URLSearchParams();
    if (openId) qs.set('open', openId);
    if (query) qs.set('q', query);
    if (msgSeq != null) qs.set('msg', String(msgSeq));
    const suffix = qs.toString() ? '?' + qs.toString() : '';
    const url = sidecar.baseUrl + '/' + suffix;
    if (mainWin.webContents && mainWin.webContents.getURL() !== url) {
      mainWin.loadURL(url);
    }
    mainWin.show();
    mainWin.focus();
  }
}

// ---------------------------------------------------------------- 浮层

function defaultOverlayBounds() {
  const area = screen.getDisplayNearestPoint(screen.getCursorScreenPoint())
    .workArea;
  return {
    x: area.x + area.width - OVERLAY_SIZE.w - 24,
    y: area.y + area.height - OVERLAY_SIZE.h - 24,
    width: OVERLAY_SIZE.w, height: OVERLAY_SIZE.h,
  };
}

function createOverlay() {
  const b = state.get('overlayBounds') || defaultOverlayBounds();
  overlayWin = new BrowserWindow({
    x: b.x, y: b.y, width: b.width, height: b.height,
    frame: false,
    transparent: true,
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    icon: ICON,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
    },
  });
  overlayWin.loadFile(OVERLAY_HTML, {
    query: {
      base: sidecar.baseUrl || '',
      q: process.env.CHAT_ARCHIVE_TEST_QUERY || '',
    },
  });
  overlayWin.on('blur', () => {
    // TEST_SHOT 模式不禁失焦隐藏，否则无头截图时浮层先被主窗口抢焦点
    if (state.get('autohide') && !process.env.CHAT_ARCHIVE_TEST_SHOT) {
      hideOverlay();
    }
  });
  overlayWin.on('closed', () => { overlayWin = null; });
  const persist = () => {
    if (overlayWin && !overlayWin.isDestroyed()) {
      state.set('overlayBounds', overlayWin.getBounds());
    }
  };
  overlayWin.on('moved', persist);
  return overlayWin;
}

function showOverlay() {
  if (!overlayWin) createOverlay();
  overlayWin.show();
  overlayWin.moveTop();
  overlayWin.focus();
  maybeAutoScan(); // 唤起即补扫（内部按新鲜度阈值判断，通常秒回）
  if (overlayWin.webContents) {
    overlayWin.webContents.send('overlay:shown');
  }
}

function hideOverlay() {
  if (overlayWin && !overlayWin.isDestroyed()) overlayWin.hide();
}

function toggleOverlay() {
  if (overlayWin && overlayWin.isVisible()) hideOverlay();
  else showOverlay();
}

// ---------------------------------------------------------------- 托盘

function buildTray() {
  const img = nativeImage.createFromPath(TRAY_ICON);
  tray = new Tray(img.isEmpty()
    ? nativeImage.createFromNamedImage('NSTouchBarSearchTemplate')
    : img);
  tray.setToolTip('chat-archive 对话归档');
  updateTrayMenu();
  tray.on('click', () => toggleOverlay());
}

function updateTrayMenu() {
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: `显示/隐藏浮层（${SHORTCUT_LABEL}）`, click: () => toggleOverlay() },
    { label: '打开主界面', click: () => revealMain(null) },
    { type: 'separator' },
    { label: '重新扫描', click: doRescan },
    {
      label: '失焦自动隐藏', type: 'checkbox',
      checked: state.get('autohide'),
      click: mi => state.set('autohide', mi.checked),
    },
    {
      label: '自动扫描新对话', type: 'checkbox',
      checked: state.get('autoScan'),
      click: mi => {
        state.set('autoScan', mi.checked);
        if (mi.checked) maybeAutoScan();
      },
    },
    {
      label: '开机启动', type: 'checkbox',
      checked: state.get('openAtLogin'),
      click: mi => { state.set('openAtLogin', mi.checked); applyLoginItem(); },
    },
    { type: 'separator' },
    { label: '退出', click: () => app.quit() },
  ]));
}

function applyLoginItem() {
  // 仅开启时写入登录项；未开启时调用在某些环境会直接抛权限错误
  if (state.get('openAtLogin')) {
    app.setLoginItemSettings({ openAtLogin: true });
  }
}

// ---------------------------------------------------------------- 重扫描

async function doRescan() {
  if (!sidecar || sidecar.scanning) return;
  if (tray) tray.setToolTip('chat-archive · 正在扫描…');
  const r = await sidecar.scan();
  if (tray) tray.setToolTip('chat-archive 对话归档');
  if (overlayWin && !overlayWin.isDestroyed()) {
    overlayWin.webContents.send('sidecar:rescan-done', {
      ok: r.ok, reason: r.reason || null,
    });
  }
  if (!r.ok && r.reason !== 'busy') {
    dialog.showErrorBox('扫描失败', r.output || ('退出码 ' + r.code));
  }
}

// ---------------------------------------------------------------- IPC

function registerIpc() {
  ipcMain.on('overlay:hide', () => hideOverlay());
  ipcMain.handle('shell:openExternal', (_e, url) => {
    if (!/^(https?:\/\/|mailto:|workbuddy:\/\/)/.test(url)) return false;
    return shell.openExternal(url);
  });
  ipcMain.handle('shell:openMain', (_e, id, query, msgSeq) =>
    revealMain(id, query, msgSeq));
  ipcMain.handle('shell:rescan', () => doRescan());
  ipcMain.handle('shell:getState', () => ({
    autohide: !!state.get('autohide'),
    autoScan: !!state.get('autoScan'),
    base: sidecar.baseUrl,
  }));
  ipcMain.handle('shell:setAutohide', (_e, v) => {
    state.set('autohide', !!v);
  });
  ipcMain.handle('shell:setAutoScan', (_e, v) => {
    state.set('autoScan', !!v);
    if (v) maybeAutoScan();
  });
  ipcMain.handle('shell:toggleStar', async (_e, id) => {
    // 浮层星标：查当前状态再翻转，避免渲染进程传错值
    const cur = await (await fetch(sidecar.baseUrl + '/api/convo/'
      + encodeURIComponent(id))).json();
    const starred = !cur.starred;
    await fetch(sidecar.baseUrl + '/api/convo/' + encodeURIComponent(id)
      + '/star', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ starred }),
      });
    return starred;
  });
}

// ---------------------------------------------------------------- 快捷键

function registerShortcuts() {
  const ok = globalShortcut.register(SHORTCUT, () => toggleOverlay());
  if (!ok) {
    console.warn(`[shell] ${SHORTCUT} 被系统或其他应用占用，回退 ${FALLBACK}`);
    globalShortcut.register(FALLBACK, () => toggleOverlay());
  }
  console.log(`[shell] 浮层快捷键：${ok ? SHORTCUT_LABEL : FALLBACK}`
    + '（可用 CHAT_ARCHIVE_HOTKEY 覆盖）');
}

// ---------------------------------------------------------------- 自测钩子
// CHAT_ARCHIVE_TEST_SHOT=<路径> 时，启动 4 秒后截取浮层与主窗口并退出，
// 供无头回归验证（截图带 -overlay/-main 后缀）。

function maybeTestShot() {
  const out = process.env.CHAT_ARCHIVE_TEST_SHOT;
  if (!out) return;
  setTimeout(async () => {
    try {
      if (overlayWin && overlayWin.isVisible()) {
        fs.writeFileSync(out.replace(/\.png$/, '-overlay.png'),
          (await overlayWin.capturePage()).toPNG());
      }
      if (mainWin) {
        fs.writeFileSync(out.replace(/\.png$/, '-main.png'),
          (await mainWin.capturePage()).toPNG());
      }
    } catch (e) {
      console.error('[shell] 截图失败：' + e.message);
    }
    // 走 quit 而非 exit：before-quit 里才会回收 sidecar，否则泄漏孤儿进程
    app.quit();
    setTimeout(() => app.exit(0), 2000); // 兜底：quit 卡住时强制退
  }, 4500);
}
