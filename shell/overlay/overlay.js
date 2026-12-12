/* 浮层交互：消息级+会话级搜索 / 键盘流 / 打开原对话 / 重扫。
   数据全部来自 sidecar HTTP API。 */
(() => {
  const BASE = new URLSearchParams(location.search).get('base') || '';
  const $ = id => document.getElementById(id);
  const q = $('q'), results = $('results'), statsEl = $('stats'),
        toastEl = $('toast'), btnOpen = $('btnOpen'), btnScan = $('btnScan');

  // rows: 混合列表。会话行 {kind:'convo', ...convo}；
  // 消息行 {kind:'msg', convo_id, seq, role, text, title, content_title,
  //        title_weak, updated_at, source}（消息级命中时默认展示）
  let rows = [], sel = 0, debounce = null, loading = false;
  let lastTerms = [];   // 高亮词表（含拼音展开，由 msg-search 回传）

  const esc = s => String(s == null ? '' : s)
    .replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));

  const fmtRel = ts => {
    if (!ts) return '';
    const diff = Date.now() / 1000 - ts;
    if (diff < 3600) return Math.max(1, Math.floor(diff / 60)) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    if (diff < 30 * 86400) return Math.floor(diff / 86400) + ' 天前';
    return new Date(ts * 1000).toLocaleDateString('zh-CN');
  };

  // "2026-10-19 14:20:00"（本地时间）→ 相对时间
  const fmtScan = s => {
    if (!s) return '未扫描';
    const t = new Date(s.replace(' ', 'T')).getTime();
    return Number.isFinite(t) ? fmtRel(t / 1000) : s;
  };

  function toast(msg, ms = 2200) {
    toastEl.textContent = msg;
    toastEl.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => toastEl.classList.remove('show'), ms);
  }

  /* ---------- 数据 ---------- */

  async function loadStats() {
    try {
      const s = await (await fetch(BASE + '/api/stats')).json();
      const follow = (s.by_status && s.by_status.followup) || 0;
      statsEl.textContent = s.total + ' 场'
        + (follow ? ' · 待跟进 ' + follow : '')
        + ' · 索引更新于 ' + fmtScan(s.last_scan);
      statsEl.title = '最近扫描：' + (s.last_scan || '未扫描');
    } catch {
      statsEl.textContent = '后端未连接';
    }
  }

  async function search(text) {
    if (!BASE) return renderEmpty('后端未就绪');
    if (!text.trim()) {
      rows = [];
      return renderEmpty('输入关键词开始搜索\n' +
        '命中具体消息 · 支持 file:类名 · type:排查 · tag:工单 · 拼音缩写');
    }
    loading = true;
    try {
      // 双路并行：消息级（命中具体消息）+ 会话级（卡片）。有消息命中优先展示
      const [md, cd] = await Promise.all([
        fetch(BASE + '/api/msg-search?q=' +
          encodeURIComponent(text) + '&limit=30').then(r => r.json())
          .catch(() => ({ items: [], terms: [], fallback: null })),
        fetch(BASE + '/api/search?q=' +
          encodeURIComponent(text) + '&limit=30').then(r => r.json()),
      ]);
      // 输入可能已变，丢弃过期结果
      if (text !== q.value.trim()) return;
      lastTerms = md.terms || [];
      const msgItems = (md.items || []).map(m =>
        Object.assign({ kind: 'msg' }, m));
      const convItems = (cd.items || []).map(c =>
        Object.assign({ kind: 'convo' }, c));
      rows = msgItems.length ? msgItems : convItems;
      sel = 0;
      // 兜底提示：AND 零命中被放宽为 OR 时占一下统计行
      if ((cd.fallback === 'or' || md.fallback === 'or') && rows.length) {
        statsEl.textContent = '全部关键词无命中，已放宽为任一命中';
      } else {
        loadStats();
      }
      renderRows();
    } catch {
      rows = [];
      renderEmpty('搜索失败：后端无响应');
    } finally {
      loading = false;
    }
  }

  // 展示标题口径：内容标题（从真实消息提炼）优先，WorkBuddy 原名降级
  function displayTitle(c) {
    const ct = c.content_title && c.content_title !== c.title ? c.content_title : '';
    return ct || c.title || '(无标题)';
  }

  /* 标题/片段内高亮当前查询词（与网页版一致的 <mark> 视觉，浮层用 span 承载） */
  function hl(text, terms) {
    const list = (terms && terms.length)
      ? terms
      : q.value.trim().split(/\s+/)
        .filter(t => t && !/^(file|type|tag|space):/i.test(t));
    if (!list.length) return esc(text);
    const re = new RegExp('(' + list.map(t =>
      t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')', 'gi');
    return esc(text).replace(re, '<span class="hl">$1</span>');
  }

  /* 微信式片段：以第一个命中词为中心开窗 */
  function snippetOf(text, terms, width) {
    width = width || 60;
    text = String(text == null ? '' : text);
    const spans = [];
    (terms || []).forEach(t => {
      if (!t) return;
      const low = text.toLowerCase(), lt = t.toLowerCase();
      let i = low.indexOf(lt);
      while (i >= 0) { spans.push([i, i + t.length]); i = low.indexOf(lt, i + t.length); }
    });
    if (!spans.length) return text.length > 150 ? esc(text.slice(0, 150)) + '…' : esc(text);
    spans.sort((a, b) => a[0] - b[0]);
    const merged = [];
    spans.forEach(sp => {
      if (merged.length && sp[0] <= merged[merged.length - 1][1]) {
        merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], sp[1]);
      } else merged.push([sp[0], sp[1]]);
    });
    let lo = Math.max(0, merged[0][0] - width), hi = Math.min(text.length, merged[0][1] + width);
    merged.forEach(sp => { if (sp[1] > hi) hi = Math.min(text.length, Math.max(hi, sp[1] + width)); });
    let out = '', pos = lo;
    merged.forEach(sp => {
      if (sp[1] <= lo || sp[0] >= hi) return;
      const s = Math.max(sp[0], lo), e = Math.min(sp[1], hi);
      out += esc(text.slice(pos, s)) + '<span class="hl">' + esc(text.slice(s, e)) + '</span>';
      pos = e;
    });
    out += esc(text.slice(pos, hi));
    return (lo > 0 ? '…' : '') + out + (hi < text.length ? '…' : '');
  }

  function renderRows() {
    if (!rows.length) {
      results.innerHTML = '<div class="empty">没有命中。换个关键词试试</div>';
      btnOpen.disabled = true;
      return;
    }
    btnOpen.disabled = false;
    const isMsg = rows[0].kind === 'msg';
    results.innerHTML = rows.map((r, i) => {
      if (r.kind === 'msg') {
        return '<button class="row row-msg' + (i === sel ? ' sel' : '') + '" data-i="' + i + '">'
          + '<div class="t">' + (r.role === 'user' ? '🧑' : '🤖') + ' '
          + hl(displayTitle(r), []) + '</div>'
          + '<div class="sn">' + snippetOf(r.text, lastTerms) + '</div>'
          + '<div class="m"><span class="src">' + esc(r.source) + '</span>'
          +   '<span>' + fmtRel(r.updated_at) + '</span></div></button>';
      }
      return '<button class="row' + (i === sel ? ' sel' : '') + '" data-i="' + i + '">'
        + '<div class="t">' + hl(displayTitle(r), []) + '</div>'
        + '<div class="m">'
        +   '<span class="src">' + esc(r.source) + '</span>'
        +   '<span>💬 ' + (r.msg_count || 0) + ' 轮</span>'
        +   '<span>' + fmtRel(r.updated_at) + '</span>'
        +   (r.starred ? '<span class="star-on" title="已星标">★</span>' : '')
        + '</div></button>';
    }).join('');
    [...results.querySelectorAll('.row')].forEach(el => {
      el.onclick = () => { sel = +el.dataset.i; renderRows(); openRow(rows[sel]); };
    });
  }

  function renderEmpty(text) {
    rows = [];
    btnOpen.disabled = true;
    results.innerHTML = '<div class="empty">' +
      esc(text).replace(/\n/g, '<br>') + '</div>';
  }

  /* ---------- 打开 ---------- */

  function openRow(r) {
    if (!r) return;
    if (r.kind === 'msg') {
      // 消息命中：开主界面并定位到该会话的这条消息（深链到不了消息级）
      window.chatShell.openMain(r.convo_id, q.value.trim(), r.seq);
      window.chatShell.hide();
      return;
    }
    if (r.source === 'workbuddy') {
      // WorkBuddy 深链：直接唤起原对话
      window.chatShell.openExternal(
        'workbuddy://chat/' + encodeURIComponent(r.session_id));
      window.chatShell.hide();
    } else {
      // 其余源在 Finder 暴露原文文件：开主界面并带上该会话
      window.chatShell.openMain(r.id, q.value.trim());
    }
  }

  /* ---------- 事件 ---------- */

  q.addEventListener('input', () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => search(q.value.trim()), 180);
  });

  q.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown' || (e.key === 'ArrowUp')) {
      e.preventDefault();
      if (!rows.length) return;
      sel = (sel + (e.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length;
      renderRows();
      const el = results.querySelector('.row.sel');
      if (el) el.scrollIntoView({ block: 'nearest' });
    } else if (e.key === 'Enter') {
      e.preventDefault();
      openRow(rows[sel]);
    } else if (e.key === 'Escape') {
      if (q.value) { q.value = ''; search(''); }
      else window.chatShell.hide();
    } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
      e.preventDefault();
      toggleStarRow();
    }
  });

  async function toggleStarRow() {
    const r = rows[sel];
    if (!r || r.kind !== 'convo') return;
    const starred = await window.chatShell.toggleStar(r.id);
    r.starred = starred;
    renderRows();
    toast(starred ? '已星标' : '已取消星标', 1200);
  }

  btnOpen.onclick = () => openRow(rows[sel]);
  // 带当前查询词开主界面：主界面直接进入同一搜索结果
  $('btnMain').onclick = () => window.chatShell.openMain(null, q.value.trim());
  $('btnClose').onclick = () => window.chatShell.hide();

  btnScan.onclick = async () => {
    btnScan.disabled = true;
    btnScan.textContent = '↻ 扫描中…';
    const r = await window.chatShell.rescan();
    btnScan.disabled = false;
    btnScan.textContent = '↻ 重扫';
    if (r && r.reason === 'busy') return toast('上次扫描还没结束');
    toast(r && r.ok ? '扫描完成，索引已更新' : '扫描失败，详见主界面控制台');
    loadStats();
    search(q.value.trim());
  };

  const ck = $('ckAutohide');
  const ckScan = $('ckAutoscan');
  window.chatShell.getState().then(s => {
    ck.checked = !!s.autohide;
    if (ckScan) ckScan.checked = !!s.autoScan;
  });
  ck.onchange = () => window.chatShell.setAutohide(ck.checked);
  if (ckScan) ckScan.onchange = () => window.chatShell.setAutoScan(ckScan.checked);

  // 每次被唤起：聚焦输入框 + 刷新统计 + 按当前查询词重放（自动扫描可能刚补了新对话）
  window.chatShell.onShown(() => {
    q.focus();
    q.select();
    loadStats();
    if (q.value.trim()) search(q.value.trim());
  });
  window.chatShell.onRescanDone(r => {
    loadStats();
    if (q.value.trim()) search(q.value.trim());
  });

  /* ---------- 启动 ---------- */
  const preset = new URLSearchParams(location.search).get('q');
  if (preset) q.value = preset;
  loadStats();
  if (preset) search(preset);
  else renderEmpty('输入关键词开始搜索\n' +
    '命中具体消息 · 支持 file:类名 · type:排查 · tag:工单');
})();
