/* DeskPet 背景运行时（2026-12-02）
 *
 * 只作用于聊天页 index.html / 朋友圈 moments.html。
 * 图片按窗口 cover 铺满，不拉伸；设置抽屉（?embed=settings）不铺。
 */
(function () {
  "use strict";

  var script = document.currentScript;
  var PAGE = (script && script.getAttribute("data-bg-page")) || "";
  var EMBED = /(?:\?|&)embed=settings(?:&|$)/.test(location.search);
  var KEY = { chat: "background.chat", moments: "background.moments" }[PAGE] || "";
  var CACHE_KEY = "deskpet.bg.cache";
  var STYLE_ID = "dpBackgroundStyle";
  var state = { values: {}, urls: {}, loaded: false, loading: null };

  function readCache() {
    try {
      var raw = JSON.parse(localStorage.getItem(CACHE_KEY) || "{}");
      if (raw && typeof raw === "object") {
        state.values = raw.values || {};
        state.urls = raw.urls || {};
        state.loaded = true;
      }
    } catch (e) {}
  }

  function writeCache() {
    try {
      localStorage.setItem(CACHE_KEY, JSON.stringify({ values: state.values, urls: state.urls }));
    } catch (e) {}
  }

  function clearStyle() {
    var old = document.getElementById(STYLE_ID);
    if (old && old.parentNode) old.parentNode.removeChild(old);
  }

  function apply() {
    clearStyle();
    if (EMBED || !KEY) return;
    var url = state.urls[KEY] || "";
    if (!url) return;

    var css = '\nhtml,body{background:transparent !important;}' +
      '\nhtml::before{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;' +
      'background-image:linear-gradient(rgba(255,255,255,.42),rgba(255,255,255,.42)),url("' + url + '");' +
      'background-size:cover;background-position:center;background-repeat:no-repeat;' +
      'background-attachment:fixed;}';
    var st = document.createElement("style");
    st.id = STYLE_ID;
    st.textContent = css;
    (document.head || document.documentElement).appendChild(st);
  }

  function setData(values, urls) {
    if (values && typeof values === "object") state.values = values;
    if (urls && typeof urls === "object") state.urls = urls;
    state.loaded = true;
    writeCache();
    apply();
  }

  function refresh() {
    if (state.loading) return state.loading;
    state.loading = fetch("/api/backgrounds", { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return null;
        state.values = d.values || state.values || {};
        state.urls = d.urls || state.urls || {};
        state.loaded = true;
        writeCache();
        apply();
        return d;
      })
      .catch(function () { return null; })
      .finally(function () { state.loading = null; });
    return state.loading;
  }

  readCache();
  apply();
  refresh();

  window.addEventListener("storage", function (e) {
    if (e.key !== CACHE_KEY) return;
    readCache();
    apply();
  });

  window.DeskPetBackgroundRuntime = {
    page: PAGE,
    setData: setData,
    refresh: refresh,
    url: function () { return KEY ? (state.urls[KEY] || "") : ""; }
  };
})();
