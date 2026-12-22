/* 版权 IP 数据飞轮 · 前端（微信风格，接真实接口） */

let TASKS = [];
let CUR = '';                 // 当前任务名
let CUR_TASK = null;          // 当前任务详情
let CUR_MODE = '';            // 当前任务类型（任务刚建好时 /api/tasks 还没刷新，先记在这里）
let VIEW = 'home';            // home | upload | task | settings
let RAIL = 'tasks';           // new | tasks | settings
let RTAB = 'progress';        // progress | review | export
let UPLOAD_MODE = 'multi';    // verify | multi
let SRC = null;               // 选中的文件信息
let FILE_PICKED = false;
let RV = { groups: [], total: 0, fixed: 0, mode: 'verify', token: '',
           finalized: false, scope: 'all', loaded: false,
           labels: null, kinds: ['正确', '错例', '无法判定'], fOpen: false };
let RV_LOADING = false;
let POLL = null, LIST_POLL = null, SAVE_T = null;

const $ = id => document.getElementById(id);

/* ---------- 图片框宽 / 高（所有标注页共用，两个值各自独立，记在本地） ---------- */
const TW_MIN = 90, TW_MAX = 1000, TH_MIN = 70, TH_MAX = 1000, T_STEP = 20;
let THUMB_W = 196, THUMB_H = 138;
function clampNum(v, a, b) {
  v = parseInt(v, 10);
  if (isNaN(v)) return null;
  return Math.max(a, Math.min(b, v));
}
try {
  const _w = parseInt(localStorage.getItem('sp_thumb_w') || '', 10);
  const _h = parseInt(localStorage.getItem('sp_thumb_h') || '', 10);
  const _old = parseInt(localStorage.getItem('sp_thumb') || '', 10);   // 旧版只有一个等比值
  if (_w) THUMB_W = clampNum(_w, TW_MIN, TW_MAX);
  else if (_old) THUMB_W = clampNum(_old, TW_MIN, TW_MAX);
  if (_h) THUMB_H = clampNum(_h, TH_MIN, TH_MAX);
  else if (_old) THUMB_H = clampNum(Math.round(_old * .7), TH_MIN, TH_MAX);
} catch (e) {}
function thumbSave() {
  try {
    localStorage.setItem('sp_thumb_w', THUMB_W);
    localStorage.setItem('sp_thumb_h', THUMB_H);
  } catch (e) {}
}
function thumbApply() {
  const rs = document.documentElement.style;
  rs.setProperty('--thumbw', THUMB_W + 'px');
  rs.setProperty('--thumbh', THUMB_H + 'px');
  const w = $('thumbW'), h = $('thumbH');
  if (w && document.activeElement !== w) w.value = THUMB_W;
  if (h && document.activeElement !== h) h.value = THUMB_H;
}
function thumbStep(axis, d) {
  if (axis === 'w') THUMB_W = clampNum(THUMB_W + d, TW_MIN, TW_MAX) || THUMB_W;
  else THUMB_H = clampNum(THUMB_H + d, TH_MIN, TH_MAX) || THUMB_H;
  thumbSave();
  thumbApply();
}
function thumbSet(axis, v) {
  const n = axis === 'w' ? clampNum(v, TW_MIN, TW_MAX) : clampNum(v, TH_MIN, TH_MAX);
  if (!n) { thumbApply(); return; }          // 输入非法时把框内数字还原
  if (axis === 'w') THUMB_W = n; else THUMB_H = n;
  thumbSave();
  thumbApply();
}
function thumbReset() {
  THUMB_W = 196; THUMB_H = 138;
  thumbSave();
  thumbApply();
}
function thumbCtl() {
  return '<span class="thumbctl" title="图片框的宽和高可以分别调整，也可以直接输入数值">'
    + '<em>宽</em><button onclick="thumbStep(\'w\',-' + T_STEP + ')">−</button>'
    + '<input id="thumbW" type="number" min="' + TW_MIN + '" max="' + TW_MAX + '" step="10"'
    + ' value="' + THUMB_W + '" onchange="thumbSet(\'w\',this.value)" autocomplete="off">'
    + '<button onclick="thumbStep(\'w\',' + T_STEP + ')">+</button>'
    + '<i></i>'
    + '<em>高</em><button onclick="thumbStep(\'h\',-' + T_STEP + ')">−</button>'
    + '<input id="thumbH" type="number" min="' + TH_MIN + '" max="' + TH_MAX + '" step="10"'
    + ' value="' + THUMB_H + '" onchange="thumbSet(\'h\',this.value)" autocomplete="off">'
    + '<button onclick="thumbStep(\'h\',' + T_STEP + ')">+</button>'
    + '<button class="rst" onclick="thumbReset()" title="恢复默认 196 × 138">↺</button>'
    + '</span>';
}
const esc = s => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const ic = (n, cls) => '<svg class="ic ' + (cls || '') + '"><use href="#i-' + n + '"/></svg>';

const MODE_CN = { verify: '角色IP核验', multi: '多角色标注', frame: '视频截帧',
  acc: '人工评测', crawl: '图片搜索下载' };
const MODE_ICON = { verify: 'shield', multi: 'tags', frame: 'film', acc: 'target', crawl: 'search' };
const MODE_AV_CLS = { verify: 'verify', multi: 'multi', frame: 'frame', acc: 'acc', crawl: 'crawl' };
const MODE_BADGE_CLS = { verify: 'g', multi: 'p', frame: 'f', acc: 'o', crawl: 'c' };
const MODE_AI = { verify: 1, multi: 1, frame: 0, acc: 0, crawl: 0 };
function aiTag(mode) { return MODE_AI[mode] ? '<i class="ai">AI</i>' : ''; }
const ST_CN = {
  queued: '排队中', preparing: '准备中', ready: '待标注', running: '进行中', done: '已完成',
  error: '失败', cancelled: '已取消', interrupted: '已中断'
};
const STAGE_CN = {
  idle: '等待开始', queued: '排队中', preparing: '准备中', ready: '待标注',
  parsing: '解析表格', annotating: '识别中', searching: '搜图中', downloading: '下载中',
  exporting: '导出结果', done: '已完成', error: '出错', cancelled: '已取消'
};
const ST_CLS = { running: 'run', queued: 'wait', preparing: 'wait', ready: 'wait', done: 'done',
                 error: 'err', interrupted: 'int', cancelled: 'wait' };
const ST_BADGE = { running: 'g', queued: '', preparing: 'o', ready: 'o', done: 'g',
                   error: 'r', interrupted: 'a', cancelled: '' };

const UP_INFO = {
  verify: {
    cn: '角色 IP 核验', go: '开始核验',
    intro: '只判断「图里角色是不是初始标签说的那个」，不新增角色，用来评估召回质量。',
    steps: [
      ['读取表格', '确认图片 URL 列和初始标签列，识别数据行与标签种类'],
      ['逐图比对', '模型看图，与初始标签里的 IP / 角色比对，一次一张图'],
      ['输出判定', '原表后追加「AI 判定 / 判定理由 / 置信度」，结果为 正确 / 错例 / 存疑'],
      ['纠错与导出', '人工改判定后写入「最终结果」，结果表随时可下载']
    ]
  },
  multi: {
    cn: '多角色标注', go: '开始标注',
    intro: '只做增量打标：列出图里全部可收录角色，不判断初始标签对不对。',
    steps: [
      ['读取表格', '确认图片 URL 列和初始标签列；初始标签只提供 IP 与统一命名'],
      ['逐图识别', '模型列出全部角色，只收有 ≥2 项专属特征的，一张图最多 10 个'],
      ['增量打标', '原表后追加「识别角色 / 角色详情 / 备注」，疑似跨 IP 的名字后加 *'],
      ['纠错与导出', '删 / 恢复 / 改名 / 补录后写入「最终结果列」，结果表随时可下载']
    ]
  },
  acc: {
    cn: '人工评测', go: '开始评测',
    intro: '按规则号从表里抽样，人工逐张判对错，直接算出每个标签的准确率。',
    steps: [
      ['粘贴规则清单', '每行「规则号 + Tab + 标签名称」，最多 10 组'],
      ['后台抽样', '按规则匹配数据行，每组随机抽 100~600 张，探不通的图自动补抽'],
      ['逐张判定', '网格铺图，点图看大图；按 1 判正确、2 判错误，标完自动跳下一张'],
      ['出准确率', '准确率 = 正确数 ÷ 已标数；汇总直接显示，明细和泛化包按需下载']
    ]
  },
  frame: {
    cn: '视频截帧', go: '开始截帧',
    intro: '按标签批量截视频帧：每行一个链接，相同标签的图片自动存进同一个文件夹。',
    steps: [
      ['填写清单', '每行「标签名称 + Tab + 视频链接」，相同标签自动归组，最多 50 行'],
      ['逐链接截帧', 'ffmpeg 按间隔截帧，并发固定 1，一个链接跑完再跑下一个'],
      ['按标签存图', '每组一个以标签名称命名的文件夹，同组多个链接用 v1_ / v2_ 前缀'],
      ['纠错与导出', '按标签看图、勾选批量删，导出为文件夹 + 产出清单表']
    ]
  },
  crawl: {
    cn: '图片搜索下载', go: '开始搜索下载',
    intro: '输入角色名，从百度 / 必应批量搜图并下载，每个角色一个文件夹。',
    steps: [
      ['填写角色清单', '每行「角色名 | 作品名 | 原名」，最多 50 个角色'],
      ['确认关键词', '自动生成中文词 / 原名词与配额，关键词、引擎、配额都能改'],
      ['搜图下载', '按配额逐个关键词搜图，下载后统一转 JPG，按 URL 去重'],
      ['挑图与导出', '按角色看图、勾选删除，结果就在各自的角色文件夹里']
    ]
  }
};

/* ---------------- 请求 / 提示 ---------------- */
async function api(path, opt = {}) {
  const h = Object.assign({}, opt.headers || {});
  // 任务名含中文和空格，HTTP 头只能放 ASCII，必须编码
  if (CUR) h['X-Task-Id'] = encodeURIComponent(CUR);
  const r = await fetch(path, Object.assign({}, opt, { headers: h }));
  try { return await r.json(); } catch (e) { return { ok: false, msg: '返回不是 JSON' }; }
}
const jpost = (path, body) => api(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {})
});

function toast(msg, isErr) {
  const el = $('toast');
  el.textContent = msg;
  el.className = 'toast on' + (isErr ? ' err' : '');
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = 'toast'; }, 2400);
}
let DLG_CB = null;
function dlg(title, body, cb) {
  $('dlgT').textContent = title;
  $('dlgB').textContent = body;
  DLG_CB = cb || null;
  $('mask').classList.add('on');
}
function closeDlg() { $('mask').classList.remove('on'); DLG_CB = null; }
function okDlg() { const f = DLG_CB; closeDlg(); if (f) f(); }

/* ---------------- 左侧栏 / 中间列表 ---------------- */
function setRail(r) {
  if (r === 'settings') { openSettings(); return; }
  if (r === 'new') { goHome(); return; }
  if (!CUR) {
    const pick = TASKS[0];
    if (pick) { openTask(pick.id); return; }
    goHome();
    return;
  }
  // 从设置 / 欢迎页切回任务时保留原来选中的 tab，不重置成进度
  show('task');
}
function fmtTime(s) {
  s = s || '';
  return s.length >= 16 ? s.slice(5, 16) : s;
}
function itemHtml(t) {
  const st = t.status || 'queued';
  const on = (VIEW === 'task' && t.id === CUR) ? ' on' : '';
  const sub = st === 'running'
    ? (STAGE_CN[t.stage] || t.stage || '') + (t.total ? ' ' + t.done + '/' + t.total : '')
    : (st === 'queued' ? '排队中'
      : (t.total ? t.done + '/' + t.total
          + (t.mode === 'frame' ? ' 链接' : (t.mode === 'acc' || t.mode === 'crawl') ? ' 张' : ' 行')
        : (ST_CN[st] || st)));
  return '<div class="item' + on + '" data-id="' + esc(t.id) + '" onclick="openTask(this.dataset.id)">'
    + '<div class="av ' + (MODE_AV_CLS[t.mode] || 'verify') + '">'
    + ic(MODE_ICON[t.mode] || 'shield')
    + (MODE_AI[t.mode] ? '<i class="ai av-ai">AI</i>' : '') + '</div>'
    + '<div class="it-main"><div class="it-name">' + esc(t.name) + '</div>'
    + '<div class="it-sub"><span class="s ' + (ST_CLS[st] || 'wait') + '"></span>' + esc(sub) + '</div></div>'
    + '<div class="it-right"><span class="it-time">' + esc(fmtTime(t.created_at)) + '</span>'
    + (st === 'running' ? '<span class="s run"></span>' : '') + '</div></div>';
}
function renderPane() {
  $('win').classList.toggle('no-pane', RAIL === 'settings');
  // 新建任务时左栏只有五个入口，搜索框没有可搜的东西，直接收起来
  const head = document.querySelector('.pane-head');
  if (head) head.style.display = (RAIL === 'new') ? 'none' : '';
  const sc = $('paneBody');
  if (sc) sc.style.paddingTop = (RAIL === 'new') ? '12px' : '';
  const dot = $('railDot');
  if (dot) dot.style.display = TASKS.some(t => t.status === 'running' || t.status === 'queued') ? '' : 'none';
  if (RAIL === 'settings') {
    $('paneBody').innerHTML = '';
    $('footTxt').textContent = '配置保存在本机';
    return;
  }
  const q = ($('q').value || '').trim().toLowerCase();
  let h = '';
  if (RAIL === 'new') {
    h += '<div class="sec">选择任务类型</div>';
    h += '<div class="newentry" onclick="newTask(\'verify\')"><div class="av verify">' + ic('shield')
      + '</div><div><div class="tt">角色 IP 核验' + aiTag('verify') + '</div><div class="dd">判断角色与标签是否一致</div></div></div>';
    h += '<div class="newentry" onclick="newTask(\'multi\')"><div class="av multi">' + ic('tags')
      + '</div><div><div class="tt">多角色标注' + aiTag('multi') + '</div><div class="dd">列出图中全部可收录角色</div></div></div>';
    h += '<div class="newentry" onclick="newTask(\'frame\')"><div class="av frame">' + ic('film')
      + '</div><div><div class="tt">视频截帧</div><div class="dd">按标签批量截取视频帧</div></div></div>';
    h += '<div class="newentry" onclick="newTask(\'acc\')"><div class="av acc">' + ic('target')
      + '</div><div><div class="tt">人工评测</div><div class="dd">抽样人工判对错，算准确率</div></div></div>';
    h += '<div class="newentry" onclick="newTask(\'crawl\')"><div class="av crawl">' + ic('search')
      + '</div><div><div class="tt">图片搜索下载</div><div class="dd">按角色名搜图下载</div></div></div>';
    $('footTxt').textContent = '任务自动排队执行';
  } else {
    const list = TASKS.filter(t => !q || (t.name || '').toLowerCase().includes(q)
      || (t.mode_cn || '').toLowerCase().includes(q));
    const run = list.filter(t => t.status === 'running' || t.status === 'queued' || t.status === 'ready' || t.status === 'preparing');
    const old = list.filter(t => t.status !== 'running' && t.status !== 'queued' && t.status !== 'ready' && t.status !== 'preparing');
    h += '<div class="sec">进行中 / 待标注 <b>' + run.length + '</b></div>';
    h += run.length ? run.map(itemHtml).join('') : '<div class="tiny" style="padding:6px 9px">暂无</div>';
    h += '<div class="sec">历史任务 <b>' + old.length + '</b></div>';
    h += old.length ? old.map(itemHtml).join('') : '<div class="tiny" style="padding:6px 9px">没有匹配的任务</div>';
    $('footTxt').textContent = '模型已连接 · ' + run.length + ' 个任务进行中';
  }
  $('paneBody').innerHTML = h;
}
async function loadTasks() {
  const d = await api('/api/tasks');
  if (!d.ok) return;
  TASKS = d.tasks || [];
  renderPane();
}

/* ---------------- 页面框架 ---------------- */
const TAB_PANE = { progress: 'paneP', review: 'paneR', export: 'paneE' };
function show(page, tab) {
  VIEW = page;
  if (tab) RTAB = tab;
  if (page === 'settings') RAIL = 'settings';
  else if (page === 'home' || page === 'upload') RAIL = 'new';
  else RAIL = 'tasks';
  document.querySelectorAll('.rb').forEach(b =>
    b.classList.toggle('on', b.dataset.rail === RAIL));
  renderPane();
  const c = $('content');
  if (page === 'home') c.innerHTML = homeHtml();
  else if (page === 'upload') c.innerHTML = uploadHtml();
  else if (page === 'settings') c.innerHTML = settingsHtml();
  else c.innerHTML = taskHtml();
  c.scrollTop = 0;
  c.classList.toggle('acc-on', page === 'task' && isAcc());
  if (page === 'upload') {
    bindDrop(); injectNameBox();
    // 新建页渲染完才能读到文本框，这里补一次识别
    if (UPLOAD_MODE === 'crawl') crawlRoleInput();
  }
  if (page === 'task') {
    renderHead();
    refreshTab();
    startPoll();
  }
}
function refreshTab() {
  document.querySelectorAll('.tab').forEach(b =>
    b.classList.toggle('on', b.dataset.tab === RTAB));
  document.querySelectorAll('.tabpane').forEach(p =>
    p.classList.toggle('on', p.id === TAB_PANE[RTAB]));
  if (isCrawl()) {
    if (RTAB === 'progress') renderCrawlProgress();
    else if (RTAB === 'review') {
      if (CW.loaded && CW.taskId === CUR) renderCrawlWall(); else loadCrawlWall();
    } else renderCrawlResult();
    return;
  }
  if (isAcc()) {
    if (RTAB === 'progress') renderProgress();
    else if (RTAB === 'review') { if (AD.loaded) renderAccReview(); else loadAccState(); }
    else renderAccResult();
    return;
  }
  if (isFrame()) {
    if (RTAB === 'progress') renderProgress();
    else if (RTAB === 'review') {
      if (FW.loaded && FW.taskId === CUR) renderFrameWall(); else loadFrameWall();
    } else renderFrameExport();
    return;
  }
  if (RTAB === 'progress') renderProgress();
  else if (RTAB === 'review') {
    // 从设置页切回来时页面是重建的，RV.loaded 还是 true，
    // 直接重画已读到的纠错数据，否则这一页会是空白。
    if (RV.loaded) renderReview();
    else loadReview();
  } else renderExport();
}
function setTab(t) { RTAB = t; refreshTab(); $('content').scrollTop = 0; }

/* ---------------- 欢迎页 ---------------- */
function homeHtml() {
  return '<div class="wrap"><div class="hero">'
    + '<div class="logo">' + ic('wheel') + '</div>'
    + '<h1>版权 IP 数据飞轮</h1>'

    + '<div class="pick five">'
    + '<div class="pcard v" onclick="newTask(\'verify\')"><div class="picon">' + ic('shield') + '</div>'
    + '<b>角色 IP 核验' + aiTag('verify') + '</b><p>白样本标注工具，AI判断图片中角色与初始标签所指角色是否一致，看重“错例的准确率”，用来获取易误杀白样本</p>'
    + '<div class="go">新建核验任务 ›</div></div>'
    + '<div class="pcard m" onclick="newTask(\'multi\')"><div class="picon">' + ic('tags') + '</div>'
    + '<b>多角色标注' + aiTag('multi') + '</b><p>黑样本标注工具，AI标注单张图片中的多个版权角色，用来获取多标签的黑样本</p>'
    + '<div class="go">新建标注任务 ›</div></div>'
    + '<div class="pcard f" onclick="newTask(\'frame\')"><div class="picon">' + ic('film') + '</div>'
    + '<b>视频截帧</b><p>黑样本获取工具，用ffmpeg对视频链接进行定时截帧，用来获取原始作品里的真实黑样本</p>'
    + '<div class="go">新建截帧任务 ›</div></div>'
    + '<div class="pcard o" onclick="newTask(\'acc\')"><div class="picon">' + ic('target') + '</div>'
    + '<b>人工评测</b><p>标注辅助工具，帮助完成评测过程中的数据分类、抽样、过程记录、结果计算等工作</p>'
    + '<div class="go">新建评测任务 ›</div></div>'
    + '<div class="pcard c" onclick="newTask(\'crawl\')"><div class="picon">' + ic('search') + '</div>'
    + '<b>图片搜索下载</b><p>黑样本获取工具，搜索引擎关键词爬取，用来获取百度/bing中的真实样本</p>'
    + '<div class="go">新建搜索任务 ›</div></div></div></div>'
    + '<div class="recent"><div class="h3">' + ic('clock') + '最近任务</div><div class="card">'
    + (TASKS.length ? TASKS.slice(0, 4).map(t =>
        '<div class="rrow" data-id="' + esc(t.id) + '" onclick="openTask(this.dataset.id)">'
        + '<span class="badge ' + (MODE_BADGE_CLS[t.mode] || 'g') + '">'
        + (t.mode === 'frame' ? '截帧' : t.mode === 'multi' ? '标注'
           : t.mode === 'acc' ? '评测' : t.mode === 'crawl' ? '搜图' : '核验')
        + '</span>'
        + '<span class="nm">' + esc(t.name) + '</span>'
        + '<span class="badge ' + (ST_BADGE[t.status] || '') + '">' + esc(ST_CN[t.status] || t.status) + '</span>'
        + '<span class="tm">' + esc(fmtTime(t.created_at)) + '</span></div>').join('')
      : '<div class="rrow"><span class="nm">还没有任务，点上面的卡片开始</span></div>')
    + '</div></div></div>';
}
function goHome() {
  CUR = ''; CUR_TASK = null; CUR_MODE = ''; SRC = null;
  stopPoll();
  show('home');
  loadTasks();
}

/* ---------------- 新建 / 上传 ---------------- */
function newTask(mode) {
  UPLOAD_MODE = mode;
  TASK_NAME = '';
  SRC = null; FILE_PICKED = false;
  CUR = ''; CUR_TASK = null;
  if (mode === 'crawl') {
    CKW.sig = ''; CKW.roles = [];
    CW.taskId = ''; CW.state = null; CW.loaded = false; CW.groups = []; CW.sel.clear();
  }
  if (mode === 'frame') {
    FRAME_TEXT = ''; FTABLE = null;
    api('/api/config').then(c => {
      FRAME_INTERVAL = c.frame_interval || 10;
      const el = $('fInterval'); if (el) el.value = FRAME_INTERVAL;
    });
  }
  stopPoll();
  show('upload');
  loadTasks();
  if (mode === 'frame') renderFrameState();
}
function flowChips(inf) {
  return inf.steps.map((s, i) =>
    '<span class="fchip"><i>' + (i + 1) + '</i>' + s[0] + '</span>').join('<span class="fcsep">›</span>');
}
function uploadHtml() {
  if (UPLOAD_MODE === 'crawl') return crawlUploadHtml();
  if (UPLOAD_MODE === 'frame') return frameUploadHtml();
  if (UPLOAD_MODE === 'acc') return accUploadHtml();
  const inf = UP_INFO[UPLOAD_MODE] || UP_INFO.multi;
  const v = UPLOAD_MODE === 'verify';
  const flow = flowChips(inf);
  return '<div class="wrap upload-page" data-mode="' + UPLOAD_MODE + '">'
    + '<div class="phead"><div class="ptitle"><div class="pico">'
    + ic(v ? 'shield' : 'tags') + '</div><div><h1>' + inf.cn + '</h1>'
    + '<span class="sub">' + inf.intro + '</span></div></div>'
    + '<div class="right"><button class="btn" onclick="goHome()">'
    + ic('back') + '返回</button></div></div>'
    + '<div class="card pad flowbox"><div class="h3">' + ic('chart')
    + '运行流程</div>'
    + '<div class="flowline chips">' + flow + '</div>'
    + '</div>'
    + '<div class="steps"><span>新建任务</span><span>›</span>'
    + '<b>' + inf.cn + '</b><span>›</span><span>选择表格</span></div>'
    + '<div class="drop" id="drop"><div class="di">' + ic('upload') + '</div>'
    + '<b>点击选择表格，或把文件拖到这里</b>'
    + '<span>支持 .xlsx / .xlsm / .xls / .csv / .txt</span></div>'
    + '<div id="finfo">' + (SRC ? finfoHtml() : '') + '</div>'
    + '<div class="actbar"><button class="btn pri" id="btnGo"'
    + (SRC ? '' : ' disabled') + ' onclick="startTask()">'
    + ic('play') + inf.go + '</button>'
    + '<span class="tiny" id="goHint">'
    + (SRC ? '确认无误后开始，任务会排队执行' : '先选一个表格') + '</span></div></div>';
}
function bindDrop() {
  const d = $('drop');
  if (!d) return;
  d.onclick = pickFile;
  d.ondragover = e => { e.preventDefault(); d.classList.add('over'); };
  d.ondragleave = () => d.classList.remove('over');
  d.ondrop = e => {
    e.preventDefault(); d.classList.remove('over');
    const f = e.dataTransfer.files && e.dataTransfer.files[0];
    if (f) uploadFile(f);
  };
}
async function pickFile() {
  let r = null;
  try { r = await jpost('/api/pick', {}); } catch (e) { r = null; }
  if (r && r.ok && r.path) { inspect(r.path); return; }
  const inp = $('fileIn');
  inp.value = '';
  inp.click();
}
async function uploadFile(file) {
  const fd = new FormData();
  fd.append('file', file);
  toast('正在上传…');
  const r = await api('/api/upload', { method: 'POST', body: fd });
  if (!r.ok) { toast(r.msg || '上传失败', true); return; }
  inspect(r.path);
}
async function inspect(path) {
  const r = await jpost('/api/inspect', { path: path });
  if (!r.ok) { toast(r.msg || '读不了这个表格', true); return; }
  SRC = r;
  FILE_PICKED = true;
  $('finfo').innerHTML = finfoHtml();
  $('drop').classList.add('over');
  $('btnGo').disabled = false;
  $('goHint').textContent = '确认无误后开始，任务会排队执行';
}
function finfoHtml() {
  if (UPLOAD_MODE === 'acc') return accFinfoHtml();
  const r = SRC || {};
  const labels = (r.labels || []).slice(0, 20);
  return '<div class="card pad finfo"><div class="h3">' + ic('file') + esc(r.name || '') + '</div>'
    + '<div class="frow">'
    + '<span>格式 <b>' + esc(r.fmt || '') + '</b></span>'
    + '<span>数据行 <b>' + (r.total || 0) + '</b></span>'
    + '<span>URL 列 <b>' + esc(r.url_col || '') + '</b></span>'
    + '<span>标签列 <b>' + esc(r.label_col || '') + '</b></span>'
    + '<span>标签种类 <b>' + (r.labels || []).length + '</b></span>'
    + (r.no_url ? '<span>缺 URL <b>' + r.no_url + '</b> 行</span>' : '')
    + (r.no_label ? '<span>缺标签 <b>' + r.no_label + '</b> 行</span>' : '')
    + '</div><div class="taglist">' + labels.map(x =>
      '<span class="tag">' + esc(x.label) + '<i>' + x.n + '</i></span>').join('') + '</div>'
    + '<div class="tiny" style="margin-top:10px">仅显示前 ' + labels.length + ' 个标签</div></div>';
}
async function startTask() {
  if (UPLOAD_MODE === 'frame') return startFrameTask();
  if (!SRC || !SRC.path) { toast('先选一个表格', true); return; }
  $('btnGo').disabled = true;
  $('goHint').textContent = '正在建任务…';
  if (UPLOAD_MODE === 'acc') {
    const pairs = accPairs();
    if (!pairs.length) {
      toast('规则清单是空的，每行要填「规则号 Tab 标签名称」', true);
      $('btnGo').disabled = false; return;
    }
    if (pairs.length > 10) {
      toast('最多 10 组规则，请先删减', true);
      $('btnGo').disabled = false; return;
    }
    const r0 = await jpost('/api/start', {
      mode: 'acc', path: SRC.path, name: (TASK_NAME || '').trim(),
      pairs: pairs, target: parseInt(($('accTarget') || {}).value || '100', 10) || 100,
      ks_first: !!($('accKsFirst') || {}).checked
    });
    if (!r0.ok) {
      toast(r0.msg || '建任务失败', true);
      $('btnGo').disabled = false;
      $('goHint').textContent = '';
      return;
    }
    toast('任务已创建：' + r0.id + '，后台抽样中');
    SRC = null; FILE_PICKED = false; TASK_NAME = '';
    await loadTasks();
    openTask(r0.id);
    return;
  }
  const r = await jpost('/api/start', {
    mode: UPLOAD_MODE, path: SRC.path, name: (TASK_NAME || '').trim()
  });
  if (!r.ok) {
    toast(r.msg || '建任务失败', true);
    $('btnGo').disabled = false;
    $('goHint').textContent = '';
    return;
  }
  toast('任务已创建：' + r.id);
  SRC = null; FILE_PICKED = false;
  await loadTasks();
  openTask(r.id);
}

/* ---------------- 设置 ---------------- */
function settingsHtml() {
  const row = (label, ctl, sub) => '<div class="setrow"><label>' + label + '</label><div class="ctl">'
    + ctl + (sub ? '<div class="sub">' + sub + '</div>' : '') + '</div></div>';
  const ch = ' onchange="autoSave()"';
  return '<div class="wrap">'
    + '<div class="phead"><h1>设置</h1>'
    + '<span class="sub">模型接口、运行参数与结果目录 · 改完自动保存</span></div>'
    + '<div class="card pad setgroup"><div class="h3">' + ic('chat') + '模型接口</div>'
    + row('接口地址', '<input class="field" autocomplete="off" id="sUrl" placeholder="https://.../v1/chat/completions"' + ch + '>')
    + row('模型名', '<input class="field" autocomplete="off" id="sModel" placeholder="gpt-4.1"' + ch + '>')
    + row('API Key', '<input class="field" type="password" id="sKey" placeholder="sk-..."' + ch + '>',
          '只保存在内存里，关掉程序就没了，每次启动重新填；不会写到磁盘上。')
    + '</div>'
    + '<div class="card pad setgroup"><div class="h3">' + ic('sliders') + '运行参数</div>'
    + row('线程数', '<input class="field" autocomplete="off" type="number" id="sThreads" min="1" max="32" style="max-width:160px"' + ch + '>',
          '默认 4。一张图八成时间在等模型回话，调到 8~16 通常快 2~4 倍；出现限流就调小。')
    + row('图片长边上限', '<input class="field" autocomplete="off" type="number" id="sEdge" min="0" max="8192" step="128" style="max-width:160px"' + ch + '>',
          '模型侧最多也只用到 2048；填 0 表示不缩放。图片返回 403 / 404 直接跳过。')
    + '</div>'
    + '<div class="card pad setgroup"><div class="h3">' + ic('film') + '视频截帧</div>'
    + row('截帧间隔', '<input class="field" autocomplete="off" type="number" id="sFrameInt" min="1" max="3600" style="max-width:160px"' + ch + '>',
          '默认每 10 秒截 1 帧。新建任务页可以临时改成别的值，只影响那一个任务。')
    + row('cookies 文件路径', '<input class="field" autocomplete="off" id="sFrameCookies" placeholder="留空即可（可选）"' + ch + '>',
          '只有 B 站会员专享 / 番剧 / 地区限制链接才用得上。把浏览器导出的 cookies.txt 完整路径粘进来；'
          + '公开视频留空就能正常截，文件会过期，过期后重新导出即可。')
    + '<div class="tiny" style="padding:2px 0 4px 136px">并发固定为 1，ffmpeg 已随软件打包，无需单独安装或设置。</div>'
    + '</div>'
    + '<div class="card pad setgroup"><div class="h3">' + ic('folder') + '结果目录</div>'
    + row('默认输出文件夹', '<input class="field" autocomplete="off" id="sRoot" '
      + 'placeholder="粘贴一个文件夹路径"' + ch + '>',
      '把文件夹完整路径粘贴进来（例如 C:\\Users\\EDY\\Documents\\版权IP数据飞轮），改完自动保存。'
      + '每个任务在里面一个文件夹（日期 + 任务类型），源表副本、结果表、备份都在里面。')
    + '</div>'
    + '<div class="tiny" id="sEnv">改动即时生效，不需要点保存。</div></div>';
}
async function openSettings() {
  show('settings');
  const c = await api('/api/config');
  if (!c) return;
  $('sUrl').value = c.api_url || '';
  $('sModel').value = c.model || '';
  $('sKey').value = '';
  $('sKey').placeholder = c.api_key_masked ? ('已保存：' + c.api_key_masked) : 'sk-...';
  $('sThreads').value = c.threads || 4;
  $('sEdge').value = (c.max_edge === 0) ? 0 : (c.max_edge || 2048);
  $('sRoot').value = c.out_root || '';
  $('sFrameInt').value = c.frame_interval || 10;
  $('sFrameCookies').value = c.frame_cookies || '';
  const env = [];
  if (!c.ffmpeg) env.push('找不到 ffmpeg.exe');
  if (!c.ytdlp) env.push('缺少 yt-dlp');
  if (!c.engine_found) env.push('缺少 train_gpt_class_ip_verify.py');
  if (!c.pillow) env.push('缺少 Pillow');
  if (!c.openpyxl) env.push('缺少 openpyxl');
  $('sEnv').textContent = env.length ? ('⚠ ' + env.join('；'))
    : '改动即时生效，不需要点保存。环境检查通过：引擎 / Pillow / openpyxl 均已就绪。';
}
function autoSave() { clearTimeout(SAVE_T); SAVE_T = setTimeout(saveSettings, 350); }
async function saveSettings() {
  if (!$('sUrl')) return;
  const d = {
    api_url: $('sUrl').value.trim(),
    model: $('sModel').value.trim(),
    threads: parseInt($('sThreads').value || '4', 10),
    max_edge: parseInt($('sEdge').value || '2048', 10),
    out_root: $('sRoot').value.trim(),
    frame_interval: parseInt($('sFrameInt').value || '10', 10) || 10,
    frame_cookies: $('sFrameCookies').value.trim()
  };
  const k = $('sKey').value.trim();
  if (k) d.api_key = k;
  const r = await jpost('/api/config', d);
  if (!r.ok) { toast('保存失败', true); return; }
  toast('设置已保存');
  $('sKey').value = '';
  $('sKey').placeholder = r.api_key_masked ? ('已保存：' + r.api_key_masked) : 'sk-...';
}
/* ---------------- 任务页 ---------------- */
function taskHtml() {
  const acc = isAcc();
  if (isCrawl()) {
    return '<div class="wrap crawl-page"><div id="taskHead"></div><div class="tabs">'
      + '<button class="tab" data-tab="progress" onclick="setTab(\'progress\')">搜索 / 下载</button>'
      + '<button class="tab" data-tab="review" onclick="setTab(\'review\')">挑图</button>'
      + '<button class="tab" data-tab="export" onclick="setTab(\'export\')">结果</button></div>'
      + '<div class="tabpane" id="paneP"></div>'
      + '<div class="tabpane" id="paneR"></div>'
      + '<div class="tabpane" id="paneE"></div></div>';
  }
  return '<div class="wrap' + (isFrame() ? ' frame-page' : acc ? ' acc-page' : '') + '"><div id="taskHead"></div>'
    + '<div class="tabs">'
    + '<button class="tab" data-tab="progress" onclick="setTab(\'progress\')">' + (acc ? '准备 / 进度' : '进度') + '</button>'
    + '<button class="tab" data-tab="review" onclick="setTab(\'review\')">' + (acc ? '逐张标注' : '人工纠错')
    + '<span class="n" id="tabRvN" style="display:none"></span></button>'
    + '<button class="tab" data-tab="export" onclick="setTab(\'export\')">' + (acc ? '结果' : '导出结果') + '</button>'
    + '</div>'
    + '<div class="tabpane" id="paneP"></div>'
    + '<div class="tabpane" id="paneR"></div>'
    + '<div class="tabpane" id="paneE"></div></div>';
}
function renderHead() {
  const box = $('taskHead');
  if (!box) return;
  const d = CUR_TASK;
  const t = TASKS.find(x => x.id === CUR) || {};
  const name = (d && d.name) || t.name || CUR || '任务';
  const st = (d && d.status) || t.status || 'queued';
  const mode = (d && d.mode) || t.mode || 'multi';
  let ops = '';
  if (isAcc()) {
    ops += '';
  } else if (isCrawl()) {
    if (st === 'running' || st === 'queued') ops += '<button class="btn sm danger" onclick="cancelTask()">取消任务</button>';
    else if (st !== 'done') ops += '<button class="btn sm pri" onclick="resumeTask()">' + ic('refresh') + '从断点继续</button>';
  } else if (st === 'running' || st === 'queued' || st === 'preparing') {
    ops += '<button class="btn sm danger" onclick="cancelTask()">取消任务</button>';
  } else if (st !== 'done') {
    if (d && d.has_results) ops += '<button class="btn sm" onclick="setTab(\'review\')">看结果 / 纠错</button>';
    ops += '<button class="btn sm pri" onclick="resumeTask()">' + ic('refresh') + '从断点继续</button>';
  } else if (d && d.has_results) {
    ops += '<button class="btn sm" onclick="setTab(\'review\')">看结果 / 纠错</button>';
  }
  ops += '<button class="btn sm" onclick="openDir()">' + ic('folder') + '打开目录</button>';
  box.innerHTML = '<div class="taskhead">'
    + '<span class="nm">' + esc(name) + '</span>'
    + '<span class="badge ' + (ST_BADGE[st] || '') + '">' + esc(ST_CN[st] || st) + '</span>'
    + '<span class="badge ' + (MODE_BADGE_CLS[mode] || 'g') + '">' + esc(MODE_CN[mode] || mode)
    + aiTag(mode) + '</span>'
    + '<div class="ops">' + ops + '</div></div>';
}
function openTask(id) {
  CUR = id;
  VIEW = 'task';
  RTAB = 'progress';
  CUR_MODE = (TASKS.find(x => x.id === id) || {}).mode || '';
  RV.loaded = false; RV.groups = [];
  FW.loaded = false; FW.groups = []; FW.sel.clear(); FW.deleted.clear();
  FW.scope = 'all'; FW.taskId = ''; FW.manifestLoaded = false; FW.manifest = [];
  CW.taskId = ''; CW.state = null; CW.loaded = false; CW.groups = []; CW.sel.clear();
  AD.loaded = false; AD.taskId = ''; AD.groups = []; AD.cur = -1; AD.stage = '';
  CUR_TASK = null;
  try { localStorage.setItem('sp_last_task', id); } catch (e) {}
  show('task', 'progress');
  loadTasks();
  loadTask(true);
}
function startPoll() {
  stopPoll();
  POLL = setInterval(async () => {
    if (VIEW !== 'task' || !CUR) return;
    const d = await loadTask(false);
    if (!d) return;
    const st = d.status;
    if (st === 'done' || st === 'error' || st === 'cancelled' || st === 'interrupted') stopPoll();
    else if (st === 'ready' && isAcc()) stopPoll();
  }, 1600);
  if (!LIST_POLL) {
    LIST_POLL = setInterval(() => loadTasks(), 6000);
  }
}
function stopPoll() { if (POLL) { clearInterval(POLL); POLL = null; } }
async function loadTask(full) {
  if (!CUR) return null;
  const d = await api('/api/task/' + encodeURIComponent(CUR));
  if (!d.ok) { if (full) toast(d.msg || '任务读不到', true); return null; }
  CUR_TASK = d;
  CUR_MODE = d.mode || CUR_MODE;
  // 新建任务后第一次进来时 /api/tasks 还没刷新，外壳可能按默认类型画了，
  // 这里发现类型不对就整块重画一次（否则 tab 会是「进度 / 人工纠错」）。
  const shell = document.querySelector('#content .wrap');
  if (shell && shell.classList.contains('crawl-page') !== isCrawl()) {
    $('content').innerHTML = taskHtml();
    refreshTab();
  }
  renderHead();
  if (d.mode === 'crawl') loadCrawlState();
  if (RTAB === 'progress') { if (d.mode === 'crawl') renderCrawlProgress(); else renderProgress(); }
  if (RTAB === 'export') { if (d.mode === 'crawl') renderCrawlResult(); else renderExport(); }
  return d;
}
function fmtSec(n) {
  n = Math.round(n || 0);
  if (n < 60) return n + ' 秒';
  const m = Math.floor(n / 60);
  if (m < 60) return m + ' 分 ' + (n % 60) + ' 秒';
  return Math.floor(m / 60) + ' 时 ' + (m % 60) + ' 分';
}
function renderProgress() {
  const pane = $('paneP');
  if (!pane) return;
  const d = CUR_TASK;
  if (!d) { pane.innerHTML = '<div class="card pad"><div class="tiny">正在读取任务…</div></div>'; return; }
  if (d.mode === 'crawl') { renderCrawlProgress(); return; }
  if (d.mode === 'frame') { renderFrameProgress(d, pane); return; }
  if (d.mode === 'acc') { renderAccProgress(d, pane); return; }
  const total = d.total || 0, done = d.done || 0;
  const pct = total ? Math.min(100, Math.round(done * 100 / total)) : (d.status === 'done' ? 100 : 0);
  const s = d.summary || {};
  let cards;
  if (d.mode === 'multi') {
    let roles = 0, cross = 0;
    const ls = d.label_stats || {};
    for (const k in ls) { roles += ls[k].roles || 0; cross += ls[k].cross || 0; }
    cards = [['处理行数', '', done], ['识别角色', 'g', roles],
             ['疑似跨IP', 'r', cross], ['图片失败', 'a', s['图片失败'] || 0]];
  } else {
    cards = [['实际核验', '', done], ['正确', 'g', s['正确'] || 0],
             ['错例', 'r', s['错例'] || 0], ['存疑', 'a', s['无法判定'] || 0],
             ['图片失败', '', s['图片失败'] || 0]];
  }
  const ls = d.label_stats || {};
  const keys = Object.keys(ls).sort((a, b) => (ls[b].total || 0) - (ls[a].total || 0));
  const lbHtml = keys.length ? keys.map(k => {
    const v = ls[k] || {};
    const p = v.total ? Math.min(100, Math.round((v.done || 0) * 100 / v.total)) : 0;
    const stat = d.mode === 'multi'
      ? '角色 ' + (v.roles || 0) + ' · 跨IP ' + (v.cross || 0)
      : '对 ' + (v['正确'] || 0) + ' · 错 ' + (v['错例'] || 0) + ' · 疑 ' + (v['无法判定'] || 0);
    return '<div class="lbrow"><span class="lbname" title="' + esc(k) + '">' + esc(k) + '</span>'
      + '<span class="lbbar"><i style="width:' + p + '%"></i></span>'
      + '<span class="lbnum">' + (v.done || 0) + '/' + (v.total || 0) + '</span>'
      + '<span class="lbstat">' + stat + '</span></div>';
  }).join('') : '<div class="tiny">还没有标签进度</div>';
  const logs = (d.logs || []).slice(-160).map(l =>
    '<div class="' + (l.lv === 'err' ? 'err' : l.lv === 'warn' ? 'warn' : l.lv === 'ok' ? 'ok' : '') + '">'
    + esc(l.t) + '</div>').join('');

  pane.innerHTML = '<div class="card pad"><div class="pmeta">'
    + '<span>' + esc(d.message || STAGE_CN[d.stage] || '') + '</span>'
    + '<span><b>' + pct + '%</b> · ' + done.toLocaleString() + ' / ' + total.toLocaleString()
    + (d.elapsed ? ' · 用时 ' + fmtSec(d.elapsed) : '') + '</span></div>'
    + '<div class="pbar"><i style="width:' + pct + '%"></i></div>'
    + '<div class="tiny">结果表边跑边写，随时可以打开；中断也不会丢已完成的行。</div></div>'
    + (d.interrupted ? '<div class="notice">' + ic('alert') + ' 这个任务上次没有正常结束。已经跑完的结果都在结果表里，'
        + '可以看、也可以改；点「从断点继续」只会补跑没跑完的行。</div>' : '')
    + (d.resumed ? '<div class="notice">本次从备份里恢复了 <b>' + d.resumed + '</b> 行，跳过不重复跑。</div>' : '')
    + '<div class="stats">' + cards.map(c =>
      '<div class="stat ' + c[1] + '"><div class="v">' + (c[2] == null ? '-' : c[2].toLocaleString())
      + '</div><div class="k">' + c[0] + '</div></div>').join('') + '</div>'
    + '<div class="card pad" style="margin-bottom:14px"><div class="h3">' + ic('chart')
    + '标签进度（' + (d.labels_done || 0) + ' / ' + keys.length + ' 个标签已完成）</div>' + lbHtml + '</div>'
    + '<div class="card pad"><div class="h3">' + ic('clock') + '运行日志</div>'
    + '<div class="logs" id="logBox">' + (logs || '<div>暂无</div>') + '</div></div>';
  const lb = $('logBox');
  if (lb) lb.scrollTop = lb.scrollHeight;
}

/* ---------------- 人工纠错 ---------------- */
async function loadReview(force) {
  if (!CUR) return;
  if (RV_LOADING) return;
  if (RV.loaded && !force) return;
  RV_LOADING = true;
  const pane = $('paneR');
  if (pane) pane.innerHTML = '<div class="empty">正在读取结果…</div>';
  try {
    const d = await api('/api/review?task=' + encodeURIComponent(CUR) + '&scope=' + RV.scope);
    if (!d.ok) {
      if (pane) pane.innerHTML = '<div class="empty">' + esc(d.msg || '还没有可看的结果') + '</div>';
      return;
    }
    RV.groups = d.groups || [];
    RV.total = d.total || 0;
    RV.fixed = d.fixed || 0;
    RV.mode = d.mode || 'verify';
    RV.token = d.token || '';
    RV.finalized = !!d.finalized;
    RV.loaded = true;
    RV.labels = null; RV.kinds = ['正确', '错例', '无法判定']; RV.fOpen = false;
    renderReview();
  } finally {
    RV_LOADING = false;
  }
}
function renderReview() {
  const pane = $('paneR');
  if (!pane) return;
  const multi = RV.mode === 'multi';
  const KINDS = ['正确', '错例', '无法判定'];
  const n = $('tabRvN');
  if (n) { n.textContent = RV.total || ''; n.style.display = RV.total ? '' : 'none'; }

  // 标签筛选：null 表示全选
  const selLabels = RV.labels;
  const shownG = RV.groups.filter(g => !selLabels || selLabels.has(g.label));
  const kindOn = k => RV.kinds.indexOf(k) >= 0;
  const filtering = (selLabels && selLabels.size !== RV.groups.length)
    || (!multi && RV.kinds.length !== KINDS.length);

  let html = (multi
      ? '<div class="rvtip">点标签片 <b>×</b> 删除、<b>↺</b> 恢复、<b>✎</b> 改名（同步同标签同名角色），漏识别的用底部补录</div>'
      : '')
    + '<div class="rvtools">'
    + '<span class="badge ' + (multi ? 'p' : 'g') + '">' + (multi ? '多角色标注' : '角色IP核验') + '</span>'
    + '<div class="seg"><button class="' + (RV.scope === 'all' ? 'on' : '') + '" onclick="setScope(\'all\')">全部 '
    + RV.total + '</button><button class="' + (RV.scope === 'error' ? 'on' : '')
    + '" onclick="setScope(\'error\')">只看要复核的</button></div>'
    + '<span class="tiny">已改 <b id="rvFixed" style="color:var(--green-d)">' + RV.fixed + '</b> 张</span>'
    + '<span style="flex:1"></span>'
    + thumbCtl()
    + '<button class="btn sm' + (filtering ? ' flt' : '') + '" onclick="rvFilterOpen()"'
    + ' title="按标签 / 判定筛选">' + ic('filter') + '筛选'
    + (filtering ? ' ' + shownG.length + '/' + RV.groups.length : '') + '</button>'
    + '<button class="btn sm" onclick="expandAll(true)">全部展开</button>'
    + '<button class="btn sm" onclick="expandAll(false)">全部收起</button>'
    + '<button class="btn sm pri" onclick="finalizeReview()"'
    + (RV.finalized && RV.fixed === 0 ? ' disabled' : '') + '>'
    + ic('check') + (multi ? '写入最终结果列' : '写入最终结果') + '</button></div>';

  if (RV.fOpen) {
    html += '<div class="rvfilter"><div class="fl"><span class="fk">标签</span>'
      + RV.groups.map((g, i) => {
        const on = !selLabels || selLabels.has(g.label);
        return '<span class="fchip' + (on ? ' on' : '') + '" onclick="rvToggleLabel(' + i + ')"'
          + ' title="' + esc(g.label) + '">' + esc(accShort(g.label)) + '</span>';
      }).join('')
      + '</div>'
      + (multi ? '' : '<div class="fl"><span class="fk">判定</span>'
        + KINDS.map(k => '<span class="fchip k' + (kindOn(k) ? ' on' : '') + '"'
          + ' onclick="rvToggleKind(\'' + k + '\')">' + (k === '无法判定' ? '存疑' : k) + '</span>').join('')
        + '</div>')
      + '<span class="fr" onclick="rvResetFilter()">重置</span></div>';
  }

  if (!shownG.length) {
    html += '<div class="empty">当前筛选下没有图片</div>';
  } else {
    html += shownG.map(g => {
      const i = RV.groups.indexOf(g);
      const auto = RV.allOpen || (multi
        ? (g.cross > 0 || g.fixed > 0)
        : (g['错例'] > 0 || g['无法判定'] > 0 || g.fixed > 0));
      return '<section class="grp' + (auto ? ' open' : '') + '" data-gi="' + i + '">'
        + '<div class="gh" onclick="toggleGroup(this)"><span class="gn">' + esc(g.label) + '</span>'
        + '<span class="gs">' + groupStat(g, multi) + '</span><span class="ar">▾</span></div>'
        + '<div class="gb"></div></section>';
    }).join('');
  }
  pane.innerHTML = html;
  pane.querySelectorAll('.grp.open').forEach(fillGroup);
}
function rvFilterOpen() { RV.fOpen = !RV.fOpen; renderReview(); }
function rvToggleLabel(i) {
  const g = RV.groups[i];
  if (!g) return;
  if (!RV.labels) RV.labels = new Set(RV.groups.map(x => x.label));
  if (RV.labels.has(g.label)) RV.labels.delete(g.label); else RV.labels.add(g.label);
  renderReview();
}
function rvToggleKind(k) {
  const i = RV.kinds.indexOf(k);
  if (i >= 0) RV.kinds.splice(i, 1); else RV.kinds.push(k);
  renderReview();
}
function rvResetFilter() {
  RV.labels = null;
  RV.kinds = ['正确', '错例', '无法判定'];
  RV.fOpen = false;
  renderReview();
}
function groupStat(g, multi) {
  let h = '<i>' + g.total + ' 张</i>';
  if (multi) {
    h += '<i class="g">角色 ' + (g.roles || 0) + '</i>';
    if (g.cross) h += '<i class="r">跨IP ' + g.cross + '</i>';
  } else {
    if (g['正确']) h += '<i class="g">正确 ' + g['正确'] + '</i>';
    if (g['错例']) h += '<i class="r">错例 ' + g['错例'] + '</i>';
    if (g['无法判定']) h += '<i class="a">存疑 ' + g['无法判定'] + '</i>';
  }
  if (g.fixed) h += '<i class="a">已改 ' + g.fixed + '</i>';
  return h;
}
function toggleGroup(head) {
  const sec = head.parentNode;
  sec.classList.toggle('open');
  if (sec.classList.contains('open')) fillGroup(sec);
}
function expandAll(on) {
  RV.allOpen = !!on;          // 记住「全部展开」，筛选重绘时保持
  document.querySelectorAll('.grp').forEach(sec => {
    if (sec.classList.contains('open') !== on) {
      sec.classList.toggle('open', on);
      if (on) fillGroup(sec);
    }
  });
}
function fillGroup(sec) {
  if (sec.dataset.filled === '1') return;
  sec.dataset.filled = '1';
  const g = RV.groups[+sec.dataset.gi];
  if (!g) return;
  let items = g.items || [];
  if (RV.mode !== 'multi' && RV.kinds.length !== 3) {
    items = items.filter(it => RV.kinds.indexOf(it.human || it.ai) >= 0);
  }
  sec.querySelector('.gb').innerHTML = items.length
    ? '<div class="grid">' + items.map(cardHtml).join('') + '</div>'
    : '<div class="empty" style="padding:16px">这个筛选下没有图片</div>';
}
function imgUrl(kind, row) {
  return '/api/' + kind + '?row=' + row + '&t=' + encodeURIComponent(RV.token)
    + '&task=' + encodeURIComponent(CUR);
}
function cardHtml(it) {
  if (RV.mode === 'multi') return cardMulti(it);
  const btns = ['正确', '错例', '无法判定'].map(v => {
    const cls = v === '正确' ? 'g' : v === '错例' ? 'r' : 'a';
    return '<button class="' + cls + (v === it.human ? ' on' : '') + '" data-v="' + v
      + '" onclick="setVerdict(this,' + it.row + ',\'' + v + '\')">'
      + (v === '无法判定' ? '存疑' : v) + '</button>';
  }).join('');
  const meta = '#' + it.row + (it.conf === '' || it.conf == null ? '' : ' · 置信度 ' + esc(it.conf))
    + (it.changed ? ' · AI：' + esc(it.ai) : '');
  return '<div class="rcard' + (it.changed ? ' changed' : '') + '" data-row="' + it.row
    + '" data-ai="' + esc(it.ai) + '" data-changed="' + (it.changed ? 1 : 0) + '">'
    + '<div class="tw" onclick="openLb(' + it.row + ')">'
    + '<img loading="lazy" src="' + imgUrl('thumb', it.row) + '" alt="#' + it.row + '" onerror="imgFail(this)">'
    + '<span class="tbadge">' + esc(it.ai) + '</span><span class="tmark">已改</span></div>'
    + '<div class="rmeta" title="' + esc(it.reason || '') + '">' + esc(meta) + '</div>'
    + '<div class="pick3">' + btns + '</div></div>';
}
function chipsHtml(it) {
  return (it.roles || []).map(r => {
    const cls = ['chip'];
    if (r.removed) cls.push('off');
    if (r.in_ip === '否') cls.push('cross');
    if (r.added) cls.push('added');
    const star = r.in_ip === '否' ? '*' : '';
    const tip = (r.basis || '') + (r.conf ? '｜置信度 ' + r.conf : '') + (r.pos ? '｜' + r.pos : '');
    const orig = esc(r.orig || r.name);
    const d = 'data-row="' + it.row + '" data-orig="' + orig + '"';
    const act = r.removed
      ? '<button title="恢复" ' + d + ' data-act="del">↺</button>'
      : '<button title="改名（该标签下同名一起改）" ' + d + ' data-act="ren">✎</button>'
        + '<button title="删除" ' + d + ' data-act="del">×</button>';
    return '<span class="' + cls.join(' ') + '" data-orig="' + orig + '" title="' + esc(tip) + '">'
      + '<i data-act="ren" ' + d + '>' + esc(r.name) + star + '</i>'
      + (r.added ? '<b style="font-size:10px">补</b>' : '') + act + '</span>';
  }).join('');
}
function cardMulti(it) {
  const kept = (it.roles || []).filter(r => !r.removed).length;
  return '<div class="rcard' + (it.changed ? ' changed' : '') + '" data-row="' + it.row
    + '" data-changed="' + (it.changed ? 1 : 0) + '">'
    + '<div class="tw" onclick="openLb(' + it.row + ')">'
    + '<img loading="lazy" src="' + imgUrl('thumb', it.row) + '" alt="#' + it.row + '" onerror="imgFail(this)">'
    + '<span class="tbadge' + (kept > 1 ? ' multi' : '') + '">' + kept + ' 个角色</span>'
    + '<span class="tmark">已改</span></div>'
    + '<div class="rmeta" title="#' + it.row + (it.note ? ' · ' + esc(it.note) : '') + '">#'
    + it.row + (it.note ? ' · ' + esc(it.note) : '') + '</div>'
    + '<div class="chips">' + chipsHtml(it) + '</div>'
    + '<div class="addbox"><input autocomplete="off" placeholder="补录角色，回车添加" '
    + 'onkeydown="if(event.key===\'Enter\')doAdd(this,' + it.row + ')"></div></div>';
}
function imgFail(img) {
  const w = img.parentNode;
  img.remove();
  const d = document.createElement('div');
  d.className = 'ph';
  d.textContent = '图片加载不出来（链接可能已失效）';
  w.appendChild(d);
}
function findItem(row) {
  for (const g of RV.groups) {
    const it = (g.items || []).find(x => x.row === row);
    if (it) return { g, it };
  }
  return null;
}
function refreshCard(row) {
  const f = findItem(row);
  if (f) refreshGroup(RV.groups.indexOf(f.g));
}
function refreshGroup(gi) {
  const sec = document.querySelector('.grp[data-gi="' + gi + '"]');
  if (!sec) return;
  const g = RV.groups[gi];
  if (sec.classList.contains('open')) {
    sec.dataset.filled = '1';
    sec.querySelector('.gb').innerHTML = '<div class="grid">' + g.items.map(cardHtml).join('') + '</div>';
  }
  sec.querySelector('.gs').innerHTML = groupStat(g, RV.mode === 'multi');
  recount();
}
function recount() {
  let n = 0;
  RV.groups.forEach(g => g.items.forEach(it => { if (it.changed) n++; }));
  RV.fixed = n;
  const el = $('rvFixed');
  if (el) el.textContent = n;
}
document.addEventListener('click', e => {
  const el = e.target.closest('[data-act]');
  if (!el) return;
  const act = el.dataset.act, row = parseInt(el.dataset.row, 10), orig = el.dataset.orig;
  if (!row || !orig) return;
  e.stopPropagation();
  if (act === 'del') roleOp(row, orig, undefined);
  else if (act === 'ren') startRename(row, orig);
});
async function roleOp(row, orig, to) {
  const f = findItem(row);
  if (f) {
    const r = (f.it.roles || []).find(x => (x.orig || x.name) === orig);
    if (r) {
      if (to === undefined) r.removed = !r.removed;
      else { r.name = to; r.renamed = true; }
      f.it.changed = true;
      refreshGroup(RV.groups.indexOf(f.g));
    }
  }
  const body = { row: row, name: orig, task: CUR };
  if (to === undefined) body.op = 'remove';
  else { body.op = 'rename'; body.to = to; }
  const r = await jpost('/api/review_mark', body);
  if (!r.ok) { toast(r.msg || '操作失败', true); RV.loaded = false; loadReview(true); return; }
  if (to !== undefined && r.affected != null) {
    toast('「' + orig + '」→「' + to + '」，已同步该标签下 ' + r.affected + ' 张图');
  }
  if (r.fixed != null) { const el = $('rvFixed'); if (el) el.textContent = r.fixed; }
}
function startRename(row, orig) {
  const card = document.querySelector('.rcard[data-row="' + row + '"]');
  if (!card) return;
  const chip = card.querySelector('.chip[data-orig="' + CSS.escape(orig) + '"]');
  if (!chip) return;
  const span = chip.querySelector('i');
  if (chip.querySelector('input')) return;
  const cur = span.textContent.replace(/\*$/, '');
  span.innerHTML = '<input class="rn" autocomplete="off" value="' + esc(cur) + '">';
  const inp = span.querySelector('input');
  inp.focus(); inp.select();
  inp.onkeydown = ev => {
    if (ev.key === 'Enter') {
      const v = inp.value.trim();
      if (!v || v === cur) { refreshCard(row); return; }
      roleOp(row, orig, v);
    } else if (ev.key === 'Escape') { refreshCard(row); }
  };
  inp.onblur = () => setTimeout(() => { if (document.body.contains(inp)) refreshCard(row); }, 150);
}
async function doAdd(inp, row) {
  const nm = inp.value.trim();
  if (!nm) return;
  const r = await jpost('/api/review_mark', { row: row, op: 'add', name: nm, task: CUR });
  if (!r.ok) { toast(r.msg || '补录失败', true); return; }
  inp.value = '';
  const f = findItem(row);
  if (f) {
    f.it.roles = f.it.roles || [];
    f.it.roles.push({ name: nm, orig: nm, pos: '人工补录', conf: '', basis: '',
                      in_ip: '是', removed: false, added: true });
    f.it.changed = true;
    refreshGroup(RV.groups.indexOf(f.g));
  }
  toast('已补录「' + nm + '」');
}
async function setVerdict(btn, row, v) {
  const card = btn.closest('.rcard');
  const ai = card.dataset.ai;
  const changed = (v !== ai);
  card.querySelectorAll('.pick3 button').forEach(b =>
    b.classList.toggle('on', b.dataset.v === v));
  card.classList.toggle('changed', changed);
  card.dataset.changed = changed ? 1 : 0;
  const f = findItem(row);
  if (f) {
    f.it.human = v;
    f.it.changed = changed;
    const g = f.g;
    g.fixed = Math.max(0, (g.fixed || 0) + (changed ? 1 : -1));
    const sec = document.querySelector('.grp[data-gi="' + RV.groups.indexOf(g) + '"]');
    if (sec) sec.querySelector('.gs').innerHTML = groupStat(g, false);
  }
  recount();
  const r = await jpost('/api/review_mark', { row: row, verdict: v, task: CUR });
  if (!r.ok) toast(r.msg || '保存失败', true);
  else if (r.fixed != null) { const el = $('rvFixed'); if (el) el.textContent = r.fixed; }
}
function setScope(s) { RV.scope = s; RV.loaded = false; loadReview(true); }
function finalizeReview() {
  const n = RV.fixed;
  const multi = RV.mode === 'multi';
  const ask = multi
    ? (n > 0
      ? '确认写入结果表格？\n\n共调整 ' + n + ' 张：「最终结果列」用你增删改后的角色，其余行保留 AI 结果。'
      : '你没有增删任何角色，仍要写入最终结果列吗？')
    : (n > 0
      ? '确认写入结果表格？\n\n共调整 ' + n + ' 张，这些行「最终结果」用你的判定，其余保留 AI 判定。'
      : '你没有修改任何判定，仍要写入吗？');
  dlg(multi ? '写入最终结果列' : '写入最终结果', ask, async () => {
    const r = await jpost('/api/finalize', { task: CUR });
    if (!r.ok) { toast(r.msg || '写入失败', true); return; }
    const s = r.stats || {};
    RV.finalized = true;
    toast('已写入结果表格：保留 AI ' + (s.keep || 0) + ' 行 · 人工 ' + (s.fixed || 0) + ' 行');
    loadReview(true);
  });
}

/* ---------------- 导出 ---------------- */
function renderExport() {
  const d = CUR_TASK;
  const pane = $('paneE');
  if (!d || !pane) return;
  if (d.mode === 'frame') { renderFrameExport(); return; }
  if (d.mode === 'acc') { renderAccResult(); return; }
  const p = d.result_path || '';
  const fname = p ? p.replace(/[\\/]/g, '/').split('/').pop() : '';
  pane.innerHTML = '<div class="card pad" style="margin-bottom:14px"><div class="h3">'
    + ic('file') + '结果文件</div>'
    + '<div class="filecard"><div class="fileic">' + ic('file') + '</div>'
    + '<div class="filemeta"><div class="n">' + esc(fname || '还没有生成结果文件') + '</div>'
    + '<div class="d">' + (p ? esc(p) : '任务跑起来之后会边跑边写结果表') + '</div></div>'
    + '<button class="btn pri" onclick="downloadResult()"' + (p ? '' : ' disabled') + '>'
    + ic('download') + '下载结果表</button>'
    + '<button class="btn" onclick="openDir()">' + ic('folder') + '打开目录</button></div>'
    + '<div class="divider"></div><div class="tiny">人工纠错写入后，结果表最后会多出「最终结果列」，'
    + '其余行保留 AI 结果。</div></div>'
    + '<div class="card pad"><div class="h3">' + ic('chart') + '任务信息</div><div class="kv">'
    + [['任务类型', d.mode_cn || ''], ['任务状态', ST_CN[d.status] || d.status],
       ['处理进度', (d.done || 0) + ' / ' + (d.total || 0)],
       ['创建时间', d.created_at || ''], ['结束时间', d.finished_at || '—'],
       ['用时', d.elapsed ? fmtSec(d.elapsed) : '—'],
       ['结果文件', fname || '—'], ['人工纠错', d.finalized ? '已写入' : '未写入'],
       ['图片失败', (d.summary || {})['图片失败'] || 0]]
      .map(x => '<div><div class="k">' + x[0] + '</div><div class="v">' + esc(x[1]) + '</div></div>').join('')
    + '</div></div>';
}
function downloadResult() {
  if (!CUR) return;
  window.location.href = '/api/download?task=' + encodeURIComponent(CUR);
}
async function openDir() {
  const r = await jpost('/api/open_dir', { task: CUR });
  if (!r.ok) toast(r.msg || '打不开目录', true);
}
function cancelTask() {
  const msg = isFrame()
    ? '已经产出的图片会保留，之后可以点「从断点继续」；正在截的那个链接会立刻停下。'
    : '已经标完的结果会保留，之后可以点「从断点继续」。';
  dlg('取消任务', msg, async () => {
    const r = await jpost('/api/cancel', { task: CUR });
    if (!r.ok) { toast(r.msg || '取消失败', true); return; }
    toast('已发送取消');
    loadTask(true);
  });
}
async function resumeTask() {
  const r = await jpost('/api/resume', { task: CUR });
  if (!r.ok) { toast(r.msg || '续跑失败', true); return; }
  toast('已加入队列，会接着上次的进度跑');
  loadTasks();
  loadTask(true);
  startPoll();
}

/* ---------------- 灯箱 ---------------- */
let LB_ROWS = [], LB_I = 0;
function openLb(row) {
  LB_KIND = 'rows';
  LB_MODE = 'rows';
  LB_ROWS = [];
  RV.groups.forEach(g => (g.items || []).forEach(it => LB_ROWS.push(it)));
  const i = LB_ROWS.findIndex(x => x.row === row);
  if (i < 0) return;
  LB_I = i;
  showLb();
  $('lb').classList.add('on');
}
function showLb() {
  const it = LB_ROWS[LB_I];
  if (!it) return;
  if (LB_MODE === 'crawl') {
    $('lbImg').src = crawlImgUrl('full', it.path);
    $('lbTitle').textContent = it.name;
    $('lbIdx').textContent = (LB_I + 1) + ' / ' + LB_ROWS.length;
    $('lbSide').innerHTML = '<div class="k">角色</div><div>' + esc(it.role || it.folder || '') + '</div>'
      + '<div class="k">作品</div><div>' + esc(it.work || '—') + '</div>'
      + '<div class="k">来源引擎</div><div>' + (it.source === 'bing' ? '必应' : '百度') + '</div>'
      + '<div class="k">文件名</div><div>' + esc(it.name) + '</div>'
      + '<div class="k">原始链接</div><div style="word-break:break-all;color:var(--crawl-d)">'
      + esc(it.url || '—') + '</div>';
    return;
  }
  if (LB_MODE === 'frame') {
    $('lbImg').src = frameImgUrl('full', it.path);
    $('lbTitle').textContent = it.name;
    $('lbIdx').textContent = (LB_I + 1) + ' / ' + LB_ROWS.length;
    $('lbSide').innerHTML = '<div class="k">标签名称</div><div>' + esc(it.label) + '</div>'
      + '<div class="k">文件名</div><div>' + esc(it.name) + '</div>'
      + '<div class="k">帧时间</div><div>' + esc(it.t) + '</div>'
      + '<div class="k">输出文件夹</div><div>' + esc(it.folder) + '</div>'
      + '<div class="k">来源链接</div><div style="word-break:break-all;color:var(--blue)">'
      + esc(it.url) + '</div>';
    return;
  }
  $('lbImg').src = imgUrl('full', it.row);
  $('lbTitle').textContent = '#' + it.row;
  $('lbIdx').textContent = (LB_I + 1) + ' / ' + LB_ROWS.length;
  let h = '';
  if (RV.mode === 'multi') {
    h += '<div class="k">角色</div>';
    h += (it.roles || []).map(r => '<div class="rl">'
      + '<b' + (r.removed ? ' style="text-decoration:line-through;opacity:.5"' : '') + '>'
      + esc(r.name) + (r.in_ip === '否' ? '*' : '') + '</b>'
      + '<span>' + esc(r.pos || '') + (r.conf ? ' · 置信度 ' + esc(r.conf) : '') + '</span>'
      + '<span>' + esc(r.basis || '') + '</span></div>').join('') || '<div>（空）</div>';
  } else {
    h += '<div class="k">AI 判定</div><div>' + esc(it.ai)
      + (it.conf ? ' · 置信度 ' + esc(it.conf) : '') + '</div>';
    if (it.reason) h += '<div class="k">判定理由</div><div>' + esc(it.reason) + '</div>';
  }
  if (it.note) h += '<div class="k">备注</div><div style="color:var(--amber)">' + esc(it.note) + '</div>';
  $('lbSide').innerHTML = h;
}
function lbStep(d) {
  LB_I = Math.max(0, Math.min(LB_ROWS.length - 1, LB_I + d));
  showLb();
}
function closeLb() { $('lb').classList.remove('on'); }
document.addEventListener('keydown', e => {
  if (!$('lb').classList.contains('on')) return;
  if (LB_KIND === 'acc') {
    if (e.key === 'ArrowLeft') { accLbStep(-1); return; }
    if (e.key === 'ArrowRight') { accLbStep(1); return; }
    if (e.key === 'Escape') { closeLb(); return; }
    if (e.key === '1') { accLbMark('correct'); return; }
    if (e.key === '2') { accLbMark('error'); return; }
    return;
  }
  if (e.key === 'ArrowLeft') lbStep(-1);
  else if (e.key === 'ArrowRight') lbStep(1);
  else if (e.key === 'Escape') closeLb();
});


/* ============================================================
   视频截帧（第三类任务）· 接真实接口
   风格与已验收的「前端预览_视频截帧.html」一致：蓝色主题、胶片图标、
   大文本框 / 分组图片墙 / 产出清单表；交互细节也按验收稿实现。
   ============================================================ */

let FRAME_TEXT = '';
let FRAME_INTERVAL = 10;
let FTABLE = null;
let LB_MODE = 'rows';
const FW = {
  loaded: false, taskId: '', groups: [], total: 0, outDir: '', interval: 10,
  sel: new Set(), deleted: new Set(), scope: 'all',
  manifest: [], manifestLoaded: false
};

function isFrame() {
  if (CUR_TASK && CUR_TASK.mode) return CUR_TASK.mode === 'frame';
  const t = TASKS.find(x => x.id === CUR);
  return !!(t && t.mode === 'frame');
}

/* ---------------- 新建页 ---------------- */
function frameUploadHtml() {
  const inf = UP_INFO.frame;
  const flow = flowChips(inf);
  return '<div class="wrap upload-page" data-mode="frame">'
    + '<div class="phead"><div class="ptitle"><div class="pico">' + ic('film') + '</div>'
    + '<div><h1>' + inf.cn + '</h1><span class="sub">' + inf.intro + '</span></div></div>'
    + '<div class="right"><button class="btn" onclick="goHome()">' + ic('back') + '返回</button></div></div>'
    + '<div class="card pad flowbox"><div class="h3">' + ic('chart')
    + '运行流程</div>'
    + '<div class="flowline chips">' + flow + '</div>'
    + '</div>'
    + '<div class="steps"><span>新建任务</span><span>›</span><b>视频截帧</b><span>›</span><span>填写清单</span></div>'
    + '<div class="card pad"><div class="h3">' + ic('file') + '输入清单</div>'
    + '<div class="inbar"><button class="btn sm" onclick="framePickTable()">' + ic('upload') + '导入表格</button>'
    + '<button class="btn sm ghost" onclick="frameClear()">清空</button>'
    + '<span class="cnt" id="lineCnt"></span></div>'
    + '<textarea class="txtbox" autocomplete="off" id="txt" spellcheck="false" oninput="frameOnText(this)" '
    + 'onkeydown="frameTabKey(event, this)" '
    + 'placeholder="动漫角色：东映：龙珠：孙悟空&#9;https://www.bilibili.com/video/BV..."></textarea>'
    + '<div class="txthint">每行：<b>标签名称</b> <code>Tab</code> <b>视频链接</b>，最多 50 行</div>'
    + '<div id="lineErr"></div><div id="tableInfo"></div></div>'
    + '<div class="card pad" style="margin-top:14px"><div class="h3">' + ic('folder') + '分组预览</div>'
    + '<div class="grpview" id="gview"></div></div>'
    + '<div class="actbar"><button class="btn pri" id="btnGo" onclick="startFrameTask()">'
    + ic('play') + inf.go + '</button>'
    + '<span class="intbox">截帧间隔 <input type="number" autocomplete="off" id="fInterval" min="1" max="3600" value="'
    + FRAME_INTERVAL + '"> 秒 / 帧</span>'
    + '<span class="tiny" id="goHint"></span></div>';
}

/* Tab 是分隔符，不是「跳到下一个输入框」 */
function frameTabKey(e, el) {
  if (e.key !== 'Tab' || e.ctrlKey || e.altKey || e.metaKey) return;
  e.preventDefault();
  el.setRangeText('\t', el.selectionStart, el.selectionEnd, 'end');
  frameOnText(el);
}
function frameOnText(el) { FRAME_TEXT = el.value; renderFrameState(); }
function frameClear() {
  FRAME_TEXT = ''; FTABLE = null;
  const t = $('txt'); if (t) t.value = '';
  const box = $('tableInfo'); if (box) box.innerHTML = '';
  renderFrameState();
}
function frameParseRows(text) {
  const rows = [], bad = [];
  String(text || '').split('\n').forEach((raw, i) => {
    const line = raw.replace(/\r$/, '');
    if (!line.trim()) return;
    const p = line.split('\t');
    const label = (p[0] || '').trim(), url = (p[1] || '').trim();
    if (p.length !== 2 || !label || !url) { bad.push(i + 1); return; }
    rows.push([label, url]);
  });
  return { rows: rows, bad: bad };
}
function frameFolderName(label) {
  return String(label || '').replace(/[\\/:*?"<>|]/g, '_').trim().replace(/[. ]+$/, '') || '未命名';
}
function renderFrameState() {
  const r = frameParseRows(FRAME_TEXT);
  const cnt = $('lineCnt');
  if (cnt) {
    cnt.innerHTML = r.rows.length + ' <b>/ 50</b> 行 · '
      + new Set(r.rows.map(x => x[0])).size + ' 个标签组';
    cnt.classList.toggle('over', r.rows.length > 50);
  }
  const err = $('lineErr');
  if (err) err.innerHTML = r.rows.length > 50
    ? '<div class="lineerr">一次最多 50 个子任务，当前 ' + r.rows.length + ' 行，请拆成两个任务再提交。</div>'
    : (r.bad.length ? '<div class="lineerr">第 ' + r.bad.slice(0, 5).join('、')
        + ' 行格式不对：需要用 Tab 分开「标签名称」和「视频链接」，一行正好两段。</div>' : '');
  const gv = $('gview');
  if (gv) {
    const g = {};
    r.rows.forEach(x => { (g[x[0]] = g[x[0]] || []).push(x); });
    const keys = Object.keys(g);
    gv.innerHTML = keys.length ? keys.map(k =>
      '<div class="gv"><div class="n">' + esc(k) + '</div><div class="d">'
      + g[k].length + ' 个链接 · <b>' + esc(frameFolderName(k)) + '</b>/</div></div>').join('')
      : '<div class="tiny">填好清单后，这里会按标签名称显示分组和文件夹名</div>';
  }
  const go = $('btnGo');
  if (go) go.disabled = !r.rows.length || r.rows.length > 50 || r.bad.length > 0;
  const hint = $('goHint');
  if (hint) hint.textContent = r.rows.length > 50 ? '超出 50 行，先删减再开始'
    : (r.bad.length ? '有格式错误的行，请修正' : '一次提交 = 一个任务，自动排队');
}
async function framePickTable() {
  let r = null;
  try { r = await jpost('/api/pick', {}); } catch (e) { r = null; }
  if (r && r.ok && r.path) { frameInspect(r.path); return; }
  const inp = $('fileIn');
  inp.value = '';
  inp._frameMode = true;
  inp.click();
}
async function frameInspectFile(file) {
  const fd = new FormData();
  fd.append('file', file);
  toast('正在上传…');
  const r = await api('/api/upload', { method: 'POST', body: fd });
  if (!r.ok) { toast(r.msg || '上传失败', true); return; }
  frameInspect(r.path);
}
async function frameInspect(path) {
  const r = await jpost('/api/frame/inspect', { path: path });
  if (!r.ok) { toast(r.msg || '读不了这个表格', true); return; }
  FTABLE = r;
  FRAME_TEXT = (r.lines || []).join('\n');
  const t = $('txt'); if (t) t.value = FRAME_TEXT;
  const box = $('tableInfo');
  if (box) box.innerHTML = '<div class="card pad finfo" style="margin-top:12px"><div class="h3">'
    + ic('file') + esc(r.name || '') + '</div><div class="frow">'
    + '<span>列名 <b>标签名称 / 视频链接</b></span><span>读入 <b>' + (r.total || 0)
    + '</b> 行</span></div><div class="tiny" style="margin-top:10px">'
    + '表格的每一行已填进上面的文本框，可以继续手改再提交。</div></div>';
  renderFrameState();
  toast('表格 ' + (r.total || 0) + ' 行已回填到文本框');
}
async function startFrameTask() {
  const t = $('txt');
  if (!t) return;
  FRAME_TEXT = t.value;
  const r0 = frameParseRows(FRAME_TEXT);
  if (!r0.rows.length) { toast('清单是空的', true); return; }
  if (r0.bad.length || r0.rows.length > 50) { toast('先修正标红的行', true); return; }
  const iv = parseInt(($('fInterval') || {}).value || '10', 10) || 10;
  $('btnGo').disabled = true;
  $('goHint').textContent = '正在建任务…';
  const r = await jpost('/api/start', { mode: 'frame', text: FRAME_TEXT, interval: iv });
  if (!r.ok) {
    toast(r.msg || '建任务失败', true);
    $('btnGo').disabled = false;
    $('goHint').textContent = '';
    return;
  }
  toast('任务已创建：' + r.id);
  FRAME_TEXT = ''; FTABLE = null;
  await loadTasks();
  openTask(r.id);
}

/* ---------------- 进度页 ---------------- */
function renderFrameProgress(d, pane) {
  const s = d.summary || {}, total = d.total || 0, done = d.done || 0;
  const pct = total ? Math.min(100, Math.round(done * 100 / total)) : (d.status === 'done' ? 100 : 0);
  const cards = [['子任务', '', total], ['已完成链接', 'g', done],
                 ['产出帧数', 'b', s['产出帧数'] || 0], ['失败链接', 'r', s['失败链接'] || 0]];
  const ls = d.label_stats || {}, keys = Object.keys(ls);
  const lb = keys.length ? keys.map(k => {
    const v = ls[k] || {};
    const p = v.total ? Math.min(100, Math.round((v.done || 0) * 100 / v.total)) : 0;
    return '<div class="lbrow"><span class="lbname" title="' + esc(k) + '">' + esc(k) + '</span>'
      + '<span class="lbbar"><i style="width:' + p + '%"></i></span>'
      + '<span class="lbnum">' + (v.done || 0) + '/' + (v.total || 0) + '</span>'
      + '<span class="lbstat">' + (v.frames || 0) + ' 帧 · ' + esc(v.st || '') + '</span></div>';
  }).join('') : '<div class="tiny">还没有标签进度</div>';
  const logs = (d.logs || []).slice(-160).map(l =>
    '<div class="' + (l.lv === 'err' ? 'err' : l.lv === 'warn' ? 'warn' : l.lv === 'ok' ? 'ok' : '') + '">'
    + esc(l.t) + '</div>').join('');
  pane.innerHTML = '<div class="card pad"><div class="pmeta">'
    + '<span>' + esc(d.message || '') + '</span>'
    + '<span><b>' + pct + '%</b> · ' + done.toLocaleString() + ' / ' + total.toLocaleString()
    + ' 链接' + (d.elapsed ? ' · 用时 ' + fmtSec(d.elapsed) : '') + '</span></div>'
    + '<div class="pbar"><i style="width:' + pct + '%"></i></div>'
    + '<div class="tiny">图片边跑边写进各自标签文件夹，随时可以打开看；中断也不会丢已产出的帧。</div></div>'
    + (d.interrupted ? '<div class="notice">' + ic('alert') + ' 这个任务上次没有正常结束。'
        + '已经产出的图片都在，点「从断点继续」只补跑没处理完的链接。</div>' : '')
    + (d.resumed ? '<div class="notice">本次跳过了 <b>' + d.resumed
        + '</b> 个已处理链接（已完成 / 截到一半都不重跑、不补齐）。</div>' : '')
    + '<div class="stats">' + cards.map(c =>
      '<div class="stat ' + c[1] + '"><div class="v">' + (c[2] == null ? '-' : c[2].toLocaleString())
      + '</div><div class="k">' + c[0] + '</div></div>').join('') + '</div>'
    + '<div class="card pad" style="margin-bottom:14px"><div class="h3">' + ic('chart')
    + '标签分组进度（' + (d.labels_done || 0) + ' / ' + keys.length + ' 组已完成）</div>' + lb + '</div>'
    + '<div class="card pad"><div class="h3">' + ic('clock') + '运行日志</div>'
    + '<div class="logs" id="logBox">' + (logs || '<div>暂无</div>') + '</div></div>';
  const box = $('logBox');
  if (box) box.scrollTop = box.scrollHeight;
}

/* ---------------- 人工纠错：图片墙 ---------------- */
function frameImgUrl(kind, p) {
  return '/api/frame/' + (kind === 'full' ? 'full' : 'thumb')
    + '?task=' + encodeURIComponent(CUR) + '&file=' + encodeURIComponent(p);
}
function frameVisibleItems() {
  const out = [];
  FW.groups.forEach(g => g.items.forEach(it => {
    if (!FW.deleted.has(it.id) && (FW.scope === 'all' || FW.sel.has(it.id))) out.push(it);
  }));
  return out;
}
function frameWallHtml() {
  const n = frameVisibleItems().length, sn = FW.sel.size;
  const tip = '点缩略图勾选，点下方文件名看大图；全选后可批量删除';
  let h = '<div class="rvtip">' + tip + '</div><div class="rvtools">'
    + '<span class="badge f">视频截帧</span>'
    + '<div class="seg"><button class="' + (FW.scope === 'all' ? 'on' : '')
    + '" onclick="frameSetScope(\'all\')">全部 ' + n + '</button>'
    + '<button class="' + (FW.scope === 'sel' ? 'on' : '')
    + '" onclick="frameSetScope(\'sel\')">只看已选 ' + sn + '</button></div>'
    + '<span class="tiny">已选 <b id="selN" style="color:var(--blue)">' + sn + '</b> 张</span>'
    + '<span style="flex:1"></span>'
    + thumbCtl()
    + '<button class="btn sm" onclick="frameSelAll(true)">全选</button>'
    + '<button class="btn sm" onclick="frameSelAll(false)">取消选择</button>'
    + '<button class="btn sm" onclick="frameExpandAll(true)">全部展开</button>'
    + '<button class="btn sm" onclick="frameExpandAll(false)">全部收起</button>'
    + '<button class="btn sm danger" onclick="frameAskDelete()">' + ic('trash') + '批量删除</button></div>';
  if (!FW.groups.length) {
    return h + '<div class="card pad"><div class="empty">还没有产出图片，任务跑起来之后再来这里看。</div></div>';
  }
  h += FW.groups.map((g, gi) => {
    const items = g.items.filter(it => !FW.deleted.has(it.id)
      && (FW.scope === 'all' || FW.sel.has(it.id)));
    const cards = items.length ? items.map(it =>
      '<div class="rcard fcard' + (FW.sel.has(it.id) ? ' on' : '') + '" data-id="' + esc(it.id) + '" '
      + 'onclick="frameToggleSel(this.dataset.id)">'
      + '<div class="cbx">' + (FW.sel.has(it.id) ? '✓' : '') + '</div>'
      + '<div class="tw"><img loading="lazy" src="' + frameImgUrl('thumb', it.path)
      + '" alt="' + esc(it.name) + '" onerror="imgFail(this)">'
      + '<span class="tbadge">' + esc(it.t) + '</span></div>'
      + '<div class="fmeta" onclick="event.stopPropagation();openFrameLb(this.parentNode.dataset.id)">'
      + '<b>' + esc(it.name) + '</b><i>·</i><span>' + esc(g.label.split('：').pop()) + '</span></div></div>').join('')
      : '<div class="tiny" style="padding:8px 0">这组没有符合条件的图片</div>';
    return '<section class="grp open" data-gi="' + gi + '">'
      + '<div class="gh"><span class="gn">' + esc(g.label) + '</span>'
      + '<span class="gs"><i>' + items.length + ' 张</i><i class="a">已选 '
      + items.filter(it => FW.sel.has(it.id)).length + '</i></span>'
      + '<button class="gpick" onclick="event.stopPropagation();framePickGroup(' + gi + ')">全选本组</button>'
      + '<span class="ar" onclick="frameToggleGroup(this)">▾</span></div>'
      + '<div class="gb"><div class="grid">' + cards + '</div></div></section>';
  }).join('');
  return h;
}
async function loadFrameWall(force) {
  if (!CUR) return;
  if (FW.loaded && FW.taskId === CUR && !force) { renderFrameWall(); return; }
  const pane = $('paneR');
  if (pane) pane.innerHTML = '<div class="empty">正在读取图片…</div>';
  const r = await api('/api/frame/wall?task=' + encodeURIComponent(CUR));
  if (!r.ok) {
    if (pane) pane.innerHTML = '<div class="card pad"><div class="empty">'
      + esc(r.msg || '读不到图片') + '</div></div>';
    return;
  }
  FW.groups = r.groups || [];
  FW.total = r.total || 0;
  FW.outDir = r.out_dir || '';
  FW.interval = r.interval || 10;
  FW.taskId = CUR;
  FW.loaded = true;
  FW.sel.clear(); FW.deleted.clear(); FW.scope = 'all';
  renderFrameWall();
}
function renderFrameWall() {
  const pane = $('paneR');
  if (pane) pane.innerHTML = frameWallHtml();
}
/* 勾选只改已有节点，不重绘内容区：滚动位置、分组折叠状态都不动 */
function frameSyncSel() {
  document.querySelectorAll('#paneR .fcard[data-id]').forEach(card => {
    const on = FW.sel.has(card.dataset.id);
    card.classList.toggle('on', on);
    const cb = card.querySelector('.cbx');
    if (cb) cb.textContent = on ? '✓' : '';
  });
  const sn = $('selN'); if (sn) sn.textContent = FW.sel.size;
  const seg = document.querySelectorAll('#paneR .rvtools .seg button');
  if (seg.length === 2) {
    seg[0].textContent = '全部 ' + frameVisibleItems().length;
    seg[1].textContent = '只看已选 ' + FW.sel.size;
  }
  document.querySelectorAll('#paneR .grp[data-gi]').forEach(sec => {
    const gs = sec.querySelector('.gs');
    if (gs) gs.innerHTML = '<i>' + sec.querySelectorAll('.fcard[data-id]').length
      + ' 张</i><i class="a">已选 ' + sec.querySelectorAll('.fcard.on').length + '</i>';
  });
}
/* 卡片数量会变的操作才重绘，并把滚动位置和折叠状态带回来 */
function frameRefreshWall() {
  const c = $('content'), y = c.scrollTop;
  const closed = Array.from(document.querySelectorAll('#paneR .grp[data-gi]'))
    .filter(g => !g.classList.contains('open')).map(g => g.dataset.gi);
  renderFrameWall();
  closed.forEach(gi => {
    const s = document.querySelector('#paneR .grp[data-gi="' + gi + '"]');
    if (s) s.classList.remove('open');
  });
  c.scrollTop = y;
}
function frameToggleSel(id) {
  if (FW.sel.has(id)) FW.sel.delete(id); else FW.sel.add(id);
  if (FW.scope === 'sel') frameRefreshWall(); else frameSyncSel();
}
function frameSelAll(on) {
  if (on) frameVisibleItems().forEach(it => FW.sel.add(it.id));
  else FW.sel.clear();
  if (FW.scope === 'sel') frameRefreshWall(); else frameSyncSel();
  toast(on ? '已全选 ' + FW.sel.size + ' 张' : '已取消选择');
}
function framePickGroup(gi) {
  const g = FW.groups[gi];
  if (!g) return;
  const ids = g.items.filter(it => !FW.deleted.has(it.id)).map(it => it.id);
  const allOn = ids.length && ids.every(id => FW.sel.has(id));
  ids.forEach(id => { if (allOn) FW.sel.delete(id); else FW.sel.add(id); });
  if (FW.scope === 'sel') frameRefreshWall(); else frameSyncSel();
}
function frameSetScope(s) { FW.scope = s; frameRefreshWall(); }
function frameToggleGroup(el) { const g = el.closest('.grp'); if (g) g.classList.toggle('open'); }
function frameExpandAll(on) {
  document.querySelectorAll('#paneR .grp').forEach(g => g.classList.toggle('open', on));
}
function frameAskDelete() {
  const files = Array.from(FW.sel).filter(id => !FW.deleted.has(id));
  if (!files.length) { toast('还没有勾选图片', true); return; }
  dlg('批量删除图片', '确定删除选中的 ' + files.length + ' 张图片吗？\n'
    + '只删本任务输出目录里的图片，删除后不可恢复，产出清单表会同步更新。', async () => {
    const r = await jpost('/api/frame/delete', { task: CUR, files: files });
    if (!r.ok) { toast(r.msg || '删除失败', true); return; }
    toast('已删除 ' + (r.deleted || 0) + ' 张图片');
    FW.loaded = false;
    FW.manifestLoaded = false;
    await loadFrameWall(true);
  });
}

/* ---------------- 导出：打开文件夹 + 产出清单表 ---------------- */
async function renderFrameExport() {
  const pane = $('paneE');
  if (!pane) return;
  const d = CUR_TASK || {};
  if (!FW.manifestLoaded || FW.taskId !== CUR) {
    const r = await api('/api/frame/manifest?task=' + encodeURIComponent(CUR));
    FW.manifest = (r && r.ok) ? (r.rows || []) : [];
    FW.outDir = (r && r.out_dir) || FW.outDir;
    FW.manifestLoaded = true;
    FW.taskId = CUR;
  }
  const rows = FW.manifest;
  const totalFrames = rows.reduce((a, b) => a + (b.frames || 0), 0);
  const folders = new Set(rows.map(x => x.folder)).size;
  const body = rows.slice(0, 200).map(m =>
    '<tr><td><b>' + esc(m.label) + '</b></td>'
    + '<td><span class="u" title="' + esc(m.url) + '">' + esc(m.url) + '</span></td>'
    + '<td>' + (m.frames || 0) + '</td><td><span class="badge '
    + (m.status_key === 'failed' || m.status_key === 'running' ? 'r'
      : m.status_key === 'partial' || m.status_key === 'cancelled' ? 'a'
      : m.status_key === 'done' ? 'g' : '') + '">' + esc(m.status) + '</span></td>'
    + '<td><span class="fld" title="' + esc(m.folder) + '">' + esc(m.folder) + '</span></td></tr>').join('');
  pane.innerHTML = '<div class="card pad" style="margin-bottom:14px"><div class="h3">'
    + ic('folder') + '产出文件夹</div>'
    + '<div class="filecard"><div class="fileic">' + ic('folder') + '</div>'
    + '<div class="filemeta"><div class="n">' + esc((d.name || CUR) + ' / 输出') + '</div>'
    + '<div class="d">' + esc(FW.outDir || d.out_dir || '') + '</div></div>'
    + '<button class="btn pri" onclick="openDir()">' + ic('folder') + '打开文件夹</button></div>'
    + '<div class="divider"></div><div class="tiny">' + folders + ' 个标签文件夹，共 '
    + totalFrames.toLocaleString() + ' 张图片。清单表已生成在这个文件夹里；'
    + '人工纠错里删除的图片不会出现在文件夹里，清单表也会同步更新。</div></div>'
    + '<div class="card pad" style="margin-bottom:14px"><div class="h3">' + ic('file')
    + '产出清单表</div><div class="ftable-wrap"><table class="ftable"><thead><tr>'
    + '<th>标签名称</th><th>视频链接</th><th>帧数</th><th>状态</th><th>输出文件夹</th>'
    + '</tr></thead><tbody>' + (body || '<tr><td colspan="5" class="tiny">还没有产出记录</td></tr>')
    + '</tbody></table></div>'
    + (rows.length > 200 ? '<div class="tiny" style="margin-top:10px">仅显示前 200 行，完整清单见文件夹里的「产出清单表.xlsx」。</div>' : '')
    + '</div>'
    + '<div class="card pad"><div class="h3">' + ic('chart') + '任务信息</div><div class="kv">'
    + [['任务类型', '视频截帧'], ['任务状态', ST_CN[d.status] || d.status || ''],
       ['处理进度', (d.done || 0) + ' / ' + (d.total || 0) + ' 链接'],
       ['标签组', folders + ' 组'], ['截帧间隔', (FW.interval || 10) + ' 秒 / 帧'],
       ['产出帧数', totalFrames.toLocaleString()],
       ['创建时间', d.created_at || ''], ['结束时间', d.finished_at || '—'],
       ['用时', d.elapsed ? fmtSec(d.elapsed) : '—']]
      .map(x => '<div><div class="k">' + x[0] + '</div><div class="v">' + esc(x[1]) + '</div></div>').join('')
    + '</div></div>';
}

/* ---------------- 灯箱（frame 图片） ---------------- */
function openFrameLb(path) {
  LB_MODE = 'frame';
  LB_ROWS = frameVisibleItems();
  const i = LB_ROWS.findIndex(x => x.id === path);
  if (i < 0) return;
  LB_I = i;
  showLb();
  $('lb').classList.add('on');
}


/* ============================================================
   第五类：图片搜索下载
   ============================================================ */
const CW = { taskId: '', state: null, loaded: false, groups: [], sel: new Set(), loading: false };
const CKW = { sig: '', roles: [] };

function isCrawl() {
  const m = (CUR_TASK && CUR_TASK.mode) || CUR_MODE
    || (TASKS.find(x => x.id === CUR) || {}).mode || '';
  return m === 'crawl';
}

/* ---------------- 新建页 ---------------- */
const KW_ZH = ['官方 角色', 'AI生成', '恶搞', '单人', '立绘'];
const KW_EN = ['official art', 'AI generated', 'meme', 'solo', 'portrait'];
const KW_W = [0.30, 0.20, 0.20, 0.15, 0.15];
const CRAWL_DEMO = [
  '孙悟空 | 龙珠 | Son Goku',
  '艾莎 | 冰雪奇缘 | Elsa',
  '钢铁侠 | 复仇者联盟 | Iron Man'
];

function crawlUploadHtml() {
  const inf = UP_INFO.crawl;
  const flow = flowChips(inf);
  return '<div class="wrap upload-page crawl-page" data-mode="crawl">'
    + '<div class="phead"><div class="ptitle"><div class="pico">' + ic('search') + '</div>'
    + '<div><h1>图片搜索下载' + aiTag('crawl') + '</h1><span class="sub">' + inf.intro + '</span></div></div>'
    + '<div class="right"><button class="btn" onclick="goHome()">' + ic('back') + '返回</button></div></div>'
    + '<div class="card pad flowbox"><div class="h3">' + ic('chart')
    + '运行流程</div>'
    + '<div class="flowline chips">' + flow + '</div>'
    + '</div>'
    + nameBoxHtml()
    + '<div class="card pad" style="margin-bottom:16px"><div class="h3">' + ic('search')
    + ' 角色清单 <span class="tiny" style="font-weight:400">（每行一个：角色名 | 作品名 | 原名）</span></div>'
    + '<textarea class="clist" autocomplete="off" id="crawlRoles" spellcheck="false" oninput="crawlRoleInput()" '
    + 'placeholder="孙悟空 | 龙珠 | Son Goku&#10;艾莎 | 冰雪奇缘 | Elsa&#10;蓝妹妹 | 蓝精灵"></textarea>'
    + '<div class="clcnt"><span id="crawlRoleN"><b>0</b> / 50 角色</span>'
    + '<span class="accpick">每角色数量 <select id="crawlTarget" onchange="crawlTargetChange()">'
    + '<option value="10">10 张</option><option value="20" selected>20 张</option>'
    + '<option value="50">50 张</option><option value="100">100 张</option>'
    + '<option value="200">200 张</option><option value="400">400 张</option>'
    + '<option value="600">600 张</option></select></span></div>'
    + '<div class="engbox"><span class="tiny">搜索引擎：</span>'
    + '<label><input type="checkbox" id="engBaidu" checked onchange="crawlEngChange()"> 百度（中文关键词）</label>'
    + '<label><input type="checkbox" id="engBing" checked onchange="crawlEngChange()"> 必应（角色原名）</label></div>'
    + '<div class="inbar" style="margin-top:12px"><button class="btn sm" onclick="crawlPickTable()">'
    + ic('upload') + '导入表格</button><button class="btn sm" onclick="crawlFillDemo()">填入示例</button>'
    + '<button class="btn sm ghost" onclick="crawlClear()">清空</button>'
    + '<span class="tiny" style="margin-left:8px">表格列名：角色名称 / 作品名称 / 角色原名 / 数量（可选）</span></div></div>'
    + '<div class="card pad" id="kwCard" style="margin-bottom:16px;display:none">'
    + '<div class="h3">' + ic('tags') + '关键词与配额'
    + '<span class="tiny" style="font-weight:400;margin-left:auto">词 / 引擎 / 配额都可改</span></div>'
    + '<div class="kwgrid" id="kwBox"></div></div>'
    + '<div class="actbar"><button class="btn pri" id="btnGo" disabled onclick="startCrawlTask()">'
    + ic('play') + '开始搜索下载</button>'
    + '<span class="tiny" id="goHint">先填角色清单</span></div></div>';
}

function crawlParseRows() {
  const el = $('crawlRoles');
  if (!el) return [];
  const out = [];
  el.value.split(/\r?\n/).forEach(line => {
    const t = line.trim();
    if (!t) return;
    const p = t.split('|').map(x => x.trim());
    if (p[0]) out.push({ name: p[0], work: p[1] || '', native: p[2] || '' });
  });
  return out;
}

function crawlRoleInput() {
  const n = crawlParseRows().length, el = $('crawlRoleN');
  if (el) {
    el.innerHTML = '<b>' + n + '</b> / 50 角色';
    el.parentNode.classList.toggle('over', n > 50);
  }
  const b = $('btnGo');
  if (b) b.disabled = !(n > 0 && n <= 50);
  const h = $('goHint');
  if (h) h.textContent = n === 0 ? '先填角色清单'
    : (n > 50 ? '超过 50 个角色，请分两批' : '确认关键词与配额后开始；一次提交 = 一个任务');
  crawlSyncKw();
}

function crawlFillDemo() {
  const t = $('crawlRoles');
  if (t) { t.value = CRAWL_DEMO.join('\n'); crawlRoleInput(); }
  toast('已填入 3 个角色示例');
}
function crawlClear() {
  const t = $('crawlRoles');
  if (t) { t.value = ''; crawlRoleInput(); }
}
async function crawlPickTable() {
  let r = null;
  try { r = await jpost('/api/pick', {}); } catch (e) { r = null; }
  if (r && r.ok && r.path) { crawlInspect(r.path); return; }
  const inp = $('fileIn');
  inp.value = '';
  inp._crawlMode = true;
  inp.click();
}
async function crawlInspectFile(file) {
  const fd = new FormData();
  fd.append('file', file);
  toast('正在上传…');
  const up = await api('/api/upload', { method: 'POST', body: fd });
  if (!up.ok) { toast(up.msg || '上传失败', true); return; }
  crawlInspect(up.path);
}
async function crawlInspect(path) {
  const r = await jpost('/api/crawl/table', { path: path });
  if (!r.ok) { toast(r.msg || '读不了这个表格', true); return; }
  const t = $('crawlRoles');
  if (t) { t.value = (r.lines || []).join('\n'); crawlRoleInput(); }
  toast('已导入 ' + (r.total || 0) + ' 个角色');
}

/* ---------------- 关键词与配额 ---------------- */
function crawlSplit(total, w) {
  const ws = w || KW_W, n = ws.length;
  if (total <= n) {
    const base = Math.floor(total / n), rem = total % n;
    return ws.map((x, i) => base + (i < rem ? 1 : 0));
  }
  const c = ws.map(x => Math.floor(total * x));
  c[0] += total - c.reduce((a, b) => a + b, 0);
  return c;
}
function crawlGenKw(r, target) {
  const name = r.name, work = r.work, en = r.native || r.name;
  const zh = KW_ZH.map(s => work ? name + ' ' + work + ' ' + s : name + ' ' + s);
  const ek = KW_EN.map(s => en + ' ' + s);
  const half = Math.floor(target / 2);
  const qz = crawlSplit(half), qe = crawlSplit(target - half);
  const out = [];
  zh.forEach((t, i) => out.push({ text: t, eng: 'baidu', quota: qz[i] }));
  ek.forEach((t, i) => out.push({ text: t, eng: 'bing', quota: qe[i] }));
  return out;
}
function crawlEngOn(eng) {
  const el = $(eng === 'baidu' ? 'engBaidu' : 'engBing');
  return el ? el.checked : true;
}
function crawlKwSum(r) {
  return r.kws.reduce((a, k) => a + (crawlEngOn(k.eng) ? (+k.quota || 0) : 0), 0);
}
function crawlSyncKw() {
  const box = $('kwBox');
  if (!box) return;
  const rows = crawlParseRows();
  const sig = rows.map(r => r.name + '|' + r.work + '|' + r.native).join('~~');
  const tEl = $('crawlTarget');
  const target = tEl ? (parseInt(tEl.value, 10) || 20) : 20;
  if (sig !== CKW.sig) {
    const old = {};
    CKW.roles.forEach(r => { old[r.name + '|' + r.work + '|' + r.native] = r; });
    const used = {};
    CKW.roles = rows.map(r => {
      const key = r.name + '|' + r.work + '|' + r.native;
      if (old[key] && !used[key]) { used[key] = 1; return old[key]; }
      return { name: r.name, work: r.work, native: r.native, target: target, kws: crawlGenKw(r, target) };
    });
    CKW.sig = sig;
  }
  crawlRenderKw();
}
function crawlRenderKw() {
  const box = $('kwBox'), card = $('kwCard');
  if (!box) return;
  const roles = CKW.roles;
  if (card) card.style.display = roles.length ? '' : 'none';
  if (!roles.length) { box.innerHTML = ''; return; }
  box.innerHTML = roles.map((r, ri) => {
    const sum = crawlKwSum(r), bad = sum !== r.target;
    return '<div class="kwcard" data-ri="' + ri + '">'
      + '<div class="kwh"><b>' + esc(r.name) + '</b>'
      + '<span class="kw">' + esc(r.work || r.native || '') + '</span>'
      + '<em' + (bad ? ' class="bad"' : '') + ' id="kwsum' + ri + '">合计 ' + sum + ' / ' + r.target + ' 张</em></div>'
      + r.kws.map((k, ki) => crawlKwRow(ri, ki, k)).join('')
      + '<button class="kwadd" onclick="crawlKwAdd(' + ri + ')">+ 关键词</button></div>';
  }).join('');
}
function crawlKwRow(ri, ki, k) {
  const off = !crawlEngOn(k.eng);
  return '<div class="kwrow' + (off ? ' off' : '') + '">'
    + '<input class="kw" autocomplete="off" value="' + esc(k.text) + '" oninput="crawlKwEdit(' + ri + ',' + ki + ',this.value)">'
    + '<select onchange="crawlKwEng(' + ri + ',' + ki + ',this.value)">'
    + '<option value="baidu"' + (k.eng === 'baidu' ? ' selected' : '') + '>百度</option>'
    + '<option value="bing"' + (k.eng === 'bing' ? ' selected' : '') + '>必应</option></select>'
    + '<input class="q" type="number" autocomplete="off" min="0" max="600" value="' + (+k.quota || 0) + '" '
    + 'oninput="crawlKwQuota(' + ri + ',' + ki + ',this.value)">'
    + '<button class="del" title="删除这条" onclick="crawlKwDel(' + ri + ',' + ki + ')">×</button></div>';
}
function crawlKwEdit(ri, ki, v) { CKW.roles[ri].kws[ki].text = v; }
function crawlKwEng(ri, ki, v) {
  CKW.roles[ri].kws[ki].eng = v;
  const card = document.querySelector('.kwcard[data-ri="' + ri + '"]');
  const row = card ? card.querySelectorAll('.kwrow')[ki] : null;
  if (row) row.classList.toggle('off', !crawlEngOn(v));
  crawlKwSumUI(ri);
}
function crawlKwQuota(ri, ki, v) {
  CKW.roles[ri].kws[ki].quota = Math.max(0, parseInt(v, 10) || 0);
  crawlKwSumUI(ri);
}
function crawlKwSumUI(ri) {
  const r = CKW.roles[ri], el = $('kwsum' + ri);
  if (!el || !r) return;
  const sum = crawlKwSum(r);
  el.textContent = '合计 ' + sum + ' / ' + r.target + ' 张';
  el.className = sum !== r.target ? 'bad' : '';
}
function crawlKwDel(ri, ki) { CKW.roles[ri].kws.splice(ki, 1); crawlRenderKw(); }
function crawlKwAdd(ri) {
  const r = CKW.roles[ri];
  const left = Math.max(0, r.target - crawlKwSum(r));
  r.kws.push({ text: '', eng: crawlEngOn('baidu') ? 'baidu' : 'bing', quota: left });
  crawlRenderKw();
}
function crawlEngChange() { crawlRenderKw(); }
function crawlTargetChange() {
  const tEl = $('crawlTarget');
  const target = tEl ? (parseInt(tEl.value, 10) || 20) : 20;
  CKW.roles.forEach(r => { r.target = target; r.kws = crawlGenKw(r, target); });
  crawlRenderKw();
}
async function startCrawlTask() {
  const rows = crawlParseRows();
  if (!rows.length) { toast('角色清单还是空的', true); return; }
  if (rows.length > 50) { toast('最多 50 个角色，请先删减', true); return; }
  crawlSyncKw();
  const engines = { baidu: crawlEngOn('baidu'), bing: crawlEngOn('bing') };
  if (!engines.baidu && !engines.bing) { toast('至少选一个搜索引擎', true); return; }
  const roles = CKW.roles.map(r => ({
    name: r.name, work: r.work, native: r.native, target: r.target,
    kws: r.kws.filter(k => crawlEngOn(k.eng) && (+k.quota || 0) > 0)
      .map(k => ({ text: k.text, eng: k.eng, quota: +k.quota }))
  }));
  for (const r of roles) {
    if (!r.kws.length) { toast('角色「' + r.name + '」没有可用关键词', true); return; }
  }
  const btn = $('btnGo');
  if (btn) btn.disabled = true;
  const name = (($('taskName') || {}).value || '').trim();
  const res = await jpost('/api/start', { mode: 'crawl', name: name, roles: roles, engines: engines });
  if (!res.ok) {
    if (btn) btn.disabled = false;
    toast(res.msg || '建任务失败', true);
    return;
  }
  CKW.sig = ''; CKW.roles = [];
  toast('任务已创建，开始搜索下载');
  CUR_MODE = 'crawl';
  openTask(res.id);
}

/* ---------------- 进度 ---------------- */
async function loadCrawlState() {
  if (!CUR || CW.loading) return;
  CW.loading = true;
  try {
    const r = await api('/api/crawl/state');
    if (r.ok && r.ok !== false) {
      CW.state = r;
      CW.taskId = CUR;
      if (RTAB === 'progress' && isCrawl()) renderCrawlProgress();
    }
  } finally {
    CW.loading = false;
  }
}

function renderCrawlProgress() {
  const pane = $('paneP');
  if (!pane) return;
  const s = CW.state;
  if (!s || CW.taskId !== CUR) {
    pane.innerHTML = '<div class="card pad"><div class="tiny">正在读取任务…</div></div>';
    return;
  }
  const roles = s.roles || [];
  const done = s.done || 0, total = s.total || 0;
  const pct = total ? Math.min(100, Math.round(done * 100 / total)) : 0;
  const failRoles = roles.filter(r => r.done === 0 && (s.status === 'done' || s.status === 'error')).length;
  const doneRoles = roles.filter(r => r.target && r.done >= r.target).length;
  const rows = roles.map(r => {
    const p = r.target ? Math.min(100, Math.round(r.done * 100 / r.target)) : 0;
    const cls = r.done >= r.target && r.target ? 'ok' : (r.done ? 'run' : (s.status === 'done' ? 'bad' : 'run'));
    return '<div class="crow"><span class="cn" title="' + esc(r.name) + '">' + esc(r.name) + '</span>'
      + '<span class="cwork" title="' + esc(r.work) + '">' + esc(r.work || '—') + '</span>'
      + '<span class="cbar"><i style="width:' + p + '%"></i></span>'
      + '<span class="cnum">' + r.done + '/' + r.target + '</span>'
      + '<span class="cst ' + cls + '">' + esc(r.st) + '</span></div>';
  }).join('');
  const logs = (s.logs || []).map(l =>
    '<div class="' + (l.lv === 'err' ? 'err' : l.lv === 'warn' ? 'warn' : l.lv === 'ok' ? 'ok' : '') + '">'
    + esc(l.t) + '</div>').join('');
  pane.innerHTML = '<div class="card pad"><div class="pmeta"><span>' + esc(s.message || '') + '</span>'
    + '<span><b>' + pct + '%</b> · ' + done + ' / ' + total + ' 张</span></div>'
    + '<div class="pbar"><i style="width:' + pct + '%"></i></div>'
    + '</div>'
    + '<div class="stats">'
    + '<div class="stat"><div class="v">' + roles.length + '</div><div class="k">角色数</div></div>'
    + '<div class="stat g"><div class="v">' + doneRoles + '</div><div class="k">已完成角色</div></div>'
    + '<div class="stat c"><div class="v">' + done + '</div><div class="k">已下载图片</div></div>'
    + '<div class="stat r"><div class="v">' + (s.failed || 0) + '</div><div class="k">失败下载</div></div></div>'
    + '<div class="card pad" style="margin-bottom:14px"><div class="h3">' + ic('chart') + '角色进度</div>'
    + (rows || '<div class="tiny">还没有角色</div>') + '</div>'
    + '<div class="card pad"><div class="h3">' + ic('clock') + '运行日志</div><div class="logs">'
    + (logs || '<div>暂无日志</div>') + '</div></div>';
}

/* ---------------- 挑图 ---------------- */
function crawlImgUrl(kind, p) {
  return '/api/crawl/' + (kind === 'full' ? 'full' : 'thumb')
    + '?task=' + encodeURIComponent(CUR) + '&file=' + encodeURIComponent(p);
}
async function loadCrawlWall() {
  if (!CUR) return;
  const r = await api('/api/crawl/wall');
  if (!r.ok) { toast(r.msg || '图片读不到', true); return; }
  CW.groups = r.groups || [];
  CW.loaded = true;
  CW.taskId = CUR;
  CW.sel.clear();
  renderCrawlWall();
}
function renderCrawlWall() {
  const pane = $('paneR');
  if (!pane) return;
  if (!CW.loaded) { pane.innerHTML = '<div class="card pad"><div class="tiny">正在读取图片…</div></div>'; return; }
  if (!CW.groups.length) {
    pane.innerHTML = '<div class="card pad"><div class="tiny">还没有下载到图片</div></div>';
    return;
  }
  let h = '<div class="rvtip">' + ic('alert') + ' 点缩略图勾选，点文件名看大图；勾选后可批量删除</div>'
    + '<div class="rvtools"><span class="badge c">图片搜索下载</span>'
    + '<span class="tiny">已选 <b id="crawlSelN" style="color:var(--crawl-d)">' + CW.sel.size + '</b> 张</span>'
    + '<span style="flex:1"></span>'
    + thumbCtl()
    + '<button class="btn sm" onclick="crawlSelAll(true)">全选</button>'
    + '<button class="btn sm" onclick="crawlSelAll(false)">取消选择</button>'
    + '<button class="btn sm danger" onclick="crawlAskDelete()">' + ic('trash') + '批量删除</button></div>';
  h += CW.groups.map((g, gi) => {
    const cards = g.items.map(it => {
      const on = CW.sel.has(it.id);
      return '<div class="rcard fcard' + (on ? ' on' : '') + '" data-key="' + esc(it.id) + '" '
        + 'onclick="crawlToggleSel(this.dataset.key)">'
        + '<div class="cbx">' + (on ? '✓' : '') + '</div>'
        + '<div class="tw"><img loading="lazy" src="' + crawlImgUrl('thumb', it.path) + '" alt="">'
        + '<span class="tbadge">' + (it.source === 'bing' ? '必应' : '百度') + '</span></div>'
        + '<div class="fmeta" data-path="' + esc(it.path) + '" onclick="event.stopPropagation();openCrawlLb(this.dataset.path)">'
        + '<b>' + esc(it.name) + '</b></div></div>';
    }).join('');
    return '<section class="grp' + (gi < 3 ? ' open' : '') + '" data-cgi="' + gi + '">'
      + '<div class="gh" onclick="this.parentNode.classList.toggle(\'open\')">'
      + '<span class="gn">' + esc(g.role) + '<span class="tiny" style="font-weight:400">'
      + (g.work ? ' · ' + esc(g.work) : '') + '</span></span>'
      + '<span class="gs"><i>' + g.items.length + ' 张</i></span>'
      + '<span class="ar">▾</span></div>'
      + '<div class="gb"><div class="grid">' + cards + '</div></div></section>';
  }).join('');
  pane.innerHTML = h;
}
function crawlToggleSel(key) {
  if (CW.sel.has(key)) CW.sel.delete(key); else CW.sel.add(key);
  const card = document.querySelector('.fcard[data-key="' + key + '"]');
  if (card) {
    const on = CW.sel.has(key);
    card.classList.toggle('on', on);
    const cb = card.querySelector('.cbx');
    if (cb) cb.textContent = on ? '✓' : '';
  }
  const n = $('crawlSelN');
  if (n) n.textContent = CW.sel.size;
}
function crawlSelAll(on) {
  CW.groups.forEach(g => g.items.forEach(it => {
    if (on) CW.sel.add(it.id); else CW.sel.delete(it.id);
  }));
  const y = $('content').scrollTop;
  renderCrawlWall();
  $('content').scrollTop = y;
  toast(on ? '已全选 ' + CW.sel.size + ' 张' : '已取消选择');
}
function crawlAskDelete() {
  const n = CW.sel.size;
  if (!n) { toast('还没有勾选图片', true); return; }
  dlg('批量删除图片', '确定删除选中的 ' + n + ' 张图片吗？\n只删本任务输出目录里的图片，删除后不可恢复。', async () => {
    const files = Array.from(CW.sel);
    const r = await jpost('/api/crawl/delete', { files: files });
    if (!r.ok) { toast(r.msg || '删除失败', true); return; }
    CW.sel.clear();
    await loadCrawlWall();
    loadCrawlState();
    loadTask(false);
    toast('已删除 ' + (r.deleted || 0) + ' 张图片');
  });
}
function openCrawlLb(path) {
  LB_MODE = 'crawl';
  LB_ROWS = [];
  CW.groups.forEach(g => g.items.forEach(it => LB_ROWS.push(it)));
  const i = LB_ROWS.findIndex(x => x.path === path);
  if (i < 0) return;
  LB_I = i;
  showLb();
  $('lb').classList.add('on');
}

/* ---------------- 结果 ---------------- */
function renderCrawlResult() {
  const pane = $('paneE');
  if (!pane) return;
  const s = CW.state;
  if (!s || CW.taskId !== CUR) {
    pane.innerHTML = '<div class="card pad"><div class="tiny">正在读取结果…</div></div>';
    return;
  }
  const roles = s.roles || [];
  const total = s.total || 0, done = s.done || 0;
  const failedRoles = roles.filter(r => r.done === 0);
  const body = roles.map(r =>
    '<tr><td><b>' + esc(r.name) + '</b><div class="r">' + esc(r.work || r.native || '—') + '</div></td>'
    + '<td class="num">' + r.target + '</td><td class="num">' + r.done + '</td>'
    + '<td class="num">' + (r.failed || 0) + '</td>'
    + '<td>' + (r.done ? ('百度 ' + (r.engines.baidu || 0) + ' · 必应 ' + (r.engines.bing || 0)) : '—') + '</td>'
    + '<td' + (r.done === 0 ? ' style="color:var(--red-d)"' : '') + '>' + esc(r.st)
    + (r.note ? '<div class="r">' + esc(r.note) + '</div>' : '') + '</td></tr>').join('');
  pane.innerHTML = '<div class="card pad" style="margin-bottom:14px">'
    + '<div class="h3">' + ic('chart') + '搜索下载结果</div>'
    + '<div class="sumwrap"><table class="sumtable"><thead><tr>'
    + '<th>角色 / 作品</th><th>目标</th><th>已下载</th><th>失败</th><th>来源</th><th>状态</th>'
    + '</tr></thead><tbody>' + body + '</tbody>'
    + '<tfoot><tr><td>合计（' + roles.length + ' 个角色）</td>'
    + '<td class="num">' + total + '</td><td class="num">' + done + '</td>'
    + '<td class="num">' + (s.failed || 0) + '</td><td>—</td>'
    + '<td>' + (failedRoles.length ? failedRoles.length + ' 个角色失败'
        : (done < total ? '未满目标 ' + (total - done) + ' 张' : '全部完成')) + '</td></tr></tfoot></table></div>'
    + '</div>'
    + '<div class="card pad"><div class="h3">' + ic('folder') + '输出</div>'
    + '<div class="filecard"><div class="fileic" style="background:var(--crawl-bg);color:var(--crawl-d)">'
    + ic('folder') + '</div><div class="filemeta"><div class="n">每个角色一个文件夹</div>'
    + '<div class="d">' + esc(s.out_dir || '') + '\\角色名\\角色名_0001.jpg</div></div>'
    + '<button class="btn" onclick="openDir()">' + ic('folder') + '打开文件夹</button></div></div>';
}


/* ============================================================
   从人工评测结果创建 AI 标注任务
   ============================================================ */
const CONV = { mode: 'verify', sel: {}, qty: {}, nameTouched: false };

function convShortLabel(s) {
  const parts = String(s || '').split('：');
  return parts.length > 1 ? parts[parts.length - 1] : s;
}
function convStat(g) {
  let ok = 0, er = 0;
  const items = g.items || [];
  items.forEach(x => { if (x.anno === 'correct') ok++; else if (x.anno === 'error') er++; });
  const hit = g.hit || 0;
  return { ok: ok, err: er, sampled: items.length, unmarked: Math.max(0, hit - ok - er) };
}
function convAvail(g, mode) {
  const s = convStat(g);
  return mode === 'multi' ? s.ok : (s.err + s.unmarked);
}
function convDefaultName() {
  const d = new Date(), p = n => (n < 10 ? '0' : '') + n;
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
    + ' ' + (CONV.mode === 'multi' ? '多角色标注' : '角色IP核验');
}
async function convOpen() {
  if (!AD.loaded || AD.taskId !== CUR) {
    toast('正在读取评测结果…');
    await loadAccState(true);
  }
  if (!AD.groups || !AD.groups.length) {
    toast('这个任务还没有评测数据', true);
    return;
  }
  CONV.sel = {}; CONV.qty = {}; CONV.nameTouched = false; CONV.name = '';
  CONV.mode = 'verify';
  AD.groups.forEach((g, i) => { CONV.sel[i] = true; CONV.qty[i] = 800; });
  $('cvMask').classList.add('on');
  convRender();
}
function convClose() { $('cvMask').classList.remove('on'); }

function convSetMode(m) {
  if (CONV.mode === m) return;
  CONV.mode = m;
  if (!CONV.nameTouched) CONV.name = '';   // 没改过名字就跟着类型走默认名
  convRender();
}
function convTotal() {
  let n = 0;
  (AD.groups || []).forEach((g, i) => {
    if (!CONV.sel[i]) return;
    const av = convAvail(g, CONV.mode);
    n += CONV.mode === 'multi' ? av : Math.min(av, Math.max(0, parseInt(CONV.qty[i], 10) || 0));
  });
  return n;
}
function convUpdateFoot() {
  const multi = CONV.mode === 'multi';
  const box = $('cvFoot');
  if (!box) return;
  const picked = (AD.groups || []).filter((g, i) => CONV.sel[i] && convAvail(g, CONV.mode) > 0).length;
  box.innerHTML = '<div><div class="sumtxt">预计创建 <b>' + convTotal().toLocaleString()
    + '</b> 条 · 已选 <b>' + picked + '</b> 个标签</div>'
    + '<div class="note">' + (multi
      ? '只取标记为「正确」的数据，同一张图在同一 IP 下只保留一次。'
      : '优先取标记为「错误」的，不足再用无标记数据随机补；可用量不足时按实际数量创建。')
    + '</div></div>'
    + '<div class="btns"><button class="btn" onclick="convClose()">取消</button>'
    + '<button class="btn pri" id="cvGo" onclick="convCreate()">' + ic('play') + '创建任务</button></div>';
}
function convRender() {
  const multi = CONV.mode === 'multi';
  const seg = '<div class="cvseg">'
    + '<button class="' + (multi ? '' : 'on') + '" onclick="convSetMode(\'verify\')">'
    + ic('shield') + '角色IP核验</button>'
    + '<button class="' + (multi ? 'on' : '') + '" onclick="convSetMode(\'multi\')">'
    + ic('tags') + '多角色标注</button></div>';

  const sum = '<div class="cvsum"><table><thead><tr>'
    + '<th>标签名称 / 规则号</th><th class="num">命中</th><th class="num">已标</th>'
    + '<th class="num">准确率</th><th class="num">正确</th><th class="num">错误</th>'
    + '<th class="num">无标记</th><th>问题备注</th></tr></thead><tbody>'
    + (AD.groups || []).map(g => {
        const s = convStat(g);
        const ev = s.ok + s.err;
        const pct = ev ? (s.ok * 100 / ev).toFixed(2) + '%' : '—';
        return '<tr><td><b>' + esc(g.label) + '</b><div class="r">' + esc(g.rule) + '</div></td>'
          + '<td class="num">' + (g.hit || 0).toLocaleString() + '</td>'
          + '<td class="num">' + s.sampled + '</td>'
          + '<td class="num pct">' + pct + '</td>'
          + '<td class="num">' + s.ok + '</td>'
          + '<td class="num">' + s.err + '</td>'
          + '<td class="num">' + s.unmarked + '</td>'
          + '<td class="rm" title="' + esc(g.remark || '') + '">'
          + esc(g.remark || (g.done ? '-' : '未完成')) + '</td></tr>';
      }).join('')
    + '</tbody></table></div>';

  const rows = (AD.groups || []).map((g, i) => {
    const s = convStat(g), av = convAvail(g, CONV.mode);
    const on = !!CONV.sel[i] && av > 0;
    const over = !multi && (CONV.qty[i] || 0) > av;
    return '<div class="cvrow' + (on ? '' : ' off') + '" onclick="convToggle(' + i + ')">'
      + '<div class="cb' + (on ? ' on' : '') + '">' + (on ? '✓' : '') + '</div>'
      + '<div class="lab"><b>' + esc(convShortLabel(g.label)) + '</b>'
      + '<i>' + esc(g.label) + '</i></div>'
      + '<span class="avail' + (over ? ' over' : '') + '">可用 ' + av + ' 条'
      + (multi ? '（正确 ' + s.ok + '）'
        : '（错误 ' + s.err + ' + 无标记 ' + s.unmarked + '）' + (over ? ' · 实际取 ' + av : ''))
      + '</span>'
      + (multi ? '' : '<input class="q" type="number" autocomplete="off" min="0" max="' + av + '" value="'
        + (CONV.qty[i] || 0) + '" onclick="event.stopPropagation()" '
        + 'oninput="convQty(' + i + ',this.value)">')
      + '</div>';
  }).join('');

  // 用户改过名字就原样回填，别让重绘把输入冲掉
  const nameVal = CONV.nameTouched ? (CONV.name || '') : convDefaultName();
  $('cvBody').innerHTML = seg
    + '<div class="cvrowline"><span class="lb">任务名称</span>'
    + '<input class="cvname" id="cvName" autocomplete="off" value="' + esc(nameVal) + '" '
    + 'oninput="CONV.nameTouched=true;CONV.name=this.value" placeholder="留空自动命名"></div>'
    + '<div class="cvsec"><b>本次人工评测结果</b></div>'
    + sum
    + '<div class="cvsec" style="margin-top:16px"><b>选择标签</b>'
    + '<span style="margin-left:auto" class="cvctools">'
    + '<a onclick="convAll(true)">全选</a><span>·</span>'
    + '<a onclick="convAll(false)">全不选</a></span></div>'
    + '<div class="cvlist">' + rows + '</div>';
  convUpdateFoot();
}
function convToggle(i) {
  const g = AD.groups[i];
  if (!g) return;
  if (convAvail(g, CONV.mode) <= 0) { toast('这个标签没有可用数据', true); return; }
  CONV.sel[i] = !CONV.sel[i];
  convRender();
}
function convAll(v) {
  (AD.groups || []).forEach((g, i) => {
    CONV.sel[i] = !!v && convAvail(g, CONV.mode) > 0;
  });
  convRender();
}
function convQty(i, v) {
  CONV.qty[i] = Math.max(0, parseInt(v, 10) || 0);
  const row = document.querySelectorAll('.cvrow')[i];
  if (row) {
    const g = AD.groups[i], st = convStat(g), av = convAvail(g, CONV.mode);
    const sp = row.querySelector('.avail');
    const over = CONV.qty[i] > av;
    if (sp) {
      sp.className = 'avail' + (over ? ' over' : '');
      sp.textContent = '可用 ' + av + ' 条（错误 ' + st.err + ' + 无标记 ' + st.unmarked + '）'
        + (over ? ' · 实际取 ' + av : '');
    }
  }
  convUpdateFoot();
}
async function convCreate() {
  const n = convTotal();
  if (!n) { toast('没有可创建的数据', true); return; }
  const picks = [];
  (AD.groups || []).forEach((g, i) => {
    if (!CONV.sel[i] || convAvail(g, CONV.mode) <= 0) return;
    picks.push({ gi: i, count: CONV.mode === 'multi' ? 0 : (CONV.qty[i] || 0) });
  });
  if (!picks.length) { toast('没有可创建的数据', true); return; }
  // 没手动改过名字就不传，交给后端按「日期 + 类型」自动命名（重名会自动加序号）
  const rawName = (($('cvName') || {}).value || '').trim();
  const name = CONV.nameTouched ? rawName : '';
  const btn = $('cvGo');
  if (btn) { btn.disabled = true; btn.textContent = '正在创建…'; }
  const r = await jpost('/api/eval/convert',
    { task: CUR, mode: CONV.mode, name: name, picks: picks });
  if (!r.ok) {
    convUpdateFoot();                     // 重画底部，按钮回到「创建任务」
    if (r.need_key) { openKeyDlg(); return; }
    toast(r.msg || '创建失败', true);
    return;
  }
  convClose();
  toast('已创建「' + r.id + '」· ' + (r.total || 0).toLocaleString() + ' 条，可在左侧任务列表查看');
  loadTasks();
}



/* ---------- 快捷配置模型接口 ---------- */
function openKeyDlg() {
  $('keyMask').classList.add('on');
  api('/api/config').then(c => {
    if (!c) return;
    $('kUrl').value = c.api_url || '';
    $('kModel').value = c.model || '';
    $('kKey').value = '';
    setTimeout(() => { const e = $('kKey'); if (e) e.focus(); }, 80);
  });
}
function closeKeyDlg() { $('keyMask').classList.remove('on'); }
async function saveKeyConfig() {
  const key = (($('kKey') || {}).value || '').trim();
  if (!key) { toast('先把 API Key 填上', true); return; }
  const btn = $('kSave');
  if (btn) btn.disabled = true;
  const r = await jpost('/api/config', {
    api_url: (($('kUrl') || {}).value || '').trim(),
    model: (($('kModel') || {}).value || '').trim(),
    api_key: key
  });
  if (btn) btn.disabled = false;
  if (!r || r.ok === false) { toast((r && r.msg) || '保存失败', true); return; }
  closeKeyDlg();
  toast('已保存，继续创建…');
  convCreate();
}

/* ---------- 与本地服务的连接状态 ---------- */
let HEART_FAILS = 0;
function showOffline(on) {
  let el = $('offlineBar');
  if (!el) {
    if (!on) return;
    el = document.createElement('div');
    el.id = 'offlineBar';
    el.className = 'offline-bar';
    el.innerHTML = '<span>与本地服务的连接已断开，请重新打开软件</span>'
      + '<button onclick="location.reload()">重试</button>';
    document.body.appendChild(el);
  }
  el.classList.toggle('on', !!on);
}

/* ---------------- 启动 ---------------- */
(async function init() {
  thumbApply();
  const qEl = $('q');
  if (qEl) qEl.value = '';       // 浏览器偶尔会恢复上次输入，这里清一下
  $('fileIn').onchange = () => {
    const f = $('fileIn').files && $('fileIn').files[0];
    if (!f) return;
    if ($('fileIn')._crawlMode) { $('fileIn')._crawlMode = false; crawlInspectFile(f); }
    else if ($('fileIn')._frameMode) { $('fileIn')._frameMode = false; frameInspectFile(f); }
    else uploadFile(f);
  };
  await loadTasks();
  // 每次打开都先到首页，不再自动跳进上次的任务
  goHome();
  if (!LIST_POLL) LIST_POLL = setInterval(() => loadTasks(), 6000);
  const beat = () => fetch('/api/status',
    { headers: CUR ? { 'X-Task-Id': encodeURIComponent(CUR) } : {} })
    .then(() => { HEART_FAILS = 0; showOffline(false); })
    .catch(() => { HEART_FAILS += 1; if (HEART_FAILS >= 3) showOffline(true); });
  setInterval(beat, 5000);
  // 切回标签页 / 唤醒屏幕 / 从往返缓存恢复时立刻补一次心跳
  ['visibilitychange', 'focus', 'pageshow'].forEach(ev => {
    window.addEventListener(ev, () => {
      if (ev === 'visibilitychange' && document.hidden) return;
      beat();
    });
  });
  window.addEventListener('beforeunload', () => {
    try { navigator.sendBeacon('/api/bye', new Blob(['{}'], { type: 'application/json' })); } catch (e) {}
  });
})();


/* ============================================================
   第四类任务：人工评测（acc）
   ============================================================ */
var TASK_NAME = '';
var LB_KIND = 'rows';

const AD = {
  loaded: false, taskId: '', stage: '', groups: [], target: 100,
  totals: {}, cur: -1, lb: { gi: 0, i: 0 }, loading: false
};

function isAcc() {
  if (CUR_TASK && CUR_TASK.mode) return CUR_TASK.mode === 'acc';
  const t = TASKS.find(x => x.id === CUR);
  return !!(t && t.mode === 'acc');
}
function todayStr() {
  const d = new Date();
  const p = n => (n < 10 ? '0' + n : '' + n);
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}
function nameBoxHtml() {
  const dv = todayStr() + ' ' + (MODE_CN[UPLOAD_MODE] || '');
  return '<div class="card pad" style="margin-bottom:14px"><div class="h3">' + ic('file') + '任务名称</div>'
    + '<input class="namebox" autocomplete="off" id="taskName" value="' + esc(TASK_NAME || dv) + '" '
    + 'oninput="TASK_NAME=this.value" placeholder="' + esc(dv) + '">'
    + '</div>';
}
function injectNameBox() {
  const w = document.querySelector('#content .wrap');
  if (!w || w.querySelector('#taskName')) return;
  // 统一顺序：标题 → 运行流程 → 任务名称。插在流程卡后面，
  // 不能挂在 phead 上，否则核验/多标注/截帧的流程会被顶到名称下面去。
  const anchor = w.querySelector('.flowbox') || w.querySelector('.phead');
  if (anchor) anchor.insertAdjacentHTML('afterend', nameBoxHtml());
}

/* ---------- 新建页 ---------- */
function accUploadHtml() {
  const inf = UP_INFO.acc;
  const flow = flowChips(inf);
  return '<div class="wrap upload-page acc-page" data-mode="acc">'
    + '<div class="phead"><div class="ptitle"><div class="pico">' + ic('target') + '</div>'
    + '<div><h1>人工评测' + aiTag('acc') + '</h1><span class="sub">' + inf.intro + '</span></div></div>'
    + '<div class="right"><button class="btn" onclick="goHome()">' + ic('back') + '返回</button></div></div>'
    + '<div class="card pad flowbox"><div class="h3">' + ic('chart')
    + '运行流程</div>'
    + '<div class="flowline chips">' + flow + '</div>'
    + '</div>'
    + nameBoxHtml()
    + '<div class="card pad" style="margin-bottom:16px"><div class="h3">' + ic('file')
    + ' 规则清单 <span class="tiny" style="font-weight:400"><span style="margin-left:6px">规则号 Tab 标签名称</span></div>'
    + '<textarea class="accrules" autocomplete="off" id="accRules" spellcheck="false" oninput="accRuleInput()" '
    + 'onkeydown="accTabKey(event)" placeholder="示例：&#10;EA001041002092101	动漫角色：派拉蒙全球：蓝精灵：蓝妹妹&#10;EA001041007090103	动漫角色：万代南梦宫：LoveLive!：高坂穗乃果"></textarea>'
    + '<div class="acccnt"><span id="accRuleN"><b>0</b> / 10 组</span>'
    + '<label class="accks" title="勾选后每组先抽公司为快手的数据，抽不够再抽其他公司">'
    + '<input type="checkbox" id="accKsFirst" autocomplete="off">快手优先</label>'
    + '<span class="accpick">每组抽样 <select id="accTarget">'
    + '<option value="100" selected>100 张</option><option value="200">200 张</option>'
    + '<option value="300">300 张</option><option value="400">400 张</option>'
    + '<option value="500">500 张</option><option value="600">600 张</option></select></span></div>'
    + '</div>'
    + '<div class="steps"><span>新建任务</span><span>›</span><b>人工评测</b><span>›</span><span>选择表格</span></div>'
    + '<div class="drop" id="drop"><div class="di">' + ic('upload') + '</div>'
    + '<b>点击选择表格，或拖到这里</b>'
    + '<span>图片URL / 视频截帧URL / 实验室命中规则集（快手行自动取 cosUrl）</span></div>'
    + '<div id="finfo">' + (SRC ? accFinfoHtml() : '') + '</div>'
    + '<div class="actbar"><button class="btn pri" id="btnGo"' + (SRC ? '' : ' disabled')
    + ' onclick="startTask()">' + ic('play') + '开始评测</button>'
    + '<span class="tiny" id="goHint">' + (SRC ? '' : '先选一个表格') + '</span></div></div>';
}
function accFinfoHtml() {
  const r = SRC || {};
  return '<div class="card pad finfo"><div class="h3">' + ic('file') + esc(r.name || '') + '</div>'
    + '<div class="frow"><span>格式 <b>' + esc(r.fmt || '') + '</b></span>'
    + '<span>数据行 <b>' + (r.total || 0) + '</b></span>'
    + '<span>识别列 <b>图片URL / 视频截帧URL / 命中规则集</b></span></div></div>';
}
function accPairs() {
  const el = $('accRules');
  if (!el) return [];
  const out = [];
  el.value.split(/\r?\n/).forEach(line => {
    const t = line.trim();
    if (!t) return;
    const p = t.split('\t');
    if (p.length >= 2 && p[0].trim() && p.slice(1).join('\t').trim()) {
      out.push({ rule: p[0].trim(), label: p.slice(1).join('\t').trim() });
    }
  });
  return out;
}
function accRuleInput() {
  const n = accPairs().length, el = $('accRuleN');
  if (el) {
    el.innerHTML = '<b>' + n + '</b> / 10 组';
    el.parentNode.classList.toggle('over', n > 10);
  }
  const b = $('btnGo');
  if (b && UPLOAD_MODE === 'acc') b.disabled = !(SRC && n > 0 && n <= 10);
  const h = $('goHint');
  if (h && UPLOAD_MODE === 'acc') {
    h.textContent = !SRC ? '先选一个表格' : (n === 0 ? '规则清单还是空的' : (n > 10 ? '最多 10 组，请删减' : '确认无误后开始，后台抽样'));
  }
}
function accTabKey(e) {
  if (e.key !== 'Tab' || e.ctrlKey || e.altKey || e.metaKey) return;
  e.preventDefault();
  const el = e.target, s = el.selectionStart, t = el.selectionEnd;
  el.value = el.value.slice(0, s) + '\t' + el.value.slice(t);
  el.selectionStart = el.selectionEnd = s + 1;
  accRuleInput();
}

/* ---------- 数据 ---------- */
async function loadAccState(force) {
  if (AD.loading) return;
  if (AD.loaded && AD.groups.length && !force && AD.taskId === CUR) { renderAccReview(); return; }
  AD.loading = true;
  try {
    const d = await api('/api/eval/state');
    if (!d.ok) { toast(d.msg || '读不到评测数据', true); return; }
    AD.loaded = true;
    AD.taskId = CUR;
    AD.stage = d.stage || '';
    AD.groups = d.groups || [];
    AD.target = d.target || 100;
    AD.totals = d.totals || {};
    // 后台还在抽样时拿到的是空数据：过一秒再拉，直到准备完成
    if (!AD.groups.length && d.stage && d.stage !== 'ready' && d.stage !== 'error') {
      clearTimeout(AD.retryTimer);
      AD.retryTimer = setTimeout(function () { loadAccState(true); }, 1000);
    }
    if (AD.cur < 0) {
      const i = AD.groups.findIndex(g => !g.done);
      AD.cur = i >= 0 ? i : (AD.groups.length ? 0 : -1);
    }
    renderAccReview();
  } finally {
    AD.loading = false;
  }
  // 进度页也要跟着更新（准备刚完成时第一次拿到的可能是空数据）
  if (RTAB === 'progress' && AD.groups.length) renderProgress();
}
function accStat(g) {
  let ok = 0, er = 0;
  (g.items || []).forEach(it => { if (it.anno === 'correct') ok++; else if (it.anno === 'error') er++; });
  const ev = ok + er;
  return { ok: ok, er: er, ev: ev, left: (g.items || []).length - ev,
           pct: ev ? (ok * 100 / ev).toFixed(2) : '—' };
}
function accMarked() {
  let n = 0;
  AD.groups.forEach(g => { n += accStat(g).ev; });
  return n;
}
function accSampled() {
  let n = 0;
  AD.groups.forEach(g => { n += (g.items || []).length; });
  return n;
}
function accDoneGroups() {
  return AD.groups.filter(g => g.done).length;
}
function accShort(label) {
  const p = String(label || '').split('：');
  return p[p.length - 1] || String(label || '');
}

/* ---------- 进度页 ---------- */
function renderAccProgress(d, pane) {
  const ev = AD;
  const sampled = d.total || 0, marked = d.done || 0;
  const pct = sampled ? Math.round(marked * 100 / sampled) : 0;
  const preparing = (d.status === 'preparing' || (d.stage === 'parsing' && AD.stage !== 'ready'));
  const probeDone = d.probe_done || 0, probeTotal = d.probe_total || 0;
  const fail = (d.summary || {})['图片失败'] || 0;
  const hit = ev.groups.reduce((a, g) => a + (g.hit || 0), 0);
  let h = '';
  if (preparing) {
    const pp = probeTotal ? Math.round(probeDone * 100 / probeTotal) : 0;
    h += '<div class="card pad" style="margin-bottom:14px"><div class="pmeta">'
      + '<span>后台准备中：解析表格 → 抽样 → 探图</span>'
      + '<span><b>' + pp + '%</b> · 已探 ' + probeDone + ' / ' + (probeTotal || '—') + ' 张</span></div>'
      + '<div class="pbar"><i style="width:' + pp + '%"></i></div>'
      + '<div class="tiny">这一步不调模型，不占模型队列；准备好的图会固定下来，关掉再开不用重抽。</div></div>';
  }
  h += '<div class="stats">'
    + '<div class="stat"><div class="v">' + hit.toLocaleString() + '</div><div class="k">命中行数</div></div>'
    + '<div class="stat o"><div class="v">' + sampled + '</div><div class="k">已抽样</div></div>'
    + '<div class="stat g"><div class="v">' + marked + '</div><div class="k">已标注</div></div>'
    + '<div class="stat a"><div class="v">' + fail + '</div><div class="k">图片探测失败</div></div></div>'
    + '<div class="card pad" style="margin-bottom:14px"><div class="pmeta"><span>标注进度</span>'
    + '<span><b>' + pct + '%</b> · ' + marked + ' / ' + sampled + ' 张 · '
    + accDoneGroups() + ' / ' + AD.groups.length + ' 组完成</span></div>'
    + '<div class="pbar"><i style="width:' + pct + '%"></i></div>'
    + '<div class="tiny">每标一张就写进任务目录，中断不会丢；同一张再点一次可以取消。</div></div>';
  if (AD.groups.length) {
    h += '<div class="card pad"><div class="h3">' + ic('chart') + '分组进度</div>'
      + AD.groups.map(g => {
          const s = accStat(g), p = Math.round(s.ev * 100 / Math.max(1, (g.items || []).length));
          return '<div class="lbrow"><span class="lbname" title="' + esc(g.label) + '">' + esc(g.label) + '</span>'
            + '<span class="lbbar"><i style="width:' + p + '%"></i></span>'
            + '<span class="lbnum">' + s.ev + '/' + (g.items || []).length + '</span>'
            + '<span class="lbstat">' + (g.done ? '准确率 ' + (g.result ? g.result.accuracy : s.pct + '%') : '剩余 ' + s.left) + '</span></div>';
        }).join('') + '</div>';
  }
  pane.innerHTML = h;
  const stale = !AD.loaded || (!AD.groups.length && d.status === 'ready'
    && Date.now() - (AD.lastTry || 0) > 1500);
  if (stale) { AD.lastTry = Date.now(); loadAccState(true); }
}

/* ---------- 标注页 ---------- */
function renderAccReview() {
  const pane = $('paneR');
  if (!pane) return;
  if (!AD.groups.length) {
    pane.innerHTML = '<div class="empty">' + (AD.stage === 'parsing' ? '后台正在抽样，稍等一下…' : '还没有可标注的数据') + '</div>';
    return;
  }
  const marked = accMarked(), sampled = accSampled();
  const tn = $('tabRvN');
  if (tn) { tn.textContent = marked; tn.style.display = 'inline-block'; }
  pane.innerHTML = '<div class="rvtip">' + ic('alert') + ' 点图看大图，按 <b>1</b> 正确 / <b>2</b> 错误；'
    + '整组标完才能「评测完成」</div>'
    + '<div class="rvtools"><div class="seg">'
    + AD.groups.map(g => '<button class="' + (AD.cur === g.gi ? 'on' : '') + '" onclick="accSetGroup(' + g.gi + ')">'
        + (g.gi + 1) + ' ' + esc(accShort(g.label)) + '</button>').join('')
    + '</div><span class="tiny">已标 <b id="accTot">' + marked + '</b> / ' + sampled + ' 张</span>'
    + '<span style="flex:1"></span>'
    + thumbCtl()
    + '<span class="tiny">备注 / 完成在每组底部</span></div>'
    + AD.groups.map(g => accGroupHtml(g)).join('');
}
function accGroupHtml(g) {
  const s = accStat(g), open = AD.cur === g.gi;
  return '<section class="grp acc' + (open ? ' open' : '') + '" data-agi="' + g.gi + '">'
    + '<div class="gh" onclick="accSetGroup(' + g.gi + ')">'
    + '<span class="gn">' + esc(g.label) + '</span>'
    + '<span class="gs"><i>' + (g.items || []).length + ' 张</i>'
    + '<i class="g">正确 ' + s.ok + '</i>'
    + (s.er ? '<i class="r">错误 ' + s.er + '</i>' : '')
    + '<i' + (g.done ? ' class="a"' : '') + '>' + (g.done && g.result ? '准确率 ' + g.result.accuracy : '剩余 ' + s.left + ' 张') + '</i>'
    + '<i>命中 ' + (g.hit || 0) + '</i></span>'
    + '<span class="ar">▾</span></div>'
    + '<div class="gb">' + (open
      ? '<div class="grid">' + (g.items || []).map((it, i) => accCardHtml(g, it, i)).join('') + '</div>'
        + accFooterHtml(g)
      : '') + '</div></section>';
}
function accCardHtml(g, it, i) {
  const cls = it.anno === 'correct' ? ' ok' : it.anno === 'error' ? ' bad' : '';
  return '<div class="rcard acc' + cls + '" data-gi="' + g.gi + '" data-row="' + it.row + '">'
    + '<div class="tw" onclick="accOpenLb(' + g.gi + ',' + i + ')">'
    + '<img loading="lazy" src="/api/thumb?row=' + it.row + '&task=' + encodeURIComponent(CUR) + '" '
    + 'alt="#' + it.row + '" onerror="imgFail(this)">'
    + '<span class="tbadge">#' + it.row + '</span>'
    + '<span class="amark">' + (it.anno === 'correct' ? '✓' : it.anno === 'error' ? '✗' : '') + '</span></div>'
    + '<div class="pick3">'
    + '<button class="g' + (it.anno === 'correct' ? ' on' : '') + '" onclick="accMark(' + g.gi + ',' + it.row + ',\'correct\')">✓ 正确</button>'
    + '<button class="r' + (it.anno === 'error' ? ' on' : '') + '" onclick="accMark(' + g.gi + ',' + it.row + ',\'error\')">✗ 错误</button>'
    + '</div></div>';
}
function accFooterHtml(g) {
  const n = (g.items || []).length;
  if (!n) {
    return '<div class="acc-footer"><div class="acc-empty">'
      + ic('check') + ' 这条规则没有命中数据，已自动视为完成</div>'
      + '<input class="acc-remark" autocomplete="off" placeholder="问题备注（可选）" value="' + esc(g.remark || '') + '" '
      + 'onchange="accRemark(' + g.gi + ',this.value)"></div>';
  }
  const all = (g.items || []).every(x => x.anno);
  return '<div class="acc-footer">'
    + '<input class="acc-remark" autocomplete="off" placeholder="问题备注（可选）" value="' + esc(g.remark || '') + '" '
    + 'onchange="accRemark(' + g.gi + ',this.value)">'
    + '<div class="acc-fbtns">'
    + '<button class="acc-batch ok" onclick="accBatch(' + g.gi + ',\'correct\')">未标注批量正确</button>'
    + '<button class="acc-batch er" onclick="accBatch(' + g.gi + ',\'error\')">未标注批量错误</button>'
    + '<button class="acc-done" id="accDoneBtn-' + g.gi + '" onclick="accFinish(' + g.gi + ')"'
    + (g.done || all ? '' : ' disabled') + '>' + (g.done ? '更新评测结果' : '评测完成') + '</button>'
    + '</div></div>';
}
function accSetGroup(gi) {
  AD.cur = (AD.cur === gi) ? -1 : gi;
  const y = $('content').scrollTop;
  $('content').innerHTML = taskHtml();
  renderHead();
  refreshTab();
  $('content').scrollTop = y;
}
function accUpdateStats() {
  const tot = $('accTot');
  if (tot) tot.textContent = accMarked();
  const tab = $('tabRvN');
  if (tab) { tab.textContent = accMarked(); tab.style.display = 'inline-block'; }
  AD.groups.forEach(g => {
    const btn = $('accDoneBtn-' + g.gi);
    if (btn) {
      const all = (g.items || []).length > 0 && (g.items || []).every(x => x.anno);
      btn.disabled = !g.done && !all;
      btn.textContent = g.done ? '更新评测结果' : '评测完成';
    }
    const sec = document.querySelector('.grp.acc[data-agi="' + g.gi + '"]');
    if (sec) {
      const s = accStat(g), gs = sec.querySelector('.gs');
      if (gs) gs.innerHTML = '<i>' + (g.items || []).length + ' 张</i>'
        + '<i class="g">正确 ' + s.ok + '</i>' + (s.er ? '<i class="r">错误 ' + s.er + '</i>' : '')
        + '<i' + (g.done ? ' class="a"' : '') + '>'
        + (g.done && g.result ? '准确率 ' + g.result.accuracy : '剩余 ' + s.left + ' 张') + '</i>'
        + '<i>命中 ' + (g.hit || 0) + '</i>';
    }
  });
  const t = TASKS.find(x => x.id === CUR);
  if (t) { t.done = accMarked(); t.total = accSampled(); renderPane(); }
}
async function accMark(gi, row, v) {
  const g = AD.groups[gi];
  if (!g) return;
  const it = (g.items || []).find(x => x.row === row);
  if (!it) return;
  const old = it.anno;
  it.anno = (old === v) ? null : v;
  accPaintCard(gi, row);
  accUpdateStats();
  const r = await jpost('/api/eval/mark', { task: CUR, gi: gi, row: row, v: it.anno || 'none' });
  if (!r.ok) {
    it.anno = old;
    accPaintCard(gi, row);
    accUpdateStats();
    toast(r.msg || '保存失败', true);
  }
}
function accPaintCard(gi, row) {
  const card = document.querySelector('.rcard.acc[data-gi="' + gi + '"][data-row="' + row + '"]');
  if (!card) return;
  const g = AD.groups[gi];
  const it = (g.items || []).find(x => x.row === row);
  card.classList.toggle('ok', it && it.anno === 'correct');
  card.classList.toggle('bad', it && it.anno === 'error');
  card.querySelectorAll('.pick3 button').forEach(b => b.classList.remove('on'));
  if (it && it.anno) {
    const b = card.querySelector('.pick3 button.' + (it.anno === 'correct' ? 'g' : 'r'));
    if (b) b.classList.add('on');
  }
  const mk = card.querySelector('.amark');
  if (mk) mk.textContent = it && it.anno === 'correct' ? '✓' : (it && it.anno === 'error' ? '✗' : '');
}
async function accBatch(gi, v) {
  const r = await jpost('/api/eval/batch', { task: CUR, gi: gi, v: v });
  if (!r.ok) { toast(r.msg || '批量标注失败', true); return; }
  if (r.group) AD.groups[gi] = r.group;
  renderAccReview();
  toast('已批量标 ' + (r.count || 0) + ' 张');
}
async function accRemark(gi, text) {
  const r = await jpost('/api/eval/remark', { task: CUR, gi: gi, text: text });
  if (!r.ok) { toast(r.msg || '备注保存失败', true); return; }
  if (AD.groups[gi]) AD.groups[gi].remark = String(text || '').trim();
  toast('备注已保存');
}
async function accFinish(gi) {
  const g = AD.groups[gi];
  if (!g) return;
  const wasDone = !!g.done;
  const r = await jpost('/api/eval/complete', { task: CUR, gi: gi });
  if (!r.ok) { toast(r.msg || '还不能完成', true); return; }
  if (r.group) AD.groups[gi] = r.group;
  else g.done = true;
  if (!wasDone) {
    const next = AD.groups.findIndex(x => !x.done);
    AD.cur = next >= 0 ? next : -1;
  }
  renderAccReview();
  renderHead();
  loadTasks();
  loadTask(false);          // 全部完成后状态要变成「已完成」，这里补拉一次详情
  // 跳到下一个子任务的顶端，接着往下标
  const nextGi = AD.cur;
  if (nextGi >= 0) {
    const sec = document.querySelector('.grp.acc[data-agi="' + nextGi + '"]');
    if (sec) sec.scrollIntoView({ block: 'start', behavior: 'smooth' });
  }
  const acc = (AD.groups[gi].result || {}).accuracy || '';
  toast('「' + accShort(AD.groups[gi].label) + '」' + (wasDone ? '结果已更新' : '评测完成')
    + (acc ? '：准确率 ' + acc : ''));
}

/* ---------- 结果页 ---------- */
function renderAccResult() {
  const pane = $('paneE');
  if (!pane) return;
  if (!AD.loaded) {
    pane.innerHTML = '<div class="empty">正在读取结果…</div>';
    loadAccState();
    return;
  }
  const done = AD.groups.filter(g => g.done);
  let ok = 0, ev2 = 0;
  done.forEach(g => { const s = accStat(g); ok += s.ok; ev2 += s.ev; });
  const all = ev2 ? (ok * 100 / ev2).toFixed(2) : '—';
  const totalHit = AD.groups.reduce((a, g) => a + (g.hit || 0), 0);
  pane.innerHTML = '<div class="card pad" style="margin-bottom:14px">'
    + '<div class="h3 cvh3">' + ic('chart') + '评测结果汇总'
    + '<button class="btn sm pri cvnew" onclick="convOpen()">' + ic('refresh') + '创建 AI 标注任务</button></div>'
    + '<div class="sumwrap"><table class="sumtable"><thead><tr>'
    + '<th>标签名称 / 规则号</th><th>命中数量</th><th>评测数量</th><th>准确率</th><th>问题备注</th>'
    + '</tr></thead><tbody>'
    + AD.groups.map(g => {
        const s = accStat(g);
        return '<tr><td><b>' + esc(g.label) + '</b><div class="r">' + esc(g.rule) + '</div></td>'
          + '<td class="num">' + (g.hit || 0).toLocaleString() + '</td>'
          + '<td class="num">' + (g.done ? (g.items || []).length : s.ev + ' / ' + (g.items || []).length) + '</td>'
          + '<td class="pct' + (g.done && parseFloat(s.pct) < 80 ? ' warn' : '') + '">'
          + (g.done ? (g.result ? g.result.accuracy : s.pct + '%') : '—') + '</td>'
          + '<td>' + esc(g.remark || (g.done ? '-' : '未完成，暂不计入')) + '</td></tr>';
      }).join('')
    + '</tbody><tfoot><tr><td>合计（已完成 ' + done.length + ' 组）</td>'
    + '<td class="num">' + totalHit.toLocaleString() + '</td>'
    + '<td class="num">' + ev2 + '</td><td class="pct">' + all + '%</td><td>—</td></tr></tfoot></table></div>'
    + '</div>'
    + '<div class="card pad" style="margin-bottom:14px"><div class="h3">' + ic('download') + '按需导出</div>'
    + '<div class="filecard" style="margin-bottom:12px"><div class="fileic" style="background:var(--acc-bg);color:var(--acc-d)">'
    + ic('file') + '</div><div class="filemeta"><div class="n">标注明细.xlsx</div>'
    + '<div class="d">逐张明细：规则标识 / 规则名称 / 数据行ID / URL / 标注结果</div></div>'
    + '<button class="btn" onclick="accExport(\'detail\')">' + ic('download') + '下载明细</button></div>'
    + '<div class="filecard"><div class="fileic" style="background:var(--soft2);color:var(--tx2)">'
    + ic('file') + '</div><div class="filemeta"><div class="n">泛化数据包.csv</div>'
    + '<div class="d">已标注数据 + 未抽样的对比库，可直接喂给泛化脚本</div></div>'
    + '<button class="btn" onclick="accExport(\'generalize\')">' + ic('download') + '下载泛化包</button></div>'
    + '</div>'
    + '<div class="card pad"><div class="h3">' + ic('file') + '任务信息</div><div class="kv">'
    + [['任务类型', '人工评测'], ['任务状态', (AD.groups.length && accDoneGroups() === AD.groups.length) ? '已完成' : '待标注'],
       ['抽样档位', '每组 ' + AD.target + ' 张'], ['规则组数', AD.groups.length + ' 组'],
       ['图片探测失败', ((CUR_TASK && (CUR_TASK.summary || {})['图片失败']) || 0) + ' 张（已自动补抽）'],
       ['任务目录', (CUR_TASK && CUR_TASK.out_dir) || '—']]
      .map(x => '<div><div class="k">' + x[0] + '</div><div class="v">' + esc(x[1]) + '</div></div>').join('')
    + '</div></div>';
}
async function accExport(kind) {
  const r = await jpost('/api/eval/export', { task: CUR, kind: kind });
  if (!r.ok) { toast(r.msg || '生成失败', true); return; }
  toast('正在下载 ' + (r.name || ''));
  window.location.href = '/api/eval/download?task=' + encodeURIComponent(CUR) + '&kind=' + kind;
}

/* ---------- 评测灯箱 ---------- */
function accOpenLb(gi, i) {
  LB_KIND = 'acc';
  AD.lb = { gi: gi, i: i };
  accShowLb();
  $('lb').classList.add('on');
}
function accShowLb() {
  const gi = AD.lb.gi, i = AD.lb.i;
  const g = AD.groups[gi];
  if (!g) return;
  const it = (g.items || [])[i];
  if (!it) return;
  $('lbImg').src = '/api/full?row=' + it.row + '&task=' + encodeURIComponent(CUR);
  $('lbTitle').textContent = '#' + it.row + ' · ' + accShort(g.label);
  $('lbIdx').textContent = (i + 1) + ' / ' + (g.items || []).length;
  const st = it.anno === 'correct' ? '正确' : it.anno === 'error' ? '错误' : '未标注';
  $('lbSide').innerHTML = '<div class="k">标签名称</div><div>' + esc(g.label) + '</div>'
    + '<div class="k">规则号</div><div>' + esc(g.rule) + '</div>'
    + '<div class="k">当前判定</div><div style="font-weight:500;color:'
    + (it.anno === 'correct' ? 'var(--green-d)' : it.anno === 'error' ? 'var(--red-d)' : 'var(--tx2)')
    + '">' + st + '</div>'
    + '<div class="k">快捷键</div><div>1 判正确 · 2 判错误<br>← → 翻页 · Esc 关闭</div>';
}
function accLbStep(d) {
  const g = AD.groups[AD.lb.gi];
  if (!g) return;
  AD.lb.i = Math.max(0, Math.min((g.items || []).length - 1, AD.lb.i + d));
  accShowLb();
}
async function accLbMark(v) {
  const gi = AD.lb.gi, i = AD.lb.i;
  const g = AD.groups[gi];
  const it = (g.items || [])[i];
  if (!it) return;
  await accMark(gi, it.row, v);
  if (i < (g.items || []).length - 1) {
    AD.lb.i = i + 1;
    accShowLb();
  } else {
    accShowLb();
    toast('这一组已经到最后一张');
  }
}
