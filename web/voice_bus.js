/* 跨窗口语音仲裁（2026-12-23，修「两个声音同时说一段话」）
   桌面端同一个源下同时活着主窗 index.html、独立对话窗 mini_chat.html、壳页 shell.html。
   以前每个页面都自己自动播报：
     - 主窗打字：主窗播一遍；迷你对话窗 6 秒轮询到同一条又播一遍；
     - 对话窗打字：对话窗播一遍；主窗 WebSocket 收到回复又合成播一遍。
   这里用 localStorage 租约 + BroadcastChannel 做单麦仲裁：同一时刻只允许一个页面出声；
   谁开始播就广播 stop，其他页面立刻停掉自己的音频/系统朗读，绝不叠音。
   纯前端、无网络请求，浏览器与 Electron 同源窗口共用。 */
(function (root) {
  "use strict";
  var TAB_ID = "vb-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
  var LEASE_KEY = "deskpet.voice.lease.v1";
  var STOP_KEY = "deskpet.voice.stop.v1";
  var LEASE_MS = 15000;
  var HEARTBEAT_MS = 3000;
  var bc = null;
  try { if (root.BroadcastChannel) bc = new root.BroadcastChannel("deskpet-voice-bus"); } catch (e) { bc = null; }
  var stopFns = [];
  var holdTimer = null;
  var myRole = "";
  var lastStopStamp = 0;

  function readJson(key) {
    try { return JSON.parse(root.localStorage.getItem(key) || "null"); } catch (e) { return null; }
  }
  function writeJson(key, obj) {
    try { root.localStorage.setItem(key, JSON.stringify(obj)); } catch (e) {}
  }
  function nowMs() { return Date.now(); }

  function owner() {
    var cur = readJson(LEASE_KEY);
    if (!cur || !cur.id || Number(cur.until || 0) <= nowMs()) return null;
    return cur;
  }
  function isMine() {
    var cur = readJson(LEASE_KEY);
    return !!(cur && cur.id === TAB_ID && Number(cur.until || 0) > nowMs());
  }
  function setLease(role) {
    var now = nowMs();
    var lease = { id: TAB_ID, role: role || myRole || "window", at: now, until: now + LEASE_MS };
    writeJson(LEASE_KEY, lease);
    return lease;
  }
  function claim(role) {
    myRole = role || myRole || "window";
    var lease = setLease(myRole);
    if (bc) { try { bc.postMessage({ type: "claim", lease: lease }); } catch (e) {} }
    return true;
  }
  function keepAlive() {
    if (!isMine()) return;
    setLease(myRole);
    if (bc) { try { bc.postMessage({ type: "heartbeat", lease: readJson(LEASE_KEY) }); } catch (e) {} }
  }
  function startHold() {
    if (holdTimer) return;
    holdTimer = setInterval(keepAlive, HEARTBEAT_MS);
  }
  function stopHold() {
    if (holdTimer) { clearInterval(holdTimer); holdTimer = null; }
  }
  function fireStop(info) {
    for (var i = 0; i < stopFns.length; i++) {
      try { stopFns[i](info || {}); } catch (e) {}
    }
  }
  function broadcastStop(role) {
    var payload = { id: TAB_ID, role: role || myRole || "window", at: nowMs() };
    writeJson(STOP_KEY, payload);
    if (bc) { try { bc.postMessage({ type: "stop", payload: payload }); } catch (e) {} }
  }
  function handleRemoteStop(info) {
    if (!info || info.id === TAB_ID) return;
    var stamp = Number(info.at || 0);
    if (stamp && stamp <= lastStopStamp) return;
    lastStopStamp = stamp;
    fireStop(info);
  }
  function onRemoteClaim(lease) {
    if (!lease || lease.id === TAB_ID) return;
    // 另一个窗口刚被用户启用（发消息/点播放/切过去），本窗口若在播立刻让路。
    fireStop({ id: lease.id, role: lease.role, at: Number(lease.at || nowMs()) });
  }

  /* 用户在这个窗口里动了（发消息/点播放/聚焦输入）：由这个窗口接管喇叭。 */
  function focus(role) {
    myRole = role || myRole || "window";
    var prev = owner();
    var lease = setLease(myRole);
    if (bc) { try { bc.postMessage({ type: "claim", lease: lease }); } catch (e) {} }
    if (prev && prev.id !== TAB_ID) {
      // 另一个窗口正在播：通知它停下（发 claim 本身也会触发，这里再显式发一次 stop 兜底）。
      broadcastStop(myRole);
    }
    return lease;
  }

  /* 自动播报前问一句：现在轮不轮得到我？
     visible=false（窗口隐藏）直接不播；没有租约或租约已过期则由当前页接管；
     别的窗口持有未过期租约则让给它。 */
  function canAutoPlay(role, visible) {
    if (visible === false) return false;
    myRole = role || myRole || "window";
    var cur = owner();
    if (cur && cur.id !== TAB_ID) return false;
    if (!cur) {
      var lease = setLease(myRole);
      if (bc) { try { bc.postMessage({ type: "claim", lease: lease }); } catch (e) {} }
    }
    return true;
  }

  /* 真正开始播：抢租约 + 通知所有别的窗口立刻静音 + 播放期间续租。 */
  function begin(role) {
    myRole = role || myRole || "window";
    claim(myRole);
    broadcastStop(myRole);
    startHold();
    return true;
  }
  function end() {
    stopHold();
  }
  function onStop(fn) {
    if (typeof fn === "function") stopFns.push(fn);
  }
  function debug() {
    return { id: TAB_ID, role: myRole, owner: owner(), mine: isMine(), holding: !!holdTimer };
  }

  if (bc) {
    bc.onmessage = function (ev) {
      var d = ev && ev.data;
      if (!d || !d.type) return;
      if (d.type === "stop") handleRemoteStop(d.payload);
      else if (d.type === "claim") onRemoteClaim(d.lease);
    };
  }
  root.addEventListener("storage", function (ev) {
    if (!ev || !ev.key) return;
    if (ev.key === STOP_KEY) {
      var p = null;
      try { p = JSON.parse(ev.newValue || "null"); } catch (e) {}
      handleRemoteStop(p);
    } else if (ev.key === LEASE_KEY) {
      var l = null;
      try { l = JSON.parse(ev.newValue || "null"); } catch (e) {}
      if (l && l.id && l.id !== TAB_ID && Number(l.until || 0) > nowMs()) onRemoteClaim(l);
    }
  });
  root.addEventListener("pagehide", function () { stopHold(); });

  root.VoiceBus = {
    id: TAB_ID,
    claim: focus,
    canAutoPlay: canAutoPlay,
    begin: begin,
    end: end,
    broadcastStop: broadcastStop,
    onStop: onStop,
    owner: owner,
    isMine: isMine,
    debug: debug
  };
})(window);