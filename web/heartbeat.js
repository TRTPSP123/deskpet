/* 页面心跳：后端有 watchdog（120 秒没心跳就退出），
   以前只有 index.html 里的 app.js 在 ping，用户在星图/日记看上两分钟，
   后端就把自己关了。这个脚本让每个页面都保持心跳。 */
(function () {
  function beat() {
    try { fetch("/api/admin/ping", { method: "POST", cache: "no-store" }).catch(function () {}); } catch (e) {}
  }
  beat();
  setInterval(beat, 25000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) beat(); });
})();
