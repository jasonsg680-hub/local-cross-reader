/* 阅读历史：按「书 + 设备 + 周」分档记录，退出/同步/朗读/自动存档均可在两端同步。
   电脑与手机各记各的档位，手机上能看到电脑读到哪；每周换一个新档位。 */
window.ReadingHistory = (function () {
  const KEY = 'reader.history.v1';
  const MAX_ITEMS = 500;
  const touchAt = Object.create(null);  // 每本书独立节流，朗读中只更新同一条历史的时间/位置

  // 设备：安卓 App 注入 AndroidTTS；桌面 WebView2 / 普通浏览器归电脑。
  function device() {
    try { return (typeof window !== 'undefined' && window.AndroidTTS) ? 'mobile' : 'pc'; }
    catch (e) { return 'pc'; }
  }
  const DEVICE_NAMES = { pc: '电脑', mobile: '手机' };
  function deviceName(d) { return DEVICE_NAMES[d || 'pc'] || '旧记录'; }

  // 周档位：用该周周一的日期作 key（如 2026-12-07），跨年也不会算错。
  function weekKey(date) {
    const d = date ? new Date(date) : new Date();
    const day = (d.getDay() + 6) % 7; // 周一=0 … 周日=6
    d.setDate(d.getDate() - day);
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }
  function dateKey(date) {
    const d = date || new Date();
    const month = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return d.getFullYear() + '-' + month + '-' + day;
  }

  // 档位身份 = 书 + 设备 + 周。旧记录没有 device/weekKey：device 归电脑，
  // weekKey 由 dateKey（或 time）推出，保证旧数据不丢、并按周合并成档。
  function slotKey(item) {
    const book = item.bookId != null ? String(item.bookId) : (item.id || '');
    const dev = item.device || 'pc';
    let wk = item.weekKey;
    if (!wk) {
      if (item.dateKey) wk = weekKey(item.dateKey + 'T00:00:00');
      else if (item.time) wk = weekKey(new Date(item.time));
      else wk = '';
    }
    return book + '|' + dev + '|' + wk;
  }

  // 同一档位（书+设备+周）只留一条，保留最近一次的位置与时间、累计出现次数。
  function mergeBySlot(items) {
    const map = new Map();
    items.forEach(item => {
      if (!item) return;
      const key = slotKey(item);
      const prev = map.get(key);
      if (!prev || (item.time || 0) >= (prev.time || 0)) {
        map.set(key, Object.assign({}, item, {
          count: Math.max(item.count || 1, prev ? (prev.count || 1) : 1)
        }));
      } else {
        prev.count = Math.max(prev.count || 1, item.count || 1);
      }
    });
    return Array.from(map.values());
  }

  function all() {
    try {
      const parsed = JSON.parse(localStorage.getItem(KEY) || '[]');
      return Array.isArray(parsed) ? mergeBySlot(parsed) : [];
    } catch (e) {
      return [];
    }
  }

  function save(items) {
    const trimmed = items.slice(-MAX_ITEMS);
    localStorage.setItem(KEY, JSON.stringify(trimmed));
    return trimmed;
  }

  // 同一档位只更新最近一次的位置与时间，count 累加。换周/换设备会另起一条新档。
  function record(bookId, bookName, location, source, label) {
    const items = all();
    const now = new Date();
    const dev = device(), wk = weekKey(now);
    const idx = items.findIndex(item => item && item.bookId === bookId &&
      (item.device || 'pc') === dev && (item.weekKey || '') === wk);
    if (idx >= 0) {
      const prev = items[idx];
      const item = Object.assign({}, prev, {
        bookName: bookName || prev.bookName,
        time: now.getTime(),
        dateKey: dateKey(now),
        device: dev,
        weekKey: wk,
        source: source || prev.source || 'manual',
        label: label || prev.label || '',
        location: location || prev.location || {},
        count: (prev.count || 1) + 1
      });
      items[idx] = item;
      save(items);
      return item;
    }
    const item = {
      id: 'h' + now.getTime() + Math.random().toString(16).slice(2, 6),
      bookId,
      bookName,
      time: now.getTime(),
      dateKey: dateKey(now),
      device: dev,
      weekKey: wk,
      source: source || 'manual',
      label: label || '',
      location: location || {},
      count: 1
    };
    items.push(item);
    save(items);
    return item;
  }

  // 朗读中刷新「正在读」档位：只更新时间和位置，不增加 count，
  // 避免每读一句就算一次阅读。minGap 默认 10 秒，防止频繁写 localStorage。
  function touch(bookId, bookName, location, source, label, minGap) {
    if (!bookId) return null;
    const now = Date.now();
    const gap = Math.max(0, Number(minGap) || 10000);
    if (touchAt[bookId] && now - touchAt[bookId] < gap) return null;
    touchAt[bookId] = now;
    const items = all();
    const dev = device(), wk = weekKey(new Date(now));
    const idx = items.findIndex(item => item && item.bookId === bookId &&
      (item.device || 'pc') === dev && (item.weekKey || '') === wk);
    if (idx >= 0) {
      const prev = items[idx];
      items[idx] = Object.assign({}, prev, {
        bookName: bookName || prev.bookName,
        time: now,
        dateKey: dateKey(new Date(now)),
        device: dev,
        weekKey: wk,
        source: source || prev.source || 'tts',
        label: label || prev.label || '',
        location: location || prev.location || {}
      });
    } else {
      items.push({
        id: 'h' + now + Math.random().toString(16).slice(2, 6),
        bookId,
        bookName: bookName || '',
        time: now,
        dateKey: dateKey(new Date(now)),
        device: dev,
        weekKey: wk,
        source: source || 'tts',
        label: label || '',
        location: location || {},
        count: 1
      });
    }
    save(items);
    return items[idx >= 0 ? idx : items.length - 1];
  }

  function lastForBook(bookId, source) {
    const dev = device();
    const matches = all().filter(item => item.bookId === bookId &&
      (item.device || 'pc') === dev && (!source || item.source === source));
    return matches.length ? matches[matches.length - 1] : null;
  }

  // 本周该设备是否已为这本书建过档：用于「每周换一个新档」的自动存档检查。
  // 旧调用名 hasDaily 保留为别名（语义已改为按周），外部新代码请用 hasWeekly。
  function hasWeekly(bookId, wk) {
    const dev = device();
    const key = wk || weekKey();
    return all().some(item => item.bookId === bookId &&
      (item.device || 'pc') === dev && (item.weekKey || '') === key);
  }
  function hasDaily(bookId, day) { return hasWeekly(bookId, day ? weekKey(day + 'T00:00:00') : undefined); }

  function clear() {
    localStorage.removeItem(KEY);
  }

  function exportAll() {
    return all();
  }

  function importAll(items) {
    if (!Array.isArray(items)) return;
    const merged = all().slice();
    const byId = new Map(merged.map(item => [item.id, item]));
    items.forEach(item => {
      if (!item || !item.id) return;
      const prev = byId.get(item.id);
      if (!prev || (item.time || 0) >= (prev.time || 0)) {
        byId.set(item.id, Object.assign({}, prev || {}, item, {
          count: Math.max(item.count || 1, prev ? (prev.count || 1) : 1)
        }));
      } else {
        prev.count = Math.max(prev.count || 1, item.count || 1);
      }
    });
    const list = Array.from(byId.values());
    list.sort((a, b) => (a.time || 0) - (b.time || 0));
    save(mergeBySlot(list));
  }

  return { all, record, touch, lastForBook, hasWeekly, hasDaily, clear, exportAll, importAll,
           dateKey, weekKey, device, deviceName, slotKey };
})();
