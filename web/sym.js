/* 状态符号帧（C 类素材接线，2026-11-21）
 *
 * 素材：/icons/sym-{q,bang,note,sleep}-{1,2,3}.png（32×32 两倍图，显示 20px）
 * 帧序：1 → 2 → 3 → 1；第 1 帧和第 3 帧逐像素相同（素材方刻意做的"停一拍"），
 *       所以观感是 停 → 轻浮起 → 回落，不是闪烁。
 *
 * 口径：
 * - 只是"它现在的状态"，不加文字、不抢正文、不响应点击；
 * - 挂在头像右下角，找不到头像就挂在 body 右下角（不抛错、不挡路）；
 * - `localStorage["ui.sym"] = "0"` 可整体关掉（默认开）；
 * - 同一时刻只显示一个符号，后到的覆盖先到的。
 */
(function () {
  "use strict";

  var PREF_KEY = "ui.sym";
  var KINDS = { q: 1, bang: 1, note: 1, sleep: 1 };
  var INTERVAL = 420;

  var host = null;
  var img = null;
  var timer = null;
  var kind = null;
  var frame = 1;

  function enabled() {
    try {
      return localStorage.getItem(PREF_KEY) !== "0";
    } catch (e) {
      return true;
    }
  }

  function stop() {
    if (timer) { clearInterval(timer); timer = null; }
    if (host && host.parentNode) host.parentNode.removeChild(host);
    host = null; img = null; kind = null; frame = 1;
  }

  function step() {
    frame = frame >= 3 ? 1 : frame + 1;
    if (img && kind) img.src = "/icons/sym-" + kind + "-" + frame + ".png";
  }

  function start(what, target) {
    if (!enabled() || !KINDS[what]) return;
    if (kind === what && host) return;
    stop();
    kind = what; frame = 1;

    host = document.createElement("span");
    host.className = "sym-badge";
    img = document.createElement("img");
    img.alt = "";
    img.decoding = "async";
    img.src = "/icons/sym-" + what + "-1.png";
    host.appendChild(img);

    var place = target || document.querySelector(".pet-avatar .avatar") ||
                document.querySelector(".pet-avatar") || document.body;
    if (!place) return;
    if (place !== document.body) place.style.position = place.style.position || "relative";
    place.appendChild(host);
    timer = setInterval(step, INTERVAL);
  }

  window.Sym = { start: start, stop: stop, enabled: enabled, current: function () { return kind; } };
})();
