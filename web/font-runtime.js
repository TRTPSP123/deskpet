/* DeskPet 字体运行时（2026-12-02，2026-12-02 二次调整）
 *
 * 规则：整个界面默认使用系统字体；只有下面四个位置可以单独换手写体：
 *   chat / diary / moments / shell（shell 只管明信片弹层）
 * 没选的页面保持系统字体，不再有"全局手写体"。
 * 设置抽屉（index.html?embed=settings）本身永远用系统字体。
 */
(function () {
  "use strict";

  var script = document.currentScript;
  var PAGE = (script && script.getAttribute("data-font-page")) || "other";
  var EMBED = /(?:\?|&)embed=settings(?:&|$)/.test(location.search);
  var CACHE_KEY = "deskpet.font.cache";
  var STYLE_ID = "dpFontRuntimeStyle";
  var LINK_TAG = "dpFontBuiltinCss";
  var PAGE_KEYS = { chat: "font.chat", diary: "font.diary", moments: "font.moments" };
  var BUILTIN_CSS = {
    zmx: "/assets/hand-font-zmx.css",
    msz: "/assets/hand-font.css",
    wenkai: "/assets/hand-font-wenkai.css"
  };
  var state = { values: {}, fonts: [], loaded: false, loading: null };

  function readCache() {
    try {
      var raw = JSON.parse(localStorage.getItem(CACHE_KEY) || "{}");
      if (raw && typeof raw === "object") {
        state.values = raw.values || {};
        state.fonts = Array.isArray(raw.fonts) ? raw.fonts : [];
        state.loaded = !!state.fonts.length;
      }
    } catch (e) {}
  }

  function writeCache() {
    try {
      localStorage.setItem(CACHE_KEY, JSON.stringify({ values: state.values, fonts: state.fonts }));
    } catch (e) {}
  }

  function activeFontIds() {
    if (EMBED) return ["zmx", "msz", "wenkai"];
    var ids = [];
    if (PAGE === "shell") {
      var p = String(state.values["font.postcard"] || "");
      if (p && BUILTIN_CSS[p]) ids.push(p);
    } else if (PAGE_KEYS[PAGE]) {
      var id = String(state.values[PAGE_KEYS[PAGE]] || "");
      if (id && BUILTIN_CSS[id]) ids.push(id);
    }
    return ids;
  }

  function ensureBuiltinCss() {
    activeFontIds().forEach(function (id) {
      var href = BUILTIN_CSS[id];
      if (!href) return;
      var found = false;
      var links = document.querySelectorAll('link[rel="stylesheet"]');
      for (var i = 0; i < links.length; i++) {
        if ((links[i].getAttribute("href") || "").indexOf(href) === 0) { found = true; break; }
      }
      if (found) return;
      var l = document.createElement("link");
      l.rel = "stylesheet";
      l.href = href;
      l.setAttribute("data-font-builtin", LINK_TAG);
      (document.head || document.documentElement).appendChild(l);
    });
  }

  function findFont(id) {
    if (!id) return null;
    for (var i = 0; i < state.fonts.length; i++) {
      if (String(state.fonts[i].id) === String(id)) return state.fonts[i];
    }
    var fallback = {
      zmx: { id: "zmx", family: "Zhi Mang Xing", builtin: true },
      msz: { id: "msz", family: "Ma Shan Zheng", builtin: true },
      wenkai: { id: "wenkai", family: "WenKai", builtin: true },
      kaiti: { id: "kaiti", family: "KaiTi", builtin: true }
    };
    return fallback[id] || null;
  }

  function stackFor(id) {
    var f = findFont(id);
    if (!f) return "";
    var family = String(f.family || "").replace(/["\\]/g, "");
    if (!family) return "";
    return '"' + family + '", "KaiTi", "STKaiti", "Microsoft YaHei", sans-serif';
  }

  function customFaces() {
    return state.fonts.filter(function (f) { return !f.builtin && f.url; }).map(function (f) {
      var family = String(f.family || "").replace(/["\\]/g, "");
      var fmt = String(f.format || "woff2").toLowerCase();
      var format = fmt === "ttf" ? "truetype" : fmt === "otf" ? "opentype" : fmt;
      return '@font-face{font-family:"' + family + '";src:url("' + f.url + '") format("' + format +
        '");font-style:normal;font-weight:400;font-display:swap;}';
    }).join("\n");
  }

  function pageStack() {
    var key = PAGE_KEYS[PAGE];
    return key ? stackFor(state.values[key] || "") : "";
  }

  function apply() {
    var old = document.getElementById(STYLE_ID);
    if (old && old.parentNode) old.parentNode.removeChild(old);
    if (EMBED) return;
    ensureBuiltinCss();

    var css = customFaces();
    var page = pageStack();
    var postcard = stackFor(state.values["font.postcard"] || "");

    if (PAGE === "shell") {
      // 外壳本身不动，只换明信片弹层
      if (postcard) css += '\n.pc-overlay,.pc-overlay :where(*){font-family:' + postcard + ' !important;}';
    } else if (PAGE === "chat" && page) {
      // 只换聊天内容和输入区，顶部状态栏/设置面板保持系统字体
      css += '\n#messages,#messages :where(*),.chat-empty,.chat-empty :where(*),.inputbar,.inputbar :where(*)' +
        '{font-family:' + page + ' !important;}';
    } else if (PAGE === "diary" && page) {
      css += '\nbody,body :where(*){font-family:' + page + ' !important;}';
    } else if (PAGE === "moments" && page) {
      css += '\nbody,body :where(*){font-family:' + page + ' !important;}';
    }

    if (!css) return;
    var st = document.createElement("style");
    st.id = STYLE_ID;
    st.textContent = css;
    (document.head || document.documentElement).appendChild(st);
  }

  function setPrefs(values, fonts) {
    if (values && typeof values === "object") state.values = values;
    if (Array.isArray(fonts) && fonts.length) state.fonts = fonts;
    writeCache();
    apply();
  }

  function refresh() {
    if (state.loading) return state.loading;
    state.loading = fetch("/api/fonts", { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !Array.isArray(d.fonts)) return null;
        state.fonts = d.fonts;
        state.values = d.values || state.values || {};
        state.loaded = true;
        writeCache();
        apply();
        return d;
      })
      .catch(function () { return null; })
      .finally(function () { state.loading = null; });
    return state.loading;
  }

  function listFonts() { return state.fonts.slice(); }

  readCache();
  ensureBuiltinCss();
  apply();
  refresh();

  window.addEventListener("storage", function (e) {
    if (e.key !== CACHE_KEY) return;
    readCache();
    apply();
  });

  window.DeskPetFontRuntime = {
    page: PAGE,
    setPrefs: setPrefs,
    refresh: refresh,
    listFonts: listFonts,
    stackFor: stackFor,
    values: function () { return state.values; }
  };
})();
