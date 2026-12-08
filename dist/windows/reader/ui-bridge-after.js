/* app.js 之后加载：等原功能初始化完成，把初始数据镜像到 B 版界面。 */
(function () {
  function go() {
    setTimeout(() => {
      try { window.bMirrorLists && window.bMirrorLists(); } catch (e) {}
      try { window.bMirrorStatus && window.bMirrorStatus(); } catch (e) {}
      // 默认落在书架视图
      if (!document.body.dataset.view) window.bSetView && window.bSetView('library');
      else window.bSetView && window.bSetView(document.body.dataset.view === 'reader' ? 'reader' : 'library');
      // 原 app.js 自动打开上次书时会设 panel=library；此时保持书架视图，
      // 用户点「继续阅读」再进正文，避免一开门就跳过书架。
    }, 0);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go);
  else go();
})();
