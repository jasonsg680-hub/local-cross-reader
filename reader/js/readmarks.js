/* AI 朗读已读标记：按「书籍 → 章节 → 句子索引」持久化，重开书籍后恢复荧光笔 */
window.ReadMarks = (function () {
  const KEY = 'reader.readmarks.v1';
  let data = {};

  function load() {
    try {
      data = JSON.parse(localStorage.getItem(KEY) || '{}') || {};
    } catch (e) {
      data = {};
    }
    return data;
  }

  function save() {
    try { localStorage.setItem(KEY, JSON.stringify(data)); } catch (e) { /* 存储空间不足时忽略 */ }
  }

  function entry(bookId, create) {
    if (!bookId) return null;
    if (!data[bookId] && create) data[bookId] = { marks: {}, texts: {}, times: {}, cutoff: null, last: null, updatedAt: 0 };
    const e = data[bookId] || null;
    // 老数据没有 times / cutoff，读的时候补齐，避免到处判空
    if (e && !e.times) e.times = {};
    return e;
  }

  // 「清除水位」：把某位置（含）之后的所有句子视为未读。
  // 双端同步采用并集，单纯删标记会被另一端合回来；水位随 state 一起同步，
  // 读取/导出时按它过滤，清掉的黄标才不会复活。
  // 重新朗读某句会写新时间，晚于水位时间的标记照常有效（重读一句就重新亮一句）。
  // 反复点「之后设为未读」时锚点每次可能不同，必须保留多条水位：只用一条会把
  // 前一次清掉的句子判回已读（黄标复活），也无法清掉后一次锚点之后重读过的句子。
  // 老数据只有单条 cutoff，这里统一归一成数组再判断。
  function getCutoffs(e) {
    if (!e) return [];
    if (Array.isArray(e.cutoffs) && e.cutoffs.length) return e.cutoffs;
    return e.cutoff ? [e.cutoff] : [];
  }

  function afterCut(e, chapter, index) {
    const list = getCutoffs(e);
    if (!list.length) return false;
    const ch = Number(chapter) || 0, ix = Number(index) || 0;
    const times = (e.times && e.times[String(ch)]) || {};
    const t = Number(times[ix]) || 0;
    for (let i = 0; i < list.length; i++) {
      const c = list[i];
      const cc = Number(c.chapter) || 0, ci = Number(c.index) || 0;
      if (ch < cc || (ch === cc && ix < ci)) continue;
      if (!t || t <= (Number(c.at) || 0)) return true;
    }
    return false;
  }

  function posCompare(a, b) {
    const ac = Number(a && a.chapter) || 0, ai = Number(a && a.index) || 0;
    const bc = Number(b && b.chapter) || 0, bi = Number(b && b.index) || 0;
    return ac === bc ? ai - bi : ac - bc;
  }

  function getChapter(bookId, chapter) {
    const e = entry(bookId);
    if (!e) return [];
    const key = String(chapter);
    const arr = e.marks[key];
    if (!Array.isArray(arr)) return [];
    // 带文本返回，供正文按文本精确定位（避免章内索引错位划到上一句）
    const texts = (e.texts && e.texts[key]) || {};
    return arr.filter(i => !afterCut(e, chapter, i)).map(i => ({ index: i, text: texts[i] || '' }));
  }

  function isRead(bookId, chapter, index) {
    const e = entry(bookId);
    const arr = e && e.marks[String(chapter)];
    return !!(arr && Array.isArray(arr) && arr.indexOf(index) >= 0 && !afterCut(e, chapter, index));
  }

  // 朗读完一句时调用：记录章内句索引，并记住最后朗读位置
  function mark(bookId, chapter, index, text) {
    const e = entry(bookId, true);
    if (!e) return;
    const key = String(chapter || 0);
    if (!Array.isArray(e.marks[key])) e.marks[key] = [];
    if (e.marks[key].indexOf(index) < 0) e.marks[key].push(index);
    if (!e.texts) e.texts = {};
    if (!e.texts[key]) e.texts[key] = {};
    e.texts[key][index] = String(text || '').slice(0, 200);
    // 每句记下朗读时刻：清除水位只影响水位之前的旧标记，重读过的句子照常有效。
    // 清除和重读可能落在同一毫秒，时间必须严格晚于水位才能判定为「重读过」。
    if (!e.times[key]) e.times[key] = {};
    const cut = e.cutoff;
    const ts = Date.now();
    e.times[key][index] = (cut && Number(cut.chapter) === (Number(chapter) || 0) &&
      Number(index) >= Number(cut.index)) ? Math.max(ts, Number(cut.at) + 1) : ts;
    e.last = {
      chapter: chapter || 0,
      index: index,
      text: String(text || '').slice(0, 200),
      time: Date.now()
    };
    e.updatedAt = Date.now();
    save();
  }

  function getLast(bookId) {
    const e = entry(bookId);
    return e && e.last ? e.last : null;
  }

  // 全书已读文本（去重），供正文按文本兜底恢复荧光笔。
  // 已读记录按「章节号」存放，一旦书重新解析、目录结构变化或旧记录章节号
  // 与当前目录对不上，getChapter(当前章) 就会落空——整批黄标消失。预合成
  // 之所以一直显示，是因为它按文本匹配、不挑章节。这里提供同样的文本兜底。
  function getAllTexts(bookId) {
    const e = entry(bookId);
    if (!e || !e.texts) return [];
    const out = [];
    Object.keys(e.texts).forEach(ch => {
      const texts = e.texts[ch];
      if (!texts || typeof texts !== 'object') return;
      Object.keys(texts).forEach(idx => {
        if (afterCut(e, ch, idx)) return;
        const t = texts[idx];
        if (typeof t === 'string' && t.trim()) out.push(t.trim());
      });
    });
    return out;
  }

  // 把「当前句之后」的所有句子设为未读。只推进水位，不逐条删记录：
  // 双端同步是并集，逐条删会被另一端合回来；水位随 state 同步，两端一起生效。
  // 之后真正重新读过的句子时间会晚于水位，自然恢复黄标。
  function clearAfter(bookId, chapter, index) {
    const e = entry(bookId, true);
    if (!e) return 0;
    // 提示要报「这次新清了几句」，不能报「当前一共多少句未读」。
    // 后者是累计值：同一位置反复点、或点完又没新朗读时，数字永远不变，
    // 看着像按了没反应。先在加水位「之前」拍下仍是已读的句子，最后只数
    // 它们里新变成未读的，第二次点同一位置就如实报 0 句。
    const wasRead = [];
    Object.keys(e.marks || {}).forEach(ch => {
      const arr = e.marks[ch];
      if (!Array.isArray(arr)) return;
      arr.forEach(i => { if (!afterCut(e, ch, i)) wasRead.push(ch + ':' + i); });
    });
    const at = Math.max(Date.now(), Number(e.updatedAt || 0) + 1);
    const pos = { chapter: Number(chapter) || 0, index: Number(index) || 0, at: at };
    // 追加一条水位，不覆盖旧的：反复点「之后设为未读」时每次锚点可能不同，
    // 单条水位覆盖会让先前清掉的黄标复活。判断未读时任一水位命中即生效。
    // 同一位置重复点不必堆积，直接更新那条的时刻。
    const list = getCutoffs(e).slice();
    const same = list.findIndex(c => Number(c.chapter) === pos.chapter && Number(c.index) === pos.index);
    if (same >= 0) list[same] = pos; else list.push(pos);
    e.cutoffs = list;
    // 保留单条 cutoff 兼容旧端/旧数据（指向最新一次清除），双端合并仍以 cutoffs 为准
    e.cutoff = pos;
    // 推进本书时间戳，服务端按字段合并时才会采用这份新快照
    e.updatedAt = at;
    save();
    let cleared = 0;
    Object.keys(e.marks || {}).forEach(ch => {
      const arr = e.marks[ch];
      if (!Array.isArray(arr)) return;
      arr.forEach(i => {
        if (wasRead.indexOf(ch + ':' + i) >= 0 && afterCut(e, ch, i)) cleared += 1;
      });
    });
    return cleared;
  }

  function clearBook(bookId) {
    if (!bookId || !data[bookId]) return;
    delete data[bookId];
    save();
  }

  function clearAll() {
    data = {};
    save();
  }

  function exportAll() {
    return data;
  }

  // 同步合并：已读句子取并集，最后朗读位置按时间取新的，不互相清空。
  function importAll(obj) {
    if (!obj || typeof obj !== 'object') return;
    Object.keys(obj).forEach(id => {
      const remote = obj[id];
      if (!remote || !remote.marks || typeof remote.marks !== 'object') return;
      const local = data[id] || { marks: {}, texts: {}, times: {}, cutoff: null, last: null, updatedAt: 0 };
      if (!local.times) local.times = {};
      const marks = Object.assign({}, local.marks || {});
      Object.keys(remote.marks).forEach(ch => {
        const a = Array.isArray(marks[ch]) ? marks[ch] : [];
        const b = Array.isArray(remote.marks[ch]) ? remote.marks[ch] : [];
        marks[ch] = Array.from(new Set(a.concat(b)));
      });
      const texts = Object.assign({}, local.texts || {});
      Object.keys(remote.texts || {}).forEach(ch => {
        texts[ch] = Object.assign({}, texts[ch] || {}, remote.texts[ch] || {});
      });
      // 朗读时刻按句取新的：重读过的句子要晚于清除水位，才不会被过滤掉
      const times = Object.assign({}, local.times || {});
      Object.keys(remote.times || {}).forEach(ch => {
        times[ch] = Object.assign({}, times[ch] || {}, remote.times[ch] || {});
      });
      // 清除水位取并集：两端各自可能清过不同位置，只留一条会让先前清掉的黄标复活。
      // 按「章+句」去重、时刻取新的，保留双端所有清除点。
      const merged = {};
      [getCutoffs(local), getCutoffs(remote)].forEach(list => list.forEach(c => {
        if (!c) return;
        const k = (Number(c.chapter) || 0) + ':' + (Number(c.index) || 0);
        const prev = merged[k];
        if (!prev || (Number(c.at) || 0) > (Number(prev.at) || 0)) merged[k] = c;
      }));
      const cutoffs = Object.keys(merged).map(k => merged[k]);
      // cutoff 指向时刻最新的那条，兼容只读单条 cutoff 的旧端
      let cutoff = null;
      cutoffs.forEach(c => { if (!cutoff || (Number(c.at) || 0) > (Number(cutoff.at) || 0)) cutoff = c; });
      const localLast = local.last || null;
      const remoteLast = remote.last || null;
      const last = (!localLast || (remoteLast && (remoteLast.time || 0) >= (localLast.time || 0))) ? remoteLast : localLast;
      data[id] = {
        marks,
        texts,
        times,
        cutoff,
        cutoffs,
        last,
        updatedAt: Math.max(Number(local.updatedAt || 0), Number(remote.updatedAt || 0))
      };
    });
    save();
  }

  load();
  return { getChapter, getAllTexts, isRead, mark, clearAfter, getLast, clearBook, clearAll, exportAll, importAll };
})();
