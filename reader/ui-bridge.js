/* B 版界面桥接层：在 app.js 之前加载，负责把 B 版可见元素与原功能 DOM 连起来。
   原 DOM 全部保留在 #legacy-ui（隐藏），本层只做三件事：
   1) B 版按钮 → 触发原 DOM 对应按钮/函数；
   2) 原 DOM 数据 → 镜像到 B 版列表/状态；
   3) B 版视图/侧栏/弹层的显隐与 body.dataset 同步。 */
(function () {
  const $ = s => document.querySelector(s);
  const $$ = s => Array.from(document.querySelectorAll(s));
  const L = s => document.querySelector('#legacy-ui ' + s);

  // 检查更新弹窗和老「更多面板」原本嵌在 #legacy-ui（display:none）里，
  // B 版把整块旧 UI 隐藏后，点「检查更新」只是去掉 .hidden，弹窗仍被祖先
  // 隐藏、尺寸为 0，用户看到的就是「点了没反应」。初始化时把这两块迁到
  // 可见的 #app 下，app.js 里所有 #xxx 的引用照样命中，不用改原逻辑。
  function liftLegacyOverlays() {
    const app = $('#app');
    if (!app) return;
    ['#update-dialog', '#more-sheet'].forEach(sel => {
      const el = $(sel);
      if (el && el.parentElement !== app) app.appendChild(el);
    });
  }
  liftLegacyOverlays();

  function fire(el, type) {
    if (!el) return;
    try { el.dispatchEvent(new Event(type || 'click', { bubbles: true })); }
    catch (e) { el.click && el.click(); }
  }
  function setInput(sel, value, type) {
    const el = L(sel);
    if (!el) return;
    if (el.value !== String(value)) el.value = value;
    fire(el, type || 'change');
  }

  // ---------- 视图：书架 / 阅读 ----------
  function setView(name) {
    document.body.dataset.view = name;
    const lib = $('#v-library'), rd = $('#v-reader');
    if (lib) lib.hidden = name !== 'library';
    if (rd) rd.hidden = name !== 'reader';
    closePane();
  }
  window.bSetView = setView;

  // 进度条拖动：按百分比定位到目录项，点它走原版跳章逻辑。
  function seekChapter(value) {
    const list = L('#toc-list');
    if (!list) return false;
    let items = Array.from(list.querySelectorAll('.list-item[data-ch]'));
    if (!items.length) {
      const tab = L('#side-tabs .tab[data-panel="toc"]');
      if (tab) fire(tab);
      items = Array.from(list.querySelectorAll('.list-item[data-ch]'));
    }
    if (!items.length) return false;
    const idx = Math.max(0, Math.min(items.length - 1, Math.round((Number(value) || 0) / 100 * (items.length - 1))));
    items[idx].click();
    return true;
  }

  // ---------- 侧栏面板 ----------
  function openPane(name) {
    if (!name) return;
    const map = { bookmarks: 'marks', history: 'marks', ai: 'listen', general: 'settings' };
    const paneName = map[name] || name;
    document.body.dataset.pane = paneName;
    // 原版已读黄标/预合成绿线只认 dataset.panel（见 adapters.js marksVisible），
    // B 版之前只写 dataset.pane，导致桌面端黄标永远不显示。这里同步一份。
    document.body.dataset.panel = name;
    document.body.classList.add('pane-open');
    $$('.pane').forEach(p => p.classList.toggle('active', p.dataset.pane === paneName));
    // 每次从导航进书签面板，回到「书签」分段（阅读记录由分段按钮自行切入）
    if (paneName === 'marks') {
      const seg = $('#marks-seg');
      if (seg) Array.from(seg.children).forEach(x => x.classList.toggle('active', x.dataset.v === 'bm'));
      const bm = $('#marks-bm'), hist = $('#marks-hist');
      if (bm) bm.hidden = false;
      if (hist) hist.hidden = true;
    }
    // 同步原 app.js 的面板状态，保证它的数据刷新/高亮逻辑照常跑
    const tab = L('#side-tabs .tab[data-panel="' + name + '"]');
    if (tab) fire(tab);
    // 手机端原逻辑还要设 mobileView
    if (window.matchMedia && (matchMedia('(max-width:760px)').matches || matchMedia('(max-height:520px)').matches)) {
      document.body.dataset.mobileView = 'panel';
    }
  }
  function closePane() {
    document.body.classList.remove('pane-open');
    delete document.body.dataset.pane;
    // 不能删 dataset.panel：原版已读黄标/预合成绿线靠它判可见，
    // 每次进正文 setView('reader') 都 closePane，删掉后黄标永远不显示。
    // 真正离开朗读面板由原版 tab('reader'/'library') 负责改 panel。
    $$('.pane').forEach(p => p.classList.remove('active'));
  }
  window.bOpenPane = openPane;
  window.bClosePane = closePane;

  // ---------- 弹层 ----------
  // 与 B 版预览一致：弹层贴着触发按钮的右缘往下展开（右上角按钮自然从右侧出现），
  // 空间不够时翻到按钮上方；之前只 hidden=false，没写坐标，弹层掉在默认静态位置（左边）。
  function openPop(id, anchor) {
    closePane();
    const p = typeof id === 'string' && id.charAt(0) === '#' ? document.querySelector(id) : document.getElementById(id);
    if (!p) return;
    p.hidden = false;
    const phone = !!(window.matchMedia && (matchMedia('(max-width:760px)').matches || matchMedia('(max-height:520px)').matches));
    if (!anchor || !anchor.getBoundingClientRect || (phone && !p.classList.contains('menu'))) return;
    const r = anchor.getBoundingClientRect();
    const w = p.offsetWidth, h = p.offsetHeight;
    let left = Math.min(window.innerWidth - w - 10, Math.max(10, r.right - w));
    let top = r.bottom + 8;
    if (top + h > window.innerHeight - 10) top = Math.max(10, r.top - h - 8);
    p.style.left = left + 'px';
    p.style.top = top + 'px';
  }
  function closePops() { $$('.pop').forEach(p => { p.hidden = true; }); }
  window.bClosePops = closePops;

  function bindReady() {
    // 导航：书架
    $$('.rail-btn[data-go="library"], .tabbar [data-tab="library"]').forEach(b => {
      b.addEventListener('click', () => { setView('library'); const t = L('#bottom-nav [data-panel="library"]'); if (t) fire(t); });
    });
    // 侧栏：目录 / 书签 / 听书 / 设置
    $$('.rail-btn[data-pane], .phone-tools [data-pane], .tabbar [data-tab="listen"], .tabbar [data-tab="settings"]').forEach(b => {
      b.addEventListener('click', () => {
        let name = b.dataset.pane;
        if (!name && b.dataset.tab) name = b.dataset.tab === 'listen' ? 'ai' : 'general';
        if (name === 'settings') name = 'general';
        if (name === 'marks') name = 'bookmarks';
        openPane(name);
      });
    });
    $$('.pane-close').forEach(b => b.addEventListener('click', closePane));
    $('#scrim') && $('#scrim').addEventListener('click', closePane);

    // 阅读器顶栏 / 底栏
    $('#back') && $('#back').addEventListener('click', () => {
      setView('library');
      const t = L('#bottom-nav [data-panel="library"]'); if (t) fire(t);
    });
    $('#ch-prev') && $('#ch-prev').addEventListener('click', () => fire(L('#btn-prev-chapter')));
    $('#ch-next') && $('#ch-next').addEventListener('click', () => fire(L('#btn-next-chapter')));
    // 进度条拖动：直接复用原版目录项的跳章逻辑（item.onclick 内部是 adapter.goToChapter）。
    // 之前只调了一个测试函数，拖了完全不跳，这里接回真实行为。
    let seekTimer = null;
    $('#prog') && $('#prog').addEventListener('input', e => {
      const v = e.target.value;
      clearTimeout(seekTimer);
      seekTimer = setTimeout(() => seekChapter(v), 110);
    });

    // 书页点击区：交给原适配器的翻页逻辑
    $('#tap-l') && $('#tap-l').addEventListener('click', () => fire(L('#btn-prev-page')));
    $('#tap-r') && $('#tap-r').addEventListener('click', () => fire(L('#btn-next-page')));
    $('#tap-c') && $('#tap-c').addEventListener('click', () => document.body.classList.toggle('chrome-on'));
    // .tap 是覆盖在书页上的透明按钮，滚轮/触摸落在它上面不会冒泡到 #viewport，
    // 原版的滚轮翻页和左右滑翻页都绑在 #viewport 上，所以整体转发一遍。
    $$('.tap').forEach(el => {
      el.addEventListener('wheel', e => {
        if (e.ctrlKey || Math.abs(e.deltaX) > Math.abs(e.deltaY) || !e.deltaY) return;
        if (document.body.dataset.readerMode === 'scroll' || document.body.dataset.mode === 'scroll') return;
        e.preventDefault();
        if (window.readerWheelTurn) window.readerWheelTurn(e.deltaY > 0 ? 1 : -1);
      }, { passive: false });
      let sx = null, sy = null;
      el.addEventListener('touchstart', e => {
        const t = e.touches[0];
        if (t) { sx = t.clientX; sy = t.clientY; }
      }, { passive: true });
      el.addEventListener('touchend', e => {
        if (sx == null) return;
        const t = e.changedTouches[0];
        const dx = t ? t.clientX - sx : 0, dy = t ? t.clientY - sy : 0;
        sx = sy = null;
        if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.3) return;
        fire(L(dx < 0 ? '#btn-next-page' : '#btn-prev-page'));
      }, { passive: true });
    });
    $('#edge-l') && $('#edge-l').addEventListener('click', () => fire(L('#btn-prev-page')));
    $('#edge-r') && $('#edge-r').addEventListener('click', () => fire(L('#btn-next-page')));
    $('#tip-ok') && $('#tip-ok').addEventListener('click', () => { $('#first-tip').hidden = true; });

    // 搜索
    $('#btn-search') && $('#btn-search').addEventListener('click', () => {
      closePops(); const s = $('#searchbox'); if (s) { s.hidden = false; setTimeout(() => $('#in-search') && $('#in-search').focus(), 0); }
    });
    $('#r-search') && $('#r-search').addEventListener('click', () => {
      closePops(); const s = $('#searchbox'); if (s) { s.hidden = false; setTimeout(() => $('#in-search') && $('#in-search').focus(), 0); }
    });
    $('#search-x') && $('#search-x').addEventListener('click', () => { $('#searchbox').hidden = true; });
    $('#in-search') && $('#in-search').addEventListener('input', e => setInput('#inbook-search', e.target.value, 'input'));
    $('#lib-search') && $('#lib-search').addEventListener('input', e => setInput('#book-search', e.target.value, 'input'));

    // 通知
    $$('.bell-btn').forEach(b => b.addEventListener('click', () => {
      openPop('#pop-bell', b);
      mirrorInfo();
      fire(L('#btn-info'));
    }));
    $('#bell-clear') && $('#bell-clear').addEventListener('click', () => fire(L('#btn-info-clear')));
    $('#bell-copy') && $('#bell-copy').addEventListener('click', () => fire(L('#btn-info-copy-all')));

    // 外观
    function showLook(e) { openPop('#pop-look', e && e.currentTarget); syncLookControls(); }
    $('#r-look') && $('#r-look').addEventListener('click', showLook);
    $('#p-look') && $('#p-look').addEventListener('click', showLook);
    $('#open-look-2') && $('#open-look-2').addEventListener('click', showLook);
    $('#look-reset') && $('#look-reset').addEventListener('click', () => fire(L('#btn-reset-settings')));

    // 更多菜单
    $('#r-more') && $('#r-more').addEventListener('click', e => openPop('#pop-more', e.currentTarget));
    $('#m-bm') && $('#m-bm').addEventListener('click', () => fire(L('#btn-add-bookmark')));
    $('#m-copy-p') && $('#m-copy-p').addEventListener('click', () => fire(L('#copy-menu-visible')));
    $('#m-copy-c') && $('#m-copy-c').addEventListener('click', () => fire(L('#copy-menu-chapter')));
    $('#m-fit') && $('#m-fit').addEventListener('click', () => fire(L('#btn-fit-window')));
    $('#m-rename') && $('#m-rename').addEventListener('click', () => {
      const list = L('#book-list .list-item.active');
      const btn = list && list.querySelector('.item-action:last-child');
      if (btn) fire(btn);
    });

    // 导入
    $('#import') && $('#import').addEventListener('click', () => fire(L('#file-input')));
    $('#import-2') && $('#import-2').addEventListener('click', () => fire(L('#file-input')));
    $('#from-pc') && $('#from-pc').addEventListener('click', () => openPane('settings'));

    // 继续阅读卡片
    $('#cont-read') && $('#cont-read').addEventListener('click', () => {
      const item = L('#book-list .list-item.active') || L('#book-list .list-item');
      if (item) fire(item);
      setView('reader');
    });
    $('#cont-listen') && $('#cont-listen').addEventListener('click', () => {
      const item = L('#book-list .list-item.active') || L('#book-list .list-item');
      if (item) fire(item);
      openPane('ai');
    });

    // 排序 / 分段控件：只切 B 版外观（原排序未暴露可调用接口，保留视觉一致）
    $$('.seg button').forEach(b => b.addEventListener('click', () => {
      const seg = b.parentElement;
      Array.from(seg.children).forEach(x => x.classList.toggle('active', x === b));
    }));

    // 书签面板的「书签 / 阅读记录」分段：切高亮之外还要切内容区，并在首次
    // 切到阅读记录时触发原版 history 页渲染 + 镜像，否则列表一直是空的。
    const marksSeg = $('#marks-seg');
    if (marksSeg) {
      marksSeg.addEventListener('click', e => {
        const b = e.target.closest('button[data-v]');
        if (!b) return;
        const v = b.dataset.v;
        const bm = $('#marks-bm'), hist = $('#marks-hist');
        if (bm) bm.hidden = v !== 'bm';
        if (hist) hist.hidden = v !== 'hist';
        if (v === 'hist') {
          // app.js 的 tab onclick 绑在 #side-tabs 上，点它会跑 showPanel('history')
          // → renderHistory() 填 #history-list，随后 MutationObserver 自动镜像到 #hist-list。
          const tab = L('#side-tabs .tab[data-panel="history"]');
          if (tab) fire(tab);
          // 兜底：即使 tab 绑定时机未到，也主动镜像一次已有记录。
          setTimeout(() => { try { window.bMirrorLists && window.bMirrorLists(); } catch (_) {} }, 30);
        }
      });
    }

    // 朗读控制
    $('#pl-play') && $('#pl-play').addEventListener('click', () => fire(L('#tts-playpause')));
    $('#mini-play') && $('#mini-play').addEventListener('click', () => fire(L('#tts-playpause')));
    $('#pl-prev') && $('#pl-prev').addEventListener('click', () => fire(L('#tts-prev')));
    $('#pl-next') && $('#pl-next').addEventListener('click', () => fire(L('#tts-next')));
    $('#mini-open') && $('#mini-open').addEventListener('click', () => openPane('ai'));
    $('#only-ch') && $('#only-ch').addEventListener('change', e => setInput('#set-only-chapter', e.target.checked, 'change'));
    $('#voice-row') && $('#voice-row').addEventListener('click', () => { const v = $('#voice-list'); if (v) v.hidden = !v.hidden; });
    $('#unread-from') && $('#unread-from').addEventListener('click', () => fire(L('#btn-unread-after')));
    $('#open-models') && $('#open-models').addEventListener('click', () => fire(L('#btn-model-manager')));
    $('#open-tasks') && $('#open-tasks').addEventListener('click', () => fire(L('#btn-service-manager')));
    $('#speed-chips') && $$('#speed-chips button').forEach(b => b.addEventListener('click', () => {
      $$('#speed-chips button').forEach(x => x.classList.toggle('active', x === b));
      if (window.readerSetRate) window.readerSetRate(Math.round(Number(b.dataset.r) * 100));
    }));
    $('#engine') && $('#engine').addEventListener('change', e => {
      setInput('#set-tts-engine', e.target.value, 'change');
      // 原版 change 会 refreshVoices 重填音色下拉；等它填完再重镜像到 B 版列表。
      voiceSig = '';
      setTimeout(() => { try { syncVoiceList(); } catch (err) {} }, 120);
    });
    $('#rate') && $('#rate').addEventListener('input', e => setInput('#set-rate', e.target.value, 'input'));
    $('#pitch') && $('#pitch').addEventListener('input', e => setInput('#set-pitch', e.target.value, 'input'));

    // 离线语音
    $('#pick-all') && $('#pick-all').addEventListener('click', () => fire(L('#btn-chapter-all')));
    $('#pick-from') && $('#pick-from').addEventListener('click', () => fire(L('#btn-chapter-fromcur')));
    $('#pick-none') && $('#pick-none').addEventListener('click', () => fire(L('#btn-chapter-none')));
    $('#off-start') && $('#off-start').addEventListener('click', () => fire(L('#btn-prebuilt-start')));
    $('#off-cancel') && $('#off-cancel').addEventListener('click', () => fire(L('#btn-prebuilt-cancel')));
    $('#off-dl') && $('#off-dl').addEventListener('click', () => fire(L('#btn-prebuilt-download')));
    $('#off-del') && $('#off-del').addEventListener('click', () => fire(L('#btn-prebuilt-delete')));

    // 设置
    $('#sync-now') && $('#sync-now').addEventListener('click', () => fire(L('#btn-sync-now')));
    $('#copy-addr') && $('#copy-addr').addEventListener('click', () => fire(L('#btn-sync-copy')));
    $('#open-muted') && $('#open-muted').addEventListener('click', () => fire(L('#btn-info-blocks')));
    // 更新弹窗/更多面板已从 #legacy-ui 迁到 #app，这里必须全局找按钮，
    // 用 L() 会落空，表现就是点「检查更新」没反应。
    $('#check-update') && $('#check-update').addEventListener('click', () => fire($('#btn-app-update')));
    $('#restart') && $('#restart').addEventListener('click', () => fire(L('#btn-restart-app')));
    $('#remote-row') && $('#remote-row').addEventListener('click', () => { const r = $('#b-remote-list'); if (r) r.hidden = !r.hidden; });

    // 外观控件：主题 / 字号 / 字体 / 行距 / 页数
    $$('#themes button').forEach(b => b.addEventListener('click', () => {
      $$('#themes button').forEach(x => x.classList.toggle('active', x === b));
      document.body.dataset.theme = b.dataset.t;
      setInput('#set-theme', b.dataset.t, 'change');
    }));
    $('#fs-dn') && $('#fs-dn').addEventListener('click', () => stepFont(-1));
    $('#fs-up') && $('#fs-up').addEventListener('click', () => stepFont(1));
    $$('#font-seg button').forEach(b => b.addEventListener('click', () => {
      $$('#font-seg button').forEach(x => x.classList.toggle('active', x === b));
      document.body.dataset.font = b.dataset.v;
      setInput('#set-font', b.dataset.v, 'change');
    }));
    $$('#lh-seg button').forEach(b => b.addEventListener('click', () => {
      $$('#lh-seg button').forEach(x => x.classList.toggle('active', x === b));
      const map = { '1.5': 20, '1.75': 26, '2.1': 34 };
      setInput('#set-line', map[b.dataset.v] || 26, 'input');
    }));
    $$('[data-bind="mode"] button').forEach(b => b.addEventListener('click', () => {
      $$('[data-bind="mode"] button').forEach(x => x.classList.toggle('active', x === b));
      document.body.dataset.mode = b.dataset.v;
      document.body.dataset.readerMode = b.dataset.v;
      setInput('#set-mode', b.dataset.v, 'change');
    }));
    $('#pg') && $('#pg').addEventListener('input', e => {
      $('#pg-o').textContent = e.target.value;
      setInput('#set-para', e.target.value, 'input');
    });
    $('#mg') && $('#mg').addEventListener('input', e => {
      $('#mg-o').textContent = e.target.value;
      setInput('#set-margin', e.target.value, 'input');
    });

    // 点任意处关闭弹层（菜单内部点击不关）
    document.addEventListener('click', e => {
      if (e.target.closest('.pop')) return;
      if (e.target.closest('.icon-btn, .btn, .rail-btn, .tabbar button, .phone-tools button, #r-more, #btn-search')) return;
      closePops();
    });
  }

  function stepFont(delta) {
    const cur = Number(($('#fs-o') && $('#fs-o').textContent) || 18);
    const next = Math.max(14, Math.min(34, cur + delta));
    if ($('#fs-o')) $('#fs-o').textContent = next;
    setInput('#set-size', next, 'input');
  }
  window.bStepFont = stepFont;

  // 外观控件初值：从原 DOM 读回来
  function syncLookControls() {
    const theme = document.body.dataset.theme || 'dark';
    $$('#themes button').forEach(b => b.classList.toggle('active', b.dataset.t === theme));
    const font = document.body.dataset.font || 'system';
    $$('#font-seg button').forEach(b => b.classList.toggle('active', b.dataset.v === font));
    const size = L('#set-size');
    if (size && $('#fs-o')) $('#fs-o').textContent = size.value || 18;
    const para = L('#set-para'); if (para && $('#pg')) { $('#pg').value = para.value; $('#pg-o').textContent = para.value; }
    const margin = L('#set-margin'); if (margin && $('#mg')) { $('#mg').value = margin.value; $('#mg-o').textContent = margin.value; }
    const mode = document.body.dataset.mode || 'page';
    $$('[data-bind="mode"] button').forEach(b => b.classList.toggle('active', b.dataset.v === mode));
  }

  // ---------- 数据镜像：原 DOM → B 版 ----------
  function mirrorInto(srcSel, dstSel, transform) {
    const src = L(srcSel), dst = $(dstSel);
    if (!src || !dst) return;
    dst.innerHTML = '';
    Array.from(src.children || []).forEach((child, i) => {
      const node = transform ? transform(child, i) : child.cloneNode(true);
      if (node) dst.appendChild(node);
    });
  }
  function buildBookCard(src, i) {
    if (!src.classList || !src.classList.contains('list-item')) return cloneWithClick(src, 'hint');
    const t = src.querySelector('.item-title');
    const sub = src.querySelector('.item-sub');
    const name = t ? t.textContent || '' : '';
    const meta = sub ? sub.textContent || '' : '';
    const actions = Array.from(src.querySelectorAll('.item-action'));
    let h = 0; for (let k = 0; k < name.length; k++) h = (h * 31 + name.charCodeAt(k)) % 360;
    const card = document.createElement('div');
    card.className = 'book' + (src.classList.contains('active') ? ' current' : '');
    card.innerHTML =
      '<div class="cover"><div class="cover-t"></div><div class="cover-a"></div><div class="cover-type"></div></div>' +
      '<div class="book-meta"><div class="book-name"></div><div class="book-prog"></div></div>';
    const cover = card.querySelector('.cover');
    cover.style.background = 'linear-gradient(150deg, hsl(' + h + ' 46% 46%), hsl(' + ((h + 42) % 360) + ' 44% 23%))';
    card.querySelector('.cover-t').textContent = name.slice(0, 18);
    card.querySelector('.cover-a').textContent = '';
    card.querySelector('.cover-type').textContent = (meta.split(' · ')[0] || 'BOOK').toUpperCase();
    card.querySelector('.book-name').textContent = name;
    card.querySelector('.book-prog').textContent = meta.split(' · ').slice(1).join(' · ') || meta;
    // 探测/改名按钮放在封面右下角（预览版 B 的做法）
    actions.forEach((a, j) => {
      const btn = document.createElement('button');
      btn.className = 'item-action b-card-action';
      btn.textContent = a.textContent || '';
      btn.title = a.title || '';
      btn.addEventListener('click', e => { e.stopPropagation(); fire(a); });
      cover.appendChild(btn);
    });
    card.addEventListener('click', e => {
      if (e.target.closest('.b-card-action')) return;
      fire(src);
    });
    return card;
  }

  function cloneWithClick(src, cls) {
    const n = src.cloneNode(true);
    n.classList.add(cls);
    n.addEventListener('click', e => {
      if (e.target.closest('.item-action')) return; // 让按钮自己处理
      fire(src);
    });
    Array.from(n.querySelectorAll('.item-action')).forEach((btn, i) => {
      const origin = src.querySelectorAll('.item-action')[i];
      if (!origin) return;
      btn.addEventListener('click', e => { e.stopPropagation(); fire(origin); });
    });
    return n;
  }
  function mirrorLists() {
    mirrorInto('#book-list', '#grid', (src, i) => buildBookCard(src, i));
    // 空书架：显示 B 版欢迎页，隐藏继续阅读卡片
    const books = L('#book-list');
    const readable = books && Array.from(books.children || []).some(x => x.classList && x.classList.contains('list-item'));
    const has = $('#lib-has'), empty = $('#lib-empty');
    if (has) has.hidden = !readable;
    if (empty) empty.hidden = !!readable;
    if (readable) mirrorContinue();
    mirrorInto('#toc-list', '#toc', src => cloneWithClick(src, 'toc-item'));
    mirrorInto('#bookmark-list', '#bm-list', src => cloneWithClick(src, 'card-item'));
    mirrorInto('#history-list', '#hist-list', src => cloneWithClick(src, 'card-item'));
    mirrorInto('#remote-list', '#b-remote-list', src => cloneWithClick(src, 'card-item'));
    mirrorInto('#search-results', '#results', src => cloneWithClick(src, 'res'));
  }
  window.bMirrorLists = mirrorLists;

  function mirrorContinue() {
    const active = L('#book-list .list-item.active') || L('#book-list .list-item');
    if (!active) return;
    const title = active.querySelector('.item-title');
    const sub = active.querySelector('.item-sub');
    if (title && $('#cont-title')) $('#cont-title').textContent = title.textContent || '';
    if (sub && $('#cont-sub')) $('#cont-sub').textContent = sub.textContent || '';
    if (title && $('#cont-cover')) $('#cont-cover').textContent = (title.textContent || '').slice(0, 6);
    // 封面强调色按书名取一个稳定的渐变
    if ($('#cont-cover')) {
      const name = title ? title.textContent : '';
      let h = 0; for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) % 360;
      $('#cont-cover').style.background = 'linear-gradient(150deg, hsl(' + h + ' 45% 42%), hsl(' + ((h + 40) % 360) + ' 40% 24%))';
    }
  }

  function mirrorInfo() {
    const src = L('#info-list'), dst = $('#notes');
    if (!src || !dst) return;
    dst.innerHTML = '';
    Array.from(src.children || []).forEach(ch => {
      const n = ch.cloneNode(true);
      n.classList.add('nt');
      dst.appendChild(n);
    });
  }

  function mirrorStatus() {
    const title = L('#book-title');
    if (title && $('#rt-book')) $('#rt-book').textContent = title.textContent || '';
    const loc = L('#location-label');
    const locText = loc ? (loc.textContent || '') : '';
    // 原位置栏是「第 X 章 · Y/Z 页」，B 版顶部只放章号、底部只放页码，
    // 之前两处都写整串，看着像套了两套阅读器。
    const parts = locText.split(' · ');
    const chapterText = parts[0] || '';
    const pageText = parts.length > 1 ? parts.slice(1).join(' · ') : locText;
    if ($('#rt-ch')) $('#rt-ch').textContent = chapterText;
    if ($('#prog-label')) $('#prog-label').textContent = pageText;
    const activity = L('#ai-activity-text');
    if (activity && $('#pl-line')) $('#pl-line').textContent = activity.textContent || '';
    if (activity && $('#mini-line')) $('#mini-line').textContent = activity.textContent || '';
    const dot = L('#ai-activity-dot');
    if (dot && $('#pl-dot')) {
      $('#pl-dot').className = 'dot ' + (dot.classList.contains('busy') ? 'busy' : dot.classList.contains('ok') ? 'ok' : '');
    }
    const play = L('#tts-playpause');
    if (play && $('#pl-play use')) {
      const use = play.querySelector('.js-playico use');
      $('#pl-play use').setAttribute('href', use && use.getAttribute('href') === '#i-pause' ? '#g-pause' : '#g-play');
    }
    const rate = L('#playback-rate-val');
    if (rate) {
      const txt = rate.textContent || '1.0x';
      if ($('#mini-voice')) $('#mini-voice').textContent = (($('#pl-voice-chip') && $('#pl-voice-chip').textContent) || '默认音色') + ' · ' + txt;
      $$('#speed-chips button').forEach(b => b.classList.toggle('active', (b.textContent || '').replace(/\s/g, '') === txt.replace(/\s/g, '')));
    }
    const page = $('#prog-label');
    if (page && $('#paper')) $('#paper').dataset.page = page.textContent || '';
    // 进度条 value 跟着当前章走：拖动后原版跳章，页码变了但滑块没回写，
    // 看着像「能拖但左边没反应」。按目录项当前位置折算成百分比。
    const progEl = $('#prog');
    if (progEl && document.activeElement !== progEl) {
      const toc = L('#toc-list');
      const items = toc && Array.from(toc.querySelectorAll('.list-item[data-ch]')) || [];
      const cur = items.findIndex(x => x.classList.contains('active'));
      if (items.length > 1 && cur >= 0) progEl.value = String(Math.round(cur / (items.length - 1) * 100));
    }
    syncVoiceList();
  }
  window.bMirrorStatus = mirrorStatus;

  // B 版听书面板的「声音」列表：镜像原版 #set-tts-voice 的选项并接回 change，
  // 之前那个列表是静态空的，点开什么都没有。
  let voiceSig = '';
  function syncVoiceList() {
    const src = L('#set-tts-voice'), dst = $('#voice-list');
    if (!src || !dst) return;
    const opts = Array.from(src.options || []);
    const sig = opts.map(o => o.value + '|' + o.textContent + '|' + (o.dataset.group || '')).join(',') + '@' + src.value;
    if (sig === voiceSig) return;
    voiceSig = sig;
    dst.innerHTML = '';
    opts.forEach(o => {
      const b = document.createElement('button');
      b.className = 'voice-opt' + (o.value === src.value ? ' sel' : '');
      b.textContent = o.textContent;
      b.innerHTML += '<svg class="g"><use href="#g-check"/></svg>';
      b.addEventListener('click', e => {
        src.value = o.value;
        fire(src, 'change');
        if ($('#voice-val')) $('#voice-val').textContent = o.textContent;
        voiceSig = '';
        syncVoiceList();
      });
      dst.appendChild(b);
    });
  }

  // 监听原 DOM 结构变化，自动镜像（MutationObserver 防抖）
  let mirrorTimer = null;
  function scheduleMirror() {
    if (mirrorTimer) clearTimeout(mirrorTimer);
    mirrorTimer = setTimeout(() => { try { mirrorLists(); mirrorStatus(); mirrorInfo(); } catch (e) {} }, 30);
  }
  function watch() {
    ['#book-list', '#toc-list', '#bookmark-list', '#history-list', '#remote-list', '#search-results',
      '#info-list', '#book-title', '#location-label', '#ai-activity-text', '#playback-rate-val'].forEach(sel => {
      const el = L(sel);
      if (!el) return;
      const mo = new MutationObserver(scheduleMirror);
      mo.observe(el, { childList: true, subtree: true, characterData: true, attributes: true });
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => { bindReady(); watch(); });
  else { bindReady(); watch(); }
})();
