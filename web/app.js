/* 小桌 · 前端对话逻辑（第 2 周：WebSocket 优先）
   对应文档 6.2~6.5：
   - WS 主通道：user_message → ack → message（回复按 client_id 路由）
   - 断线重连：resume(last_acked_seq) 补发增量，末尾 resume_done
   - outbox 串行补发，last_acked_seq 持久化
   - WS 断开时降级 HTTP 轮询 + HTTP 发送兜底
   - system_warning 独立渲染，不走角色气泡 */
(function () {
  "use strict";

  var LS = {
    session: "deskpet_session_id",
    client: "deskpet_client_id",
    seq: "deskpet_last_acked_seq",
    token: "deskpet_access_token",
    outbox: "deskpet_outbox",
    autoplay: "deskpet_autoplay",
    prefs: "deskpet_prefs_cache",     // 上一次拿到的设置（首帧就用它，别等接口）
  };

  // 2026-11-19：注销 Service Worker 并清掉旧缓存。
  // 本地应用不需要离线缓存，它只会让界面一直停在旧版本——用户改了看不到，就是这个。
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.getRegistrations().then(function (rs) {
      rs.forEach(function (r) { r.unregister(); });
    }).catch(function () {});
    if (window.caches && caches.keys) {
      caches.keys().then(function (ks) {
        ks.forEach(function (k) { caches.delete(k); });
      }).catch(function () {});
    }
  }

  var state = {
    sessionId: localStorage.getItem(LS.session) || null,
    clientId: localStorage.getItem(LS.client) || newClientId(),
    lastAckedSeq: parseInt(localStorage.getItem(LS.seq) || "0", 10),
    accessToken: localStorage.getItem(LS.token) || "",
    outbox: JSON.parse(localStorage.getItem(LS.outbox) || "[]"),
    autoPlay: localStorage.getItem(LS.autoplay) !== "0",   // 默认开，可一键关
    charId: "", _roleLoaded: false,
    _keys: { session: LS.session, seq: LS.seq, outbox: LS.outbox },
  };

  /* K670：每个角色是一套独立界面 —— 各记各的会话/待发队列，切换角色不会接错会话、
     也不会把上一个角色没发出去的消息发到新角色这边。默认角色兼容旧的单键。 */
  function roleKey(base, cid) { return (cid && cid !== "default") ? (base + "::" + cid) : base; }

  function newClientId() {
    var id = "c-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
    localStorage.setItem(LS.client, id);
    return id;
  }

  function saveState() {
    var keys = state._keys || { session: LS.session, seq: LS.seq, outbox: LS.outbox };
    localStorage.setItem(keys.session, state.sessionId || "");
    localStorage.setItem(keys.seq, String(state.lastAckedSeq));
    localStorage.setItem(LS.token, state.accessToken);
    localStorage.setItem(keys.outbox, JSON.stringify(state.outbox));
    localStorage.setItem(LS.autoplay, state.autoPlay ? "1" : "0");
    // 默认角色继续写旧键，兼容旧脚本/旧版本读 deskpet_session_id
    if (!state.charId || state.charId === "default") {
      if (keys.session !== LS.session) localStorage.setItem(LS.session, state.sessionId || "");
      if (keys.outbox !== LS.outbox) localStorage.setItem(LS.outbox, JSON.stringify(state.outbox));
    }
  }

  function reqHeaders() {
    var h = { "Content-Type": "application/json" };
    if (state.accessToken) h["X-Access-Token"] = state.accessToken;
    return h;
  }

  function api(path, options) {
    return fetch(path, options).then(function (res) {
      if (res.status === 401) { openSettings(); throw new Error("unauthorized"); }
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.json();
    });
  }

  /* ---------- DOM ---------- */
  var messagesEl = document.getElementById("messages");
  var inputEl = document.getElementById("input");
  var sendBtn = document.getElementById("sendBtn");
  var statusDot = document.getElementById("statusDot");
  var statusText = document.getElementById("statusText");
  var settingsPanel = document.getElementById("settingsPanel");
  var settingsBtn = document.getElementById("settingsBtn");
  var asstCfgBtn = document.getElementById("asstCfgBtn");
  var petStateBtn = document.getElementById("petStateBtn");
  var settingsClose = document.getElementById("settingsClose");
  var saveSettingsBtn = document.getElementById("saveSettingsBtn");
  var newSessionBtn = document.getElementById("newSessionBtn");
  var tokenInput = document.getElementById("tokenInput");

  function setStatus(kind) {
    statusDot.className = "dot " + kind;
    if (kind === "online") statusText.textContent = "在线";
    else if (kind === "offline") statusText.textContent = "它暂时不在家";
    else if (kind === "thinking") statusText.textContent = "在想…";
    else if (kind === "speaking") statusText.textContent = "在说…";
    else if (kind === "listening") statusText.textContent = "在听…";
    else statusText.textContent = "连接中";
    // 记一下当前状态，回复渲染完只在"还在想"时收回在线，避免打断"在说…"
    statusDot.dataset.kind = kind;
  }
  function statusBack() {
    if (statusDot.dataset.kind === "thinking" || statusDot.dataset.kind === "listening") setStatus("online");
  }

  function scrollBottom() { messagesEl.scrollTop = messagesEl.scrollHeight; }

  function updateLastAcked(seq) {
    if (typeof seq === "number" && seq > state.lastAckedSeq) {
      state.lastAckedSeq = seq;
      saveState();
    }
  }

  /* ---------- 等待体验：本地先给个反应，别让人对着空白发呆 ---------- */
  var typingEl = null;
  function showTyping() {
    removeTyping();
    var wrap = document.createElement("div");
    wrap.className = "msg assistant";
    wrap.setAttribute("data-typing", "1");
    var avatar = document.createElement("div");
    avatar.className = "avatar";
    paintBotAvatar(avatar);   // 跟正式消息同一个头像，不再写死"桌"字
    var body = document.createElement("div");
    body.className = "msg-body";
    var bubble = document.createElement("div");
    bubble.className = "bubble typing-bubble";
    // 只留三个跳动的点，不写"我想想""查一查"这类文字——写出来反而假
    bubble.innerHTML = '<span class="dots"><i></i><i></i><i></i></span>';
    body.appendChild(bubble);
    wrap.appendChild(avatar);
    wrap.appendChild(body);
    messagesEl.appendChild(wrap);
    scrollBottom();
    typingEl = wrap;
    // 状态符号（C1 疑问）：等待回复时在头像角上冒一个，收到回复就收
    if (window.Sym) window.Sym.start("q");
  }

  /* 空状态（F 类素材，2026-11-21）：一条消息都没有时才露，来了第一条就收。
     只在"没有消息、也没有正在等回复"时显示——别和"正在想"抢版面。 */
  var chatEmptyEl = document.getElementById("chatEmpty");
  // 空态插图跟着性别走：选了女生就别摆那张男生的房间图（2026-12-01）。
  // 素材缺了就只留文字，绝不拿异性图顶替。
  function emptyIllustration() {
    var g = (prefs && prefs["pet.gender"]) || "male";
    return g === "female" ? "/img/empty-chat-f.webp" : "/img/empty-chat.png";
  }
  function updateEmptyState() {
    if (!chatEmptyEl) return;
    var n = messagesEl ? messagesEl.children.length : 0;
    var img = chatEmptyEl.querySelector("img");
    if (img) {
      if (!img.dataset.bound) {
        img.dataset.bound = "1";
        img.addEventListener("error", function () { img.style.visibility = "hidden"; });
        img.addEventListener("load", function () { img.style.visibility = ""; });
      }
      var want = emptyIllustration();
      if (img.getAttribute("src") !== want) img.src = want;
      // 设置还没到手时不知道性别，先别露图，免得闪一张错的
      if (!prefsReady) img.style.visibility = "hidden";
    }
    chatEmptyEl.hidden = !(n === 0 && !typingEl);
  }

  function removeTyping() {
    if (typingEl && typingEl.parentNode) typingEl.parentNode.removeChild(typingEl);
    typingEl = null;
    // 只收自己起的那个"?"——否则回复一到就把刚冒出来的"!"（模型失败）一起抹了
    if (window.Sym && window.Sym.current && window.Sym.current() === "q") window.Sym.stop();
    statusBack();
    updateEmptyState();
  }

  /* 打字机：内容其实已经全到了，一个字一个字往外蹦，纯粹是把等待摊平。
     含链接的不做（会切碎链接），太长的也不做（等得比加载还久）。 */
  function typeInto(el, text) {
    if (text.length > 220 || /https?:\/\//.test(text)) {
      el.textContent = text;
      return;
    }
    el.textContent = "";
    var i = 0;
    var step = Math.max(12, Math.min(40, Math.floor(900 / Math.max(text.length, 1))));
    (function tick() {
      i += 1;
      el.textContent = text.slice(0, i);
      if (i < text.length) {
        setTimeout(tick, step);
      } else {
        el.textContent = text;
        scrollBottom();
      }
    })();
  }

  function notifyIfHidden(m) {
    if (!document.hidden) return;
    var txt = String(m.content || "").slice(0, 60);
    if (!txt) return;
    document.title = "· " + ((window.PET&&window.PET.name)||"小桌") + "找你";
    try {
      if (window.Notification && Notification.permission === "granted") {
        new Notification(((window.PET&&window.PET.name)||"小桌") + "找你", { body: txt, tag: "deskpet", silent: false });
      }
    } catch (e) {}
  }

  function clearProactiveNotice() {
    document.title = ((window.PET&&window.PET.name)||"小桌") + " · AI 对话桌宠";
  }

  /* ---------- 分段队列（2026-11-19 用户定） ----------
     文字和语音一起排队：文字先出，语音播完，才出下一段。
     他插话的瞬间，后面还没露面的段落全部作废——已经生成了也不发了。 */
  var replyQueue = [];
  var queueBusy = false;
  var enqueuedReplySeq = {};

  /* 真·语音消息（用户发语音/电话录音，或 bubble.py 明确标成 voice 的回复）才按语音气泡画。
     文字聊天的回复即使为了「自动播报/点播放」缓存了 mp3，content_type 仍是 text，
     不能因为挂过 audio 就把文字气泡变成语音气泡（2026-12-23 修）。 */
  function isVoiceMessage(m) {
    if (!m) return false;
    if (m.content_type === "voice") return true;
    if (m.role === "user" && (m.input_mode === "voice" || m.input_mode === "call")) return true;
    return false;
  }
  function voiceCanAutoPlayMain() {
    if (window.__mainWinHidden) return false;
    if (window.VoiceBus && typeof window.VoiceBus.canAutoPlay === "function") {
      return window.VoiceBus.canAutoPlay("main", !window.__mainWinHidden);
    }
    return true;
  }
  function voicePlayBegin() {
    if (window.VoiceBus) { try { window.VoiceBus.begin("main"); } catch (e) {} }
  }
  function voicePlayEnd() {
    if (window.VoiceBus) { try { window.VoiceBus.end(); } catch (e) {} }
  }

  function splitSegments(m) {
    var raw = String(m.content || "");
    if (m.role !== "assistant" || isVoiceMessage(m) || !pref("chat.split_bubbles", true)) {
      return [raw];
    }
    // K674 交付层：后端按句拆好的气泡优先（含历史补算）；保留旧的双换行拆法兜底
    if (Array.isArray(m.bubbles) && m.bubbles.length) {
      var bs = m.bubbles.map(function (b) {
        return typeof b === "string" ? b : String((b && b.text) || "");
      }).filter(function (x) { return String(x || "").trim(); });
      if (bs.length > 1) return bs;
    }
    var parts = raw.split(/\n{2,}/).filter(function (x) { return x.trim(); });
    return parts.length > 1 ? parts : [raw];
  }

  function cancelReplyQueue() {
    replyQueue = [];
    queueBusy = false;
    try { audioEl.pause(); } catch (e) {}
    if (typeof stopSystemSpeech === "function") stopSystemSpeech();
    if (typeof voiceLightStop === "function") voiceLightStop();
    voicePlayEnd();
    playingSeq = null;
    updatePlayBtns();
  }

  function enqueueReply(m) {
    var seqKey = (m && m.role !== "user" && m.seq) ? String(m.seq) : "";
    if (seqKey) {
      // WS 推送 / 重连补发 / HTTP 兜底都走这里：同一条只入队一次，绝不重复合成、重复出声。
      if (enqueuedReplySeq[seqKey]) return;
      if (document.querySelector('[data-seq="' + seqKey + '-0"]')) return;
      enqueuedReplySeq[seqKey] = Date.now();
    }
    var parts = splitSegments(m);
    parts.forEach(function (text, i) {
      replyQueue.push({ m: m, text: text, idx: i, total: parts.length });
    });
    pumpReplyQueue();
  }

  function pumpReplyQueue() {
    if (queueBusy) return;
    var seg = replyQueue.shift();
    if (!seg) return;
    queueBusy = true;
    var node = appendSegment(seg.m, seg.text, seg.idx, seg.total);
    if (!node) { queueBusy = false; pumpReplyQueue(); return; }
    scrollBottom();
    var next = function () { queueBusy = false; pumpReplyQueue(); };

    if (!state.autoPlay || suppressAutoPlay || window.__focusOn || !seg.text.trim()) {
      // 不播报：按"读一段"的节奏往下走；K674 起优先用后端交付层算好的停顿
      var _bd = (seg.m.bubbles && seg.m.bubbles[seg.idx] && typeof seg.m.bubbles[seg.idx] === "object") ? seg.m.bubbles[seg.idx] : null;
      var _wait = (_bd && Number(_bd.delay_ms) > 0) ? Number(_bd.delay_ms)
        : Math.min(2500, Math.max(700, String(seg.text || "").length * 150));
      setTimeout(next, Math.min(4000, Math.max(400, _wait)));
      return;
    }
    // 语音消息不自动播（微信也不自动放）：等主人点气泡自己按播放，免得两条一起响
    if (isVoiceMessage(seg.m)) {
      setTimeout(next, 400);
      return;
    }
    if (!voiceCanAutoPlayMain()) {
      // 另一个窗口正在用（或主窗收起来了）：这里只显示文字，不抢着念。
      setTimeout(next, 400);
      return;
    }

    var finished = false;
    function done() {
      if (finished) return;
      finished = true;
      voicePlayEnd();
      playingSeq = null; updatePlayBtns();
      if (window.robotSentenceEnd) window.robotSentenceEnd();
      next();
    }
    var storedClip = seg.m.audio ? String(seg.m.audio) : "";
    if (storedClip) {
      voicePlayBegin();
      audioEl.src = "/api/voice/clip/" + encodeURIComponent(storedClip);
      audioEl.currentTime = 0;
      audioEl.onended = done;
      audioEl.onerror = done;
      voiceLightArm(seg.text, seg.m.emotion || lastReplyEmotion);
      var pcl = (window.DeskPetPan ? window.DeskPetPan.play(audioEl) : audioEl.play());
      playingSeq = seg.m.seq;
      updatePlayBtns();
      if (pcl && pcl.catch) pcl.catch(done);
      return;
    }
    fetchAudioUrl(seg.text, seg.m.source, seg.m.emotion,
                  (seg.idx === seg.total - 1 && seg.m.role !== "user")
                    ? { session_id: state.sessionId, seq: seg.m.seq } : null).then(function (url) {
      if (!url) { done(); return; }
      if (!voiceCanAutoPlayMain()) { done(); return; }
      voicePlayBegin();
      audioEl.src = url;
      audioEl.onended = done;
      audioEl.onerror = done;
      voiceLightArm(seg.text, seg.m.emotion || lastReplyEmotion);
      var pr = (window.DeskPetPan ? window.DeskPetPan.play(audioEl) : audioEl.play());
      playingSeq = seg.m.seq;
      updatePlayBtns();
      if (pr && pr.catch) pr.catch(done);
    }).catch(function (err) {
      if (err && err.system) {
        if (!voiceCanAutoPlayMain()) { done(); return; }
        voicePlayBegin();
        playingSeq = seg.m.seq;
        updatePlayBtns();
        speakBySystem(seg.text, done, seg.m.emotion);
        return;
      }
      done();
    });
  }

  var DAY_MS = 86400000;
  function dayKeyOf(t) {
    if (!t) return "";
    var d = new Date(Number(t));
    if (isNaN(d.getTime())) return "";
    return d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate();
  }
  function dayLabelOf(t) {
    var d = new Date(Number(t)), now = new Date();
    if (isNaN(d.getTime())) return "";
    var today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    var that = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    var diff = Math.round((today - that) / DAY_MS);
    if (diff === 0) return "今天";
    if (diff === 1) return "昨天";
    if (d.getFullYear() !== now.getFullYear()) {
      return d.getFullYear() + "年" + (d.getMonth() + 1) + "月" + d.getDate() + "日";
    }
    return (d.getMonth() + 1) + "月" + d.getDate() + "日";
  }
  function prevMsgEl(node) {
    var p = node ? node.previousElementSibling : messagesEl.lastElementChild;
    while (p && !(p.classList && p.classList.contains("msg"))) p = p.previousElementSibling;
    return p;
  }
  function nextMsgEl(node) {
    var p = node ? node.nextElementSibling : null;
    while (p && !(p.classList && p.classList.contains("msg"))) p = p.nextElementSibling;
    return p;
  }
  function insertDayLabelIfNeeded(msg, before, dayKey, time) {
    if (!dayKey) return;
    var prev = prevMsgEl(before);
    var next = before && before.classList && before.classList.contains("msg")
      ? before : nextMsgEl(before);
    var samePrev = prev && prev.getAttribute("data-day") === dayKey;
    var sameNext = next && next.getAttribute("data-day") === dayKey;
    if (samePrev || sameNext) return;
    var label = document.createElement("div");
    label.className = "day-label";
    label.setAttribute("data-day", dayKey);
    label.textContent = dayLabelOf(time);
    if (before && before.parentNode === messagesEl) messagesEl.insertBefore(label, before);
    else messagesEl.appendChild(label);
  }

  // K674「为什么提这个」：点开看这轮真的用了哪些记忆、来源是哪、怎么改/删
  var _WHY_SRC_CLASS = {
    "你告诉我的": "told", "我猜的": "guess", "聊过的一件事": "episode",
    "我记下的你的情况": "profile", "以前的聊天": "summary"
  };
  function _whyBuild(box, data) {
    var items = (data && data.items) || [];
    box.innerHTML = "";
    if (!items.length) {
      var empty = document.createElement("div");
      empty.className = "why-empty";
      empty.textContent = (data && data.note) || "这条回复当时没用到记忆。";
      box.appendChild(empty);
      return;
    }
    items.forEach(function (it) {
      var row = document.createElement("div");
      row.className = "why-item";
      var head = document.createElement("div");
      head.className = "why-head";
      var tag = document.createElement("span");
      var label = it.source_label || "记忆里的一条";
      tag.className = "why-src " + (_WHY_SRC_CLASS[label] || "memory");
      tag.textContent = label;
      head.appendChild(tag);
      if (it.time_text) {
        var tm = document.createElement("span");
        tm.className = "why-time";
        tm.textContent = it.time_text;
        head.appendChild(tm);
      }
      if (it.permission) {
        var pm = document.createElement("span");
        pm.className = "why-perm";
        pm.textContent = it.permission;
        head.appendChild(pm);
      }
      row.appendChild(head);
      var tx = document.createElement("div");
      tx.className = "why-text";
      tx.textContent = it.text || "";
      row.appendChild(tx);
      if (it.source_text) {
        var org = document.createElement("div");
        org.className = "why-origin";
        org.textContent = (it.source_kind === "user_stated" ? "你当时说：" : "当时的原话：") + "「" + it.source_text + "」";
        row.appendChild(org);
      }
      if (it.editable_hint) {
        var hint = document.createElement("div");
        hint.className = "why-hint";
        hint.textContent = it.editable_hint;
        row.appendChild(hint);
      }
      box.appendChild(row);
    });
    var foot = document.createElement("div");
    foot.className = "why-foot";
    var note = document.createElement("span");
    note.textContent = "来源分开标，不混着算“我记得”。";
    foot.appendChild(note);
    var link = document.createElement("a");
    link.href = "memory.html";
    link.target = "_blank";
    link.textContent = "去“它记得的你”核对 / 改 / 删 →";
    foot.appendChild(link);
    box.appendChild(foot);
  }
  function attachWhyButton(bd, m) {
    var wrap = document.createElement("div");
    wrap.className = "msg-why";
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "why-btn";
    btn.textContent = "为什么提这个";
    btn.title = "看看这轮回复用了哪些记忆、来源是哪";
    var panel = null;
    var loading = false;
    btn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      if (panel) {
        panel.style.display = panel.style.display === "none" ? "block" : "none";
        return;
      }
      if (loading) return;
      var mid = m.id || m.message_id || "";
      if (m.memory_why && m.memory_why.items) {
        panel = document.createElement("div");
        panel.className = "why-panel";
        _whyBuild(panel, m.memory_why);
        wrap.appendChild(panel);
        return;
      }
      if (!mid) return;
      loading = true;
      btn.disabled = true;
      fetch("/api/memory/provenance?message_id=" + encodeURIComponent(mid))
        .then(function (r) { return r.json(); })
        .then(function (d) {
          panel = document.createElement("div");
          panel.className = "why-panel";
          _whyBuild(panel, d || {});
          wrap.appendChild(panel);
        })
        .catch(function () {
          panel = document.createElement("div");
          panel.className = "why-panel";
          _whyBuild(panel, { items: [], note: "没查到这条的记忆出处。" });
          wrap.appendChild(panel);
        })
        .then(function () { loading = false; btn.disabled = false; });
    });
    wrap.appendChild(btn);
    bd.appendChild(wrap);
  }

  // 单段渲染：一个头像 + 一个气泡（最后一段挂来源角标和播放按钮）
  function appendSegment(m, text, i, total, anchor) {
    // 2026-11-19：去重。WS 推送走队列、恒定轮询走 immediate 两条路，
    // 极端时序下同一 seq 可能各来一次——画之前先看 DOM 里有没有，避免双份气泡。
    if (document.querySelector('[data-seq="' + m.seq + '-' + i + '"]')) return null;
    var isUser = m.role === "user";
    var msg = document.createElement("div");
    msg.className = "msg " + (isUser ? "user" : (m.role === "proactive" ? "proactive" : "assistant"));
    msg.setAttribute("data-seq", m.seq + "-" + i);
    // 2026-12-16：删除权收尾——记住这条消息的库 id / 会话 / 有没有语音，供「⋯」菜单删掉这一条
    if (m.id) msg.setAttribute("data-mid", m.id);
    msg.setAttribute("data-sess", m.session_id || state.sessionId || "");
    if (m.audio) msg.setAttribute("data-audio", "1");
    var dayKey = dayKeyOf(m.time);
    if (dayKey) msg.setAttribute("data-day", dayKey);

    var av = document.createElement("div");
    av.className = "avatar";
    if (isUser) { paintAvatar(av); } else { paintBotAvatar(av); }

    var bd = document.createElement("div");
    bd.className = "msg-body";

    // 名字（2026-11-19 用户要求显示）：小字压在气泡上方
    var nm = isUser ? (userProfile.nickname || "").trim()
                    : (m.role === "proactive" ? "" : (botProfile.nickname || "").trim());
    if (nm && pref("chat.show_name", true)) {
      var nameEl = document.createElement("div");
      nameEl.className = "msg-name";
      nameEl.textContent = nm;
      bd.appendChild(nameEl);
    }

    // 气泡上方"状态栏"（细节层 ⑤）：动作/表情只跟第一口气泡走，后面不重复贴（K674）
    var _bracket = (i === 0) ? autoBracketFor(m) : "";
    if (!isUser && _bracket) {
      var br = document.createElement("div");
      br.className = "msg-bracket";
      br.textContent = _bracket;
      bd.appendChild(br);
      // 机器人形态：同一条动作显示在眼睛下面（只在黑屏开着时，别在普通聊天里乱冒）
      var rm = document.getElementById("robotMode");
      if (rm && !rm.hidden && window.robotShowBracket) window.robotShowBracket(_bracket);
    }

    var bubble = document.createElement("div");
    bubble.className = "bubble";
    var voiceTextEl = null;
    // 只有真正的语音消息（content_type=voice / 用户发语音）才画语音气泡；
    // 文字回复为了自动播报/回放挂过 mp3 也只算文字消息，重开页面仍是文字 + 播放按钮。
    var isVoiceMsg = isVoiceMessage(m) && !!m.audio;
    if (isVoiceMsg) {
      // 语音消息：气泡里只有录音本身（学微信），文字收在下面，长按→「转文字」才露出来
      bubble.classList.add("bubble-voice");
      // 电话里聊完的那段录音，落回来就是一条普通语音消息，只多一个小标签（2026-12-05 主人定）
      if (m.input_mode === "call") {
        var _ct = document.createElement("div");
        _ct.className = "call-tag";
        _ct.textContent = "电话录音";
        bd.insertBefore(_ct, bubble);
      }
      var _vb = voiceBubble(m.audio, text, m.audio_ms || 0, false, isUser ? "me" : "asst");
      bubble.appendChild(_vb);
      if (text) {
        voiceTextEl = voiceText(text);
        _vb._textEl = voiceTextEl;
      }
    } else if (m.role === "assistant" && pref("chat.typewriter", false)) {
      typeInto(bubble, text);
    } else {
      bubble.appendChild(linkify(text));
    }
    bd.appendChild(bubble);
    if (isUser && i === 0 && m.attachments && m.attachments.length) {
      bd.appendChild(asstChatFiles(m.attachments));
    }
    if (voiceTextEl) bd.appendChild(voiceTextEl);   // 「转文字」展开后的文字泡，落在语音气泡下面
    // 声纹判定（2026-12-01）：只给用户自己的语音挂一句，自己看得到、不打扰对方
    if (isUser && isVoiceMsg && m.speaker) {
      var spk = document.createElement("div");
      spk.className = "speaker-tag " + (m.speaker === "other" ? "other" : "self");
      spk.textContent = m.speaker === "other" ? "听着不像你"
                      : (m.speaker === "enroll" ? "音色已记下" : "声音：你");
      if (m.speaker_score) spk.title = "相似度 " + m.speaker_score;
      bd.appendChild(spk);
    }

    if (m.role === "assistant" && i === total - 1 && !isVoiceMsg) {
      var meta = document.createElement("div");
      meta.className = "msg-meta";
      if (m.source && pref("search.show_source_tag", true)) {
        var tag = document.createElement("span");
        tag.className = "src-tag";
        tag.textContent = "刚查的";
        tag.title = "这条回复用过外部资料（" + String(m.source).replace("web:", "") + "）";
        meta.appendChild(tag);
      }
      var playBtn = document.createElement("button");
      playBtn.className = "play-btn";
      playBtn.setAttribute("data-play", m.seq);
      playBtn.textContent = "播放";
      playBtn.addEventListener("click", function () { toggleTTS(m.seq, m.content, m.source, m.emotion, m.audio || ""); });
      meta.appendChild(playBtn);
      // K640：情绪闭环反馈——👍/👎/纠正会同时调整当前情绪与关联记忆权重（不硬删）
      if (m.id) {
        [["up", "👍", "回得好，记下这份感觉"], ["down", "👎", "回得不对，别记成事实"], ["correct", "纠正", "刚才记错了，改一下"]].forEach(function (it) {
          var fb = document.createElement("button");
          fb.type = "button";
          fb.className = "fb-btn";
          fb.textContent = it[1];
          fb.title = it[2];
          fb.addEventListener("click", function (ev) {
            ev.stopPropagation();
            if (fb.dataset.done) return;
            meta.querySelectorAll(".fb-btn").forEach(function (x) { x.disabled = true; });
            fetch("/api/pet/emotion/feedback", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ kind: it[0], session_id: state.sessionId || "", message_id: m.id })
            }).then(function (r) { return r.json(); }).then(function (d) {
              if (d && d.ok) {
                fb.dataset.done = "1";
                var done = document.createElement("span");
                done.className = "fb-done";
                done.textContent = d.duplicate ? "已经记过啦" : (it[0] === "up" ? "记下了，今天也开心一点" : (it[0] === "down" ? "记下了，这条记忆会往后退一点" : "记下了，这条记忆会改轻一点"));
                meta.appendChild(done);
              } else {
                meta.querySelectorAll(".fb-btn").forEach(function (x) { x.disabled = false; });
              }
            }).catch(function () {
              meta.querySelectorAll(".fb-btn").forEach(function (x) { x.disabled = false; });
            });
          });
          meta.appendChild(fb);
        });
      }
      // 2026-12-01 主人说：文字气泡只留一个「播放」，别再跟一个「语音」——两个按钮说的是同一件事，看着像 bug。
      // （语音消息走上面的语音气泡，本来就不进这块 meta）
      bd.appendChild(meta);
    }

    // K674：这条回复真的用过记忆才挂“为什么提这个”，没用到就不加按钮
    if (m.role === "assistant" && i === total - 1
        && ((m.memory_why && m.memory_why.count) || m.has_memory_why || (m.memory_why && m.memory_why.items && m.memory_why.items.length))) {
      attachWhyButton(bd, m);
    }

    // 2026-12-16：每条已落库的消息挂「⋯」（复制 / 删掉这一条）；没落库的临时气泡没有 id，不挂
    if (m.id) attachMsgMore(msg, bd);

    // 顺序决定位置：自己＝气泡在前、头像在最后（靠右）；对方相反
    if (isUser) { msg.appendChild(bd); msg.appendChild(av); }
    else { msg.appendChild(av); msg.appendChild(bd); }
    var before = (anchor && anchor.parentNode === messagesEl) ? anchor : null;
    insertDayLabelIfNeeded(msg, before, dayKey, m.time);
    if (before) messagesEl.insertBefore(msg, before);
    else messagesEl.appendChild(msg);
    ensureOrder();           // 2026-12-01：几条加载路径可能乱序回来，这里按 seq 归一
    trimPlayMeta();          // 2026-12-01：只给最后一条回复挂「播放」，历史那几条不重复挂
    updateEmptyState();
    return msg;
  }

  /* 消息顺序兜底：data-seq 是 "seq-段号"，按它排；顺序本来就对时零成本。 */
  var _ordT = 0;
  function ensureOrder() {
    var nodes = Array.from(messagesEl.children).filter(function (el) {
      return el.classList && el.classList.contains("msg") && el.getAttribute("data-seq");
    });
    if (nodes.length < 2) return;
    function key(el) {
      var p = String(el.getAttribute("data-seq") || "0-0").split("-");
      return (parseInt(p[0], 10) || 0) * 100 + (parseInt(p[1], 10) || 0);
    }
    var bad = false;
    for (var i = 1; i < nodes.length; i++) { if (key(nodes[i]) < key(nodes[i - 1])) { bad = true; break; } }
    if (!bad) return;
    clearTimeout(_ordT);
    _ordT = setTimeout(function () {
      var ns = Array.from(messagesEl.children).filter(function (el) {
        return el.classList && el.classList.contains("msg") && el.getAttribute("data-seq");
      });
      ns.sort(function (a, b) { return key(a) - key(b); });
      ns.forEach(function (n) { messagesEl.appendChild(n); });
    }, 30);
  }

  // 只留最后一条回复下面的播放键；前面那些气泡的 meta 全部收掉（主人反馈：每条底下都有，像一堆重复按钮）
  var _metaTrimPending = false;
  function trimPlayMeta() {
    if (_metaTrimPending) return;
    _metaTrimPending = true;
    (window.requestAnimationFrame || setTimeout)(function () {
      _metaTrimPending = false;
      var es = document.querySelectorAll("#messages .msg-meta");
      for (var k = 0; k < es.length - 1; k++) {
        if (es[k] && es[k].parentNode) es[k].parentNode.removeChild(es[k]);
      }
    });
  }

  /* 往上翻历史（2026-12-01 主人要求）：滚到顶就往前拉一页，位置不跳。 */
  var _olderLoading = false, _oldestSeq = null;
  function noteOldest(m) {
    if (m && m.seq > 0 && (_oldestSeq === null || m.seq < _oldestSeq)) _oldestSeq = m.seq;
  }
  function loadOlder() {
    if (_olderLoading || !_oldestSeq || _oldestSeq <= 1) return;
    _olderLoading = true;
    var anchor = messagesEl.firstElementChild;
    var h0 = messagesEl.scrollHeight, top0 = messagesEl.scrollTop;
    api("/api/session/" + state.sessionId + "/messages?before_seq=" + _oldestSeq + "&limit=60")
      .then(function (data) {
        var list = (data && data.messages) || [];
        if (!list.length) { _oldestSeq = 1; return; }
        suppressAutoPlay = true;
        list.forEach(function (m) {
          appendSegment(m, m.content || "", 0, 1, anchor);
          noteOldest(m);
        });
        suppressAutoPlay = false;
        messagesEl.scrollTop = top0 + (messagesEl.scrollHeight - h0);
      })
      .catch(function () {})
      .then(function () { _olderLoading = false; });
  }
  messagesEl.addEventListener("scroll", function () {
    if (messagesEl.scrollTop < 70) loadOlder();
  }, { passive: true });

  function renderMessage(m, immediate) {
  // 差分：助手这条带了情绪就换脸（素材没到会回退主图，不会破图）
  // 2026-11-27：强度也进来了——同情绪但强度变了，机器人眼睛的幅度/速度要跟着变
  if (m && m.role !== "user" && m.emotion) {
    var _newExpr = m.emotion;
    var _newInt = Number(m.emotion_intensity || 0);
    var _exprChanged = _newExpr !== faceExpr;
    var _intChanged = typeof faceIntensity === "undefined" || Math.abs(_newInt - faceIntensity) > 0.15;
    if (_exprChanged || _intChanged) {
      faceExpr = _newExpr;
      faceIntensity = _newInt;
      document.querySelectorAll("[data-bot-avatar]").forEach(function (img) {
        img.src = botAvatarPath(faceExpr);
      });
      var _head = document.querySelector(".pet-avatar");
      if (_head) paintBotAvatar(_head);
      // 机器人眼睛：传情绪+强度，强度决定挑夸张还是含蓄的表情
      if (window.robotMood) window.robotMood(faceExpr, false, _newInt);
    }
  }
  // 2026-12-16：新回复带情绪时，把「心情」（和气泡上方那个小括号同源）告诉外壳，
  // 让形象卡片 / 迷你窗自动播对应的动作（开心→开心跃动、有点生气→傲娇生气…）。
  // 只在「新消息」路径发；历史加载 / 重连补发（immediate / suppressAutoPlay）不发，免得一进页面乱播。
  if (m && m.role !== "user") lastReplyEmotion = String(m.emotion || "calm");
  if (m && m.role !== "user" && m.emotion && !immediate && !suppressAutoPlay) {
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({
          shellMood: {
            emotion: String(m.emotion),
            intensity: Number(m.emotion_intensity || 0),
            bracket: (typeof autoBracketFor === "function" ? autoBracketFor(m) : "")
          }
        }, "*");
      }
    } catch (e) {}
  }
    if (m.role === "assistant") removeTyping();
    if (!String(m.content || "").trim() && !(m.attachments && m.attachments.length)) return;      // 危机空回复不画气泡；K314 纯附件消息要画

    // 历史 / 重连补发：一次性铺开，不排队
    if (immediate || suppressAutoPlay) {
      if (document.querySelector('[data-seq^="' + m.seq + '-"]')) return;
      var parts = splitSegments(m);
      for (var i = 0; i < parts.length; i++) appendSegment(m, parts[i], i, parts.length);
      scrollBottom();
      return;
    }
    // 新消息：进队列，一段一段来
    playNotifyTone();     // 提示音效（设置里开关；历史加载不走这条，不会一进页面就叮）
    enqueueReply(m);
    if (m.role === "proactive") notifyIfHidden(m);
  }

  // 提示音效：回复出现时一声很轻的「叮」，Web Audio 现场合成，不带音频文件。
  // 只在设置 voice.sound_effect 开着时播；浏览器要求用户先有过交互，聊天天然满足。
  var _toneCtx = null;
  function playNotifyTone() {
    try {
      if (!pref("voice.sound_effect", false)) return;
      var AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!_toneCtx) _toneCtx = new AC();
      if (_toneCtx.state === "suspended") _toneCtx.resume();
      var t = _toneCtx.currentTime;
      [[660, 0.00], [880, 0.09]].forEach(function (a) {
        var osc = _toneCtx.createOscillator();
        var gain = _toneCtx.createGain();
        osc.type = "sine";
        osc.frequency.value = a[0];
        gain.gain.setValueAtTime(0.0001, t + a[1]);
        gain.gain.exponentialRampToValueAtTime(0.05, t + a[1] + 0.015);  // 很轻
        gain.gain.exponentialRampToValueAtTime(0.0001, t + a[1] + 0.16);
        osc.connect(gain); gain.connect(_toneCtx.destination);
        osc.start(t + a[1]); osc.stop(t + a[1] + 0.18);
      });
    } catch (e) { /* 音效失败不影响对话 */ }
  }
  window.playNotifyTone = playNotifyTone;


  var suppressAutoPlay = false;

  /* 把消息里的链接渲染成可点击的 <a>，同时让朗读层能认出"这里是个链接"。
     支持裸链接和 [文字](链接) 两种写法。 */
  /* ── 长按复制一条消息（手机常用；桌面选中复制照旧） ── */
var _copyTipEl = null;
function copyTip(msg) {
  if (!_copyTipEl) {
    _copyTipEl = document.createElement("div");
    _copyTipEl.id = "copytip";
    document.body.appendChild(_copyTipEl);
  }
  _copyTipEl.textContent = msg;
  _copyTipEl.classList.add("on");
  clearTimeout(_copyTipEl._t);
  _copyTipEl._t = setTimeout(function () { _copyTipEl.classList.remove("on"); }, 1400);
}
(function wireLongPressCopyGlobal() {
  var timer = null;
  var current = null;
  function cancel() { if (timer) { clearTimeout(timer); timer = null; current = null; } }

  // 兜底：老浏览器 / http 局域网（非安全上下文）没有 clipboard API
  function legacyCopy(text) {
    try {
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "readonly");
      ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
      document.body.appendChild(ta);
      ta.select();
      ta.setSelectionRange(0, ta.value.length);
      var ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch (e) { return false; }
  }

  function doCopy(text) {
    var legacy = function () {
      if (!legacyCopy(text)) copyTip("没复制成功，长按选中试试");
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        // 不依赖 promise 回执：有些环境它永远不落地
        navigator.clipboard.writeText(text).then(function () {}, legacy);
        setTimeout(function () {}, 0);
      } catch (e) { legacy(); }
    } else { legacy(); }
  }
  window.__msgCopyText = doCopy;   // 2026-12-16：「⋯」菜单的「复制这段」复用这一套（含兜底）

  function bubbleOf(t) { return (t && t.closest) ? t.closest(".msg .bubble") : null; }

  document.addEventListener("pointerdown", function (ev) {
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    var el = bubbleOf(ev.target);
    if (!el) return;
    // 语音气泡的长按是「转文字」，别顺带把气泡上的时长复制一遍（2026-12-01）
    if (el.classList.contains("bubble-voice")) return;
    cancel();
    current = el;
    timer = setTimeout(function () {
      timer = null;
      var s = current ? String(current.textContent || "") : "";
      current = null;
      if (!s || !s.trim()) return;
      copyTip("已复制这段");   // 先给回执，别等系统
      doCopy(s);
    }, 520);
  }, true);
  ["pointerup", "pointercancel", "pointerleave", "pointermove", "scroll"].forEach(function (t) {
    document.addEventListener(t, cancel, true);
  });
})();

/* ── 消息「⋯」菜单 + 删掉这一条（2026-12-16，删除权收尾）──
   主聊天窗里每条已落库的消息都挂一个很小的「⋯」：复制这段 / 删掉这一条。
   删除走和聊天记录页同一个接口 /api/memory/delete/confirm（本机限定、硬删、连语音一起清），
   删之前把话说清楚：删了它就不记得了，找不回来。
   长按复制的老手感原样保留（长按气泡直接复制）；右键 / 点「⋯」才出菜单。 */
function attachMsgMore(msg, bd) {
  if (!msg || !bd || msg.querySelector(".msg-act")) return;
  var act = document.createElement("div");
  act.className = "msg-act";
  var more = document.createElement("button");
  more.type = "button";
  more.className = "msg-more";
  more.textContent = "⋯";
  more.title = "复制 / 删掉这一条";
  more.setAttribute("aria-label", "更多操作");
  more.addEventListener("click", function (ev) {
    ev.stopPropagation();
    openMsgMenu(msg, more);
  });
  act.appendChild(more);
  bd.appendChild(act);
}

var _msgMenuEl = null, _msgMenuRow = null;
function msgMenuClose() {
  if (_msgMenuEl) _msgMenuEl.classList.remove("on");
  _msgMenuRow = null;
}
function msgMenuEnsure() {
  if (_msgMenuEl) return _msgMenuEl;
  var el = document.createElement("div");
  el.id = "msgmenu";
  el.className = "msgmenu";
  el.innerHTML = '<button type="button" data-a="copy">复制这段</button>' +
                 '<button type="button" data-a="del" class="danger">删掉这一条…</button>';
  el.addEventListener("click", function (ev) {
    var b = ev.target && ev.target.closest ? ev.target.closest("button[data-a]") : null;
    if (!b) return;
    var row = _msgMenuRow, a = b.getAttribute("data-a");
    msgMenuClose();
    if (!row) return;
    if (a === "copy") {
      var bub = row.querySelector(".bubble");
      var s = bub ? String(bub.textContent || "").trim() : "";
      if (!s) return;
      copyTip("已复制这段");
      try { if (window.__msgCopyText) window.__msgCopyText(s); } catch (e) {}
    } else if (a === "del") {
      openMsgDelete(row);
    }
  });
  document.body.appendChild(el);
  _msgMenuEl = el;
  return el;
}
function openMsgMenu(row, anchor, atX, atY) {
  if (!row) return;
  var el = msgMenuEnsure();
  _msgMenuRow = row;
  el.classList.add("on");
  var ar = (anchor && anchor.getBoundingClientRect) ? anchor.getBoundingClientRect() : row.getBoundingClientRect();
  var mw = el.offsetWidth || 136, mh = el.offsetHeight || 72;
  var vw = window.innerWidth || document.documentElement.clientWidth || 360;
  var vh = window.innerHeight || document.documentElement.clientHeight || 640;
  var left = (typeof atX === "number") ? atX : ar.left;
  var top = (typeof atY === "number") ? atY + 2 : ar.bottom + 4;
  left = Math.max(6, Math.min(vw - mw - 6, left));
  if (top + mh > vh - 6) top = (typeof atY === "number") ? Math.max(6, atY - mh - 4) : Math.max(6, ar.top - mh - 4);
  el.style.left = left + "px";
  el.style.top = top + "px";
}
document.addEventListener("pointerdown", function (ev) {
  if (_msgMenuEl && _msgMenuEl.classList.contains("on")) {
    if (!(ev.target && ev.target.closest && ev.target.closest("#msgmenu"))) msgMenuClose();
  }
}, true);
messagesEl.addEventListener("scroll", msgMenuClose, { passive: true });
window.addEventListener("scroll", msgMenuClose, true);
window.addEventListener("resize", msgMenuClose);
// 桌面右键：消息上直接开同一张菜单（点在链接上时让系统菜单出来，方便复制链接）
messagesEl.addEventListener("contextmenu", function (ev) {
  var t = ev.target;
  if (t && t.closest && t.closest("a")) return;
  var row = t && t.closest ? t.closest(".msg[data-mid]") : null;
  if (!row) return;
  ev.preventDefault();
  openMsgMenu(row, null, ev.clientX, ev.clientY);
});

var _msgDelMask = null, _msgDelBox = null, _msgDelRow = null;
function msgDelClose() {
  if (_msgDelMask && _msgDelMask.parentNode) _msgDelMask.parentNode.removeChild(_msgDelMask);
  if (_msgDelBox && _msgDelBox.parentNode) _msgDelBox.parentNode.removeChild(_msgDelBox);
  _msgDelMask = null; _msgDelBox = null; _msgDelRow = null;
}
function openMsgDelete(row) {
  var mid = row && row.getAttribute ? row.getAttribute("data-mid") : "";
  if (!mid) return;
  msgDelClose();
  msgMenuClose();
  _msgDelRow = row;
  var hasAudio = !!row.querySelector(".bubble-voice") || row.getAttribute("data-audio") === "1";
  var mask = document.createElement("div");
  mask.className = "cm-mask";
  var box = document.createElement("div");
  box.className = "cm-box";
  box.innerHTML =
    '<div class="cm-title">删掉这一条？</div>' +
    '<div class="cm-body">删了它就不记得了，找不回来。' +
      (hasAudio ? '这条的语音也会一起删掉，不只是列表里看不见。' : '') + '</div>' +
    '<div class="cm-note" id="msgDelErr" style="color:#d9534f;min-height:1em"></div>' +
    '<div class="cm-actions">' +
      '<button class="ghost-btn" type="button" id="msgDelCancel">算了</button>' +
      '<button class="cm-ok" type="button" id="msgDelOk">删掉这一条</button>' +
    '</div>';
  mask.addEventListener("click", msgDelClose);
  box.querySelector("#msgDelCancel").addEventListener("click", msgDelClose);
  box.querySelector("#msgDelOk").addEventListener("click", msgDelConfirm);
  document.body.appendChild(mask);
  document.body.appendChild(box);
  _msgDelMask = mask; _msgDelBox = box;
  try { box.querySelector("#msgDelOk").focus(); } catch (e) {}
}
function msgDelConfirm() {
  var row = _msgDelRow, box = _msgDelBox;
  if (!row || !box) return;
  var ok = box.querySelector("#msgDelOk"), err = box.querySelector("#msgDelErr");
  var mid = row.getAttribute("data-mid") || "";
  if (!mid) return;
  var sid = row.getAttribute("data-sess") || state.sessionId || "";
  ok.disabled = true; ok.textContent = "正在删…"; err.textContent = "";
  fetch("/api/memory/delete/confirm", {
    method: "POST",
    headers: reqHeaders(),
    body: JSON.stringify({ session_id: sid, message_ids: [mid], hard: true })
  }).then(function (r) {
    return r.json().then(function (d) {
      if (!r.ok) throw new Error((d && (d.detail || d.error)) || ("HTTP " + r.status));
      return d;
    });
  }).then(function (d) {
    if (!box || !box.parentNode) return;
    // deleted 是"真删掉几条"；是 0 就别把眼前这条抹掉，库里其实还在
    if (!d || !d.deleted) {
      ok.disabled = false; ok.textContent = "删掉这一条";
      err.textContent = "没删掉：库里已经找不到这条了，刷新一下看看。";
      return;
    }
    // 一条回复可能分成几段画（data-seq = seq-段号），同一个 message id 的行全摘掉
    var rows = messagesEl.querySelectorAll('.msg[data-mid]');
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].getAttribute("data-mid") === mid) rows[i].remove();
    }
    // 顺手收掉空了的日子条（那天最后一条被删掉后，日子小条不该孤零零挂着）
    var labs = messagesEl.querySelectorAll(".day-label[data-day]");
    for (var k = 0; k < labs.length; k++) {
      var dk = labs[k].getAttribute("data-day");
      if (!messagesEl.querySelector('.msg[data-day="' + dk + '"]')) labs[k].remove();
    }
    msgDelClose();
    copyTip("删掉了");
    try { updateEmptyState(); trimPlayMeta(); } catch (e) {}
  }).catch(function (e) {
    if (!box || !box.parentNode) return;
    ok.disabled = false; ok.textContent = "再试一次";
    err.textContent = "没删成：" + (e.message || e);
  });
}
document.addEventListener("keydown", function (ev) {
  if (ev.key !== "Escape") return;
  if (_msgDelBox) msgDelClose();
  else msgMenuClose();
});

function linkify(text) {
    var frag = document.createDocumentFragment();
    var pat = /\[([^\]]+)\]\((https?:\/\/[^)]+)\)|(https?:\/\/[^\s，。；）)]+)/gi;
    var last = 0, m;
    while ((m = pat.exec(String(text || ""))) !== null) {
      if (m.index > last) {
        frag.appendChild(document.createTextNode(String(text).slice(last, m.index)));
      }
      var label = m[1] || m[3];
      var href = m[2] || m[3];
      var a = document.createElement("a");
      a.href = href;
      a.textContent = label;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.className = "msg-link";
      frag.appendChild(a);
      last = pat.lastIndex;
    }
    if (last < String(text || "").length) {
      frag.appendChild(document.createTextNode(String(text).slice(last)));
    }
    return frag;
  }

  function renderTemp(content, tempId, attachments) {
    var wrap = document.createElement("div");
    wrap.className = "msg user";
    wrap.setAttribute("data-temp", tempId);
    // 临时气泡也要带头像（2026-11-19）：之前这里漏了，导致新会话里
    // 自己发的消息没头像，刷新后从服务器重拉才出现——表现就是"新会话没头像"。
    var av = document.createElement("div");
    av.className = "avatar";
    paintAvatar(av);
    var bd = document.createElement("div");
    bd.className = "msg-body";
    var bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = content;
    var st = document.createElement("div");
    st.className = "msg-state";
    st.textContent = "发送中…";
    bd.appendChild(bubble);
    if (attachments && attachments.length) bd.appendChild(asstChatFiles(attachments));
    bd.appendChild(st);
    // 用户消息：气泡在前、头像在后（靠右），跟 appendSegment 一致
    wrap.appendChild(bd);
    wrap.appendChild(av);
    messagesEl.appendChild(wrap);
    scrollBottom();
  }

  function resolveAck(clientMsgId, seq, messageId) {
    var el = document.querySelector('[data-temp="' + clientMsgId + '"]');
    if (!el) return;
    el.removeAttribute("data-temp");
    el.setAttribute("data-seq", seq);
    // 2026-12-16：落库成功了才有 id——补上「⋯」入口，刚发出去的话也能删
    if (messageId) {
      el.setAttribute("data-mid", messageId);
      el.setAttribute("data-sess", state.sessionId || "");
      var bd = el.querySelector(".msg-body");
      if (bd) attachMsgMore(el, bd);
    }
    var st = el.querySelector(".msg-state");
    if (st) st.remove();
  }

  function markFailed(clientMsgId, text) {
    var el = document.querySelector('[data-temp="' + clientMsgId + '"]');
    if (!el) return;
    var st = el.querySelector(".msg-state");
    if (st) { st.textContent = text || "未发送，重连后自动补发"; st.className = "msg-state failed"; }
  }

  function renderSystemWarning(m) {
    var el = document.createElement("div");
    var isFail = (m.kind === "llm_failed") || (m.type === "llm_failed");   // kind 是 WS 路径带的细分
    if (isFail && window.Sym) {          // 状态符号 C2：出错冒一下"!"，2.5 秒后自己收
      window.Sym.start("bang");
      setTimeout(function () { if (window.Sym.current && window.Sym.current() === "bang") window.Sym.stop(); }, 2500);
    }
    el.className = "system-warning level-" + (m.level || "low") + (isFail ? " sw-failed" : "");
    var title = isFail ? "模型没接上"
              : (m.level === "high" ? "重要提醒" : (m.level === "medium" ? "提醒" : "小提示"));
    var head = document.createElement("div");
    head.className = "sw-title";
    head.textContent = title;
    var body = document.createElement("div");
    body.className = "sw-content";
    body.textContent = m.content;
    el.appendChild(head);
    el.appendChild(body);
    if (m.help_channels && m.help_channels.length) {
      var ch = document.createElement("div");
      ch.className = "sw-channels";
      ch.textContent = "求助渠道：" + m.help_channels.join("、");
      el.appendChild(ch);
    }
    messagesEl.appendChild(el);
    scrollBottom();
  }

  /* ---------- WebSocket ---------- */
  var ws = null;
  var wsTimer = null;
  var wsAttempt = 0;
  var pollTimer = null;

  function wsUrl() {
    var proto = location.protocol === "https:" ? "wss:" : "ws:";
    var url = proto + "//" + location.host + "/ws?session_id=" + encodeURIComponent(state.sessionId) +
      "&client_id=" + encodeURIComponent(state.clientId);
    if (state.accessToken) url += "&token=" + encodeURIComponent(state.accessToken);
    return url;
  }

  function connectWS() {
    if (!state.sessionId) return;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    if (wsTimer) { clearTimeout(wsTimer); wsTimer = null; }
    setStatus("connecting");
    try {
      ws = new WebSocket(wsUrl());
    } catch (e) {
      scheduleReconnect();
      return;
    }
    ws.onopen = function () {
      wsAttempt = 0;
      ws.send(JSON.stringify({ type: "resume", session_id: state.sessionId, last_acked_seq: state.lastAckedSeq }));
      flushOutbox();
    };
    ws.onmessage = function (ev) {
      var m;
      try { m = JSON.parse(ev.data); } catch (e) { return; }
      handleWS(m);
    };
    ws.onclose = function () {
      ws = null;
      setStatus("offline");
      scheduleReconnect();
      startPolling();
    };
    ws.onerror = function () {
      if (ws) ws.close();
    };
  }

  function scheduleReconnect() {
    if (wsTimer) return;
    var delay = Math.min(1000 * Math.pow(2, wsAttempt), 15000);
    wsAttempt++;
    wsTimer = setTimeout(function () { wsTimer = null; connectWS(); }, delay);
  }

  function handleWS(m) {
    switch (m.type) {
      case "ack":
        resolveAck(m.client_msg_id, m.seq, m.message_id);
        updateLastAcked(m.seq);
        break;
      case "message":
        // 2026-12-16：WS 推来的消息字段叫 message_id，DOM 里统一用 data-mid 记；补个别名给「⋯」菜单用
        if (m && !m.id && m.message_id) m.id = m.message_id;
        renderMessage(m);
        updateLastAcked(m.seq);
        setStatus("online");
        break;
      case "resume_done":
        updateLastAcked(m.latest_seq);
        setStatus("online");
        // 不再停轮询：手机端 WS 常常"假在线"（readyState 还是 OPEN，但实际已收不到帧），
        // 只靠推送会漏消息。保留低频轮询兜底，去重由 data-seq 保证不会画重复。
        startPolling();
        break;
      case "system_warning":
        renderSystemWarning(m);
        // 状态符号 C2（2026-11-21）：模型没接上时冒一下"!"，2.5 秒后收。
        // 界面走 WS，所以这条路径才是真正会触发的那条（HTTP 那条也补了，双保险）。
        if ((m.kind === "llm_failed" || m.type === "llm_failed") && window.Sym) {
          window.Sym.start("bang");
          setTimeout(function () {
            if (window.Sym.current && window.Sym.current() === "bang") window.Sym.stop();
          }, 2500);
        }
        break;
      case "pong":
        break;
      case "error":
        if (m.code === "unauthorized") openSettings();
        break;
    }
  }

  /* ---------- AI 工作台总管（K305）：只读 SSE 遥测 + 确定性审批卡 ----------
     子任务进度与审批直接来自本地 Workbench Hub，不经过总管 LLM；
     审批必须在这里由人点按钮，总管没有任何批准工具。 */
  var asst = { started: false, enabled: false, lead: "workbuddy", leadModel: "", leadEffort: "", avail: null, approvals: {}, progress: [], es: null, statusTimer: null, lastEventId: 0, pendingFiles: [], uploading: 0, uploadErr: "", artifacts: {}, artifactsLoaded: false, bubbles: {}, dismissed: {}, bubbleRefreshTimer: null, tasks: [], memory: [], notes: [], memoryStats: {}, notesLoaded: false, wmQuery: "", wmKind: "", wmTaskHits: [], wmOut: "", wmOutTitle: "", wmFormOpen: false, wmEditId: "", wmBusy: false, wmToast: "", workStatus: {}, barExpanded: false, pendingReports: [] };
  var ASST_ACTIVE_STATES = { queued: 1, running: 1, waiting_approval: 1, working: 1, pending: 1, in_progress: 1, paused: 1 };
  function asstIsActiveStatus(st) { return !!ASST_ACTIVE_STATES[String(st || "").toLowerCase()]; }
  function asstTaskStatus(r) { return String((r && (r.status || r.task_status || r.card_status)) || "").toLowerCase(); }
  function asstTaskThread(r) { return String((r && (r.thread_id || r.task_id)) || ""); }
  function asstFmtClock(ms) {
    if (!ms) return "";
    try {
      var d = new Date(Number(ms));
      return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
    } catch (e) { return ""; }
  }
  function asstNowMs() { return Date.now(); }

  function asstPlatformName(p) {
    var k = String(p || "").toLowerCase();
    if (k === "qwen_cn" || k === "qwen" || k === "千问") k = "qoder_cn";
    return ({ workbuddy: "WorkBuddy", qoder_cn: "Qoder CN", doubao: "豆包", xiaohuanxiong: "小浣熊" })[k] || (p || "工作台");
  }

  // K321：统一昵称（小桌=自己；小布=WorkBuddy；小豆=豆包；小千=千问/Qoder CN，兼容 qwen_cn；小浣=小浣熊）
  var ASST_NICK = { self: "小桌", workbuddy: "小布", qoder_cn: "小千", doubao: "小豆", xiaohuanxiong: "小浣" };
  var ASST_LEAD_NICK = { workbuddy: "小布", doubao: "小豆" };
  function asstNickname(p) {
    var k = String(p || "").toLowerCase();
    if (k === "qwen_cn" || k === "qwen" || k === "千问") k = "qoder_cn";
    return ASST_NICK[k] || "";
  }
  function asstPlatLabel(p) {
    var n = asstNickname(p), l = asstPlatformName(p);
    return n ? (n + " · " + l) : l;
  }
  function asstNickSuffix(p) {
    var n = asstNickname(p);
    return n ? "（" + n + "）" : "";
  }
  function asstFmtElapsed(ms) {
    ms = Math.max(0, Number(ms || 0));
    if (ms < 1000) return "刚刚";
    var s = Math.floor(ms / 1000);
    if (s < 60) return s + " 秒";
    if (s < 3600) return Math.floor(s / 60) + " 分钟";
    if (s < 86400) return Math.floor(s / 3600) + " 小时";
    return Math.floor(s / 86400) + " 天";
  }
  function asstBubbleStatusLabel(st) {
    return ({ queued: "进行中", running: "进行中", waiting_approval: "待审批", done: "完成", failed: "失败", cancelled: "搁置" })[st] || st || "进行中";
  }
  function asstProjectName(p) {
    var s = String(p || "").replace(/\\/g, "/").replace(/\/+$/, "").trim();
    if (!s) return "";
    var i = s.lastIndexOf("/");
    return (i >= 0 ? s.slice(i + 1) : s).slice(0, 60);
  }
  function asstUpsertBubble(tid, patch) {
    if (!tid) return;
    var old = asst.bubbles[tid] || { task_id: tid, platform: "", title: "", status: "queued", tier: "quiet", celebrate: "", created_at: Date.now(), updated_at: Date.now(), elapsed_ms: 0 };
    var b = Object.assign({}, old, patch || {});
    b.task_id = tid;
    b.nickname = asstNickname(b.platform) || "工作台";
    b.platform_label = asstPlatLabel(b.platform);
    if (!b.status_label) b.status_label = asstBubbleStatusLabel(b.status);
    if (!b.created_at) b.created_at = Date.now();
    b.updated_at = patch && patch.updated_at ? patch.updated_at : Date.now();
    if (!b.elapsed_ms) b.elapsed_ms = Math.max(0, b.updated_at - b.created_at);
    asst.bubbles[tid] = b;
  }
  function asstMergeBubbleStatus(rows) {
    (rows || []).forEach(function (b) {
      if (!b || !b.task_id) return;
      var patch = Object.assign({}, b);
      patch.nickname = b.nickname || asstNickname(b.platform);
      patch.platform_label = b.platform_label || asstPlatLabel(b.platform);
      asstUpsertBubble(b.task_id, patch);
    });
    asstRenderBubbles();
  }
  function asstScheduleBubbleRefresh() {
    if (asst.bubbleRefreshTimer) return;
    asst.bubbleRefreshTimer = setTimeout(function () {
      asst.bubbleRefreshTimer = null;
      asstRefreshStatus();
    }, 700);
  }
  function asstMemoryFor(taskId, threadId) {
    var rows = asst.memory || [];
    for (var i = 0; i < rows.length; i++) {
      var m = rows[i] || {};
      if ((taskId && m.task_id === taskId) || (threadId && m.thread_id === threadId)) return m;
    }
    return null;
  }
  function asstActiveRows() {
    var out = [], seen = {};
    (asst.tasks || []).forEach(function (r) {
      if (!r || !asstIsActiveStatus(asstTaskStatus(r))) return;
      var tid = asstTaskThread(r);
      if (!tid || seen[tid]) return;
      seen[tid] = 1;
      out.push({
        thread_id: tid, task_id: r.latest_task_id || r.task_id || tid,
        platform: r.platform || "", title: r.title || "", status: asstTaskStatus(r),
        created_at: Number(r.created_at || 0), updated_at: Number(r.updated_at || 0),
        status_label: r.status_label || asstBubbleStatusLabel(asstTaskStatus(r))
      });
    });
    if (!out.length) {
      Object.keys(asst.bubbles).forEach(function (k) {
        var b = asst.bubbles[k] || {};
        if (!asstIsActiveStatus(b.status)) return;
        out.push({
          thread_id: b.thread_id || b.task_id || k, task_id: b.task_id || k,
          platform: b.platform || "", title: b.title || b.project_name || ("任务 " + k),
          status: b.status || "running", created_at: Number(b.created_at || 0),
          updated_at: Number(b.updated_at || 0), status_label: b.status_label || asstBubbleStatusLabel(b.status)
        });
      });
    }
    return out;
  }
  function asstRenderBubbles() {
    var box = document.getElementById("asstBubbles");
    if (!box) return;
    var list = asstActiveRows();
    box.hidden = !list.length;
    box.innerHTML = "";
    if (!list.length) {
      var tip = document.createElement("div");
      tip.className = "asst-empty-tip";
      tip.textContent = "现在没有正在进行的任务。已完成的任务折叠在下面，点开就能看或删除。";
      box.appendChild(tip);
      box.hidden = false;
      return;
    }
    list.forEach(function (b) {
      var row = document.createElement("div");
      var tier = b.tier || "quiet";
      row.className = "asst-bubble st-" + (b.status || "queued") + " tier-" + tier +
        (b.celebrate === "confetti" ? " fx-confetti" : "");
      row.setAttribute("data-task-id", b.task_id);
      row.setAttribute("data-tier", tier);
      var dot = document.createElement("span");
      dot.className = "asub-dot";
      var who = document.createElement("b");
      who.className = "asub-who";
      who.textContent = asstNickname(b.platform) || "工作台";
      who.title = asstPlatLabel(b.platform) || "";
      var title = document.createElement("span");
      title.className = "asub-title";
      title.textContent = b.title || b.project_name || ("任务 " + b.task_id);
      title.title = b.title || "";
      var chip = document.createElement("span");
      chip.className = "asub-chip";
      chip.textContent = b.status_label || asstBubbleStatusLabel(b.status);
      var time = document.createElement("span");
      time.className = "asub-time";
      time.textContent = asstFmtElapsed(Math.max(0, asstNowMs() - Number(b.created_at || b.updated_at || asstNowMs())));
      time.title = "已用时";
      var del = document.createElement("button");
      del.type = "button";
      del.className = "asst-task-del";
      del.title = "整条删除这条任务（进行中的会先停掉执行器）";
      del.textContent = "删除";
      del.onclick = function () { asstDeleteTask(b.thread_id, b.task_id, b.title || "", true); };
      row.appendChild(dot); row.appendChild(who); row.appendChild(title);
      row.appendChild(chip); row.appendChild(time); row.appendChild(del);
      box.appendChild(row);
    });
  }
  function asstDeleteTask(threadId, taskId, title, active) {
    if (!threadId && !taskId) return;
    var msg = "确定删除任务「" + (title || taskId) + "」？\n" +
      (active ? "这个任务还在进行中，删除会先停掉执行器，再清掉它的记录。\n" : "") +
      "删除后这条任务的对话/产物记录也会一起清掉，不能恢复。";
    if (!confirm(msg)) return;
    api("/api/assistant/tasks/delete", {
      method: "POST", headers: reqHeaders(),
      body: JSON.stringify({ thread_id: threadId || "", task_id: taskId || "" })
    }).then(function () {
      if (taskId) { delete asst.bubbles[taskId]; delete asst.dismissed[taskId]; }
      asst.tasks = (asst.tasks || []).filter(function (r) {
        return asstTaskThread(r) !== threadId && (!taskId || (r.latest_task_id || r.task_id) !== taskId);
      });
      asst.memory = (asst.memory || []).filter(function (m) {
        return (!taskId || m.task_id !== taskId) && (!threadId || m.thread_id !== threadId);
      });
      Object.keys(asst.artifacts).forEach(function (k) {
        var a = asst.artifacts[k] || {};
        if ((taskId && a.task_id === taskId) || (threadId && a.thread_id === threadId)) delete asst.artifacts[k];
      });
      asstRender();
      asstRefreshStatus();
      if (asst.notesLoaded) { try { wmLoadNotes(asst.wmQuery || "", asst.wmKind || ""); } catch (e) {} }
    }).catch(function (e) {
      alert("删除任务失败：" + ((e && e.message) || "网络错误"));
    });
  }
  function asstToggleBar(force) {
    asst.barExpanded = typeof force === "boolean" ? force : !asst.barExpanded;
    if (asst.barExpanded && asst.enabled && !asst.notesLoaded) {
      try { wmLoadNotes("", ""); } catch (e) {}
    }
    asstRender();
  }
  function asstRenderSummary() {
    var sum = document.getElementById("asstSummary");
    if (!sum) return;
    var leadN = ASST_LEAD_NICK[asst.lead] || "总管";
    if (!asst.enabled) { sum.textContent = leadN + "总管已关闭，点顶栏 AI 开关可开启"; return; }
    if (asst.avail && asst.avail.ok === false) { sum.textContent = leadN + "总管启动条件不满足：" + ((asst.avail.missing || []).join("；") || "请检查配置"); return; }
    var ws = asst.workStatus || {};
    if (Number(ws.waiting_count || 0) > 0) {
      sum.textContent = leadN + "总管等你确认：" + (ws.title || "有个任务需要点一下");
      return;
    }
    var act = asstActiveRows();
    if (act.length) {
      var a = act[0];
      var emp = asstNickname(a.platform) || asstPlatformName(a.platform) || "下级";
      var more = act.length > 1 ? "（另有 " + (act.length - 1) + " 个）" : "";
      sum.textContent = leadN + "总管正让 " + emp + " " + (a.status_label || "干活") + "：" + (a.title || "任务") + more;
      return;
    }
    if (ws.state === "done" && ws.title) { sum.textContent = leadN + "总管刚忙完：" + ws.title; return; }
    sum.textContent = leadN + "总管在线，暂时没在干活";
  }
  function asstTaskMetaLine(r, mem) {
    var parts = [];
    var nick = asstNickname(r.platform);
    if (nick) parts.push(nick);
    if (mem && mem.day_word) parts.push(mem.day_word);
    if (r.status_label) parts.push(r.status_label);
    if (mem && mem.resume_count) parts.push("中断后续跑 " + mem.resume_count + " 次");
    else if (mem && mem.recovered) parts.push("中断后找回结果");
    if (mem && mem.reported) parts.push("已汇报");
    else if (r.status === "done" || r.status === "completed") parts.push("未汇报/待补报");
    var st = asstFmtClock(r.created_at), en = asstFmtClock(r.updated_at);
    if (st || en) parts.push((st || "--:--") + (en && en !== st ? "→" + en : ""));
    return parts.join(" · ");
  }
  function asstTaskRowEl(r, mem, active) {
    var rec = document.createElement("div");
    rec.className = "asst-task-row";
    rec.setAttribute("data-thread-id", asstTaskThread(r));
    var main = document.createElement("div");
    main.className = "asst-task-main";
    var t = document.createElement("div");
    t.className = "asst-task-title";
    t.textContent = r.title || r.session_task_title || ("任务 " + asstTaskThread(r));
    t.title = t.textContent;
    var meta = document.createElement("div");
    meta.className = "asst-task-meta";
    meta.textContent = asstTaskMetaLine(r, mem || asstMemoryFor(r.latest_task_id || r.task_id || "", asstTaskThread(r)));
    main.appendChild(t); main.appendChild(meta);
    if (r.summary || (mem && mem.summary)) {
      var sm = document.createElement("div");
      sm.className = "asst-task-meta";
      sm.textContent = "摘要：" + String(r.summary || mem.summary).slice(0, 160);
      main.appendChild(sm);
    }
    var del = document.createElement("button");
    del.type = "button";
    del.className = "asst-task-del";
    del.textContent = "删除";
    del.title = "整条删除这条任务";
    del.onclick = function () { asstDeleteTask(asstTaskThread(r), r.latest_task_id || r.task_id || "", r.title || "", !!active); };
    rec.appendChild(main); rec.appendChild(del);
    return rec;
  }
  function asstFoldEl(title, rows, active, emptyText) {
    var d = document.createElement("details");
    d.className = "asst-fold";
    var s = document.createElement("summary");
    s.textContent = title + "（" + rows.length + "）";
    d.appendChild(s);
    var list = document.createElement("div");
    list.className = "asst-fold-list";
    if (!rows.length) {
      var e = document.createElement("div");
      e.className = "asst-empty-tip";
      e.textContent = emptyText || "暂无";
      list.appendChild(e);
    } else {
      rows.forEach(function (r) { list.appendChild(asstTaskRowEl(r, null, active)); });
    }
    d.appendChild(list);
    return d;
  }
  function asstRenderFolds() {
    var box = document.getElementById("asstFolds");
    if (!box) return;
    box.innerHTML = "";
    var now = asstNowMs();
    var active = [], longterm = [], done = [];
    (asst.tasks || []).forEach(function (r) {
      if (!r) return;
      var st = asstTaskStatus(r);
      var tid = asstTaskThread(r);
      var mem = asstMemoryFor(r.latest_task_id || r.task_id || "", tid);
      var age = now - Number(r.created_at || r.updated_at || now);
      if (asstIsActiveStatus(st)) {
        if ((mem && (mem.resume_count > 0 || mem.recovered)) || age > 24 * 3600 * 1000) longterm.push(r);
        else active.push(r);
      } else {
        done.push(r);
      }
    });
    box.appendChild(asstFoldEl("已完成 / 已收尾的任务（折叠保留）", done, false, "还没有已完成的任务"));
    box.appendChild(asstFoldEl("长期任务（继续保留，可折叠）", longterm, true, "暂无长期任务"));
    var memRows = asst.memory || [];
    var md = document.createElement("details");
    md.className = "asst-fold";
    var ms = document.createElement("summary");
    ms.textContent = "工作区记忆（跨开关/重启，共 " + memRows.length + " 条）";
    md.appendChild(ms);
    var ml = document.createElement("div");
    ml.className = "asst-fold-list";
    if (!memRows.length) {
      var me = document.createElement("div");
      me.className = "asst-empty-tip";
      me.textContent = "还没有任务记忆";
      ml.appendChild(me);
    } else {
      memRows.slice(0, 20).forEach(function (m) {
        var row = document.createElement("div");
        row.className = "asst-mem-row asst-mem-card";
        row.setAttribute("data-task-id", m.task_id || "");
        var head = document.createElement("div");
        head.className = "asst-mem-card-head";
        var who = document.createElement("span");
        who.className = "asst-mem-who";
        who.textContent = m.nickname || "工作台";
        var day = document.createElement("span");
        day.className = "asst-mem-day";
        day.textContent = m.day_full || m.day_word || "";
        var st = document.createElement("span");
        st.className = "asst-mem-status st-" + (m.status || "");
        st.textContent = m.status_label || m.status || "";
        head.appendChild(who); head.appendChild(day); head.appendChild(st);
        var titleEl = document.createElement("div");
        titleEl.className = "asst-mem-title";
        titleEl.textContent = m.title || "未命名任务";
        titleEl.title = titleEl.textContent;
        var meta = document.createElement("div");
        meta.className = "asst-mem-meta";
        var bits = [];
        if (m.resume_count) bits.push("中断后续跑 " + m.resume_count + " 次");
        else if (m.recovered) bits.push("中断后找回结果");
        if (m.flags && m.flags.length) {
          (m.flags || []).forEach(function (f) { if (f && bits.indexOf(f) < 0) bits.push(f); });
        } else {
          bits.push(m.reported ? "已汇报" : "没汇报");
        }
        if (m.artifacts_count) bits.push("产物 " + m.artifacts_count + " 个");
        if (m.created_at) {
          var t0 = asstFmtClock(m.created_at), t1 = asstFmtClock(m.updated_at);
          bits.push("开始 " + t0 + (t1 && t1 !== t0 ? "→" + t1 : ""));
        }
        meta.textContent = bits.filter(Boolean).join(" · ");
        if (m.error_summary && m.status === "failed") meta.title = m.error_summary;
        row.appendChild(head); row.appendChild(titleEl); row.appendChild(meta);
        if (m.reply_summary) {
          var rep = document.createElement("div");
          rep.className = "asst-mem-reply";
          rep.textContent = "结果：" + m.reply_summary;
          row.appendChild(rep);
        }
        var act = document.createElement("div");
        act.className = "asst-mem-actions";
        var fu = document.createElement("button");
        fu.type = "button";
        fu.className = "asst-mem-followup";
        fu.textContent = "继续追问";
        fu.title = "把这条任务填进输入框，接着问它";
        fu.onclick = function () { asstMemoryFollowup(m); };
        act.appendChild(fu);
        row.appendChild(act);
        ml.appendChild(row);
      });
    }
    md.appendChild(ml);
    box.appendChild(md);
  }
  function asstMemoryFollowup(m) {
    var title = (m && m.title) || "这个任务";
    var ta = document.getElementById("input");
    if (!ta) return;
    ta.value = "关于《" + title + "》继续：";
    try { ta.dispatchEvent(new Event("input", { bubbles: true })); } catch (e) {}
    try { ta.focus(); } catch (e) {}
    try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (e) {}
    try { ta.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (e) {}
  }

  /* ===== K697：工作记忆 2.0 面板（笔记管理 / 今日简报 / 周回顾 / 体检 / 导出 / 统一检索） ===== */
  var WM_KINDS = [
    ["preference", "偏好"], ["fact", "事实"], ["decision", "决定"],
    ["constraint", "约束"], ["question", "待确认"], ["lesson", "经验"]
  ];
  function wmFetchJson(path, opts) {
    opts = opts || {};
    var init = { method: opts.method || "GET", headers: reqHeaders() };
    if (opts.body !== undefined) init.body = JSON.stringify(opts.body);
    return fetch(path, init).then(function (res) {
      if (res.status === 401) { try { openSettings(); } catch (e) {} throw new Error("请先解锁设置"); }
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) {
          var d = data && data.detail;
          var msg = (d && d.message) || (typeof d === "string" ? d : "") || ("请求失败 HTTP " + res.status);
          var err = new Error(msg);
          err.code = (d && d.code) || "";
          throw err;
        }
        return data || {};
      });
    });
  }
  function wmToast(msg) {
    asst.wmToast = String(msg || "");
    try { asstRenderWorkMem(); } catch (e) {}
    if (asst._wmToastTimer) clearTimeout(asst._wmToastTimer);
    asst._wmToastTimer = setTimeout(function () {
      asst.wmToast = "";
      try { asstRenderWorkMem(); } catch (e) {}
    }, 3200);
  }
  function wmSpecOut(title, text) {
    asst.wmOutTitle = String(title || "");
    asst.wmOut = String(text || "");
    asstRenderWorkMem();
  }
  function wmLoadNotes(query, kind) {
    query = String(query || ""); kind = String(kind || "");
    asst.wmQuery = query; asst.wmKind = kind;
    var unified = !!query && !kind;
    var url = unified
      ? "/api/assistant/memory/search?q=" + encodeURIComponent(query) + "&limit=10"
      : "/api/assistant/memory/notes?query=" + encodeURIComponent(query) + "&kind=" + encodeURIComponent(kind) + "&limit=50";
    return wmFetchJson(url).then(function (d) {
      asst.notes = d.notes || [];
      asst.wmTaskHits = unified ? (d.tasks || []) : [];
      asst.notesLoaded = true;
      asstRenderWorkMem();
    }).catch(function (e) {
      asst.wmTaskHits = [];
      wmToast("读取工作笔记失败：" + ((e && e.message) || "网络错误"));
    });
  }
  function wmDoSearch() {
    var qEl = document.getElementById("wmSearch");
    var kEl = document.getElementById("wmKindFilter");
    wmLoadNotes(qEl ? qEl.value.trim() : "", kEl ? kEl.value : "");
  }
  function wmPopulateForm(note) {
    var setVal = function (id, v) { var el = document.getElementById(id); if (el) el.value = v; };
    setVal("wmKind", note ? (note.kind || "fact") : "fact");
    setVal("wmTitle", note ? (note.title || "") : "");
    setVal("wmContent", note ? (note.content || "") : "");
    setVal("wmTags", note && note.tags ? note.tags.join("，") : "");
    setVal("wmImp", String(note ? (note.importance || 3) : 3));
    var pin = document.getElementById("wmPinned");
    if (pin) pin.checked = !!(note && note.pinned);
    var ft = document.getElementById("wmFormTitle");
    if (ft) ft.textContent = note ? ("编辑工作笔记 · " + (note.kind_label || "") + " · v" + (note.version || 1)) : "记一条工作笔记";
    var fe = document.getElementById("wmFormErr");
    if (fe) fe.textContent = "";
  }
  function wmOpenForm(note) {
    asst.wmFormOpen = true;
    asst.wmEditId = note ? note.id : "";
    asstRenderWorkMem();
    wmPopulateForm(note || null);
  }
  function wmCloseForm() {
    asst.wmFormOpen = false;
    asst.wmEditId = "";
    asstRenderWorkMem();
  }
  function wmSaveNote() {
    if (asst.wmBusy) return;
    var kindEl = document.getElementById("wmKind");
    var titleEl = document.getElementById("wmTitle");
    var contentEl = document.getElementById("wmContent");
    var tagsEl = document.getElementById("wmTags");
    var impEl = document.getElementById("wmImp");
    var pinEl = document.getElementById("wmPinned");
    var errEl = document.getElementById("wmFormErr");
    var content = contentEl ? contentEl.value.trim() : "";
    if (!content) {
      if (errEl) errEl.textContent = "内容不能为空。";
      try { contentEl.focus(); } catch (e) {}
      return;
    }
    var tags = (tagsEl ? tagsEl.value : "").split(/[,，;；\s]+/).map(function (x) { return x.trim(); }).filter(Boolean).slice(0, 8);
    var payload = {
      kind: kindEl ? kindEl.value : "fact",
      title: titleEl ? titleEl.value.trim() : "",
      content: content,
      tags: tags,
      importance: Number(impEl ? impEl.value : 3) || 3,
      pinned: !!(pinEl && pinEl.checked)
    };
    var body = Object.assign({}, payload);
    var url;
    if (asst.wmEditId) { body.note_id = asst.wmEditId; url = "/api/assistant/memory/notes/update"; }
    else { body.source = "manual"; url = "/api/assistant/memory/notes"; }
    asst.wmBusy = true;
    var btn = document.getElementById("wmSaveBtn");
    if (btn) { btn.disabled = true; btn.textContent = "保存中…"; }
    if (errEl) errEl.textContent = "";
    wmFetchJson(url, { method: "POST", body: body }).then(function (d) {
      asst.wmBusy = false;
      if (btn) { btn.disabled = false; btn.textContent = "保存"; }
      var note = (d && d.note) || {};
      asst.wmFormOpen = false;
      asst.wmEditId = "";
      var tail = d && d.duplicate ? "（内容没变，已合并）" : (d && d.superseded_id ? "（已保留旧版）" : "");
      wmToast("已保存工作笔记《" + (note.title || payload.title || "未命名") + "》" + tail);
      asst.wmQuery = ""; asst.wmKind = "";
      var kf = document.getElementById("wmKindFilter"); if (kf) kf.value = "";
      var qs = document.getElementById("wmSearch"); if (qs) qs.value = "";
      wmLoadNotes("", "");
      try { asstRefreshStatus(); } catch (e) {}
      asstRenderWorkMem();
    }).catch(function (e) {
      asst.wmBusy = false;
      if (btn) { btn.disabled = false; btn.textContent = "保存"; }
      if (errEl) errEl.textContent = "没保存成功：" + ((e && e.message) || "网络错误");
      asstRenderWorkMem();
    });
  }
  function wmTogglePin(note) {
    if (!note || !note.id || asst.wmBusy) return;
    asst.wmBusy = true;
    wmFetchJson("/api/assistant/memory/notes/pin", { method: "POST", body: { note_id: note.id, pinned: !note.pinned } })
      .then(function () {
        asst.wmBusy = false;
        wmToast(note.pinned ? "已取消置顶" : "已置顶");
        wmLoadNotes(asst.wmQuery || "", asst.wmKind || "");
        try { asstRefreshStatus(); } catch (e) {}
      }).catch(function (e) {
        asst.wmBusy = false;
        wmToast("操作失败：" + ((e && e.message) || "网络错误"));
      });
  }
  function wmDeleteNote(note) {
    if (!note || !note.id || asst.wmBusy) return;
    var msg = "确定删除工作笔记《" + (note.title || "未命名") + "》？\n删除后它不会再进入工作记忆；审计只保留操作类型，不留正文。";
    if (!confirm(msg)) return;
    asst.wmBusy = true;
    wmFetchJson("/api/assistant/memory/notes/delete", { method: "POST", body: { note_id: note.id } })
      .then(function () {
        asst.wmBusy = false;
        wmToast("已删除工作笔记《" + (note.title || "未命名") + "》");
        wmLoadNotes(asst.wmQuery || "", asst.wmKind || "");
        try { asstRefreshStatus(); } catch (e) {}
      }).catch(function (e) {
        asst.wmBusy = false;
        wmToast("删除失败：" + ((e && e.message) || "网络错误"));
      });
  }
  function wmRun(kind) {
    if (asst.wmBusy) return;
    var map = {
      brief: { path: "/api/assistant/memory/brief", title: "今日工作简报" },
      review: { path: "/api/assistant/memory/review?days=7", title: "近 7 天工作回顾" },
      health: { path: "/api/assistant/memory/health", title: "工作记忆体检" },
      export: { path: "/api/assistant/memory/export?include_tasks=1", title: "工作记忆导出" }
    };
    var cfg = map[kind];
    if (!cfg) return;
    asst.wmBusy = true;
    asst.wmOutTitle = cfg.title;
    asst.wmOut = "正在生成…";
    asstRenderWorkMem();
    wmFetchJson(cfg.path).then(function (d) {
      asst.wmBusy = false;
      if (kind === "health") {
        var score = Number(d.score || 0);
        var stMap = { ok: "正常", warn: "有提醒", attention: "建议处理" };
        var lines = ["健康分：" + score + "/100（" + (stMap[d.status] || d.status || "未知") + "）"];
        var cnt = d.counts || {};
        lines.push("检查范围：工作笔记 " + Number(cnt.notes || 0) + " 条 · 任务记忆 " + Number(cnt.tasks || 0) + " 条（只读体检，不改数据）");
        var issues = d.issues || [];
        if (!issues.length) lines.push("没有发现需要处理的问题。");
        issues.forEach(function (it, i) {
          lines.push("");
          lines.push((i + 1) + ". [" + (it.level === "warn" ? "警告" : "提示") + "] " + (it.title || it.code || "问题"));
          lines.push("   " + (it.message || ""));
        });
        wmSpecOut("工作记忆体检 · " + score + "/100", lines.join("\n"));
      } else if (kind === "export") {
        wmSpecOut("工作记忆导出 · " + (d.filename || "工作记忆.md"), d.markdown || "");
      } else if (kind === "review") {
        wmSpecOut("近 " + Number(d.days || 7) + " 天工作回顾（" + (d.from || "") + " ~ " + (d.to || "") + "）", d.markdown || "");
      } else {
        wmSpecOut("今日工作简报 · " + (d.day || ""), d.markdown || "");
      }
    }).catch(function (e) {
      asst.wmBusy = false;
      wmSpecOut(cfg.title + "（失败）", "生成失败：" + ((e && e.message) || "网络错误"));
    });
  }
  function wmCopyOut() {
    var txt = asst.wmOut || "";
    if (!txt) return;
    var done = function () { wmToast("已复制到剪贴板"); };
    var fallback = function () {
      try {
        var ta = document.createElement("textarea");
        ta.value = txt; ta.style.position = "fixed"; ta.style.left = "-9999px";
        document.body.appendChild(ta); ta.select(); document.execCommand("copy");
        document.body.removeChild(ta); done();
      } catch (e) { wmToast("复制失败，请手动选中文本复制"); }
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(done).catch(fallback);
    } else fallback();
  }
  function wmBuildPanel(box) {
    var opts = WM_KINDS.map(function (k) { return '<option value="' + k[0] + '">' + k[1] + '</option>'; }).join("");
    var impOpts = "";
    for (var i = 1; i <= 5; i++) impOpts += '<option value="' + i + '">重要性 ' + i + '/5</option>';
    box.innerHTML =
      '<div class="wm-head"><b class="wm-title">工作记忆 2.0</b><span id="wmStats" class="wm-stats"></span><span id="wmToast" class="wm-toast"></span></div>' +
      '<div class="wm-toolbar">' +
        '<button type="button" id="wmBriefBtn" class="wm-btn wm-primary">今日简报</button>' +
        '<button type="button" id="wmReviewBtn" class="wm-btn">近7天回顾</button>' +
        '<button type="button" id="wmHealthBtn" class="wm-btn">记忆体检</button>' +
        '<button type="button" id="wmExportBtn" class="wm-btn">导出</button>' +
        '<button type="button" id="wmAddBtn" class="wm-btn wm-primary">＋ 记一条</button>' +
      '</div>' +
      '<div class="wm-search-row">' +
        '<input id="wmSearch" class="wm-input" type="text" maxlength="80" placeholder="搜工作笔记/任务记忆（回车搜索）">' +
        '<select id="wmKindFilter" class="wm-input wm-kind-sel"><option value="">全部类型</option>' + opts + '</select>' +
        '<button type="button" id="wmSearchBtn" class="wm-btn">搜索</button>' +
        '<button type="button" id="wmClearBtn" class="wm-btn">清空</button>' +
      '</div>' +
      '<div id="wmForm" class="wm-form" hidden>' +
        '<div id="wmFormTitle" class="wm-form-title">记一条工作笔记</div>' +
        '<div class="wm-form-row">' +
          '<select id="wmKind" class="wm-input wm-kind-sel">' + opts + '</select>' +
          '<input id="wmTitle" class="wm-input wm-grow" type="text" maxlength="80" placeholder="标题（可留空，自动取正文前 26 字）">' +
        '</div>' +
        '<textarea id="wmContent" class="wm-input wm-textarea" rows="3" maxlength="4000" placeholder="内容：偏好/事实/决定/约束/待确认/经验。密码、密钥、银行卡不会保存。"></textarea>' +
        '<div class="wm-form-row">' +
          '<input id="wmTags" class="wm-input wm-grow" type="text" maxlength="120" placeholder="标签（逗号分隔，最多 8 个）">' +
          '<select id="wmImp" class="wm-input wm-imp-sel">' + impOpts + '</select>' +
          '<label class="wm-check"><input type="checkbox" id="wmPinned"> 置顶</label>' +
          '<button type="button" id="wmSaveBtn" class="wm-btn wm-primary">保存</button>' +
          '<button type="button" id="wmCancelBtn" class="wm-btn">取消</button>' +
        '</div>' +
        '<div id="wmFormErr" class="wm-err"></div>' +
      '</div>' +
      '<div class="wm-sub"><span id="wmListTitle">工作笔记</span> <span id="wmListCount" class="wm-muted"></span></div>' +
      '<div id="wmNoteList" class="wm-note-list"></div>' +
      '<div id="wmTaskHits" class="wm-task-hits" hidden></div>' +
      '<div id="wmOut" class="wm-out" hidden>' +
        '<div class="wm-out-head"><b id="wmOutTitle"></b><span class="wm-out-btns">' +
          '<button type="button" id="wmOutCopy" class="wm-btn">复制</button>' +
          '<button type="button" id="wmOutClose" class="wm-btn">收起</button></span></div>' +
        '<pre id="wmOutText" class="wm-out-text"></pre>' +
      '</div>';
    var on = function (id, ev, fn) { var el = document.getElementById(id); if (el) el.addEventListener(ev, fn); };
    on("wmBriefBtn", "click", function () { wmRun("brief"); });
    on("wmReviewBtn", "click", function () { wmRun("review"); });
    on("wmHealthBtn", "click", function () { wmRun("health"); });
    on("wmExportBtn", "click", function () { wmRun("export"); });
    on("wmAddBtn", "click", function () { wmOpenForm(null); });
    on("wmCancelBtn", "click", function () { wmCloseForm(); });
    on("wmSaveBtn", "click", function () { wmSaveNote(); });
    on("wmSearchBtn", "click", function () { wmDoSearch(); });
    on("wmClearBtn", "click", function () {
      var q = document.getElementById("wmSearch"); if (q) q.value = "";
      var k = document.getElementById("wmKindFilter"); if (k) k.value = "";
      wmLoadNotes("", "");
    });
    on("wmKindFilter", "change", function () { wmDoSearch(); });
    on("wmSearch", "keydown", function (ev) { if (ev && ev.key === "Enter") { ev.preventDefault(); wmDoSearch(); } });
    on("wmOutCopy", "click", function () { wmCopyOut(); });
    on("wmOutClose", "click", function () { asst.wmOut = ""; asst.wmOutTitle = ""; asstRenderWorkMem(); });
    on("wmForm", "keydown", function (ev) { if (ev && ev.key === "Escape") wmCloseForm(); });
  }
  function asstRenderWorkMem() {
    var box = document.getElementById("asstWorkMem");
    if (!box) return;
    box.hidden = !asst.barExpanded;
    if (!box._built) { wmBuildPanel(box); box._built = true; }
    var stats = asst.memoryStats || {};
    var sParts = [];
    var nCount = Number(stats.notes || 0);
    if (!nCount && !stats.notes && asst.notes) nCount = asst.notes.length;
    sParts.push("笔记 " + nCount);
    if (Number(stats.pinned || 0) > 0) sParts.push("置顶 " + stats.pinned);
    if (Number(stats.questions || 0) > 0) sParts.push("待确认 " + stats.questions);
    if (Number(stats.tasks || 0) > 0) sParts.push("任务 " + stats.tasks);
    if (Number(stats.unreported || 0) > 0) sParts.push("待补报 " + stats.unreported);
    if (asst.wmQuery) sParts.push("筛选「" + asst.wmQuery + "」" + (asst.wmKind ? " / " + asst.wmKind : ""));
    var statsEl = document.getElementById("wmStats");
    if (statsEl) statsEl.textContent = sParts.join(" · ");
    var toastEl = document.getElementById("wmToast");
    if (toastEl) toastEl.textContent = asst.wmToast || "";
    var form = document.getElementById("wmForm");
    if (form) form.hidden = !asst.wmFormOpen;
    var out = document.getElementById("wmOut");
    if (out) {
      out.hidden = !asst.wmOut;
      var ot = document.getElementById("wmOutTitle"); if (ot) ot.textContent = asst.wmOutTitle || "";
      var ox = document.getElementById("wmOutText"); if (ox) ox.textContent = asst.wmOut || "";
    }
    var list = document.getElementById("wmNoteList");
    var countEl = document.getElementById("wmListCount");
    var titleEl = document.getElementById("wmListTitle");
    if (titleEl) titleEl.textContent = (asst.wmQuery || asst.wmKind) ? "工作笔记（筛选结果）" : "工作笔记";
    if (countEl) countEl.textContent = "（" + (asst.notes || []).length + " 条）";
    if (list) {
      list.innerHTML = "";
      var notes = asst.notes || [];
      if (!notes.length) {
        var tip = document.createElement("div");
        tip.className = "asst-empty-tip";
        tip.textContent = (asst.wmQuery || asst.wmKind)
          ? "没有匹配的工作笔记，换个关键词或清空筛选试试。"
          : "还没有工作笔记。点「＋ 记一条」，或直接对桌宠说「记住：周五前交周报」。密码/密钥/银行卡不会保存。";
        list.appendChild(tip);
      } else {
        notes.forEach(function (n) {
          var card = document.createElement("div");
          card.className = "wm-note" + (n.pinned ? " pinned" : "");
          card.setAttribute("data-note-id", n.id || "");
          var hd = document.createElement("div");
          hd.className = "wm-note-head";
          var pinBtn = document.createElement("button");
          pinBtn.type = "button";
          pinBtn.className = "wm-pin" + (n.pinned ? " on" : "");
          pinBtn.textContent = n.pinned ? "已置顶" : "置顶";
          pinBtn.title = n.pinned ? "点一下取消置顶" : "置顶这条笔记";
          pinBtn.onclick = function () { wmTogglePin(n); };
          var kc = document.createElement("span");
          kc.className = "wm-kind-chip";
          kc.textContent = n.kind_label || n.kind || "事实";
          var tt = document.createElement("span");
          tt.className = "wm-note-title";
          tt.textContent = n.title || "未命名";
          tt.title = tt.textContent;
          hd.appendChild(pinBtn); hd.appendChild(kc); hd.appendChild(tt);
          card.appendChild(hd);
          var meta = document.createElement("div");
          meta.className = "wm-note-meta";
          meta.textContent = [n.day_full || n.day_word || "", n.source_label || "", "重要性 " + (n.importance || 3) + "/5",
            "v" + (n.version || 1), n.expired ? "已过期" : ""].filter(Boolean).join(" · ");
          card.appendChild(meta);
          var body = document.createElement("div");
          body.className = "wm-note-body";
          var full = String(n.content || "");
          body.textContent = full.length > 320 ? full.slice(0, 320) + "…" : full;
          body.title = full;
          card.appendChild(body);
          if (n.tags && n.tags.length) {
            var tg = document.createElement("div");
            tg.className = "wm-note-tags";
            n.tags.forEach(function (t) {
              var sp = document.createElement("span");
              sp.className = "wm-tag";
              sp.textContent = "#" + t;
              tg.appendChild(sp);
            });
            card.appendChild(tg);
          }
          var acts = document.createElement("div");
          acts.className = "wm-note-actions";
          var ed = document.createElement("button");
          ed.type = "button"; ed.className = "wm-edit wm-btn"; ed.textContent = "编辑";
          ed.onclick = function () { wmOpenForm(n); };
          var dl = document.createElement("button");
          dl.type = "button"; dl.className = "wm-del wm-btn wm-danger"; dl.textContent = "删除";
          dl.onclick = function () { wmDeleteNote(n); };
          acts.appendChild(ed); acts.appendChild(dl);
          card.appendChild(acts);
          list.appendChild(card);
        });
      }
    }
    var hits = document.getElementById("wmTaskHits");
    if (hits) {
      var th = asst.wmTaskHits || [];
      hits.innerHTML = "";
      hits.hidden = !th.length;
      if (th.length) {
        var hTitle = document.createElement("div");
        hTitle.className = "wm-sub";
        hTitle.textContent = "匹配的任务记忆（" + th.length + " 条）";
        hits.appendChild(hTitle);
        th.forEach(function (t) {
          var row = document.createElement("div");
          row.className = "wm-task-hit";
          var tx = document.createElement("span");
          tx.className = "wm-task-hit-text";
          var fbits = [];
          if (t.resume_count) fbits.push("中断续跑" + t.resume_count + "次");
          else if (t.recovered) fbits.push("中断后找回");
          if (t.flags && t.flags.length) fbits = fbits.concat(t.flags);
          else fbits.push(t.reported ? "已汇报" : "没汇报");
          tx.textContent = [t.day_full || t.day_word || "", t.nickname || "", t.title || "", t.status_label || ""].filter(Boolean).join(" · ") +
            " · " + fbits.filter(Boolean).join(" · ");
          var fu = document.createElement("button");
          fu.type = "button"; fu.className = "asst-mem-followup"; fu.textContent = "继续追问";
          fu.onclick = function () { asstMemoryFollowup(t); };
          row.appendChild(tx); row.appendChild(fu);
          hits.appendChild(row);
        });
      }
    }
  }

  function asstModelTag(d) {
    if (!d) return "";
    var parts = [];
    if (d.model) parts.push(d.model);
    if (d.reasoning_effort) parts.push("强度 " + d.reasoning_effort);
    return parts.length ? " · " + parts.join(" / ") : "";
  }

  function asstFmtSize(n) {
    n = Number(n || 0);
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
    return (n / 1024 / 1024 / 1024).toFixed(2) + " GB";
  }

  function asstChatFiles(list) {
    var box = document.createElement("div");
    box.className = "msg-files";
    (list || []).forEach(function (f) {
      if (!f) return;
      var chip = document.createElement("span");
      chip.className = "msg-file";
      if (f.path) chip.title = f.path;
      var nm = document.createElement("span");
      nm.className = "msg-file-name";
      nm.textContent = f.name || (f.path ? String(f.path).split(/[\\/]/).pop() : "附件");
      chip.appendChild(nm);
      if (f.size) {
        var sz = document.createElement("span");
        sz.className = "msg-file-size";
        sz.textContent = asstFmtSize(f.size);
        chip.appendChild(sz);
      }
      box.appendChild(chip);
    });
    return box;
  }

  function asstRenderPending() {
    var box = document.getElementById("asstPending");
    if (!box) return;
    var show = !!(asst.enabled && (asst.pendingFiles.length || asst.uploading > 0 || asst.uploadErr));
    box.hidden = !show;
    box.innerHTML = "";
    if (!show) return;
    asst.pendingFiles.forEach(function (f, idx) {
      var chip = document.createElement("span");
      chip.className = "asst-file-chip";
      chip.title = f.path || "";
      var nm = document.createElement("span");
      nm.className = "nm";
      nm.textContent = f.name || "附件";
      var sz = document.createElement("span");
      sz.className = "sz";
      sz.textContent = asstFmtSize(f.size);
      var x = document.createElement("button");
      x.type = "button";
      x.className = "asst-file-x";
      x.title = "移除附件";
      x.textContent = "×";
      x.onclick = function () { asst.pendingFiles.splice(idx, 1); asstRenderPending(); };
      chip.appendChild(nm); chip.appendChild(sz); chip.appendChild(x);
      box.appendChild(chip);
    });
    if (asst.uploading > 0) {
      var up = document.createElement("span");
      up.className = "asst-uploading";
      up.textContent = "附件上传中…";
      box.appendChild(up);
    }
    if (asst.uploadErr) {
      var err = document.createElement("div");
      err.className = "asst-upload-err";
      err.textContent = asst.uploadErr;
      box.appendChild(err);
    }
  }

  function asstUploadFiles(fileList) {
    if (!asst.enabled) return;
    var arr = Array.prototype.slice.call(fileList || []);
    if (!arr.length) return;
    asst.uploadErr = "";
    if (asst.pendingFiles.length + arr.length > 8) {
      asst.uploadErr = "单条消息最多带 8 个附件";
      asstRenderPending();
      return;
    }
    arr.forEach(function (file) {
      if (!file) return;
      if (file.size > 100 * 1024 * 1024) {
        asst.uploadErr = "「" + (file.name || "附件") + "」超过 100MB，先压小一点再传";
        asstRenderPending();
        return;
      }
      asst.uploading += 1;
      asstRenderPending();
      var fd = new FormData();
      fd.append("file", file, file.name || "file");
      var headers = {};
      if (state.accessToken) headers["X-Access-Token"] = state.accessToken;
      fetch("/api/assistant/upload", { method: "POST", headers: headers, body: fd })
        .then(function (res) {
          if (res.status === 401) { openSettings(); throw new Error("unauthorized"); }
          return res.json().catch(function () { return {}; }).then(function (d) {
            if (!res.ok) throw new Error((d && d.detail) || ("HTTP " + res.status));
            return d;
          });
        })
        .then(function (d) {
          if (d && d.file && d.file.path) {
            asst.pendingFiles.push({ name: d.file.name, path: d.file.path, size: d.file.size });
            try { if (window.parent && window.parent !== window) window.parent.postMessage({ asstFileQueued: 1 }, "*"); } catch (e) {}
          } else {
            throw new Error("服务端没有返回附件路径");
          }
        })
        .catch(function (e) {
          asst.uploadErr = "上传失败：" + ((e && e.message) || "网络错误");
        })
        .then(function () {
          asst.uploading = Math.max(0, asst.uploading - 1);
          asstRenderPending();
        });
    });
  }

  function asstMergeArtifacts(rows) {
    (rows || []).forEach(function (a) {
      if (a && a.id) asst.artifacts[a.id] = a;
    });
    asstRenderArtifacts();
  }

  function asstLoadRecentArtifacts() {
    api("/api/assistant/artifacts?limit=12").then(function (d) {
      asst.artifactsLoaded = true;
      asstMergeArtifacts((d && d.artifacts) || []);
    }).catch(function () {});
  }

  function asstLoadTaskArtifacts(taskId) {
    if (!taskId) return;
    api("/api/assistant/tasks/" + encodeURIComponent(taskId) + "/artifacts").then(function (d) {
      asstMergeArtifacts((d && d.artifacts) || []);
    }).catch(function () {});
  }

  function asstOpenArtifact(a) {
    if (!a || !a.id) return;
    api("/api/assistant/artifacts/" + encodeURIComponent(a.id) + "/open", {
      method: "POST", headers: reqHeaders()
    }).catch(function (e) {
      alert("打开文件位置失败：" + ((e && e.message) || "网络错误"));
    });
  }

  function asstDownloadArtifact(a) {
    if (!a || !a.id) return;
    var headers = {};
    if (state.accessToken) headers["X-Access-Token"] = state.accessToken;
    fetch(a.download_url || ("/api/assistant/artifacts/" + encodeURIComponent(a.id) + "/download"), { headers: headers })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.blob();
      })
      .then(function (blob) {
        var url = URL.createObjectURL(blob);
        var el = document.createElement("a");
        el.href = url;
        el.download = a.title || "file";
        document.body.appendChild(el);
        el.click();
        el.remove();
        setTimeout(function () { URL.revokeObjectURL(url); }, 5000);
      })
      .catch(function (e) {
        alert("下载文件失败：" + ((e && e.message) || "网络错误"));
      });
  }

  function asstRenderArtifacts() {
    var box = document.getElementById("asstArtifacts");
    if (!box) return;
    // K694：产物区只显示“当前正在进行任务”的文件；已完成任务的产物折叠在任务列表里
    var activeIds = {};
    asstActiveRows().forEach(function (r) { if (r.task_id) activeIds[r.task_id] = 1; if (r.thread_id) activeIds[r.thread_id] = 1; });
    var list = Object.keys(asst.artifacts).map(function (k) { return asst.artifacts[k]; }).filter(function (a) {
      if (!a) return false;
      if (a.task_status && asstIsActiveStatus(a.task_status)) return true;
      return !!(a.task_id && activeIds[a.task_id]);
    });
    list.sort(function (a, b) { return Number(b.created_at || 0) - Number(a.created_at || 0); });
    list = list.slice(0, 12);
    box.hidden = !list.length;
    box.innerHTML = "";
    if (!list.length) return;
    var title = document.createElement("div");
    title.className = "asst-art-title";
    title.textContent = "进行中任务的产出文件（" + list.length + "）";
    box.appendChild(title);
    list.forEach(function (a) {
      var item = document.createElement("div");
      item.className = "asst-art-item" + (a.exists ? "" : " missing");
      var nm = document.createElement("span");
      nm.className = "asst-art-name";
      nm.textContent = a.title || "产物文件";
      nm.title = a.path || "";
      var meta = document.createElement("span");
      meta.className = "asst-art-meta";
      meta.textContent = (a.exists ? asstFmtSize(a.size) : "文件已不存在") + (a.platform ? " · " + asstPlatLabel(a.platform) : "");
      var actions = document.createElement("span");
      actions.className = "asst-art-actions";
      var openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.textContent = "打开位置";
      openBtn.disabled = !a.exists;
      if (!a.exists) openBtn.className = "disabled";
      openBtn.onclick = function () { asstOpenArtifact(a); };
      var dlBtn = document.createElement("button");
      dlBtn.type = "button";
      dlBtn.textContent = "下载";
      dlBtn.disabled = !a.exists;
      if (!a.exists) dlBtn.className = "disabled";
      dlBtn.onclick = function () { asstDownloadArtifact(a); };
      actions.appendChild(openBtn); actions.appendChild(dlBtn);
      item.appendChild(nm); item.appendChild(meta); item.appendChild(actions);
      box.appendChild(item);
    });
  }

  function asstPushProgress(text) {
    if (!text) return;
    var now = new Date();
    var hm = ("0" + now.getHours()).slice(-2) + ":" + ("0" + now.getMinutes()).slice(-2);
    asst.progress.push("[" + hm + "] " + text);
    if (asst.progress.length > 4) asst.progress = asst.progress.slice(-4);
  }

  function asstRender() {
    var ab = document.getElementById("asstAttachBtn");
    if (ab) {
      ab.hidden = !asst.enabled;
      if (asst.enabled) ab.title = "添加附件（也可以直接拖文件或粘贴截图）";
    }
    if (asstCfgBtn) {
      asstCfgBtn.classList.toggle("on", !!asst.enabled);
      asstCfgBtn.title = asst.enabled ? "AI 工作台设置（已开启）" : "AI 工作台设置（已关闭）";
    }
    // K604：告诉外壳主窗口的顶栏「AI 开/关」按钮，设置里刚改了状态立刻同步
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({ type: "deskpet:asst-state", enabled: !!asst.enabled }, "*");
      }
    } catch (e) {}
    asstRenderPending();
    asstRenderBubbles();
    asstRenderArtifacts();
    asstRenderSummary();
    asstRenderFolds();
    try { asstRenderWorkMem(); } catch (e) {}
    var bar = document.getElementById("assistantBar");
    if (!bar) return;
    var ids = Object.keys(asst.approvals);
    bar.hidden = !(asst.enabled || ids.length > 0);
    if (bar.hidden) return;
    bar.classList.toggle("collapsed", !asst.barExpanded);
    var bodyEl = document.getElementById("asstBarBody");
    if (bodyEl) bodyEl.hidden = !asst.barExpanded;
    var tog = document.getElementById("asstBarToggle");
    if (tog) {
      tog.textContent = asst.barExpanded ? "▴" : "▾";
      tog.setAttribute("aria-expanded", asst.barExpanded ? "true" : "false");
      if (!tog._bound) {
        tog._bound = true;
        tog.onclick = function (ev) { if (ev && ev.stopPropagation) ev.stopPropagation(); asstToggleBar(); };
      }
    }
    var head = document.getElementById("asstHead");
    if (head && !head._bound) {
      head._bound = true;
      head.style.cursor = "pointer";
      head.onclick = function (ev) {
        if (ev && ev.target && ev.target.id === "asstBarToggle") return;
        asstToggleBar();
      };
    }
    var offline = !asst.enabled || !!(asst.avail && asst.avail.ok === false);
    bar.classList.toggle("offline", offline);
    var title = document.getElementById("asstTitle");
    var sub = document.getElementById("asstSub");
    if (title) title.textContent = asst.enabled ? "AI 工作台总管" : "AI 工作台总管（已关闭）";
    if (sub) {
      if (!asst.enabled) sub.textContent = "点顶栏 AI 工作台按钮开启后可让总管派活";
      else if (asst.lead !== "workbuddy" && asst.lead !== "doubao") sub.textContent = asst.lead + " 暂未接入";
      else if (asst.avail && asst.avail.ok === false) sub.textContent = "启动条件不满足：" + ((asst.avail.missing || []).join("；") || "请检查配置");
      else {
        var leadTag = asst.leadModel ? " · " + asst.leadModel + (asst.leadEffort ? " / " + asst.leadEffort : "") : "";
        var leadN = ASST_LEAD_NICK[asst.lead] || "";
        var leadP = ({ workbuddy: "WorkBuddy", doubao: "豆包" }[asst.lead] || asst.lead);
        sub.textContent = (leadN ? leadN + " · " : "") + leadP + " 总管在线" + leadTag + " · 可派活给下级工作台";
      }
    }
    var box = document.getElementById("asstApprovals");
    if (box) {
      box.innerHTML = "";
      ids.forEach(function (tid) {
        var a = asst.approvals[tid] || {};
        var card = document.createElement("div");
        card.className = "asst-approval";
        card.setAttribute("data-task-id", tid);
        var meta = document.createElement("div");
        meta.className = "ap-meta";
        meta.textContent = "需要你确认 · " + asstPlatLabel(a.platform) + asstModelTag(a) + " · " + tid + (a._busy ? " · 提交中…" : "") + (a._err ? " · " + a._err : "");
        var prompt = document.createElement("div");
        prompt.className = "ap-prompt";
        prompt.textContent = a.prompt || "（无任务说明）";
        var actions = document.createElement("div");
        actions.className = "ap-actions";
        var allow = document.createElement("button");
        allow.type = "button";
        allow.className = "ap-allow";
        allow.textContent = "允许执行";
        allow.disabled = !!a._busy;
        var deny = document.createElement("button");
        deny.type = "button";
        deny.className = "ap-deny";
        deny.textContent = "拒绝";
        deny.disabled = !!a._busy;
        allow.onclick = function () { asstDecide(tid, "approve"); };
        deny.onclick = function () { asstDecide(tid, "reject"); };
        actions.appendChild(allow);
        actions.appendChild(deny);
        card.appendChild(meta);
        card.appendChild(prompt);
        card.appendChild(actions);
        box.appendChild(card);
      });
    }
    var prog = document.getElementById("asstProgress");
    if (prog) {
      prog.classList.toggle("on", asst.progress.length > 0);
      prog.textContent = asst.progress.join("\n");
      prog.style.whiteSpace = "pre-line";
    }
  }

  function asstDecide(tid, decision) {
    var a = asst.approvals[tid];
    if (!a || a._busy) return;
    a._busy = true; a._err = ""; asstRender();
    api("/api/assistant/approvals/" + encodeURIComponent(tid), {
      method: "POST", headers: reqHeaders(), body: JSON.stringify({ decision: decision, note: "" })
    }).then(function (res) {
      delete asst.approvals[tid];
      asstPushProgress((decision === "approve" ? "已允许执行：" : "已拒绝：") + asstPlatformName(a.platform) + " · " + tid + asstNickSuffix(a.platform));
      asstRender();
      asstRefreshStatus();
    }).catch(function (e) {
      a._busy = false;
      a._err = "提交失败，请重试";
      asstPushProgress("审批提交失败：" + tid + "（" + (e && e.message ? e.message : "网络错误") + "）");
      asstRender();
    });
  }

  function asstApplyHello(d) {
    asst.enabled = !!(d && d.enabled);
    asst.lead = (d && d.lead) || "workbuddy";
    asst.leadModel = (d && d.lead_model) || "";
    asst.leadEffort = (d && d.lead_effort) || "";
    asst.avail = (d && d.available) || null;
    var list = (d && d.approvals) || [];
    var next = {};
    list.forEach(function (a) { if (a && a.task_id) next[a.task_id] = a; });
    asst.approvals = next;
    if (d && Array.isArray(d.bubbles)) asstMergeBubbleStatus(d.bubbles);
    if (d && Array.isArray(d.tasks)) asst.tasks = d.tasks;
    if (d && Array.isArray(d.workspace_memory)) asst.memory = d.workspace_memory;
    if (d && Array.isArray(d.workspace_notes) && !asst.notesLoaded) asst.notes = d.workspace_notes;
    if (d && d.memory_stats) asst.memoryStats = d.memory_stats;
    if (d && d.work_status) asst.workStatus = d.work_status;
    asstLoadRecentArtifacts();   // 每次连上/重连都刷新一次，补齐断线期间的新产物
    asstRender();
  }

  function asstHandleEvent(d) {
    if (!d) return;
    var ev = d.event || "";
    var tid = d.task_id || "";
    var p = asstPlatformName(d.platform);
    if (ev === "approval.required") {
      // K680：实时事件里不直接展示 prompt 原文（可能含密钥）；先用项目名占位，马上拉一次脱敏后的状态
      var pjA = asstProjectName(d.cwd);
      asst.approvals[tid] = { task_id: tid, platform: d.platform || "", prompt: pjA ? ("项目：" + pjA) : ("任务 " + tid), cwd: "",
        model: d.model || "", reasoning_effort: d.reasoning_effort || "" };
      setTimeout(asstRefreshStatus, 150);
    } else if (ev === "task.approved" || ev === "task.rejected" || ev === "task.cancelled" || ev === "task.completed" || ev === "task.failed") {
      delete asst.approvals[tid];
    }
    // K323：任务状态气泡（派活 → 进行中 → 待审批 / 完成 / 失败 / 搁置）
    if (tid) {
      var bpatch = { platform: d.platform || (asst.bubbles[tid] && asst.bubbles[tid].platform) || "",
        model: d.model || "", reasoning_effort: d.reasoning_effort || "", updated_at: Number(d.at || 0) || Date.now() };
      if (ev === "created") { bpatch.status = "queued"; bpatch.status_label = "已派活"; }
      else if (ev === "session.started" || ev === "task.started") { bpatch.status = "running"; bpatch.status_label = "进行中"; }
      else if (ev === "approval.required") { bpatch.status = "waiting_approval"; bpatch.status_label = "待审批"; }
      else if (ev === "task.approved") { bpatch.status = "running"; bpatch.status_label = "进行中"; }
      else if (ev === "task.completed") { bpatch.status = "done"; bpatch.status_label = "完成"; }
      else if (ev === "task.failed") { bpatch.status = "failed"; bpatch.status_label = "失败"; }
      else if (ev === "task.rejected" || ev === "task.cancelled") { bpatch.status = "cancelled"; bpatch.status_label = "搁置"; }
      if (bpatch.status) {
        // K680：气泡只用脱敏后的标题/项目文件夹名，不把 prompt 原文（可能是密钥）塞进气泡
        if (bpatch.status === "waiting_approval") { bpatch.tier = "needs_you"; bpatch.celebrate = "wave"; }
        else if (bpatch.status === "done") { bpatch.tier = "sparkle"; bpatch.celebrate = "sparkle"; }
        else { bpatch.tier = "quiet"; bpatch.celebrate = ""; }
        var pj = asstProjectName(d.cwd);
        if (pj) bpatch.project_name = pj;
        if (!asst.bubbles[tid] || !asst.bubbles[tid].title) {
          bpatch.title = pj ? ("项目：" + pj) : ("任务 " + tid);
        }
        asstUpsertBubble(tid, bpatch);
        if (ev === "task.completed" || ev === "task.failed" || ev === "task.rejected" || ev === "task.cancelled" || ev === "approval.required" || ev === "created" || ev === "task.started" || ev === "worker.lost" || ev === "task.recovered" || ev === "task.interrupted") {
          asstScheduleBubbleRefresh();
        }
      }
    }
    var mtag = asstModelTag(d);
    var nsuf = asstNickSuffix(d.platform);
    if (ev === "created") asstPushProgress(p + " 任务已创建：" + tid + mtag + nsuf);
    else if (ev === "session.started") asstPushProgress(p + " 已接单，正在处理…" + mtag + nsuf);
    else if (ev === "task.started") asstPushProgress(p + " 正在执行：" + tid + mtag + nsuf);
    else if (ev === "approval.required") asstPushProgress("⚠ " + p + " 有一个任务需要你在上方确认：" + (asstProjectName(d.cwd) || ("任务 " + tid)) + mtag + nsuf);
    else if (ev === "task.approved") asstPushProgress(p + " 已获批准，开始执行：" + tid + nsuf);
    else if (ev === "task.rejected") asstPushProgress(p + " 已拒绝执行：" + tid + nsuf);
    else if (ev === "task.completed") asstPushProgress(p + " 任务完成：" + tid + nsuf);
    else if (ev === "task.failed") asstPushProgress(p + " 任务失败：" + tid + (d.detail ? "（" + d.detail.slice(0, 80) + "）" : "") + nsuf);
    else if (ev === "task.cancelled") asstPushProgress(p + " 任务已取消：" + tid + nsuf);
    else if (ev === "artifact.created") asstPushProgress(p + " 产出文件：" + (d.detail || tid) + "（见下方文件卡片）");
    if ((ev === "artifact.created" || ev === "task.completed") && tid) asstLoadTaskArtifacts(tid);
    asstRender();
  }

  function asstRefreshStatus() {
    if (!state.sessionId) return;
    api("/api/assistant/status?session_id=" + encodeURIComponent(state.sessionId) + (document.hidden ? "&quiet=1" : ""))
      .then(function (d) {
        var list = (d && d.pending_approvals) || [];
        var next = {};
        list.forEach(function (a) {
          if (!a || !a.task_id) return;
          var old = asst.approvals[a.task_id] || {};
          next[a.task_id] = { task_id: a.task_id, platform: a.platform || "", prompt: a.prompt || "", cwd: a.cwd || "",
            model: a.model || "", reasoning_effort: a.reasoning_effort || "",
            _busy: old._busy || false, _err: old._err || "" };
        });
        asst.approvals = next;
        asst.enabled = !!(d && d.enabled);
        asst.lead = (d && d.lead) || "workbuddy";
        asst.leadModel = (d && d.lead_model) || "";
        asst.leadEffort = (d && d.lead_effort) || "";
        asst.avail = (d && d.available) || null;
        if (d && Array.isArray(d.bubbles)) asstMergeBubbleStatus(d.bubbles);
        if (d && Array.isArray(d.tasks)) asst.tasks = d.tasks;
        if (d && Array.isArray(d.workspace_memory)) asst.memory = d.workspace_memory;
        if (d && Array.isArray(d.workspace_notes) && !asst.notesLoaded) asst.notes = d.workspace_notes;
        if (d && d.memory_stats) asst.memoryStats = d.memory_stats;
        if (d && d.work_status) asst.workStatus = d.work_status;
        asstRender();
      }).catch(function () {});
  }

  function asstConnectSSE() {
    if (asst.es || typeof EventSource === "undefined") return;
    var qs = [];
    if (state.accessToken) qs.push("token=" + encodeURIComponent(state.accessToken));
    if (asst.lastEventId > 0) qs.push("after=" + encodeURIComponent(String(asst.lastEventId)));
    // K680：页面隐藏时让服务端把气泡统一降为 quiet（不闪不招手，仍列任务）
    if (document.hidden) qs.push("quiet=1");
    var url = "/api/assistant/events" + (qs.length ? "?" + qs.join("&") : "");
    try { asst.es = new EventSource(url); } catch (e) { asst.es = null; return; }
    asst.es.onmessage = function (ev) {
      var d;
      try { d = JSON.parse(ev.data); } catch (e) { return; }
      if (!d) return;
      if (d.type === "hello") { asstApplyHello(d); asstRefreshStatus(); return; }
      if (d.type === "hub_event") {
        var eid = Number(d.event_id || 0);
        if (eid > 0 && eid <= asst.lastEventId) return;   // 断线重放去重
        if (eid > 0) asst.lastEventId = eid;
        asstHandleEvent(d);
      }
    };
    asst.es.onerror = function () {
      if (!asst.es) return;
      try { asst.es.close(); } catch (e) {}
      asst.es = null;
      setTimeout(function () { if (state.sessionId) asstConnectSSE(); }, 8000);
    };
  }

  function startAssistantTelemetry() {
    if (asst.started) { asstRefreshStatus(); return; }
    asst.started = true;
    asstRefreshStatus();
    asstConnectSSE();
    if (!asst.statusTimer) asst.statusTimer = setInterval(asstRefreshStatus, 12000);
    // K680：回到前台立刻重算一次分级（隐藏期间 quiet，回来恢复 sparkle/cheer/needs_you）
    if (!asst._visBound) {
      asst._visBound = true;
      document.addEventListener("visibilitychange", function () {
        if (!document.hidden && asst.started) asstRefreshStatus();
      });
    }
  }
  window.startAssistantTelemetry = startAssistantTelemetry;
  window.refreshAssistantStatus = asstRefreshStatus;

  /* ---------- 发送 ---------- */
  function send() {
    var content = inputEl.value.trim();
    var atts = (asst.enabled ? asst.pendingFiles.slice() : []);
    if ((!content && !atts.length) || !state.sessionId) return;
    if (asst.enabled && asst.uploading > 0) {
      asst.uploadErr = "附件还在上传，稍等一下再发";
      asstRenderPending();
      return;
    }
    // 用户在主窗发消息：由主窗接管喇叭，另一扇对话窗即使轮询到同一条也不许抢着念。
    if (window.VoiceBus && typeof window.VoiceBus.claim === "function") {
      try { window.VoiceBus.claim("main"); } catch (e) {}
    }
    // 他一开口，后面没露面的段落就作废（2026-11-19 用户定）：
    // 已经显示的留着，没发的全丢，包括已经生成好但还排队的
    cancelReplyQueue();
    if (content) window.__lastSent = content;   // ↑ 捞回上一句用（2026-11-22）
    inputEl.value = "";
    autoResize();

    var clientMsgId = "m-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
    var msg = {
      session_id: state.sessionId,
      content: content,
      client_msg_id: clientMsgId,
      client_id: state.clientId,
      client_ts: Date.now(),
      input_mode: "text",
      content_type: "text",
    };
    if (atts.length) {
      msg.attachments = atts;
      asst.pendingFiles = [];
      asst.uploadErr = "";
      asstRenderPending();
    }
    renderTemp(content, clientMsgId, atts);
    if (pref("chat.typing_indicator", true)) showTyping();
    setStatus("thinking");
    // 2026-11-27：机器人模式情绪连续性——用户说完→它"想一想"（思考眼），
    // 等回复/TTS 来了再转 talk→回落到情绪。让表情有起承转合，不是每句硬切。
    var _rm = document.getElementById("robotMode");
    if (window.robotSetMood && _rm && !_rm.hidden) window.robotSetMood("think", 6000);

    if (!atts.length && ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({
          type: "user_message", session_id: msg.session_id, client_id: msg.client_id,
          client_msg_id: msg.client_msg_id, client_ts: msg.client_ts, content: msg.content,
          content_type: "text", input_mode: "text",
        }));
      } catch (e) {
        markFailed(clientMsgId);
        enqueue(msg);
      }
    } else {
      sendViaHttp(msg);
    }
  }


  // 同一条消息可能先由 WS 推送画出来（没有栏），HTTP 回包再到——把栏补上
  function applyBracket(seq, bracket) {
    if (!bracket) return;
    const el = document.querySelector('[data-seq^="' + seq + '-"] .msg-body');
    if (!el || el.querySelector(".msg-bracket")) return;
    const br = document.createElement("div");
    br.className = "msg-bracket";
    br.textContent = bracket;
    const nameEl = el.querySelector(".msg-name");
    if (nameEl && nameEl.nextSibling) el.insertBefore(br, nameEl.nextSibling);
    else el.insertBefore(br, el.firstChild);
  }

  function sendViaHttp(msg) {
    api("/api/message", { method: "POST", headers: reqHeaders(), body: JSON.stringify(msg) })
      .then(function (data) {
        resolveAck(data.ack.client_msg_id, data.ack.seq, data.ack.message_id);
        updateLastAcked(data.ack.seq);
        renderMessage({ id: data.reply.message_id || "", seq: data.reply.seq, role: "assistant", content: data.reply.content, content_type: (data.reply.content_type || "text"), audio: (data.reply.audio || ""), audio_ms: (data.reply.audio_ms || 0), time: data.reply.time, source: data.reply.source || "", emotion: data.reply.emotion || "", emotion_intensity: data.reply.emotion_intensity || 0, bracket: data.reply.bracket || "", bubbles: data.reply.bubbles || [], memory_why: data.reply.memory_why || null, performance: data.reply.performance || null, pace_ms: data.reply.pace_ms || 0, repair: data.reply.repair || null });
        applyBracket(data.reply.seq, data.reply.bracket || "");
        updateLastAcked(data.reply.seq);
        if (data.system_warning) {
      renderSystemWarning(data.system_warning);
      // 状态符号 C2（2026-11-21）：模型没接上时冒一下"!"，2.5 秒后自己收。
      // 注意：真实的失败提示是 system_warning.type，不是聊天消息的 type——这里才是正路。
      if (data.system_warning.type === "llm_failed" && window.Sym) {
        window.Sym.start("bang");
        setTimeout(function () {
          if (window.Sym.current && window.Sym.current() === "bang") window.Sym.stop();
        }, 2500);
      }
    }
        setStatus("online");
      })
      .catch(function () {
        removeTyping();
        if (msg.attachments && msg.attachments.length) {
          markFailed(msg.client_msg_id, "未发送：附件已放回输入框上方，可再点发送");
          if (asst.enabled) {
            msg.attachments.forEach(function (f) {
              var dup = asst.pendingFiles.some(function (x) { return x && x.path === f.path; });
              if (!dup) asst.pendingFiles.push(f);
            });
            asstRenderPending();
          }
        } else {
          markFailed(msg.client_msg_id);
          enqueue(msg);
        }
        setStatus("offline");
      });
  }

  function enqueue(msg) {
    state.outbox.push({
      session_id: msg.session_id, content: msg.content, client_msg_id: msg.client_msg_id,
      client_id: msg.client_id, client_ts: msg.client_ts,
      input_mode: msg.input_mode || "text", content_type: msg.content_type || "text",
      audio: msg.audio || "", audio_ms: msg.audio_ms || 0,
    });
    saveState();
  }

  function flushOutbox() {
    if (!state.outbox.length) return;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    var queue = state.outbox.slice();
    state.outbox = [];
    saveState();
    queue.forEach(function (m) {
      try {
        ws.send(JSON.stringify({
          type: "user_message", session_id: m.session_id, client_id: m.client_id,
          client_msg_id: m.client_msg_id, client_ts: m.client_ts, content: m.content,
          content_type: m.content_type || "text", input_mode: m.input_mode || "text",
          audio: m.audio || "", audio_ms: m.audio_ms || 0,
        }));
      } catch (e) {
        state.outbox.push(m);
        saveState();
      }
    });
  }

  /* 分享：链接或文档 → 后端只取文字让它读 → 显示评价。纯本地，不识别图片视频。 */
  (function () {
    var modal = document.getElementById("shareModal");
    var urlI = document.getElementById("shareUrl");
    var noteI = document.getElementById("shareNote");
    var tip = document.getElementById("shareTip");
    var openB = document.getElementById("shareLinkBtn");
    if (!modal || !openB) return;
    var mode = "link", pickedFile = null;
    var paneLink = document.getElementById("sharePaneLink");
    var paneFile = document.getElementById("sharePaneFile");
    var tabs = modal.querySelectorAll(".share-tabs button");

    function setMode(m) {
      mode = m;
      tabs.forEach(function (b) { b.classList.toggle("on", b.dataset.tab === m); });
      paneLink.hidden = (m !== "link");
      paneFile.hidden = (m !== "file");
      if (tip) tip.textContent = "";
    }
    tabs.forEach(function (b) { b.onclick = function () { setMode(b.dataset.tab); }; });

    function close() { modal.hidden = true; if (tip) tip.textContent = ""; }
    openB.onclick = function () { modal.hidden = false; if (urlI) urlI.focus(); };
    var cancel = document.getElementById("shareCancel");
    if (cancel) cancel.onclick = close;
    modal.addEventListener("click", function (e) { if (e.target === modal) close(); });

    var pick = document.getElementById("sharePick");
    var fname = document.getElementById("shareFileName");
    var fileInput = document.createElement("input");
    fileInput.type = "file";
    fileInput.accept = ".txt,.md,.markdown,.docx,.pptx,.xlsx,.epub,.pdf";
    fileInput.style.display = "none";
    document.body.appendChild(fileInput);
    if (pick) pick.onclick = function () { fileInput.click(); };
    fileInput.onchange = function () {
      pickedFile = fileInput.files && fileInput.files[0];
      if (fname) fname.textContent = pickedFile ? ("已选：" + pickedFile.name) : "还没选文件";
    };

    function showResult(d, label) {
      if (!d.ok) { if (tip) tip.textContent = d.error || "没读出来"; return; }
      close();
      renderMessage({ seq: (d.reply_seq || 0) - 1, role: "user",
        content: "分享给你看：" + (label || d.title || d.name),
        content_type: "text", time: Date.now() });
      renderMessage({ seq: d.reply_seq || 0, role: "assistant",
        content: d.reply || "", content_type: "text", time: Date.now(),
        source: "", bracket: "" });
      urlI.value = ""; noteI.value = ""; pickedFile = null;
      if (fname) fname.textContent = "还没选文件";
      fileInput.value = "";
    }

    var send = document.getElementById("shareSend");
    if (send) send.onclick = function () {
      var note = (noteI.value || "").trim();
      if (!state.sessionId) { if (tip) tip.textContent = "还没连上，等一下"; return; }
      if (mode === "link") {
        var url = (urlI.value || "").trim();
        if (!url) { if (tip) tip.textContent = "先粘一个链接"; return; }
        if (tip) tip.textContent = "正在抓正文读一遍…";
        send.disabled = true;
        fetch("/api/share/link", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: state.sessionId, url: url, note: note })
        }).then(function (r) { return r.json(); }).then(function (d) {
          send.disabled = false; showResult(d, d.title);
        }).catch(function () { send.disabled = false; if (tip) tip.textContent = "分享失败，稍后再试"; });
      } else {
        if (!pickedFile) { if (tip) tip.textContent = "先选一个文档"; return; }
        if (tip) tip.textContent = "正在读文档…";
        send.disabled = true;
        var fd = new FormData();
        fd.append("file", pickedFile);
        fd.append("session_id", state.sessionId);
        fd.append("note", note);
        fetch("/api/share/file", { method: "POST", body: fd })
          .then(function (r) { return r.json(); }).then(function (d) {
            send.disabled = false; showResult(d, d.name);
          }).catch(function () { send.disabled = false; if (tip) tip.textContent = "分享失败，稍后再试"; });
      }
    };
  })();

  /* ---------- 会话与 HTTP 轮询兜底 ---------- */
  // 他在不在看这个页面：切 App / 锁屏时告诉后端，别在后台自说自话。
  // 2026-11-19：带上设备类型——手机和电脑是两回事，后端靠这个判断
  // "人在手机前还是电脑前"：手机开着会话界面时，电脑端就不插话了。
  function deviceKind() {
    var ua = navigator.userAgent || "";
    return /Mobile|Android|iPhone|iPod|iPad|Windows Phone|HarmonyOS/i.test(ua)
      ? "mobile" : "desktop";
  }
  function reportPresence() {
    if (!state.sessionId) return;
    api("/api/presence", {
      method: "POST",
      headers: reqHeaders(),
      body: JSON.stringify({
        session_id: state.sessionId,
        visible: !document.hidden,
        device: deviceKind()
      })
    }).catch(function () {});
  }
  document.addEventListener("visibilitychange", function () {
    reportPresence();
    if (!document.hidden) {
      clearProactiveNotice();   // 回到页面就把"有新消息"的提示清掉
      syncHttp();
    }
  });
  setInterval(reportPresence, 20000);   // 页面开着就每 20 秒报一次，后端据此判断"人还在"

  // 电脑端主动发言总闸：手机和电脑都能一键关。
  // 关掉后电脑端不再主动说话（你说它就回），用于"人在手机前/离开电脑"时省得它自说自话。
  var deskSwitchBtn = document.getElementById("deskSwitchBtn");
  function paintDeskSwitch(on) {
    if (!deskSwitchBtn) return;
    deskSwitchBtn.classList.toggle("off", !on);
    deskSwitchBtn.setAttribute("aria-pressed", on ? "true" : "false");
    deskSwitchBtn.title = "电脑端主动发言（" + (on ? "开" : "关") + "）";
  }
  function loadDeskSwitch() {
    if (!deskSwitchBtn) return;
    api("/api/presence/desktop")
      .then(function (d) { paintDeskSwitch(!(d && d.enabled === false)); })
      .catch(function () {});
  }
  if (deskSwitchBtn) {
    // 2026-12-03：主动发言总开关已经关掉，桌面端这个按钮只剩一个会误导人的死开关；
    // 手机端保留（手机输入法用户习惯用那个叉形按钮），桌面端直接收起。
    if (isDesktopApp()) deskSwitchBtn.style.display = "none";
    deskSwitchBtn.addEventListener("click", function () {
      var next = deskSwitchBtn.getAttribute("aria-pressed") !== "true";
      paintDeskSwitch(next);
      api("/api/presence/desktop", {
        method: "POST", headers: reqHeaders(), body: JSON.stringify({ enabled: next })
      }).then(function (d) {
        var on = !(d && d.enabled === false);
        paintDeskSwitch(on);
        prefs["presence.desktop_enabled"] = on;
      }).catch(function () { paintDeskSwitch(!next); });
    });
  }

  function startOfToday() {
    var d = new Date();
    d.setHours(0, 0, 0, 0);
    return d.getTime();
  }

  function isDesktopApp() {
    // 真正装在桌面的 Electron 才把当前会话设为主对话；普通浏览器/测试
    // 新建的会话不能改主对话，否则外通道消息会被带到错误的会话里。
    return /Electron/i.test((navigator && navigator.userAgent) || "");
  }

  function bindMainSession() {
    if (!state.sessionId || !isDesktopApp()) return Promise.resolve();
    return api("/api/session/bind", {
      method: "POST", headers: reqHeaders(),
      body: JSON.stringify({ session_id: state.sessionId })
    }).catch(function () { return null; });
  }

  function resetWSForSession() {
    // 2026-12-12 空壳验收：点了“开始新会话”后，HTTP 已经切到新 session，
    // 但旧 WebSocket 还挂在旧 session 上；下一条消息走 WS 就会被写回旧会话。
    // 机器人形态最容易撞上（它切过去先说话）。换会话必须先把旧连接断开。
    if (wsTimer) { clearTimeout(wsTimer); wsTimer = null; }
    if (ws) {
      try { ws.onclose = null; ws.close(); } catch (e) {}
      ws = null;
    }
  }

  function createSession() {
    return api("/api/session", {
      method: "POST", headers: reqHeaders(),
      body: JSON.stringify({ persona_id: "default" })
    }).then(function (data) {
      state.sessionId = data.session_id;
      state.lastAckedSeq = 0;
      saveState();
      resetWSForSession();
      try { messagesEl.innerHTML = ""; } catch (e) {}
      updateEmptyState();
      return bindMainSession().then(function () { return data; });
    });
  }

  function ensureSession() {
    // 用户刚点过“开始新会话”：必须新建，不能因为“今天已有消息”又接回旧会话。
    if (state.forceNewSession) {
      state.forceNewSession = false;
      saveState();
      return createSession();
    }
    if (state.sessionId) {
      // 2026-12-01：打开就接"今天"这一段。上次的会话是昨天（或更早）的，
      // 就开一个新的——以前重启后一点开就是上周的对话，用户以为它把时间搞混了。
      // 拿不到 brief（断网 / 老后端）就不动，宁可接着老会话，也不能把对话弄丢。
      var sid = state.sessionId;
      return api("/api/session/" + sid + "/brief")
        .then(function (b) {
          if (b && b.exists === false) return createSession();       // 会话没了（换库/清过），重开
          if (b && Number(b.messages) > 0 && Number(b.last_at) > 0
              && Number(b.last_at) < startOfToday()) {
            // 2026-12-03：本机记的还是昨天的会话时，先看今天有没有别的端
            // （手机/桌面）已经开好的会话；有就接过去，不再各开各的，
            // 否则手机上的文字和语音会落在另一个 session，聊天记录对不上。
            return api("/api/session/latest").then(function (d) {
              if (d && d.session_id && Number(d.last_at || 0) >= startOfToday()) {
                state.sessionId = d.session_id;
                state.lastAckedSeq = 0;
                saveState();
                resetWSForSession();
                return null;
              }
              return createSession();
            });
          }
          return null;
        })
        .then(function () { return bindMainSession(); })
        .catch(function () { return null; });
    }
    // 本地没记住会话（换设备 / 清了缓存 / 无痕），先接回最近那个有消息的。
    // 但手机第一次打开时，如果最近那个是上周/几天前的旧会话，不能直接把它整段铺开——
    // 否则一进手机就是几十条历史，用户分不清哪句是今天说的。只有“最近消息就在今天”
    // 才接上；否则开今天的新会话。旧记录仍可在聊天记录页看，不会丢。
    return api("/api/session/latest")
      .then(function (d) {
        if (d && d.session_id && Number(d.last_at || 0) >= startOfToday()) {
          return { session_id: d.session_id };
        }
        return api("/api/session", {
          method: "POST", headers: reqHeaders(),
          body: JSON.stringify({ persona_id: "default" })
        });
      })
      .then(function (data) {
        state.sessionId = data.session_id;
        state.lastAckedSeq = 0;
        saveState();
        return bindMainSession();
      });
  }

  function syncHttp(full) {
    if (!state.sessionId) return Promise.resolve();
    // full=true：开机/刷新时按"读最近一屏"来，不用 after_seq 增量。
    // 2026-11-21 修：以前刷新只拉 after_seq 之后的增量，可 last_acked_seq 记的是上一次的值，
    // 若它已经等于或超过 latest_seq（换会话、删过消息、装过新包），就一条都拉不到 → 白屏。
    var since = full ? 0 : state.lastAckedSeq;
    if (full) { try { messagesEl.innerHTML = ""; } catch (e) {} updateEmptyState(); }
    // recent=1：首屏只要最近这一屏（后端的 limit 是"从最早往后数"，不看 recent 会显示很早以前的话）
    return api("/api/session/" + state.sessionId + "/messages?after_seq=" + since
               + "&limit=200" + (full ? "&recent=1" : ""))
      .then(function (data) {
        // 补历史/重连补发时不自动播报，否则一刷新就把旧消息全念一遍
        suppressAutoPlay = true;
        if (full) _oldestSeq = null;
        (data.messages || []).forEach(function (m) { renderMessage(m); noteOldest(m); updateLastAcked(m.seq); });
        suppressAutoPlay = false;
        updateLastAcked(data.latest_seq);
        if (full) scrollBottom();          // 开屏落在最后一条，不从顶部开始
        return flushOutbox();
      })
      .catch(function (e) {
        if (e && e.message === "HTTP 404") {
          state.sessionId = null;
          state.lastAckedSeq = 0;
          saveState();
          messagesEl.innerHTML = "";
          return ensureSession().then(syncHttp);
        }
        throw e;
      });
  }

  function startPolling() {
    if (pollTimer) return;
    // 2026-11-19：15s → 6s。主动消息最快 6 秒一条，兜底轮询得跟得上，
    // 否则手机端 WS 假在线时，最长要等 15 秒才刷出新话，用户以为没反应。
    // 这是兜底，不是主通道——正常情况消息一落库就由 WS 实时推过来了。
    pollTimer = setInterval(function () {
      if (!navigator.onLine) return;
      syncHttp().catch(function () { setStatus("offline"); });
    }, 6000);
  }

  function stopPolling() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }

  /* K670：先问清当前是哪个角色，再按角色取自己的会话/待发队列（app.js 比 petid.js 先跑，
     此时 window.PET 可能还没就绪，就直接问 /api/identity）。 */
  function loadRoleStorage() {
    if (state._roleLoaded) return Promise.resolve(state.charId);
    if (state._roleLoading) return state._roleLoading;
    var getCid = function () {
      if (window.PET && window.PET.charId) return Promise.resolve(String(window.PET.charId));
      return fetch("/api/identity", { cache: "no-store" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          var cid = d && d.character && d.character.id ? String(d.character.id) : "";
          if (window.PET && !window.PET.charId && cid) {
            try { window.PET.charId = cid; } catch (e) {}
          }
          return cid;
        }).catch(function () { return ""; });
    };
    state._roleLoading = getCid().then(function (cid) {
      cid = cid ? String(cid) : "";
      state.charId = cid;
      state._keys = {
        session: roleKey(LS.session, cid),
        seq: roleKey(LS.seq, cid),
        outbox: roleKey(LS.outbox, cid),
      };
      var savedSession = localStorage.getItem(state._keys.session);
      if (savedSession === null && (!cid || cid === "default")) savedSession = localStorage.getItem(LS.session) || null;
      state.sessionId = savedSession || null;
      var savedSeq = localStorage.getItem(state._keys.seq);
      state.lastAckedSeq = savedSeq ? parseInt(savedSeq, 10) : 0;
      var savedOutbox = localStorage.getItem(state._keys.outbox);
      try { state.outbox = savedOutbox ? JSON.parse(savedOutbox) : []; } catch (e) { state.outbox = []; }
      state._roleLoaded = true;
      return cid;
    });
    return state._roleLoading;
  }

  function boot() {
    loadPrefs();
    loadDeskSwitch();
    // 机器人形态只在手机端可用（电脑端保持原界面）
    try {
      var rbtn = document.getElementById("robotBtn");
      // 电脑端也能用机器人形态（2026-11-23：手机能用的电脑端也要能用）
      if (rbtn) rbtn.hidden = false;
      if (window.initRobotMode) window.initRobotMode();
    } catch (e) {}
    setStatus("connecting");
    startAssistantTelemetry();
    // 刚开机时后端可能还没监听端口：退避重试，别停在 offline 让用户手动刷新
    var tries = 0;
    function attempt() {
      tries += 1;
      ensureSession()
        .then(function () {
          connectWS();
          return syncHttp(true);          // 开机先读最近一屏（不再依赖 last_acked 增量）
        })
        .then(function () {
          if (ws && ws.readyState === WebSocket.OPEN) { setStatus("online"); }
          startPolling();   // 无论 WS 在不在，兜底轮询常开（6s），防假在线漏消息
        })
        .catch(function () {
          setStatus("offline");
          if (tries < 20) { setTimeout(attempt, Math.min(3000, 300 * tries)); }
          else { startPolling(); }
        });
    }
    loadRoleStorage().then(function () { attempt(); }, function () { attempt(); });
  }

  /* ---------- 事件 ---------- */
  window.addEventListener("online", function () { boot(); });
  window.addEventListener("offline", function () { setStatus("offline"); });

  // WS 心跳保活
  setInterval(function () {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "ping", ts: Date.now() }));
    }
  }, 30000);

  /* 麦克风不可用的温和提示（2026-11-24）：
     http 网页浏览器不给麦克风权限（只有 https / localhost 才有），这是浏览器硬规矩，
     不是程序坏了。以前直接 alert("当前环境不支持录音") 很吓人，还让人以为机器人打不开。
     改成非阻塞提示 + 给出可执行的解决办法。 */
  function micUnavailableTip(custom) {
    var msg = custom || "这个网址是 http，浏览器不让用麦克风。想用语音/免提，请用 https 地址（配对页里的 cpolar 那种），http 局域网地址只能聊天和看表情。";
    if (window.robotMode && !window.robotMode.hidden && typeof window.robotShowBracket === "function") {
      window.robotShowBracket("（要说话得用 https 地址）", 5000);
    } else if (typeof window.showToast === "function") {
      window.showToast(msg);
    } else {
      // 兜底：建一个短暂显示的小条，绝不用 alert 打断
      var t = document.getElementById("micTipBar");
      if (!t) {
        t = document.createElement("div");
        t.id = "micTipBar";
        t.style.cssText = "position:fixed;left:50%;bottom:88px;transform:translateX(-50%);z-index:9996;" +
          "max-width:88vw;background:rgba(40,30,70,.94);color:#fff;padding:10px 14px;border-radius:10px;" +
          "font-size:13px;line-height:1.6;box-shadow:0 6px 24px rgba(0,0,0,.3)";
        document.body.appendChild(t);
      }
      t.textContent = msg;
      clearTimeout(micUnavailableTip._t);
      micUnavailableTip._t = setTimeout(function () { if (t.parentNode) t.parentNode.removeChild(t); }, 5000);
    }
  }
  window.micUnavailableTip = micUnavailableTip;

  /* ---------- 语音（录音→ASR，TTS 播放/打断） ---------- */
  var voiceBtn = document.getElementById("voiceBtn");
  var mediaRecorder = null;
  var audioChunks = [];
  var audioEl = new Audio();
  audioEl.setAttribute("playsinline", "");   // iOS 不加这个容易只出声不出画面/被拦
  audioEl.preload = "auto";
  var playingSeq = null;
  var lastReplyEmotion = "calm";   // R3：TTS 播放时告诉外壳「哪种情绪在说话」

  // R3 情绪说话：把「正在说 / 说完了 + 情绪」发给外层 shell（仅同源父窗）
  function shellPostTalk(on, emotion) {
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({
          shellTalk: { on: !!on, emotion: String(emotion || "calm") }
        }, "*");
      }
    } catch (e) {}
  }

  /* ---------- K658 说话语气氛围灯（机器人形态 + 主窗同步） ----------
     同一套引擎 VoiceLight：说话文本先做语气/节奏分析，TTS 播放时再叠加真实音频
     分析（音量 RMS、频谱质心、起音密度）。语气越急 → 脉动越快、越亮、起落越利落；
     语气越缓 → 变化越慢、亮度越柔。引擎跑在 index.html 里，状态节流发给外层 shell，
     这样桌面端右栏头像和机器人全屏形态是同一盏灯。 */
  var VL_PENDING = null;
  var VL_ENGINE = null;
  var VL_LAST_POST = 0;
  var VL_LAST_ACTIVE = null;
  var VL_LAST_STATE = null;
  // K659 随声灯光：麦克风只由本页统一持有；迷你窗通过 localStorage 读主窗状态
  var VL_AMBIENT = {
    mode: null, listening: false, stream: null, demo: null, engine: null, last: null,
    error: "", lastInfoSig: "", pendingSeq: 0
  };
  var VL_MAIN_WRITE_LAST = 0;
  var VL_MAIN_WRITE_ACTIVE = null;

  function voiceLightEnabled() {
    return !!(window.VoiceLight && window.VoiceLight.enabled());
  }
  function voiceLightCompactState(st) {
    return {
      active: !!st.active, mode: st.mode || "", source: st.source || "", ambientKind: st.ambientKind || "",
      urgency: st.urgency || 0, pulseHz: st.pulseHz || 0, brightness: st.brightness || 0, opacity: st.opacity || 0,
      wave: st.wave || 0, hue: st.hue || 0, hue2: st.hue2 || 0, sat: st.sat || 0, scale: st.scale || 1,
      level: st.level || 0, bpm: st.bpm || 0, beat: st.beat || 0, bass: st.bass || 0, mid: st.mid || 0, treble: st.treble || 0
    };
  }
  function writeVoiceLightStateMain(st) {
    if (!window.VoiceLight) return;
    var active = !!(st && st.active) && voiceLightEnabled();
    var now = Date.now();
    if (active === VL_MAIN_WRITE_ACTIVE && now - VL_MAIN_WRITE_LAST < 55) return;
    VL_MAIN_WRITE_LAST = now;
    VL_MAIN_WRITE_ACTIVE = active;
    try {
      var payload = {
        at: now, active: active, mode: st && st.mode || "", source: st && st.source || "",
        ambientKind: st && st.ambientKind || "", bpm: st && st.bpm || 0,
        state: active ? voiceLightCompactState(st) : { active: false, hue: st && st.hue, hue2: st && st.hue2, pulseHz: st && st.pulseHz }
      };
      localStorage.setItem(window.VoiceLight.AMBIENT_STATE_KEY_MAIN, JSON.stringify(payload));
    } catch (e) {}
  }
  function publishVoiceLightState(st) {
    applyRobotVoiceLight(st);
    postVoiceLightToShell(st);
    writeVoiceLightStateMain(st);
  }
  function ensureVoiceLightEngine() {
    if (!window.VoiceLight) return null;
    if (VL_ENGINE) return VL_ENGINE;
    VL_ENGINE = window.VoiceLight.createEngine({
      audioEl: audioEl,
      minInterval: 45,
      onState: function (st) {
        VL_LAST_STATE = st;
        if (st && st.active) { publishVoiceLightState(st); return; }
        // 说话结束：如果随声灯光还在听，把灯交还给环境声；否则回待机
        if (voiceLightEnabled() && VL_AMBIENT.engine && VL_AMBIENT.last) { publishVoiceLightState(VL_AMBIENT.last); return; }
        publishVoiceLightState(st);
      }
    });
    return VL_ENGINE;
  }
  function applyRobotVoiceLight(st) {
    var rm = document.getElementById("robotMode");
    var rl = document.getElementById("robotLight");
    if (!rm || !window.VoiceLight) return;
    var isAmb = !!(st && st.mode === "ambient" && st.active);
    if (!window.VoiceLight.enabled()) {
      window.VoiceLight.applyCss(rm, { active: false });
      if (rl) { rl.classList.remove("active", "idle", "ambient"); rl.classList.add("off"); }
      return;
    }
    if (rl) { rl.classList.remove("off"); rl.classList.toggle("ambient", isAmb); }
    if (st && st.active) {
      if (rl) { rl.classList.remove("idle"); rl.classList.add("active"); }
      window.VoiceLight.applyCss(rm, st);
    } else {
      if (rl) { rl.classList.remove("active"); rl.classList.add("idle"); rl.classList.remove("ambient"); }
      rm.style.setProperty("--vl-op", "0");
      rm.style.setProperty("--vl-b", "0");
    }
  }
  function postVoiceLightToShell(st) {
    try {
      if (!window.parent || window.parent === window) return;
      var en = voiceLightEnabled();
      var active = !!(st && st.active) && en;
      var now = performance.now();
      if (!active && VL_LAST_ACTIVE !== true) return;
      if (now - VL_LAST_POST < 45 && VL_LAST_ACTIVE === active) return;
      VL_LAST_POST = now;
      VL_LAST_ACTIVE = active;
      var out;
      if (active) {
        out = {
          active: true, mode: st.mode, source: st.source, emotion: st.emotion,
          urgency: st.urgency, pulseHz: st.pulseHz, brightness: st.brightness,
          opacity: st.opacity, wave: st.wave, hue: st.hue, hue2: st.hue2,
          sat: st.sat, scale: st.scale, level: st.level, onsetRate: st.onsetRate,
          audioAttached: !!st.audioAttached, t: st.t,
          ambientKind: st.ambientKind || "", bpm: st.bpm || 0, beat: st.beat || 0,
          bass: st.bass || 0, treble: st.treble || 0, centroid: st.centroid || 0
        };
      } else {
        out = { active: false, hue: st && st.hue, hue2: st && st.hue2, pulseHz: st && st.pulseHz, ambientKind: st && st.ambientKind || "" };
      }
      window.parent.postMessage({ voiceLight: out }, "*");
    } catch (e) {}
  }
  function voiceLightArm(text, emotion) {
    var t = "";
    try { t = cleanForSpeech(text); } catch (e) { t = String(text || ""); }
    if (!t) { VL_PENDING = null; return; }
    VL_PENDING = { text: t, emotion: String(emotion || lastReplyEmotion || "calm") };
  }
  function voiceLightStartAudio() {
    if (!VL_PENDING) return;
    var eng = ensureVoiceLightEngine();
    if (!eng) return;
    eng.start({ text: VL_PENDING.text, emotion: VL_PENDING.emotion, source: "tts", mode: "audio", autoStop: false });
  }
  function voiceLightStart(text, emotion, mode) {
    var eng = ensureVoiceLightEngine();
    if (!eng) return;
    var t = String(text || "");
    try { t = cleanForSpeech(t) || t; } catch (e) {}
    eng.start({
      text: t, emotion: String(emotion || lastReplyEmotion || "calm"),
      source: mode === "cadence" ? "system" : "tts",
      mode: mode === "cadence" ? "cadence" : "audio",
      autoStop: mode === "cadence"
    });
  }
  function voiceLightStop() {
    if (VL_ENGINE) { try { VL_ENGINE.stop(); } catch (e) {} }
  }
  function voiceLightRefreshToggle() {
    var en = voiceLightEnabled();
    var b = document.getElementById("robotLightBtn");
    if (b) {
      b.classList.toggle("on", en);
      b.setAttribute("aria-pressed", en ? "true" : "false");
      b.textContent = en ? "灯光" : "灯光关";
    }
    if (!VL_LAST_STATE || !VL_LAST_STATE.active) {
      if (en && VL_AMBIENT.last && VL_AMBIENT.engine && VL_AMBIENT.last.active) applyRobotVoiceLight(VL_AMBIENT.last);
      else applyRobotVoiceLight(null);
    }
    voiceLightAmbientSyncMaster();
  }
  window.addEventListener("voicelight-change", voiceLightRefreshToggle);
  window.addEventListener("voicelight-ambient-change", function () {
    ambientUpdateRobotUI();
    ambientPostInfo(false);
  });
  window.addEventListener("storage", function (ev) {
    if (!ev || ev.key === (window.VoiceLight && window.VoiceLight.STORAGE_KEY)) voiceLightRefreshToggle();
  });
  // 内层调试/验收接口：不打开机器人形态也能核对引擎数值与 DOM 变量
  window.__voiceLightDebug = function () {
    var rm = document.getElementById("robotMode");
    var rl = document.getElementById("robotLight");
    var ambInfo = ambientInfoSnapshot();
    var displayState = (VL_LAST_STATE && VL_LAST_STATE.active) ? VL_LAST_STATE
      : ((VL_AMBIENT.last && VL_AMBIENT.last.active && voiceLightEnabled()) ? VL_AMBIENT.last : null);
    return {
      available: !!window.VoiceLight,
      enabled: voiceLightEnabled(),
      active: !!(VL_LAST_STATE && VL_LAST_STATE.active),
      state: VL_LAST_STATE,
      displayState: displayState,
      ambient: ambInfo,
      ambientMode: VL_AMBIENT.mode,
      ambientState: VL_AMBIENT.last,
      engine: VL_ENGINE ? VL_ENGINE.debug() : null,
      ambientEngine: VL_AMBIENT.engine ? VL_AMBIENT.engine.debug() : null,
      css: rm ? {
        hue: rm.style.getPropertyValue("--vl-hue"),
        b: rm.style.getPropertyValue("--vl-b"),
        op: rm.style.getPropertyValue("--vl-op"),
        hz: rm.style.getPropertyValue("--vl-hz"),
        pulse: rm.style.getPropertyValue("--vl-pulse"),
        scale: rm.style.getPropertyValue("--vl-scale")
      } : null,
      lightClass: rl ? rl.className : ""
    };
  };
  window.__voiceLightSim = function (text, emotion, mode) {
    voiceLightStart(text, emotion || "calm", mode || "cadence");
    return window.__voiceLightDebug();
  };
  window.__voiceLightStop = function () {
    voiceLightStop();
    return window.__voiceLightDebug();
  };

  /* ---------- K659 随声灯光（主内页统一持有麦克风） ----------
     默认关闭；只有用户勾选/点机器人「随声」才请求麦克风。麦克风/本地演示流只在
     本页内存里做频谱与节拍分析，不录音、不保存、不上传；关闭或页面卸载立即释放音轨。
     显示优先级：桌宠自己说话 > 随声（声音有效） > 待机。 */
  function ambientKindLabel(k, bpm) {
    if (k === "music") return "音乐" + (bpm ? " " + bpm + " BPM" : "");
    if (k === "voice") return "人声";
    return "安静";
  }
  function ambientInfoSnapshot() {
    var en = voiceLightEnabled();
    var pref = !!(window.VoiceLight && window.VoiceLight.ambientEnabled());
    var listening = !!VL_AMBIENT.listening && en;
    var last = VL_AMBIENT.last;
    var kind = "silence", bpm = 0;
    if (listening && last) { kind = last.ambientKind || "silence"; bpm = last.bpm || 0; }
    return {
      enabled: en, listening: listening, kind: kind, bpm: bpm,
      error: VL_AMBIENT.error || "", pref: pref
    };
  }
  function ambientUpdateRobotUI() {
    var info = ambientInfoSnapshot();
    var b = document.getElementById("robotMicBtn");
    if (b) {
      var pending = VL_AMBIENT.mode === "mic-pending";
      var on = !!info.pref || !!VL_AMBIENT.listening;
      b.classList.toggle("on", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.textContent = pending ? "随声…" : (on ? "随声" : "随声关");
    }
    var listen = document.getElementById("robotListen");
    if (listen) {
      if (info.enabled && info.listening) {
        listen.textContent = "正在听 · " + ambientKindLabel(info.kind, info.bpm);
        listen.hidden = false;
      } else if (info.enabled && VL_AMBIENT.mode === "mic-pending") {
        listen.textContent = "正在听 · 请求麦克风…";
        listen.hidden = false;
      } else {
        listen.hidden = true;
        listen.textContent = "正在听";
      }
    }
  }
  function ambientPostInfo(force) {
    ambientUpdateRobotUI();
    var info = ambientInfoSnapshot();
    var sig = JSON.stringify(info);
    if (!force && sig === VL_AMBIENT.lastInfoSig) return info;
    VL_AMBIENT.lastInfoSig = sig;
    try {
      if (window.parent && window.parent !== window) window.parent.postMessage({ voiceLightInfo: info }, "*");
    } catch (e) {}
    return info;
  }
  function stopAmbientInternal(keepPref, keepError) {
    VL_AMBIENT.pendingSeq++;
    if (VL_AMBIENT.engine) { try { VL_AMBIENT.engine.dispose(); } catch (e) {} VL_AMBIENT.engine = null; }
    if (VL_AMBIENT.demo) { try { VL_AMBIENT.demo.stop(); } catch (e2) {} VL_AMBIENT.demo = null; }
    if (VL_AMBIENT.stream && window.VoiceLight) {
      try { window.VoiceLight.stopStream(VL_AMBIENT.stream); } catch (e3) {}
    }
    VL_AMBIENT.stream = null;
    VL_AMBIENT.mode = null;
    VL_AMBIENT.listening = false;
    VL_AMBIENT.last = null;
    if (!keepError) VL_AMBIENT.error = "";
    if (!keepPref && window.VoiceLight) window.VoiceLight.setAmbientEnabled(false);
    if (!(VL_LAST_STATE && VL_LAST_STATE.active && voiceLightEnabled())) {
      publishVoiceLightState({ active: false, mode: "ambient" });
    }
    ambientPostInfo(true);
  }
  function onAmbientState(st) {
    VL_AMBIENT.last = st;
    if (!voiceLightEnabled()) return;
    if (VL_LAST_STATE && VL_LAST_STATE.active) return; // 说话优先，灯不抢
    publishVoiceLightState(st);
    ambientPostInfo(false);
  }
  function startAmbientEngine(stream, source, audioContext) {
    if (!window.VoiceLight) return false;
    VL_AMBIENT.last = null;
    try {
      VL_AMBIENT.engine = window.VoiceLight.createAmbientEngine({
        stream: stream, audioContext: audioContext || null, source: source || "mic",
        minInterval: 45, onState: onAmbientState
      });
    } catch (e) { VL_AMBIENT.engine = null; return false; }
    VL_AMBIENT.listening = true;
    var ok = false;
    try { ok = VL_AMBIENT.engine.start(); } catch (e2) { ok = false; }
    if (!ok) {
      try { VL_AMBIENT.engine.dispose(); } catch (e3) {}
      VL_AMBIENT.engine = null; VL_AMBIENT.listening = false;
      return false;
    }
    return true;
  }
  function voiceLightAmbientSet(on) {
    return new Promise(function (resolve) {
      if (!window.VoiceLight) { resolve(false); return; }
      if (!on) {
        stopAmbientInternal(false, false);
        resolve(true);
        return;
      }
      if (!voiceLightEnabled()) {
        VL_AMBIENT.error = "";
        ambientPostInfo(true);
        resolve(false);
        return;
      }
      if (VL_AMBIENT.listening && VL_AMBIENT.mode === "mic") { resolve(true); return; }
      stopAmbientInternal(true, true);
      window.VoiceLight.setAmbientEnabled(true);
      VL_AMBIENT.error = "";
      VL_AMBIENT.pendingSeq++;
      var seq = VL_AMBIENT.pendingSeq;
      VL_AMBIENT.mode = "mic-pending";
      ambientPostInfo(true);
      window.VoiceLight.requestMicStream().then(function (stream) {
        if (seq !== VL_AMBIENT.pendingSeq || !window.VoiceLight.ambientEnabled() || !voiceLightEnabled()) {
          try { window.VoiceLight.stopStream(stream); } catch (e) {}
          resolve(false);
          return;
        }
        VL_AMBIENT.stream = stream;
        VL_AMBIENT.mode = "mic";
        if (!startAmbientEngine(stream, "mic", null)) {
          try { window.VoiceLight.stopStream(stream); } catch (e2) {}
          VL_AMBIENT.stream = null; VL_AMBIENT.mode = null; VL_AMBIENT.listening = false;
          VL_AMBIENT.error = "麦克风分析没启动成功，稍后再试一次。";
          window.VoiceLight.setAmbientEnabled(false);
          ambientPostInfo(true);
          resolve(false);
          return;
        }
        ambientPostInfo(true);
        resolve(true);
      }).catch(function (err) {
        if (seq !== VL_AMBIENT.pendingSeq) { resolve(false); return; }
        VL_AMBIENT.mode = null;
        VL_AMBIENT.listening = false;
        VL_AMBIENT.error = window.VoiceLight.micErrorText(err);
        window.VoiceLight.setAmbientEnabled(false);
        ambientPostInfo(true);
        resolve(false);
      });
    });
  }
  function voiceLightAmbientDemo(kind) {
    if (!window.VoiceLight || !voiceLightEnabled()) return false;
    stopAmbientInternal(true, true);
    window.VoiceLight.setAmbientEnabled(true);
    VL_AMBIENT.error = "";
    kind = kind === "voice" ? "voice" : "beat";
    var demo = null;
    try { demo = window.VoiceLight.createDemoStream(kind, kind === "beat" ? { bpm: 120 } : {}); } catch (e) { demo = null; }
    if (!demo) {
      VL_AMBIENT.error = "当前环境不支持本地演示流。";
      window.VoiceLight.setAmbientEnabled(false);
      ambientPostInfo(true);
      return false;
    }
    VL_AMBIENT.demo = demo;
    VL_AMBIENT.mode = "demo-" + kind;
    if (!startAmbientEngine(demo.stream, "demo", demo.ctx)) {
      try { demo.stop(); } catch (e2) {}
      VL_AMBIENT.demo = null; VL_AMBIENT.mode = null; VL_AMBIENT.listening = false;
      VL_AMBIENT.error = "本地演示流没启动成功。";
      window.VoiceLight.setAmbientEnabled(false);
      ambientPostInfo(true);
      return false;
    }
    ambientPostInfo(true);
    return true;
  }
  function voiceLightAmbientStop() {
    stopAmbientInternal(false, false);
    return ambientInfoSnapshot();
  }
  function voiceLightAmbientSyncMaster() {
    if (!window.VoiceLight) return;
    if (!voiceLightEnabled()) {
      if (VL_AMBIENT.mode || VL_AMBIENT.listening) stopAmbientInternal(true, true);
      else ambientPostInfo(true);
    } else if (window.VoiceLight.ambientEnabled() && !VL_AMBIENT.listening && !VL_AMBIENT.mode) {
      voiceLightAmbientSet(true);
    } else {
      ambientPostInfo(true);
    }
  }
  window.__voiceLightAmbientSet = function (on) { return voiceLightAmbientSet(!!on); };
  window.__voiceLightAmbientDemo = function (kind) { return voiceLightAmbientDemo(kind || "beat"); };
  window.__voiceLightAmbientStop = function () { return voiceLightAmbientStop(); };
  window.__voiceLightAmbientDebug = function () {
    return {
      info: ambientInfoSnapshot(), mode: VL_AMBIENT.mode, error: VL_AMBIENT.error,
      listening: VL_AMBIENT.listening, last: VL_AMBIENT.last,
      engine: VL_AMBIENT.engine ? VL_AMBIENT.engine.debug() : null,
      mainState: (function () { try { return JSON.parse(localStorage.getItem(window.VoiceLight.AMBIENT_STATE_KEY_MAIN) || "null"); } catch (e) { return null; } })()
    };
  };
  window.addEventListener("message", function (e) {
    var d = e && e.data;
    if (!d) return;
    if (d.type === "voiceLightAmbientSet") { try { voiceLightAmbientSet(!!d.on); } catch (err) {} }
    else if (d.type === "voiceLightAmbientQuery") { try { ambientPostInfo(true); } catch (err2) {} }
  });
  window.addEventListener("beforeunload", function () { try { stopAmbientInternal(true, true); } catch (e) {} });

  /* 手机浏览器（尤其 iOS Safari）有个规矩：音频必须在用户手势的同一个调用栈里启动，
     异步 fetch 之后再去 play() 会被拒。对策：第一次触摸/点击时先放一个 1 帧的静音，
     把音频通道"解锁"掉，之后异步 play 才放得出来。 */
  var audioUnlocked = false;
  var audioCtxRef = null;
  function unlockAudio() {
    // 已经解锁过也要再 resume 一次：iOS 在页面闲置一段时间后会重新挂起 AudioContext
    if (audioUnlocked) {
      try { if (audioCtxRef && audioCtxRef.state === "suspended") audioCtxRef.resume(); } catch (e) {}
      return;
    }
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      var ctx = new Ctx();
      audioCtxRef = ctx;
      var buf = ctx.createBuffer(1, 1, 22050);
      var src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      src.start(0);
      if (ctx.state === "suspended") ctx.resume();
      audioUnlocked = true;
    } catch (e) { /* 桌面浏览器无所谓 */ }
    // 让 audioEl 自己"出声"一次，之后异步 play 才被放行
    try {
      audioEl.src = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEARKwAAIhYAQACABAAZGF0YQAAAAA=";
      var pr = (window.DeskPetPan ? window.DeskPetPan.play(audioEl) : audioEl.play());
      if (pr && pr.catch) pr.catch(function () {});
    } catch (e) {}
  }
  /* 状态符号调度（C 类素材，2026-11-21）
     - 等回复 → q（在 showTyping 里直接起）
     - 正在放语音 → note
     - 长时间没动静 → sleep
     - 出错 → bang（见 llm_failed 分支）
     每 1 秒看一次状态，只有"该显示的和当前显示的不一样"时才动，避免抖。 */
  var symLastAct = Date.now();
  var SYM_IDLE_MS = 4 * 60 * 1000;
  function symTouch() { symLastAct = Date.now(); }
  document.addEventListener("keydown", symTouch, true);
  document.addEventListener("pointerdown", symTouch, true);
  function symWanted() {
    // "正在放语音"以**音频元素真的在放**为准，不只看 playingSeq 这个变量：
    // 暂停/被打断时 playingSeq 未必来得及清，但 audioEl.paused 一定是对的。
    var playing = (typeof playingSeq !== "undefined" && playingSeq !== null && playingSeq !== undefined)
                  && audioEl && !audioEl.paused && !audioEl.ended;
    if (playing) return "note";
    if (Date.now() - symLastAct > SYM_IDLE_MS) return "sleep";
    return null;
  }
  setInterval(function () {
    if (!window.Sym || !window.Sym.current) return;
    var cur = window.Sym.current();
    if (cur === "q" || cur === "bang") return;      // 这两个各自管自己的收场
    var want = symWanted();
    if (want === cur) return;
    if (want) window.Sym.start(want);
    else if (cur) window.Sym.stop();
  }, 1000);

  document.addEventListener("touchstart", unlockAudio, { once: true, passive: true });
  document.addEventListener("click", unlockAudio, { once: true });

  var voiceStarting = false;
  function toggleVoice() {
    // 上一次 getUserMedia 还没回来时别再开第二路，手机上会弹两次权限、看着像没反应
    if (voiceStarting) return;
    if (mediaRecorder && mediaRecorder.state === "recording") {
      mediaRecorder.stop();
    } else {
      voiceStarting = true;
      startRecording();
    }
  }

  var _recTimer = null, _recSec = 0, recMs = 0, _recStartAt = 0;
  function stopRecTimer() {
    if (_recTimer) { clearInterval(_recTimer); _recTimer = null; }
    _recSec = 0;
  }
  /* 录音时在输入框里走秒："正在听 0:03…"，用户知道它还在录、也大概知道能说多久 */
  function startRecTimer(prefix, holding) {
    stopRecTimer();
    var tail = holding ? "…松手就发" : "…说完再点一次";
    inputEl.placeholder = prefix + " 0:00" + tail;
    _recTimer = setInterval(function () {
      _recSec += 1;
      var m = Math.floor(_recSec / 60), s = _recSec % 60;
      inputEl.placeholder = prefix + " " + m + ":" + (s < 10 ? "0" : "") + s + tail;
    }, 1000);
  }

  function startRecording() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      voiceStarting = false;
      micUnavailableTip();
      return;
    }
    if (typeof MediaRecorder === "undefined") {
      voiceStarting = false;
      micUnavailableTip("这个浏览器不支持录音，换系统浏览器或 Chrome 再试");
      return;
    }
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      voiceStarting = false;
      audioChunks = [];
      mediaRecorder = new MediaRecorder(stream);
      mediaRecorder.ondataavailable = function (e) { if (e.data.size) audioChunks.push(e.data); };
      mediaRecorder.onstop = function () {
        stream.getTracks().forEach(function (t) { t.stop(); });
        recMs = _recStartAt ? Math.max(300, Date.now() - _recStartAt) : 0;
        var blob = new Blob(audioChunks, { type: mediaRecorder.mimeType || "audio/webm" });
        handleRecorded(blob);
      };
      _recStartAt = Date.now();
      mediaRecorder.start();
      voiceBtn.classList.add("recording");
      inputEl.disabled = true;
      setStatus("listening");
      startRecTimer("正在听", false);
    }).catch(function () {
      voiceStarting = false;
      stopRecTimer();
      inputEl.disabled = false;
      inputEl.placeholder = "说点什么…";
      micUnavailableTip("麦克风没打开——检查浏览器有没有允许录音，或用 https 地址重新打开");
    });
  }

  async function handleRecorded(blob) {
    voiceBtn.classList.remove("recording");
    stopRecTimer();
    if (statusDot.dataset.kind === "listening") setStatus("online");
    inputEl.disabled = false;
    inputEl.placeholder = "说点什么…";
    try {
      var wav = await blobToWav(blob);
      var ms = recMs;
      var fd = new FormData();
      fd.append("file", wav, "voice.wav");
      fd.append("duration_ms", String(ms || 0));
      // 一次上传同时办两件事：音频落盘（历史还能听）+ 转文字（喂给模型）
      var res = await fetch("/api/voice/clip", {
        method: "POST",
        headers: state.accessToken ? { "X-Access-Token": state.accessToken } : undefined,
        body: fd
      });
      var data = await res.json();
      if (!data.clip) {
        alert(data.error || "语音没录上，再试一次");
        return;
      }
      if (!data.ok || !data.text) {
        alert(data.error || "没听清，再说一遍？");
        return;
      }
      sendVoice(data.text, data.clip, data.ms || ms || 0, data.speaker, data.speaker_score);
    } catch (e) {
      alert("语音识别失败：" + e.message);
    }
  }

  /* 发一条语音消息：气泡里是这段录音，文字只是转写底稿（模型看文字，人听录音） */
  function sendVoice(text, clip, ms, speaker, speakerScore) {
    if (!state.sessionId) return;
    cancelReplyQueue();
    window.__lastSent = text;
    var clientMsgId = "m-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
    var msg = {
      session_id: state.sessionId,
      content: text,
      client_msg_id: clientMsgId,
      client_id: state.clientId,
      client_ts: Date.now(),
      input_mode: "voice",
      content_type: "voice",
      audio: clip,
      audio_ms: ms || 0,
      speaker: speaker || "",
      speaker_score: speakerScore || 0,
    };
    renderTempVoice(text, clip, ms, clientMsgId, speaker);
    if (pref("chat.typing_indicator", true)) showTyping();
    setStatus("thinking");
    var _rm = document.getElementById("robotMode");
    if (window.robotSetMood && _rm && !_rm.hidden) window.robotSetMood("think", 6000);
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({
          type: "user_message", session_id: msg.session_id, client_id: msg.client_id,
          client_msg_id: msg.client_msg_id, client_ts: msg.client_ts, content: msg.content,
          content_type: "voice", input_mode: "voice", audio: msg.audio, audio_ms: msg.audio_ms,
          speaker: msg.speaker || "",
        }));
      } catch (e) {
        markFailed(clientMsgId);
        enqueue(msg);
      }
    } else {
      sendViaHttp(msg);
    }
  }

  function renderTempVoice(text, clip, ms, tempId, speaker) {
    var wrap = document.createElement("div");
    wrap.className = "msg user";
    wrap.setAttribute("data-temp", tempId);
    var av = document.createElement("div");
    av.className = "avatar";
    paintAvatar(av);
    var bd = document.createElement("div");
    bd.className = "msg-body";
    var bubble = document.createElement("div");
    bubble.className = "bubble bubble-voice";
    var vb = voiceBubble(clip, text, ms, true, "me");
    bubble.appendChild(vb);
    var box = null;
    if (text) {
      box = voiceText(text);
      vb._textEl = box;
    }
    var st = document.createElement("div");
    st.className = "msg-state";
    st.textContent = "发送中…";
    bd.appendChild(bubble);
    if (box) bd.appendChild(box);
    if (speaker) {
      var spk = document.createElement("div");
      spk.className = "speaker-tag " + (speaker === "other" ? "other" : "self");
      spk.textContent = speaker === "other" ? "听着不像你" : (speaker === "enroll" ? "音色已记下" : "声音：你");
      bd.appendChild(spk);
    }
    bd.appendChild(st);
    wrap.appendChild(bd);
    wrap.appendChild(av);
    messagesEl.appendChild(wrap);
    updateEmptyState();
    scrollBottom();
    return wrap;
  }

  /* 语音气泡（2026-12-01 照微信重做）：一条短气泡，左边小喇叭、右边时长（4''），
     宽度跟时长走。整条气泡就是播放键——点一下放，再点停在原处，播完了点一下从头放。
     文字默认藏着，按住气泡才弹「转文字」，点了才在下面单独冒一个文字泡。 */
  var clipAudio = new Audio();
  var _voicePlaying = null;          // 同一时刻只放一条语音
  var VOICE_ICON = '<svg class="vm-ico" viewBox="0 0 18 18" width="15" height="15" aria-hidden="true">' +
    '<circle cx="3.6" cy="9" r="1.9" fill="currentColor"/>' +
    '<path class="vm-arc vm-arc-1" d="M7.2 5.9a4.2 4.2 0 0 1 0 6.2" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>' +
    '<path class="vm-arc vm-arc-2" d="M10 3.4a7.4 7.4 0 0 1 0 11.2" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>' +
    '</svg>';

  /* 微信那套：1 秒很短、60 秒顶到上限，宽度跟时长走，一眼能看出这条多长 */
  function voiceWidth(sec) {
    var s = Math.max(1, Math.min(60, sec || 1));
    return Math.round(86 + s * 4 + Math.max(0, s - 30) * 1.6);
  }

  function fmtSec(sec) {
    return Math.max(1, Math.round(sec || 0)) + "''";
  }

  /* 长按菜单：只有「转文字 / 收起文字」一项，跟微信一样按住才出来 */
  var vMenuEl = null;
  function closeVoiceMenu() {
    if (vMenuEl && vMenuEl.parentNode) vMenuEl.parentNode.removeChild(vMenuEl);
    vMenuEl = null;
  }
  document.addEventListener("pointerdown", function (e) {
    if (vMenuEl && !vMenuEl.contains(e.target)) closeVoiceMenu();
  }, true);
  function openVoiceMenu(anchor) {
    var txt = anchor._textEl;
    if (!txt) return;
    closeVoiceMenu();
    var m = document.createElement("div");
    m.className = "voice-menu";
    var item = document.createElement("button");
    item.type = "button";
    item.className = "vm-item";
    item.textContent = txt.hidden ? "转文字" : "收起文字";
    item.addEventListener("click", function (e) {
      e.stopPropagation();
      e.preventDefault();
      txt.hidden = !txt.hidden;
      closeVoiceMenu();
    });
    m.appendChild(item);
    document.body.appendChild(m);
    var r = anchor.getBoundingClientRect();
    var w = m.offsetWidth, h = m.offsetHeight;
    var left = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), window.innerWidth - w - 8);
    var top = r.top - h - 8;
    if (top < 8) top = r.bottom + 8;
    m.style.left = Math.round(left) + "px";
    m.style.top = Math.round(top) + "px";
    vMenuEl = m;
  }

  /* 转写文字泡：默认 hidden，等长按菜单里点了「转文字」才露出来 */
  function voiceText(text) {
    var t = document.createElement("div");
    t.className = "voice-text";
    t.hidden = true;
    t.textContent = text || "";
    return t;
  }

  function voiceBubble(clip, text, ms, temp, side) {
    var b = document.createElement("div");
    b.className = "voice-msg" + (side === "asst" ? " asst" : "");
    if (temp) b.classList.add("sending");
    var sec = Math.max(1, Math.round((ms || 0) / 1000));
    var known = (ms || 0) > 0;
    b.style.width = voiceWidth(sec) + "px";
    var ico = document.createElement("span");
    ico.className = "vm-ico-wrap";
    ico.innerHTML = VOICE_ICON;
    var dur = document.createElement("span");
    dur.className = "vp-dur";
    dur.textContent = known ? fmtSec(sec) : "''";
    b.appendChild(ico);
    b.appendChild(dur);

    var url = "/api/voice/clip/" + encodeURIComponent(clip);
    var audio = null, ended = false, pressTimer = 0, pressing = false;

    function total() {
      if (audio && audio.duration && isFinite(audio.duration)) return Math.max(1, Math.round(audio.duration));
      return sec;
    }
    function showLeft() {
      if (!audio || ended) { dur.textContent = fmtSec(total()); return; }
      var left = Math.ceil((audio.duration || 0) - audio.currentTime);
      dur.textContent = (left > 0 ? left : 0) + "''";
    }
    function ensureAudio() {
      if (audio) return audio;
      audio = new Audio(url);
      audio.preload = "auto";
      audio.addEventListener("loadedmetadata", function () {
        if (!audio.duration || !isFinite(audio.duration)) return;
        sec = Math.max(1, Math.round(audio.duration));
        b.style.width = voiceWidth(sec) + "px";
        if (!b.classList.contains("playing")) dur.textContent = fmtSec(sec);
      });
      audio.addEventListener("timeupdate", function () {
        if (b.classList.contains("playing")) showLeft();
      });
      audio.addEventListener("ended", function () {
        ended = true;
        b.classList.remove("playing");
        if (_voicePlaying === b) _voicePlaying = null;
        dur.textContent = fmtSec(total());
      });
      return audio;
    }
    b._ensureAudio = ensureAudio;

    b.addEventListener("pointerdown", function () {
      pressing = true;
      clearTimeout(pressTimer);
      pressTimer = setTimeout(function () {
        if (!pressing) return;
        pressing = false;
        b.dataset.longpress = "1";
        openVoiceMenu(b);
      }, 520);
    });
    ["pointerup", "pointerleave", "pointercancel"].forEach(function (ev) {
      b.addEventListener(ev, function () {
        pressing = false;
        clearTimeout(pressTimer);
      });
    });
    b.addEventListener("contextmenu", function (e) { e.preventDefault(); });
    b.addEventListener("click", function () {
      if (b.dataset.longpress === "1") { b.dataset.longpress = ""; return; }
      var a = ensureAudio();
      // 正在放：停在原处（再点接着放，不从头来）
      if (b.classList.contains("playing")) {
        try { a.pause(); } catch (e) {}
        b.classList.remove("playing");
        if (_voicePlaying === b) _voicePlaying = null;
        showLeft();
        return;
      }
      // 放完了再点：从头放
      if (ended) {
        try { a.currentTime = 0; } catch (e) {}
        ended = false;
      }
      try { audioEl.pause(); } catch (e) {}
      if (_voicePlaying && _voicePlaying !== b) _voicePlaying.classList.remove("playing");
      try { clipAudio.pause(); clipAudio = a; } catch (e) {}
      b.classList.add("playing");
      _voicePlaying = b;
      var pr = a.play();
      if (pr && pr.catch) pr.catch(function () {
        b.classList.remove("playing");
        if (_voicePlaying === b) _voicePlaying = null;
        showLeft();
      });
    });
    // 时长不知道的（它自己回的语音），先把元数据取回来，宽度和秒数才对
    if (!known) ensureAudio();
    return b;
  }

  function fmtMs(ms) {
    var s = Math.max(0, Math.round((ms || 0) / 1000));
    var m = Math.floor(s / 60);
    return m + ":" + (s % 60 < 10 ? "0" : "") + (s % 60);
  }

  /* 朗读前清洗：真人不会把 https://... 一字一句念出来。
     去掉裸链接、markdown 链接语法、裸露的域名，只念能听懂的话。 */
  function cleanForSpeech(text) {
    if (!text) return "";
    var t = String(text);
    t = t.replace(/\[([^\]]+)\]\(([^)]+)\)/g, "$1");   // [文字](链接) → 只留文字
    t = t.replace(/https?:\/\/\S+/gi, "");              // 裸链接整体去掉
    t = t.replace(/www\.[^\s，。；、]+/gi, "");           // www.xxx.com
    // 括号里是动作描写（如「（手上翻着书）」「(笑了笑)」），是给眼睛看的，不是念出来的。
    // 不去掉的话 TTS 会把动作也读一遍——用户明确要求：显示可以，别读。
    t = t.replace(/[（(][^）)]{1,24}[）)]/g, "");
    t = t.replace(/\s{2,}/g, " ");
    // emoji 不能念，先摘掉（"😂"念成"笑cry表情"就毁了）
    t = t.replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{FE0F}\u{200D}]/gu, "");
    // 只有符号没有字（"？""……""🙂"）→ 语音没得念，交给上层决定不播
    if (!/[\u4e00-\u9fa5a-zA-Z0-9]/.test(t)) return "";
    t = t.replace(/\s{2,}/g, " ");
    t = t.replace(/^[\s，。、；：!！?？]+/, "");
    t = t.replace(/[\s，、；：]+$/, "");
    return t.trim();
  }

  /* 浏览器自带语音：没填语音 Key（或选“系统语音”）时的兜底。
     2026-12-12 空壳验收发现：UI 一直有“系统语音，不用填 Key”这个选项，
     但前端从来没有调用 speechSynthesis，等于挂了个假开关；空壳用户还会
     在迷你窗看到一条“豆包语音合成失败”。这里把兜底补上。 */
  var systemSpeaking = false;
  function speakBySystem(text, onend, emotion) {
    var finished = false;
    var emo = String(emotion || lastReplyEmotion || "calm");
    systemSpeaking = true;
    shellPostTalk(true, emo);
    voiceLightStart(text, emo, "cadence");
    function finish() {
      if (finished) return;
      finished = true;
      systemSpeaking = false;
      voiceLightStop();
      shellPostTalk(false, emo);
      if (onend) { try { onend(); } catch (e) {} }
    }
    try {
      if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
        finish();
        return;
      }
      window.speechSynthesis.cancel();
      var u = new SpeechSynthesisUtterance(String(text || ""));
      u.lang = "zh-CN";
      var rate = parseFloat(pref("voice.speed", 1));
      u.rate = isFinite(rate) && rate > 0 ? Math.min(2, Math.max(0.5, rate)) : 1;
      u.onend = finish;
      u.onerror = finish;
      window.speechSynthesis.speak(u);
      // 有些 WebView 的 onend 不可靠，留个按字数的保险丝，别把队列卡死
      setTimeout(finish, Math.max(8000, String(text || "").length * 360));
    } catch (e) {
      finish();
    }
  }

  function stopSystemSpeech() {
    var was = systemSpeaking;
    systemSpeaking = false;
    try { if (window.speechSynthesis) window.speechSynthesis.cancel(); } catch (e) {}
    if (was) voiceLightStop();
  }

  // 只取音频不播，供"字音同步"预加载用
  function fetchAudioUrl(text, source, emotion, saveFor) {
    var speakText = cleanForSpeech(text);
    // 不再自动加"我刚查了一下"——用户明确说过，不用每句都报来源

    if (!speakText) speakText = "链接我放下面了，你点一下就能看。";
    return api("/api/voice/tts", {
      method: "POST",
      headers: reqHeaders(),
      body: JSON.stringify({
        text: speakText, emotion: emotion || "calm",
        session_id: (saveFor && saveFor.session_id) || "",
        seq: (saveFor && saveFor.seq) || 0
      })
    }).then(function (data) {
      if (!data.ok) {
        var err = new Error(data.error || "语音合成失败");
        err.system = !!data.system;
        throw err;
      }
      return URL.createObjectURL(base64ToBlob(data.audio, "audio/mp3"));
    });
  }

  /* 合成结果缓存：同一段话再点播放，不再花钱重合成，也不会从头重念。
     键带上 emotion、文本长度，还有「当前是哪家的哪个音色」——少了音色这一项，
     换完音色回头点老消息，放出来的还是旧声音（2026-12-01 用户报的正是这个）。 */
  var ttsCache = new Map();
  var ttsPausedSeq = null;
  var ttsPausedAt = 0;
  var ttsVoiceSig = "";          // "provider|speaker"，变了就作废缓存

  function ttsKey(seq, speakText, emotion) {
    return (ttsVoiceSig || "-") + "|" + seq + "|" + (emotion || "calm") + "|"
      + speakText.length + "|" + speakText.slice(0, 16);
  }

  // 换音色／换厂家：旧音频全作废，正在放的那条立刻停，下次点播放就是新声音
  function clearTtsCache() {
    try {
      ttsCache.forEach(function (u) { try { URL.revokeObjectURL(u); } catch (e) {} });
    } catch (e) {}
    ttsCache.clear();
    try { audioEl.pause(); audioEl.removeAttribute("src"); } catch (e) {}
    playingSeq = null; ttsPausedSeq = null;
    try { updatePlayBtns(); } catch (e) {}
  }

  // 从后端问一次当前音色签名；变了就清缓存（设置里换的、别处改的都算）
  function syncVoiceSig() {
    return fetch("/api/voice/status", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var act = String((d && d.active) || "");
        var pv = ((d && d.providers) || []).filter(function (x) { return String(x.id) === act; })[0] || {};
        var sig = act + "|" + String(pv.speaker || "");
        if (ttsVoiceSig && sig !== ttsVoiceSig) clearTtsCache();
        ttsVoiceSig = sig;
        return sig;
      })
      .catch(function () { return ttsVoiceSig; });
  }
  syncVoiceSig();

  function cachePut(k, url) {
    ttsCache.set(k, url);
    if (ttsCache.size > 12) {                  // 只留最近 12 条，防止一直占内存
      var first = ttsCache.keys().next().value;
      try { URL.revokeObjectURL(ttsCache.get(first)); } catch (e) {}
      ttsCache.delete(first);
    }
  }

  /* 播放失败统一收口（2026-11-21）。
     之前两处写成 .catch(function(){}) 把错误吞了，但 playingSeq 已经置上，
     按钮就永远停在"停止"、声音一响没有——表现出来就是"播放起不来"。
     浏览器拦自动播放（NotAllowedError）优先给一句人话，同一会话只说一次。 */
  var blockedHintShown = false;
  function onPlayBlocked(seq, err, silent) {
    playingSeq = null;
    ttsPausedSeq = null;
    updatePlayBtns();
    var name = (err && err.name) ? err.name : "UnknownError";
    if (name === "NotAllowedError") {
      if (!blockedHintShown) {
        blockedHintShown = true;
        showPlayError(seq, "浏览器拦了自动播放：点一下页面任意处，再点「播放」");
      }
      return;
    }
    if (!silent) showPlayError(seq, "播放失败：" + name);
  }

  function playTTS(seq, text, silent, source, emotion, clip) {
    var speakText0 = cleanForSpeech(text);
    var ck = ttsKey(seq, speakText0, emotion);
    var clipSrc = clip ? ("/api/voice/clip/" + encodeURIComponent(String(clip))) : "";
    var sameSrc = false;
    try {
      sameSrc = clipSrc ? (audioEl.src.indexOf(clipSrc) >= 0) : (ttsCache.get(ck) === audioEl.src);
    } catch (e) { sameSrc = false; }
    // 同一段话停过一半 → 接着念，不重新合成
    if (ttsPausedSeq === String(seq) && audioEl.src && audioEl.currentTime > 0.2 && sameSrc) {
      voicePlayBegin();
      voiceLightArm(speakText0, emotion || lastReplyEmotion);
      var prResume = (window.DeskPetPan ? window.DeskPetPan.play(audioEl) : audioEl.play());
      if (prResume && prResume.then) prResume.then(function () {
        ttsPausedSeq = null;
        playingSeq = seq;
        updatePlayBtns();
      }).catch(function (err) { voicePlayEnd(); onPlayBlocked(seq, err, silent); });
      return;
    }
    audioEl.pause();
    if (systemSpeaking) { try { stopSystemSpeech(); } catch (e) {} }
    var speakText = speakText0;
    // 不再自动补"我刚查了一下"——每句都报来源，听着像客服
    if (!speakText) {           // 整条只有符号／emoji：没得念，直接不播
      if (!silent) { playingSeq = null; updatePlayBtns(); }
      return;
    }
    function attachEnded() {
      audioEl.onended = function () { voicePlayEnd(); playingSeq = null; ttsPausedSeq = null; updatePlayBtns(); };
      audioEl.onerror = function () { voicePlayEnd(); playingSeq = null; ttsPausedSeq = null; updatePlayBtns(); };
    }
    if (clipSrc) {
      // 文字回复已缓存过 mp3：直接放存下来的那段，不重新合成、也不改气泡类型
      voicePlayBegin();
      audioEl.src = clipSrc;
      audioEl.currentTime = 0;
      attachEnded();
      voiceLightArm(speakText, emotion || lastReplyEmotion);
      var pl = (window.DeskPetPan ? window.DeskPetPan.play(audioEl) : audioEl.play());
      if (pl && pl.catch) pl.catch(function (err) { voicePlayEnd(); onPlayBlocked(seq, err, silent); });
      playingSeq = seq;
      ttsPausedSeq = null;
      updatePlayBtns();
      return;
    }
    var cached = ttsCache.get(ck);
    if (cached) {
      voicePlayBegin();
      audioEl.src = cached;
      audioEl.currentTime = 0;
      attachEnded();
      voiceLightArm(speakText, emotion || lastReplyEmotion);
      var pc = (window.DeskPetPan ? window.DeskPetPan.play(audioEl) : audioEl.play());
      if (pc && pc.catch) pc.catch(function (err) { voicePlayEnd(); onPlayBlocked(seq, err, silent); });
      playingSeq = seq;
      updatePlayBtns();
      return;
    }
    api("/api/voice/tts", { method: "POST", headers: reqHeaders(), body: JSON.stringify({
        text: speakText, emotion: emotion || "calm",
        session_id: state.sessionId || "", seq: seq || 0 }) })
      .then(function (data) {
        if (!data.ok) {
          if (data.system) {
            voicePlayBegin();
            playingSeq = seq;
            updatePlayBtns();
            speakBySystem(speakText, function () {
              voicePlayEnd();
              playingSeq = null;
              ttsPausedSeq = null;
              updatePlayBtns();
            }, emotion);
            return;
          }
          if (!silent) alert(data.error);
          return;
        }
        var url = URL.createObjectURL(base64ToBlob(data.audio, "audio/mp3"));
        cachePut(ck, url);
        voicePlayBegin();
        audioEl.src = url;
        attachEnded();
        voiceLightArm(speakText, emotion || lastReplyEmotion);
        var p = (window.DeskPetPan ? window.DeskPetPan.play(audioEl) : audioEl.play());
        if (p && p.catch) p.catch(function (err) { voicePlayEnd(); onPlayBlocked(seq, err, silent); });
        playingSeq = seq;
        ttsPausedSeq = null;
        updatePlayBtns();
      })
      .catch(function (err) {
        showPlayError(seq, "语音接口没响应：" + (err && err.message ? err.message : "网络问题"));
      });
  }

  // 在对应消息下面亮一行红字，别用弹窗（手机上容易被当成广告误关）
  function showPlayError(seq, msg) {
    // 分段消息的 data-seq 是 "序号-段号"（如 3-0），只按序号查会查不到，
    // 于是提示被吞进 console、界面上什么都没有（2026-11-21 修）
    var wrap = document.querySelector('[data-seq="' + seq + '"], [data-seq^="' + seq + '-"]');
    if (!wrap) { console.warn("[tts]", msg); return; }
    var el = wrap.querySelector(".play-error");
    if (!el) {
      el = document.createElement("div");
      el.className = "play-error";
      var body = wrap.querySelector(".msg-body") || wrap;
      body.appendChild(el);
    }
    el.textContent = msg;
    console.warn("[tts]", msg);
    setTimeout(function () { if (el && el.parentNode) el.textContent = ""; }, 8000);
  }

  function toggleTTS(seq, text, source, emotion, clip) {
    unlockAudio();
    // 手动点播放：这个窗口接管喇叭（会通知另一个聊天窗停声，避免叠音）
    if (window.VoiceBus && typeof window.VoiceBus.claim === "function") {
      try { window.VoiceBus.claim("main"); } catch (e) {}
    }
    if (systemSpeaking && playingSeq === seq) {
      stopSystemSpeech();
      voicePlayEnd();
      playingSeq = null;
      updatePlayBtns();
      return;
    }
    if (playingSeq === seq && !audioEl.paused) {
      audioEl.pause();                 // 暂停而不是清零：再点一次是"接着念"
      voicePlayEnd();
      ttsPausedSeq = String(seq);
      ttsPausedAt = audioEl.currentTime;
      playingSeq = null;
      updatePlayBtns();
      return;
    }
    playTTS(seq, text, false, source, emotion, clip || "");
  }

  /* ---------- 顶端喇叭：一键开/关自动播放 ---------- */
  /* ---------- 偏好设置：schema 由后端给，前端只负责画 ---------- */
  // 2026-12-01：设置是异步来的，以前 prefs 从 {} 起步 → 首帧一律按"男生/形象一"画，
  // 等接口回来再重画。选了女生的用户就会先看到一个男头像蹦出来，一两秒后才换回去。
  // 现在把上次的设置存在 localStorage，首帧直接用它；接口回来再校正一次。
  // 2026-12-03 公众版：secret 字段不落浏览器缓存；旧缓存里的旧 Key 也要清掉。
  var SECRET_KEYS = {
    "voice.api_key": 1,
    "channel.qq_secret": 1,
    "channel.feishu_secret": 1
  };
  function isSecretKey(key) {
    if (SECRET_KEYS[key]) return true;
    var groups = (prefsSchema && prefsSchema.groups) || [];
    for (var i = 0; i < groups.length; i++) {
      var items = groups[i].items || [];
      for (var j = 0; j < items.length; j++) {
        if (items[j].key === key) return !!items[j].secret;
      }
    }
    return false;
  }
  function stripSecretKeys(obj) {
    var out = {};
    if (!obj || typeof obj !== "object") return out;
    Object.keys(obj).forEach(function (k) {
      if (!isSecretKey(k)) out[k] = obj[k];
    });
    return out;
  }
  function readPrefsCache() {
    try {
      var raw = localStorage.getItem(LS.prefs);
      if (!raw) return null;
      var d = JSON.parse(raw);
      return (d && typeof d === "object") ? stripSecretKeys(d) : null;
    } catch (e) { return null; }
  }
  var prefsCache = readPrefsCache();
  var prefs = prefsCache || {};
  var prefsReady = !!prefsCache;      // 没缓存就说明首帧还不可信，画头像要等一下
  function savePrefsCache(v) {
    try { localStorage.setItem(LS.prefs, JSON.stringify(stripSecretKeys(v || {}))); } catch (e) {}
  }
  // 默认头像用 PNG 文件（2026-11-19）：SVG data URI 在部分内核里 img 加载失败，
  // 只剩 alt 文字，看起来就像"头像是个汉字"——这是反复改不掉的真因。
  var AVATAR_USER = "/icons/avatar-user.png";
  var AVATAR_BOT = "/icons/avatar-bot.png";      // 男生（默认）
  var AVATAR_BOT_F = "/icons/avatar-bot-f.png";  // 女生（素材未到前 404，会自动回退）

  /* 形象（性别）只在第一次选，之后跟着设置走；用户自己传了头像时不覆盖 */
  // 情绪 → 表情文件名后缀；只认确实画过的几种，别的一律回主图
  var FACE_SUFFIX = { happy: "happy", low: "low", calm: "calm", tired: "tired", think: "think", surprised: "surprised" };
  // 旧接口/旧消息没有存 bracket 时，用情绪兜底；只显示在气泡上方，不写进正文。
  var AUTO_BRACKET = {
    happy: "（开心）", calm: "（平静）", low: "（有点低落）",
    anxious: "（有点担心）", angry: "（有点生气）",
    tired: "（有点累）", think: "（想了想）", surprised: "（有点惊讶）"
  };
  function autoBracketFor(m) {
    if (!m || m.role === "user") return "";
    if (m.bracket) return m.bracket;
    if (m.role === "proactive") return "（想起你了）";
    return AUTO_BRACKET[String(m.emotion || "")] || "（平静）";
  }
  function faceOn() { return !(prefs && prefs["chat.avatar_face"] === false); }
  var faceExpr = "calm";
  var faceIntensity = 0;   // 2026-11-27：当前情绪强度 0~1，机器人表情分级用
  function lookOf() { return (prefs && prefs["pet.look"]) || "1"; }
  // 形象文件命名：形象一就是老图（不带号），其余加 -2 / -3
  //   男 avatar-bot.png  / avatar-bot-2.png  / avatar-bot-3.png
  //   女 avatar-bot-f.png / avatar-bot-f-2.png / avatar-bot-f-3.png
  // 2026-11-23：形象二/三的四套表情差分已补齐，文件名形如 avatar-bot-2-calm.png
  function botPathFor(gender, look, expr) {
    var fem = gender === "female";
    var stem = fem ? "/icons/avatar-bot-f" : "/icons/avatar-bot";
    if (look && look !== "1") stem += "-" + look;
    if (expr && faceOn() && FACE_SUFFIX[expr]) stem += "-" + FACE_SUFFIX[expr];
    return stem + ".png";
  }
  function botAvatarPath(expr) {
    var g = (prefs && prefs["pet.gender"]) || "male";
    var lk = lookOf();
    // calm 在 36px 下和主图分不开（制作方 2026-11-22 的结论，我也在 36px 判定图上确认过）：
    // 与其挂一张"看不出差别"的图，不如就用主图——少一张图要维护，也不会让人以为换脸坏了。
    if (!expr || !faceOn() || !FACE_SUFFIX[expr] || expr === "calm") return botPathFor(g, lk, "");
    return botPathFor(g, lk, expr);
  }
  // 选完性别立刻生效：先改内存里的 prefs 再重画（否则要等下次启动才换）
  window.applyGenderLocal = function (v) {
    try {
      if (!prefs) prefs = {};
      prefs["pet.gender"] = v;
      prefs["app.gender_chosen"] = true;
      prefsReady = true;
      savePrefsCache(prefs);
      if (window.refreshBotAvatar) window.refreshBotAvatar();
      if (window.repaintBotAvatars) window.repaintBotAvatars();
      if (window.updateEmptyState) window.updateEmptyState();
      // K669：性别定背景（女→女背景 / 男→男背景），并同步全站
      if (window.PET && window.PET.refresh) window.PET.refresh(true);
      if (window.DeskPetBackgroundRuntime) window.DeskPetBackgroundRuntime.refresh();
      if (window.PET && window.PET.notifyChanged) window.PET.notifyChanged();
    } catch (e) { /* 画不动不影响设置落库 */ }
  };

  window.botAvatarPath = botAvatarPath;

  /* ===== 机器人形态：全屏黑底 + 眼睛动画（手机端）=====
     眼睛形状由情绪驱动；眼睛下面那行小字显示括号动作（不朗读）。 */
  var robotMode = document.getElementById("robotMode");
  var robotBracket = document.getElementById("robotBracket");
  var robotBracketTimer = null;
  // ===== 纯眼睛动画引擎 v2（2026-11-28 重写）=====
  // 三层结构：生命层（眨眼 / 跳视 / 呼吸，永远在跑）+ 行为层（听 / 想 / 说 / 待机小动作，随时插进来）
  //           + 情绪层（表情，用弹簧慢慢沉进去）。
  // 眼睛 = 可变形路径（上下眼皮各一条曲线），表情只是一组目标参数。每个可动部分都是阻尼弹簧，
  // 不是定时器——中途换目标速度连续，不跳变。换表情走「闭眼换脸」：先眨眼，闭到底那一帧换脸。
  // 造型仍然只有：眉毛 + 眼白 + 瞳孔 + 高光。
  var MOODS = {
    //            半宽  上睑  下睑   峰偏  角差  抬升  瞳孔   瞳显 单眼   眉抬  眉角  眉弓  不对  间距  眨/分 瞳位x 瞳位y 跳视
    calm:      { hw:34, th:42, bh:42,  ax:0.18, tl:0,  lift:0,  ps:1.00, po:1, wk:0,    bl:0,  bt:0,  bq:6,  ba:0, gap:0,  br:12, px:0,  py:0,  sj:1    },
    happy:     { hw:35, th:38, bh:13,  ax:0.20, tl:-1, lift:-5, ps:0.85, po:1, wk:0,    bl:4,  bt:-1, bq:8,  ba:0, gap:0,  br:9,  px:0,  py:-9,  sj:0.8  },
    laugh:     { hw:40, th:30, bh:3,   ax:0.25, tl:-3, lift:-6, ps:0.42, po:1, wk:0,  bl:7,  bt:-1, bq:9,  ba:0, gap:1,  br:7,  px:0,  py:-5,  sj:0    },
    low:       { hw:34, th:29, bh:46,  ax:0.50, tl:-5, lift:3,  ps:0.95, po:1, wk:0,    bl:-2, bt:-6, bq:4,  ba:0, gap:0,  br:8,  px:-2, py:5,   sj:0.5  },
    sleepy:    { hw:34, th:15, bh:40,  ax:0.22, tl:1,  lift:1,  ps:0.90, po:1, wk:0,    bl:-3, bt:1,  bq:4,  ba:0, gap:0,  br:6,  px:1,  py:3,   sj:0.4, slow:2 },
    surprised: { hw:37, th:49, bh:49,  ax:0.15, tl:0,  lift:-3, ps:0.68, po:1, wk:0,    bl:10, bt:0,  bq:10, ba:0, gap:3,  br:14, px:0,  py:-2,  sj:0.3  },
    think:     { hw:33, th:35, bh:40,  ax:0.35, tl:1,  lift:0,  ps:0.90, po:1, wk:0,    bl:0,  bt:0,  bq:6,  ba:5, gap:0,  br:10, px:-8, py:-8,  sj:0    },
    wink:      { hw:34, th:37, bh:12,  ax:0.20, tl:-1, lift:-5, ps:0.85, po:1, wk:1,    bl:3,  bt:-1, bq:8,  ba:0, gap:0,  br:12, px:2,  py:-9,  sj:0.8  },
    smirk:     { hw:34, th:31, bh:38,  ax:0.40, tl:2,  lift:-1, ps:0.95, po:1, wk:0.45, bl:1,  bt:2,  bq:6,  ba:5, gap:0,  br:10, px:5,  py:0,   sj:0.6  },
    sly:       { hw:33, th:29, bh:38,  ax:0.45, tl:2,  lift:1,  ps:0.90, po:1, wk:0,    bl:-1, bt:2,  bq:4,  ba:2, gap:0,  br:12, px:7,  py:1,   sj:0.5  },
    daze:      { hw:34, th:44, bh:40,  ax:0.10, tl:0,  lift:0,  ps:0.60, po:1, wk:0,    bl:0,  bt:0,  bq:6,  ba:0, gap:0,  br:7,  px:0,  py:1,   sj:0.35, slow:1.5 },
    anxious:   { hw:34, th:40, bh:35,  ax:0.15, tl:-2, lift:-1, ps:1.05, po:1, wk:0,    bl:5,  bt:-4, bq:7,  ba:1, gap:0,  br:24, px:0,  py:-1,  sj:1.8  },
    angry:     { hw:33, th:25, bh:44,  ax:0.55, tl:7,  lift:2,  ps:1.02, po:1, wk:0,    bl:-5, bt:8,  bq:2,  ba:0, gap:-2, br:9,  px:0,  py:0,   sj:0.4  },
    sleep:     { hw:33, th:1.6, bh:1.6, ax:0.2, tl:0, lift:2,  ps:0.8,  po:0, wk:0,    bl:-5, bt:0,  bq:3,  ba:0, gap:0,  br:0,  px:0,  py:0,   sj:0    },
  };
  var FACE_KEYS = ["hw", "th", "bh", "ax", "tl", "lift", "ps", "po", "wk", "gap"];
  var BROW_KEYS = ["bl", "bt", "bq", "ba"];
  var HEAD_KEYS = ["hx", "hy", "rot", "sx", "sy"];

  // 弹簧：半隐式欧拉。v += (-2ζω·v - ω²(x-target))·dt；x += v·dt。刚度 ω²=k，阻尼比 ζ。
  function mkSpring(keys, k, z, init) {
    var s = { k: k, z: z, keys: keys, x: {}, v: {}, t: {} };
    keys.forEach(function (kk) { s.x[kk] = init[kk]; s.v[kk] = 0; s.t[kk] = init[kk]; });
    return s;
  }
  function stepSpring(s, dt) {
    var w = Math.sqrt(s.k), c = 2 * s.z * w;
    for (var i = 0; i < s.keys.length; i++) {
      var kk = s.keys[i];
      s.v[kk] += (s.k * (s.t[kk] - s.x[kk]) - c * s.v[kk]) * dt;
      s.x[kk] += s.v[kk] * dt;
    }
  }
  // 脸（眼形）带一点回弹；眉毛更硬一点 → 比眼睛先动（预备动作）；视线最快，几乎不过冲；
  // 「头」最松，用来做点头 / 歪头 / 挤压拉伸的回弹。
  var S_FACE = mkSpring(FACE_KEYS, 190, 0.62, MOODS.calm);
  var S_BROW = mkSpring(BROW_KEYS, 320, 0.70, MOODS.calm);
  var S_GAZE = mkSpring(["gx", "gy"], 420, 0.80, { gx: 0, gy: 0 });
  var S_HEAD = mkSpring(HEAD_KEYS, 140, 0.38, { hx: 0, hy: 0, rot: 0, sx: 1, sy: 1 });

  var base = "calm", baseI = 0;            // 情绪层：后端下发的情绪 + 强度
  var react = null, reactUntil = 0;        // 行为层：临时反应（被戳 / 被摸 / 唤醒）
  var drift = null;                        // 行为层：待机久了的困 / 睡
  var activity = "idle";                   // idle / listening / thinking / talking
  var curName = "calm", curI = 0, curBr = 12, curSlow = 1, curSj = 1, curPx = 0, curPy = 0;
  var pending = null;                      // 等眨眼闭到底再换的脸

  var blink = { phase: "wait", b: 0, t: 0, next: 1.6, again: false };
  var sacc = { x: 0, y: 0, next: 0.6 };
  var talk = { on: false, next: 0, n: 0, pulse: 0 };
  var idle = { since: performance.now(), next: performance.now() + 9000, bag: [], yawned: false };
  var clip = null;
  var ov = { gx: 0, gy: 0, bl: 0, ba: 0, th: 0, bh: 0 };     // 行为层叠加量
  var gazePointer = null, pointerHold = 0;
  var tilt = { x: 0, y: 0, g0: null, b0: 0 };
  var chuckleAt = 0;
  var eyeRaf = 0, eyeLastTs = 0, eyeClock = 0;
  var eyeEls = null;

  function eyeCacheEls() {
    if (eyeEls) return eyeEls;
    var l = document.getElementById("eyeL"), r = document.getElementById("eyeR");
    if (!l || !r) return null;
    eyeEls = {
      head: document.getElementById("robotHead"),
      gL: l, gR: r,
      ballL: document.getElementById("ballL"), ballR: document.getElementById("ballR"),
      clipL: document.getElementById("eyeClipPathL"), clipR: document.getElementById("eyeClipPathR"),
      pupilL: document.getElementById("pupilL"), pupilR: document.getElementById("pupilR"),
      glintL: document.getElementById("glintL"), glintR: document.getElementById("glintR"),
      glint2L: document.getElementById("glint2L"), glint2R: document.getElementById("glint2R"),
      browL: document.getElementById("browL"), browR: document.getElementById("browR"),
    };
    return eyeEls;
  }
  function f(n) { return (Math.round(n * 100) / 100).toString(); }
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }
  function rand(a, b) { return a + Math.random() * (b - a); }
  function smoothstep(a, b, v) { var t = clamp((v - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); }
  function isStill() { return document.body.classList.contains("reduce-motion"); }

  // ---- 行为层：谁来管脸 ----
  function currentMood() {
    if (drift) return drift;
    if (react) return react;
    if (activity === "thinking") return "think";
    return base;
  }
  // 把表情 + 情绪强度 + 当前活动合成一组目标参数
  function buildTarget(name, I) {
    var m = MOODS[name], c = MOODS.calm;
    var s = name === "calm" ? 1 : 0.6 + 0.4 * I;
    var t = {}, b = {};
    FACE_KEYS.forEach(function (k) { t[k] = c[k] + (m[k] - c[k]) * s; });
    BROW_KEYS.forEach(function (k) { b[k] = c[k] + (m[k] - c[k]) * s; });
    // 在听你说话：眼睛睁大一点、眉毛抬一点、视线往上（朝前置摄像头那边看）
    if (activity === "listening") { t.th += 3; t.ps += 0.14; b.bl += 2; }
    return { face: t, brow: b };
  }
  function faceDist(a, b) {
    var d = 0;
    ["th", "bh", "tl", "wk", "po", "ax"].forEach(function (k) { d += Math.abs(a[k] - b[k]) * (k === "po" ? 20 : 1); });
    return d;
  }
  function applyPending() {
    if (!pending) return;
    FACE_KEYS.forEach(function (k) { S_FACE.t[k] = pending.face[k]; });
    BROW_KEYS.forEach(function (k) { S_BROW.t[k] = pending.brow[k]; });
    pending = null;
  }
  // 把一组目标写进弹簧（不经过眨眼直接换）
  function setT(tgt) {
    pending = null;
    FACE_KEYS.forEach(function (k) { S_FACE.t[k] = tgt.face[k]; });
    BROW_KEYS.forEach(function (k) { S_BROW.t[k] = tgt.brow[k]; });
  }
  // 重算目标。差别大的换脸走「闭眼换脸」；小变化直接让弹簧过去。
  function retarget(force) {
    var name = currentMood();
    var m = MOODS[name] || MOODS.calm;
    var I = (name === base) ? baseI : (drift ? 1 : 0.8);      // 困 / 睡不看情绪强度，照实做满
    var tgt = buildTarget(name, I);
    curName = name; curI = I;
    var k = name === "calm" ? 1 : I + 0.2;
    curBr = m.br; curSlow = m.slow || 1; curSj = m.sj; curPx = m.px * k; curPy = m.py * k;
    S_HEAD.t.rot = drift === "sleep" ? 7 : 0;
    var far = faceDist(tgt.face, S_FACE.t) > 9;
    if (force || !far || drift === "sleep" || blink.phase === "closed" || blink.phase === "opening") setT(tgt);
    else { pending = tgt; startBlink(); }
    // 有事发生：待机重新计时（困 / 睡是待机本身，不算事）
    if (!drift) { idle.since = performance.now(); idle.next = idle.since + rand(8000, 20000); }
  }
  function startBlink() {
    if (blink.phase === "wait" || (blink.phase === "opening" && blink.b < 0.4)) { blink.phase = "closing"; blink.t = 0; }
  }
  // 有事发生：待机计时归零；睡着了就叫醒
  function markActivity() {
    var now = performance.now();
    idle.since = now;
    idle.next = now + rand(8000, 20000);
    idle.yawned = false;
    if (drift) {
      var wasSleep = drift === "sleep";
      retarget();                     // 先把目标复位，再清
      drift = null;
      idle.since = now;
      if (wasSleep) { react = "surprised"; reactUntil = now + 700; }
      retarget();
    }
  }

  // ---- 生命层 ----
  function updateBlink(dt) {
    var slow = curSlow;
    if (drift === "sleep") { blink.b = 0; blink.phase = "wait"; return; }
    if (blink.phase === "wait") {
      blink.next -= dt;
      if (blink.next <= 0) { blink.phase = "closing"; blink.t = 0; blink.again = Math.random() < 0.18; }
    } else if (blink.phase === "closing") {
      blink.t += dt;
      var u = Math.min(1, blink.t / (0.07 * slow));
      blink.b = u * u * (3 - 2 * u);
      if (u >= 1) { blink.b = 1; blink.phase = "closed"; blink.t = 0; }
    } else if (blink.phase === "closed") {
      applyPending();                              // 闭到底：换脸就藏在这一帧
      blink.t += dt;
      if (blink.t >= 0.04 * slow) { blink.phase = "opening"; blink.t = 0; }
    } else {
      blink.t += dt;
      var v = Math.min(1, blink.t / (0.11 * slow));
      blink.b = Math.pow(1 - v, 2.2);
      if (v >= 1) {
        blink.b = 0; blink.phase = "wait";
        blink.next = blink.again ? 0.24 : (60 / (curBr || 10)) * rand(0.7, 1.4);
        blink.again = false;
      }
    }
  }
  // 跳视：盯住（微颤）→ 快跳 → 再盯住。不是匀速漂移。
  function updateSaccade(dt, still) {
    if (pointerHold > 0) pointerHold -= dt;
    if (still || curSj <= 0 || drift === "sleep") return;
    sacc.next -= dt * curSj * (0.7 + 0.6 * curI);
    if (sacc.next <= 0) {
      var a = Math.random() * 6.2832, d = rand(4, 12) * (0.6 + 0.6 * curI);
      sacc.x = Math.cos(a) * d; sacc.y = Math.sin(a) * d * 0.55;
      sacc.next = rand(0.35, 0.85);
    }
  }
  // 说话：不按固定节拍，按随机的「音节」轻点头 + 眉毛跟着重音抬一下
  function updateTalk(dt, still) {
    if (talk.on && !still) {
      talk.next -= dt;
      if (talk.next <= 0) {
        talk.n++;
        var big = talk.n % 5 === 0;
        // 点头幅度要肉眼看得见（小于 3px 在手机上等于没动）；重音那一下连带轻微压扁
        S_HEAD.v.hy += (big ? 120 : 55) * rand(0.6, 1.4);
        S_HEAD.v.sy -= big ? 1.6 : 0.6;
        talk.pulse = big ? 4.5 : 2.2;
        talk.next = rand(0.13, 0.33);
      }
    }
    talk.pulse *= Math.exp(-dt / 0.09);
    // 大笑：一颤一颤的
    if (curName === "laugh" && !still && eyeClock >= chuckleAt) { S_HEAD.v.hy -= rand(18, 30); chuckleAt = eyeClock + rand(0.24, 0.34); }
  }

  // ---- 行为层：待机小剧场 ----
  var IDLE_BAG = ["glance", "glance", "lookup", "brow", "double", "shimmy", "wide"];
  var CLIP_DUR = { glance: 1.3, lookup: 1.2, brow: 1.0, double: 0.6, shimmy: 1.2, wide: 0.9, yawn: 1.8, wake: 0.7 };
  function drawIdle() {
    if (!idle.bag.length) {
      idle.bag = IDLE_BAG.slice();
      for (var i = idle.bag.length - 1; i > 0; i--) { var j = Math.floor(Math.random() * (i + 1)); var tmp = idle.bag[i]; idle.bag[i] = idle.bag[j]; idle.bag[j] = tmp; }
    }
    return idle.bag.pop();
  }
  function playClip(name) {
    clip = { name: name, t0: eyeClock, dur: CLIP_DUR[name] || 1, x: rand(6, 11) * (Math.random() < 0.5 ? -1 : 1), y: rand(-4, 3) };
    if (name === "double") { startBlink(); blink.again = true; }
    if (name === "shimmy") S_HEAD.v.rot += rand(30, 46) * (Math.random() < 0.5 ? -1 : 1);
    if (name === "yawn") startBlink();
  }
  function updateClip(dt, still) {
    ov.gx = 0; ov.gy = 0; ov.bl = 0; ov.ba = 0; ov.th = 0; ov.bh = 0;
    if (!clip) return;
    var u = (eyeClock - clip.t0) / clip.dur;
    if (u >= 1) { clip = null; return; }
    if (still) return;
    var w = Math.sin(Math.PI * u);
    var hold = u < 0.7 ? 1 : 1 - (u - 0.7) / 0.3;
    if (clip.name === "glance") { ov.gx = clip.x * hold; ov.gy = clip.y * hold; }
    else if (clip.name === "lookup") { ov.gy = -9 * hold; ov.bl = 2 * hold; }
    else if (clip.name === "brow") { ov.ba = 5 * w; ov.bl = 1.5 * w; }
    else if (clip.name === "wide") { ov.th = 6 * w; ov.bh = 5 * w; }
    else if (clip.name === "yawn") { ov.th = 10 * w; ov.bh = 9 * w; ov.bl = 4 * w; }
  }
  function updateIdle(dt, still) {
    var now = performance.now();
    if (still) return;
    if (activity !== "idle" || react) { idle.since = now; return; }
    var h = new Date().getHours();
    var tSleepy = (h >= 23 || h < 7) ? 80 : 150;
    var idleFor = (now - idle.since) / 1000;
    if (idleFor > tSleepy + 25) { if (drift !== "sleep") { drift = "sleep"; retarget(); } return; }
    if (idleFor > tSleepy) { if (drift !== "sleepy") { drift = "sleepy"; retarget(); } return; }
    if (now >= idle.next) {
      if (!idle.yawned && idleFor > tSleepy * 0.55) { playClip("yawn"); idle.yawned = true; }
      else playClip(drawIdle());
      idle.next = now + rand(8000, 20000);
    }
  }

  // ---- 几何 ----
  // 一只眼的轮廓，四段三次贝塞尔：外眼角 → 上峰顶 → 内眼角 → 下峰顶 → 回去。
  // 每段是标准的四分之一椭圆近似（kappa=0.5523），所以平静时就是正椭圆，不是尖头橄榄。
  // th 上睑高度、bh 下睑高度（负数 = 下眼皮往上顶 → 弯月眼）、ax 上峰顶往外偏、tl 内眼角比外眼角低多少
  function eyeD(cx, inner, hw, th, bh, ax, tl) {
    var xo = cx - inner * hw, xi = cx + inner * hw;
    var yo = 65 - tl * 0.5, yi = 65 + tl * 0.5;
    var ym = (yo + yi) / 2, xm = (xo + xi) / 2;
    var xa = xm - inner * ax * hw, ya = ym - th;     // 上峰顶
    var xb = xm, yb = ym + bh;                       // 下峰顶
    var K = 0.5523;
    function P(x, y) { return f(x) + " " + f(y); }
    return "M" + P(xo, yo) +
      "C" + P(xo, yo - K * th) + " " + P(xa - K * (xa - xo), ya) + " " + P(xa, ya) +
      "C" + P(xa + K * (xi - xa), ya) + " " + P(xi, yi - K * th) + " " + P(xi, yi) +
      "C" + P(xi, yi + K * bh) + " " + P(xb - K * (xb - xi), yb) + " " + P(xb, yb) +
      "C" + P(xb + K * (xo - xb), yb) + " " + P(xo, yo + K * bh) + " " + P(xo, yo) + "Z";
  }
  // 眉毛：一条二次曲线。bt>0 内侧眉尾压低（生气），bq 眉弓高度
  function browD(x0, x1, innerAtX0, yEnd, bt, bq, extra) {
    var yi = yEnd + bt + extra, yo = yEnd - bt * 0.35 + extra;
    var y0 = innerAtX0 ? yi : yo, y1 = innerAtX0 ? yo : yi;
    var mid = (y0 + y1) / 2;
    return "M" + f(x0) + " " + f(y0) + "Q" + f((x0 + x1) / 2) + " " + f(mid - 2 * bq) + " " + f(x1) + " " + f(y1);
  }

  function eyeFrame(ts) {
    eyeRaf = 0;
    var rm = robotMode;
    if (!rm || rm.hidden) { eyeLastTs = 0; return; }
    var els = eyeCacheEls();
    if (!els) return;
    var dt = eyeLastTs ? Math.min(0.033, (ts - eyeLastTs) / 1000) : 0.016;
    eyeLastTs = ts;
    eyeClock += dt;
    var still = isStill();

    // 临时反应到期
    if (react && reactUntil && performance.now() > reactUntil) { react = null; retarget(); }

    updateBlink(dt);
    updateSaccade(dt, still);
    updateTalk(dt, still);
    updateIdle(dt, still);
    updateClip(dt, still);

    // 视线目标 = 表情自带的瞳位 + 跳视 + 手指 / 陀螺仪 + 小动作
    var tx = curPx + sacc.x + ov.gx + tilt.x, ty = curPy + sacc.y + ov.gy + tilt.y;
    if (gazePointer) { tx = gazePointer.x + tilt.x * 0.5; ty = gazePointer.y + tilt.y * 0.5; }
    // 微颤：真眼盯着看也在动，幅度很小
    tx += Math.sin(eyeClock * 5.1) * 0.35 + Math.sin(eyeClock * 7.9) * 0.25;
    ty += Math.cos(eyeClock * 4.3) * 0.3;
    S_GAZE.t.gx = tx; S_GAZE.t.gy = ty;

    var h = dt / 2;
    stepSpring(S_FACE, h); stepSpring(S_BROW, h); stepSpring(S_GAZE, h); stepSpring(S_HEAD, h);
    stepSpring(S_FACE, h); stepSpring(S_BROW, h); stepSpring(S_GAZE, h); stepSpring(S_HEAD, h);

    // 叠加行为层 + 眨眼。上睑可以变负（闭成一道上弯的弧），所以下限放开。
    var th = clamp(S_FACE.x.th + ov.th, -14, 60), bh = S_FACE.x.bh + ov.bh;
    var e = blink.b;
    var k = 1 - e * 0.98;
    if (e > 0) {
      th = th > 0 ? Math.max(0.9, th * k) : th * k;
      bh = bh * k;
    }
    var wk = clamp(S_FACE.x.wk, 0, 1);
    // 右眼可以单眼闭：闭成一道「︶」（上睑下凹、下睑外鼓），中间状态就是眯眼
    var thR = th * (1 - wk) - 5 * wk, bhR = bh * (1 - wk) + 11 * wk;
    var dL = eyeD(88, 1, S_FACE.x.hw, th, bh, S_FACE.x.ax, S_FACE.x.tl);
    var dR = eyeD(212, -1, S_FACE.x.hw, thR, bhR, S_FACE.x.ax, S_FACE.x.tl);
    els.ballL.setAttribute("d", dL); els.clipL.setAttribute("d", dL);
    els.ballR.setAttribute("d", dR); els.clipR.setAttribute("d", dR);

    // 瞳孔 + 高光。都在眼白形状里裁着，眨眼时眼皮自然盖住，不用淡出（淡出会闪一下灰）。
    // 高光不跟瞳孔走（光的位置是固定的），瞳孔在底下动——这样才像球面。
    var gx = S_GAZE.x.gx, gy = S_GAZE.x.gy;
    var pr = Math.max(2, 15 * S_FACE.x.ps);
    var po = clamp(S_FACE.x.po, 0, 1);
    els.pupilL.setAttribute("r", f(pr)); els.pupilR.setAttribute("r", f(pr));
    els.pupilL.setAttribute("transform", "translate(" + f(gx) + " " + f(gy) + ")");
    els.pupilR.setAttribute("transform", "translate(" + f(gx) + " " + f(gy) + ")");
    // 右眼眯到一半时瞳孔还是实心的（不要半透明的灰瞳），快闭拢了才隐掉
    var poR = po * (1 - smoothstep(0.55, 0.8, wk));
    els.pupilL.setAttribute("opacity", f(po));
    els.pupilR.setAttribute("opacity", f(poR));
    var go = clamp(S_FACE.x.po, 0, 1);
    els.glintL.setAttribute("opacity", f(go)); els.glintR.setAttribute("opacity", f(go));
    els.glint2L.setAttribute("opacity", f(0.5 * go)); els.glint2R.setAttribute("opacity", f(0.5 * go * (1 - wk)));

    // 整组：间距 / 抬升
    var gap = S_FACE.x.gap, lift = S_FACE.x.lift;
    els.gL.setAttribute("transform", "translate(" + f(-gap) + " " + f(lift) + ")");
    els.gR.setAttribute("transform", "translate(" + f(gap) + " " + f(lift) + ")");

    // 眉毛：看上面时眉毛跟着抬一点；说话重音抬一下；保证不出画
    var bl = clamp(S_BROW.x.bl + ov.bl - gy * 0.1 + talk.pulse, -8, 12.5);
    var yEnd = 22 - bl;
    els.browL.setAttribute("d", browD(54, 122, true, yEnd, S_BROW.x.bt, S_BROW.x.bq, 0));
    els.browR.setAttribute("d", browD(178, 246, false, yEnd, S_BROW.x.bt, S_BROW.x.bq, S_BROW.x.ba + ov.ba));

    // 「头」：点头 / 歪头 / 挤压拉伸 + 呼吸
    var H = S_HEAD.x;
    var breath = drift === "sleep" ? Math.sin(eyeClock * 2.0) * 1.8 : Math.sin(eyeClock * 1.5) * 0.8;
    els.head.setAttribute("transform", "translate(150 65) scale(" + f(H.sx) + " " + f(H.sy) + ") translate(-150 -65)" +
      " translate(" + f(H.hx) + " " + f(H.hy + breath) + ") rotate(" + f(H.rot) + " 150 65)");

    eyeRaf = requestAnimationFrame(eyeFrame);
  }
  function robotStartEyes() { if (!eyeRaf) { eyeLastTs = 0; eyeRaf = requestAnimationFrame(eyeFrame); } }
  function robotStopEyes() { if (eyeRaf) { cancelAnimationFrame(eyeRaf); eyeRaf = 0; } eyeLastTs = 0; }

  /* ===== 机器人形态的形象层（2026-12-04）=====
     默认仍是眼睛；启用形象包时「自动」直接播包里的 idle，点「头像」换成系统自带头像
     （男生/女生 × 形象 1/2/3 × 四套表情），点「眼睛」回到原来的纯眼睛。 */
  var robotAvatarFace = document.getElementById("robotAvatarFace");
  var robotPackFace = document.getElementById("robotPackFace");
  var robotPackStill = document.getElementById("robotPackStill");
  var robotSkins = document.getElementById("robotSkins");

  /* 2026-12-06：两台播放器交替用。
     换动作时如果把同一个 video 的 src 换掉，浏览器会先清空画面，中间必黑一下。
     所以背后那台先把下一段解好（canplay），能出画了再翻面，用户看不到黑缝。
     1.2 秒还没准备好就硬翻——宁可闪一下，也不能卡在上一段不动。 */
  var robotPackFaceB = document.getElementById("robotPackFaceB");
  var robotPackVids = [robotPackFace, robotPackFaceB].filter(function (v) { return !!v; });
  var robotPackActive = 0;
  var robotPackSwapTimer = 0;
  function robotPackCur() { return robotPackVids[robotPackActive] || null; }
  function robotPackHideAll() {
    robotPackVids.forEach(function (v) { try { v.pause(); } catch (e) {} v.hidden = true; });
  }
  function robotPackPlay() {
    var v = robotPackCur();
    if (!v || v.hidden) return;
    try { var p = v.play(); if (p && p.catch) p.catch(function () {}); } catch (e) {}
  }
  function robotPackShow(url) {
    if (!url || !robotPackVids.length) return;
    var cur = robotPackCur();
    if (cur && cur.getAttribute("src") === url) {
      cur.hidden = false;
      try { var p0 = cur.play(); if (p0 && p0.catch) p0.catch(function () {}); } catch (e) {}
      return;
    }
    var nxt = robotPackVids[1 - robotPackActive];
    if (!nxt) {
      if (cur) { cur.src = url; cur.hidden = false; }
      return;
    }
    clearTimeout(robotPackSwapTimer);
    nxt.oncanplay = null;
    nxt.setAttribute("src", url);
    try { nxt.load(); } catch (e) {}
    var done = false;
    function swap() {
      if (done) return;
      done = true;
      clearTimeout(robotPackSwapTimer);
      nxt.oncanplay = null;
      robotPackActive = 1 - robotPackActive;
      nxt.hidden = false;
      try { var p1 = nxt.play(); if (p1 && p1.catch) p1.catch(function () {}); } catch (e) {}
      if (cur) {
        cur.hidden = true;
        setTimeout(function () { try { cur.pause(); } catch (e) {} }, 150);
      }
    }
    nxt.oncanplay = swap;
    robotPackSwapTimer = setTimeout(swap, 1200);
  }
  var ROBOT_PACK = null;
  var ROBOT_PACK_ACTION = 'idle';
  var robotPackTimer = 0;
  var ROBOT_SKIN = 'auto';
  try { ROBOT_SKIN = localStorage.getItem('deskpet.robotSkin') || 'auto'; } catch (e) {}

  /* 2026-12-06（主人要求：别再问"你是 iPhone 吗"）：
     自动判断这台机器能不能播 webm，不能就换 mp4。
     不靠机型猜——先看浏览器自己会不会解，这是最准的；
     iOS 再单独拎出来，因为它的 canPlayType 会撒个小谎（报告能播，实际带透明通道的 webm 是黑块/不播）。
     最后还有一层 onerror 兜底：真播不出来就退成静帧，绝不空着。 */
  var ROBOT_IS_IOS = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var ROBOT_CAN_WEBM = (function () {
    try {
      var v = document.createElement('video');
      return !!(v.canPlayType('video/webm; codecs="vp9"') || v.canPlayType('video/webm; codecs="vp8"') || v.canPlayType('video/webm'));
    } catch (e) { return false; }
  })();
  var ROBOT_VIDEO_FMT = '';            // '' 未定 / 'webm' / 'mp4' / 'still'
  function robotVideoFmt() {
    if (!ROBOT_VIDEO_FMT) ROBOT_VIDEO_FMT = (ROBOT_CAN_WEBM && !ROBOT_IS_IOS) ? 'webm' : 'mp4';
    return ROBOT_VIDEO_FMT;
  }
  /* 把同一个动作的地址按当前可用格式改写；形象包里每个 webm 旁边都躺着一个同名 mp4 */
  function robotPickVideoUrl(u) {
    if (!u || !/\.webm(\?|$)/i.test(u)) return u;
    if (robotVideoFmt() === 'webm') return u;
    // 包里一个 mp4 都没配：iOS 上必然 404，别白撞一次，直接落到封面静帧
    var mp = ROBOT_PACK && ROBOT_PACK.mp4;
    if (mp && mp.total > 0 && mp.missing >= mp.total) { ROBOT_VIDEO_FMT = 'still'; return u; }
    return u.replace(/\.webm(?=\?|$)/i, '.mp4');
  }
  /* 兜底：万一 webm 还是播不出来（canPlayType 撒了谎），先换 mp4，mp4 也不行就退封面静帧。
     一台播不了就换另一台，两台都试过才算数。 */
  robotPackVids.forEach(function (vid) {
    vid.addEventListener('error', function () {
      var cur = vid.getAttribute('src') || '';
      if (ROBOT_VIDEO_FMT !== 'mp4' && /\.webm(\?|$)/i.test(cur)) {
        ROBOT_VIDEO_FMT = 'mp4';
        vid.setAttribute('src', cur.replace(/\.webm(?=\?|$)/i, '.mp4'));
        try { var p = vid.play(); if (p && p.catch) p.catch(function () {}); } catch (e) {}
        return;
      }
      ROBOT_VIDEO_FMT = 'still';
      robotPackHideAll();
      if (typeof robotRenderVisual === 'function') robotRenderVisual();
    });
  });

  /* 2026-12-06（主人：机器人形态老是一段，正常窗口那几段都能播）：
     包里有十几段动作，但后端平时只说 idle，所以机器人形态就死盯一段。
     这里加一个"自己过日子"的轮播：闲着每 10 秒换一段；后端真有事（说话、睡觉…）就让位给它。 */
  var ROBOT_LIVE_STATE = 'idle';
  var ROBOT_CYCLE = '';
  var robotCycleTimer = 0;
  var ROBOT_CYCLE_SKIP = { chat: 1, bubble: 1, listen: 1, speak: 1 };  // 这几个是"正在跟主人说话"，闲着不该冒出来
  /* 这几个状态后端说了算，不能抢——主人正在跟它说话时，画面必须跟声音同步。
     其余状态（出门、读书、发呆…）交给轮播自己换，否则后端一停在某个状态，
     机器人形态就永远是那一段。 */
  var ROBOT_STRONG_STATES = ROBOT_CYCLE_SKIP;
  function robotCyclePool() {
    if (!ROBOT_PACK || !ROBOT_PACK.state_urls) return [];
    return Object.keys(ROBOT_PACK.state_urls).filter(function (k) {
      return !ROBOT_CYCLE_SKIP[k] && !!ROBOT_PACK.state_urls[k];
    });
  }
  function robotCycleNext() {
    var pool = robotCyclePool();
    if (!pool.length) return;
    var pick = pool[Math.floor(Math.random() * pool.length)];
    for (var i = 0; i < 8 && pool.length > 1 && pick === ROBOT_CYCLE; i++) {
      pick = pool[Math.floor(Math.random() * pool.length)];
    }
    ROBOT_CYCLE = pick;
  }
  function robotCycleStart() {
    if (robotCycleTimer) return;
    robotCycleNext();
    robotCycleTimer = setInterval(function () {
      if (!robotMode || robotMode.hidden) return;
      if (ROBOT_STRONG_STATES[ROBOT_LIVE_STATE]) return;   // 正在说话就别换台
      robotCycleNext();
      robotRenderVisual();
    }, 10000);
  }
  function robotCycleStop() {
    if (robotCycleTimer) { clearInterval(robotCycleTimer); robotCycleTimer = 0; }
  }

  function robotPackUrl(state) {
    if (!ROBOT_PACK || !ROBOT_PACK.state_urls) return '';
    return ROBOT_PACK.state_urls[state] || ROBOT_PACK.state_urls.idle || '';
  }
  function robotPackCover() {
    return ROBOT_PACK && (ROBOT_PACK.cover_url || robotPackUrl('idle')) || '';
  }
  function robotSkinLabel() {
    var hasPack = !!robotPackCover();
    if (ROBOT_SKIN === 'avatar') return '头像';
    if (ROBOT_SKIN === 'eyes') return '眼睛';
    return hasPack ? '自动 · 形象包' : '自动 · 眼睛';
  }
  function robotSetSkin(skin, quiet) {
    if (['auto', 'avatar', 'eyes'].indexOf(skin) < 0) skin = 'auto';
    ROBOT_SKIN = skin;
    try { localStorage.setItem('deskpet.robotSkin', skin); } catch (e) {}
    robotSkins && robotSkins.querySelectorAll('button').forEach(function (b) {
      if (!b.dataset.skin) return;     // 方向键不归这里管，别把它的高亮抹掉
      b.classList.toggle('on', b.dataset.skin === skin);
    });
    robotRenderVisual();
    if (!quiet && window.robotShowBracket) window.robotShowBracket('（' + robotSkinLabel() + '）', 1800);
  }

  /* 2026-12-06（主人：手机打开老是横着）：
     浏览器没有"把手机转成竖屏"的权限——screen.orientation.lock 只在少数安卓全屏下有效，iOS 直接没有。
     所以这里做的是"页面自己转"：把整个机器人界面旋转 90°，手机横着拿时点一下，画面就是正的。
     状态存本地，下次进来还是这个方向。 */
  var robotOrientBtn = document.getElementById('robotOrientBtn');
  var ROBOT_ORIENT_LAND = false;
  try { ROBOT_ORIENT_LAND = localStorage.getItem('deskpet.robotOrient') === '1'; } catch (e) {}
  function robotSetOrient(land, quiet) {
    ROBOT_ORIENT_LAND = !!land;
    if (robotMode) robotMode.classList.toggle('force-landscape', ROBOT_ORIENT_LAND);
    if (robotOrientBtn) {
      robotOrientBtn.classList.toggle('on', ROBOT_ORIENT_LAND);
      robotOrientBtn.textContent = ROBOT_ORIENT_LAND ? '横屏' : '竖屏';
      robotOrientBtn.setAttribute('aria-pressed', ROBOT_ORIENT_LAND ? 'true' : 'false');
    }
    try { localStorage.setItem('deskpet.robotOrient', ROBOT_ORIENT_LAND ? '1' : '0'); } catch (e) {}
    if (!quiet && window.robotShowBracket) window.robotShowBracket(ROBOT_ORIENT_LAND ? '（横屏）' : '（竖屏）', 1500);
  }
  if (robotOrientBtn) {
    robotOrientBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      robotSetOrient(!ROBOT_ORIENT_LAND);
    });
  }
  /* K658 机器人形态的说话灯开关：独立于皮肤/方向按钮，单独绑定 */
  var robotLightBtn = document.getElementById('robotLightBtn');
  if (robotLightBtn) {
    robotLightBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (!window.VoiceLight) return;
      var nextOn = !window.VoiceLight.enabled();
      window.VoiceLight.setEnabled(nextOn);
      voiceLightRefreshToggle();
      if (window.robotShowBracket) window.robotShowBracket(nextOn ? '（说话灯光开）' : '（说话灯光关）', 1500);
    });
    voiceLightRefreshToggle();
  }
  /* K659 机器人形态的随声灯光开关：点一下申请麦克风/开始听，再点一下关闭并释放 */
  var robotMicBtn = document.getElementById('robotMicBtn');
  if (robotMicBtn) {
    robotMicBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (!window.VoiceLight) return;
      if (!voiceLightEnabled()) {
        if (window.robotShowBracket) window.robotShowBracket('（先开说话灯光）', 1600);
        return;
      }
      var nextOn = !(VL_AMBIENT.listening || VL_AMBIENT.mode === 'mic-pending');
      if (nextOn) {
        if (window.robotShowBracket) window.robotShowBracket('（正在开随声，请允许麦克风）', 1800);
        voiceLightAmbientSet(true).then(function (ok) {
          if (window.robotShowBracket) {
            window.robotShowBracket(ok ? '（随声灯光开）' : ('（' + (VL_AMBIENT.error || '随声没开成') + '）'), ok ? 1500 : 2400);
          }
        });
      } else {
        voiceLightAmbientSet(false).then(function () {
          if (window.robotShowBracket) window.robotShowBracket('（随声灯光关）', 1500);
        });
      }
    });
    ambientUpdateRobotUI();
  }
  function robotRenderVisual() {
    if (!robotMode) return;
    var hasPack = !!robotPackCover();
    var mode = ROBOT_SKIN;
    if (mode === 'auto') mode = hasPack ? 'pack' : 'eyes';
    var showEyes = mode === 'eyes';
    var showAvatar = mode === 'avatar';
    var showPack = mode === 'pack' && hasPack;
    var eyes = document.getElementById('robotEyes');
    if (eyes) eyes.style.display = showEyes ? '' : 'none';
    if (robotAvatarFace) {
      robotAvatarFace.hidden = !showAvatar;
      if (showAvatar) {
        robotAvatarFace.onerror = function () {
          robotAvatarFace.hidden = true;
          if (eyes) eyes.style.display = '';
        };
        var src = (typeof botProfile !== 'undefined' && botProfile && botProfile.avatar)
          ? botProfile.avatar : (window.botAvatarPath ? window.botAvatarPath(faceExpr) : '');
        if (src && robotAvatarFace.src !== src) robotAvatarFace.src = src;
      }
    }
    // 只有"正在跟主人说话"这几种状态必须跟随后端；其余（出门、读书、发呆…）
    // 交给轮播自己换着演，否则后端一停在某个状态，机器人形态就永远一段。
    var act = ROBOT_LIVE_STATE;
    if (!ROBOT_STRONG_STATES[act]) act = ROBOT_CYCLE || act || 'idle';
    var url = showPack ? robotPickVideoUrl(robotPackUrl(act)) : '';
    var isVideo = /\.(webm|mp4|mov|m4v)(\?|$)/i.test(url) && robotVideoFmt() !== 'still';
    if (robotPackVids.length) {
      if (showPack && isVideo && url) robotPackShow(url);
      else robotPackHideAll();
    }
    if (robotPackStill) {
      var wantStill = showPack && !isVideo;
      robotPackStill.hidden = !wantStill;
      if (wantStill) {
        // 形象包本身是图片就用它；是视频但播不了，就退到封面静帧，别留一块空白
        var stillSrc = /\.(png|jpg|jpeg|webp|gif|avif)(\?|$)/i.test(url) ? url
          : ((ROBOT_PACK && ROBOT_PACK.cover_url) || '');
        if (stillSrc && robotPackStill.src !== stillSrc) robotPackStill.src = stillSrc;
      }
    }
    if (showEyes) robotStartEyes(); else robotStopEyes();
  }
  function robotLoadPack() {
    return fetch('/api/petpack', { cache: 'no-store' }).then(function (r) { return r.json(); })
      .then(function (d) {
        ROBOT_PACK = (d && d.active) || null;
        if (ROBOT_PACK && !ROBOT_PACK.state_urls) ROBOT_PACK = null;
        ROBOT_VIDEO_FMT = '';          // 换了包，格式判断要重来
        // iOS 且这个包缺 mp4：先说清楚，别让人对着静帧猜
        if (ROBOT_PACK && ROBOT_IS_IOS) {
          var _mp = ROBOT_PACK.mp4 || {};
          if (_mp.total > 0 && _mp.missing > 0) {
            setTimeout(function () {
              if (window.robotShowBracket) window.robotShowBracket('（这个包在 iPhone 上只能看静帧）', 6000);
            }, 800);
          }
        }
        robotRenderVisual();
      }).catch(function () { ROBOT_PACK = null; robotRenderVisual(); });
  }
  function robotPollAction() {
    if (!robotMode || robotMode.hidden || !ROBOT_PACK) return;
    fetch('/api/pet/action', { cache: 'no-store' }).then(function (r) { return r.json(); })
      .then(function (a) {
        if (!a) return;
        var st = String(a.state || a.id || a.anim || a.anim_name || a.asset || 'idle');
        var urls = ROBOT_PACK.state_urls || {};
        ROBOT_PACK_ACTION = urls[st] ? st : (urls.idle ? 'idle' : '');
        ROBOT_LIVE_STATE = ROBOT_PACK_ACTION || 'idle';
        robotRenderVisual();
      }).catch(function () {});
  }
  if (robotSkins) {
    robotSkins.querySelectorAll('button').forEach(function (b) {
      if (b.dataset.act) return;       // 方向键在上面单独绑，别混进形象逻辑
      b.classList.toggle('on', b.dataset.skin === ROBOT_SKIN);
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        robotSetSkin(b.dataset.skin);
      });
    });
  }
  window.robotSkin = robotSetSkin;
  window.robotFaceSrc = function () { return window.botAvatarPath ? window.botAvatarPath(faceExpr) : ''; };

  /* ===== 语音电话（2026-12-04）=====
     只做语音，不做视频。点「打电话」= 进机器人形态 + 开免提，屏幕上只留头像/形象包、
     名字、计时和挂断；通话双方的声音混成一条录音，挂断后生成一个音频文件。 */
  var callChrome = document.getElementById("callChrome");
  var callStatusEl = document.getElementById("callStatus");
  var callTimerEl = document.getElementById("callTimer");
  var callMuteBtn = document.getElementById("callMute");
  var callHangBtn = document.getElementById("callHang");
  var callSpeakerBtn = document.getElementById("callSpeaker");
  var callAvatarEl = document.getElementById("callAvatar");
  var callRecText = document.getElementById("callRecText");
  var callBtn = document.getElementById("callBtn");
  var CALL = { active: false, startedAt: 0, timer: 0, ctx: null, dest: null, audioSrc: null,
               mic: null, micSrc: null, rec: null, chunks: [], lastUrl: "", lastBlob: null, stopping: false,
               prevSkin: null, stateTimer: 0, sessionId: "", sessionReady: null, epoch: 0 };

  function callClock(ms) {
    var s = Math.max(0, Math.floor(ms / 1000));
    return String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
  }
  // 手机通话态：把「开始 / 心跳 / 挂断」告诉本地后端，电脑端 shell 只挂小胶囊，不弹窗、不切页
  function callStatePost(action) {
    try {
      fetch("/api/call/state", {
        method: "POST", headers: reqHeaders(),
        body: JSON.stringify({ action: action, session_id: state.sessionId || "" })
      }).catch(function () {});
    } catch (e) {}
  }
  function callStateStop() {
    if (CALL.stateTimer) { clearInterval(CALL.stateTimer); CALL.stateTimer = 0; }
    callStatePost("end");
  }
  function callSetStatus(text) { if (callStatusEl) callStatusEl.textContent = text; }
  function callMarkRecording(on, text) {
    if (callRecText) callRecText.textContent = text || (on ? "录音中" : "未录音");
    var rec = document.getElementById("callRec");
    if (rec) rec.style.opacity = on ? "1" : ".45";
  }
  /* 2026-12-25：电话只能语音来回。每轮先在一个临时会话里聊（保留电话上下文），
     不写进主聊天记录；挂断后清掉临时会话，只由 /api/call/save 落一条「电话录音」。 */
  function callEnsureSession() {
    if (CALL.sessionId) return Promise.resolve(CALL.sessionId);
    if (!CALL.sessionReady) {
      CALL.sessionReady = fetch("/api/call/session", { method: "POST", headers: reqHeaders(), body: "{}" })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (d && d.ok && d.session_id) { CALL.sessionId = d.session_id; return d.session_id; }
          CALL.sessionReady = null;
          return "";
        })
        .catch(function () { CALL.sessionReady = null; return ""; });
    }
    return CALL.sessionReady;
  }
  function callCleanupSession() {
    var sid = CALL.sessionId;
    CALL.sessionId = ""; CALL.sessionReady = null;
    if (!sid) return;
    try {
      fetch("/api/call/session/" + encodeURIComponent(sid), { method: "DELETE" }).catch(function () {});
    } catch (e) {}
  }
  function callPlayReplyVoice(rep, done) {
    var finished = false;
    function end() {
      if (finished) return;
      finished = true;
      if (playingSeq === "call") playingSeq = null;
      try { voicePlayEnd(); } catch (e) {}
      try { audioEl.onended = null; audioEl.onerror = null; } catch (e) {}
      if (done) done();
    }
    if (!rep || !rep.audio) {
      if (rep && rep.content) { try { speakBySystem(rep.content, end, rep.emotion || lastReplyEmotion); } catch (e) { end(); } }
      else end();
      return;
    }
    try {
      voicePlayBegin();
      voiceLightArm(rep.content, rep.emotion || lastReplyEmotion);
      audioEl.onended = end;
      audioEl.onerror = end;
      audioEl.src = "/api/voice/clip/" + encodeURIComponent(rep.audio);
      audioEl.currentTime = 0;
      playingSeq = "call";   // 让免提 VAD 知道它在说话，别把自己的声音当成你在说
      var pcl = (window.DeskPetPan ? window.DeskPetPan.play(audioEl) : audioEl.play());
      if (pcl && pcl.catch) pcl.catch(end);
    } catch (e) { end(); }
  }
  async function callSendVoiceTurn(text) {
    var t = String(text || "").trim();
    if (!t || !CALL.active) return;
    var ep = CALL.epoch;
    var sid = await callEnsureSession();
    if (!sid || !CALL.active || ep !== CALL.epoch) { if (CALL.active) callSetStatus("电话线路还没接通，再说一句试试"); return; }
    callSetStatus("它在想…");
    try {
      var d = await api("/api/call/turn", {
        method: "POST", headers: reqHeaders(),
        body: JSON.stringify({ session_id: sid, text: t }),
      });
      if (!CALL.active || ep !== CALL.epoch) return;
      var rep = d && d.reply;
      if (!rep || !rep.content) { callSetStatus("通话中 · 免提"); return; }
      callSetStatus("它在说…");
      callPlayReplyVoice(rep, function () { if (CALL.active) callSetStatus("通话中 · 免提"); });
    } catch (e) {
      if (CALL.active && ep === CALL.epoch) callSetStatus("通话中 · 刚才没接上");
    }
  }
  /* 2026-12-05 主人要求：通话录音不再下载到桌面，直接作为一条语音消息存进聊天记录。
     电话本身就是"一段很长的语音"，所以气泡和普通语音消息长得一样，只是时长很长。 */
  function callUpload(blob, ms) {
    if (!blob || !blob.size) { callSetStatus("没录到声音"); return; }
    if (!state.sessionId) { callSetStatus("没有会话，录音没存上"); return; }
    callSetStatus("正在转写并存进聊天…");
    function send(file, name) {
      var fd = new FormData();
      fd.append("file", file, name);
      fd.append("session_id", state.sessionId);
      fd.append("duration_ms", String(Math.max(0, Math.round(ms || 0))));
      fetch("/api/call/save", { method: "POST", body: fd })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (!d || !d.ok) { callSetStatus("录音没存上：" + ((d && d.error) || "未知原因")); return; }
          callSetStatus(d.text ? "已转写并进聊天" : "已存进聊天（没转出文字）");
          try {
            if (typeof renderMessage === "function") {
              renderMessage({ seq: d.seq, role: "user", content: d.text || "",
                              content_type: "voice", audio: d.clip, audio_ms: d.ms || 0,
                              time: d.time || Date.now(), input_mode: "call" });
            }
          } catch (e) {}
        })
        .catch(function () { callSetStatus("录音没存上，检查服务是否在跑"); });
    }
    // 2026-12-12：电话录音原来是 webm，打包环境没有 soundfile，后端解不了，
    // 电话永远只存空消息、不进记忆。这里先在浏览器里转成 16k WAV 再上传；
    // 转失败仍按原文件上传，至少录音不丢。
    blobToWav(blob).then(function (wav) {
      send(wav, "call.wav");
    }).catch(function () {
      send(blob, "call.webm");
    });
  }
  function callStopRecording() {
    try { if (CALL.rec && CALL.rec.state !== "inactive") CALL.rec.stop(); } catch (e) {}
    try { if (CALL.mic) CALL.mic.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
    CALL.mic = null; CALL.micSrc = null;
  }
  function callHangup() {
    if (!CALL.active || CALL.stopping) return;
    CALL.stopping = true;
    CALL.active = false;
    CALL.epoch += 1;
    if (playingSeq === "call") { try { audioEl.pause(); } catch (e) {} }
    if (CALL.stateTimer) { clearInterval(CALL.stateTimer); CALL.stateTimer = 0; }
    callStatePost("end");
    CALL.endedMs = Date.now() - (CALL.startedAt || Date.now());
    if (CALL.timer) { clearInterval(CALL.timer); CALL.timer = 0; }
    // 2026-12-06 修「挂断闪系统头像」：进通话时会把皮肤强制切成 avatar
    // （robotAvatarFace 被塞上系统头像），而 callChrome 一隐藏，底下那张脸就露出来闪一下。
    // 顺序改成：先把底下的脸全部盖住 → 再收通话界面 → 最后 closeRobot 收整层。
    if (robotAvatarFace) robotAvatarFace.hidden = true;
    if (robotPackVids.length) robotPackHideAll();
    if (robotPackStill) robotPackStill.hidden = true;
    if (callChrome) callChrome.hidden = true;
    document.body.classList.remove("call-active");
    try { if (CALL.rec && CALL.rec.state !== "inactive") CALL.rec.stop(); } catch (e) {}
    try { if (CALL.mic) CALL.mic.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
    CALL.mic = null; CALL.micSrc = null;
    callSetStatus("已挂断");
    // 录音停止是异步的：onstop 里拿到 blob 再上传存进聊天；这里只负责收界面
    setTimeout(function () {
      if (CALL.lastBlob && !CALL.saved) {
        CALL.saved = true;
        callUpload(CALL.lastBlob, CALL.endedMs);
      }
      CALL.stopping = false;
      callCleanupSession();
      if (typeof closeRobot === "function") closeRobot();
      if (CALL.prevSkin) { var prev = CALL.prevSkin; CALL.prevSkin = null; if (typeof robotSetSkin === "function") robotSetSkin(prev, true); }
    }, 450);
  }
  async function callStart() {
    if (CALL.active) return;
    CALL.active = true;
    CALL.stopping = false;
    CALL.epoch += 1;
    CALL.sessionId = ""; CALL.sessionReady = null;
    CALL.saved = false;
    if (CALL.lastUrl) { try { URL.revokeObjectURL(CALL.lastUrl); } catch (e) {} CALL.lastUrl = ""; }
    callEnsureSession();
    CALL.startedAt = Date.now();
    CALL.chunks = [];
    CALL.lastBlob = null;
    callStatePost("start");
    if (CALL.stateTimer) clearInterval(CALL.stateTimer);
    CALL.stateTimer = setInterval(function () { if (CALL.active) callStatePost("heartbeat"); }, 5000);
    document.body.classList.add("call-active");
    if (callChrome) callChrome.hidden = false;
    // 头像：上传的 bot_avatar 优先（全站同一张，K669）；没传才用形象包封面/系统默认
    function _callAvatarSrc() {
      try {
        if (botProfile && botProfile.avatar) return botProfile.avatar;
        if (typeof ROBOT_PACK !== "undefined" && ROBOT_PACK) {
          var u = ROBOT_PACK.cover_url || (typeof robotPackUrl === "function" ? robotPackUrl("idle") : "");
          if (u) return u;
        }
        if (window.botAvatarPath) return window.botAvatarPath(faceExpr) || "";
      } catch (e) {}
      return "";
    }
    function _applyCallAvatar() {
      if (!callAvatarEl) return;
      var s = _callAvatarSrc();
      if (s) { callAvatarEl.src = s; callAvatarEl.hidden = false; }
      // 没图就彻底摘掉 src：留着空 src 浏览器会去请求页面本身，显示成破图
 
      else { callAvatarEl.hidden = true; callAvatarEl.removeAttribute("src"); }
    }
    _applyCallAvatar();
    setTimeout(_applyCallAvatar, 900);   // 形象包是异步拉的，晚一点再对一次
    // 免提：进通话就自动开（openRobot 里会 toggleHandsFree），按钮状态等它真开了再对齐
    if (callSpeakerBtn) {
      setTimeout(function () {
        var _on = !!(typeof hf !== "undefined" && hf && hf.on);
        callSpeakerBtn.classList.toggle("on", _on);
        callSpeakerBtn.setAttribute("aria-pressed", _on ? "true" : "false");
      }, 700);
    }
    callSetStatus("正在接通…");
    callMarkRecording(false, "准备录音");
    if (typeof openRobot === "function") openRobot();
    if (CALL.prevSkin === null) CALL.prevSkin = ROBOT_SKIN;
    if (typeof robotSetSkin === "function") robotSetSkin("avatar", true);
    if (callMuteBtn) callMuteBtn.classList.remove("on");
    if (CALL.timer) clearInterval(CALL.timer);
    CALL.timer = setInterval(function () {
      if (callTimerEl) callTimerEl.textContent = callClock(Date.now() - CALL.startedAt);
    }, 1000);
    if (callTimerEl) callTimerEl.textContent = "00:00";
    try {
      var AC = window.AudioContext || window.webkitAudioContext;
      var _panGraph = (window.DeskPetPan && typeof audioEl !== "undefined" && audioEl)
        ? window.DeskPetPan.apply(audioEl) : null;
      if (!CALL.ctx) {
        if (_panGraph) CALL.ctx = _panGraph.ctx;
        else if (AC) CALL.ctx = new AC();
        if (CALL.ctx) {
          CALL.dest = CALL.ctx.createMediaStreamDestination();
          if (_panGraph) {
            CALL.audioSrc = _panGraph.source;
            _panGraph.connect(CALL.dest);   // 录音拿未偏声的源，听感仍走声像节点
          } else if (typeof audioEl !== "undefined" && audioEl) {
            CALL.audioSrc = CALL.ctx.createMediaElementSource(audioEl);
            CALL.audioSrc.connect(CALL.ctx.destination);
            CALL.audioSrc.connect(CALL.dest);
          }
        }
      }
      if (CALL.ctx && CALL.ctx.state === "suspended") await CALL.ctx.resume();
      var mic = await navigator.mediaDevices.getUserMedia({ audio: true });
      CALL.mic = mic;
      if (CALL.ctx && CALL.dest) {
        CALL.micSrc = CALL.ctx.createMediaStreamSource(mic);
        CALL.micSrc.connect(CALL.dest);    // 只进录音，不进扬声器，避免回声
      }
      var stream = CALL.dest ? CALL.dest.stream : mic;
      var mime = "";
      if (window.MediaRecorder) {
        if (MediaRecorder.isTypeSupported("audio/webm;codecs=opus")) mime = "audio/webm;codecs=opus";
        else if (MediaRecorder.isTypeSupported("audio/webm")) mime = "audio/webm";
      }
      CALL.rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      CALL.rec.ondataavailable = function (e) {
        if (e.data && e.data.size) CALL.chunks.push(e.data);
      };
      CALL.rec.onstop = function () {
        if (!CALL.chunks.length) { callMarkRecording(false, "未录到声音"); return; }
        CALL.lastBlob = new Blob(CALL.chunks, { type: CALL.rec.mimeType || "audio/webm" });
        callMarkRecording(false, "录音已生成");
        if (!CALL.saved) {
          CALL.saved = true;
          callUpload(CALL.lastBlob, CALL.endedMs || (Date.now() - (CALL.startedAt || Date.now())));
        }
      };
      CALL.rec.start(1000);
      callMarkRecording(true, "录音中");
      setTimeout(function () { if (CALL.active) callSetStatus("通话中 · 免提"); }, 900);
    } catch (e) {
      var _secure = (window.isSecureContext !== false);
      var _hasMicApi = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
      if (!_secure || !_hasMicApi) {
        // 局域网 http 地址不是安全上下文，浏览器直接不暴露 getUserMedia。
        // 这不是权限开关坏了，也不是程序坏了；通话保留“只听它说”，并把原因说清楚。
        callMarkRecording(false, "未开麦克风（局域网 http）");
        callSetStatus("通话中 · 只能听它说");
        if (typeof micUnavailableTip === "function") {
          micUnavailableTip("当前是局域网 http 地址，浏览器不给麦克风。想通话录音/免提对话，请用配对页里的 https 隧道码重新打开；局域网只能聊天和听它说。");
        }
      } else {
        callMarkRecording(false, "未开麦克风");
        callSetStatus("通话中 · 只能听它说");
        if (window.robotShowBracket) window.robotShowBracket("（麦克风没开，通话录音也不会完整）", 5000);
      }
    }
  }
  if (callBtn) callBtn.addEventListener("click", function (e) {
    e.preventDefault(); e.stopPropagation();
    if (CALL.active) callHangup(); else callStart();
  });
  if (callHangBtn) callHangBtn.addEventListener("click", function (e) {
    e.preventDefault(); e.stopPropagation(); callHangup();
  });
  // 免提：和外面那个「免提常听」是同一个开关，只是通话界面上也放一个（微信也是这么放的）
  if (callSpeakerBtn) callSpeakerBtn.addEventListener("click", function (e) {
    e.preventDefault(); e.stopPropagation();
    if (typeof toggleHandsFree === "function") toggleHandsFree();
    setTimeout(function () {
      var on = !!(typeof hf !== "undefined" && hf && hf.on);
      callSpeakerBtn.classList.toggle("on", on);
      callSpeakerBtn.setAttribute("aria-pressed", on ? "true" : "false");
    }, 80);
  });
  if (callMuteBtn) callMuteBtn.addEventListener("click", function (e) {
    e.preventDefault(); e.stopPropagation();
    if (!CALL.mic) return;
    var on = CALL.mic.getAudioTracks().some(function (t) { return t.enabled; });
    CALL.mic.getAudioTracks().forEach(function (t) { t.enabled = !on; });
    callMuteBtn.classList.toggle("on", on);
    var ml = document.getElementById("callMuteLabel");
    if (ml) ml.textContent = on ? "取消静音" : "静音";
  });

  // ---- 对外接口 ----
  // 情绪层：后端每条消息的情绪 + 强度。会把临时反应清掉（新消息优先）。
  function robotMood(expr, force, intensity) {
    if (!robotMode) return;
    var e = expr || "calm";
    if (!MOODS[e]) e = "calm";
    base = e;
    baseI = typeof intensity === "number" ? clamp(intensity, 0, 1) : 0;
    react = null; reactUntil = 0;
    if (drift) drift = null;
    retarget(force === true);
    robotStartEyes();
    robotRenderVisual();
  }
  // 行为层：临时表情（被戳 / 被摸 / 打字中）。holdMs 到期自己回情绪脸；不传就一直留着。
  function robotSetMood(expr, holdMs) {
    if (!robotMode) return;
    var e = expr || "calm";
    react = MOODS[e] ? e : "calm";
    reactUntil = holdMs ? performance.now() + holdMs : 0;
    retarget();
    robotStartEyes();
    robotRenderVisual();
  }
  // 行为层：在干嘛。listening/talking 时情绪脸保留（开心地说话还是开心），thinking 走思考脸。
  function robotActivity(act) {
    if (activity === act) return;
    activity = act;
    talk.on = (act === "talking");
    if (act !== "idle" && drift) markActivity();      // 睡着时有人来搭话：先惊醒
    if (act === "listening") S_HEAD.v.hy -= 16;
    retarget();
  }
  // 一句话说完：眨个眼、轻点一下头（眨眼爱落在句子边界）
  function robotSentenceEnd() {
    if (!robotMode || robotMode.hidden) return;
    startBlink();
    if (!isStill()) { S_HEAD.v.hy += 75; S_HEAD.v.sy -= 0.9; }
  }
  // 撞一下：挤压回弹（戳 = 压扁再弹起来；开心 = 弹一下）
  function robotImpact(kind) {
    if (!robotMode || isStill()) return;
    if (kind === "happy") { S_HEAD.v.sy += 1.5; S_HEAD.v.sx -= 1.2; }
    else { S_HEAD.v.sx += 1.7; S_HEAD.v.sy -= 1.7; }
  }
  window.robotMood = robotMood;
  window.robotSetMood = robotSetMood;
  window.robotSetActivity = robotActivity;
  window.robotSentenceEnd = robotSentenceEnd;
  window.robotImpact = robotImpact;
  window.robotPlayClip = playClip;
  window.robotDebugIdle = function (sec) { idle.since = performance.now() - sec * 1000; };   // 测试用：假装已待机 N 秒
  window.robotStartEyes = robotStartEyes;
  window.robotStopEyes = robotStopEyes;
  window.robotGaze = function (x, y) { gazePointer = (x === null) ? null : { x: x, y: y }; pointerHold = 1.5; };
  // 给测试用：读当前内部状态
  window.robotDebug = function () {
    return { mood: curName, base: base, activity: activity, react: react, drift: drift,
      blink: +blink.b.toFixed(3), phase: blink.phase, next: +blink.next.toFixed(2),
      th: +S_FACE.x.th.toFixed(2), bh: +S_FACE.x.bh.toFixed(2), wk: +S_FACE.x.wk.toFixed(2), po: +S_FACE.x.po.toFixed(2),
      gx: +S_GAZE.x.gx.toFixed(2), gy: +S_GAZE.x.gy.toFixed(2), tx: +S_GAZE.t.gx.toFixed(2), ty: +S_GAZE.t.gy.toFixed(2),
      hx: +S_HEAD.x.hx.toFixed(2), hy: +S_HEAD.x.hy.toFixed(2), rot: +S_HEAD.x.rot.toFixed(2), sx: +S_HEAD.x.sx.toFixed(3), sy: +S_HEAD.x.sy.toFixed(3),
      dL: document.getElementById("ballL").getAttribute("d"), dR: document.getElementById("ballR").getAttribute("d") };
  };

  // 显示一条括号动作（bracket 自带括号）。对话里的动作状态要一直留到下一句，
  // 只有提示类消息才传 holdMs 自动淡出——之前默认 4 秒，用户会以为“状态没了”。
  function robotShowBracket(text, holdMs) {
    if (!robotBracket || !text) return;
    robotBracket.textContent = text;
    robotBracket.classList.add("show");
    clearTimeout(robotBracketTimer);
    if (holdMs && holdMs > 0) {
      robotBracketTimer = setTimeout(function () {
        robotBracket.classList.remove("show");
      }, holdMs);
    }
  }
  window.robotShowBracket = robotShowBracket;
  var robotPrevAutoPlay = null;   // 进形态前的播报状态，退出时恢复（不改用户持久设置）
  function openRobot() {
    if (!robotMode) return;
    robotMode.hidden = false;
    unlockAudio();
    robotMood(faceExpr);
    // 形象层：启用形象包时自动播 idle；没有包就用眼睛/头像（按上次选择）
    robotSetOrient(ROBOT_ORIENT_LAND, true);   // 先把上次选的方向摆好，免得进来先竖一下再横过去
    try {
      robotLoadPack().then(function () {
        robotPollAction();
        robotCycleStart();                        // 闲着就自己轮着演，别死盯一段
        if (!robotPackTimer) robotPackTimer = setInterval(robotPollAction, 6000);
      });
    } catch (e) {}
    // 真全屏：把浏览器地址栏/标题栏藏掉，只留机器人。失败也不影响（内嵌网页本来就不能全屏）
    try {
      var el = document.documentElement;
      if (el.requestFullscreen) el.requestFullscreen().catch(function () {});
      else if (el.webkitRequestFullscreen) el.webkitRequestFullscreen();
      if (screen.orientation && screen.orientation.lock) {
        try { screen.orientation.lock("portrait").catch(function () {}); } catch (e) {}
      }
    } catch (e) {}
    // 机器人形态必须能"说话"：临时强制开自动播报，退出时恢复原状
    robotPrevAutoPlay = state.autoPlay;
    if (!state.autoPlay) {
      state.autoPlay = true;
      if (typeof syncAutoPlayBtn === "function") syncAutoPlayBtn();
    }
    // 刚进来闪一次提示（双击退出），几秒后自己消失，保持全黑干净
    if (typeof robotFlashExit === "function") robotFlashExit();
    robotAskTilt();   // 顺手申请陀螺仪权限（iOS 要在点击手势里要）
    // 进机器人形态就自动开免提；非安全上下文(http)时 getUserMedia 不可用，给一句人话
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (window.robotShowBracket) window.robotShowBracket("（要用麦克风，请走 https 地址）", 6000);
    } else if (handsFreeBtn && !hf.on && typeof toggleHandsFree === "function") {
      toggleHandsFree();
    }
  }
  function closeRobot() {
    if (!robotMode) return;
    // 通话中直接退出机器人形态，也要把录音和麦克风收干净（不能留后台录音）
    if (typeof CALL !== "undefined" && CALL.active) {
      CALL.active = false;
      if (CALL.stateTimer) { clearInterval(CALL.stateTimer); CALL.stateTimer = 0; }
      callStatePost("end");
      if (CALL.timer) { clearInterval(CALL.timer); CALL.timer = 0; }
      if (callChrome) callChrome.hidden = true;
      document.body.classList.remove("call-active");
      try { if (CALL.rec && CALL.rec.state !== "inactive") CALL.rec.stop(); } catch (e) {}
      try { if (CALL.mic) CALL.mic.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
      CALL.mic = null; CALL.micSrc = null;
      if (CALL.prevSkin) { var _prevSkin = CALL.prevSkin; CALL.prevSkin = null; if (typeof robotSetSkin === "function") robotSetSkin(_prevSkin, true); }
    }
    robotMode.hidden = true;
    // 2026-12-06：退出时把浮层全收干净，下次进来是纯黑的脸，不带按钮
    clearTimeout(robotHintTimer);
    ["robotExit", "robotHint", "robotSkins"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.classList.remove("show");
    });
    if (window.robotStopEyes) window.robotStopEyes();
    if (robotPackTimer) { clearInterval(robotPackTimer); robotPackTimer = 0; }
    robotCycleStop();
    if (robotPackVids.length) robotPackHideAll();
    if (robotPackStill) robotPackStill.hidden = true;
    if (robotAvatarFace) robotAvatarFace.hidden = true;
    // 退出全屏
    try {
      if (document.fullscreenElement && document.exitFullscreen) document.exitFullscreen();
      else if (document.webkitFullscreenElement && document.webkitExitFullscreen) document.webkitExitFullscreen();
    } catch (e) {}
    // 恢复进形态前的播报设置
    if (robotPrevAutoPlay !== null) {
      state.autoPlay = robotPrevAutoPlay;
      robotPrevAutoPlay = null;
      if (typeof syncAutoPlayBtn === "function") syncAutoPlayBtn();
    }
    // 退出机器人形态就关掉免提，避免后台一直收音
    if (hf.on && typeof toggleHandsFree === "function") toggleHandsFree();
  }
  window.robotMood = robotMood;
  var robotHintTimer = null;
  function robotFlashExit() {
    // 点一下屏幕：浮出退出按钮 + 提示 + 形象切换，几秒后自动藏回去，保持全黑干净。
    // 2026-12-06：形象切换（自动/头像/眼睛）也归进来——平时不挂，碰一下才出来。
    var rx = document.getElementById("robotExit");
    var hint = document.getElementById("robotHint");
    var skins = document.getElementById("robotSkins");
    if (rx) rx.classList.add("show");
    if (hint) hint.classList.add("show");
    if (skins) skins.classList.add("show");
    clearTimeout(robotHintTimer);
    robotHintTimer = setTimeout(function () {
      if (rx) rx.classList.remove("show");
      if (hint) hint.classList.remove("show");
      if (skins) skins.classList.remove("show");
    }, 3000);
  }
  // 互动（2026-11-28 重做）：手指 / 鼠标带视线、手机倾斜带视线、戳一下、长按摸头。
  // 这些只改「行为层」的输入（视线目标、临时反应、弹簧冲量），脸怎么动由引擎算。
  function bindRobotGaze() {
    var face = document.getElementById("robotFace");
    if (!face || face.__gazeBound) return;
    face.__gazeBound = true;
    var lastPoke = 0, pokeCount = 0, petTimer = 0, petting = false;

    function robotOn() { return robotMode && !robotMode.hidden; }
    face.addEventListener("pointermove", function (e) {
      if (!robotOn()) return;
      var r = face.getBoundingClientRect();
      var nx = clamp((e.clientX - (r.left + r.width / 2)) / (r.width / 2), -1, 1);
      var ny = clamp((e.clientY - (r.top + r.height / 2)) / (r.height / 2), -1, 1);
      gazePointer = { x: nx * 9, y: ny * 6 };
      pointerHold = 1.5;
      markActivity();
    });
    face.addEventListener("pointerleave", function () { gazePointer = null; });
    face.addEventListener("pointerdown", function (e) {
      // 眼睛是互动区：别让戳眼睛触发外层的「双击退出」
      e.stopPropagation();
      if (!robotOn()) return;
      markActivity();
      robotFlashExit();          // 戳一下脸＝把形象按钮叫出来，3 秒不理它自己收
      // iOS 有时候不放行首次自动播放：借这一次真实点击再叫它播一下，稳一点
      robotPackPlay();
      clearTimeout(petTimer);
      // 按住不松 = 摸头：开心地眯起来
      petTimer = setTimeout(function () {
        petting = true;
        robotSetMood("happy");
        robotImpact("happy");
      }, 550);
    });
    function endPress(e, cancelled) {
      clearTimeout(petTimer);
      if (petting) {
        petting = false;
        robotMood(faceExpr, true, faceIntensity);
        return;
      }
      if (cancelled || !robotOn()) return;
      // 戳：一下 = 被吓一跳（压扁再弹起来）；连戳 3 次以上翻脸
      var now = Date.now();
      pokeCount = (now - lastPoke < 700) ? pokeCount + 1 : 1;
      lastPoke = now;
      robotImpact("poke");
      startBlink();
      if (pokeCount >= 3) {
        robotSetMood(Math.random() < 0.5 ? "angry" : "wink", 1800);
        if (window.robotShowBracket) window.robotShowBracket(pokeCount >= 5 ? "（别戳了！）" : "（干嘛呀）", 1800);
        pokeCount = 0;
      } else {
        robotSetMood("surprised", 700);
      }
    }
    face.addEventListener("pointerup", function (e) { endPress(e, false); });
    face.addEventListener("pointercancel", function (e) { endPress(e, true); });

    // 手机倾斜 → 视线（iOS 13+ 要在用户手势里申请权限，openRobot 里做）
    if (window.DeviceOrientationEvent) {
      window.addEventListener("deviceorientation", function (e) {
        if (!robotOn() || e.gamma === null || e.gamma === undefined) return;
        if (tilt.g0 === null) { tilt.g0 = e.gamma; tilt.b0 = e.beta || 0; }
        tilt.x = clamp((e.gamma - tilt.g0) * 0.22, -9, 9);
        tilt.y = clamp((e.beta - tilt.b0) * 0.18, -6, 6);
      });
    }
  }
  // iOS：陀螺仪权限必须点一下才能要。在打开机器人形态的那次点击里顺手申请，失败就算了。
  function robotAskTilt() {
    tilt.g0 = null;
    try {
      if (window.DeviceOrientationEvent && typeof window.DeviceOrientationEvent.requestPermission === "function") {
        DeviceOrientationEvent.requestPermission().catch(function () {});
      }
    } catch (err) {}
  }


  window.initRobotMode = function () {
    var rb = document.getElementById("robotBtn");
    var rx = document.getElementById("robotExit");
    if (rb) rb.addEventListener("click", openRobot);
    if (rx) rx.addEventListener("click", function (e) { e.stopPropagation(); closeRobot(); });

    // 2026-11-27 互动反馈：瞳孔跟随手指/鼠标 + 戳一戳有反应。
    bindRobotGaze();

    // 点屏幕：单击浮出退出按钮；双击（350ms 内两次）直接退出回聊天。
    // 用 pointerdown 而非 click——手机浏览器 click 有约 300ms 延迟，双击会发两次单击。
    var lastTap = 0;
    if (robotMode) {
      robotMode.addEventListener("pointerdown", function (e) {
        // 点的是退出按钮就不算点屏幕（它自己 stopPropagation 了，这里再判一次更稳）
        if (e.target.closest && e.target.closest(".robot-exit")) return;
        var now = Date.now();
        if (now - lastTap < 350) {
          clearTimeout(robotHintTimer);
          lastTap = 0;
          closeRobot();
          return;
        }
        lastTap = now;
        // 单击先不急着浮按钮，等看有没有第二下
        setTimeout(function () {
          if (lastTap && Date.now() - lastTap >= 340 && robotMode && !robotMode.hidden) robotFlashExit();
        }, 360);
      });
    }
  };

  window.refreshBotAvatar = function () {
    // 顶栏那个头像不是 <img data-bot-avatar>，得整块重画：
    // 否则清掉自定义头像 / 换性别之后，顶栏还挂着旧图（2026-11-22）
    var head = document.querySelector(".pet-avatar");
    if (head) paintBotAvatar(head);
    document.querySelectorAll("[data-bot-avatar]").forEach(function (img) {
      // K669：上传了 bot_avatar 就全站用这一张，别再退回系统默认
      img.src = (botProfile.avatar || botAvatarPath(faceExpr));
    });
    // 顶栏那个 #topAvatar 也得跟着换（2026-11-22：只改 pet.look 时它一直是旧图）
    try { paintTopAvatar(); } catch (e) { /* 顶栏可能还没建出来 */ }
  };

  var userProfile = { nickname: "", avatar: "" };
  var botProfile = { nickname: "", avatar: "" };           // key -> value
  var prefsSchema = null;

  /* ---------- 字体：目录、下拉、上传（2026-12-02 主人要求） ---------- */
  var FONT_BUILTINS_FALLBACK = [
    { id: "zmx", label: "细笔行书（Zhi Mang Xing）", family: "Zhi Mang Xing", builtin: true },
    { id: "msz", label: "粗笔手写（Ma Shan Zheng）", family: "Ma Shan Zheng", builtin: true },
    { id: "wenkai", label: "文楷（LXGW WenKai）", family: "WenKai", builtin: true },
    { id: "kaiti", label: "楷体（系统自带）", family: "KaiTi", builtin: true }
  ];
  var fontCatalog = { loaded: false, loading: null, fonts: [], custom: [], limits: {} };

  function loadFontCatalog(force) {
    if (fontCatalog.loaded && !force) return Promise.resolve(fontCatalog);
    if (fontCatalog.loading && !force) return fontCatalog.loading;
    fontCatalog.loading = api("/api/fonts").then(function (d) {
      if (d && Array.isArray(d.fonts)) {
        fontCatalog.fonts = d.fonts;
        fontCatalog.custom = d.custom || d.fonts.filter(function (f) { return !f.builtin; });
        fontCatalog.limits = d.limits || {};
        fontCatalog.loaded = true;
        if (window.DeskPetFontRuntime) {
          window.DeskPetFontRuntime.setPrefs(prefs || {}, fontCatalog.fonts);
        }
      }
      return fontCatalog;
    }).catch(function () { return fontCatalog; }).then(function (r) {
      fontCatalog.loading = null;
      return r;
    });
    return fontCatalog.loading;
  }

  function fontList() {
    return (fontCatalog.fonts && fontCatalog.fonts.length) ? fontCatalog.fonts : FONT_BUILTINS_FALLBACK;
  }

  function makeFontOption(sel, value, label) {
    var op = document.createElement("option");
    op.value = String(value);
    op.textContent = String(label);
    sel.appendChild(op);
    return op;
  }

  function fillFontSelect(sel, it) {
    var current = String(pref(it.key, it.default) || "");
    makeFontOption(sel, "", "默认系统字体（不替换）");
    var builtin = fontList().filter(function (f) { return f.builtin !== false; });
    var custom = fontList().filter(function (f) { return f.builtin === false; });
    if (builtin.length) {
      var g1 = document.createElement("optgroup"); g1.label = "内置手写";
      builtin.forEach(function (f) { makeFontOption(g1, f.id, f.label || f.id); });
      sel.appendChild(g1);
    }
    if (custom.length) {
      var g2 = document.createElement("optgroup"); g2.label = "我上传的";
      custom.forEach(function (f) { makeFontOption(g2, f.id, f.label || f.id); });
      sel.appendChild(g2);
    }
    // 设了一个已经删掉的字体：明确告诉用户，不要静默变成"跟随全局"
    var has = false;
    for (var i = 0; i < sel.options.length; i++) if (sel.options[i].value === current) has = true;
    if (current && !has) makeFontOption(sel, current, "这个字体已经不在了，请重选");
    sel.value = current;
  }

  function refreshFontPreviews() {
    var list = document.querySelectorAll("[data-font-preview]");
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      var key = el.getAttribute("data-font-preview");
      var id = String(pref(key, "") || "");
      var stack = "";
      try { stack = window.DeskPetFontRuntime ? window.DeskPetFontRuntime.stackFor(id) : ""; } catch (e) {}
      if (stack) {
        el.style.setProperty("font-family", stack, "important");
        el.classList.remove("default");
      } else {
        el.style.removeProperty("font-family");
        el.classList.add("default");
      }
    }
  }

  function authHeaders() {
    var h = {};
    if (state.accessToken) h["X-Access-Token"] = state.accessToken;
    return h;
  }

  function fontUploadBox(box) {
    var wrap = document.createElement("div");
    wrap.className = "font-upload-box";
    var title = document.createElement("div");
    title.className = "font-upload-title";
    title.textContent = "我上传的字体";
    wrap.appendChild(title);

    var note = document.createElement("div");
    note.className = "font-upload-note";
    note.textContent = "支持 .ttf / .otf / .woff / .woff2，单个最多 30MB，推荐 .woff2。上传后出现在上面的下拉里；文件只存这台电脑，不上传云端。";
    wrap.appendChild(note);

    var help = document.createElement("details");
    help.className = "font-upload-help";
    var sum = document.createElement("summary");
    sum.textContent = "怎么上传、支持什么格式？";
    help.appendChild(sum);
    var ul = document.createElement("ul");
    [
      "点下面「选择字体文件」，选本机的字体；传完在上面的下拉里选它。",
      "支持 .ttf / .otf / .woff / .woff2，单个不超过 30MB；推荐 .woff2，体积最小、打开最快。",
      ".ttc 是字体集合，不支持；请在字体工具里导出单个字重再传。",
      "Windows 已安装的字体一般在 C:\\Windows\\Fonts 里找对应文件；网上下载的字体请自己确认授权，只给本机用。"
    ].forEach(function (t) {
      var li = document.createElement("li");
      li.textContent = t;
      ul.appendChild(li);
    });
    help.appendChild(ul);
    wrap.appendChild(help);

    var input = document.createElement("input");
    input.type = "file";
    input.accept = ".ttf,.otf,.woff,.woff2,font/ttf,font/otf,font/woff,font/woff2";
    input.hidden = true;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "model-key-btn font-upload-btn";
    btn.textContent = "选择字体文件";
    btn.addEventListener("click", function () { input.click(); });
    var status = document.createElement("div");
    status.className = "font-upload-status";
    status.textContent = "";

    function upload(file) {
      if (!file) return;
      status.textContent = "正在上传 " + file.name + " …";
      btn.disabled = true;
      var fd = new FormData();
      fd.append("file", file);
      fetch("/api/fonts/upload", { method: "POST", headers: authHeaders(), body: fd })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (d) {
            if (!res.ok) throw new Error(d.detail || ("HTTP " + res.status));
            return d;
          });
        })
        .then(function (d) {
          status.textContent = (d && d.message) || "上传好了";
          alert(status.textContent);
          return loadFontCatalog(true).then(function () {
            if (prefsSchema) renderPrefs(prefsSchema);
          });
        })
        .catch(function (err) {
          btn.disabled = false;
          status.textContent = "没传上：" + ((err && err.message) || "检查文件格式");
        });
    }
    input.addEventListener("change", function () {
      upload(input.files && input.files[0]);
      input.value = "";
    });

    var bar = document.createElement("div");
    bar.className = "font-upload-bar";
    bar.appendChild(btn);
    bar.appendChild(input);
    wrap.appendChild(bar);
    wrap.appendChild(status);

    var mine = document.createElement("div");
    mine.className = "font-mine-list";
    var custom = fontCatalog.custom || [];
    if (!custom.length) {
      var empty = document.createElement("div");
      empty.className = "font-mine-empty";
      empty.textContent = "还没上传过字体。";
      mine.appendChild(empty);
    } else {
      custom.forEach(function (f) {
        var line = document.createElement("div");
        line.className = "font-mine-row";
        var name = document.createElement("span");
        name.className = "font-mine-name";
        name.textContent = (f.label || f.id) + "（" + String(f.format || "").toUpperCase() + "）";
        var del = document.createElement("button");
        del.type = "button";
        del.className = "font-mine-del";
        del.textContent = "删除";
        del.addEventListener("click", function () {
          if (!confirm("删掉「" + (f.label || f.id) + "」？如果正在用它，会恢复成系统字体。")) return;
          del.disabled = true;
          fetch("/api/fonts/" + encodeURIComponent(f.id), { method: "DELETE", headers: authHeaders() })
            .then(function (res) { return res.json().catch(function () { return {}; }).then(function (d) {
              if (!res.ok) throw new Error(d.detail || ("HTTP " + res.status));
              return d;
            }); })
            .then(function (d) {
              if (d.values) {
                prefs = d.values;
                savePrefsCache(prefs);
                if (window.DeskPetFontRuntime) window.DeskPetFontRuntime.setPrefs(prefs, fontCatalog.fonts);
              }
              return loadFontCatalog(true);
            })
            .then(function () {
              if (prefsSchema) renderPrefs(prefsSchema);
            })
            .catch(function (err) { del.disabled = false; alert("删不掉：" + ((err && err.message) || "")); });
        });
        line.appendChild(name); line.appendChild(del);
        mine.appendChild(line);
      });
    }
    wrap.appendChild(mine);
    box.appendChild(wrap);
  }

  function pref(key, dflt) {
    var v = prefs[key];
    return (v === undefined || v === null) ? dflt : v;
  }

  // ── 背景（2026-12-02）：聊天窗口 / 朋友圈分别上传，图片只存本机 ──
  var bgCatalog = { loaded: false, loading: null, values: {}, urls: {}, backgrounds: [], limits: {}, _failed: false };

  function loadBackgroundCatalog(force) {
    if (bgCatalog.loaded && !force) return Promise.resolve(bgCatalog);
    if (bgCatalog.loading && !force) return bgCatalog.loading;
    if (force) bgCatalog._failed = false;
    bgCatalog.loading = api("/api/backgrounds").then(function (d) {
      if (d) {
        bgCatalog.values = d.values || {};
        bgCatalog.urls = d.urls || {};
        bgCatalog.backgrounds = d.backgrounds || [];
        bgCatalog.limits = d.limits || {};
        bgCatalog.loaded = true;
        bgCatalog._failed = false;
        if (window.DeskPetBackgroundRuntime) {
          if (window.DeskPetBackgroundRuntime.setPayload) window.DeskPetBackgroundRuntime.setPayload(d);
          else window.DeskPetBackgroundRuntime.setData(bgCatalog.values, bgCatalog.urls);
        }
      }
      return bgCatalog;
    }).catch(function () { bgCatalog._failed = true; return bgCatalog; }).then(function (r) {
      bgCatalog.loading = null;
      return r;
    });
    return bgCatalog.loading;
  }

  function backgroundSlot(key) {
    var id = String(pref(key, "") || bgCatalog.values[key] || "");
    var url = bgCatalog.urls[key] || "";
    return { id: id, url: url };
  }

  function backgroundRow(it) {
    var wrap = document.createElement("div");
    wrap.className = "bg-slot";

    var prev = document.createElement("div");
    prev.className = "bg-preview";
    var empty = document.createElement("span");
    empty.className = "bg-preview-empty";
    empty.textContent = "还没有设置背景";
    prev.appendChild(empty);

    var status = document.createElement("div");
    status.className = "bg-status";
    status.textContent = "正在读取背景…";

    var actions = document.createElement("div");
    actions.className = "bg-actions";
    var input = document.createElement("input");
    input.type = "file";
    input.accept = "image/jpeg,image/png,image/webp";
    input.hidden = true;
    var up = document.createElement("button");
    up.type = "button";
    up.className = "model-key-btn bg-upload-btn";
    up.textContent = "上传图片";
    var del = document.createElement("button");
    del.type = "button";
    del.className = "ghost-btn bg-remove-btn";
    del.textContent = "移除背景";
    del.hidden = true;
    actions.appendChild(up);
    actions.appendChild(del);
    actions.appendChild(input);

    var note = document.createElement("div");
    note.className = "bg-note";
    note.textContent = "支持 JPG / PNG / WebP，最大 15MB；图片自动铺满窗口，不拉伸。文件只存这台电脑，不上传云端。";

    wrap.appendChild(prev);
    wrap.appendChild(status);
    wrap.appendChild(actions);
    wrap.appendChild(note);
    return { wrap: wrap, input: input, up: up, del: del, status: status, prev: prev, empty: empty };
  }

  function mountBackgroundRow(parts, it) {
    function paint() {
      var slot = backgroundSlot(it.key);
      if (!bgCatalog.loaded) {
        parts.status.textContent = bgCatalog._failed ? "背景设置暂时读不到，重开设置再试。" : "正在读取背景…";
        return;
      }
      if (slot.url) {
        parts.prev.style.backgroundImage = 'url("' + slot.url + '")';
        parts.empty.hidden = true;
        parts.del.hidden = false;
        parts.status.textContent = "已设置。图片会按窗口大小自动铺满。";
      } else {
        parts.prev.style.backgroundImage = "";
        parts.empty.hidden = false;
        parts.del.hidden = true;
        parts.status.textContent = "未设置，保持原来的底色。";
      }
    }

    function applyResponse(d, fallbackMsg) {
      if (d && d.values) {
        // K669 修：以前直接 prefs = d.values，可背景接口的 values 只有 background.* 两项，
        // 会把内存里的 pet.gender / pet.look 全冲掉 → 头像和背景当场换回男生。这里改成只合并背景键。
        if (!prefs) prefs = {};
        Object.keys(d.values).forEach(function (k) { prefs[k] = d.values[k]; });
        savePrefsCache(prefs);
      }
      if (d) {
        bgCatalog.values = d.values || bgCatalog.values || {};
        bgCatalog.urls = d.urls || bgCatalog.urls || {};
        bgCatalog.backgrounds = d.backgrounds || bgCatalog.backgrounds || [];
        bgCatalog.loaded = true;
        if (window.DeskPetBackgroundRuntime) {
          if (window.DeskPetBackgroundRuntime.setPayload) window.DeskPetBackgroundRuntime.setPayload(d);
          else window.DeskPetBackgroundRuntime.setData(bgCatalog.values, bgCatalog.urls);
        }
      }
      // K669：背景是全站一张——通知壳、另一个 iframe 和其它窗口立刻跟着换
      try { localStorage.setItem("deskpet.identity.ping", String(Date.now()) + ":" + Math.random().toString(36).slice(2, 7)); } catch (e) {}
      try { if (window.PET && window.PET.refresh) window.PET.refresh(true); } catch (e) {}
      paint();
      parts.status.textContent = fallbackMsg || "背景换好了。";
    }

    function upload(file) {
      if (!file) return;
      parts.up.disabled = true;
      parts.status.textContent = "正在上传 " + file.name + " …";
      var fd = new FormData();
      fd.append("file", file);
      fd.append("slot", it.slot || "");
      fetch("/api/backgrounds/upload", { method: "POST", headers: authHeaders(), body: fd })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (d) {
            if (!res.ok) throw new Error(d.detail || ("HTTP " + res.status));
            return d;
          });
        })
        .then(function (d) {
          parts.up.disabled = false;
          applyResponse(d, d && d.message);
        })
        .catch(function (err) {
          parts.up.disabled = false;
          parts.status.textContent = "没传上：" + ((err && err.message) || "检查图片格式");
        });
    }

    parts.up.addEventListener("click", function () { parts.input.click(); });
    parts.input.addEventListener("change", function () {
      upload(parts.input.files && parts.input.files[0]);
      parts.input.value = "";
    });
    parts.del.addEventListener("click", function () {
      var slot = backgroundSlot(it.key);
      if (!slot.id) { paint(); return; }
      if (!confirm("移除这张背景？移除后回到原来的底色。")) return;
      parts.del.disabled = true;
      parts.status.textContent = "正在移除…";
      fetch("/api/backgrounds/" + encodeURIComponent(slot.id), { method: "DELETE", headers: authHeaders() })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (d) {
            if (!res.ok) throw new Error(d.detail || ("HTTP " + res.status));
            return d;
          });
        })
        .then(function (d) { parts.del.disabled = false; applyResponse(d, "背景已移除。"); })
        .catch(function (err) {
          parts.del.disabled = false;
          parts.status.textContent = "移除失败：" + ((err && err.message) || "");
        });
    });

    paint();
  }

  function loadProfile() {
    return api("/api/settings/profile").then(function (d) {
      userProfile.nickname = d.nickname || "";
      userProfile.avatar = d.avatar || "";
      botProfile.nickname = d.bot_nickname || "";
      botProfile.avatar = d.bot_avatar || "";
      repaintUserAvatars();
      repaintBotAvatars();
      applyBotName();
    }).catch(function () {});
  }

  // 把当前所有"我的消息"的头像重画一遍（换头像 / 刷新页面后补画都用它）
  // 头像一律用图片（2026-11-19）：没有自定义图就用内置 PNG。
  // 绝不再拿名字首字顶着——用户看到"头像里是个字"就是这么来的。
  // 头像容错（2026-11-21，C4）：图片加不出来的三种情况都兜住
  // ① 404/解码失败 → onerror ② 没有 error 但 naturalWidth 一直是 0（SW 缓存的坏条目）
  // ③ 切回页面时代码已经跑完、图还是空的 → 可见性变化时自愈
  function makeAvatarImg(src, fallback, alt) {
    // 回退链：表情图 → 本年龄段主图 → 青少年主图 → 通用图（都不行就退内置图，绝不留空框）
    var own = (src || "").replace(/-(happy|low|calm|tired|think|surprised)\.png$/i, ".png");
    var first = own.replace(/-(2|3)\.png$/i, ".png");   // 别的形象还没有就退回形象一
    var img = document.createElement("img");
    img.className = "avatar-img";
    img.alt = alt || "";
    img.decoding = "async";
    var queue = [];
    if (own && own !== src) queue.push(own);
    if (first && first !== own) queue.push(first);
    function retry() {
      while (queue.length) {
        var next = queue.shift();
        if (next) { img.src = next; return; }
      }
      img.classList.add("avatar-fb");
      if (img.src.indexOf(fallback) < 0) img.src = fallback;
    }
    img.onerror = retry;
    img.src = src;
    setTimeout(function () {
      if (img.complete && img.naturalWidth === 0) retry();
    }, 1500);
    return img;
  }

  function healAvatars() {
    var list = document.querySelectorAll(".avatar-img");
    for (var i = 0; i < list.length; i++) {
      var im = list[i];
      if (im.complete && im.naturalWidth === 0) {
        var isUser = !!(im.closest && im.closest(".msg.user"));
        im.src = (isUser ? (userProfile.avatar || AVATAR_USER) : (botProfile.avatar || botAvatarPath()))
                 + "?r=" + Date.now();
      }
    }
  }
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) setTimeout(healAvatars, 300);
  });

  function paintAvatar(el) {
    el.innerHTML = "";
    el.classList.remove("assistant-on");
    el.appendChild(makeAvatarImg(userProfile.avatar || AVATAR_USER, AVATAR_USER, userProfile.nickname));
    el.title = userProfile.nickname || "";
  }

  function repaintUserAvatars() {
    var list = document.querySelectorAll(".msg.user .avatar");
    for (var i = 0; i < list.length; i++) paintAvatar(list[i]);
    // 2026-12-07（主人：头像换了，对话里还是旧的）：
    // "我的头像"不止出现在气泡旁——顶栏、设置预览、通话界面用的都是同一张。
    // 换头像就一处改、处处跟，别再各画各的。
    try { paintTopAvatar(); } catch (e) {}
  }

  /* 跨页面同步：房间壳把设置抽屉和聊天页各装了一个 iframe（同一个 index.html），
     抽屉里换了头像，聊天页那份 userProfile 还是旧的 —— 这就是"明明换了却还显示旧头像"。
     改完发一条消息给父窗口，壳再转给两个内页，各自由重读资料。 */
  function notifyProfileChange() {
    var msg = { type: "deskpet:profile", at: Date.now() };
    try { if (window.parent && window.parent !== window) window.parent.postMessage(msg, "*"); } catch (e) {}
    try { if (window.top && window.top !== window) window.top.postMessage(msg, "*"); } catch (e) {}
    // K669：同源其它窗口（迷你窗/桌宠窗/手机页）靠 storage 事件同步
    try { localStorage.setItem("deskpet.identity.ping", String(Date.now()) + ":" + Math.random().toString(36).slice(2, 7)); } catch (e) {}
    try { if (window.PET && window.PET.refresh) window.PET.refresh(true); } catch (e) {}
  }
  window.addEventListener("message", function (e) {
    var d = e && e.data;
    if (!d || d.type !== "deskpet:profile") return;
    loadProfile();
  });
  window.__deskpetReloadProfile = loadProfile;

  // 桌宠头像：同上，一律图片
  function paintBotAvatar(el) {
    el.innerHTML = "";
    el.classList.remove("assistant-on");
    // 性别未知（首次打开、缓存也没有）就先空着，等设置回来再画。
    // 空一个头像比先画个男头像再换要体面（2026-12-01）
    if (!prefsReady) return;
    el.appendChild(makeAvatarImg(botProfile.avatar || botAvatarPath(faceExpr), botAvatarPath(), botProfile.nickname));
    el.title = botProfile.nickname || "";
  }

  function repaintBotAvatars() {
    // assistant + proactive 都是小桌发的，都要跟着性别/表情重画。
    // 之前只选 .msg.assistant，漏掉主动消息 → 切换女生后那条还是男生头像（2026-11-23 bug）。
    var list = document.querySelectorAll(".msg.assistant .avatar, .msg.proactive .avatar");
    for (var i = 0; i < list.length; i++) paintBotAvatar(list[i]);
  }
  // 暴露给设置页：换长相/性别后要重画历史消息头像（2026-11-22）
  window.repaintBotAvatars = repaintBotAvatars;

  // 顶部头像：跟消息头像同一张图，绝不再用写死的"桌"字（2026-11-19）
  function paintTopAvatar() {
    var el = document.getElementById("topAvatar");
    if (!el) return;
    el.innerHTML = "";
    if (!prefsReady) return;      // 同上：性别没确定前不画，避免男头像一闪
    el.appendChild(makeAvatarImg(botProfile.avatar || botAvatarPath(faceExpr), botAvatarPath(), botProfile.nickname || "小桌"));
  }

  // 顶部名字跟着改
  function applyBotName() {
    var nm = (botProfile.nickname || "").trim() || "小桌";
    var el = document.querySelector(".pet-name");
    if (el) el.textContent = nm;
    var ph = document.getElementById("input");
    if (ph) ph.placeholder = "说点什么…";
    paintTopAvatar();
  }

  function loadPrefs() {
    loadProfile();
    return api("/api/settings").then(function (data) {
      prefsSchema = data;
      prefs = data.values || {};
      prefsReady = true;
      savePrefsCache(prefs);
      if (prefs["voice.autoplay"] !== undefined) {
        state.autoPlay = !!prefs["voice.autoplay"];
        if (autoPlayBtn) autoPlayBtn.classList.toggle("off", !state.autoPlay);
      }
      renderPrefs(data);
      var g = document.getElementById("genderSel");
      if (g) g.value = (prefs["pet.gender"] || "male");
      // 设置是异步到的：起页时头像已经按默认（男生）画过一次了，
      // 拿到真设置后必须重画，否则选了"女生"界面不变（2026-11-22 踩过）
      try {
        if (window.refreshBotAvatar) window.refreshBotAvatar();
        if (window.repaintBotAvatars) window.repaintBotAvatars();
      } catch (e) { /* 画不动就算了，别把设置面板拖垮 */ }
      try { window.updateEmptyState && window.updateEmptyState(); } catch (e) {}
    }).catch(function () {
      // 拿不到设置就按默认画，但必须把闸门放下，否则头像一直是空的
      prefsReady = true;
      try {
        if (window.refreshBotAvatar) window.refreshBotAvatar();
        if (window.repaintBotAvatars) window.repaintBotAvatars();
      } catch (e) {}
      try { window.updateEmptyState && window.updateEmptyState(); } catch (e) {}
    });
  }

  // 哪些模型支持"思考深度"：和后端 MODELS 保持一致
  var THINKING_MODELS = {
    "ark:doubao-seed-evolving": true,
    "ark:doubao-seed-2-1-pro-260915": true,
    "ark:doubao-seed-2-1-lite-260915": true,
    "ark:doubao-seed-2-1-turbo-260628": true,
    "ark:doubao-seed-2-1-pro-260628": true,
    "ark:doubao-seed-2-0-lite-260428LTS": true,
    "ark:doubao-seed-2-0-mini-260428LTS": true,
    "ark:doubao-seed-character-260628": true,
    "deepseek:deepseek-flash": true,
    "deepseek:deepseek-v4-pro": true,
    "glm:glm-5.3": false,
    "glm:glm-5.2": false,
    "glm:glm-5.1": false,
    "glm:glm-5-turbo": false,
    "glm:glm-5": false,
    "glm:glm-4.7": false,
    "glm:glm-4.7-flashx": false,
    "glm:glm-4.7-flash": false,
    "glm:glm-4.5-air": false,
    "glm:glm-4.5-airx": false,
    "glm:glm-4.5": false,
    "glm:glm-4-long": false,
    "glm:glm-4-flashx-250414": false,
    "glm:glm-4-flash-250414": false,
    "glm:glm-4-plus": false,
    "glm:glm-4-air-250414": false,
    "glm:glm-z1-air": false,
    "glm:glm-z1-airx": false,
    "glm:glm-z1-flashx": false,
    "glm:glm-z1-flash": false,
    "kimi:kimi-k3.1-pro": false,
    "kimi:kimi-k3.1-pro-highspeed": false,
    "kimi:kimi-k3": false,
    "kimi:kimi-k2.8-preview": false,
    "kimi:kimi-k2.7-code": false,
    "kimi:kimi-k2.7-code-highspeed": false,
    "kimi:kimi-k2.6": false,
    "qwen:qwen4-max": false,
    "qwen:qwen3.8-max": false,
    "qwen:qwen3.8-flash": false,
    "qwen:qwen3.7-max": false,
    "qwen:qwen3.7-plus": false,
    "qwen:qwen3.7-flash": false,
    "qwen:qwen3.6-plus": false,
    "qwen:qwen3.6-flash": false,
    "qwen:qwen3.5-plus": false,
    "qwen:qwen3.5-flash": false,
    "qwen:qwen-plus": false,
    "qwen:qwen-max": false,
    "qwen:qwen-flash": false,
    "qwen:qwen-long": false,
    "qwen:qwen-plus-character": false,
  };

  function currentModelSupportsThinking() {
    var cur = pref("llm.active", "ark:doubao-seed-character-260628");
    return THINKING_MODELS[cur] !== false;
  }

  // 自动学会的规矩：列出 teaching_log 里 applied 的条目，逐条撤销 / 一键清空。
  // 撤销后同步刷新上面的 textarea，让用户立刻看到规矩从「说法」里消失。
  function renderTeachingRules(box, ta) {
    var wasOpen = false;   // 撤销一条后重画，别把展开状态弄丢
    function paint() {
      fetch("/api/settings/teaching").then(function (r) { return r.json(); }).then(function (data) {
        var items = (data && data.items || []).filter(function (x) { return x.applied; });
        box.textContent = "";
        if (!items.length) return;
        // 默认收起来：规则多了以后不能一进设置就铺满一屏（用户 2026-11-30 明确要求）
        var fold = document.createElement("details");
        fold.className = "pref-teach-fold";
        fold.open = wasOpen;
        var sum = document.createElement("summary");
        sum.className = "pref-teach-summary";
        sum.textContent = "聊天里自动学会的规矩（" + items.length + " 条，点开查看 / 撤销）";
        fold.appendChild(sum);
        var inner = document.createElement("div");
        inner.className = "pref-teach-inner";
        fold.addEventListener("toggle", function () { wasOpen = fold.open; });
        items.forEach(function (it) {
          var line = document.createElement("div");
          line.className = "pref-teach-item";
          var txt = document.createElement("span");
          txt.textContent = it.rule || it.raw || "";
          txt.title = it.raw || "";
          var btn = document.createElement("button");
          btn.type = "button";
          btn.className = "pref-teach-del";
          btn.textContent = "撤销";
          btn.addEventListener("click", function () {
            fetch("/api/settings/teaching/revoke", {
              method: "POST", headers: reqHeaders(),
              body: JSON.stringify({ id: it.id })
            }).then(function (r) { return r.json(); }).then(function () {
              // 同步刷新 textarea 和列表
              api("/api/settings").then(function (d) {
                var v = d.values && d.values["persona.speaking_rules"];
                if (typeof v === "string") { ta.value = v; prefs["persona.speaking_rules"] = v; }
              }).catch(function () {});
              paint();
            });
          });
          line.appendChild(txt); line.appendChild(btn);
          inner.appendChild(line);
        });
        var clear = document.createElement("button");
        clear.type = "button";
        clear.className = "pref-teach-clear";
        clear.textContent = "全部撤销（只清自动记的，不动我手写的）";
        clear.addEventListener("click", function () {
          fetch("/api/settings/teaching/clear", {
            method: "POST", headers: reqHeaders(), body: "{}"
          }).then(function (r) { return r.json(); }).then(function () {
            api("/api/settings").then(function (d) {
              var v = d.values && d.values["persona.speaking_rules"];
              if (typeof v === "string") { ta.value = v; prefs["persona.speaking_rules"] = v; }
            }).catch(function () {});
            paint();
          });
        });
        inner.appendChild(clear);
        fold.appendChild(inner);
        box.appendChild(fold);
      }).catch(function () {});
    }
    paint();
  }

  function savePref(key, value) {
    // 密钥只提交给本机后端，不留在 prefs / localStorage 里。
    if (!isSecretKey(key)) prefs[key] = value;
    var patch = {}; patch[key] = value;
    api("/api/settings", { method: "POST", headers: reqHeaders(), body: JSON.stringify({ patch: patch }) })
      .catch(function () {});
    // 字体：不用等接口回来，先把整页换掉；换完再刷一遍跟随全局的预览
    if (key.indexOf("font.") === 0) {
      try {
        if (window.DeskPetFontRuntime) window.DeskPetFontRuntime.setPrefs(prefs, fontCatalog.fonts);
      } catch (e) {}
      refreshFontPreviews();
    }
    if (key === "voice.autoplay") {
      state.autoPlay = !!value;
      if (autoPlayBtn) autoPlayBtn.classList.toggle("off", !state.autoPlay);
    }
    // 换语音厂家：缓存里全是旧厂家的声音，作废掉，并按新厂家重取音色签名
    if (key === "voice.provider" || key === "voice.speaker_id" || key === "voice.api_key") {
      try { clearTtsCache(); } catch (e) {}
      try { syncVoiceSig(); } catch (e) {}
    }
    // 设置里切了「电脑端主动发言」，顶部那个显示器按钮跟着变
    if (key === "presence.desktop_enabled") {
      paintDeskSwitch(!!value);
    }
    // 换模型：重画一遍设置面板，让"思考深度"跟着显/隐
    if (key === "llm.active" && prefsSchema) {
      renderPrefs(prefsSchema);
    }
    // 换长相（pet.look）：头像立刻跟着换，历史消息里的旧头像也要重画
    // （2026-11-22 实测：只改 prefs 不重画，页面要刷一次才变）
    if (key === "pet.look") {
      try {
        if (window.refreshBotAvatar) window.refreshBotAvatar();
        if (window.repaintBotAvatars) window.repaintBotAvatars();
      } catch (e) { /* 画不动别把设置拖垮 */ }
    }
    // 性别：和上面同理（第一次选完就定了，但设置里如果改了也要立刻生效）
    if (key === "pet.gender") {
      prefsReady = true;
      try {
        if (window.refreshBotAvatar) window.refreshBotAvatar();
        if (window.repaintBotAvatars) window.repaintBotAvatars();
        if (window.updateEmptyState) window.updateEmptyState();
        // K669：背景跟着性别走（女→女背景、男→男背景），全站同步
        if (window.PET && window.PET.refresh) window.PET.refresh(true);
        if (window.DeskPetBackgroundRuntime) window.DeskPetBackgroundRuntime.refresh();
        if (window.PET && window.PET.notifyChanged) window.PET.notifyChanged();
      } catch (e) {}
    }
    if (key === "chat.avatar_face" || key === "pet.look") {
      try {
        if (window.PET && window.PET.refresh) window.PET.refresh(true);
        if (window.PET && window.PET.notifyChanged) window.PET.notifyChanged();
      } catch (e) {}
    }
    // 开机自启：库里存着，真正写注册表的是 Electron 外壳（后端不碰注册表）。
    // 手机/浏览器里改（没有外壳）就只落库，下次它启动时外壳照库里的来。
    if (key === "app.autostart") {
      var bridge = window.deskpetWin;
      if (bridge && bridge.setAutostart) {
        bridge.setAutostart(!!value).then(function (r) {
          if (r && r.ok) return;
          // 注册表没写成（被安全软件拦、或者压根不是 Windows）：把开关退回真实状态，别骗人
          var real = !!(r && r.actual);
          prefs["app.autostart"] = real;
          savePrefsCache(prefs);
          var p2 = {}; p2["app.autostart"] = real;
          api("/api/settings", { method: "POST", headers: reqHeaders(), body: JSON.stringify({ patch: p2 }) })
            .catch(function () {});
          if (prefsSchema) renderPrefs(prefsSchema);
        }).catch(function () {});
      }
    }
    // 落一份到 localStorage：下次开机首帧就用它画，不用等接口回来。
    // 少了这一步，设置里改完性别再重启，首帧还是上一次的性别（会闪一下再换）。
    savePrefsCache(prefs);
  }


  // #52 设置项搜索：只过滤已经渲染出来的行，不动后端、不动保存逻辑。
  // 匹配规则：行的标签（含帮助问号前的文字）或所在分组标题包含关键词。
  function wirePrefSearch() {
    var input = document.getElementById("prefSearch");
    var clear = document.getElementById("prefSearchClear");
    var empty = document.getElementById("prefSearchEmpty");
    var root = document.getElementById("prefsRoot");
    if (!input || !clear || !root) return;
    if (input.getAttribute("data-wired") === "1") { applyPrefFilter(input.value); return; }
    input.setAttribute("data-wired", "1");

    function applyPrefFilter(q) {
      q = String(q || "").trim().toLowerCase();
      clear.hidden = !q;
      var groups = root.querySelectorAll(".pref-group");
      var shown = 0;
      for (var i = 0; i < groups.length; i++) {
        var g = groups[i];
        var title = ((g.querySelector(".pref-group-title") || {}).textContent || "").toLowerCase();
        var rows = g.querySelectorAll(".pref-row");
        var groupHit = !!q && title.indexOf(q) >= 0;
        var visible = 0;
        for (var k = 0; k < rows.length; k++) {
          var row = rows[k];
          var label = ((row.querySelector(".pref-label") || {}).textContent || "").toLowerCase();
          var hit = !q || groupHit || label.indexOf(q) >= 0;
          row.classList.toggle("search-hidden", !hit);
          if (hit) visible++;
        }
        // 分组里没有行（比如画像卡）就跟着关键词走
        g.classList.toggle("search-hidden", !!q && !groupHit && visible === 0);
        if (q && (groupHit || visible > 0)) shown++;
      }
      empty.hidden = !q || shown > 0;
    }

    input.addEventListener("input", function () { applyPrefFilter(input.value); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { input.value = ""; applyPrefFilter(""); e.stopPropagation(); }
    });
    clear.addEventListener("click", function () {
      input.value = ""; applyPrefFilter(""); input.focus();
    });
    applyPrefFilter(input.value);
  }

  // #53 设置分组折叠：标题可点，折叠状态记在 localStorage（key 用组名，跨版本不乱）
  var COLLAPSE_KEY = "deskpet.pref.folded.v2";
  var DEFAULT_FOLDED = ["字体", "背景"];
  function foldedSet() {
    try {
      var raw = localStorage.getItem(COLLAPSE_KEY);
      if (!raw) return DEFAULT_FOLDED.slice();   // 新装/首次打开：字体、背景默认收起，只露两个标题
      return JSON.parse(raw) || [];
    }
    catch (e) { return DEFAULT_FOLDED.slice(); }
  }
  function saveFolded(list) {
    try { localStorage.setItem(COLLAPSE_KEY, JSON.stringify(list)); } catch (e) {}
  }
  function wireCollapse(box, title) {
    if (box.dataset && box.dataset.foldwired === "1") return;   // 防止 forEach 和兜底各绑一次，点一下展开又被收起
    var name = (title.textContent || "").replace(/^[^\u4e00-\u9fa5A-Za-z]+/, "").trim();
    if (!name) return;
    if (box.dataset) box.dataset.foldwired = "1";
    if (foldedSet().indexOf(name) >= 0) box.classList.add("folded");
    title.setAttribute("role", "button");
    title.setAttribute("tabindex", "0");
    title.title = "点一下收起/展开";
    function toggle() {
      var now = foldedSet();
      var i = now.indexOf(name);
      if (i >= 0) now.splice(i, 1); else now.push(name);
      saveFolded(now);
      box.classList.toggle("folded", i < 0);
    }
    title.addEventListener("click", toggle);
    title.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
    });
  }

  // 内部状态位：跟着首次引导走，不该出现在设置里给人点（点了会重新弹引导，像坏了一样）
  var INTERNAL_PREF_KEYS = { "app.gender_chosen": 1, "app.style_chosen": 1 };
  // K318：顶栏「AI 工作台」按钮打开的是独立设置视图，只显示总管/工作台相关项；
  // 齿轮按钮仍打开完整设置（"all"）。两种模式复用同一套设置渲染与保存逻辑。
  var settingsMode = "all";

  function applySettingsMode(mode) {
    settingsMode = (mode === "assistant") ? "assistant" : "all";
    var panel = document.getElementById("settingsPanel");
    if (panel) panel.classList.toggle("assistant-only", settingsMode === "assistant");
    var title = panel ? panel.querySelector(".settings-title") : null;
    if (title) title.textContent = settingsMode === "assistant" ? "AI 工作台设置" : "设置";
    var searchWrap = document.getElementById("prefSearchWrap");
    if (searchWrap) searchWrap.classList.toggle("hidden", settingsMode === "assistant");
    var searchEmpty = document.getElementById("prefSearchEmpty");
    if (searchEmpty) searchEmpty.classList.add("hidden");
    var search = document.getElementById("prefSearch");
    if (settingsMode === "assistant" && search) search.value = "";
    var saveBtn = document.getElementById("saveSettingsBtn");
    if (saveBtn) saveBtn.textContent = settingsMode === "assistant" ? "完成" : "保存";
    if (settingsMode !== "assistant") asstSetupStopPoll();
  }

  // K319：AI 工作台接入向导（只显示在独立 AI 工作台设置面板顶部）
  var asstSetup = {
    lead: "",
    data: null,
    loading: false,
    polling: false,
    pollTimer: null,
    notice: "",
    noticeKind: "",
    reloadedOnEnable: false
  };

  function asstSetupStopPoll() {
    if (asstSetup.pollTimer) {
      clearInterval(asstSetup.pollTimer);
      asstSetup.pollTimer = null;
    }
  }

  function asstSetupStartPoll() {
    if (asstSetup.pollTimer) return;
    asstSetup.pollTimer = setInterval(function () {
      var panel = document.getElementById("settingsPanel");
      if (!panel || panel.classList.contains("hidden") || settingsMode !== "assistant") {
        asstSetupStopPoll();
        return;
      }
      if (!asstSetup.lead || asstSetup.polling) return;
      asstSetupPolling();
    }, 3500);
  }

  function asstSetupStatusText(d) {
    if (!d) return "准备中…";
    if (d.enabled && d.login_ok) return "已接入";
    if (d.login_ok && d.available) return "已登录，待启用";
    if (d.login_state === "checking") return "检测登录中…";
    if (d.login_state === "failed") return d.armed ? "等待扫码登录…" : "尚未检测到登录";
    if (!d.available) return "待装 CLI";
    return d.armed ? "等待登录…" : "待接入";
  }

  function asstSetupStatusClass(d) {
    if (!d) return "";
    if (d.enabled && d.login_ok) return "ok";
    if (d.available && d.login_ok) return "ok";
    if (d.login_state === "checking" || d.armed) return "wait";
    return "";
  }

  function asstCopyText(text) {
    text = String(text || "");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(function () { return asstCopyTextFallback(text); });
    }
    return asstCopyTextFallback(text);
  }

  function asstCopyTextFallback(text) {
    return new Promise(function (resolve, reject) {
      try {
        var ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "readonly");
        ta.style.position = "fixed";
        ta.style.left = "-9999px";
        ta.style.top = "0";
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        var ok = false;
        try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
        document.body.removeChild(ta);
        if (ok) resolve(); else reject(new Error("copy failed"));
      } catch (err) { reject(err); }
    });
  }

  function asstSetupFlash(kind, text) {
    asstSetup.noticeKind = kind || "";
    asstSetup.notice = text || "";
    asstSetupRender();
  }

  function asstSetupRender() {
    var box = document.getElementById("asstSetupWizard");
    if (!box || settingsMode !== "assistant") return;
    var d = asstSetup.data;
    var lead = asstSetup.lead || (d && d.lead) || (prefs && prefs["assistant.lead"]) || "workbuddy";
    var esc = function (s) {
      return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
        return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c];
      });
    };
    var promptText = (d && d.prompt) || "正在生成接入配置与指令…";
    var missing = (d && d.missing) || [];
    var stateText = asstSetupStatusText(d);
    var stateCls = asstSetupStatusClass(d);
    var pending = !!(asstSetup.loading || asstSetup.polling);
    var noticeHtml = "";
    if (asstSetup.notice) {
      noticeHtml = '<div id="asstSetupNotice" class="asst-setup-notice ' + esc(asstSetup.noticeKind) + '">' +
        esc(asstSetup.notice) + "</div>";
    } else if (d && d.login_detail && (d.login_state === "failed" || d.armed)) {
      noticeHtml = '<div id="asstSetupNotice" class="asst-setup-notice">' + esc(d.login_detail) + "</div>";
    } else {
      noticeHtml = '<div id="asstSetupNotice" class="asst-setup-notice"></div>';
    }
    var enabledNote = (d && d.enabled)
      ? '<div class="asst-setup-enabled">总管已启用。想关掉时，把下面「启用 AI 工作台总管」开关关掉再点「完成」。' +
        '<button type="button" class="link-btn" id="asstSetupDisableBtn">直接关闭总管</button></div>'
      : "";
    var missingHtml = missing.length
      ? '<div id="asstSetupMissing" class="asst-setup-missing"><b>还差一步：</b>' +
        missing.map(function (m) { return esc(m); }).join("；") + "</div>"
      : "";
    var det = d && d.detection;
    var detHtml = det ? '<div id="asstSetupDetect" class="asst-setup-notice ' + (det.detected ? "ok" : "warn") + ' asst-setup-detect">' +
      (det.detected
        ? "✅ 已检测到本机运行时：" + esc(det.state_label || "已检测到") + (det.cli_path ? "（" + esc(det.cli_path) + "）" : "") + "；接入指令已自动填好，直接复制粘贴即可。"
        : "⚠ 未检测到本机 " + esc((lead === "doubao" ? "豆包 CLI" : "WorkBuddy CLI/Node") ) +
          (det.missing && det.missing.length ? "（" + esc(det.missing.join("；")) + "）" : "") +
          "，下面接入指令会给出安装步骤。\n" + esc(det.install_guide || "")) +
      "</div>" : "";
    box.innerHTML =
      '<div class="asst-wizard-head">' +
        '<div><div class="asst-wizard-title">总管接入向导（只支持小布 / 小豆）</div>' +
        '<div class="asst-wizard-sub">选一个总管 → 复制指令粘贴给它 → 扫码登录后自动接上；没装 CLI 会显示未检测到和安装指引</div></div>' +
        '<span id="asstSetupState" class="asst-wizard-state ' + stateCls + '">' + esc(stateText) + "</span>" +
      "</div>" +
      '<div class="asst-wizard-leads" role="tablist">' +
        '<button type="button" class="asst-lead-chip' + (lead === "workbuddy" ? " on" : "") +
          '" data-asst-lead="workbuddy"><b>小布 · WorkBuddy</b><span>腾讯 WorkBuddy CLI（默认总管）</span></button>' +
        '<button type="button" class="asst-lead-chip' + (lead === "doubao" ? " on" : "") +
          '" data-asst-lead="doubao"><b>小豆 · 豆包（ACP）</b><span>豆包 CLI 扫码登录</span></button>' +
      "</div>" +
      '<div class="asst-wizard-steps">1. 点下面「复制接入指令」　2. 粘贴给选中的工作台对话框　3. 跟着它扫码登录，完成后自动启用</div>' +
      detHtml +
      '<textarea id="asstSetupPrompt" class="asst-setup-prompt" readonly spellcheck="false">' + esc(promptText) + "</textarea>" +
      '<div class="asst-wizard-actions">' +
        '<button type="button" class="primary-btn" id="asstSetupCopyBtn"' + (pending ? " disabled" : "") + ">复制接入指令</button>" +
        '<button type="button" class="ghost-btn" id="asstSetupRefreshBtn"' + (pending ? " disabled" : "") + ">刷新状态</button>" +
        '<span class="asst-setup-hint">没有其它可用工作台时，总管会自己把活干完，不会硬派给下级</span>' +
      "</div>" +
      enabledNote + noticeHtml + missingHtml;

    Array.prototype.forEach.call(box.querySelectorAll("[data-asst-lead]"), function (btn) {
      btn.addEventListener("click", function () {
        var next = btn.getAttribute("data-asst-lead") || "";
        if (!next || next === asstSetup.lead || asstSetup.loading) return;
        asstSetup.lead = next;
        asstSetup.notice = "";
        asstSetup.noticeKind = "";
        asstSetupPrepare(next, false);
      });
    });
    var copyBtn = document.getElementById("asstSetupCopyBtn");
    if (copyBtn) copyBtn.addEventListener("click", function () {
      if (asstSetup.loading) return;
      var leadNow = asstSetup.lead || "workbuddy";
      asstSetup.notice = "正在准备配置…";
      asstSetup.noticeKind = "";
      asstSetupRender();
      asstSetupPrepare(leadNow, true).then(function (data) {
        if (!data) return;
        var ta = document.getElementById("asstSetupPrompt");
        var text = (ta && ta.value) || data.prompt || "";
        return asstCopyText(text).then(function () {
          asstSetupFlash("ok", "已复制接入指令。去粘贴给 " + (data.lead_label || leadNow) +
            " 的对话框；扫码登录完成后这里会自动显示「已接入」。");
          asstSetupStartPoll();
          try { loadPrefs(); } catch (e) {}
        }).catch(function () {
          var t2 = document.getElementById("asstSetupPrompt");
          if (t2) { t2.focus(); t2.select(); }
          asstSetupFlash("warn", "自动复制没成功，指令已选中，请按 Ctrl+C 复制。");
          asstSetupStartPoll();
        });
      });
    });
    var refreshBtn = document.getElementById("asstSetupRefreshBtn");
    if (refreshBtn) refreshBtn.addEventListener("click", function () {
      if (asstSetup.polling || asstSetup.loading) return;
      asstSetupFlash("", "正在刷新状态…");
      asstSetupPolling(true);
    });
    var disableBtn = document.getElementById("asstSetupDisableBtn");
    if (disableBtn) disableBtn.addEventListener("click", function () {
      asstSetupDisable();
    });
  }

  function asstSetupDisable() {
    if (!window.confirm("确定关闭 AI 工作台总管吗？关闭后恢复普通桌宠聊天，随时可以再打开。")) return;
    fetch("/api/settings", {
      method: "POST", headers: reqHeaders(),
      body: JSON.stringify({ patch: { "assistant.enabled": false } })
    }).then(function (r) { return r.json().catch(function () { return {}; }); }).then(function () {
      asstSetupStopPoll();
      asstSetup.reloadedOnEnable = false;
      asstSetup.noticeKind = "ok";
      asstSetup.notice = "已关闭 AI 工作台总管；需要时再点「复制接入指令」或打开开关即可。";
      try { asstRender(); } catch (e) {}
      try { loadPrefs(); } catch (e) {}
    }).catch(function () {
      asstSetupFlash("warn", "关闭失败，请稍后再试。");
    });
  }

  function asstSetupPrepare(lead, arm) {
    lead = lead || asstSetup.lead || "workbuddy";
    asstSetup.loading = true;
    asstSetupRender();
    return api("/api/assistant/setup/prepare", {
      method: "POST", headers: reqHeaders(),
      body: JSON.stringify({ lead: lead, arm: !!arm })
    }).then(function (data) {
      asstSetup.loading = false;
      asstSetup.lead = data.lead || lead;
      asstSetup.data = data;
      if (data.enabled) asstSetup.reloadedOnEnable = true;
      asstSetupRender();
      if (arm) asstSetupStartPoll();
      return data;
    }).catch(function (err) {
      asstSetup.loading = false;
      asstSetupFlash("warn", "准备接入配置失败：" + ((err && err.message) || "请稍后再试"));
      return null;
    });
  }

  function asstSetupPolling(manual) {
    if (!asstSetup.lead) return;
    asstSetup.polling = true;
    if (manual) asstSetupRender();
    api("/api/assistant/setup?lead=" + encodeURIComponent(asstSetup.lead) + "&probe=1").then(function (data) {
      asstSetup.polling = false;
      var prevEnabled = !!(asstSetup.data && asstSetup.data.enabled);
      asstSetup.data = data;
      asstSetup.lead = data.lead || asstSetup.lead;
      if (data.enabled && data.login_ok) {
        asstSetupStopPoll();
        if (!prevEnabled || !asstSetup.reloadedOnEnable) {
          asstSetup.reloadedOnEnable = true;
          asstSetup.noticeKind = "ok";
          asstSetup.notice = "已接入！" + (data.lead_label || "") + " 已登录并启用为总管，现在可以直接回聊天里使唤小桌了。";
          try { asstRender(); } catch (e) {}
          try { loadPrefs(); } catch (e) {}
        }
      }
      if (manual && !(data.enabled && data.login_ok)) {
        asstSetup.noticeKind = data.login_ok ? "ok" : "";
        asstSetup.notice = data.login_ok ? "登录有效，正在接入…" :
          (data.login_state === "checking" ? "正在检测登录状态…" : "还没检测到完成登录，请继续按接入指令操作。");
      }
      asstSetupRender();
    }).catch(function () {
      asstSetup.polling = false;
      if (manual) asstSetupFlash("warn", "刷新状态失败，请稍后再试。");
    });
  }

  function asstSetupEnsure() {
    if (settingsMode !== "assistant") return;
    var box = document.getElementById("asstSetupWizard");
    if (!box) return;
    var current = asstSetup.lead || (prefs && prefs["assistant.lead"]) || "workbuddy";
    if (!asstSetup.data || asstSetup.data.lead !== current) {
      if (!asstSetup.loading) {
        asstSetup.lead = current;
        asstSetupPrepare(current, false);
        return;
      }
    }
    asstSetupRender();
    if (asstSetup.data && asstSetup.data.armed && !asstSetup.data.enabled) asstSetupStartPoll();
  }

  /* K694：AI 工作台存储位置（MCP 配置 / 账本数据库 / 总管工作目录 / Hub 脚本）可改并真实生效 */
  var asstStorage = { data: null, loading: false, notice: "", kind: "", pending: null };
  var ASST_STORAGE_FIELDS = [
    { key: "hub_config", label: "Hub MCP 配置文件", kind: "file", tip: "总管接入用的 MCP 配置文件，例如 D:\\DeskPetData\\workbench-hub.mcp.json" },
    { key: "hub_db", label: "Hub 账本数据库", kind: "file", tip: "任务、审批、工作区记忆都存在这个 SQLite 文件里" },
    { key: "workspace", label: "总管工作目录（工作区）", kind: "dir", tip: "总管和下级 AI 干活时放文件和临时产物的目录，可指到 D 盘或 F 盘" },
    { key: "hub_script", label: "Hub 脚本路径（一般留空）", kind: "file", tip: "留空就用随桌宠安装的脚本；只有想指定别的脚本时才填" }
  ];
  function asstStorageEnsure() {
    if (settingsMode !== "assistant" || asstStorage.loading) return;
    var box = document.getElementById("asstStorageBox");
    if (!box) return;
    if (asstStorage.data) { asstStorageRender(); return; }
    asstStorage.loading = true;
    asstStorageRender();
    api("/api/assistant/storage").then(function (d) {
      asstStorage.loading = false;
      asstStorage.data = d || null;
      if (d && d.raw) asstStorage.form = Object.assign({}, d.raw);
      asstStorageRender();
    }).catch(function (e) {
      asstStorage.loading = false;
      asstStorage.notice = "读取存储位置失败：" + ((e && e.message) || "网络错误");
      asstStorage.kind = "warn";
      asstStorageRender();
    });
  }
  function asstStorageSave(migrate, keepOld, payloadOverride) {
    var form = payloadOverride || {};
    if (!payloadOverride) {
      ASST_STORAGE_FIELDS.forEach(function (f) {
        var el = document.getElementById("asstStor_" + f.key);
        if (el) form[f.key] = el.value.trim();
      });
    }
    var body = Object.assign({ migrate: !!migrate, keep_old: !!keepOld }, form);
    asstStorage.notice = migrate ? "正在迁移旧数据并保存…" : "正在保存并重建 Hub 配置…";
    asstStorage.kind = "";
    asstStorageRender();
    api("/api/assistant/storage", { method: "POST", headers: reqHeaders(), body: JSON.stringify(body) }).then(function (d) {
      if (d && d.need_migration) {
        asstStorage.pending = { payload: form, migration: d.migration };
        asstStorage.kind = "warn";
        asstStorage.notice = d.error || "新目录里还没有旧数据，请选择是否迁移。";
        asstStorageRender();
        return;
      }
      if (!d || d.ok === false) {
        asstStorage.kind = "warn";
        asstStorage.notice = (d && (d.error || (d.errors || []).join("；"))) || "保存失败";
        asstStorageRender();
        return;
      }
      asstStorage.pending = null;
      asstStorage.kind = "ok";
      asstStorage.notice = d.note || "已保存并生效。";
      asstStorage.data = null;
      asstStorage.loading = true;
      asstStorageRender();
      api("/api/assistant/storage").then(function (nd) {
        asstStorage.loading = false;
        asstStorage.data = nd || null;
        if (nd && nd.raw) asstStorage.form = Object.assign({}, nd.raw);
        asstStorageRender();
        try { loadPrefs(); } catch (e) {}
        try { asstRefreshStatus(); } catch (e) {}
      }).catch(function () { asstStorage.loading = false; asstStorageRender(); });
    }).catch(function (e) {
      asstStorage.kind = "warn";
      asstStorage.notice = "保存失败：" + ((e && e.message) || "网络错误");
      asstStorageRender();
    });
  }
  function asstStorageRender() {
    var box = document.getElementById("asstStorageBox");
    if (!box || settingsMode !== "assistant") return;
    var d = asstStorage.data;
    var esc = function (s) {
      return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
        return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c];
      });
    };
    if (!d && asstStorage.loading) {
      box.innerHTML = '<div class="asst-wizard-title">存储位置</div><div class="asst-stor-sub">正在读取当前路径…</div>';
      return;
    }
    if (!d) {
      box.innerHTML = '<div class="asst-wizard-title">存储位置</div><div class="asst-stor-sub">' +
        esc(asstStorage.notice || "暂时没读到存储位置，可点下面按钮重试") +
        '</div><button type="button" class="ghost-btn" id="asstStorRetry">重试</button>';
      var rb = document.getElementById("asstStorRetry");
      if (rb) rb.onclick = function () { asstStorage.data = null; asstStorage.loading = false; asstStorageEnsure(); };
      return;
    }
    var raw = d.raw || {};
    var eff = d.effective || {};
    var defs = d.defaults || {};
    var rows = ASST_STORAGE_FIELDS.map(function (f) {
      var val = raw[f.key] != null ? raw[f.key] : "";
      var effVal = eff[f.key] || "";
      var defVal = defs[f.key] || "";
      var browse = f.key === "hub_script" ? "" :
        '<button type="button" class="ghost-btn asst-stor-mini" data-stor-browse="' + f.key + '" data-kind="' + f.kind + '">选择…</button>';
      var open = f.key === "hub_script" ? "" :
        '<button type="button" class="ghost-btn asst-stor-mini" data-stor-open="' + f.key + '">打开目录</button>';
      return '<div class="asst-stor-row">' +
        '<div class="asst-stor-label"><b>' + esc(f.label) + '</b><span>' + esc(f.tip) + '</span></div>' +
        '<div class="asst-stor-edit"><input type="text" id="asstStor_' + f.key + '" class="asst-stor-input" value="' + esc(val) + '" placeholder="' + esc(defVal || "留空使用默认路径") + '">' +
        browse + open + '</div>' +
        '<div class="asst-stor-eff">当前实际生效：<code>' + esc(effVal || "（未设置）") + '</code>' +
        (defVal ? '　默认：<code>' + esc(defVal) + '</code>' : '') + '</div>' +
      '</div>';
    }).join("");
    var migHtml = "";
    if (asstStorage.pending && asstStorage.pending.migration) {
      var items = asstStorage.pending.migration.items || [];
      migHtml = '<div class="asst-stor-mig"><b>新位置是空的，旧位置还有这些数据：</b>' +
        items.map(function (it) {
          return '<div class="asst-stor-mig-item">' + esc(it.label || it.kind) + '：<code>' + esc(it.from || "") +
            '</code> → <code>' + esc(it.to || "") + '</code></div>';
        }).join("") +
        '<div class="asst-stor-mig-actions">' +
          '<button type="button" class="primary-btn" id="asstStorMigrate">把旧数据复制过去并保存</button>' +
          '<button type="button" class="ghost-btn" id="asstStorKeepOld">不迁移，直接切到新目录（旧数据保留原处）</button>' +
          '<button type="button" class="ghost-btn" id="asstStorCancel">取消</button>' +
        '</div></div>';
    }
    var notice = asstStorage.notice
      ? '<div class="asst-stor-notice ' + esc(asstStorage.kind) + '">' + esc(asstStorage.notice) + '</div>' : "";
    box.innerHTML =
      '<div class="asst-wizard-head"><div><div class="asst-wizard-title">存储位置（可改到 D 盘 / F 盘）</div>' +
      '<div class="asst-stor-sub">默认路径可以保留，也可以把账本数据库、总管工作目录、MCP 配置改到任意可写目录；保存后会校验目录并重建 Hub MCP 配置，总管新会话立即使用新路径。</div></div></div>' +
      rows + migHtml + notice +
      '<div class="asst-wizard-actions">' +
        '<button type="button" class="primary-btn" id="asstStorSave">保存并生效</button>' +
        '<button type="button" class="ghost-btn" id="asstStorDefaults">恢复默认路径</button>' +
        '<button type="button" class="ghost-btn" id="asstStorReload">刷新</button>' +
        '<span class="asst-setup-hint">路径支持绝对路径；目录不存在会自动创建</span>' +
      '</div>';
    var save = document.getElementById("asstStorSave");
    if (save) save.onclick = function () { asstStorage.pending = null; asstStorageSave(false, false); };
    var defBtn = document.getElementById("asstStorDefaults");
    if (defBtn) defBtn.onclick = function () {
      if (!confirm("恢复默认存储位置？默认位置可能回到 C 盘用户数据目录，确认后仍会校验并重建配置。")) return;
      asstStorage.notice = "正在恢复默认路径…";
      asstStorageRender();
      api("/api/assistant/storage/defaults", { method: "POST", headers: reqHeaders(), body: "{}" }).then(function (r2) {
        if (r2 && r2.need_migration) {
          asstStorage.pending = { payload: defs, migration: r2.migration };
          asstStorage.kind = "warn"; asstStorage.notice = r2.error || "需要确认是否迁移旧数据";
        } else if (r2 && r2.ok === false) {
          asstStorage.kind = "warn"; asstStorage.notice = r2.error || "恢复默认失败";
        } else {
          asstStorage.data = null; asstStorage.loading = true; asstStorage.kind = "ok";
          asstStorage.notice = (r2 && r2.note) || "已恢复默认路径并生效。";
        }
        asstStorageRender(); asstStorageEnsure();
      }).catch(function (e) { asstStorage.kind = "warn"; asstStorage.notice = "恢复默认失败：" + ((e && e.message) || "网络错误"); asstStorageRender(); });
    };
    var reload = document.getElementById("asstStorReload");
    if (reload) reload.onclick = function () { asstStorage.data = null; asstStorage.loading = false; asstStorageEnsure(); };
    Array.prototype.forEach.call(box.querySelectorAll("[data-stor-browse]"), function (btn) {
      btn.onclick = function () {
        var key = btn.getAttribute("data-stor-browse");
        var cur = (document.getElementById("asstStor_" + key) || {}).value || "";
        api("/api/assistant/storage/pick", { method: "POST", headers: reqHeaders(), body: JSON.stringify({ initial: cur }) }).then(function (r2) {
          if (!r2 || !r2.path) return;
          var target = document.getElementById("asstStor_" + key);
          var kind = btn.getAttribute("data-kind");
          var p = String(r2.path || "");
          if (kind === "file") {
            var base = p.split(/[\\/]/).pop() || "workbench";
            if (key === "hub_config") p = p.replace(/[\\/]$/, "") + (/\.json$/i.test(p) ? "" : "\\workbench-hub.mcp.json");
            else if (key === "hub_db") p = p.replace(/[\\/]$/, "") + (/\.(sqlite3?|db)$/i.test(p) ? "" : "\\hub.sqlite3");
          }
          if (target) target.value = p;
        }).catch(function (e) { asstStorage.kind = "warn"; asstStorage.notice = "选择目录失败：" + ((e && e.message) || "网络错误"); asstStorageRender(); });
      };
    });
    Array.prototype.forEach.call(box.querySelectorAll("[data-stor-open]"), function (btn) {
      btn.onclick = function () {
        var key = btn.getAttribute("data-stor-open");
        api("/api/assistant/storage/open", { method: "POST", headers: reqHeaders(), body: JSON.stringify({ which: key, path: (eff && eff[key]) || "" }) })
          .catch(function (e) { asstStorage.kind = "warn"; asstStorage.notice = "打开目录失败：" + ((e && e.message) || "网络错误"); asstStorageRender(); });
      };
    });
    var migBtn = document.getElementById("asstStorMigrate");
    if (migBtn) migBtn.onclick = function () {
      var p = asstStorage.pending; if (!p) return;
      asstStorage.pending = null; asstStorageSave(true, false, p.payload || {});
    };
    var keepBtn = document.getElementById("asstStorKeepOld");
    if (keepBtn) keepBtn.onclick = function () {
      var p = asstStorage.pending; if (!p) return;
      asstStorage.pending = null; asstStorageSave(false, true, p.payload || {});
    };
    var cancelBtn = document.getElementById("asstStorCancel");
    if (cancelBtn) cancelBtn.onclick = function () { asstStorage.pending = null; asstStorage.notice = ""; asstStorageRender(); };
  }

  function renderPrefs(data) {
    var root = document.getElementById("prefsRoot");
    if (!root) return;
    if (data && data.runtime) window.__runtimeSettings = data.runtime;   // info 型设置项读它
    root.innerHTML = "";
    if (settingsMode !== "assistant") renderProfileBox(root);
    if (settingsMode === "assistant") {
      var wiz = document.createElement("div");
      wiz.id = "asstSetupWizard";
      wiz.className = "asst-wizard";
      root.appendChild(wiz);
      var stor = document.createElement("div");
      stor.id = "asstStorageBox";
      stor.className = "asst-wizard asst-storage";
      root.appendChild(stor);
    }
    (data.groups || []).forEach(function (g) {
      var isAssistantGroup = !!(g.group && g.group.indexOf("AI 工作台") >= 0);
      if (settingsMode === "assistant" && !isAssistantGroup) return;
      var box = document.createElement("div");
      box.className = "pref-group";
      if (isAssistantGroup) {
        box.id = "prefGroupAssistant";
        box.dataset.prefGroup = "assistant";
      }
      var t = document.createElement("div");
      t.className = "pref-group-title";
      t.textContent = (g.icon ? g.icon + " " : "") + g.group;
      box.appendChild(t);
      if (g.group === "字体") {
        var fnote = document.createElement("div");
        fnote.className = "pref-group-note";
        fnote.textContent = "全局默认使用系统字体。下面四个位置各自选，选了哪一处就只换哪一处；没选的保持系统字体。";
        box.appendChild(fnote);
      }
      if (g.group === "背景") {
        var bgNote = document.createElement("div");
        bgNote.className = "pref-group-note";
        bgNote.textContent = "聊天窗口和朋友圈可以分别上传背景图；图片会按窗口大小自动铺满，不拉伸。";
        box.appendChild(bgNote);
        if (!bgCatalog.loaded && !bgCatalog._renderPending && !bgCatalog._failed) {
          bgCatalog._renderPending = true;
          loadBackgroundCatalog().then(function () {
            bgCatalog._renderPending = false;
            if (bgCatalog.loaded && prefsSchema) renderPrefs(prefsSchema);
          });
        }
      }
      (g.items || []).forEach(function (it) {
        if (INTERNAL_PREF_KEYS[it.key]) return;
        box.appendChild(prefRow(it));
        // 说明跟在各自通道的最后一项后面：QQ / 飞书 / 小号
        var gd = { "channel.qq_secret": "qq", "channel.feishu_secret": "feishu" }[it.key];
        if (gd) {
          var gn = channelGuide(gd);
          if (gn) box.appendChild(gn);
        }
      });
      if (g.group === "字体") fontUploadBox(box);
      root.appendChild(box);
      wireCollapse(box, t);
      if (settingsMode === "assistant" && isAssistantGroup) box.classList.remove("folded");
    });

    // 兜底：把还挂在 #prefsRoot 里的每一组都接上折叠（资料组/运行状态/危险区不是
    // 上面那个 forEach 建的，只接一次，避免重复绑定）
    Array.prototype.forEach.call(root.querySelectorAll(".pref-group"), function (b) {
      if (b.dataset && b.dataset.foldwired === "1") return;
      var tt = b.querySelector(".pref-group-title");
      if (!tt) return;
      if (b.dataset) b.dataset.foldwired = "1";
      wireCollapse(b, tt);
    });

    wirePrefSearch();
    refreshFontPreviews();
    if (settingsMode === "assistant") { asstSetupEnsure(); asstStorageEnsure(); }

    // 运行时信息：数据在哪、搜索通道通不通（C11 + C10，2026-11-18）
    if (settingsMode !== "assistant" && data.runtime) {
      var rbox = document.createElement("div");
      rbox.className = "pref-group";
      var rt = document.createElement("div");
      rt.className = "pref-group-title";
      rt.textContent = "🧭 运行状态";
      rbox.appendChild(rt);

      var row1 = document.createElement("div");
      row1.className = "pref-row";
      var l1 = document.createElement("div");
      l1.className = "pref-left";
      var t1 = document.createElement("span");
      t1.className = "pref-label";
      t1.textContent = "总数据文件夹";
      l1.appendChild(t1);
      row1.appendChild(l1);
      var copyBtn = document.createElement("button");
      copyBtn.className = "pref-danger-btn";
      copyBtn.style.color = "var(--purple)";
      copyBtn.style.borderColor = "var(--border)";
      copyBtn.textContent = "复制路径";
      copyBtn.addEventListener("click", function () {
        var p = data.runtime.data_dir || "";
        if (navigator.clipboard) navigator.clipboard.writeText(p);
        copyBtn.textContent = "已复制";
        setTimeout(function () { copyBtn.textContent = "复制路径"; }, 1500);
      });
      row1.appendChild(copyBtn);

      var openBtn = document.createElement("button");
      openBtn.className = "ghost-btn";
      openBtn.type = "button";
      openBtn.style.marginLeft = "6px";
      openBtn.textContent = "打开文件夹";
      openBtn.addEventListener("click", function () {
        api("/api/settings/open-data-dir", { method: "POST", headers: reqHeaders() })
          .catch(function () {});
      });
      row1.appendChild(openBtn);
      rbox.appendChild(row1);

      // 2026-12-13：用户要求「说清楚到底存在哪个文件夹」。
      // 不只给复制按钮，直接把总目录、记忆库、明信片/邮票、备份四行路径摆出来。
      function runtimePathRow(label, value, badge) {
        var row = document.createElement("div");
        row.className = "pref-path-row";
        var lab = document.createElement("span");
        lab.className = "pref-path-label";
        lab.textContent = label;
        row.appendChild(lab);
        var val = document.createElement("code");
        val.className = "pref-path-value";
        val.textContent = value || "（未设置）";
        val.title = value || "";
        row.appendChild(val);
        if (badge) {
          var b = document.createElement("span");
          b.className = "pref-path-badge";
          b.textContent = badge;
          row.appendChild(b);
        }
        rbox.appendChild(row);
        return row;
      }
      runtimePathRow("总目录", data.runtime.data_dir);
      runtimePathRow("记忆库", data.runtime.db_path || ((data.runtime.data_dir || "") + "\\deskpet.db"));
      var ph = data.runtime.postcard_health || {};
      var pcBadge = "";
      if (ph.missing_image || ph.missing_stamp || ph.missing_mini) {
        pcBadge = "缺图 " + ((ph.missing_image || 0) + (ph.missing_stamp || 0) + (ph.missing_mini || 0)) + " 张";
      }
      runtimePathRow("明信片/邮票", data.runtime.postcard_dir || ((data.runtime.data_dir || "") + "\\postcards"), pcBadge);
      runtimePathRow("备份", data.runtime.backup_dir || ((data.runtime.data_dir || "") + "\\..\\backup"));

      // 换位置：填绝对路径，先复制校验再改配置，失败原位不动
      // 手机端地址（免费隧道会变，直接给当前能用的）
      if (data.runtime.phone_url) {
        var rowPhone = document.createElement("div");
        rowPhone.className = "pref-row";
        var pl = document.createElement("span");
        pl.className = "pref-label";
        pl.textContent = "手机打开";
        rowPhone.appendChild(pl);
        var pu = document.createElement("span");
        pu.className = "pref-select";
        pu.style.flex = "1";
        pu.style.overflow = "hidden";
        pu.style.textOverflow = "ellipsis";
        pu.style.whiteSpace = "nowrap";
        pu.textContent = data.runtime.phone_url;
        rowPhone.appendChild(pu);
        var cp = document.createElement("button");
        cp.className = "ghost-btn";
        cp.type = "button";
        cp.style.marginLeft = "6px";
        cp.textContent = "复制";
        cp.addEventListener("click", function () {
          if (navigator.clipboard) navigator.clipboard.writeText(data.runtime.phone_url);
          cp.textContent = "已复制";
          setTimeout(function () { cp.textContent = "复制"; }, 1500);
        });
        rowPhone.appendChild(cp);
        rbox.appendChild(rowPhone);
      }

      var rowMove = document.createElement("div");
      rowMove.className = "pref-row";
      var mvLab = document.createElement("span");
      mvLab.className = "pref-label";
      mvLab.textContent = "换个地方存";
      rowMove.appendChild(mvLab);
      var mvInp = document.createElement("input");
      mvInp.type = "text";
      mvInp.className = "pref-select";
      mvInp.style.flex = "1";
      mvInp.placeholder = "例如 D:\\DeskPetData（别放桌面/下载/网盘）";
      rowMove.appendChild(mvInp);
      var mvBtn = document.createElement("button");
      mvBtn.className = "ghost-btn";
      mvBtn.type = "button";
      mvBtn.style.marginLeft = "6px";
      mvBtn.textContent = "搬过去";
      mvBtn.addEventListener("click", function () {
        var t = mvInp.value.trim();
        if (!t) return;
        if (!confirm("把现在的聊天记录、记忆、明信片和邮票一起搬到：\n" + t + "\n\n搬完马上就能用，不用关程序（老位置会留一份，你自己清）。继续？")) return;
        mvBtn.disabled = true;
        mvBtn.textContent = "搬中…";
        api("/api/settings/migrate-data", {
          method: "POST", headers: reqHeaders(), body: JSON.stringify({ target: t })
        }).then(function (d) {
          mvBtn.disabled = false;
          mvBtn.textContent = "搬过去";
          alert(d.ok ? ("搬好了，共 " + (d.copied || 0) + " 个文件。\n" + (d.note || "")) : ("没搬成：" + (d.error || "")));
        }).catch(function () {
          mvBtn.disabled = false;
          mvBtn.textContent = "搬过去";
          alert("搬失败，原位置没动。");
        });
      });
      rowMove.appendChild(mvBtn);
      rbox.appendChild(rowMove);

      var note = document.createElement("div");
      note.className = "guardian-note";
      note.textContent = "聊天记录、记忆、明信片、邮票、背景和语音都放在这个总文件夹里，别用清理软件扫它。换电脑时整个 data 文件夹拷走就行。";
      rbox.appendChild(note);

      var row2 = document.createElement("div");
      row2.className = "pref-row";
      var l2 = document.createElement("div");
      l2.className = "pref-left";
      var t2 = document.createElement("span");
      t2.className = "pref-label";
      t2.textContent = "联网搜索通道";
      l2.appendChild(t2);
      row2.appendChild(l2);
      var st = document.createElement("span");
      st.style.fontSize = "13px";
      st.style.color = "var(--muted)";
      st.textContent = data.runtime.search_health || "未知";
      row2.appendChild(st);
      rbox.appendChild(row2);
      root.appendChild(rbox);
    }

    // 危险操作单独一组
    if (settingsMode !== "assistant" && (data.danger || []).length) {
      var dbox = document.createElement("div");
      dbox.className = "pref-group pref-danger";
      var dt = document.createElement("div");
      dt.className = "pref-group-title";
      dt.textContent = "⚠️ 数据";
      dbox.appendChild(dt);
      (data.danger || []).forEach(function (it) { dbox.appendChild(prefRow(it)); });
      root.appendChild(dbox);
    }

    // 字体目录异步回来后再重画一次：第一次先用内置项顶着，别让设置空白等接口
    if (!fontCatalog.loaded && root.querySelector("[data-font-preview]") && !fontCatalog._renderPending) {
      fontCatalog._renderPending = true;
      loadFontCatalog().then(function () {
        fontCatalog._renderPending = false;
        if (prefsSchema) renderPrefs(prefsSchema);
      });
    }
  }

  // ===== 模型选择器：按厂家分组，没 key 只露厂家一行，填了 key 展开该家文字模型（2026-11-30）=====
  var modelStatusMap = {};        // 模型 key -> {provider, ok, has_key, reason, tier, label}
  var modelProviders = [];        // 厂家状态
  var modelExclusions = [];       // 体检排除掉的模型（每家一份）
  var modelStatusLoaded = false, modelStatusLoading = false;
  var modelKeyOpen = null;        // 正在展开填写框的厂家 id

  function loadModelStatus(cb) {
    fetch("/api/onboarding/models", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var m = {};
        ((d && d.models) || []).forEach(function (x) { m[x.key] = x; });
        modelStatusMap = m;
        modelProviders = (d && d.providers) || [];
        modelExclusions = (d && d.exclusions) || [];
        // 老后端没 providers：从模型里反推一份，界面不至于空
        if (!modelProviders.length) {
          var by = {};
          Object.keys(m).forEach(function (k) {
            var x = m[k];
            if (!by[x.provider]) by[x.provider] = { id: x.provider, label: x.provider_label || x.provider,
              ok: x.ok, has_key: x.has_key, default_model: k, count: 1 };
            else by[x.provider].count++;
          });
          modelProviders = Object.keys(by).map(function (k) { return by[k]; });
        }
        modelStatusLoaded = true;
        if (cb) cb();
      })
      .catch(function () { modelStatusLoaded = true; if (cb) cb(); });
  }
  function paintAllModelPickers() {
    Array.prototype.forEach.call(document.querySelectorAll(".model-picker"), function (box) {
      if (box.__opts) paintModelPicker(box, box.__opts);
    });
  }
  function modelKeyForm(provId, provLabel) {
    var wrap = document.createElement("div");
    wrap.className = "model-key-form";
    var title = document.createElement("div");
    title.className = "model-key-title";
    title.textContent = "给 " + provLabel + " 填 API，验证通了就收起这里";
    var keyI = document.createElement("input");
    keyI.type = "password"; keyI.className = "model-key-input";
    keyI.placeholder = "粘贴 API Key（只存本机）"; keyI.autocomplete = "off";
    var urlI = document.createElement("input");
    urlI.type = "text"; urlI.className = "model-key-url";
    urlI.placeholder = "接口地址（留空用默认，一般不用改）";
    var btn = document.createElement("button");
    btn.type = "button"; btn.className = "model-key-btn"; btn.textContent = "接通并列出模型";
    var msg = document.createElement("div");
    msg.className = "model-key-msg";
    btn.addEventListener("click", function () {
      var key = keyI.value.trim();
      if (!key) { msg.textContent = "先把 API Key 粘进来"; return; }
      btn.disabled = true; btn.textContent = "正在接通并搜索…"; msg.textContent = "";
      api("/api/onboarding/models/discover", {
        method: "POST", headers: reqHeaders(),
        body: JSON.stringify({ provider: provId, api_key: key, base_url: urlI.value.trim() })
      }).then(function (d) {
        if (d && d.ok) {
          modelKeyOpen = null;
          // 后端已把这个账号实际可用的模型存下来：重新拉状态，这家变绿、列出真实模型
          loadModelStatus(function () { if (prefsSchema) renderPrefs(prefsSchema); });
        } else {
          msg.textContent = (d && d.message) || "没通，检查一下 key";
          btn.disabled = false; btn.textContent = "重试";
        }
      }).catch(function () {
        msg.textContent = "请求失败，看看后端还在不在";
        btn.disabled = false; btn.textContent = "重试";
      });
    });
    wrap.appendChild(title); wrap.appendChild(keyI); wrap.appendChild(urlI);
    wrap.appendChild(btn); wrap.appendChild(msg);
    return wrap;
  }
  // ===== 模型体检：点一下，软件自己筛可用、测快慢、分贵贱（2026-12-01）=====
  function modelFitBar(pid, pv) {
    var fi = pv.fitness || {};
    var bar = document.createElement("div");
    bar.className = "model-fit-bar";
    var txt = document.createElement("span");
    txt.className = "model-fit-text";
    if (fi.busy) {
      txt.textContent = "正在体检：逐个试能不能用，顺便测快慢和花费…";
    } else if (!fi.ts) {
      txt.textContent = "还没体检。点一下让它自己筛，不用你一个个试。";
    } else {
      var mins = Math.max(0, Math.round((Date.now() / 1000 - fi.ts) / 60));
      txt.textContent = "体检于 " + (mins < 1 ? "刚刚" : mins + " 分钟前") +
        " · 可用 " + (fi.checked || 0) + " 个" +
        (fi.excluded ? " · 排除 " + fi.excluded + " 个" : "") +
        (fi.stale ? "（已过期）" : "");
    }
    var btn = document.createElement("button");
    btn.type = "button"; btn.className = "model-fit-btn";
    btn.textContent = fi.busy ? "体检中…" : (fi.ts ? "重新体检" : "自动体检");
    btn.disabled = !!fi.busy;
    btn.addEventListener("click", function () { startFitness(pid, btn); });
    bar.appendChild(txt); bar.appendChild(btn);
    return bar;
  }

  function startFitness(pid, btn) {
    if (btn) { btn.disabled = true; btn.textContent = "体检中…"; }
    api("/api/onboarding/models/fitness", {
      method: "POST", headers: reqHeaders(),
      body: JSON.stringify({ provider: pid })
    }).then(function (d) {
      if (!d || !d.ok) { if (btn) { btn.disabled = false; btn.textContent = "重试"; } return; }
      var tries = 0;
      var timer = setInterval(function () {
        tries++;
        loadModelStatus(function () {
          paintAllModelPickers();
          var busy = (modelProviders || []).some(function (p) { return p.fitness && p.fitness.busy; });
          if (!busy || tries > 50) clearInterval(timer);
        });
      }, 3000);
    }).catch(function () {
      if (btn) { btn.disabled = false; btn.textContent = "重试"; }
    });
  }

  var RETIRED_ACTIVE = {
    "deepseek:deepseek-chat": "deepseek:deepseek-flash", "deepseek:deepseek-reasoner": "deepseek:deepseek-flash",
    "kimi:kimi-latest": "kimi:kimi-k3.1-pro", "glm:glm-4-flash": "glm:glm-4.7-flash",
    "qwen:qwen-turbo": "qwen:qwen-flash",
    "siliconflow:deepseek-ai/DeepSeek-V3": "deepseek:deepseek-flash", "siliconflow:Qwen/Qwen2.5-72B-Instruct": "deepseek:deepseek-flash"
  };
  var modelExpanded = {};          // 每家展开/收起状态
  function modelLabel(key) {
    // "deepseek-flash" → "Flash"，"glm-5.3" → "5.3"，保留可辨认的型号名
    var mid = String(key || "").split(":").slice(1).join(":");
    var name = mid.replace(/^(deepseek-|doubao-seed-|glm-|kimi-|qwen-)/i, "");
    return name || mid;
  }
  function makeModelRow(v, st, cur, opts, box, pid) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "model-opt model-child" + (v === cur ? " active" : "");
    btn.setAttribute("data-model", v);
    var dot = document.createElement("i");
    dot.className = "model-dot " + (st.ok ? "on" : "off");
    var nm = document.createElement("span");
    nm.className = "model-opt-name";
    nm.textContent = modelLabel(v) + "　" + (st.skill || "");
    nm.title = v + "｜" + (st.skill || "") + "｜" + (st.tier || "");
    var hint = document.createElement("small");
    hint.className = "model-opt-hint";
    hint.textContent = st.tier || "";
    btn.appendChild(dot); btn.appendChild(nm); btn.appendChild(hint);
    // 体检徽标：延迟 · 贵/便宜 · 慎用（没体检过就没有）
    if (st.badge) {
      var bd = document.createElement("em");
      bd.className = "model-badge" +
        (st.verdict === "slow" || st.verdict === "empty" ? " warn" :
         (st.verdict === "fast" && st.price === "cheap" ? " pick" : ""));
      bd.textContent = st.badge;
      bd.title = (st.sample ? "样例：" + st.sample + "｜" : "") + (st.thinking ? "思考型，会先想很久再开口" : "");
      btn.appendChild(bd);
    }
    // 一次对话大概吃多少 token（2026-12-01 用户要求：选之前就知道会花多少）
    if (st.tok_in) {
      var tk = document.createElement("small");
      tk.className = "model-tok";
      var o = st.tok_out || (st.price === "expensive" ? 300 : (st.price === "cheap" ? 80 : 150));
      var txt = "≈" + (st.tok_in / 1000).toFixed(1) + "k 入";
      if (o > 0) txt += " + " + (o >= 1000 ? (o / 1000).toFixed(1) + "k" : o) + " 出";
      txt += " token/句";
      if (st.tok_reas > 0) txt += "（含思考 " + (st.tok_reas / 1000).toFixed(1) + "k）";
      tk.textContent = txt;
      tk.title = st.tok_out > 0
        ? "按今天的真实账单均值估算：系统提示 + 记忆 + 最近几轮，大概这么多输入。"
        : "这家没排上实测，按档位估的输出；输入按今天的账单均值算。";
      btn.appendChild(tk);
    }
    // 贵 + 思考型：明确警告可能突破"思考深度"上限
    if (st.thinking && st.price === "expensive") {
      var w = document.createElement("small");
      w.className = "model-warn";
      w.textContent = "⚠ 思考型 · 花费较多 · 时间较长：可能突破「思考深度」上限，一句多烧 1–3k token；没回会去掉上限自动重试一次";
      btn.appendChild(w);
    }
    btn.addEventListener("click", function () {
      if (v === cur) return;
      if (!st.ok) { modelKeyOpen = pid; paintModelPicker(box, opts); return; }
      savePref("llm.active", v);
    });
    return btn;
  }
  function paintModelPicker(box, opts) {
    box.innerHTML = "";
    var curRaw = String(pref("llm.active", "ark:doubao-seed-character-260628"));
    var cur = RETIRED_ACTIVE[curRaw] || curRaw;   // 旧模型名：后端已迁移，前端高亮也跟着迁移
    modelProviders.forEach(function (pv) {
      var pid = String(pv.id);
      var on = !!pv.ok;
      // 默认全收起：用户点才展开（2026-12-01 用户要求，别一进设置满屏模型）
      var expanded = modelExpanded[pid] === undefined ? false : modelExpanded[pid];
      var line = document.createElement("div");
      line.className = "model-prov-line";

      var head = document.createElement("button");
      head.type = "button";
      head.className = "model-opt model-prov" + (String(cur).indexOf(pid + ":") === 0 ? " active" : "");
      head.setAttribute("data-provider", pid);
      var dot = document.createElement("i");
      dot.className = "model-dot " + (on ? "on" : "off");
      var nm = document.createElement("span");
      nm.className = "model-opt-name"; nm.textContent = String(pv.label);
      var hint = document.createElement("small");
      hint.className = "model-opt-hint";
      var fi0 = pv.fitness || {};
      hint.textContent = !pv.has_key ? "没填 Key"
        : (on ? (pv.count || 0) + " 个可用" + (fi0.excluded ? " · 排除 " + fi0.excluded : "") + (fi0.busy ? " · 体检中" : "") : "失效");
      head.appendChild(dot); head.appendChild(nm); head.appendChild(hint);
      head.addEventListener("click", function () {
        // 灰的：点厂家名 = 展开填 Key；绿的：点名字 = 展开/收起模型
        if (!on) { modelKeyOpen = pid; modelExpanded[pid] = true; }
        else { modelExpanded[pid] = !expanded; modelKeyOpen = null; }
        paintModelPicker(box, opts);
      });

      // 展开/收起按钮（每家都有，用户明确要求）
      var toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "model-fold" + (expanded ? " open" : "");
      toggle.setAttribute("data-fold", pid);
      toggle.setAttribute("aria-label", (expanded ? "收起" : "展开") + pv.label);
      toggle.textContent = expanded ? "收起" : "展开";
      toggle.addEventListener("click", function () {
        modelExpanded[pid] = !expanded;
        if (!expanded) modelKeyOpen = null;
        paintModelPicker(box, opts);
      });

      line.appendChild(head); line.appendChild(toggle);
      box.appendChild(line);

      if (expanded) {
        if (!on) box.appendChild(modelKeyForm(pid, pv.label));
        if (pv.has_key) {
          box.appendChild(modelFitBar(pid, pv));
          var kids = Object.keys(modelStatusMap).filter(function (k) { return modelStatusMap[k].provider === pid; });
          kids.forEach(function (k) {
            box.appendChild(makeModelRow(k, modelStatusMap[k], cur, opts, box, pid));
          });
        }
      }
    });
  }

  // ===== 语音面板：和文字模型一样的绿/灰状态点 + 填 Key + 音色更换（2026-12-01）=====
  var voiceStatus = null, voiceKeyOpen = null, voiceSpeakerOpen = {};   // 音色面板每家独立展开/收起
  var voiceProbeTimer = null, voiceShowAll = {};                        // 逐音色检测进度 / 是否显示未开通
  function loadVoiceStatus(cb) {
    fetch("/api/voice/status", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) { voiceStatus = d; if (cb) cb(); })
      .catch(function () { voiceStatus = null; if (cb) cb(); });
  }
  function probeText(d) {
    if (!d) return "";
    if (d.running) {
      return "正在检测 " + (d.done || 0) + "/" + (d.total || 0) +
        "（可用 " + (d.ok || 0) + "，未开通 " + (d.fail || 0) + "）…";
    }
    if (d.error) return "检测失败：" + d.error;
    if (d.cached_at) {
      var t = new Date(d.cached_at * 1000);
      return "上次检测：" + t.toLocaleString() + "，可用 " + (d.ok || 0) +
        " / 共 " + (d.done || d.total || 0);
    }
    return "还没检测过；点「检测可用音色」会逐个试，约半分钟。";
  }
  function pollVoiceProbe(repaint, box) {
    if (voiceProbeTimer) { clearTimeout(voiceProbeTimer); voiceProbeTimer = null; }
    function tick() {
      fetch("/api/voice/probe/status", { cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          var line = box.querySelector("[data-voice-probe-line]");
          if (line) line.textContent = probeText(d);
          if (d && d.running) {
            voiceProbeTimer = setTimeout(tick, 1500);
          } else {
            voiceProbeTimer = null;
            loadVoiceStatus(function () { repaint(box); syncVoiceSig(); });
          }
        })
        .catch(function () { voiceProbeTimer = setTimeout(tick, 3000); });
    }
    tick();
  }
  function startVoiceProbe(provider, repaint, box, force) {
    if (voiceProbeTimer) { clearTimeout(voiceProbeTimer); voiceProbeTimer = null; }
    api("/api/voice/probe", {
      method: "POST", headers: reqHeaders(),
      body: JSON.stringify({ provider: provider, force: !!force })
    }).then(function (d) {
      if (!d || !d.ok) {
        var line = box.querySelector("[data-voice-probe-line]");
        if (line) line.textContent = (d && d.error) || "检测启动失败";
        return;
      }
      pollVoiceProbe(repaint, box);
    }).catch(function () {
      var line = box.querySelector("[data-voice-probe-line]");
      if (line) line.textContent = "检测请求失败，看看后端还在不在";
    });
  }
  function voiceKeyForm(pv, repaint, box) {
    var wrap = document.createElement("div");
    wrap.className = "model-key-form voice-key-form";
    var title = document.createElement("div");
    title.className = "model-key-title";
    title.textContent = "给 " + pv.label + " 填语音 Key；" + (pv.id === "bailian" ? "音色填 voice 参数（如 longanhuan_v3.6），不是中文名" : "音色 ID 从控制台音色库复制");
    var keyI = document.createElement("input");
    keyI.type = "password"; keyI.className = "model-key-input";
    keyI.placeholder = "粘贴语音 API Key（只存本机）"; keyI.autocomplete = "off";
    var btn = document.createElement("button");
    btn.type = "button"; btn.className = "model-key-btn"; btn.textContent = "验证并保存";
    var msg = document.createElement("div");
    msg.className = "model-key-msg";
    btn.addEventListener("click", function () {
      var key = keyI.value.trim();
      if (!key) { msg.textContent = "先把语音 Key 粘进来"; return; }
      btn.disabled = true; btn.textContent = "正在验证…"; msg.textContent = "";
      api("/api/voice/check", {
        method: "POST", headers: reqHeaders(),
        body: JSON.stringify({ provider: pv.id, api_key: key, speaker_id: "" })
      }).then(function (d) {
        msg.textContent = d && d.message || "";
        btn.disabled = false; btn.textContent = "重试";
        if (d && d.ok) {
          voiceKeyOpen = null;
          if (d.need_speaker) voiceSpeakerOpen[pv.id] = true;   // Key 收下了，顺手把音色面板摊开
          loadVoiceStatus(function () { repaint(box); syncVoiceSig(); });
          if (d.probe && d.probe.running) {
            setTimeout(function () { pollVoiceProbe(repaint, box); }, 100);
          }
        }
      }).catch(function () {
        msg.textContent = "请求失败，看看后端还在不在";
        btn.disabled = false; btn.textContent = "重试";
      });
    });
    wrap.appendChild(title); wrap.appendChild(keyI); wrap.appendChild(btn); wrap.appendChild(msg);
    return wrap;
  }
  function voiceSpeakerForm(pv, repaint, box) {
    var wrap = document.createElement("div");
    wrap.className = "model-key-form voice-speaker-form";
    var current = String(pv.speaker || "");
    var title = document.createElement("div");
    title.className = "model-key-title";
    title.textContent = "音色（当前：" + (current || "未设置") + "）— 下拉选，或手动填 ID";
    var msg = document.createElement("div");
    msg.className = "model-key-msg";
    var hasProbe = !!(pv.probe && (pv.probe.done || pv.probe.cached_at));
    var curInfo = (pv.voices || []).filter(function (v) { return v.id === current; })[0];
    if (curInfo && curInfo.state === "noauth") {
      msg.textContent = "当前音色没开通（" + (curInfo.resource || "") + "），换一个能用的 2.0 音色。";
    }
    var probeRow = null, probeLine = null;
    if (pv.id === "doubao") {
      probeRow = document.createElement("div");
      probeRow.className = "voice-probe-row";
      var probeBtn = document.createElement("button");
      probeBtn.type = "button"; probeBtn.className = "model-key-btn";
      probeBtn.textContent = (pv.probe && pv.probe.cached_at) ? "重新检测可用音色" : "检测可用音色";
      probeBtn.addEventListener("click", function () {
        probeBtn.disabled = true; probeBtn.textContent = "正在检测…";
        startVoiceProbe(pv.id, repaint, box, true);
      });
      probeRow.appendChild(probeBtn);
      probeLine = document.createElement("div");
      probeLine.className = "model-key-msg";
      probeLine.setAttribute("data-voice-probe-line", "1");
      probeLine.textContent = probeText(pv.probe);
    }

    // 两条路共用的落地逻辑：先让后端真合成一句验证，通了才写库、才说"换好了"
    // （以前是直接写库不验证：挑到 1.0/2.0 版本对不上的、或这家压根没填 Key 的，
    //   界面照样显示换好了，一点播放才发现跑不通）
    function applyVoice(v, how) {
      if (!v) { msg.textContent = "先选或填一个音色"; return; }
      msg.textContent = "正在验证「" + v + "」…";
      api("/api/voice/check", {
        method: "POST", headers: reqHeaders(),
        body: JSON.stringify({ provider: pv.id, speaker_id: v })
      }).then(function (d) {
        if (!d || !d.ok) {
          msg.textContent = (d && d.message) || "这个音色没验证通过，换一个试试";
          return;                      // 没通过就不写库，圆点还会变灰
        }
        clearTtsCache();               // 旧音色的音频全作废，老消息再点就是新声音
        title.textContent = "音色（当前：" + v + "）— 下拉选，或手动填 ID";
        msg.textContent = "换好了（" + how + "），现在用 " + v;
        if (voiceStatus) {
          (voiceStatus.providers || []).forEach(function (x) {
            if (x.id === pv.id) { x.speaker = v; x.ok = true; }
          });
          voiceStatus.active = pv.id;
        }
        loadVoiceStatus(function () { syncVoiceSig(); });
      }).catch(function () {
        msg.textContent = "请求失败，看看后端还在不在";
      });
    }

    // 路径一：下拉列表，列出该家全部音色，选中即生效。音色多（豆包180个）就配个搜索框。
    if ((pv.voices || []).length) {
      var usable = (pv.voices || []).filter(function (v) { return v.state === "ok"; }).length;
      var search = document.createElement("input");
      search.type = "text"; search.className = "model-key-input voice-search";
      search.placeholder = "搜音色名 / ID（" + (hasProbe ? "可用 " + usable + " / " : "") +
        "共 " + (pv.voices || []).length + " 个）";
      search.setAttribute("data-voice-search", pv.id);
      var showWrap = document.createElement("label");
      showWrap.className = "voice-show-all";
      var showCb = document.createElement("input");
      showCb.type = "checkbox"; showCb.checked = !!voiceShowAll[pv.id];
      showCb.addEventListener("change", function () {
        voiceShowAll[pv.id] = showCb.checked;
        fillSel(search.value);
      });
      showWrap.appendChild(showCb);
      showWrap.appendChild(document.createTextNode(" 显示未开通/不可用的音色"));
      var sel = document.createElement("select");
      sel.className = "pref-select voice-select";
      sel.size = 5;   // 显示 5 行，滑动选；比原生下拉好找
      sel.setAttribute("data-voice-select", pv.id);
      function fillSel(q) {
        q = String(q || "").trim().toLowerCase();
        sel.innerHTML = "";
        var showAll = !!voiceShowAll[pv.id];
        var matched = (pv.voices || []).filter(function (v) {
          if (!showAll && hasProbe && (v.state === "noauth" || v.state === "badvoice")) return false;
          return !q || (v.id + " " + v.label).toLowerCase().indexOf(q) >= 0;
        });
        matched.forEach(function (v) {
          var label = v.label;
          if (v.state === "noauth") label += " · 未开通";
          else if (v.state === "badvoice") label += " · 不可用";
          else if (v.state === "error") label += " · 超时";
          var o = document.createElement("option");
          o.value = v.id; o.textContent = label;
          if (v.id === current) o.selected = true;
          sel.appendChild(o);
        });
        // 当前音色被过滤掉（没开通 / 不在列表里）：补一项，别让用户找不到现在用的
        var currentShown = matched.some(function (v) { return v.id === current; });
        if (!q && current && !currentShown) {
          var o2 = document.createElement("option");
          o2.value = current;
          o2.textContent = "当前音色：" + current +
            (curInfo && curInfo.state === "noauth" ? "（未开通）" : "");
          o2.selected = true;
          sel.appendChild(o2);
        }
      }
      fillSel("");
      search.addEventListener("input", function () { fillSel(search.value); });
      // 选了不立即生效——旁边出现「确定」按钮，点了才换，用户能看清选的是哪个
      var confirm = document.createElement("button");
      confirm.type = "button"; confirm.className = "model-key-btn voice-confirm";
      confirm.textContent = "确定用这个"; confirm.style.display = "none";
      confirm.setAttribute("data-voice-confirm", pv.id);
      sel.addEventListener("change", function () {
        if (!sel.value) { confirm.style.display = "none"; return; }
        var picked = sel.selectedOptions && sel.selectedOptions[0]
          ? sel.selectedOptions[0].textContent : sel.value;
        msg.textContent = "已选「" + picked + "」，点「确定用这个」生效";
        confirm.style.display = "";
      });
      confirm.addEventListener("click", function () {
        if (!sel.value) return;
        applyVoice(sel.value, "下拉选");
        confirm.style.display = "none";
      });
      wrap.appendChild(search);
      wrap.appendChild(showWrap);
      wrap.appendChild(sel);
      wrap.appendChild(confirm);
    }

    // 路径二：手动填 ID（复刻音色、不在列表里的冷门音色）
    var manual = document.createElement("div");
    manual.className = "voice-manual";
    var spkI = document.createElement("input");
    spkI.type = "text"; spkI.className = "model-key-input";
    spkI.placeholder = pv.id === "bailian" ? "手动填 voice 参数，如 longanhuan_v3.1" : "手动填音色 ID，如 zh_female_vv_uranus_bigtts";
    var btn = document.createElement("button");
    btn.type = "button"; btn.className = "model-key-btn"; btn.textContent = "更换";
    btn.addEventListener("click", function () {
      var v = spkI.value.trim();
      if (!v) { msg.textContent = "先填一个音色 ID / voice 参数"; return; }
      applyVoice(v, "手动填");
      spkI.value = "";   // 换完清空，方便下次再换
    });
    manual.appendChild(spkI); manual.appendChild(btn);
    wrap.appendChild(manual);

    // 说明文档：去哪找音色 ID、填什么格式。默认收起，别铺满屏。
    var help = document.createElement("details");
    help.className = "pref-teach-fold voice-help";
    var summary = document.createElement("summary");
    summary.textContent = "怎么找音色 ID / 填什么格式（点开看）";
    help.appendChild(summary);
    var body = document.createElement("div");
    body.className = "voice-help-body";
    var isBailian = pv.id === "bailian";
    body.innerHTML = isBailian
      ? '<p>1. 百炼的语音 Key 和文字 Key 是同一个，不用另外申请。</p>'
        + '<p>2. 音色要填 <b>voice 参数</b>（一串拼音，如 <code>longanhuan_v3.1</code>），<b>不是</b>「龙安欢」这种中文名。上面下拉里已经把中文名和参数对应好了，直接选最省事。</p>'
        + '<p>3. 想用更多音色：阿里云百炼控制台 → 模型工作室 → 语音合成 → 音色列表，找对应模型的 voice 参数。注意音色和模型版本绑定，v3.1 的音色配 v3.1 模型，不能混用。</p>'
        + '<p>4. 复刻音色（你训的专属声音）用控制台给的 ID，选上面「手动填」贴进来即可。</p>'
      : '<p>1. 豆包音色要填 <b>音色 ID / speaker</b>（形如 <code>zh_female_vv_uranus_bigtts</code>），不是中文名。</p>'
        + '<p>2. 去火山引擎控制台 → 豆包语音 → 音色库，选中心色后「复制音色 ID」。官方音色有几百个，这里只列了常用的几个，其余用上面「手动填」贴进来。</p>'
        + '<p>3. 自己复刻的声音，ID 形如 <code>S_NxxxT7k1</code>，也在音色库里复制。</p>';
    help.appendChild(body);
    wrap.appendChild(help);

    // 标题放最上、反馈紧跟操作区：把前面先建好的两个节点插到最前
    wrap.insertBefore(title, wrap.firstChild);
    wrap.insertBefore(msg, help);   // 反馈放在填写区和说明之间
    if (probeRow) {
      wrap.insertBefore(probeRow, help);
      wrap.insertBefore(probeLine, help);
      if (pv.probe && pv.probe.running) {
        setTimeout(function () { pollVoiceProbe(repaint, box); }, 50);
      }
    }
    return wrap;
  }
  function paintVoicePicker(box) {
    box.innerHTML = "";
    if (!voiceStatus) {
      // 老后端没这个接口：给个静态提示
      var t = document.createElement("div");
      t.className = "pref-tip-static";
      t.textContent = "语音状态加载失败，刷新页面重试。";
      box.appendChild(t);
      return;
    }
    function repaint(b) { paintVoicePicker(b); }
    (voiceStatus.providers || []).forEach(function (pv) {
      var pid = String(pv.id);
      var on = !!pv.ok;
      var active = String(voiceStatus.active || "system") === pid;
      var line = document.createElement("div");
      line.className = "model-prov-line";

      var head = document.createElement("button");
      head.type = "button";
      head.className = "model-opt model-prov" + (active ? " active" : "");
      head.setAttribute("data-voice-provider", pid);
      var dot = document.createElement("i");
      dot.className = "model-dot " + (on ? "on" : "off");
      var nm = document.createElement("span");
      nm.className = "model-opt-name"; nm.textContent = String(pv.label);
      var hint = document.createElement("small");
      hint.className = "model-opt-hint";
      hint.textContent = pid === "system" ? "不用填 Key"
        : (!pv.has_key ? "没填 Key" : (pv.need_speaker ? "还没选音色" : (on ? "已接通" : "失效")));
      head.appendChild(dot); head.appendChild(nm); head.appendChild(hint);
      head.addEventListener("click", function () {
        // 接通的：选中它当当前语音；没接通的：展开填 Key
        if (on) {
          savePref("voice.provider", pid);
          voiceStatus.active = pid;
          repaint(box);
        } else {
          voiceKeyOpen = (voiceKeyOpen === pid) ? null : pid;
          repaint(box);
        }
      });
      // 展开/收起：灰家控制填 Key 表单；绿家控制音色面板（用户要明确能收起来）
      var opened = on ? (voiceSpeakerOpen[pid] === true) : (voiceKeyOpen === pid);
      var toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "model-fold" + (opened ? " open" : "");
      toggle.setAttribute("data-voice-fold", pid);
      toggle.textContent = opened ? "收起" : "展开";
      toggle.addEventListener("click", function () {
        if (on) voiceSpeakerOpen[pid] = !voiceSpeakerOpen[pid];
        else voiceKeyOpen = (voiceKeyOpen === pid) ? null : pid;
        repaint(box);
      });
      line.appendChild(head); line.appendChild(toggle);
      box.appendChild(line);

      if (voiceKeyOpen === pid && !on) box.appendChild(voiceKeyForm(pv, repaint, box));
      // 接通的非 system 厂家：点「展开」才显示音色面板，默认收起
      if (on && pid !== "system" && voiceSpeakerOpen[pid]) box.appendChild(voiceSpeakerForm(pv, repaint, box));
    });
    box.appendChild(voiceprintPanel());
  }

  /* 声音识别：记你自己的音色，别人说话时气泡下会标「听着不像你」。 */
  function voiceprintPanel() {
    var wrap = document.createElement("div");
    wrap.className = "vp-panel";
    var head = document.createElement("div");
    head.className = "vp-head";
    head.innerHTML = '<b>声音识别</b><span class="vp-state">读取中…</span>';
    wrap.appendChild(head);
    var sub = document.createElement("div");
    sub.className = "vp-sub";
    sub.textContent = "前 3 段你自己说的话会自动记下音色；以后换别人对着麦说，语音气泡下会标「听着不像你」。";
    wrap.appendChild(sub);
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "vp-reset";
    btn.textContent = "忘掉我的音色，重新记";
    btn.style.display = "none";
    wrap.appendChild(btn);

    function paint(st) {
      var state = head.querySelector(".vp-state");
      if (!st || !st.enrolled) {
        state.textContent = "还没记下";
        state.className = "vp-state off";
        sub.textContent = "还没记下你的音色：连着说满 3 段语音后自动登记，不用手动建。";
        btn.style.display = "none";
        return;
      }
      var n = Number(st.samples || 0);
      state.textContent = "已记下 · " + n + " 段";
      state.className = "vp-state on";
      sub.textContent = "已经记住你的音色（" + n + " 段样本" + (st.updated ? "，最近 " + st.updated : "") +
        "）。别人拿你的麦说话时，气泡下会标「听着不像你」。";
      btn.style.display = "";
    }

    api("/api/voice/voiceprint").then(paint).catch(function () {
      var state = head.querySelector(".vp-state");
      state.textContent = "读不出来";
      state.className = "vp-state off";
    });
    btn.addEventListener("click", function () {
      if (!confirm("忘掉已经记下的音色？下次要再说满 3 段才会重新记。")) return;
      api("/api/voice/voiceprint/reset", { method: "POST", headers: reqHeaders(), body: "{}" })
        .then(function () { api("/api/voice/voiceprint").then(paint); })
        .catch(function () { alert("重置失败，检查后端。"); });
    });
    return wrap;
  }

  function loadChannelStatus(box) {
    api("/api/channel/status").then(function (d) {
      if (!box || !box.parentNode) return;
      var ok = !!(d && d.connected);
      var mode = (d && d.label) ? d.label : "关";
      var detail = (d && d.detail) || "";
      var who = (d && d.who) ? ("（" + d.who + "）") : "";
      var probe = (d && d.last_probe) || {};
      box.innerHTML =
        '<div class="pref-info-line"><span>当前通道</span><b>' + mode + '</b></div>' +
        '<div class="channel-state"><i class="model-dot ' + (ok ? "on" : "off") + '"></i>' +
        (ok ? "已连接" : "没连上") + (detail ? "：" + detail : "") + who + '</div>' +
        (probe.at ? '<div class="pref-info-sub">上次探测 ' + (probe.at || "") + "：" +
          (probe.ok ? "通了" : "没通（" + (probe.message || "") + "）") + '</div>' : "") +
        '<div class="pref-info-sub">消息不在本软件里弹窗：QQ 出现在机器人私聊窗口，飞书出现在那个应用的私聊窗口。跟桌面共用同一份记忆。' +
        '两条通道下面各跟着自己的搭建步骤，点开就能照着建。</div>';
    }).catch(function () {
      if (box) box.innerHTML = '<div class="pref-info-sub">状态读不出来，检查后端。</div>';
    });
  }

  function runChannelProbe() {
    api("/api/channel/probe", { method: "POST", headers: reqHeaders(), body: "{}" })
      .then(function (d) {
        alert((d && d.ok ? "通了：" : "没通：") + ((d && d.message) || ""));
        if (prefsSchema) renderPrefs(prefsSchema);
      }).catch(function () { alert("探测请求失败，检查后端。"); });
  }

  function prefRow(it) {
    var row = document.createElement("div");
    row.className = "pref-row" + (it.ready === false ? " disabled" : "");

    // 聊天通道：只显示当前选中那条的凭证，其余收起来（别五六个框一起铺出来）
    if (it.key.indexOf("channel.") === 0 && it.type !== "radio" &&
        it.key !== "channel.status" && it.key !== "action.channel_probe") {
      var m0 = String(pref("channel.mode", "off") || "off");
      var g0 = it.key.indexOf("channel.qq_") === 0 ? "qq"
        : it.key.indexOf("channel.feishu_") === 0 ? "feishu" : "";
      if (g0 && g0 !== m0) { row.style.display = "none"; return row; }
    }

    var left = document.createElement("div");
    left.className = "pref-left";
    var lab = document.createElement("span");
    lab.className = "pref-label";
    lab.textContent = it.label;
    left.appendChild(lab);

    // 说明藏在问号里，不铺大段文字
    var info = document.createElement("button");
    info.className = "pref-info";
    info.type = "button";
    info.textContent = "?";
    info.addEventListener("click", function (e) {
      e.stopPropagation();
      closePrefTip();
      var tip = document.createElement("div");
      tip.className = "pref-tip";
      tip.textContent = it.desc || "暂无说明";
      document.body.appendChild(tip);
      var r = info.getBoundingClientRect();
      tip.style.top = (window.scrollY + r.bottom + 6) + "px";
      tip.style.right = "16px";
      tip.setAttribute("data-tip", "1");
      setTimeout(function () { document.addEventListener("click", closePrefTip, { once: true }); }, 0);
    });
    left.appendChild(info);

    if (it.ready === false) {
      var soon = document.createElement("span");
      soon.className = "pref-soon";
      soon.textContent = "即将支持";
      left.appendChild(soon);
    }

    row.appendChild(left);

    if (it.type === "background") {
      row.style.flexDirection = "column";
      row.style.alignItems = "stretch";
      left.style.marginBottom = "8px";
      var bgParts = backgroundRow(it);
      mountBackgroundRow(bgParts, it);
      row.appendChild(bgParts.wrap);
    } else if (it.type === "font") {
      // 字体：下拉 + 一行示例。留空=该位置保持系统字体。
      row.style.flexDirection = "column";
      row.style.alignItems = "stretch";
      left.style.marginBottom = "8px";
      var fbar = document.createElement("div");
      fbar.className = "font-pick-bar";
      var fsel = document.createElement("select");
      fsel.className = "pref-select font-select";
      fillFontSelect(fsel, it);
      var fpv = document.createElement("div");
      fpv.className = "font-preview";
      fpv.setAttribute("data-font-preview", it.key);
      fpv.textContent = "小桌今天不想改那张表。";
      fbar.appendChild(fsel);
      fbar.appendChild(fpv);
      row.appendChild(fbar);
      fsel.addEventListener("change", function () { savePref(it.key, fsel.value); });
    } else if (it.type === "info") {
      // 只读信息展示：从设置接口的 runtime 读数据显示（如模型花费），不写库
      row.style.flexDirection = "column";
      row.style.alignItems = "stretch";
      left.style.marginBottom = "6px";
      var ibox = document.createElement("div");
      ibox.className = "pref-info-box";
      ibox.setAttribute("data-info", it.key);
      if (it.key === "channel.status") {
        // 聊天通道状态：绿点=已连接，灰点=没连上；下面写为什么
        ibox.innerHTML = '<div class="pref-info-sub">正在读通道状态…</div>';
        loadChannelStatus(ibox);
        row.appendChild(ibox);
        return row;
      }
      var rt = (window.__runtimeSettings && window.__runtimeSettings.billing) || {};
      var today = rt.today || {}, total = rt.total || {};
      function money(v) { return "¥" + Number(v || 0).toFixed(2); }
      ibox.innerHTML =
        '<div class="pref-info-line"><span>今日花费（估算）</span><b>约 ' + money(today.cost) + '</b></div>' +
        '<div class="pref-info-line"><span>历史总花费（估算）</span><b>约 ' + money(total.cost) + '</b></div>' +
        '<div class="pref-info-sub">' + (today.date || "") + ' 已用 ' + (today.calls || 0) + ' 次；' +
        (total.days || 0) + ' 天共 ' + (total.calls || 0) + ' 次调用' +
        (total.since ? '（自 ' + total.since + '）' : '') + '</div>' +
        '<div class="pref-info-sub">DeepSeek 按高峰/空闲分时段算，节假日未剔除；部分模型用参考价。' +
        '仅供参考，准确数字请到各家控制台查。</div>';
      // 目录自动更新：音色库/价格每周联网抓官方页；可手动立即更新
      var cat = (window.__runtimeSettings && window.__runtimeSettings.catalog) || {};
      var catLine = document.createElement("div");
      catLine.className = "pref-info-sub catalog-line";
      catLine.textContent = "目录：音色和价格每周自动更新；上次 " + (cat.at || "还没抓过") +
        (cat.ok === false ? "（失败，用旧数据）" : "");
      var catBtn = document.createElement("button");
      catBtn.type = "button"; catBtn.className = "model-key-btn catalog-refresh";
      catBtn.textContent = "立即更新";
      catBtn.addEventListener("click", function () {
        catBtn.disabled = true; catBtn.textContent = "正在更新…";
        api("/api/settings/refresh-catalog", { method: "POST", headers: reqHeaders() })
          .then(function (d) {
            catBtn.disabled = false; catBtn.textContent = "立即更新";
            catLine.textContent = d && d.ok
              ? "更新完成：" + (cat.at || "刚刚") + "。音色/价格已刷新，设置关掉重开可见。"
              : "更新失败，继续使用旧数据";
          }).catch(function () {
            catBtn.disabled = false; catBtn.textContent = "重试";
            catLine.textContent = "更新请求失败，检查后端";
          });
      });
      ibox.appendChild(catLine); ibox.appendChild(catBtn);
      row.appendChild(ibox);
    } else if (it.type === "textarea") {
      // 自定义说法：整行改成上下排布，文本框放满宽
      row.style.flexDirection = "column";
      row.style.alignItems = "stretch";
      var ta = document.createElement("textarea");
      ta.className = "pref-textarea";
      ta.rows = 4;
      ta.value = String(pref(it.key, it.default) || "");
      ta.placeholder = (it.placeholder !== undefined) ? it.placeholder : (it.desc || "");
      var tmr = null;
      ta.addEventListener("input", function () {
        if (tmr) clearTimeout(tmr);
        tmr = setTimeout(function () { savePref(it.key, ta.value); }, 500); // 停手半秒再存，别每敲一个字都写库
      });
      left.style.marginBottom = "8px";
      row.appendChild(ta);

      // 自动学会的规矩（聊天里说一句记下的）：只在这里展示 + 撤销，
      // 让用户看得见、收得回——对话是输入，不是不可逆的生效按钮。
      if (it.key === "persona.speaking_rules") {
        var teachBox = document.createElement("div");
        teachBox.className = "pref-teach-box";
        renderTeachingRules(teachBox, ta);
        row.appendChild(teachBox);
      }
    } else if (it.type === "radio") {
      // 四态单选：一次只能走一条（2026-12-01 聊天通道）
      row.style.flexDirection = "column";
      row.style.alignItems = "stretch";
      left.style.marginBottom = "8px";
      var rbox = document.createElement("div");
      rbox.className = "channel-picker";
      var curMode = String(pref(it.key, it.default) || "off");
      (it.options || []).forEach(function (o) {
        var line = document.createElement("label");
        line.className = "channel-opt" + (String(o.value) === curMode ? " active" : "");
        var radio = document.createElement("input");
        radio.type = "radio";
        radio.name = "channel-mode";
        radio.value = String(o.value);
        radio.checked = String(o.value) === curMode;
        var txt = document.createElement("div");
        txt.className = "channel-opt-txt";
        var nm = document.createElement("b");
        nm.textContent = String(o.label || o.value);
        var ds = document.createElement("small");
        ds.textContent = String(o.desc || "");
        txt.appendChild(nm); txt.appendChild(ds);
        line.appendChild(radio); line.appendChild(txt);
        radio.addEventListener("change", function () {
          savePref(it.key, String(o.value));
          // 换通道：凭证区跟着换、状态重新拉（等设置落库回来再重画，不然状态条还是旧的那条）
          setTimeout(function () { if (prefsSchema) renderPrefs(prefsSchema); }, 900);
        });
        rbox.appendChild(line);
      });
      row.appendChild(rbox);
    } else if (it.type === "switch") {
      var sw = document.createElement("label");
      sw.className = "pref-switch";
      var inp = document.createElement("input");
      inp.type = "checkbox";
      inp.checked = !!pref(it.key, it.default);
      if (it.ready === false) inp.disabled = true;
      inp.addEventListener("change", function () { savePref(it.key, inp.checked); });
      var knob = document.createElement("i");
      sw.appendChild(inp); sw.appendChild(knob);
      row.appendChild(sw);
    } else if (it.key === "llm.active" && it.type === "select") {
      // 模型选择：状态点 + 灰的就地填 key（原来的原生下拉换成自定义列表）
      row.style.flexDirection = "column";
      row.style.alignItems = "stretch";
      left.style.marginBottom = "8px";
      var mbox = document.createElement("div");
      mbox.className = "model-picker";
      mbox.__opts = it.options;
      row.appendChild(mbox);
      if (!modelStatusLoaded && !modelStatusLoading) {
        modelStatusLoading = true;
        loadModelStatus(function () { modelStatusLoading = false; paintAllModelPickers(); });
      } else {
        paintModelPicker(mbox, it.options);
      }
    } else if (it.key === "voice.provider" && it.type === "select") {
      // 语音厂家：和文字模型一样的绿/灰点 + 填 Key + 音色更换
      row.style.flexDirection = "column";
      row.style.alignItems = "stretch";
      left.style.marginBottom = "8px";
      var vbox = document.createElement("div");
      vbox.className = "model-picker voice-picker";
      vbox.__voice = true;
      row.appendChild(vbox);
      loadVoiceStatus(function () { paintVoicePicker(vbox); });
      // voice.api_key / voice.speaker_id 两个原生字段不再单独显示，面板里已包含
    } else if ((it.key === "voice.api_key" || it.key === "voice.speaker_id")) {
      row.style.display = "none";   // 收进语音面板里，避免重复
    } else if (it.type === "select") {
      var sel = document.createElement("select");
      sel.className = "pref-select";
      var curVal = String(pref(it.key, it.default));
      var seenVals = {};
      (it.options || []).forEach(function (o) {
        // 选项三种写法都要吃：纯字符串 / [value, label] / {value, label}。
        // 纯字符串曾经被当成数组取 o[0]，"标准" 被截成 "标"（#68 踩到）。
        var v, t2;
        if (typeof o === "string") { v = o; t2 = o; }
        else if (Array.isArray(o)) { v = o[0]; t2 = o.length > 1 ? o[1] : o[0]; }
        else if (o && typeof o === "object") {
          v = (o.value !== undefined) ? o.value : o[0];
          t2 = (o.label !== undefined) ? o.label : (o[1] !== undefined ? o[1] : v);
        } else { v = o; t2 = o; }
        seenVals[String(v)] = true;
        var op = document.createElement("option");
        op.value = String(v);
        op.textContent = String(t2 === undefined ? v : t2);
        if (curVal === String(v)) op.selected = true;
        sel.appendChild(op);
      });
      if (it.allow_custom) {
        if (curVal && !seenVals[curVal]) {
          var opCur = document.createElement("option");
          opCur.value = curVal;
          opCur.textContent = curVal + "（自定义）";
          opCur.selected = true;
          sel.appendChild(opCur);
        }
        var opCustom = document.createElement("option");
        opCustom.value = "__custom__";
        opCustom.textContent = "自定义模型 ID…";
        sel.appendChild(opCustom);
      }
      sel.addEventListener("change", function () {
        if (it.allow_custom && sel.value === "__custom__") {
          var custom = window.prompt("输入模型 ID / 名称：", "");
          if (!custom || !custom.trim()) {
            sel.value = curVal;
            return;
          }
          savePref(it.key, custom.trim());
          if (prefsSchema) renderPrefs(prefsSchema);
          return;
        }
        savePref(it.key, sel.value);
      });
      row.appendChild(sel);
    } else if (it.type === "slider") {
      if (it.key === "llm.thinking_budget" && !currentModelSupportsThinking()) {
        row.style.display = "none";   // 当前模型不吃这个参数，就别摆出来误导人
        return row;
      }
      var wrap = document.createElement("div");
      wrap.style.display = "flex";
      wrap.style.alignItems = "center";
      wrap.style.gap = "8px";
      var rng = document.createElement("input");
      rng.type = "range";
      rng.min = it.min !== undefined ? it.min : 0;
      rng.max = it.max !== undefined ? it.max : 100;
      rng.step = it.step || 1;
      rng.value = String(pref(it.key, it.default));
      rng.style.width = "120px";
      var val = document.createElement("span");
      val.style.fontSize = "12px";
      val.style.color = "var(--muted)";
      val.style.minWidth = "54px";
      val.style.textAlign = "right";
      var fmt = function (v) {
        var n = Number(v);
        if (n === 0) return "关";
        return n + (it.unit ? " " + it.unit : "");
      };
      val.textContent = fmt(rng.value);
      rng.addEventListener("input", function () { val.textContent = fmt(rng.value); });
      rng.addEventListener("change", function () { savePref(it.key, rng.value); });
      wrap.appendChild(rng);
      wrap.appendChild(val);
      row.appendChild(wrap);
    } else if (it.type === "text") {
      var inp = document.createElement("input");
      inp.type = it.secret ? "password" : "text";
      inp.className = "pref-text";
      inp.style.width = "190px";
      inp.style.padding = "5px 8px";
      inp.style.fontSize = "12.5px";
      inp.style.border = "1px solid var(--border)";
      inp.style.borderRadius = "8px";
      inp.style.background = "var(--card)";
      inp.style.color = "var(--ink)";
      inp.placeholder = it.placeholder || "不填也行";
      var curVal = String(pref(it.key, it.default) || "");
      if (it.secret) {
        // 后端不再返回 secret 原文：已配置只显示占位，留空保存表示“不修改”。
        inp.value = "";
        if (it.configured) inp.placeholder = "已配置，留空保持不变";
      } else {
        inp.value = curVal;
      }
      inp.addEventListener("change", function () {
        var v = inp.value.trim();
        if (it.secret) {
          if (!v && it.configured) return;          // 留空 = 保持原 Key
          if (v) {
            it.configured = true;
            inp.value = "";
            inp.placeholder = "已配置，留空保持不变";
          }
        }
        savePref(it.key, v);
      });
      row.appendChild(inp);
    } else if (it.type === "action") {
      var btn = document.createElement("button");
      btn.className = (it.key === "action.channel_probe" || it.key === "action.channel_guide") ? "model-key-btn" : "pref-danger-btn";
      btn.type = "button";
      btn.textContent = it.label;
      btn.addEventListener("click", function () { runDangerAction(it.key); });
      row.removeChild(left);
      row.appendChild(btn);
      row.insertBefore(left, btn);
    }
    return row;
  }

  function closePrefTip() {
    var old = document.querySelectorAll('[data-tip="1"]');
    for (var i = 0; i < old.length; i++) old[i].parentNode.removeChild(old[i]);
  }

  // 三条通道各自的搭建说明（模板在 index.html，跟着通道字段后面长出来）
  function channelGuide(which) {
    var ids = { qq: "tplGuideQQ", feishu: "tplGuideFeishu", onebot: "tplGuideOnebot" };
    var tpl = document.getElementById(ids[which] || "");
    if (!tpl || !tpl.content) return null;
    var node = tpl.content.firstElementChild.cloneNode(true);
    var t = node.querySelector(".cg-toggle");
    var body = node.querySelector(".cg-body");
    if (t && body) {
      t.addEventListener("click", function () {
        var open = body.hidden;
        body.hidden = !open;
        node.classList.toggle("open", open);
        var more = t.querySelector(".cg-more");
        if (more) more.textContent = open ? "收起" : "点开看步骤";
      });
    }
    var cp = node.querySelector(".cg-copy");
    if (cp) {
      cp.addEventListener("click", function () {
        var pre = node.querySelector(".guide-pre");
        var txt = pre ? pre.textContent : "";
        function done() { cp.textContent = "已复制"; setTimeout(function () { cp.textContent = "复制这段指令"; }, 1500); }
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(txt).then(done).catch(function () { done(); });
        } else {
          var ta = document.createElement("textarea");
          ta.value = txt; document.body.appendChild(ta); ta.select();
          try { document.execCommand("copy"); } catch (e) {}
          document.body.removeChild(ta); done();
        }
      });
    }
    return node;
  }

  function runDangerAction(key) {
    if (key === "action.clear_memory") {
      openClearConfirm();
    } else if (key === "action.channel_probe") {
      runChannelProbe();
    } else if (key === "action.export_memory") {
      api("/api/settings/export-memory", { method: "POST", headers: reqHeaders() })
        .then(function (d) { alert(d.ok ? "已导出到：\n" + d.path : "导出失败：" + (d.error || "")); })
        .catch(function () { alert("导出失败。"); });
    }
  }

  var autoPlayBtn = document.getElementById("autoPlayBtn");

  function syncAutoPlayBtn() {
    if (!autoPlayBtn) return;
    var on = !!state.autoPlay;
    autoPlayBtn.classList.toggle("on", on);
    autoPlayBtn.classList.toggle("off", !on);
    autoPlayBtn.title = on ? "自动播放语音（开，点击关闭）" : "自动播放语音（关，点击开启）";
    autoPlayBtn.setAttribute("aria-pressed", on ? "true" : "false");
  }

  if (autoPlayBtn) {
    autoPlayBtn.addEventListener("click", function () {
      state.autoPlay = !state.autoPlay;
      saveState();
      syncAutoPlayBtn();
      if (!state.autoPlay) {           // 关掉时把正在播的停掉
        audioEl.pause();
        audioEl.currentTime = 0;
        playingSeq = null;
        updatePlayBtns();
      }
    });
    syncAutoPlayBtn();
  }

  /* 「别打扰」：一小时 / 到明早 / 关掉。开着时不出声、不主动开口，但照常回话 */
  var focusBtn = document.getElementById("focusBtn");
  var focusMenu = document.getElementById("focusMenu");
  var focusNote = document.getElementById("focusNote");
  var focusState = { on: false, until: 0, auto: false };
  window.__focusOn = false;

  function paintFocus() {
    window.__focusOn = !!(focusState.on || focusState.auto);
    if (!focusBtn) return;
    focusBtn.classList.toggle("active", !!focusState.on);
    focusBtn.setAttribute("aria-pressed", focusState.on ? "true" : "false");
    var left = Math.max(0, Math.round((focusState.until - Date.now()) / 60000));
    focusBtn.title = focusState.on
      ? ("别打扰中（还剩约 " + left + " 分钟，点击调整）")
      : (focusState.auto ? "全屏中：自动安静（点击可手动设时长）" : "别打扰");
    if (focusNote) {
      focusNote.textContent = focusState.on
        ? "正在进行，还剩约 " + left + " 分钟。它不会再主动开口。"
        : (focusState.auto ? "检测到你全屏，已经自动安静了。" : "它还会回你，只是不主动开口、不自动出声");
    }
  }

  function loadFocus() {
    api("/api/focus").then(function (d) {
      focusState = { on: !!(d && d.on), until: (d && d.until) || 0, auto: !!(d && d.auto) };
      paintFocus();
    }).catch(function () {});
  }

  function setFocus(minutes) {
    api("/api/focus", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ minutes: minutes })
    }).then(function (d) {
      focusState = { on: !!(d && d.on), until: (d && d.until) || 0 };
      paintFocus();
      if (focusMenu) focusMenu.hidden = true;
    }).catch(function () {});
  }

  if (focusBtn) {
    focusBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      if (focusMenu) focusMenu.hidden = !focusMenu.hidden;
    });
    if (focusMenu) {
      focusMenu.addEventListener("click", function (e) {
        var b = e.target.closest ? e.target.closest("button[data-focus-min]") : null;
        if (!b) return;
        var v = b.getAttribute("data-focus-min");
        var minutes = 0;
        if (v === "morning") {
          var now = new Date();
          var m = new Date(now.getTime());
          m.setHours(8, 0, 0, 0);
          if (m <= now) m.setDate(m.getDate() + 1);
          minutes = Math.round((m.getTime() - now.getTime()) / 60000);
        } else {
          minutes = parseInt(v, 10) || 0;
        }
        setFocus(minutes);
      });
    }
    document.addEventListener("click", function (e) {
      if (!focusMenu || focusMenu.hidden) return;
      if (focusMenu.contains(e.target) || e.target === focusBtn) return;
      focusMenu.hidden = true;
    });
    loadFocus();
    setInterval(loadFocus, 10000);
  }

  /* 2026-12-01 用户拍板：播放按钮下面那条进度条删掉，「播放」两个字留着，条不要了。 */
  // 2026-11-27：TTS 播放直接驱动机器人说话表情（不依赖免提麦克风）
  audioEl.addEventListener("play", function () {
    if (window.robotTalkVisual) window.robotTalkVisual(true);
    shellPostTalk(true, (VL_PENDING && VL_PENDING.emotion) || lastReplyEmotion);
    voiceLightStartAudio();
  });
  audioEl.addEventListener("pause", function () {
    if (window.robotTalkVisual) window.robotTalkVisual(false);
    shellPostTalk(false, lastReplyEmotion);
    voiceLightStop();
  });
  audioEl.addEventListener("ended", function () {
    if (window.robotTalkVisual) window.robotTalkVisual(false);
    shellPostTalk(false, lastReplyEmotion);
    voiceLightStop();
    VL_PENDING = null;
  });
  audioEl.addEventListener("error", function () {
    voiceLightStop();
    VL_PENDING = null;
  });

  /* 调试：只读地看一眼播放状态（排障用，不影响逻辑） */
  window.__ttsDebug = function () {
    return { seq: playingSeq, paused: audioEl.paused, src: (audioEl.src || '').slice(0, 32),
             dur: audioEl.duration, at: audioEl.currentTime, voice: ttsVoiceSig };
  };

  function updatePlayBtns() {
    var btns = document.querySelectorAll(".play-btn");
    for (var i = 0; i < btns.length; i++) {
      var s = btns[i].getAttribute("data-play");
      var cur = String(playingSeq) === String(s);
      var paused = String(ttsPausedSeq) === String(s);
      btns[i].textContent = cur ? "停止" : (paused ? "继续" : "播放");
    }
    // 状态跟着"真的在出声"走：在放就"在说…"，停了就回在线
    if (playingSeq && !audioEl.paused) setStatus("speaking");
    else if (statusDot.dataset.kind === "speaking") setStatus("online");
  }

  function base64ToBlob(b64, type) {
    var bin = atob(b64);
    var arr = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    return new Blob([arr], { type: type });
  }

  async function blobToWav(blob) {
    var arrayBuffer = await blob.arrayBuffer();
    var audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    var decoded = await audioCtx.decodeAudioData(arrayBuffer);
    var sr = 16000;
    var offline = new OfflineAudioContext(1, Math.ceil(decoded.duration * sr), sr);
    var src = offline.createBufferSource();
    src.buffer = decoded;
    src.connect(offline.destination);
    src.start();
    var rendered = await offline.startRendering();
    audioCtx.close();
    return encodeWav(rendered);
  }

  function encodeWav(buffer) {
    var numCh = 1, sr = buffer.sampleRate, bits = 16;
    var data = buffer.getChannelData(0);
    var buf = new ArrayBuffer(44 + data.length * 2);
    var view = new DataView(buf);
    function wstr(off, s) { for (var i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i)); }
    wstr(0, "RIFF"); view.setUint32(4, 36 + data.length * 2, true); wstr(8, "WAVE");
    wstr(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true);
    view.setUint16(22, numCh, true); view.setUint32(24, sr, true);
    view.setUint32(28, sr * numCh * 2, true); view.setUint16(32, numCh * 2, true);
    view.setUint16(34, bits, true);
    wstr(36, "data"); view.setUint32(40, data.length * 2, true);
    var off = 44;
    for (var i = 0; i < data.length; i++, off += 2) {
      var s = Math.max(-1, Math.min(1, data[i]));
      view.setInt16(off, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return new Blob([view], { type: "audio/wav" });
  }

  /* ===== 语音按钮：点一下开始，再点一下停止并发送 =====
     2026-12-02：删掉原来的“长按说话”抢占。
     它在 pointerdown 就开录音，短按也会被当成一次录音，
     松手后 click 被吞掉，手机上表现就是“点录音没反应”。
     现在只保留 click → toggleVoice：点一下开录，再点一下结束，
     /api/voice/clip 一次完成落盘 + 转文字，然后发成语音气泡。 */


  /* ===== 图片粘贴预览 =====
     后端只有文本通道，所以这里只做"贴进来先看一眼"，不假装能发图。 */
  (function () {
    var prev = document.getElementById("pastePrev");
    var img = document.getElementById("pastePrevImg");
    var x = document.getElementById("pastePrevX");
    if (!prev || !img) return;
    var lastUrl = null;
    function showPaste(file) {
      if (!file || !/^image\//.test(file.type)) return false;
      if (lastUrl) { try { URL.revokeObjectURL(lastUrl); } catch (e) {} }
      lastUrl = URL.createObjectURL(file);
      img.src = lastUrl;
      prev.hidden = false;
      return true;
    }
    function clearPaste() {
      prev.hidden = true;
      img.removeAttribute("src");
      if (lastUrl) { try { URL.revokeObjectURL(lastUrl); } catch (e) {} lastUrl = null; }
    }
    if (x) x.addEventListener("click", clearPaste);
    inputEl.addEventListener("paste", function (e) {
      // K333：总管开启时图片/文件粘贴交给 AI 工作台附件（见 bindAsstAttachments），不再显示本地聊天预览
      if (asst.enabled) return;
      var items = (e.clipboardData && e.clipboardData.items) || [];
      for (var i = 0; i < items.length; i++) {
        if (items[i].kind === "file") {
          var f = items[i].getAsFile();
          if (showPaste(f)) { e.preventDefault(); return; }
        }
      }
    });
    inputEl.addEventListener("dragover", function (e) { if (asst.enabled) return; e.preventDefault(); });
    inputEl.addEventListener("drop", function (e) {
      if (asst.enabled) return;
      var files = (e.dataTransfer && e.dataTransfer.files) || [];
      if (files.length && showPaste(files[0])) e.preventDefault();
    });
    // 发消息后清掉预览（文本照常发）
    if (typeof send === "function") {
      var _send = send;
      send = function () { clearPaste(); return _send.apply(null, arguments); };
    }
    window.__pastePrev = { clear: clearPaste, shown: function () { return !prev.hidden; } };
  })();

  voiceBtn.addEventListener("click", toggleVoice);

  /* ===== 免提常听（连续对话）：麦克风常开 + VAD 自动切句 + 自动发送 =====
     原理：浏览器不能真正"边说边识别"（没有流式 ASR 接口），所以做成：
       麦克风一直开 → 音量检测(VAD) → 停顿 0.8s 认为一句说完 → 立刻 ASR → 自动发送。
     回声抑制：桌宠在播报(TTS)时把 VAD 判定挂起，否则喇叭声会被麦克风当成用户说话，自己听自己无限循环。
  */
  var handsFreeBtn = document.getElementById("handsFreeBtn");
  var hf = { on: false, stream: null, ctx: null, analyser: null, raf: 0,
             chunks: [], rec: null, speaking: false, lastVoice: 0, busy: false };

  var hfSpeakSince = 0;   // 桌宠刚开始出声的时刻
  function hfSpeaking() {
    // 回声抑制只在"刚开口 0.8 秒"内生效——那一下最容易把自己的喇叭声收进去。
    // 之后照常收音，哪怕播报没结束：宁可偶尔收进一点回声，也不能像之前那样卡在
    // m-talk 永远听不见用户说话（用户反馈"它不出声、我说话它也没反应"就是这么来的）。
    var speaking = !!(playingSeq || (audioEl && !audioEl.paused && !audioEl.ended));
    // 通话时全程压住回声：它说话期间别把电话里的播报当成你在说（防止自己接自己）
    if (typeof CALL !== "undefined" && CALL.active && audioEl && !audioEl.paused && !audioEl.ended) return true;
    if (speaking) {
      if (!hfSpeakSince) hfSpeakSince = Date.now();
      if (Date.now() - hfSpeakSince > 800) return false;   // 压制窗口过了就恢复收音
    } else {
      hfSpeakSince = 0;
    }
    return speaking;
  }

  // 2026-11-27：TTS 播放直接驱动说话表情，不再只靠免提 VAD
  // （http 非安全上下文开不了麦克风时，旧链路会断，说话时眼睛不动）。
  function robotTalkVisual(on) {
    if (!window.robotMood) return;
    var rm = document.getElementById("robotMode");
    if (!rm || rm.hidden) { if (!on) window.robotMood(faceExpr, true, faceIntensity); return; }
    if (on) { window.robotSetActivity("talking"); talk.on = true; }
    // 结束说话要强制回情绪脸——否则卡在说话态不动
    else { talk.on = false; window.robotSetActivity("idle"); window.robotMood(faceExpr, true, faceIntensity); }
  }
  window.robotTalkVisual = robotTalkVisual;

  function hfSetFace(state) {
    // 同步机器人眼睛的「行为层」：听你说话 / 等识别 / 它在说 / 空闲。
    // 听和说的时候情绪脸保留（开心地说话还是开心），等识别走思考脸。
    if (window.robotSetActivity) {
      if (state === "listening") window.robotSetActivity("listening");
      else if (state === "talking") window.robotSetActivity("talking");
      else if (state === "thinking") window.robotSetActivity("thinking");
      else window.robotSetActivity("idle");
    }
  }

  function hfStartRecorder() {
    if (!hf.stream || hf.rec) return;
    try {
      hf.chunks = [];
      var rec = new MediaRecorder(hf.stream);   // 用局部引用，onstop 里别读全局 hf.rec（它已被置 null）
      hf.rec = rec;
      rec.ondataavailable = function (e) { if (e.data.size) hf.chunks.push(e.data); };
      rec.onstop = function () {
        var chunks = hf.chunks.slice(); hf.chunks = [];
        if (!chunks.length) return;
        var mime = (rec && rec.mimeType) || "audio/webm";
        hfSendChunk(new Blob(chunks, { type: mime }));
      };
      rec.start();
    } catch (e) { /* 录音启动失败静默，下次 VAD 再试 */ }
  }

  function hfStopRecorder() {
    var rec = hf.rec;
    hf.rec = null;                       // 先清空，避免 onstop 回调重复触发时又 stop
    if (rec && rec.state !== "inactive") {
      try { rec.stop(); } catch (e) {}
    }
  }

  async function hfSendChunk(blob) {
    if (hf.busy) return;                 // 上一句还在识别，丢掉这段，避免叠话
    hf.busy = true;
    hfSetFace("thinking");
    try {
      var wav = await blobToWav(blob);
      var fd = new FormData();
      fd.append("file", wav, "voice.wav");
      var res = await fetch("/api/voice/asr", { method: "POST", body: fd });
      var data = await res.json();
      if (data.ok && data.text && String(data.text).trim()) {
        var heard = String(data.text).trim();
        if (CALL.active) {
          // 2026-12-25：通话中只走语音专线——不写主聊天记录、不显示文字气泡；
          // 挂断后由整段电话录音统一落一条「电话录音」。
          await callSendVoiceTurn(heard);
        } else {
          inputEl.value = heard;
          autoResize();
          send();                          // 直接发，不用手点发送
        }
      }
    } catch (e) { /* 识别失败不打断常听 */ }
    hf.busy = false;
    if (hf.on) hfSetFace("listening");
  }

  function hfTick() {
    if (!hf.on) return;
    if (hfSpeaking()) {
      // 桌宠在说话：停录、清缓冲，防回声
      if (hf.rec) { hfStopRecorder(); }
      hfSetFace("talking");
    } else {
      var data = new Uint8Array(hf.analyser.frequencyBinCount);
      hf.analyser.getByteTimeDomainData(data);
      var sum = 0;
      for (var i = 0; i < data.length; i++) { var d = (data[i] - 128) / 128; sum += d * d; }
      var rms = Math.sqrt(sum / data.length);
      var VOICE = 0.012;   // 音量阈值（手机麦克风增益低，调低才收得到轻声）
      if (rms > VOICE) {
        hf.lastVoice = Date.now();
        if (!hf.rec) hfStartRecorder();
        hfSetFace("listening");
      } else if (hf.rec && Date.now() - hf.lastVoice > 700) {
        // 停说 0.8 秒 → 认为一句说完 → 送识别
        hfStopRecorder();
      }
    }
    hf.raf = requestAnimationFrame(hfTick);
  }

  async function toggleHandsFree() {
    if (hf.on) {
      hf.on = false;
      cancelAnimationFrame(hf.raf);
      hfStopRecorder();
      if (hf.stream) hf.stream.getTracks().forEach(function (t) { t.stop(); });
      hf.stream = null;
      if (hf.ctx) { try { hf.ctx.close(); } catch (e) {} hf.ctx = null; }
      if (handsFreeBtn) { handsFreeBtn.classList.remove("on"); handsFreeBtn.setAttribute("aria-pressed", "false"); }
      hfSetFace("idle");
      if (window.robotMood) window.robotMood(faceExpr);
      return;
    }
    // 开：先解锁音频（iOS 要求用户手势），再要麦克风权限
    unlockAudio();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { micUnavailableTip(); return; }
    try {
      hf.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (e) { micUnavailableTip("麦克风权限被拒绝，检查浏览器有没有允许录音"); return; }
    hf.ctx = new (window.AudioContext || window.webkitAudioContext)();
    var src = hf.ctx.createMediaStreamSource(hf.stream);
    hf.analyser = hf.ctx.createAnalyser();
    hf.analyser.fftSize = 1024;
    src.connect(hf.analyser);            // 不连 destination，避免自己听见自己
    hf.on = true;
    hf.lastVoice = Date.now();
    if (handsFreeBtn) { handsFreeBtn.classList.add("on"); handsFreeBtn.setAttribute("aria-pressed", "true"); }
    hfSetFace("listening");
    hf.raf = requestAnimationFrame(hfTick);
  }
  if (handsFreeBtn) handsFreeBtn.addEventListener("click", toggleHandsFree);

  /* ---------- 设置面板 ---------- */

  /* 顶栏页签：默认只留「对话」，其余在这里勾（2026-12-05 主人定） */
  var SHELL_TABS_KEY = "shell.tabs";
  var SHELL_TABS_ALL = [
    ["memory", "记忆"], ["diary", "日记本"], ["galaxy", "记忆星图"],
    ["timeline", "事件树"], ["chatlog", "聊天记录"], ["moments", "朋友圈"]
  ];
  function readShellTabs() {
    try {
      var raw = localStorage.getItem(SHELL_TABS_KEY);
      if (!raw) return ["chat"];
      var a = JSON.parse(raw);
      return (Array.isArray(a) && a.length) ? a : ["chat"];
    } catch (e) { return ["chat"]; }
  }
  function writeShellTabs(arr) {
    if (arr.indexOf("chat") < 0) arr.unshift("chat");
    try { localStorage.setItem(SHELL_TABS_KEY, JSON.stringify(arr)); } catch (e) {}
    try { window.parent.postMessage({ shellTabs: arr }, "*"); } catch (e) {}
  }
  function renderTabsPick() {
    var box = document.getElementById("tabsPick");
    if (!box) return;
    var on = readShellTabs();
    box.innerHTML = "";
    SHELL_TABS_ALL.forEach(function (pair) {
      var id = pair[0];
      var lab = document.createElement("label");
      lab.className = "tabs-pick-item";
      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = on.indexOf(id) >= 0;
      cb.addEventListener("change", function () {
        var cur = readShellTabs().filter(function (x) { return x !== "chat"; });
        if (cb.checked) { if (cur.indexOf(id) < 0) cur.push(id); }
        else { cur = cur.filter(function (x) { return x !== id; }); }
        writeShellTabs(cur);
      });
      lab.appendChild(cb);
      lab.appendChild(document.createTextNode(pair[1]));
      box.appendChild(lab);
    });
  }
  renderTabsPick();

  function openAssistantSettings() {
    openSettings("assistant");
  }

  function openSettings(mode) {
    applySettingsMode(mode);
    loadPrefs();
    tokenInput.value = state.accessToken;
    settingsPanel.classList.remove("hidden");
    refreshSafety();
    refreshWeather();
    if (window.loadDataBox) window.loadDataBox();
  }

  // 主窗口的「设置抽屉」：如果这个页面是被壳以 ?embed=settings 打开的，
  // 就只显示设置面板本身（隐藏聊天区、顶栏、输入条），关掉走抽屉那边。
  if (/(\?|&)embed=settings(&|$)/.test(location.search)) {
    document.body.classList.add("embed-settings");
    try { openSettings(); } catch (e) { /* 晚点再开一次也无所谓 */ }
  }

  // 天气：城市 + 开关（默认关，用户自己填了并勾上才查）
  var cityInput = document.getElementById("cityInput");
  var weatherToggle = document.getElementById("weatherToggle");
  var weatherNote = document.getElementById("weatherNote");
  function refreshWeather() {
    if (!cityInput || !weatherToggle) return;
    fetch("/api/features")
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var f = (d.features || []).filter(function (x) { return x.key === "weather"; })[0];
        weatherToggle.checked = !!(f && f.enabled);
      })
      .catch(function () {});
    fetch("/api/weather")
      .then(function (r) { return r.json(); })
      .then(function (d) {
        cityInput.value = d.city || "";
        if (d.line && weatherNote) weatherNote.textContent = "当前：" + d.line;
      })
      .catch(function () {});
  }

  function saveWeather() {
    if (!cityInput) return Promise.resolve();
    var city = cityInput.value.trim();
    // 输入框还没被异步填上时，不能把已经保存的地址当成“用户清空”误删
    if (!city) return Promise.resolve();
    var on = !!weatherToggle.checked;
    return fetch("/api/weather", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ city: city })
    })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok) { alert(d.error || "城市没认出来，换个写法试试"); return; }
        return fetch("/api/features", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key: "weather", enabled: on && !!city })
        });
      });
  }
  function closeSettings() {
    if (document.body.classList.contains("embed-settings")) {
      try { parent.postMessage({ shellCloseDrawer: true }, "*"); } catch (e) {}
    }
    settingsPanel.classList.add("hidden");
  }

  // embed=settings 时 openSettings() 跑在 cityInput 赋值之前，天气城市会一直是空框；
  // 这里等变量都就绪后再补一次，设置里才看得到当前地址。
  if (document.body.classList.contains("embed-settings")) refreshWeather();

  // 安全通道状态：模型通道挂了要看得见，不能默认「安全还在」
  var safetyTag = document.getElementById("safetyTag");
  var safetyNote = document.getElementById("safetyNote");
  function refreshSafety() {
    if (!safetyTag || !safetyNote) return;
    fetch("/api/health")
      .then(function (r) { return r.json(); })
      .then(function (h) {
        if (h.safety === "degraded") {
          safetyTag.textContent = "已降级";
          safetyTag.style.color = "#d9534f";
          safetyTag.style.borderColor = "#d9534f";
          var c = (h.safety_detail && h.safety_detail.consecutive) || 0;
          safetyNote.textContent =
            "模型通道不可用（连续 " + c + " 次），当前只剩离线兜底，隐晦危机可能漏检。请检查 API 额度 / 网络。";
        } else {
          safetyTag.textContent = "正常";
          safetyTag.style.color = "";
          safetyTag.style.borderColor = "";
          safetyNote.textContent = "危机检测走「关键词 + 模型」双通道，当前均正常。";
        }
      })
      .catch(function () {
        safetyTag.textContent = "无法获取";
        safetyNote.textContent = "健康检查接口没有响应，服务可能异常。";
      });
  }

  // 监护人占位：点击显示/收起说明（V2 暂未开放）
  var guardianBtn = document.getElementById("guardianBtn");
  var guardianNote = document.getElementById("guardianNote");
  if (guardianBtn && guardianNote) {
    guardianBtn.addEventListener("click", function () {
      guardianNote.classList.toggle("hidden");
    });
  }

  settingsBtn.addEventListener("click", openSettings);
  if (asstCfgBtn) asstCfgBtn.addEventListener("click", openAssistantSettings);
  settingsClose.addEventListener("click", closeSettings);
  settingsPanel.addEventListener("click", function (e) {
    if (e.target === settingsPanel) closeSettings();
  });

  saveSettingsBtn.addEventListener("click", function () {
    state.accessToken = tokenInput.value.trim();
    saveState();
    saveWeather().then(function () {
      closeSettings();
      boot();
    }).catch(function () {
      closeSettings();
      boot();
    });
  });

  newSessionBtn.addEventListener("click", function () {
    state.sessionId = null;
    state.lastAckedSeq = 0;
    state.outbox = [];
    state.forceNewSession = true;   // 这是用户明确点“开始新会话”，不能再接回今天最近的会话
    saveState();
    messagesEl.innerHTML = "";
    closeSettings();
    boot();
  });

  /* ---------- 输入 ---------- */
  function autoResize() {
    inputEl.style.height = "auto";
    inputEl.style.height = Math.min(inputEl.scrollHeight, 120) + "px";
  }
  sendBtn.addEventListener("click", send);
  inputEl.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); return; }
    // ↑：输入框空着时，把刚才那句捞回来（像终端的历史，不覆盖正在写的东西）
    // 2026-11-22 用户问过「有没有快捷键」，答没有——这次补上
    if (e.key === "ArrowUp" && !inputEl.value.trim() && window.__lastSent) {
      e.preventDefault();
      inputEl.value = window.__lastSent;
      autoResize();
      inputEl.setSelectionRange(inputEl.value.length, inputEl.value.length);
    }
  });
  // Esc：关掉当面那层（设置面板 / 手机弹层 / 选形象）
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    var closed = false;
    var panel = document.getElementById("settingsPanel");
    if (panel && !panel.classList.contains("hidden")) {
      document.getElementById("settingsClose").click();
      closed = true;
    }
    var gp = document.getElementById("genderPick");
    if (gp && gp.classList.contains("on")) { gp.classList.remove("on"); closed = true; }
    var mm = document.getElementById("mobMask");
    if (mm && mm.classList.contains("on")) { mm.classList.remove("on"); closed = true; }
    if (closed) e.preventDefault();
  });
  inputEl.addEventListener("input", autoResize);

  /* K314：AI 工作台总管的窗口附件（选文件 / 拖拽上传）
     K332：不再只认输入栏——文件拖到对话页任意位置都弹遮罩并交给总管；壳那边拖进的文件通过 postMessage 转过来 */
  (function bindAsstAttachments() {
    var btn = document.getElementById("asstAttachBtn");
    var fi = document.getElementById("asstFileInput");
    var bar = document.querySelector(".inputbar");
    var mask = document.getElementById("asstDropMask");
    var offTimer = 0;
    var depth = 0;
    if (btn && fi) {
      btn.addEventListener("click", function () {
        if (asst.enabled && asst.uploading === 0) fi.click();
      });
      fi.addEventListener("change", function () {
        if (fi.files && fi.files.length) asstUploadFiles(fi.files);
        fi.value = "";
      });
    }
    function hasFiles(e) {
      var dt = e && e.dataTransfer;
      if (!dt) return false;
      if (dt.types && Array.prototype.indexOf.call(dt.types, "Files") >= 0) return true;
      return !!(dt.files && dt.files.length);
    }
    function paintMask(state) {
      if (!mask) return;
      clearTimeout(offTimer); offTimer = 0;
      mask.dataset.state = state || "on";
      var t = document.getElementById("asstDropTitle");
      var sub = document.getElementById("asstDropSub");
      if (state === "off") {
        if (t) t.textContent = "先开启 AI 工作台总管";
        if (sub) sub.textContent = "点顶栏 AI 工作台按钮开启后，再把文件拖进来或粘贴截图";
      } else {
        if (t) t.textContent = "松手，把文件交给小桌";
        if (sub) sub.textContent = "发给 AI 工作台总管 · 最多 8 个，单个不超过 100MB";
      }
      mask.hidden = false;
    }
    function hideMask() { if (mask) mask.hidden = true; }
    function hideMaskLater(ms) {
      clearTimeout(offTimer);
      offTimer = setTimeout(function () { offTimer = 0; hideMask(); }, ms);
    }
    function friendlyPasteFile(file) {
      var name = String(file.name || "");
      if (!name || name === "image.png" || name === "image.jpg" || name === "image.jpeg") {
        var now = new Date();
        var p = function (n) { return ("0" + n).slice(-2); };
        var type = String(file.type || "");
        var ext = "png";
        if (/jpeg|jpg/i.test(type) || /jpe?g/i.test(name)) ext = "jpg";
        else if (/gif/i.test(type)) ext = "gif";
        else if (/webp/i.test(type)) ext = "webp";
        var label = /^image\//i.test(type) || ext !== "png" ? "粘贴截图_" : "粘贴附件_";
        name = label + now.getFullYear() + p(now.getMonth() + 1) + p(now.getDate()) + "_" + p(now.getHours()) + p(now.getMinutes()) + p(now.getSeconds()) + "." + ext;
        try { return new File([file], name, { type: type || "image/png", lastModified: Date.now() }); } catch (e) { return file; }
      }
      return file;
    }
    function clipboardFiles(cd) {
      if (!cd) return [];
      var out = [], i;
      if (cd.files && cd.files.length) {
        for (i = 0; i < cd.files.length; i++) if (cd.files[i]) out.push(friendlyPasteFile(cd.files[i]));
        if (out.length) return out;
      }
      var items = cd.items || [];
      for (i = 0; i < items.length; i++) {
        if (items[i] && items[i].kind === "file") {
          var f = null;
          try { f = items[i].getAsFile(); } catch (err) {}
          if (f) out.push(friendlyPasteFile(f));
        }
      }
      return out;
    }
    function acceptFiles(files) {
      var arr = Array.prototype.slice.call(files || []);
      if (!arr.length) return;
      if (!asst.enabled) { paintMask("off"); hideMaskLater(2400); return; }
      asstUploadFiles(arr);
    }
    document.addEventListener("dragenter", function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth += 1;
      if (!offTimer) paintMask(asst.enabled ? "on" : "off");
      if (bar) bar.classList.toggle("dragging", asst.enabled && !!(e.target && e.target.closest && e.target.closest(".inputbar")));
    });
    document.addEventListener("dragover", function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault();
      try { e.dataTransfer.dropEffect = "copy"; } catch (err) {}
      if (mask && mask.hidden) paintMask(asst.enabled ? "on" : "off");
      if (bar) bar.classList.toggle("dragging", asst.enabled && !!(e.target && e.target.closest && e.target.closest(".inputbar")));
    });
    document.addEventListener("dragleave", function (e) {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0 && (!e.relatedTarget || !document.documentElement.contains(e.relatedTarget))) {
        if (!offTimer) hideMask();
        if (bar) bar.classList.remove("dragging");
      }
    });
    window.addEventListener("dragleave", function (e) {
      if (!e.relatedTarget) {
        depth = 0;
        if (!offTimer) hideMask();
        if (bar) bar.classList.remove("dragging");
      }
    });
    document.addEventListener("drop", function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      if (!offTimer) hideMask();
      if (bar) bar.classList.remove("dragging");
      acceptFiles(e.dataTransfer && e.dataTransfer.files);
    });
    document.addEventListener("paste", function (e) {
      var files = clipboardFiles(e.clipboardData);
      if (!files.length) return;
      if (!asst.enabled) return; // 未开启总管时保留原有本地聊天图片粘贴预览
      e.preventDefault();
      acceptFiles(files);
    });
    window.addEventListener("message", function (ev) {
      var d = ev && ev.data;
      if (!d || !d.asstDropFiles) return;
      acceptFiles(d.asstDropFiles);
    });
  })();

  /* ---------- K661 跨窗口语音仲裁 + 主窗显隐 ----------
     主窗 index.html、独立对话窗 mini_chat.html 同源共享 localStorage。
     同一时刻只有一个窗口能出声；一个窗口开始播，另一个立即停声。 */
  window.__mainWinHidden = false;
  window.addEventListener("message", function (ev) {
    var d = ev && ev.data;
    if (!d || d.type !== "deskpet:win-vis") return;
    window.__mainWinHidden = d.visible === false;
    if (window.__mainWinHidden) {
      cancelReplyQueue();
      if (typeof voiceLightStop === "function") voiceLightStop();
    }
  });
  if (window.VoiceBus && typeof window.VoiceBus.onStop === "function") {
    window.VoiceBus.onStop(function (info) {
      if (info && info.role === "main") return;
      // 另一扇窗开始说话/被用户启用：本窗立刻停声，绝不叠音。
      if (playingSeq !== null || systemSpeaking) {
        cancelReplyQueue();
      } else {
        try { audioEl.pause(); } catch (e) {}
        if (typeof voiceLightStop === "function") voiceLightStop();
        voicePlayEnd();
      }
    });
  }

  boot();

  /* 外层壳（shell.html）导航栏图标 → 点这里对应的按钮。
     开关逻辑只有这一份，电脑/手机端同一套。点完回报状态给壳高亮图标。 */
  (function () {
    var MAP = { deskSwitchBtn: "navDesk", autoPlayBtn: "navSound",
                robotBtn: "navRobot", handsFreeBtn: "navMic" };
    function report(id) {
      var b = document.getElementById(id);
      if (!b || !window.parent || window.parent === window) return;
      var ap = b.getAttribute("aria-pressed");
      var on = ap !== null ? (ap === "true") : b.classList.contains("on");
      // 机器人按钮没有 on 态：它在黑屏打开时才算 on
      if (id === "robotBtn") {
        var rm = document.getElementById("robotMode");
        on = !!(rm && !rm.hidden);
      }
      try { window.parent.postMessage({ navState: { id: MAP[id] || "", on: !!on } }, "*"); } catch (e) {}
    }
    window.addEventListener("message", function (ev) {
      var d = ev.data || {};
      if (!d.navClick) return;
      var b = document.getElementById(d.navClick);
      if (b) { b.click(); setTimeout(function () { report(d.navClick); }, 120); }
    });
    // 初始状态回报一次
    Object.keys(MAP).forEach(function (id) { setTimeout(function () { report(id); }, 400); });
  })();


  /* 清空记忆的确认弹层：不弹浏览器原生 confirm。
     原生弹窗的问题是「连点两下确定」就过了，用户根本没看写了什么。
     这里要求：看清要删什么 + 亲手打字确认，才允许点。 */
  function openClearConfirm() {
    var stats = null;
    var mask = document.createElement("div");
    mask.className = "cm-mask";
    var box = document.createElement("div");
    box.className = "cm-box";
    box.innerHTML =
      '<div class="cm-title">清空全部记忆</div>' +
      '<div class="cm-body" id="cmBody">正在统计要删除的内容…</div>' +
      '<div class="cm-note">删之前会自动存一份备份放在数据目录里，后悔了还能捞回来。</div>' +
      '<label class="cm-label">想清楚的话，在下面输入「清空」两个字</label>' +
      '<input class="cm-input" id="cmInput" placeholder="清空" autocomplete="off">' +
      '<div class="cm-actions">' +
      '<button class="ghost-btn" id="cmCancel">算了</button>' +
      '<button class="cm-ok" id="cmOk" disabled>确定清空</button>' +
      '</div>';
    document.body.appendChild(mask);
    document.body.appendChild(box);

    var body = box.querySelector("#cmBody");
    var input = box.querySelector("#cmInput");
    var ok = box.querySelector("#cmOk");
    var cancel = box.querySelector("#cmCancel");

    api("/api/settings/memory-stats")
      .then(function (d) {
        stats = d;
        body.innerHTML =
          "将删除 <b>" + d.messages + "</b> 条对话、" +
          "<b>" + d.memories + "</b> 条记忆，" +
          (d.since ? "最早一条是 <b>" + d.since + "</b>。" : "") +
          "<br><span style='color:#d9534f'>清空之后它就不认识你了，这套也找不回来。</span>";
      })
      .catch(function () { body.textContent = "统计失败，但仍然可以清空——请自己判断。"; });

    input.addEventListener("input", function () {
      ok.disabled = input.value.trim() !== "清空";
    });
    cancel.addEventListener("click", close);
    mask.addEventListener("click", close);
    function close() {
      if (mask.parentNode) mask.parentNode.removeChild(mask);
      if (box.parentNode) box.parentNode.removeChild(box);
    }

    ok.addEventListener("click", function () {
      ok.disabled = true;
      ok.textContent = "正在清空…";
      api("/api/settings/clear-memory", { method: "POST", headers: reqHeaders() })
        .then(function (d) {
          close();
          var tip = document.createElement("div");
          tip.className = "cm-toast";
          tip.innerHTML = "已清空。" + (d && d.backup ? "<br><span style='font-size:12px;opacity:.8'>备份留在：" + d.backup + "</span>" : "");
          document.body.appendChild(tip);
          setTimeout(function () { location.reload(); }, 2200);
        })
        .catch(function () {
          ok.disabled = false;
          ok.textContent = "确定清空";
          alert("清空失败，看下服务是否在运行。");
        });
    });
  }


  function renderProfileBox(root) {
    var box = document.createElement("div");
    box.className = "pref-group";
    var t = document.createElement("div");
    t.className = "pref-group-title";
    t.textContent = "🙋 你俩的样子";
    box.appendChild(t);

    // —— 你 ——
    box.appendChild(profileRow("你", userProfile, true));
    // —— 它 ——
    box.appendChild(profileRow("它", botProfile, false));

    var note = document.createElement("div");
    note.className = "guardian-note";
    note.textContent = "头像和名字只存在你电脑上，不会上传。年龄、职业这些不用填——它会在跟你聊天的时候慢慢知道。";
    box.appendChild(note);

    root.appendChild(box);
  }

  function profileRow(label, prof, isUser) {
    var wrap = document.createElement("div");
    wrap.className = "profile-block";

    var row = document.createElement("div");
    row.className = "pref-row";

    var av = document.createElement("div");
    av.className = "avatar profile-avatar";
    if (prof.avatar) {
      var img = document.createElement("img");
      img.src = prof.avatar;
      img.className = "avatar-img";
      av.appendChild(img);
    } else if (prof.nickname) {
      av.textContent = prof.nickname.slice(0, 1);
    } else {
      av.textContent = isUser ? "我" : "桌";
    }

    var up = document.createElement("button");
    up.className = "ghost-btn";
    up.type = "button";
    up.textContent = isUser ? "换我的头像" : "换它的头像";
    up.addEventListener("click", function () {
      pickImage(function (dataUrl) {
        prof.avatar = dataUrl;
        if (isUser) { repaintUserAvatars(); } else { repaintBotAvatars(); }
        saveProfile();
        if (av.firstChild && av.firstChild.tagName === "IMG") {
          av.firstChild.src = dataUrl;
        } else {
          av.innerHTML = "";
          var i2 = document.createElement("img");
          i2.src = dataUrl; i2.className = "avatar-img";
          av.appendChild(i2);
        }
      });
    });

    row.appendChild(av);
    row.appendChild(up);
    wrap.appendChild(row);

    // 它这一行再加一个「用内置形象」：清掉自定义头像，才会跟着性别/表情变
    if (!isUser) {
      var rowBack = document.createElement("div");
      rowBack.className = "pref-row";
      var backBtn = document.createElement("button");
      backBtn.className = "ghost-btn";
      backBtn.type = "button";
      backBtn.textContent = "用内置形象（跟着性别和表情变）";
      backBtn.addEventListener("click", function () {
        botProfile.avatar = "";
        repaintBotAvatars();
        saveProfile();
        renderPetProfile();
        if (window.refreshBotAvatar) window.refreshBotAvatar();
      });
      rowBack.appendChild(backBtn);
      wrap.appendChild(rowBack);
    }

    var row2 = document.createElement("div");
    row2.className = "pref-row";
    var lab = document.createElement("span");
    lab.className = "pref-label";
    lab.textContent = isUser ? "叫它怎么称呼你" : "它叫什么";
    row2.appendChild(lab);
    var inp = document.createElement("input");
    inp.type = "text";
    inp.className = "pref-select";
    inp.style.flex = "1";
    inp.placeholder = isUser ? "想让我怎么叫你" : ((window.PET&&window.PET.name)||"小桌");
    inp.value = prof.nickname || "";
    inp.addEventListener("change", function () {
      prof.nickname = inp.value.trim();
      if (isUser) { repaintUserAvatars(); } else { repaintBotAvatars(); applyBotName(); }
      saveProfile();
    });
    row2.appendChild(inp);
    wrap.appendChild(row2);
    return wrap;
  }

  // 选图 → 压到 200px 方图 → 回调 dataURL
  function pickImage(cb) {
    var fi = document.createElement("input");
    fi.type = "file";
    fi.accept = "image/*";
    fi.onchange = function () {
      var f = fi.files && fi.files[0];
      if (!f) return;
      var rd = new FileReader();
      rd.onload = function () {
        var im = new Image();
        im.onload = function () {
          var S = 200, c = document.createElement("canvas");
          c.width = S; c.height = S;
          var ctx = c.getContext("2d");
          var m = Math.max(S / im.width, S / im.height);   // 铺满裁切，不变形
          ctx.drawImage(im, (S - im.width * m) / 2, (S - im.height * m) / 2, im.width * m, im.height * m);
          cb(c.toDataURL("image/jpeg", 0.85));
        };
        im.src = rd.result;
      };
      rd.readAsDataURL(f);
    };
    fi.click();
  }

  function refreshProfileAvatar(av) {
    av.innerHTML = "";
    if (userProfile.avatar) {
      var img = document.createElement("img");
      img.src = userProfile.avatar;
      img.className = "avatar-img";
      av.appendChild(img);
    } else {
      av.textContent = userProfile.nickname ? userProfile.nickname.slice(0, 1) : "我";
    }
  }

  function saveProfile() {
    repaintUserAvatars();
    api("/api/settings/profile", {
      method: "POST",
      headers: reqHeaders(),
      body: JSON.stringify({
        nickname: userProfile.nickname,
        avatar: userProfile.avatar,
        bot_nickname: botProfile.nickname,
        bot_avatar: botProfile.avatar
      })
    }).then(function () {
      // 存盘成功后通知另一个 iframe（聊天页 / 设置抽屉）一起重画
      notifyProfileChange();
      try { window.DeskPetBackgroundRuntime && window.DeskPetBackgroundRuntime.refresh(); } catch (e) {}
    }).catch(function () {});
  }

  /* ---------- K322/K323：小桌状态与手帐抽屉（状态核 + 每日小票 + 自主探索手帐 + 总管聊两句） ---------- */
  var psp = { open: false, data: null, busy: "", flash: "", pollTimer: null, pollCount: 0,
    pollStartedAt: 0, pollExpired: false };

  function pspEsc(t) {
    return String(t == null ? "" : t).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function pspTime(ms) {
    var n = Number(ms || 0);
    if (!n) return "";
    var d = new Date(n);
    return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
  }
  function pspChatTime(ms) {
    var n = Number(ms || 0);
    if (!n) return "";
    var d = new Date(n), now = new Date();
    var hm = ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
    if (d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()) return hm;
    return (d.getFullYear() === now.getFullYear() ? "" : d.getFullYear() + "年") +
      (d.getMonth() + 1) + "月" + d.getDate() + "日 " + hm;
  }
  function pspBar(label, val) {
    var v = Math.max(0, Math.min(1, Number(val || 0)));
    var pct = Math.round(v * 100);
    return '<div class="psp-bar"><span>' + pspEsc(label) + '</span><div class="psp-track"><i style="width:' + pct + '%"></i></div><em>' + pct + '%</em></div>';
  }
  function pspSkipText(code) {
    return ({
      no_new: "今天翻到的都记过啦，晚点再翻。",
      no_material: "今天还没翻到新东西，先记一笔自己的状态。",
      already_seen: "今天的素材都记过了。",
      disabled: "自主探索开关关着，去 AI 工作台设置里打开。",
      guardian_paused: "监护人暂停中，先不翻。",
      focus_on: "「别打扰」开着，先不翻。",
      fullscreen: "你正在全屏看东西，它先不来打扰。",
      night: "晚上 23 点到早上 7 点它不翻手帐。",
      daily_cap: "今天探索次数到上限了，明天再翻。",
      cooldown: "刚翻过，过一会儿再转。"
    })[code] || "";
  }
  function pspErrText(code) {
    return ({
      assistant_disabled: "总管还没开启，先去顶栏「AI 工作台设置」接入小布或小豆。",
      lead_unsupported: "当前总管暂不支持这样聊两句。",
      disabled: "自主探索开关关着。",
      busy: "它还在想上一句，稍等…",
      no_session: "还没连上会话，稍后再试。",
      ticket_not_accepted: "这张票现在不是「已收下」状态，刷新后再试。",
      ticket_not_found: "没找到这张小票，我刷新一下。"
    })[code] || "这次没接通，等会儿再试。";
  }
  function pspBadge(d) {
    var badge = document.getElementById("petStateBadge");
    var btn = document.getElementById("petStateBtn");
    var pending = !!(d && d.ticket && d.ticket.status === "pending");
    if (badge) { badge.hidden = !pending; badge.textContent = pending ? "1" : ""; }
    if (btn) btn.classList.toggle("has-offer", pending);
  }
  function pspPollMaxMs() {
    var t = Number((psp.data && psp.data.lead_timeout_s) || 240);
    if (!(t > 0)) t = 240;
    return (Math.min(900, Math.max(10, t)) + 20) * 1000;
  }
  function pspSchedulePoll() {
    if (psp.pollTimer) return;
    psp.pollExpired = false;
    psp.pollCount = 0;
    psp.pollStartedAt = Date.now();
    psp.pollTimer = setInterval(function () {
      psp.pollCount += 1;
      pspRefresh(false).then(function () {
        var chat = psp.data && psp.data.lead_chat;
        var pending = !!(chat && chat.status === "pending");
        var expired = (Date.now() - psp.pollStartedAt) > pspPollMaxMs();
        if (!pending || expired) {
          clearInterval(psp.pollTimer); psp.pollTimer = null;
          if (psp.busy === "chat" || psp.busy === "note" || psp.busy === "decide") psp.busy = "";
          if (pending && expired) {
            psp.pollExpired = true;
            psp.flash = "总管这次想得有点久，先不干等了；过会儿再点开看看。";
          }
          if (psp.open) pspRender();
        }
      }).catch(function () {
        if (psp.pollCount > 8) {
          clearInterval(psp.pollTimer); psp.pollTimer = null;
          if (psp.busy === "chat" || psp.busy === "note") psp.busy = "";
          psp.pollExpired = true;
          psp.flash = "没连上小桌的状态，先不干等了；过会儿再点开看看。";
          if (psp.open) pspRender();
        }
      });
    }, 2500);
  }
  function pspRefresh(showBusy) {
    if (!state.sessionId) return Promise.resolve();
    return api("/api/autonomy/overview?session_id=" + encodeURIComponent(state.sessionId))
      .then(function (d) {
        psp.data = d;
        pspBadge(d);
        var stillPending = !!(d && d.lead_chat && d.lead_chat.status === "pending");
        if (!stillPending) psp.pollExpired = false;
        if (d && d.lead_chat && d.lead_chat.status !== "pending" && (psp.busy === "chat" || psp.busy === "note")) {
          psp.busy = "";
        }
        if (stillPending && !psp.pollExpired) pspSchedulePoll();
        if (psp.open) pspRender();
        return d;
      }).catch(function () { if (showBusy && psp.open) { psp.flash = "没连上小桌的状态，稍后再试。"; pspRender(); } });
  }
  function pspGo(tab) {
    pspClose();
    var map = { memory: "/memory.html", galaxy: "/galaxy.html", timeline: "/timeline.html" };
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({ shellTab: tab }, "*");
        return;
      }
    } catch (e) {}
    location.href = map[tab] || "/memory.html";
  }
  function pspClose() {
    var panel = document.getElementById("petStatePanel");
    if (panel) panel.classList.add("hidden");
    psp.open = false;
  }
  function pspOpen() {
    var panel = document.getElementById("petStatePanel");
    if (!panel) return;
    panel.classList.remove("hidden");
    psp.open = true;
    psp.flash = "";
    psp.pollExpired = false;
    pspRefresh(true);
    if (psp.data) pspRender();
  }
  function pspTick() {
    if (psp.busy) return;
    if (!state.sessionId) { psp.flash = "还没连上会话，稍后再试。"; pspRender(); return; }
    psp.busy = "tick";
    psp.flash = "它正在翻手帐…";
    pspRender();
    api("/api/autonomy/tick", { method: "POST", headers: reqHeaders(), body: JSON.stringify({ session_id: state.sessionId, allow_lead: false }) })
      .then(function (d) {
        psp.busy = "";
        if (d && d.created) psp.flash = "它刚记了一笔：" + d.created.title;
        else psp.flash = pspSkipText((d && d.skipped) || "no_new") || "它转了一圈，没写新东西。";
        return pspRefresh(false).then(function () { if (psp.open) pspRender(); });
      }).catch(function () {
        psp.busy = ""; psp.flash = "让它转转没成功，稍后再试。"; pspRender();
      });
  }
  function pspDecide(decision) {
    var d = psp.data;
    var t = d && d.ticket;
    if (!t || !t.id || psp.busy) return;
    psp.busy = "decide";
    psp.flash = decision === "accept" ? "收下了，让它去问问总管…" : (decision === "snooze" ? "先搁置了。" : "拒绝了，它不会照这张票做任何事。");
    pspRender();
    api("/api/autonomy/ticket/" + encodeURIComponent(t.id) + "/decide", {
      method: "POST", headers: reqHeaders(),
      body: JSON.stringify({ decision: decision, session_id: state.sessionId })
    }).then(function (res) {
      psp.busy = "";
      if (res && res.ok === false) {
        var code = res.error || "";
        psp.flash = ({
          already_decided: "这张票已经处置过了，我刷新一下。",
          not_found: "没找到这张小票，可能换天了，我刷新一下。",
          session_mismatch: "会话对不上，刷新后再试。",
          bad_decision: "这个操作没认出来，刷新后再试。"
        })[code] || "处置小票没成功，稍后再试。";
        return pspRefresh(false).then(function () { if (psp.open) pspRender(); });
      }
      if (res && res.ticket) {
        if (decision === "accept") {
          var c = res.chat || {};
          if (c.error) psp.flash = "票收下了；" + pspErrText(c.error);
          else if (c.queued || c.chat) psp.flash = "票收下了，正在问总管…";
          else if (c.skipped === "busy") psp.flash = "票收下了；它还在回上一句，回完再点「让总管出个主意」也行。";
        }
      }
      return pspRefresh(false).then(function () { if (psp.open) pspRender(); if (decision === "accept") pspSchedulePoll(); });
    }).catch(function () {
      psp.busy = ""; psp.flash = "处置小票没成功，稍后再试。"; pspRender();
    });
  }
  function pspChat() {
    if (psp.busy) return;
    if (!state.sessionId) { psp.flash = "还没连上会话，稍后再试。"; pspRender(); return; }
    psp.busy = "chat";
    psp.flash = "正在问总管…";
    pspRender();
    api("/api/autonomy/chat", { method: "POST", headers: reqHeaders(), body: JSON.stringify({ session_id: state.sessionId, blocking: false, kind: "chat" }) })
      .then(function (res) {
        if (res && res.error) {
          psp.busy = ""; psp.flash = pspErrText(res.error); pspRender(); return;
        }
        if (res && res.skipped === "busy") {
          psp.busy = ""; psp.flash = "它还在想上一句，稍等…"; pspSchedulePoll(); pspRender(); return;
        }
        psp.flash = "";
        pspSchedulePoll();
        return pspRefresh(false).then(function () {
          var chat = psp.data && psp.data.lead_chat;
          if (chat && chat.status !== "pending") { psp.busy = ""; if (psp.open) pspRender(); }
        });
      }).catch(function () {
        psp.busy = ""; psp.flash = "这次没接通，等会儿再试。"; pspRender();
      });
  }
  function pspNote(ticketId) {
    if (psp.busy) return;
    if (!state.sessionId) { psp.flash = "还没连上会话，稍后再试。"; pspRender(); return; }
    psp.busy = "note";
    psp.flash = "正在让它再问问总管…";
    pspRender();
    api("/api/autonomy/chat", {
      method: "POST", headers: reqHeaders(),
      body: JSON.stringify({ session_id: state.sessionId, blocking: false, kind: "note", ticket_id: ticketId })
    }).then(function (res) {
      if (res && (res.error || res.ok === false)) {
        psp.busy = ""; psp.flash = pspErrText(res.error || ""); pspRender(); return;
      }
      if (res && res.skipped === "busy") {
        psp.busy = ""; psp.flash = "它还在想上一句，等会儿再试。"; pspSchedulePoll(); pspRender(); return;
      }
      if (res && res.skipped === "ticket_already_tried") {
        psp.busy = ""; psp.flash = "总管已经给过建议了。";
        return pspRefresh(false).then(function () { if (psp.open) pspRender(); });
      }
      psp.flash = "";
      pspSchedulePoll();
      return pspRefresh(false).then(function () {
        var chat = psp.data && psp.data.lead_chat;
        if (chat && chat.status !== "pending") { psp.busy = ""; if (psp.open) pspRender(); }
      });
    }).catch(function () {
      psp.busy = ""; psp.flash = "这次没接通，等会儿再试。"; pspRender();
    });
  }
  function pspExploreRun(topic) {
    if (psp.busy) return;
    psp.busy = "explore";
    psp.flash = "正在按主题真联网查资料，最多两次搜索…";
    pspRender();
    api("/api/autonomy/explore/run", { method: "POST", headers: reqHeaders(), body: JSON.stringify({ session_id: state.sessionId, topic: topic || "", manual: true }) })
      .then(function (res) {
        psp.busy = "";
        psp.flash = (res && res.run) ? ("探完了：" + (res.run.topic || "") + (res.run.online ? "（真实联网，有来源）" : "（这次没查到/没联网，已如实记录）")) : "这次没探成：" + ((res && (res.skipped || res.error)) || "未知原因");
        return pspRefresh(false).then(function () { if (psp.open) pspRender(); });
      }).catch(function () { psp.busy = ""; psp.flash = "探索请求没发出去，稍后再试。"; pspRender(); });
  }
  function pspExploreFeedback(runId, value) {
    if (!runId || psp.busy) return;
    psp.busy = "explore-fb";
    api("/api/autonomy/explore/feedback", { method: "POST", headers: reqHeaders(), body: JSON.stringify({ run_id: runId, feedback: value, session_id: state.sessionId }) })
      .then(function (res) {
        psp.busy = "";
        psp.flash = (res && res.ok) ? ("反馈记下了：" + (res.feedback_label || value) + "，下一轮选题会据此调整。") : ((res && res.error) || "反馈没记上");
        return pspRefresh(false).then(function () { if (psp.open) pspRender(); });
      }).catch(function () { psp.busy = ""; psp.flash = "反馈没发出去，稍后再试。"; pspRender(); });
  }
  function pspRender() {
    var body = document.getElementById("pspBody");
    if (!body) return;
    var d = psp.data;
    var sub = document.getElementById("pspSub");
    var tickBtn = document.getElementById("pspTickBtn");
    if (tickBtn) { tickBtn.disabled = psp.busy === "tick" || psp.busy === "decide"; tickBtn.textContent = psp.busy === "tick" ? "翻着…" : "让它转转"; }
    if (!d) { body.innerHTML = '<div class="psp-empty">正在翻开手帐…</div>'; return; }
    var w = d.world || {};
    var t = d.ticket || null;
    var lead = d.lead || {};
    var leadNick = lead.nickname || "总管";
    var counts = d.counts || {};
    var chats = d.lead_chats || [];
    var latestChat = d.lead_chat;
    var chatWaiting = !!(latestChat && latestChat.status === "pending") && !psp.pollExpired;
    if (sub) sub.textContent = d.day + " · 自主探索" + (d.enabled ? "已开" : "已关") + " · 只记不做，改什么等你点头";
    var html = "";
    if (psp.flash) html += '<div class="psp-flash">' + pspEsc(psp.flash) + '</div>';

    // 1) 状态核
    html += '<section class="psp-sec">' +
      '<div class="psp-sec-head"><h4>现在的小桌</h4><span class="psp-chip">' + pspEsc(w.expression || "平静") + '</span></div>' +
      '<div class="psp-mood-line">' + (w.text ? '“' + pspEsc(w.text) + '”' : '安安静静待着') + '</div>' +
      '<div class="psp-bars">' + pspBar("精力", w.energy) + pspBar("好奇", w.curiosity) + pspBar("想陪人", w.social) + '</div>' +
      '<div class="psp-goal">' + (w.micro_goal && w.micro_goal.title ? '今天给自己挑的小事：<b>' + pspEsc(w.micro_goal.title) + '</b>（' + Math.round((Number(w.micro_goal.progress || 0)) * 100) + '%）' : '今天还没给自己挑小事') + '</div>' +
      '</section>';

    // 2) 每日自由活动小票
    html += '<section class="psp-sec psp-ticket-sec">' +
      '<div class="psp-sec-head"><h4>今天的自由活动小票</h4>' +
      (t ? '<span class="psp-chip psp-st-' + pspEsc(t.status) + '">' + pspEsc(t.status_label || t.status) + '</span>' : '<span class="psp-chip">还没有</span>') +
      '</div>';
    if (t) {
      var looked = t.looked_at || [];
      if (looked.length) {
        html += '<div class="psp-looked"><span>它翻了：</span>' + looked.map(function (x) { return '<i>' + pspEsc(x) + '</i>'; }).join("") + '</div>';
      }
      html += '<div class="psp-wanted"><span>想改什么</span><p>' + pspEsc(t.wanted_change || "") + '</p></div>' +
        '<div class="psp-suggest"><span>它的想法</span><p>' + pspEsc(t.suggestion || "") + '</p></div>';
      var ev = t.evidence || [];
      if (ev.length) {
        html += '<ul class="psp-evidence">' + ev.slice(0, 4).map(function (e) {
          var eb = typeof e === "string" ? { kind_label: "", text: e } : e;
          return '<li>' + (eb.kind_label ? '<b>' + pspEsc(eb.kind_label) + '</b> ' : '') + pspEsc(eb.text || "") + '</li>';
        }).join("") + '</ul>';
      }
      if (t.status === "pending") {
        html += '<div class="psp-decide-row">' +
          '<button type="button" class="psp-btn psp-btn-primary" data-psp-decide="accept"' + (psp.busy ? " disabled" : "") + '>收下，让总管出个主意</button>' +
          '<button type="button" class="psp-btn" data-psp-decide="snooze"' + (psp.busy ? " disabled" : "") + '>先搁置</button>' +
          '<button type="button" class="psp-btn psp-btn-ghost" data-psp-decide="reject"' + (psp.busy ? " disabled" : "") + '>拒绝</button>' +
          '</div><div class="psp-note">收下也只是让总管给建议；不会自动改文件，也不会自动派活。</div>';
      } else if (t.status === "accepted") {
        var sent = Number(t.lead_sent_at || 0) > 0;
        // K329：优先用后端单独查出的当前小票请教记录，后续普通闲聊再多也不会把它挤出最近 4 条。
        var ticketChat = (d.ticket_chat && d.ticket_chat.ticket_id === t.id) ? d.ticket_chat : null;
        if (!ticketChat) {
          for (var ci = 0; ci < chats.length; ci++) {
            if (chats[ci].ticket_id === t.id && chats[ci].kind === "note") { ticketChat = chats[ci]; break; }
          }
        }
        var rawNotePending = !!(ticketChat && ticketChat.status === "pending");
        var notePending = rawNotePending && !psp.pollExpired;
        var noteFailed = !!(ticketChat && ticketChat.status === "failed");
        if (sent) {
          html += '<div class="psp-note">已收下。总管已经给了建议，真要做还得你点头。</div>';
        } else {
          var waitNote = "";
          if (notePending) waitNote = "已收下，正在请总管出主意…";
          else if (rawNotePending) waitNote = "已收下；总管这次想得有点久，先不干等了，过会儿再点开看看。";
          else if (chatWaiting) waitNote = "已收下；它正在回上一句，回完再点「让总管出个主意」，或等它空闲时自己问。";
          else if (noteFailed) waitNote = (ticketChat.error === "interrupted")
            ? "已收下；上次请教到一半程序重启了，可以再点一次让总管出主意。"
            : "已收下；上次没接通总管，可以再点一次让总管出主意。";
          else waitNote = "已收下；还没问到总管，可以现在让它出主意，或等它空闲时自己问。";
          html += '<div class="psp-note">' + waitNote + '</div>';
          if (lead.ready) {
            var noteBusy = psp.busy === "note" || psp.busy === "chat" || notePending || chatWaiting;
            var noteLabel = noteBusy ? "在想…" : (noteFailed ? "再问一次" + leadNick : "让总管出个主意");
            html += '<div class="psp-decide-row">' +
              '<button type="button" class="psp-btn psp-btn-soft" id="pspNoteBtn"' + ((psp.busy || noteBusy) ? " disabled" : "") + '>' + pspEsc(noteLabel) + '</button>' +
              '</div><div class="psp-note">只请总管给一个最小建议；不会自动改文件，也不会自动派活。</div>';
          } else {
            html += '<div class="psp-note">总管还没开启，去顶栏「AI 工作台设置」接入后再来让它出主意。</div>';
          }
        }
      } else if (t.status === "snoozed") {
        html += '<div class="psp-note">先搁置了。今天再翻到新东西会更新内容；不会照这张票行动。想改主意可以现在收下或拒绝。</div>' +
          '<div class="psp-decide-row">' +
          '<button type="button" class="psp-btn psp-btn-primary" data-psp-decide="accept"' + (psp.busy ? " disabled" : "") + '>收下，让总管出个主意</button>' +
          '<button type="button" class="psp-btn psp-btn-ghost" data-psp-decide="reject"' + (psp.busy ? " disabled" : "") + '>拒绝</button>' +
          '</div>';
      } else if (t.status === "rejected") {
        html += '<div class="psp-note">已拒绝。它不会照这张票做任何事。</div>';
      }
    } else {
      html += '<div class="psp-empty">今天还没写小票。点右上角「让它转转」，或等它空闲时自己翻手帐。</div>';
      if (!d.enabled) html += '<div class="psp-note">自主探索开关在「AI 工作台设置 → 小桌自主探索」里。</div>';
    }
    html += '</section>';

    // 2.5) K694 自主探索 v2：今天探了什么 / 为什么 / 依据 / 反馈
    var se = d.self_explore || {};
    html += '<section class="psp-sec" id="pspExploreSec">' +
      '<div class="psp-sec-head"><h4>今天探了什么</h4><span class="psp-muted">' +
      (se.enabled ? '自动' + Number(se.auto_today || 0) + '/' + Number(se.daily_cap || 1) + (Number(se.manual_today || 0) ? ' · 手动' + Number(se.manual_today) : '') : '已关闭') +
      (se.web_enabled === false ? ' · 联网关' : '') + '</span></div>';
    html += '<div class="psp-note">' + pspEsc(se.cost_boundary || '每次最多 2 次搜索，带来源；只发通用查询词，不上传本机私密数据。') + '</div>';
    html += '<div class="psp-decide-row">' +
      '<button type="button" class="psp-btn psp-btn-primary" id="pspExploreBtn"' + (psp.busy ? ' disabled' : '') + '>' + pspEsc(psp.busy === 'explore' ? '正在查…' : '让它自己探一条') + '</button>' +
      '<button type="button" class="psp-btn psp-btn-soft" id="pspExploreTopicBtn"' + (psp.busy ? ' disabled' : '') + '>查指定主题</button>' +
      '</div>';
    var seToday = se.today || [];
    if (!seToday.length) {
      html += '<div class="psp-empty">今天还没探索。它会按「挂心的问题 → 兴趣 → 热点 → 自我」挑一条去查；联网失败会如实说没查到。</div>';
    } else {
      seToday.slice(0, 3).forEach(function (r) {
        html += '<div class="psp-explore-run">' +
          '<div class="psp-jhead"><span class="psp-jkind">' + pspEsc((r.origin_label || '') + ' · ' + (r.trigger_label || '')) + '</span><b>' + pspEsc(r.topic || '') + '</b><time>' + pspEsc(pspTime(r.created_at)) + '</time></div>' +
          '<div class="psp-jbody"><b>问题：</b>' + pspEsc(r.question || '') + '</div>' +
          '<div class="psp-jbody"><b>为什么挑这个：</b>' + pspEsc(r.why || '') + '</div>' +
          '<div class="psp-jbody"><b>' + (r.online ? '查到（真实联网）：' : '没联网/没查到：') + '</b>' + pspEsc(r.findings || '') + '</div>' +
          '<div class="psp-jbody"><b>结论：</b>' + pspEsc(r.conclusion || '') + '</div>' +
          '<div class="psp-jbody"><b>建议：</b>' + pspEsc(r.suggestion || '') + '</div>';
        var evv = r.evidence || [];
        if (evv.length) {
          html += '<div class="psp-jbody"><b>来源：</b>' + evv.slice(0, 4).map(function (e) {
            if (e.url) return '<a href="' + pspEsc(e.url) + '" target="_blank" rel="noopener noreferrer">' + pspEsc(e.title || e.url) + '</a>';
            return pspEsc(e.title || '');
          }).join('；') + '</div>';
        }
        if (r.open_question) html += '<div class="psp-jbody"><b>还拿不准：</b>' + pspEsc(r.open_question) + '</div>';
        html += '<div class="psp-decide-row">' + ['helpful', 'more', 'not_helpful', 'ignored'].map(function (v) {
          var lb = { helpful: '有用', more: '想深入', not_helpful: '没用', ignored: '不感兴趣' }[v];
          var on = r.feedback === v ? ' psp-btn-primary' : '';
          return '<button type="button" class="psp-btn' + on + '" data-ex-fb="' + v + '" data-ex-id="' + pspEsc(r.id || '') + '"' + (psp.busy ? ' disabled' : '') + '>' + lb + '</button>';
        }).join('') + '</div>';
        if (r.feedback_label) html += '<div class="psp-note">你的反馈：' + pspEsc(r.feedback_label) + '（会影响下一轮选题）</div>';
        html += '</div>';
      });
    }
    if (se.last_run_at) html += '<div class="psp-note">上次探索：' + pspEsc(se.last_run_day || '') + ' ' + pspEsc(pspTime(se.last_run_at)) + '；自动间隔 ' + Number(se.interval_min || 180) + ' 分钟，免打扰 ' + (se.quiet_hours || [23, 7]).map(function (h) { return (h < 10 ? '0' : '') + h; }).join(':00-') + ':00</div>';
    html += '</section>';

    // 3) 和总管聊两句
    html += '<section class="psp-sec">' +
      '<div class="psp-sec-head"><h4>和' + pspEsc(leadNick) + '聊两句</h4>' +
      '<button type="button" class="psp-btn psp-btn-soft" id="pspChatBtn"' + ((psp.busy || !lead.ready || chatWaiting) ? " disabled" : "") + '>' +
      pspEsc(psp.busy === "chat" || psp.busy === "note" || chatWaiting ? "在想…" : "问问" + leadNick) + '</button></div>' +
      '<div class="psp-note">只聊天给建议，不会派活或改文件；走独立会话（autonomy:: 前缀），不污染你的主聊天。</div>';
    if (!lead.ready) {
      html += '<div class="psp-empty">总管还没开启。去顶栏「AI 工作台设置」里接入小布或小豆后才能聊。</div>';
    } else if (latestChat) {
      var chatCls = latestChat.status === "ok" ? "ok" : (latestChat.status === "pending" ? "pending" : "failed");
      html += '<div class="psp-chat ' + chatCls + '">' +
        '<div class="psp-chat-head"><b>' + pspEsc(latestChat.lead_nickname || leadNick) + '</b><span>' + pspEsc(latestChat.kind_label || "") + ' · ' + pspEsc(pspChatTime(latestChat.created_at)) + '</span></div>' +
        (latestChat.status === "pending" ? (psp.pollExpired ? '<div class="psp-chat-reply">它还在想；先不干等了，过会儿再点开看看。</div>' : '<div class="psp-chat-reply">它正在想…</div>') :
          (latestChat.status === "ok" ? '<div class="psp-chat-reply">' + pspEsc(latestChat.reply || "") + '</div>' :
            (latestChat.error === "interrupted"
              ? '<div class="psp-chat-reply">上次它想到一半程序重启了；再点一次「问问' + pspEsc(leadNick) + '」就行。</div>'
              : '<div class="psp-chat-reply">这次没接通，等会儿再试。</div>'))) +
        '</div>';
    } else {
      html += '<div class="psp-empty">还没找过' + pspEsc(leadNick) + '。它无聊时会自己聊两句（每天最多 1 次），你也可以点上面按钮。</div>';
    }
    html += '</section>';

    // 4) 今日手帐
    var journal = d.journal || [];
    var manualToday = Number(counts.manual_today || 0);
    html += '<section class="psp-sec">' +
      '<div class="psp-sec-head"><h4>今日手帐</h4><span class="psp-muted">自动探索 ' + Number(counts.explored_today || 0) + '/' + Number(counts.daily_cap || 2) + ' 次' + (manualToday ? ' · 手动 ' + manualToday + ' 次' : '') + '</span></div>';
    if (!journal.length) {
      html += '<div class="psp-empty">还没有手帐。点「让它转转」，它会去翻约定、任务板、旧事和想法。</div>';
    } else {
      html += '<div class="psp-journal">' + journal.slice(0, 10).map(function (j) {
        return '<div class="psp-jitem k-' + pspEsc(j.kind || "") + '">' +
          '<div class="psp-jhead"><span class="psp-jkind">' + pspEsc(j.kind_label || j.kind || "") + (j.origin === "manual" ? ' · 手动' : '') + '</span><b>' + pspEsc(j.title || "") + '</b><time>' + pspEsc(pspTime(j.created_at)) + '</time></div>' +
          '<div class="psp-jbody">' + pspEsc(j.body || "") + '</div></div>';
      }).join("") + '</div>';
    }
    html += '</section>';

    // 5) 记忆核对入口
    html += '<section class="psp-sec psp-links">' +
      '<div class="psp-sec-head"><h4>记忆核对（可看、可删）</h4></div>' +
      '<div class="psp-link-row">' +
      '<button type="button" class="psp-link" data-psp-go="memory">记忆与可核对</button>' +
      '<button type="button" class="psp-link" data-psp-go="galaxy">记忆星图</button>' +
      '<button type="button" class="psp-link" data-psp-go="timeline">事件树</button>' +
      '</div><div class="psp-note">记忆页里可以核对、关闭或删除；删除权一直归你。</div>' +
      '</section>';
    if (!d.enabled) {
      html += '<div class="psp-off-note">自主探索开关关着：去顶栏「AI 工作台设置」→「小桌自主探索」打开。</div>';
    }
    body.innerHTML = html;

    Array.prototype.forEach.call(body.querySelectorAll("[data-psp-decide]"), function (btn) {
      btn.addEventListener("click", function () { pspDecide(btn.getAttribute("data-psp-decide")); });
    });
    Array.prototype.forEach.call(body.querySelectorAll("[data-psp-go]"), function (btn) {
      btn.addEventListener("click", function () { pspGo(btn.getAttribute("data-psp-go")); });
    });
    var exBtn = document.getElementById("pspExploreBtn");
    if (exBtn) exBtn.addEventListener("click", function () { pspExploreRun(""); });
    var exTopicBtn = document.getElementById("pspExploreTopicBtn");
    if (exTopicBtn) exTopicBtn.addEventListener("click", function () {
      var topic = window.prompt("想让我查什么主题？（会真联网查并带来源）", "");
      if (topic && topic.trim()) pspExploreRun(topic.trim());
    });
    Array.prototype.forEach.call(body.querySelectorAll("[data-ex-fb]"), function (btn) {
      btn.addEventListener("click", function () {
        pspExploreFeedback(btn.getAttribute("data-ex-id"), btn.getAttribute("data-ex-fb"));
      });
    });
    var chatBtn = document.getElementById("pspChatBtn");
    if (chatBtn) chatBtn.addEventListener("click", pspChat);
    var noteBtn = document.getElementById("pspNoteBtn");
    if (noteBtn) noteBtn.addEventListener("click", function () {
      var tt = psp.data && psp.data.ticket;
      if (tt && tt.id) pspNote(tt.id);
    });
  }

  function initPetStatePanel() {
    if (!petStateBtn) return;
    var panel = document.getElementById("petStatePanel");
    var closeBtn = document.getElementById("pspCloseBtn");
    var mask = document.getElementById("pspMask");
    var tickBtn = document.getElementById("pspTickBtn");
    petStateBtn.addEventListener("click", function () {
      if (psp.open) pspClose(); else pspOpen();
    });
    if (closeBtn) closeBtn.addEventListener("click", pspClose);
    if (mask) mask.addEventListener("click", pspClose);
    if (tickBtn) tickBtn.addEventListener("click", function (e) { e.stopPropagation(); pspTick(); });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && psp.open) pspClose();
    });
    setTimeout(function () { pspRefresh(false); }, 1400);
    setInterval(function () { if (!psp.open) pspRefresh(false); }, 45000);
  }
  initPetStatePanel();

})();

/* 私密入口：只在设置面板里，不在顶栏（日记本 / 记忆星图） */
(function(){
  const pairs = [
    ['privDiaryBtn',  '/diary.html',  'deskpet-diary',  'width=900,height=940'],
    ['privGalaxyBtn', '/galaxy.html', 'deskpet-galaxy', 'width=1280,height=860'],
    ['privTimelineBtn', '/timeline.html', 'deskpet-timeline', 'width=980,height=900'],
    ['privSouvenirsBtn', '/souvenirs.html', 'deskpet-souvenirs', 'width=860,height=880'],
    ['openReportBtn', '/report.html', 'deskpet-report', 'width=960,height=980'],
  ];
  pairs.forEach(function (p) {
    const b = document.getElementById(p[0]);
    if (!b) return;
    b.addEventListener('click', function () { window.open(p[1], p[2], p[3]); });
  });
})();

// 手机访问：有外层主窗口就在同一窗口切页，独立打开时才新开窗口（2026-11-24）
(function(){
  const btn = document.getElementById('phoneAccessBtn');
  if(!btn) return;
  btn.addEventListener('click', () => {
    if (window.parent && window.parent !== window) {
      try { window.parent.postMessage({ shellTab: 'pair' }, '*'); return; } catch (e) {}
    }
    window.open('/pair.html', 'deskpet-pair', 'width=860,height=920');
  });
})();

/* ── 监护人暂停（2026-11-21）：独立一段，只用原生 fetch，不依赖闭包内变量 ── */
(function () {
  var sw = document.getElementById("guardianSwitch");
  var bar = document.getElementById("pausedBar");
  if (!sw) return;

  function paint(on) {
    sw.checked = !!on;
    if (bar) bar.hidden = !on;
  }
  function headers() {
    var h = { "Content-Type": "application/json" };
    var tok = localStorage.getItem("deskpet_access_token") || "";
    if (tok) h["X-Access-Token"] = tok;
    return h;
  }
  fetch("/api/safety/guardian", { headers: headers() })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (d) { if (d) paint(d.paused); })
    .catch(function () {});

  sw.addEventListener("change", function () {
    sw.disabled = true;
    fetch("/api/safety/guardian", {
      method: "POST", headers: headers(), body: JSON.stringify({ paused: sw.checked })
    }).then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) paint(d.paused); })
      .catch(function () { sw.checked = !sw.checked; })
      .then(function () { sw.disabled = false; });
  });
})();

/* ── 能力授权（A 栏三态：关 / 仅这次 / 常开） ── */
(function capsUI(){
  var HOST = document.getElementById('capsList');
  var FIELD = document.getElementById('capsField');
  if (!HOST || !FIELD) return;
  var LABEL = { off: '关', once: '仅这次', on: '常开' };
  var ORDER = ['off', 'once', 'on'];

  function call(path, method, body) {
    var h = { 'Content-Type': 'application/json' };
    var tk = localStorage.getItem('deskpet_access_token');
    if (tk) h['X-Access-Token'] = tk;
    return fetch(path, {
      method: method || 'GET', headers: h,
      body: body ? JSON.stringify(body) : undefined
    }).then(function (r) { return r.json(); });
  }

  function render(items) {
    FIELD.hidden = false;
    HOST.innerHTML = '';
    items.forEach(function (it) {
      var row = document.createElement('div'); row.className = 'caps-row';
      var name = document.createElement('div'); name.className = 'caps-name';
      name.textContent = it.name || it.label || it.key;
      if (it.desc) name.title = it.desc;
      var seg = document.createElement('div'); seg.className = 'caps-seg';
      ORDER.forEach(function (st) {
        var b = document.createElement('button');
        b.type = 'button'; b.textContent = LABEL[st];
        b.className = 'caps-btn' + (it.state === st ? ' on' : '');
        b.onclick = function () {
          call('/api/caps', 'POST', { key: it.key, state: st }).then(function (res) {
            if (res && res.ok) {
              var btns = seg.querySelectorAll('.caps-btn');
              for (var i = 0; i < btns.length; i++) btns[i].classList.toggle('on', ORDER[i] === st);
            }
          });
        };
        seg.appendChild(b);
      });
      row.appendChild(name); row.appendChild(seg); HOST.appendChild(row);
    });
  }

  function load() {
    call('/api/caps').then(function (r) { if (r && r.items) render(r.items); });
  }
  var gear = document.getElementById('settingsBtn');
  if (gear) gear.addEventListener('click', function () { setTimeout(load, 150); });
  load();
})();

  /* 设置里的「数据」一行（2026-11-21 加）：数字从 /api/stats/data 现取，
     不在打开设置时就写死，否则它会一直是上次开机时的样子。 */
  async function loadDataBox() {
    const box = document.getElementById("dataBox");
    if (!box) return;
    try {
      const d = await (await fetch("/api/stats/data", { cache: "no-store" })).json();
      const c = d.counts || {};
      box.innerHTML = `${c.messages ?? "—"} 条消息 · ${d.db_mb} MB · 备份 ${d.backups} 份（${d.backup_mb} MB）· 磁盘剩 ${d.disk_free_gb} GB`
        + ` <a href="#" id="openBackups" style="margin-left:6px">打开备份文件夹</a>`
        + ` · <a href="#" id="verifyBackup" style="margin-left:2px">校验最新一份</a>`
        + ` · <a href="#" id="restoreBackup" style="margin-left:2px">用最新一份回滚</a>`;
      const vb = box.querySelector("#verifyBackup");
      if (vb) vb.onclick = async (ev) => {
        ev.preventDefault();
        if (vb.dataset.busy) return;
        vb.dataset.busy = "1";
        vb.textContent = "校验中…";
        try {
          const r = await fetch("/api/admin/backup/verify", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: "{}"
          });
          const v = await r.json();
          vb.textContent = v && v.ok
            ? `最新一份可用：${v.messages} 条消息 / ${v.episodes} 条事件 / ${v.mb} MB`
            : `校验没过：${(v && v.integrity) || "打不开"}`;
        } catch (e) {
          vb.textContent = "校验失败：" + e.message;
        } finally {
          vb.dataset.busy = "";
        }
      };
      const rb = box.querySelector("#restoreBackup");
      if (rb) rb.onclick = async (ev) => {
        ev.preventDefault();
        if (rb.dataset.busy) return;
        const yes = window.confirm(
          "要用「最新一份快照」替换现在的记忆吗？\n\n" +
          "· 现在这份会先另存到 backup/pre-restore_*.db，回滚错了还能退回来\n" +
          "· 点确定后" + ((window.PET&&window.PET.name)||"小桌") + "会自己退出，下次打开就是回滚后的状态"
        );
        if (!yes) return;
        rb.dataset.busy = "1";
        rb.textContent = "正在预约回滚…";
        try {
          const lr = await fetch("/api/admin/backups", { cache: "no-store" });
          const list = await lr.json();
          const items = (list && (list.items || list.backups)) || [];
          if (!items.length) { rb.textContent = "没有可用快照"; rb.dataset.busy = ""; return; }
          const name = items[0].name || items[0];
          const r = await fetch("/api/admin/restore", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: String(name) })
          });
          const v = await r.json();
          if (v && v.ok) {
            rb.textContent = "已预约：" + ((window.PET&&window.PET.name)||"小桌") + "马上退出，下次打开生效";
            document.body.insertAdjacentHTML("beforeend",
              '<div style="position:fixed;left:50%;top:16px;transform:translateX(-50%);z-index:9999;' +
              'background:#1f2430;color:#fff;padding:10px 16px;border-radius:10px;font-size:13px">' +
              "正在回滚记忆，程序会自己关掉，重新打开就好</div>");
          } else {
            rb.textContent = "没约上：" + ((v && v.reason) || "未知原因");
            rb.dataset.busy = "";
          }
        } catch (e) {
          rb.textContent = "失败：" + e.message;
          rb.dataset.busy = "";
        }
      };
      const sb = document.getElementById("sampleBackup");
      const so = document.getElementById("sampleOut");
      if (sb && so) sb.onclick = async (ev) => {
        ev.preventDefault();
        if (sb.dataset.busy) return;
        sb.dataset.busy = "1";
        so.style.display = "";
        so.textContent = "抽查中…";
        try {
          const r = await fetch("/api/admin/backup/sample", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ n: 3 })
          });
          const v = await r.json();
          if (!v.checked) {
            so.textContent = "还没有备份可以抽查。";
          } else if (v.ok) {
            so.textContent = `最近 ${v.checked} 份都可用（最新那份 ${v.items[0].messages} 条消息 / ${v.items[0].episodes} 条事件）。`;
          } else {
            const bad = (v.items || []).filter(x => !x.ok).map(x => x.name).join("、");
            so.textContent = `最近 ${v.checked} 份里 ${v.good} 份可用；有问题的是：${bad}。`;
          }
        } catch (e) {
          so.textContent = "抽查失败：" + e.message;
        } finally {
          sb.dataset.busy = "";
        }
      };
      const ob = box.querySelector("#openBackups");
      if (ob) ob.onclick = async (ev) => {
        ev.preventDefault();
        try {
          await fetch("/api/admin/backups/open", { method: "POST" });
          ob.textContent = "已打开";
        } catch (e) {
          ob.textContent = "打不开：" + e.message;
        }
      };
    } catch (e) {
      box.textContent = "读不到数据信息：" + e.message;
    }
  }
  window.loadDataBox = loadDataBox;

  /* 心跳（2026-11-22）：页面每 20 秒告诉服务端"我还开着"。
     关掉页面后 120 秒没心跳，服务端自己退出——这才是"关掉就彻底关掉"。 */
  (function () {
    function beat() {
      try { fetch("/api/admin/ping", { method: "POST" }).catch(function () {}); } catch (e) {}
    }
    beat();
    setInterval(beat, 20000);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) beat(); });
  })();

  /* 设置里的「退出小桌」 */
  (function () {
    var btn = document.getElementById("quitBtn");
    if (!btn) return;
    btn.onclick = function () {
      btn.disabled = true;
      btn.textContent = "正在退出…";
      // 2026-12-07：在 Electron 里必须连壳一起退。只 POST /api/admin/quit 的话，
      // 后端走了、窗口还在，用户看到的就是一个死页面。壳里没有这个桥（比如手机）才退回老路。
      var bridge = window.deskpetWin;
      if (bridge && bridge.quitApp) { bridge.quitApp(); return; }
      fetch("/api/admin/quit", { method: "POST" }).then(function () {
        setTimeout(function () { try { window.close(); } catch (e) {} }, 500);
      }).catch(function () { btn.disabled = false; btn.textContent = "退出" + ((window.PET&&window.PET.name)||"小桌"); });
    };
  })();

  /* 形象（性别）：第一次选完就定下来（2026-11-22）。
     不做成"随时可切"——头像和说话气质会跟着变，来回切会有割裂感。 */
  (function () {
    var sel = document.getElementById("genderSel");
    if (!sel) return;
    sel.addEventListener("change", function () {
      var v = sel.value === "female" ? "female" : "male";
      sel.disabled = true;
      fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ patch: { "pet.gender": v, "app.gender_chosen": 1 } })
      }).then(function () {
        sel.disabled = false;
        // K669：选完形象 → 本地 prefs / 头像 / 空白背景（男女两张）/ 其它页面一起换
        if (window.applyGenderLocal) window.applyGenderLocal(v);
        else if (window.refreshBotAvatar) window.refreshBotAvatar();
      }).catch(function () { sel.disabled = false; });
    });
  })();

  /* 动作栏（2026-11-22）：名字下面一行小字，说它这会儿在干什么。
     拿不到就不显示（后端接口可能被关）。 */
  (function () {
    var el = document.getElementById("petAction");
    if (!el) return;
    function tick() {
      fetch("/api/pet/action", { cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          var name = (d && d.name) || "";
          var asset = (d && d.asset) || "";
          if (asset) {
            el.innerHTML = '<img src="' + asset + '" alt="" style="width:18px;height:18px;vertical-align:-4px;margin-right:5px;border-radius:4px">';
            el.appendChild(document.createTextNode(name));
          } else {
            el.textContent = name;
          }
          el.title = (d && d.why) || "";
          el.style.display = name ? "" : "none";
        })
        .catch(function () {});
    }
    tick();
    setInterval(tick, 30000);
  })();

  /* 首次启动选形象（2026-11-22）：只问一次，选完写 app.gender_chosen=1。
   自己拉设置、不依赖外层变量——之前那版引用了外层 prefs，作用域不对时静默不弹。 */
(function () {
  var mask = document.getElementById("genderPick");
  if (!mask) return;

  function apply(v) {
    return fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ patch: { "pet.gender": v, "app.gender_chosen": true } })
    }).then(function () {
      mask.classList.remove("on");
      if (window.applyGenderLocal) window.applyGenderLocal(v);
      if (window.refreshBotAvatar) window.refreshBotAvatar();
    }).catch(function () { mask.classList.remove("on"); });
  }

  var male = document.getElementById("pickMale");
  var female = document.getElementById("pickFemale");
  if (male) male.onclick = function () { apply("male"); };
  if (female) female.onclick = function () { apply("female"); };

  var tries = 0;
  (function check() {
    fetch("/api/settings", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var v = (d && d.values) || {};
        var picked = v["app.gender_chosen"];
        var done = picked === true || String(picked) === "1";
        if (!done) mask.classList.add("on");
      })
      .catch(function () { if (tries++ < 10) setTimeout(check, 600); });
  })();
})();

  /* 首次启动选说话风格（2026-11-26）：只问一次，和选形象一个路子。
   选完写 app.style_chosen=true，聊天里不再临时切风格——开局定一次就固定。 */
(function () {
  var mask = document.getElementById("stylePick");
  if (!mask) return;

  function apply(v) {
    return fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ patch: { "persona.style_mode": v, "app.style_chosen": true } })
    }).then(function () { mask.classList.remove("on"); })
      .catch(function () { mask.classList.remove("on"); });
  }
  Array.prototype.forEach.call(mask.querySelectorAll("[data-style]"), function (btn) {
    btn.onclick = function () { apply(btn.getAttribute("data-style")); };
  });

  var tries = 0;
  (function check() {
    fetch("/api/settings", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var v = (d && d.values) || {};
        var picked = v["app.style_chosen"];
        var done = picked === true || String(picked) === "1";
        if (!done) mask.classList.add("on");
      })
      .catch(function () { if (tries++ < 10) setTimeout(check, 600); });
  })();
})();

/* 首次启动配置向导（2026-12-07）
   为什么排在这两步之后：选形象、选风格是"你俩长什么样"，这一步是"它到底能不能用"。
   三个遮罩同时弹会叠成一团，所以等前两个走完再出。
   弹的条件是「一家文字模型都没接通」，老用户升级上来不会被打扰。
   文字模型必须接通才往下走，但留了"先跳过"的出口，不把人锁死。 */
(function () {
  var mask = document.getElementById("setupPick");
  if (!mask) return;

  var stepEls = mask.querySelectorAll("[data-sstep]");
  var panes = mask.querySelectorAll("[data-spane]");
  var llmSel = document.getElementById("setupLlmProvider");
  var llmKey = document.getElementById("setupLlmKey");
  var llmTip = document.getElementById("setupLlmTip");
  var llmBtn = document.getElementById("setupLlmBtn");
  var llmNext = document.getElementById("setupLlmNext");
  var toVoice = document.getElementById("setupToVoice");
  var voiceForm = document.getElementById("setupVoiceForm");
  var voiceKey = document.getElementById("setupVoiceKey");
  var voiceTip = document.getElementById("setupVoiceTip");
  var voiceBtn = document.getElementById("setupVoiceBtn");
  var voiceSkip = document.getElementById("setupVoiceSkip");
  var summary = document.getElementById("setupSummary");
  var doneBtn = document.getElementById("setupDone");
  var skipLink = document.getElementById("setupSkip");

  var providers = [];
  var picked = { llm: "", llmLabel: "", voice: "", voiceLabel: "" };

  function step(n) {
    Array.prototype.forEach.call(stepEls, function (el, i) {
      el.className = (i + 1 === n) ? "on" : (i + 1 < n ? "done" : "");
    });
    Array.prototype.forEach.call(panes, function (el) {
      el.hidden = String(el.getAttribute("data-spane")) !== String(n);
    });
  }
  function tip(el, text, kind) {
    if (!el) return;
    el.textContent = text || "";
    el.className = "setup-tip" + (kind ? " " + kind : "");
  }
  function show() { mask.classList.add("on"); }
  function hide() { mask.classList.remove("on"); }

  var FALLBACK = [
    { id: "deepseek", label: "DeepSeek", ok: false },
    { id: "qwen", label: "阿里百炼（通义）", ok: false },
    { id: "ark", label: "豆包（火山方舟）", ok: false },
    { id: "glm", label: "智谱 GLM", ok: false },
    { id: "kimi", label: "Kimi（月之暗面）", ok: false }
  ];

  function paintProviders() {
    if (!llmSel) return;
    llmSel.innerHTML = "";
    providers.forEach(function (p) {
      var o = document.createElement("option");
      o.value = p.id;
      o.textContent = String(p.label || p.id) + (p.ok ? "（已接通）" : "");
      llmSel.appendChild(o);
    });
    var prefer = providers.filter(function (p) { return p.id === "deepseek"; })[0]
      || providers.filter(function (p) { return p.id === "qwen"; })[0]
      || providers[0];
    if (prefer) llmSel.value = prefer.id;
  }

  // 选百炼当文字模型时，语音那步直接复用同一把 Key —— 少让用户跑一趟控制台
  function isBailianText() { return llmSel && llmSel.value === "qwen"; }

  function loadProviders(force) {
    fetch("/api/onboarding/models", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        providers = (d && d.providers) || [];
        var anyOk = providers.some(function (p) { return p.ok; });
        if (anyOk && !force) { markDone(); return; }   // 已经配好了，不打扰
        paintProviders();
      })
      .catch(function () { providers = FALLBACK.slice(); paintProviders(); });
  }

  if (llmBtn) llmBtn.addEventListener("click", function () {
    var key = llmKey.value.trim();
    if (!key) { tip(llmTip, "先把 Key 粘进来", "err"); return; }
    llmBtn.disabled = true; llmBtn.textContent = "正在接通…"; tip(llmTip, "");
    fetch("/api/onboarding/models/discover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider: llmSel.value, api_key: key, base_url: "" })
    }).then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          var n = (d.models || []).length;
          picked.llm = llmSel.value;
          var p = providers.filter(function (x) { return x.id === llmSel.value; })[0];
          picked.llmLabel = (p && p.label) || llmSel.value;
          tip(llmTip, "通了，这家能用 " + n + " 个模型，软件会自己挑合适的。", "ok");
          llmBtn.style.display = "none";
          llmNext.hidden = false;
          if (isBailianText() && voiceKey) {
            voiceKey.value = key;
            tip(voiceTip, "百炼的语音和文字是同一把 Key，已经帮你填好。", "ok");
          }
        } else {
          tip(llmTip, (d && (d.message || d.error)) || "没通，检查 Key 和余额", "err");
          llmBtn.disabled = false; llmBtn.textContent = "重试";
        }
      })
      .catch(function () {
        tip(llmTip, "请求失败，后端可能没起来", "err");
        llmBtn.disabled = false; llmBtn.textContent = "重试";
      });
  });

  if (toVoice) toVoice.addEventListener("click", function () { step(2); });

  Array.prototype.forEach.call(mask.querySelectorAll(".setup-vopt"), function (b) {
    b.addEventListener("click", function () {
      Array.prototype.forEach.call(mask.querySelectorAll(".setup-vopt"), function (x) {
        x.classList.remove("on");
      });
      b.classList.add("on");
      var vp = b.getAttribute("data-vp");
      picked.voice = vp;
      if (vp === "none") {
        if (voiceForm) voiceForm.hidden = true;
        goSummary();
        return;
      }
      if (voiceForm) voiceForm.hidden = false;
      if (voiceBtn) { voiceBtn.style.display = ""; voiceBtn.disabled = false; voiceBtn.textContent = "试一句"; }
      if (vp === "bailian" && isBailianText() && llmKey.value.trim() && voiceKey) {
        voiceKey.value = llmKey.value.trim();
        tip(voiceTip, "百炼同 Key，已经填好，点一下试。", "ok");
      } else if (vp === "doubao") {
        tip(voiceTip, "这里要的是火山「语音合成大模型」的 Key，不是方舟那把。");
      } else {
        tip(voiceTip, "");
      }
    });
  });

  if (voiceBtn) voiceBtn.addEventListener("click", function () {
    var key = voiceKey.value.trim();
    if (!key) { tip(voiceTip, "先填语音 Key", "err"); return; }
    voiceBtn.disabled = true; voiceBtn.textContent = "正在试…"; tip(voiceTip, "");
    fetch("/api/voice/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider: picked.voice, api_key: key, speaker_id: "" })
    }).then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          picked.voiceLabel = { bailian: "阿里百炼", doubao: "豆包语音" }[picked.voice] || picked.voice;
          tip(voiceTip, "能出声了。", "ok");
          voiceBtn.style.display = "none";
          setTimeout(goSummary, 500);
        } else {
          tip(voiceTip, (d && (d.message || d.error)) ||
            "没通。豆包要先去控制台开通「语音合成」；百炼直接填 Key 就行。", "err");
          voiceBtn.disabled = false; voiceBtn.textContent = "重试";
        }
      })
      .catch(function () {
        tip(voiceTip, "请求失败，后端可能没起来", "err");
        voiceBtn.disabled = false; voiceBtn.textContent = "重试";
      });
  });

  if (voiceSkip) voiceSkip.addEventListener("click", goSummary);

  function goSummary() {
    if (summary) {
      var s = "大脑：<b>" + (picked.llmLabel || "已接通") + "</b><br>";
      s += "声音：" + (picked.voiceLabel ? "<b>" + picked.voiceLabel + "</b>"
        : "暂时不出声（设置 → 语音里随时能补）");
      summary.innerHTML = s;
    }
    step(3);
  }

  function markDone() {
    fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ patch: { "app.setup_done": true } })
    }).catch(function () {}).then(hide, hide);
  }

  if (doneBtn) doneBtn.addEventListener("click", markDone);
  if (skipLink) skipLink.addEventListener("click", function (e) {
    e.preventDefault();
    hide();   // 只是这次关掉，不写 setup_done：下次启动还会提醒，不会从此不管
  });

  // 等选形象、选风格都完成再出场
  var tries = 0;
  // 调试/重走入口：?setup=1 强制打开（装机验收和"我想重新走一遍"都用它）
  // 调试/重走入口：?setup=1 强制打开，&step=2/3 直接跳到某一步（装机验收用）
  // 2026-12-07：验收时发现 `?setup=1&step=2` 里的 `&step` 很容易被外层壳/命令行吞掉，
  // 页面只收到 `?setup=1` 就永远停在第 1 步。所以另开一个 `?step=2` 单参数入口。
  var _ms = /[?&]step=(\d)/.exec(location.search);
  if (location.search.indexOf("setup=1") >= 0 || !!_ms) {
    show();
    loadProviders(true);
    step(_ms ? Math.min(3, Math.max(1, Number(_ms[1]))) : 1);
    if (_ms && Number(_ms[1]) === 3) goSummary();
    return;
  }
  (function check() {
    tries++;
    fetch("/api/settings", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var v = (d && d.values) || {};
        function yes(x) { return x === true || String(x) === "1"; }
        if (yes(v["app.setup_done"])) return;
        if (!yes(v["app.gender_chosen"]) || !yes(v["app.style_chosen"])) {
          if (tries < 90) setTimeout(check, 1200);
          return;
        }
        show();
        step(1);
        loadProviders();
      })
      .catch(function () { if (tries < 12) setTimeout(check, 800); });
  })();
})();

/* ---------- 从别处搬记忆（2026-11-22） ----------
   两步：先预览"它挑出了哪几条"，勾选后再写库。文件只在本地过一遍，不上传任何服务器。 */
(function () {
  var pick = document.getElementById("importPick");
  var file = document.getElementById("importFile");
  var note = document.getElementById("importNote");
  var list = document.getElementById("importList");
  var applyBtn = document.getElementById("importApply");
  if (!pick || !file || !list || !applyBtn) return;
  var lastCands = [];

  function say(text) {
    if (!note) return;
    note.textContent = text || "";
    note.style.display = text ? "" : "none";
  }

  // #10 三步向导：①选文件 ②挑要记的 ③导进来。步骤条一直摆着，用户不用猜下一步点哪。
  function _impStep(n) {
    var box = document.getElementById("importSteps");
    if (!box) return;
    var items = box.getElementsByTagName("span");
    for (var i = 0; i < items.length; i++) {
      items[i].className = (i + 1 === n) ? "on" : (i + 1 < n ? "done" : "");
    }
  }
  window._impStep = _impStep;

  pick.onclick = function () { file.click(); };

  file.onchange = function () {
    var f = file.files && file.files[0];
    if (!f) return;
    // #4 大文件别干等：先把体量说清楚（十几 MB 的导出文件要读好几秒，
    // 界面上只写"读 xxx 中…"会让人以为卡死了）
    var _mb = (f.size || 0) / 1048576;
    if (_mb >= 2) {
      say("读 " + f.name + " …（" + _mb.toFixed(1) + " MB，可能要十几秒，别关页面）");
    } else {
      say("读 " + f.name + " …");
    }
    list.style.display = "none";
    applyBtn.style.display = "none";
    _impStep(2);
    var reader = new FileReader();
    reader.onprogress = function (e) {
      if (!e.lengthComputable || !e.total) return;
      var pct = Math.min(100, Math.round((e.loaded / e.total) * 100));
      say("读 " + f.name + " … " + pct + "%（" + (e.loaded / 1048576).toFixed(1)
        + " / " + _mb.toFixed(1) + " MB）");
    };
    reader.onload = function () {
      // #31 CSV 走另一条路：不问"哪条值得记"，原样搬回来（按 what 去重）
      if ((f.name || "").toLowerCase().endsWith(".csv")) {
        var note0 = document.getElementById("importNote");
        var rd0 = new FileReader();
        rd0.onprogress = function (e) {
          if (!e.lengthComputable || !e.total) return;
          note0.style.display = "block";
          note0.textContent = "读 CSV … " + Math.round((e.loaded / e.total) * 100) + "%";
        };
        rd0.onload = function () {
          fetch("/api/memory/import/csv", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({text: String(rd0.result || "")})
          }).then(function (r) { return r.json(); }).then(function (j) {
            note0.style.display = "block";
            note0.textContent = "CSV 导入完成：新记 " + (j.written || 0) + " 条，跳过 " + (j.skipped || 0) + " 条（已在记忆里）";
            if (window.loadDataBox) window.loadDataBox();
          }).catch(function (e) {
            note0.style.display = "block";
            note0.textContent = "CSV 导入失败：" + e;
          });
        };
        rd0.readAsText(f, "utf-8");
        return;
      }
      // #4：文件读完了、后端还在挑事件——这一段没有进度可报，至少告诉他在动
      if (_mb >= 2) say("挑事件中…（" + _mb.toFixed(1) + " MB，最多十几秒，别关页面）");
      var _ys = parseInt((document.getElementById("importSince") || {}).value || "0", 10) || 0;
      var _since = _ys > 0 ? (Date.now() - _ys * 365 * 24 * 3600 * 1000) : 0;
      fetch("/api/memory/import/preview?name=" + encodeURIComponent(f.name) + "&since=" + _since, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: reader.result
      }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (x) {
          if (!x.ok) { say("读不懂：" + ((x.d && x.d.detail) || "未知错误")); return; }
          var d = x.d;
          lastCands = d.candidates || [];
          if (!lastCands.length) {
            say("读了 " + d.messages + " 句，没挑出值得记的事（这很常见：闲聊多、事件少）。");
            return;
          }
          say("读了 " + d.messages + " 句，挑出 " + lastCands.length + " 条。要哪些？");
          _impStep(2);
          list.innerHTML = lastCands.map(function (c, i) {
            var tag = c.tag ? "[" + c.tag + "]" : "[—]";
            return '<label style="display:flex;gap:8px;align-items:flex-start;padding:6px 0;'
              + 'border-top:1px dashed var(--border)">'
              + '<input type="checkbox" data-i="' + i + '" checked style="margin-top:4px">'
              + '<span style="font-size:13px;line-height:1.6">' + tag + " " + c.text + '</span></label>';
          }).join("");
          list.style.display = "";
          applyBtn.style.display = "";
        })
        .catch(function (e) { say("出错：" + e.message); });
    };
    reader.onerror = function () { say("读文件失败"); };
    reader.readAsArrayBuffer(f);
  };

  applyBtn.onclick = function () {
    var boxes = list.querySelectorAll('input[type=checkbox]');
    var texts = [];
    for (var i = 0; i < boxes.length; i++) {
      if (boxes[i].checked) {
        var c = lastCands[Number(boxes[i].getAttribute("data-i"))];
        if (c) texts.push(c.text);
      }
    }
    if (!texts.length) { say("一条都没选。"); return; }
    applyBtn.disabled = true;
    fetch("/api/memory/import/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ texts: texts })
    }).then(function (r) { return r.json(); })
      .then(function (d) {
        applyBtn.disabled = false;
        var _w = d.why || {};
        var _bits = [];
        if (_w["duplicate"]) _bits.push("已在记忆里 " + _w["duplicate"]);
        if (_w["instruction"]) _bits.push("像指令 " + _w["instruction"]);
        if (_w["weak"]) _bits.push("不够具体 " + _w["weak"]);
        var _tail = _bits.length ? "（" + _bits.join("、") + "）" : (d.note ? "（" + d.note + "）" : "");
        var _bk = (d.backed_up === true) ? "（导入前已存了一份快照）"
                                            : "（注意：这次没存成快照）";
        say("导入完成：新记 " + (d.created || 0) + " 条，跳过 " + (d.skipped || 0) + " 条" + _tail + " " + _bk);
        _impStep(3);
        list.style.display = "none";
        applyBtn.style.display = "none";
      })
      .catch(function (e) {
        applyBtn.disabled = false;
        say("导入失败：" + e.message);
      });
  };
})();

  /* 一键搬家（2026-11-22）：先自动探测 dsh-pet 的底本，扫到就给个确认按钮。
     探测的规则全在后端（只读、不写回 ~/.dsh），这里只负责显示与确认。 */
  (function () {
    var btn = document.getElementById("migrateScan");
    if (!btn) return;
    var note = document.getElementById("migrateNote");
    var box = document.getElementById("migrateFound");

    function say(t) { if (note) note.textContent = t; }

    function esc(t) {
      return String(t).replace(/[&<>"]/g, function (c) {
        return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
      });
    }

    function scan() {
      say("正在找…");
      if (box) box.innerHTML = "";
      fetch("/api/memory/migrate/detect", { cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          var pets = (d.pet || []).filter(function (x) { return x && x.messages > 0; });
          if (!pets.length) {
            say("这台电脑上没找到能接过来的记忆（没看到 dsh-pet 的底本）。");
            return;
          }
          var p = pets[0];
          say("找到 " + pets.length + " 份，先搬最近的这份：");
          var sess = (d.sessions || []).reduce(function (n, x) { return n + (x.sessions || 0); }, 0);
          if (box) {
            box.innerHTML =
              '<div class="guardian-note">' + esc(p.path) + "<br>大约 " + p.messages + " 条对话</div>" +
              '<button class="ghost-btn" id="migrateDo" style="width:100%;margin:6px 0 10px">搬进来</button>';
            var doBtn = document.getElementById("migrateDo");
            if (sess > 0) {
              box.insertAdjacentHTML("beforeend",
                '<div class="guardian-note">另外还有 ' + sess + " 个旧会话文件（~/.dsh/sessions）</div>" +
                '<button class="ghost-btn" id="migrateSess" style="width:100%;margin:0 0 10px">把旧会话也搬进来</button>');
              var sb = document.getElementById("migrateSess");
              if (sb) sb.onclick = function () {
                sb.disabled = true;
                sb.textContent = "搬着…（文件多会慢一点）";
                fetch("/api/memory/migrate/sessions", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: "{}"
                }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
                  .then(function (res) {
                    if (!res.ok) throw new Error((res.j && res.j.detail) || "搬不了");
                    say("旧会话搬好了：新记 " + res.j.messages + " 条，跳过 " + res.j.skipped + " 条。");
                    if (window.loadDataBox) window.loadDataBox();
                  })
                  .catch(function (e) { say("旧会话没搬成：" + e.message); sb.disabled = false; });
              };
            }
            if (doBtn) doBtn.onclick = function () {
              doBtn.disabled = true;
              doBtn.textContent = "搬着…";
              fetch("/api/memory/migrate/pet", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: "{}"
              }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
                .then(function (res) {
                  if (!res.ok) throw new Error((res.j && res.j.detail) || "搬不了");
                  say("搬好了：新记 " + res.j.messages + " 条，跳过重复 " + res.j.skipped + " 条。");
                  box.innerHTML = "";
                  if (window.loadDataBox) window.loadDataBox();
                })
                .catch(function (e) {
                  say("没搬成：" + e.message);
                  doBtn.disabled = false;
                  doBtn.textContent = "搬进来";
                });
            };
          }
        })
        .catch(function (e) { say("找的时候出错了：" + e.message); });
    }

    btn.onclick = scan;
  })();

  /* 手机端输入栏收拢（2026-12-01 主人要求）：只留语音输入＋⋯，
     三个次要按钮（机器人 / 免提常听 / 分享链接）收进⋯里，点开才滑出来，输入框跟着变窄。 */
  (function () {
    var bar = document.querySelector(".inputbar");
    var more = document.getElementById("moreBtn");
    if (!bar || !more) return;
    function setOpen(v) {
      bar.classList.toggle("extra-open", !!v);
      more.classList.toggle("on", !!v);
      more.setAttribute("aria-expanded", v ? "true" : "false");
    }
    more.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      setOpen(!bar.classList.contains("extra-open"));
    });
    ["robotBtn", "handsFreeBtn", "shareLinkBtn"].forEach(function (id) {
      var el = document.getElementById(id);
      if (!el) return;
      el.addEventListener("click", function () { setOpen(false); });
    });
    var msgs = document.getElementById("messages");
    if (msgs) msgs.addEventListener("pointerdown", function () { setOpen(false); }, { passive: true });
    var ta = document.getElementById("input");
    if (ta) ta.addEventListener("focus", function () { setOpen(false); });
  })();

  /* 表情（2026-12-01 主人要求）：点表情键在输入栏上方开一个面板，选一个直接插进输入框光标处。
     手机端它跟机器人/免提/分享链接一起收进⋯，展开后才看得到。 */
  (function () {
    var btn = document.getElementById("emojiBtn");
    var ta = document.getElementById("input");
    if (!btn || !ta) return;
    var pop = null;
    var GROUPS = [
      { t: "常用", list: ["😀","😄","😁","😆","😅","😂","🤣","😊","😇","🙂","😉","😍","🥰","😘","😋","😜","😝","🤪","🤗","🤔","🤨","😐","😑","😴","🥳","😎","🤩","🥺"] },
      { t: "小情绪", list: ["😢","😭","😤","😡","🤯","😱","😰","😥","😪","😌","😏","🙄","😬","🤫","🤭","😳","😢","😷","🤒","😅"] },
      { t: "手势", list: ["👍","👎","👌","✌️","🤞","🤟","🤙","👋","🙌","👏","🙏","💪","🤝","✋","👀","🤗"] },
      { t: "心情", list: ["❤️","🧡","💛","💚","💙","💜","🖤","🤍","💔","💕","💖","💗","💓","💞","💘"] },
      { t: "小东西", list: ["🐱","🐶","🐼","🐰","🦊","🐻","🐷","🐸","🐵","🐧","🐤","🌸","🌻","🌈","☀️","🌙","⭐","🍀","🍎","🍓","🍰","☕","🍵","🎁","🎈"] }
    ];
    function close() {
      if (pop && pop.parentNode) pop.parentNode.removeChild(pop);
      pop = null;
      btn.classList.remove("on");
      btn.setAttribute("aria-expanded", "false");
    }
    function insert(ch) {
      var s = ta.selectionStart, e = ta.selectionEnd;
      if (typeof s !== "number") { s = e = ta.value.length; }
      ta.value = ta.value.slice(0, s) + ch + ta.value.slice(e);
      var pos = s + ch.length;
      ta.focus();
      try { ta.setSelectionRange(pos, pos); } catch (err) {}
      ta.dispatchEvent(new Event("input", { bubbles: true }));
      // 手机上一个一个点着塞最顺手，键盘上来后别让面板挡住
      if (window.innerWidth <= 640) close();
    }
    function build() {
      var p = document.createElement("div");
      p.className = "emoji-pop";
      GROUPS.forEach(function (g) {
        var h = document.createElement("h4");
        h.textContent = g.t;
        p.appendChild(h);
        var grid = document.createElement("div");
        grid.className = "emoji-grid";
        g.list.forEach(function (ch) {
          var b = document.createElement("button");
          b.type = "button";
          b.className = "emoji-item";
          b.textContent = ch;
          b.title = "放进输入框";
          b.addEventListener("click", function (ev) {
            ev.preventDefault();
            ev.stopPropagation();
            insert(ch);
          });
          grid.appendChild(b);
        });
        p.appendChild(grid);
      });
      document.body.appendChild(p);
      var r = btn.getBoundingClientRect();
      var w = p.offsetWidth, h = p.offsetHeight;
      var left = Math.min(Math.max(8, r.left), window.innerWidth - w - 8);
      var top = r.top - h - 10;
      if (top < 8) top = r.bottom + 10;
      p.style.left = Math.round(left) + "px";
      p.style.top = Math.round(top) + "px";
      p.addEventListener("pointerdown", function (ev) { ev.stopPropagation(); });
      pop = p;
      btn.classList.add("on");
      btn.setAttribute("aria-expanded", "true");
    }
    btn.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (pop) { close(); return; }
      build();
    });
    document.addEventListener("pointerdown", function (e) {
      if (pop && !pop.contains(e.target) && e.target !== btn) close();
    }, true);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") close();
    });
    // 点发送 / 切会话就把面板收掉，别留在屏幕上
    var send = document.getElementById("sendBtn");
    if (send) send.addEventListener("click", close);
    window.addEventListener("resize", close);
  })();

