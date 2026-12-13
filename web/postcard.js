/* 明信片信箱（2026-12-01，第三版）
   顶栏按钮 → 一叠明信片（新的在上）→ 3D 翻面 → 可下载。
   形制按中国邮政明信片来：抬头「中国邮政明信片 / POST CARD」、左上六格邮编框、
   右上贴票位、右下「邮政编码」、邮戳压票；地址面还会贴一张同景点的小照片。 */
(function () {
  "use strict";
  if (window.__pcBooted) return;
  window.__pcBooted = true;

  var S = { items: [], open: false, cur: null, flipped: false, busy: false,
            provider: "auto", withMini: false, stampMode: "generic", models: [],
            travelEnabled: true, tab: "post", albumPage: 0 };
  var ov = null, listEl = null, detailEl = null, emptyEl = null, formEl = null, countEl = null, flipper = null;
  var postView = null, albumView = null, tabPost = null, tabAlbum = null;
  var tabPostCount = null, tabAlbumCount = null;
  var albumPageEl = null, albumMetaEl = null, albumPrev = null, albumNext = null, albumPageLabel = null;
  var stampViewerEl = null, stampBigEl = null, stampInfoEl = null, stampDlEl = null;
  var modelSel = null, miniSel = null, stampSel = null, modelHint = null;
  var onChk = null, travelChk = null, limitSel = null, limitHint = null, dailySel = null;

  /* 邮票：默认用随包带的龙纹备用票；用户勾了"按地点换票"才会有一枚专属票 */
  var STAMP_FALLBACK = "/assets/stamps/dragon.png";
  function stampOf(it) { return it.stamp_url || STAMP_FALLBACK; }

  /* 收件地址：后端按设置（postcard.address / postcard.zip / 用户称呼）算好一起带下来，
     这里只留一份兜底，前端不再写死具体地址 */
  var ADDR_FALLBACK = {
    zip: "230000",
    lines: ["安徽省合肥市", "林青禾 收"]
  };
  function addrOf(it) {
    return (it && it.addr && it.addr.lines && it.addr.lines.length) ? it.addr : ADDR_FALLBACK;
  }
  var SENDER = "豆豆";

  function h(tag, cls, txt) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt != null) e.textContent = txt;
    return e;
  }
  function fmt(d) { return (d || "").slice(0, 10); }

  /* ---------- DOM 外壳 ---------- */
  function ensureUI() {
    if (ov) return;
    ov = h("div", "pc-overlay hidden");
    ov.id = "pcOverlay";
    var panel = h("div", "pc-panel");

    var head = h("div", "pc-head");
    var tl = h("div", "pc-title");
    tl.appendChild(document.createTextNode("信箱"));
    countEl = h("i", null, "0 张");
    tl.appendChild(countEl);
    var hr = h("div", "pc-head-r");
    var bClose = h("button", null, "✕");
    bClose.id = "pcClose";
    hr.appendChild(bClose);
    head.appendChild(tl); head.appendChild(hr);
    panel.appendChild(head);

    /* 2026-12-13：信箱上面分成两个入口——「明信片」和「集邮区」。
       集邮区不再横着挤在信箱顶上，而是像真集邮册一样整页打开。 */
    var tabs = h("div", "pc-tabs");
    tabPost = h("button", "pc-tab active");
    tabPost.type = "button";
    tabPost.appendChild(document.createTextNode("✉ 明信片"));
    tabPostCount = h("i", null, "0");
    tabPost.appendChild(tabPostCount);
    tabAlbum = h("button", "pc-tab");
    tabAlbum.type = "button";
    tabAlbum.appendChild(document.createTextNode("◳ 集邮区"));
    tabAlbumCount = h("i", null, "0");
    tabAlbum.appendChild(tabAlbumCount);
    tabPost.onclick = function () { switchTab("post"); };
    tabAlbum.onclick = function () { switchTab("album"); };
    tabs.appendChild(tabPost); tabs.appendChild(tabAlbum);
    panel.appendChild(tabs);

    postView = h("div", "pc-view pc-view-post");
    panel.appendChild(postView);

    /* 信箱顶栏：生图模型 + 地址面小图 + 邮票；选完立刻保存，后面自动寄卡都按这个 */
    function addOpt(sel, value, label) {
      var o = h("option", null, label);
      o.value = value;
      sel.appendChild(o);
      return o;
    }
    var bar = h("div", "pc-modelbar");

    /* 第一行：一键开关 + 隔多久一张。频率按「正常尺度」给四档，默认每天一张。
       扣费提醒只在第一次打开时弹一次，之后不再打扰（2026-12-03 用户反馈「一打开就提醒扣费」太烦）。 */
    var row0 = h("div", "pc-model-row");
    var swTravel = h("label", "pc-onoff");
    travelChk = h("input");
    travelChk.type = "checkbox";
    travelChk.id = "pcTravel";
    swTravel.appendChild(travelChk);
    swTravel.appendChild(document.createTextNode("允许出门旅行"));
    row0.appendChild(swTravel);
    var sw = h("label", "pc-onoff");
    onChk = h("input");
    onChk.type = "checkbox";
    onChk.id = "pcOn";
    sw.appendChild(onChk);
    sw.appendChild(document.createTextNode("旅行时自动寄"));
    row0.appendChild(sw);
    limitSel = h("select", "pc-model");
    limitSel.id = "pcLimit";
    addOpt(limitSel, "1", "每天 1 张");
    addOpt(limitSel, "3", "每 3 天 1 张");
    addOpt(limitSel, "7", "每 7 天 1 张");
    addOpt(limitSel, "14", "每 14 天 1 张");
    row0.appendChild(limitSel);
    /* 每天最多几张：1/2/3。跟「隔多久一张」分开，因为「一天两张」和
       「每 3 天 1 张」是两种不同的正常尺度，用户两样都可能要。 */
    dailySel = h("select", "pc-model");
    dailySel.id = "pcDaily";
    dailySel.title = "每天最多自动寄几张（硬上限）";
    addOpt(dailySel, "1", "每天最多 1 张");
    addOpt(dailySel, "2", "每天最多 2 张");
    addOpt(dailySel, "3", "每天最多 3 张");
    dailySel.onchange = saveConfig;
    row0.appendChild(dailySel);
    limitHint = h("span", "pc-model-hint", "今天已寄 0 张");
    row0.appendChild(limitHint);
    bar.appendChild(row0);

    var row1 = h("div", "pc-model-row");
    row1.appendChild(h("label", null, "生图模型"));
    modelSel = h("select", "pc-model");
    modelSel.id = "pcModel";
    modelSel.disabled = true;
    row1.appendChild(modelSel);
    modelHint = h("span", "pc-model-hint", "正在查可用模型…");
    row1.appendChild(modelHint);
    bar.appendChild(row1);

    var row2 = h("div", "pc-model-row pc-model-extra");
    row2.appendChild(h("label", null, "背面小图"));
    miniSel = h("select", "pc-model");
    miniSel.id = "pcMini";
    miniSel.disabled = true;
    addOpt(miniSel, "off", "不生成");
    addOpt(miniSel, "on", "生成 · 每张都配");
    row2.appendChild(miniSel);
    row2.appendChild(h("label", null, "邮票"));
    stampSel = h("select", "pc-model");
    stampSel.id = "pcStamp";
    stampSel.disabled = true;
    addOpt(stampSel, "generic", "系统默认 · 龙纹票");
    addOpt(stampSel, "place", "按地点现画 · 多一张");
    row2.appendChild(stampSel);
    bar.appendChild(row2);

    postView.appendChild(bar);

    /* 集邮区：整页大窗的集邮册，不再在明信片列表上方横排。 */
    albumView = h("div", "pc-view pc-view-album hidden");
    var albumTop = h("div", "pc-album-top");
    var albumTitleWrap = h("div");
    albumTitleWrap.appendChild(h("div", "pc-album-title", "小桌的集邮册"));
    albumMetaEl = h("div", "pc-album-meta", "去过的每个地方，都留一枚票");
    albumTitleWrap.appendChild(albumMetaEl);
    albumTop.appendChild(albumTitleWrap);
    var albumPager = h("div", "pc-album-pager");
    albumPrev = h("button", "pc-album-arrow", "‹");
    albumPrev.type = "button";
    albumPrev.title = "上一页";
    albumPrev.onclick = function () { turnAlbum(-1); };
    albumNext = h("button", "pc-album-arrow", "›");
    albumNext.type = "button";
    albumNext.title = "下一页";
    albumNext.onclick = function () { turnAlbum(1); };
    albumPager.appendChild(albumPrev);
    albumPageLabel = h("span", "pc-album-page-label", "1 / 1");
    albumPager.appendChild(albumPageLabel);
    albumPager.appendChild(albumNext);
    albumTop.appendChild(albumPager);
    albumView.appendChild(albumTop);
    albumPageEl = h("div", "pc-album-page");
    albumView.appendChild(albumPageEl);
    panel.appendChild(albumView);

    /* 邮票高清查看层：不翻明信片，单独看票、单独下载票。 */
    stampViewerEl = h("div", "pc-stamp-viewer hidden");
    stampViewerEl.id = "pcStampViewer";
    var svCard = h("div", "pc-stamp-viewer-card");
    stampBigEl = h("img", "pc-stamp-big");
    stampBigEl.alt = "";
    svCard.appendChild(stampBigEl);
    stampInfoEl = h("div", "pc-stamp-info");
    svCard.appendChild(stampInfoEl);
    var svTools = h("div", "pc-stamp-viewer-tools");
    stampDlEl = h("a", "pc-stamp-dl", "下载高清图");
    svTools.appendChild(stampDlEl);
    var svClose = h("button", null, "收起");
    svClose.onclick = closeStampViewer;
    svTools.appendChild(svClose);
    svCard.appendChild(svTools);
    stampViewerEl.appendChild(svCard);
    stampViewerEl.addEventListener("click", function (e) {
      if (e.target === stampViewerEl) closeStampViewer();
    });
    svCard.addEventListener("click", function (e) { e.stopPropagation(); });
    panel.appendChild(stampViewerEl);
    modelSel.onchange = saveConfig;
    miniSel.onchange = saveConfig;
    stampSel.onchange = saveConfig;
    onChk.onchange = function () {
      if (onChk.checked && !localStorage.getItem("pcWarned")) {
        var ok = window.confirm(
          "打开后，它出门旅行到一个地方才会寄，而且按下面的间隔来：\n\n" +
          "· 花钱：每张要调一次生图模型。豆包约 0.2 元、百炼约 0.14 元、智谱免费档 0 元；\n" +
          "· 占盘：2K 主图压成 WebP 约 350 KB，地址面小图约 30 KB，一年也就一两百 MB；\n" +
          "· 频率：现在是「" + (limitSel ? limitSel.options[limitSel.selectedIndex].text : "每天 1 张") +
          "」，同一地方当天不重复寄。\n\n" +
          "确定打开吗？"
        );
        if (!ok) { onChk.checked = false; return; }
        try { localStorage.setItem("pcWarned", "1"); } catch (e) {}
      }
      saveConfig();
    };
    limitSel.onchange = saveConfig;
    travelChk.onchange = saveConfig;

    var scroll = h("div", "pc-scroll");
    listEl = h("div", "pc-stack");
    scroll.appendChild(listEl);
    postView.appendChild(scroll);

    detailEl = h("div", "pc-detail hidden");
    detailEl.id = "pcDetail";
    postView.appendChild(detailEl);

    emptyEl = h("div", "pc-empty hidden");
    emptyEl.appendChild(h("div", "ico", "📮"));
    emptyEl.appendChild(h("b", null, "信箱还是空的"));
    emptyEl.appendChild(h("div", null, "等它出门旅行到一个地方，就会往这儿寄一张。"));
    emptyEl.appendChild(h("div", "pc-empty-sub", "想在它出门时收到明信片，去设置里打开「旅行时寄明信片」。"));
    postView.appendChild(emptyEl);

    ov.appendChild(panel);
    document.body.appendChild(ov);

    ov.addEventListener("mousedown", function (e) {
      if (e.target === ov) close();
    });
    bClose.onclick = close;
    document.addEventListener("keydown", function (e) {
      if (!S.open) return;
      if (e.key === "Escape") {
        if (stampViewerEl && !stampViewerEl.classList.contains("hidden")) { closeStampViewer(); return; }
        if (S.tab === "album") { switchTab("post"); return; }
        S.cur ? backToList() : close();
      }
    });
  }

  function switchTab(tab) {
    S.tab = tab === "album" ? "album" : "post";
    if (!postView || !albumView) return;
    postView.classList.toggle("hidden", S.tab !== "post");
    albumView.classList.toggle("hidden", S.tab !== "album");
    if (tabPost) tabPost.classList.toggle("active", S.tab === "post");
    if (tabAlbum) tabAlbum.classList.toggle("active", S.tab === "album");
    if (S.tab === "album") renderAlbum();
  }

  function stampNameOf(it) {
    var n = (it && it.stamp_name || "").trim();
    return n || ((it && it.place || "路上") + "·纪念票");
  }

  /* 集邮册按「邮票本身的身份」去重：一枚票只占一个贴票位。
     不像以前按地点+日期，同一张票会反复贴。 */
  function stampIdentity(it) {
    var url = stampOf(it);
    var name = stampNameOf(it);
    return name + "|" + url;
  }

  function stampEntries() {
    var seen = {}, out = [];
    S.items.forEach(function (it) {
      var key = stampIdentity(it);
      if (seen[key]) return;
      seen[key] = 1;
      out.push(it);
    });
    return out;
  }

  function turnAlbum(delta) {
    var entries = stampEntries();
    var pages = Math.max(1, Math.ceil(entries.length / 12));
    var next = S.albumPage + delta;
    if (next < 0 || next >= pages) return;
    S.albumPage = next;
    renderAlbum();
  }

  /* 真集邮册版式：一页 4×3 个贴票位，深色贴票卡纸 + 白边齿孔票 + 地点邮戳。
     点任意一枚进高清查看层，可单独下载。 */
  function renderAlbum() {
    if (!albumPageEl) return;
    var entries = stampEntries();
    var per = 12;
    var pages = Math.max(1, Math.ceil(entries.length / per));
    if (S.albumPage >= pages) S.albumPage = pages - 1;
    if (S.albumPage < 0) S.albumPage = 0;
    var slice = entries.slice(S.albumPage * per, S.albumPage * per + per);
    var places = {};
    entries.forEach(function (it) { places[it.place || "路上"] = 1; });
    var placeCount = Object.keys(places).length;
    if (albumMetaEl) {
      albumMetaEl.textContent = entries.length
        ? ("去过 " + placeCount + " 个地方 · 收着 " + entries.length + " 枚票")
        : "还没有收集到邮票";
    }
    if (albumPageLabel) albumPageLabel.textContent = (S.albumPage + 1) + " / " + pages;
    if (albumPrev) albumPrev.disabled = S.albumPage <= 0;
    if (albumNext) albumNext.disabled = S.albumPage >= pages - 1;
    if (tabAlbumCount) tabAlbumCount.textContent = String(entries.length);
    if (tabPostCount) tabPostCount.textContent = String(S.items.length);

    albumPageEl.innerHTML = "";
    var pageHead = h("div", "pc-album-head");
    pageHead.appendChild(h("span", "pc-album-stamp-title", "POSTAGE STAMP COLLECTION"));
    pageHead.appendChild(h("span", "pc-album-sheet-no", "第 " + (S.albumPage + 1) + " 页"));
    albumPageEl.appendChild(pageHead);

    if (!slice.length) {
      var empty = h("div", "pc-album-empty");
      empty.appendChild(h("div", "ico", "◳"));
      empty.appendChild(h("b", null, "集邮册还是空的"));
      empty.appendChild(h("div", null, "等它去过的地方多起来，这里会一枚一枚贴上当地邮票。"));
      albumPageEl.appendChild(empty);
    } else {
      var grid = h("div", "pc-album-grid");
      slice.forEach(function (it, idx) {
        var stampTitle = stampNameOf(it);
        var slot = h("button", "pc-album-slot");
        slot.type = "button";
        slot.title = "点开看高清邮票：" + stampTitle;
        var mount = h("div", "pc-album-mount");
        var img = h("img", "pc-album-stamp");
        img.loading = "lazy";
        img.decoding = "async";
        img.src = stampOf(it);
        img.alt = stampTitle;
        img.onerror = function () {
          if (img.getAttribute("src") !== STAMP_FALLBACK) {
            img.src = STAMP_FALLBACK;
            return;
          }
          img.removeAttribute("src");
          mount.classList.add("blank");
        };
        mount.appendChild(img);
        // 贴在票面上的地点邮戳：同一枚票也能看出是哪儿寄来的。
        var pm = h("div", "pc-album-pm");
        pm.appendChild(h("b", null, (it.place || "路上").slice(0, 7)));
        pm.appendChild(h("span", null, fmt(it.date).replace(/-/g, ".")));
        mount.appendChild(pm);
        slot.appendChild(mount);
        var cap = h("div", "pc-album-cap");
        cap.appendChild(h("b", null, stampTitle));
        var sub = (it.place || "路上") + " · " + fmt(it.date);
        if (it.stamp_style) sub += " · " + it.stamp_style;
        cap.appendChild(h("span", null, sub));
        slot.appendChild(cap);
        slot.style.setProperty("--i", String(idx));
        slot.onclick = function () { openStampViewer(it); };
        grid.appendChild(slot);
      });
      albumPageEl.appendChild(grid);
    }
    var foot = h("div", "pc-album-foot");
    foot.appendChild(h("span", null, "共 " + entries.length + " 枚 · 点邮票看高清，可下载"));
    foot.appendChild(h("span", null, "第 " + (S.albumPage + 1) + " / " + pages + " 页"));
    albumPageEl.appendChild(foot);
  }

  function open() {
    try {
      ensureUI();
      S.open = true;
      ov.classList.remove("hidden");
      switchTab(S.tab || "post");
      loadModels();
      load();
    } catch (e) {
      showPcError(e);
    }
  }

  // 2026-12-03：白屏兜底。渲染层任何异常都别把整块面板留空，至少给一句话。
  function showPcError(e) {
    var msg = (e && (e.message || e.reason || e)) || "未知错误";
    var box = document.getElementById("pcFatal");
    if (!box) {
      box = h("div", "pc-fatal");
      box.id = "pcFatal";
      document.body.appendChild(box);
    }
    box.textContent = "明信片没打开：" + msg;
  }
  function close() {
    S.open = false;
    if (ov) ov.classList.add("hidden");
    S.cur = null; S.flipped = false;
    if (detailEl) detailEl.classList.add("hidden");
    if (stampViewerEl) stampViewerEl.classList.add("hidden");
    if (formEl) { formEl.remove(); formEl = null; }
    if (listEl) listEl.parentElement.style.display = "";
  }

  function closeStampViewer() {
    if (stampViewerEl) stampViewerEl.classList.add("hidden");
    if (stampBigEl) stampBigEl.removeAttribute("src");
  }

  function openStampViewer(it) {
    if (!stampViewerEl || !it) return;
    var url = stampOf(it);
    var name = stampNameOf(it);
    var ext = (url.split("?")[0].match(/\.(png|webp|jpe?g)$/i) || [])[1] || "png";
    stampBigEl.src = url;
    stampBigEl.alt = name;
    var info = name + " · " + (it.place || "路上") + " · " + fmt(it.date);
    if (it.stamp_style) info += " · " + it.stamp_style;
    stampInfoEl.textContent = info;
    stampDlEl.href = url;
    stampDlEl.download = name + "-" + fmt(it.date) + "." + ext.toLowerCase();
    stampViewerEl.classList.remove("hidden");
  }
  function backToList() {
    S.cur = null; S.flipped = false;
    detailEl.classList.add("hidden");
    detailEl.innerHTML = "";
    listEl.parentElement.style.display = "";
    if (!S.items.length) emptyEl.classList.remove("hidden");
  }

  /* ---------- 数据 ---------- */
  function load() {
    fetch("/api/postcards", { headers: { "Cache-Control": "no-cache" } })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        S.items = (j && j.items) || [];
        renderList();
      })
      .catch(function () { S.items = []; renderList(); });
  }

  function modelHintText() {
    if (!S.models.length) return "没有可用的生图 Key，寄卡时只写文字";
    if (S.provider === "auto") return "自动：风景优先智谱，美食和建筑优先豆包";
    var m = S.models.filter(function (x) { return x.id === S.provider; })[0];
    return m ? ("固定用 " + m.label + " · " + m.model) : "已选模型";
  }

  function intervalHint() {
    var n = parseInt(S.intervalDays, 10) || 1;
    var cost = (S.costToday || 0) > 0 ? (" · 约 ¥" + Number(S.costToday).toFixed(2)) : "";
    var out = "今天已生成 " + (S.todayTotal || 0) + " 张（自动 " + S.dailyUsed + "）" + cost;
    if (n <= 1) return out + " · 每天最多 " + S.dailyLimit + " 张";
    if (!S.lastAutoAt) return out + " · 下一张随时";
    var d = new Date(S.lastAutoAt + n * 86400000);
    var pad = function (x) { return (x < 10 ? "0" : "") + x; };
    return out + " · 下一张 " + (d.getMonth() + 1) + "-" + pad(d.getDate()) +
      " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + " 之后";
  }

  function fillModels(j, saved) {
    S.models = (j && j.models) || [];
    S.provider = (j && j.provider) || "auto";
    S.withMini = !!(j && j.with_mini);
    S.stampMode = ((j && j.stamp_mode) === "place") ? "place" : "generic";
    S.enabled = !!(j && j.enabled);
    S.travelEnabled = !(j && j.travel_enabled === false);
    S.dailyLimit = String((j && j.daily_limit) || 1);
    S.dailyUsed = (j && j.daily_used) || 0;
    S.todayTotal = parseInt((j && j.today_total), 10) || 0;
    S.intervalDays = String((j && j.interval_days) || 1);
    S.lastAutoAt = (j && j.last_auto_at) || 0;
    S.costToday = (j && j.cost_today) || 0;
    S.costTotal = (j && j.cost_total) || 0;
    S.dir = (j && j.dir) || "";
    if (onChk) onChk.checked = !!(j && j.enabled);
    if (travelChk) travelChk.checked = !(j && j.travel_enabled === false);
    if (limitSel) {
      var iv = S.intervalDays;
      limitSel.value = (iv === "3" || iv === "7" || iv === "14") ? iv : "1";
      limitSel.disabled = false;
    }
    if (dailySel) {
      dailySel.value = (S.dailyLimit === "2" || S.dailyLimit === "3") ? S.dailyLimit : "1";
      dailySel.disabled = false;
    }
    if (limitHint) {
      limitHint.textContent = intervalHint();
      limitHint.title = S.dir ? ("图片目录：" + S.dir) : "";
    }
    modelSel.innerHTML = "";
    var auto = h("option", null, "自动（按画面挑）");
    auto.value = "auto";
    modelSel.appendChild(auto);
    S.models.forEach(function (m) {
      var o = h("option", null, m.label + " · " + m.model);
      o.value = m.id;
      modelSel.appendChild(o);
    });
    if (!S.models.some(function (x) { return x.id === S.provider; })) S.provider = "auto";
    modelSel.value = S.provider;
    miniSel.value = S.withMini ? "on" : "off";
    stampSel.value = S.stampMode;
    modelSel.disabled = false;
    miniSel.disabled = false;
    stampSel.disabled = false;
    // 2026-12-03：漏了这一行，开关会一直灰着点不动（loadModels 里禁用了它，这里必须放开）
    if (onChk) onChk.disabled = false;
    if (travelChk) travelChk.disabled = false;
    modelHint.textContent = (saved ? "已保存 · " : "") + modelHintText();
  }

  function loadModels() {
    if (!modelSel) return;
    modelSel.disabled = true;
    miniSel.disabled = true;
    stampSel.disabled = true;
    if (limitSel) limitSel.disabled = true;
    if (dailySel) dailySel.disabled = true;
    if (onChk) onChk.disabled = true;
    if (travelChk) travelChk.disabled = true;
    modelHint.textContent = "正在查可用模型…";
    fetch("/api/postcards/config", { headers: { "Cache-Control": "no-cache" } })
      .then(function (r) { return r.json(); })
      .then(function (j) { fillModels(j); })
      .catch(function () {
        S.models = []; S.provider = "auto";
        modelSel.innerHTML = "";
        var o = h("option", null, "自动（按画面挑）");
        o.value = "auto";
        modelSel.appendChild(o);
        modelSel.value = "auto";
        miniSel.value = "off";
        stampSel.value = "generic";
        modelSel.disabled = false;
        miniSel.disabled = false;
        stampSel.disabled = false;
        if (limitSel) limitSel.disabled = false;
        if (dailySel) dailySel.disabled = false;
        if (onChk) onChk.disabled = false;
        if (travelChk) travelChk.disabled = false;
        modelHint.textContent = "模型列表没读到，先按自动";
      });
  }

  function saveConfig() {
    var p = modelSel.value;
    var sm = stampSel.value;
    var wm = miniSel.value === "on";
    var on = !!(onChk && onChk.checked);
    var travelOn = !!(travelChk && travelChk.checked);
    var lim = limitSel ? limitSel.value : "1";
    modelSel.disabled = true;    miniSel.disabled = true;
    stampSel.disabled = true;
    if (limitSel) limitSel.disabled = true;
    if (dailySel) dailySel.disabled = true;
    if (onChk) onChk.disabled = true;
    if (travelChk) travelChk.disabled = true;
    modelHint.textContent = "保存中…";
    fetch("/api/postcards/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider: p, with_mini: wm, stamp_mode: sm,
                             enabled: on, travel_enabled: travelOn,
                             interval_days: parseInt(lim, 10) || 1,
                             daily_limit: parseInt(dailySel ? dailySel.value : S.dailyLimit, 10) || 1 })
    }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok, j: j }; });
    }).then(function (res) {
      if (!res.ok) throw new Error((res.j && res.j.detail) || "保存失败");
      fillModels(res.j, true);
    }).catch(function (e) {
      modelSel.disabled = false;
      miniSel.disabled = false;
      stampSel.disabled = false;
      if (limitSel) limitSel.disabled = false;
      if (dailySel) dailySel.disabled = false;
      if (onChk) onChk.disabled = false;
      if (travelChk) travelChk.disabled = false;
      modelSel.value = S.provider;
      miniSel.value = S.withMini ? "on" : "off";
      stampSel.value = S.stampMode;
      if (onChk) onChk.checked = !!S.enabled;
      if (travelChk) travelChk.checked = !!S.travelEnabled;
      if (limitSel) limitSel.value = S.intervalDays || "1";
      modelHint.textContent = (e && e.message) || "保存失败，还是按原来的";
    });
  }

  function syncTabCounts() {
    if (tabPostCount) tabPostCount.textContent = String(S.items.length);
    if (tabAlbumCount) tabAlbumCount.textContent = String(stampEntries().length);
    if (S.tab === "album") renderAlbum();
  }

  function renderList() {
    if (formEl) { formEl.remove(); formEl = null; }
    detailEl.classList.add("hidden");
    listEl.parentElement.style.display = "";
    syncTabCounts();
    listEl.innerHTML = "";
    countEl.textContent = S.items.length + " 张";
    if (!S.items.length) { emptyEl.classList.remove("hidden"); return; }
    emptyEl.classList.add("hidden");
    S.items.forEach(function (it, i) {
      var btn = h("button", "pc-thumb");
      if (cardSize(it).wide) btn.classList.add("wide");
      btn.style.zIndex = String(500 - i);
      btn.title = "点开看这张明信片";
      btn.appendChild(buildFront(it, true));
      btn.onclick = function () { openDetail(it); };
      listEl.appendChild(btn);
    });
  }

  function cardSize(it) {
    var w = it.img_w || 0, hh = it.img_h || 0;
    if (!w || !hh) { w = 148; hh = 100; }  // 没有图的纯文字片也按明信片横版走
    return { w: w, h: hh, wide: w / hh > 1.1 };
  }
  function applyRatio(node, it) {
    var s = cardSize(it);
    node.style.aspectRatio = s.w + " / " + s.h;
  }

  function postmarkSVG(it) {
    var place = (it.place || "").slice(0, 8);
    var d = fmt(it.date).replace(/-/g, ".");
    var ink = "rgba(38,42,48,0.72)";
    return '<svg viewBox="0 0 120 120" width="100%" height="100%">'
      + '<circle cx="60" cy="60" r="54" fill="none" stroke="' + ink + '" stroke-width="2.6"/>'
      + '<circle cx="60" cy="60" r="45" fill="none" stroke="' + ink + '" stroke-width="1" opacity=".6"/>'
      + '<text x="60" y="47" text-anchor="middle" font-size="16" fill="' + ink + '" letter-spacing="2">' + place + '</text>'
      + '<text x="60" y="72" text-anchor="middle" font-size="12" fill="' + ink + '" letter-spacing="1">' + d + '</text>'
      + '<path d="M18 84 Q 30 78 42 84 T 66 84 T 90 84 T 112 84" fill="none" stroke="' + ink + '" stroke-width="1.4" opacity=".7"/>'
      + '<path d="M18 92 Q 30 86 42 92 T 66 92 T 90 92 T 102 92" fill="none" stroke="' + ink + '" stroke-width="1.2" opacity=".55"/>'
      + '</svg>';
  }

  /* ---------- 画面那一面 ---------- */
  function buildFront(it, thumb) {
    var card = h("div", "pc-card");
    applyRatio(card, it);
    // 信箱列表用地址面小图（几十 KB），只有点开详情才加载 2K 原图。
    // 之前列表一次铺 7~60 张原图，Electron 在低显存机器上会直接白屏。
    var src = (thumb && it.mini_url) ? it.mini_url : it.image_url;
    if (src) {
      var img = h("img", "pc-front-img");
      img.src = src;
      img.alt = "";
      if (thumb) { img.loading = "lazy"; img.decoding = "async"; }
      img.onerror = function () {
        if (thumb && it.image_url && img.getAttribute("src") !== it.image_url) {
          img.src = it.image_url;   // 小图失败再退回原图
          return;
        }
        img.classList.add("blank");
        img.removeAttribute("src");
      };
      card.appendChild(img);
    } else {
      card.appendChild(h("div", "pc-front-img blank"));
      var plain = h("div", "pc-plain");
      plain.appendChild(h("div", "pc-plain-quote", (it.body || "").slice(0, 32)));
      plain.appendChild(h("div", "pc-plain-rule"));
      card.appendChild(plain);
    }
    card.appendChild(h("div", "pc-front-mark" + (src ? "" : " dark"), "POSTCARD"));
    var strip = h("div", "pc-front-strip");
    strip.appendChild(h("b", null, it.place || "路上"));
    if (it.ref_url) strip.appendChild(h("span", "pc-ref-tag", "实景参考"));
    strip.appendChild(h("span", null, fmt(it.date)));
    card.appendChild(strip);
    if (it.image_missing) card.appendChild(h("span", "pc-miss-tag", "原图文件缺失"));
    return card;
  }

  /* 手写：逐字轻微歪斜，模拟笔迹 */
  function handText(txt, size, noJitter) {
    var wrap = h("div", "pc-hand");
    var s = String(txt || "");
    var base = size || 16;
    for (var i = 0; i < s.length; i++) {
      var ch = s.charAt(i);
      if (ch === "\n") { wrap.appendChild(document.createElement("br")); continue; }
      var e = h("span", "hc", ch);
      if (!noJitter) {
        var r = (((i * 37) % 7) - 3) * 0.55;
        e.style.transform = "translateY(" + (((i * 17) % 3) - 1) * (base / 16) + "px) rotate(" + r.toFixed(2) + "deg)";
        e.style.fontSize = (base + (((i * 13) % 5) - 2) * 0.16) + "px";
      }
      wrap.appendChild(e);
    }
    return wrap;
  }

  /* ---------- 写字那一面（正面，按中国邮政版式） ---------- */
  function buildBack(it) {
    var ad = addrOf(it);
    var card = h("div", "pc-face pc-back-face");
    if (cardSize(it).wide) card.classList.add("wide");

    var hl = h("div", "pc-head-line");
    hl.appendChild(h("span", "en", "POST CARD"));
    hl.appendChild(h("span", "cn", "中国邮政明信片"));
    card.appendChild(hl);

    var body = h("div", "pc-back-body");

    var left = h("div", "pc-back-left");
    left.appendChild(handText(it.body || "", 15.5));
    if (it.mini_url) {
      var mw = h("div", "pc-mini");
      var mi = h("img");
      mi.src = it.mini_url;
      mi.alt = "";
      mw.appendChild(mi);
      left.appendChild(mw);
    }
    body.appendChild(left);

    var right = h("div", "pc-back-right");
    var rh = h("div", "pc-right-head");
    var zip = h("div", "pc-zip");
    (ad.zip || "").split("").forEach(function (d) { zip.appendChild(h("span", null, d)); });
    rh.appendChild(zip);
    var stamp = h("img", "pc-stamp-img");
    stamp.src = stampOf(it);
    stamp.alt = stampNameOf(it);
    stamp.title = stampNameOf(it) + " · 点开看高清邮票，可下载";
    stamp.onclick = function (ev) {
      ev.stopPropagation();   // 别把点击传给翻面
      openStampViewer(it);
    };
    rh.appendChild(stamp);
    right.appendChild(rh);

    var addr = h("div", "pc-addr");
    ad.lines.forEach(function (ln) {
      var row = h("div", "pc-addr-row");
      row.appendChild(handText(ln, 8.6, true));
      addr.appendChild(row);
    });
    right.appendChild(addr);
    right.appendChild(h("div", "pc-zip-label", "邮政编码"));
    body.appendChild(right);
    card.appendChild(body);

    var pm = h("div", "pc-postmark");
    pm.innerHTML = postmarkSVG(it);
    card.appendChild(pm);

    var foot = h("div", "pc-back-foot");
    foot.appendChild(h("div", null, "寄自 " + (it.place || "路上") + " · " + SENDER));
    foot.appendChild(h("div", null, fmt(it.date)));
    card.appendChild(foot);
    return card;
  }

  function openDetail(it) {
    S.cur = it; S.flipped = false;
    emptyEl.classList.add("hidden");
    listEl.parentElement.style.display = "none";
    detailEl.classList.remove("hidden");
    detailEl.innerHTML = "";

    var cs = cardSize(it);
    var box = h("div", "pc-flipbox");
    // 详情卡跟着窗口缩放：小屏别顶满，大屏别还是巴掌大
    box.style.width = cs.wide
      ? "min(clamp(360px, 44vw, 600px), 92vw)"
      : "min(clamp(300px, 38vw, 500px), 88vw)";
    box.style.maxWidth = "calc(100% - 8px)";
    flipper = h("div", "pc-flipper");
    flipper.style.aspectRatio = cs.w + " / " + cs.h;
    var front = buildFront(it, false);
    front.classList.add("pc-face", "pc-front-face");
    flipper.appendChild(front);
    flipper.appendChild(buildBack(it));
    flipper.onclick = function () { toggleFlip(); };
    box.appendChild(flipper);
    detailEl.appendChild(box);

    var tools = h("div", "pc-tools");
    var bFlip = h("button", "primary", "翻面");
    bFlip.onclick = toggleFlip;
    var bDl = h("button", null, "下载");
    bDl.onclick = function () { download(it, S.flipped ? "back" : "front"); };
    var bDel = h("button", null, "删除");
    bDel.onclick = function () { remove(it); };
    var bBack = h("button", null, "收起");
    bBack.onclick = backToList;
    tools.appendChild(bFlip); tools.appendChild(bDl); tools.appendChild(bDel); tools.appendChild(bBack);
    if (it.image_missing || it.mini_missing || it.stamp_missing) {
      var bFix = h("button", "primary", "补画缺失的图");
      bFix.onclick = function () { repair(it); };
      tools.appendChild(bFix);
    }
    detailEl.appendChild(tools);
  }

  function toggleFlip() {
    if (!flipper) return;
    S.flipped = !S.flipped;
    flipper.classList.toggle("flipped", S.flipped);
  }

  function remove(it) {
    if (!window.confirm("把这张明信片删掉？")) return;
    fetch("/api/postcards/" + it.id, { method: "DELETE" })
      .then(function () {
        S.items = S.items.filter(function (x) { return x.id !== it.id; });
        backToList(); renderList();
      })
      .catch(function () { alert("删除失败"); });
  }

  function repair(it) {
    if (S.busy) return;
    var miss = [];
    if (it.image_missing) miss.push("主图");
    if (it.mini_missing) miss.push("地址面小图");
    if (it.stamp_missing) miss.push("地点邮票");
    if (!window.confirm(
      "这张的" + miss.join("、") + "文件已经不在了。\n\n" +
      "要现在调生图模型补画吗？每补一张图约 0.14~0.2 元（智谱免费档 0 元），要等十几秒。\n" +
      "文字和这张明信片本身不会变。"
    )) return;
    S.busy = true;
    fetch("/api/postcards/" + it.id + "/repair", { method: "POST" })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        S.busy = false;
        if (!j || !j.item) throw new Error("bad");
        S.items = S.items.map(function (x) { return x.id === j.item.id ? j.item : x; });
        renderList();
        openDetail(j.item);
        alert((j.notes || []).join("\n") || "补好了");
      })
      .catch(function (e) {
        S.busy = false;
        alert("没补成：" + ((e && e.message) || "稍后再试"));
      });
  }

  /* ---------- 写一张 ---------- */
  function showForm() {
    if (formEl) return;
    detailEl.classList.add("hidden");
    listEl.parentElement.style.display = "none";
    emptyEl.classList.add("hidden");
    formEl = h("div", "pc-form");

    function field(labelTxt, node) {
      var wrap = h("div");
      wrap.appendChild(h("label", null, labelTxt));
      wrap.appendChild(node);
      formEl.appendChild(wrap);
      return node;
    }

    var place = field("地点", h("input"));
    place.placeholder = "青岛 / 徽州古城 / 牯牛降…";
    var title = field("这张的画面是什么", h("input"));
    title.placeholder = "海边栈桥的黄昏 / 老街的雨（画面都是横版 148×100）";

    var body = h("textarea");
    body.placeholder = "留空就让它自己写两句。";
    field("留言（可留空）", body);

    var row = h("div", "row2");
    var dStyle = h("div");
    dStyle.appendChild(h("label", null, "生成方式"));
    var sel = h("select");
    var o1 = h("option", null, "AI 旅行明信片 + 文字"); o1.value = "photo";
    var o2 = h("option", null, "纯文字"); o2.value = "text";
    sel.appendChild(o1); sel.appendChild(o2);
    dStyle.appendChild(sel);
    row.appendChild(dStyle);

    formEl.appendChild(row);

    function check(labelTxt, tip) {
      var w = h("label", "pc-check");
      var box = h("input");
      box.type = "checkbox";
      w.appendChild(box);
      w.appendChild(h("span", "t", labelTxt));
      w.appendChild(h("span", "d", tip));
      formEl.appendChild(w);
      return box;
    }

    var cbStamp = check("邮票换成这个地点的", "默认用内置的龙纹票，不花钱；勾了会多洗一张图");
    var cbMini = check("写字面贴一张同景点的小照片", "默认不贴；勾了会多洗一张图");
    cbStamp.checked = S.stampMode === "place";
    cbMini.checked = !!S.withMini;

    formEl.appendChild(h("div", "hint",
      "生图用信箱顶栏选的那家：大图约 15~30 秒，勾几项就多洗几张。出不来会降级成纯文字。"));
    var submit = h("button", "submit", "投进信箱");
    formEl.appendChild(submit);

    var cancel = h("button", "submit", "先不写了");
    cancel.style.background = "#efe9d8";
    cancel.style.color = "#5d5646";
    cancel.onclick = function () {
      formEl.remove(); formEl = null; backToList();
      if (!S.items.length) emptyEl.classList.remove("hidden");
    };
    formEl.appendChild(cancel);

    submit.onclick = function () {
      if (S.busy) return;
      S.busy = true;
      submit.disabled = true;
      submit.textContent = sel.value === "photo" ? "在写、在洗照片…" : "在写…";
      fetch("/api/postcards", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          place: place.value.trim(),
          title: title.value.trim(),
          body: body.value.trim(),
          style: sel.value,
          provider: S.provider || "auto",
          stamp_mode: cbStamp.checked ? "place" : "generic",
          with_mini: cbMini.checked
        })
      })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          S.busy = false;
          if (j && j.item) {
            S.items.unshift(j.item);
            formEl.remove(); formEl = null;
            if (j.note) alert(j.note);
            renderList();
            openDetail(S.items[0]);
          } else { throw new Error("bad"); }
        })
        .catch(function () {
          S.busy = false;
          submit.disabled = false;
          submit.textContent = "投进信箱";
          alert("没寄出去，稍后再试");
        });
    };

    listEl.parentElement.parentElement.appendChild(formEl);
  }

  function wrapText(ctx, text, maxW) {
    var lines = [], cur = "";
    for (var i = 0; i < text.length; i++) {
      var ch = text.charAt(i);
      if (ch === "\n") { lines.push(cur); cur = ""; continue; }
      var t = cur + ch;
      if (ctx.measureText(t).width > maxW && cur) { lines.push(cur); cur = ch; }
      else cur = t;
    }
    if (cur) lines.push(cur);
    return lines;
  }

  /* ---------- 合成图（下载 + 可测试） ---------- */
  function loadImgs(list, cb) {
    var pending = list.filter(function (x) { return x && x.url; }).length;
    var out = {};
    if (!pending) { cb(out); return; }
    list.forEach(function (x) {
      if (!x || !x.url) return;
      var im = new Image();
      im.onload = function () { out[x.key] = im; if (--pending === 0) cb(out); };
      im.onerror = function () { if (--pending === 0) cb(out); };
      im.src = x.url;
    });
  }

  var HAND = '"Zhi Mang Xing", "Ma Shan Zheng", KaiTi, serif';
  var SANS = "Microsoft YaHei, PingFang SC, sans-serif";
  var SERIF = "SimSun, Songti SC, serif";

  function renderCard(it, side, cb) {
    var cs = cardSize(it);
    var W = cs.wide ? 1200 : 900;
    var H = cs.wide ? Math.round(1200 * (9 / 16) * (cs.h / cs.w)) : 1200;
    if (cs.wide) H = Math.round(W * (cs.h / cs.w));
    var cv = document.createElement("canvas");
    cv.width = W; cv.height = H;
    var ctx = cv.getContext("2d");

    if (side === "front") {
      loadImgs([{ key: "main", url: it.image_url }], function (imgs) {
        var boxH = H * 0.855;
        ctx.fillStyle = "#fffdf7"; ctx.fillRect(0, 0, W, H);
        if (imgs.main && imgs.main.naturalWidth) {
          var iw = imgs.main.naturalWidth, ih = imgs.main.naturalHeight;
          var sc = Math.max(W / iw, boxH / ih);
          ctx.drawImage(imgs.main, (W - iw * sc) / 2, (boxH - ih * sc) / 2, iw * sc, ih * sc);
        } else {
          var g = ctx.createLinearGradient(0, 0, W, boxH);
          g.addColorStop(0, "#f4efe1"); g.addColorStop(1, "#ddd2b8");
          ctx.fillStyle = g; ctx.fillRect(0, 0, W, boxH);
          ctx.fillStyle = "#3a352c";
          ctx.font = Math.round(W * 0.038) + "px " + HAND;
          ctx.textAlign = "center"; ctx.textBaseline = "top";
          var tl = wrapText(ctx, (it.body || "").slice(0, 40), W - 180);
          var ty = boxH * 0.36;
          tl.slice(0, 7).forEach(function (ln) { ctx.fillText(ln, W / 2, ty); ty += Math.round(W * 0.075); });
          ctx.strokeStyle = "#c9bfa6"; ctx.lineWidth = 2;
          ctx.beginPath(); ctx.moveTo(W / 2 - 46, ty + 10); ctx.lineTo(W / 2 + 46, ty + 10); ctx.stroke();
          ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
        }
        ctx.fillStyle = "#fffdf7"; ctx.fillRect(0, boxH, W, H - boxH);
        ctx.strokeStyle = "#eee7d5"; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(0, boxH); ctx.lineTo(W, boxH); ctx.stroke();
        ctx.fillStyle = "#33302a";
        ctx.font = "600 " + Math.round(W * 0.043) + "px " + SANS;
        ctx.textBaseline = "middle";
        ctx.fillText((it.place || "路上").slice(0, 12), W * 0.048, H * 0.926);
        ctx.fillStyle = "#8e8774";
        ctx.font = Math.round(W * 0.03) + "px " + SANS;
        ctx.textAlign = "right";
        ctx.fillText(fmt(it.date), W - W * 0.048, H * 0.926);
        ctx.fillStyle = "rgba(255,255,255,0.92)";
        ctx.font = Math.round(W * 0.022) + "px " + SANS;
        ctx.fillText("P O S T C A R D", W - W * 0.045, H * 0.045);
        ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
        cb(cv);
      });
      return;
    }

    /* 写字那一面 */
    loadImgs([{ key: "stamp", url: stampOf(it) }, { key: "mini", url: it.mini_url }], function (imgs) {
      var pad = W * 0.062;
      var midX = W * 0.56;
      var headY = H * 0.062;
      var ruleY = H * 0.088;
      var bottom = H * 0.905;
      var ad = addrOf(it);

      ctx.fillStyle = "#fdfaf0"; ctx.fillRect(0, 0, W, H);
      ctx.strokeStyle = "#e8e0cc"; ctx.lineWidth = 2; ctx.strokeRect(1, 1, W - 2, H - 2);

      /* 抬头 */
      ctx.fillStyle = "#6b6455";
      ctx.font = Math.round(W * 0.019) + "px " + SANS;
      ctx.textBaseline = "alphabetic"; ctx.textAlign = "left";
      ctx.fillText("POST CARD", pad, headY);
      ctx.textAlign = "center";
      ctx.font = "600 " + Math.round(W * 0.029) + "px " + SERIF;
      ctx.fillStyle = "#4a4436";
      ctx.fillText("中国邮政明信片", W / 2, headY);
      ctx.textAlign = "left";
      ctx.strokeStyle = "#e8dfc9"; ctx.lineWidth = 1.6;
      ctx.beginPath(); ctx.moveTo(pad, ruleY); ctx.lineTo(W - pad, ruleY); ctx.stroke();

      /* 分割线 */
      ctx.strokeStyle = "#e2d8c0"; ctx.lineWidth = 1.6;
      ctx.beginPath(); ctx.moveTo(midX, ruleY + H * 0.02); ctx.lineTo(midX, bottom); ctx.stroke();

      /* 左：留言 */
      var msgBottom = bottom;
      var miniH = 0;
      if (imgs.mini) { miniH = W * 0.19; msgBottom = bottom - miniH - H * 0.03; }
      ctx.fillStyle = "#2d3a4a";
      var mfs = Math.round(W * 0.0335);
      ctx.font = mfs + "px " + HAND;
      ctx.textBaseline = "top";
      var lines = wrapText(ctx, it.body || "", midX - pad - W * 0.03);
      var y = ruleY + H * 0.04;
      for (var i = 0; i < lines.length && y < msgBottom - mfs; i++) {
        ctx.fillText(lines[i], pad, y);
        y += mfs * 1.72;
      }

      /* 地址面小照片（贴在留言右下，白边 + 轻微歪） */
      if (imgs.mini) {
        var mh = miniH, mw2 = mh * (imgs.mini.naturalWidth / imgs.mini.naturalHeight);
        ctx.save();
        ctx.translate(pad + mw2 / 2 + 6, bottom - mh / 2);
        ctx.rotate(-0.035);
        ctx.fillStyle = "#fffdf7";
        ctx.fillRect(-mw2 / 2 - 6, -mh / 2 - 6, mw2 + 12, mh + 12);
        ctx.drawImage(imgs.mini, -mw2 / 2, -mh / 2, mw2, mh);
        ctx.restore();
      }

      /* 右：邮编框 + 邮票 */
      var x0 = midX + W * 0.035;
      var bw = W * 0.021, bh = W * 0.027, bg = 2;
      ctx.strokeStyle = "#cd8b86"; ctx.lineWidth = 1.2;
      ctx.fillStyle = "#3a4a63";
      ctx.font = Math.round(W * 0.016) + "px " + HAND;
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      var digits = (ad.zip || "").split("");
      for (var k = 0; k < 6; k++) {
        var bx = x0 + k * (bw + bg);
        ctx.strokeRect(bx, ruleY + H * 0.014, bw, bh);
        if (digits[k]) ctx.fillText(digits[k], bx + bw / 2, ruleY + H * 0.014 + bh / 2 + 1);
      }
      ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";

      if (imgs.stamp) {
        var sw = W * 0.125, sh2 = sw * (imgs.stamp.naturalHeight / imgs.stamp.naturalWidth);
        var sx = W - pad - sw, sy = ruleY + H * 0.008;
        ctx.save();
        ctx.globalCompositeOperation = "multiply";
        ctx.fillStyle = "#fffdf7"; ctx.fillRect(sx, sy, sw, sh2);
        ctx.drawImage(imgs.stamp, sx, sy, sw, sh2);
        ctx.restore();
        // 邮戳压在票的左侧、别贴到卡片右边缘（之前往右偏，1200px 下载图里会被裁掉一截）
        var post = { x: sx + sw * 0.14, y: sy + sh2 * 0.62, r: W * 0.054 };
        ctx.save();
        ctx.translate(post.x, post.y); ctx.rotate(-0.2);
        ctx.strokeStyle = "rgba(90,76,56,0.5)"; ctx.lineWidth = 2.2;
        ctx.beginPath(); ctx.arc(0, 0, post.r, 0, Math.PI * 2); ctx.stroke();
        ctx.beginPath(); ctx.arc(0, 0, post.r * 0.84, 0, Math.PI * 2); ctx.stroke();
        ctx.fillStyle = "rgba(90,76,56,0.58)";
        ctx.font = Math.round(W * 0.019) + "px " + SANS;
        ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText((it.place || "").slice(0, 7), 0, -W * 0.012);
        ctx.fillText(fmt(it.date).replace(/-/g, "."), 0, W * 0.016);
        ctx.restore();
      }

      /* 名址线 + 手写地址 */
      ctx.textAlign = "left"; ctx.textBaseline = "alphabetic";
      var aStep = H * 0.105;
      var aTop = ruleY + (bottom - ruleY) * 0.40;
      aTop = Math.min(aTop, bottom - aStep * (ad.lines.length - 1) - H * 0.05);
      var aFont = Math.round(W * 0.0245);
      ad.lines.forEach(function (ln, idx) {
        var ly = aTop + idx * aStep;
        ctx.strokeStyle = "#e3dac4"; ctx.lineWidth = 1.4;
        ctx.beginPath(); ctx.moveTo(x0, ly + aFont * 0.5); ctx.lineTo(W - pad, ly + aFont * 0.5); ctx.stroke();
        ctx.fillStyle = "#2d3a4a";
        ctx.font = aFont + "px " + HAND;
        ctx.fillText(ln, x0 + W * 0.006, ly);
      });

      ctx.fillStyle = "#a49b86";
      ctx.font = Math.round(W * 0.018) + "px " + SANS;
      ctx.textAlign = "right";
      ctx.fillText("邮政编码", W - pad, bottom + H * 0.012);

      /* 落款 */
      ctx.fillStyle = "#8d8570";
      ctx.font = Math.round(W * 0.021) + "px " + SANS;
      ctx.textAlign = "left";
      ctx.fillText("寄自 " + (it.place || "路上") + " · " + SENDER, pad, H - H * 0.035);
      ctx.textAlign = "right";
      ctx.fillText(fmt(it.date), W - pad, H - H * 0.035);
      ctx.textAlign = "left";
      cb(cv);
    });
  }

  function download(it, side) {
    (document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve()).then(function () {
      renderCard(it, side, function (cv) {
        cv.toBlob(function (blob) {
          if (!blob) return;
          var a = document.createElement("a");
          a.href = URL.createObjectURL(blob);
          a.download = "明信片-" + (it.place || "路上") + "-" + fmt(it.date) + (side === "back" ? "-写字面" : "-画面") + ".png";
          document.body.appendChild(a); a.click();
          setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1200);
        }, "image/png");
      });
    });
  }

  /* ---------- 绑定顶栏按钮 ---------- */
  function boot() {
    var btn = document.getElementById("btnMail");
    if (!btn) return;
    btn.onclick = function () { open(); };
  }

  // 异步渲染出错也留提示，不把面板留成空白
  window.addEventListener("error", function (ev) {
    if (S.open) showPcError(ev.error || ev.message);
  });
  window.addEventListener("unhandledrejection", function (ev) {
    if (S.open) showPcError(ev.reason || "渲染失败");
  });

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();

  window.__postcard = {
    open: open, close: close, render: renderCard,
    items: function () { return S.items; }, showForm: showForm, addr: ADDR_FALLBACK
  };
})();


