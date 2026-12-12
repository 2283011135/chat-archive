// 浮层渲染进程桥：只暴露最小能力面（contextBridge + contextIsolation）
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('chatShell', {
  hide: () => ipcRenderer.send('overlay:hide'),
  openExternal: url => ipcRenderer.invoke('shell:openExternal', url),
  openMain: (id, query, msgSeq) =>
    ipcRenderer.invoke('shell:openMain', id, query, msgSeq),
  rescan: () => ipcRenderer.invoke('shell:rescan'),
  toggleStar: id => ipcRenderer.invoke('shell:toggleStar', id),
  getState: () => ipcRenderer.invoke('shell:getState'),
  setAutohide: v => ipcRenderer.invoke('shell:setAutohide', v),
  setAutoScan: v => ipcRenderer.invoke('shell:setAutoScan', v),
  onShown: cb => ipcRenderer.on('overlay:shown', () => cb()),
  onRescanDone: cb => ipcRenderer.on('sidecar:rescan-done', (_e, r) => cb(r)),
});
