/* DeskPet 背景运行时（2026-12-02 初版；K669 统一口径）
 *
 * 作用于聊天页 index.html / 朋友圈 moments.html；设置抽屉（?embed=settings）不铺。
 *
 * 背景口径（全站一致，不再这页白底、那页渐变、那页换性别图）：
 *   1) 用户自己上传了背景（本页传的优先；只传了另一页也共用这一张）→ 上传图 cover 铺满
 *   2) 没传 → 按 pet.gender 取内置男女两张背景（/img/empty-chat.png 男、/img/empty-chat-f.webp 女）
 * 数据来自 /api/identity 的 background（或 /api/backgrounds 的 effective/sources）。
 */
(function () {
  "use strict";

  var script = document.currentScript;
  var PAGE = (script && script.getAttribute("data-bg-page")) || "";
  var EMBED = /(?:\?|&)embed=settings(?:&|$)/.test(location.search);
  var KEY = { chat: "background.chat", moments: "background.moments" }[PAGE] || "";
  var CACHE_KEY = "deskpet.bg.cache";
  var ID_CACHE = "deskpet.identity.cache";
  var STYLE_ID = "dpBackgroundStyle";
  var DEFAULT_BG = { male: "/img/empty-chat.png", female: "/img/empty-chat-f.webp" };

  var state = { values: {}, urls: {}, bg: null, loaded: false, loading: null, active: false };

  function readGender() {
    if (state.bg && (state.bg.gender === "male" || state.bg.gender === "female")) return state.bg.gender;
    try {
      var c = JSON.parse(localStorage.getItem(ID_CACHE) || "null");
      if (c && c.data && c.data.pet && c.data.pet.gender === "female") return "female";
    } catch (e) {}
    try {
      var p = JSON.parse(localStorage.getItem("deskpet_prefs_cache") || "{}");
      if (p && p["pet.gender"] === "female") return "female";
    } catch (e) {}
    return "male";
  }

  function computeBg() {
    // 优先用后端算好的 effective / sources
    if (state.bg && state.bg.effective && KEY && state.bg.effective[KEY]) {
      return {
        url: state.bg.effective[KEY],
        source: (state.bg.sources && state.bg.sources[KEY]) || "default",
        gender: state.bg.gender || readGender()
      };
    }
    // 兼容老接口：只有 values + urls
    var own = KEY ? (state.urls[KEY] || "") : "";
    var other = "";
    Object.keys(state.urls || {}).forEach(function (k) {
      if (k !== KEY && state.urls[k]) other = state.urls[k];
    });
    if (own) return { url: own, source: "upload", gender: readGender() };
    if (other) return { url: other, source: "shared_upload", gender: readGender() };
    var g = readGender();
    return { url: DEFAULT_BG[g] || DEFAULT_BG.male, source: "default", gender: g };
  }

  function readCache() {
    try {
      var raw = JSON.parse(localStorage.getItem(CACHE_KEY) || "{}");
      if (raw && typeof raw === "object") {
        state.values = raw.values || {};
        state.urls = raw.urls || {};
        if (raw.bg && raw.bg.effective) state.bg = raw.bg;
      }
    } catch (e) {}
    try {
      var id = JSON.parse(localStorage.getItem(ID_CACHE) || "null");
      if (id && id.data && id.data.background) state.bg = id.data.background;
    } catch (e) {}
    state.loaded = true;
  }

  function writeCache() {
    try {
      localStorage.setItem(CACHE_KEY, JSON.stringify({ values: state.values, urls: state.urls, bg: state.bg }));
    } catch (e) {}
  }

  function clearStyle() {
    var old = document.getElementById(STYLE_ID);
    if (old && old.parentNode) old.parentNode.removeChild(old);
  }

  function apply() {
    clearStyle();
    state.active = false;
    if (EMBED || !KEY) return;
    var b = computeBg();
    if (!b.url) return;
    state.active = true;

    var css;
    if (b.source === "default") {
      // 内置男女背景：整页铺满，白色薄纱压一下，正文/气泡照样清楚
      css = '\nhtml{background:#f7f4fb !important;}' +
        '\nhtml,body{background-color:transparent !important;background-image:none !important;}' +
        '\nbody{position:relative;z-index:1;}' +
        '\nhtml::before{content:"";position:fixed;inset:0;z-index:0;pointer-events:none;' +
        'background-image:linear-gradient(rgba(255,255,255,.46),rgba(255,255,255,.46)),url("' + b.url + '");' +
        'background-size:cover;background-position:center 32%;background-repeat:no-repeat;}';
    } else {
      // 用户自己传的背景：原逻辑，cover 铺满 + 薄纱
      css = '\nhtml,body{background:transparent !important;}' +
        '\nhtml::before{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;' +
        'background-image:linear-gradient(rgba(255,255,255,.42),rgba(255,255,255,.42)),url("' + b.url + '");' +
        'background-size:cover;background-position:center;background-repeat:no-repeat;' +
        'background-attachment:fixed;}';
    }
    if (PAGE === "chat") {
      // 背景图已经铺了同一张性别插画，空态里就别再叠一张小图
      css += '\n#chatEmpty img{display:none !important;}';
    }
    var st = document.createElement("style");
    st.id = STYLE_ID;
    st.textContent = css;
    (document.head || document.documentElement).appendChild(st);

    document.documentElement.setAttribute("data-dp-bg-source", b.source);
    document.documentElement.setAttribute("data-dp-bg-url", b.url);
  }

  function setBg(bg) {
    if (bg && typeof bg === "object") {
      state.bg = bg;
      state.values = bg.uploads || state.values || {};
      state.urls = bg.uploads || state.urls || {};
    }
    state.loaded = true;
    writeCache();
    apply();
  }

  // 兼容旧调用：setData(values, urls)
  function setData(values, urls) {
    if (values && typeof values === "object") state.values = values;
    if (urls && typeof urls === "object") state.urls = urls;
    state.loaded = true;
    writeCache();
    apply();
  }

  // 新调用：直接把 /api/backgrounds 或 /api/identity.background 传进来
  function setPayload(d) {
    if (!d || typeof d !== "object") return;
    if (d.background) { setBg(d.background); return; }
    if (d.effective) {
      setBg({
        gender: d.gender || readGender(),
        default_url: d.default_url || "",
        defaults: d.defaults || DEFAULT_BG,
        uploads: d.uploads || d.urls || {},
        effective: d.effective,
        sources: d.sources || {}
      });
      return;
    }
    setData(d.values, d.urls);
  }

  function refresh() {
    if (state.loading) return state.loading;
    state.loading = fetch("/api/identity", { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (d && d.background) { setBg(d.background); return d; }
        return fetch("/api/backgrounds", { cache: "no-store" })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (d2) { if (d2) setPayload(d2); return d2; });
      })
      .catch(function () { return null; })
      .then(function (r) { state.loading = null; return r; });
    return state.loading;
  }

  readCache();
  apply();
  refresh();

  window.addEventListener("storage", function (e) {
    if (!e || (e.key !== CACHE_KEY && e.key !== ID_CACHE && e.key !== "deskpet.identity.ping")) return;
    readCache();
    apply();
  });
  window.addEventListener("message", function (ev) {
    var d = ev && ev.data;
    if (d && d.type === "deskpet:profile") refresh();
  });
  // K670：petid.js 每次拿到新身份都会派发 petid —— 背景跟着同一份身份走（含换角色后的新背景）
  document.addEventListener("petid", function () {
    try {
      var bg = window.PET && window.PET.data && window.PET.data.background;
      if (bg && bg.effective) {
        state.bg = bg;
        state.values = bg.uploads || {};
        state.urls = bg.uploads || {};
        state.loaded = true;
        apply();
      }
    } catch (e) {}
  });
  window.addEventListener("focus", function () {
    if (Date.now() - (state._at || 0) > 800) { state._at = Date.now(); refresh(); }
  });

  window.DeskPetBackgroundRuntime = {
    page: PAGE,
    setData: setData,
    setPayload: setPayload,
    setIdentity: setBg,
    refresh: refresh,
    defaultUrl: function () { return DEFAULT_BG[readGender()] || DEFAULT_BG.male; },
    source: function () { return computeBg().source; },
    url: function () { return computeBg().url; }
  };
})();