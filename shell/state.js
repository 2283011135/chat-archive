// 极简 JSON 状态持久化：窗口位置、开关项（存 userData，升级不丢）
const fs = require('fs');
const path = require('path');
const { app } = require('electron');

const FILE = () => path.join(app.getPath('userData'), 'shell-state.json');

const DEFAULTS = {
  overlayBounds: null, // 浮层位置 {x,y,width,height}，null=默认右下角
  autohide: true, // 失焦自动隐藏（Spotlight 式）
  showOverlayOnStart: true, // 启动即显示浮层
  openAtLogin: false, // 开机启动
  autoScan: true, // 自动增量扫描（索引过期时唤起浮层/定时补扫）
  autoScanMinutes: 30, // 索引过期阈值（分钟）
  pythonPath: null, // 探测可用的解释器路径，解析成功后会写回
};

class State {
  constructor() {
    this.data = { ...DEFAULTS };
  }
  load() {
    try {
      this.data = { ...DEFAULTS, ...JSON.parse(fs.readFileSync(FILE(), 'utf8')) };
    } catch { /* 首次运行或文件损坏，用默认值 */ }
    return this;
  }
  save() {
    try {
      fs.mkdirSync(path.dirname(FILE()), { recursive: true });
      fs.writeFileSync(FILE(), JSON.stringify(this.data, null, 2));
    } catch (e) {
      // 沙箱环境可能拒写 userData；不影响本次运行，但要留痕
      console.warn('[state] 持久化失败：' + e.message);
    }
  }
  get(k) {
    return this.data[k];
  }
  set(k, v) {
    this.data[k] = v;
    this.save();
  }
}

module.exports = { State };
