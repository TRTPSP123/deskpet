/* 首启引导（2026-11-19）：刚装上、还没接上大脑时，问一句要不要现在接。
   四条规矩：key 只存本机、不弹权限、能跳过、没 key 也能用（只是会说"还没接上大脑"）。
   这条链路独立于 app.js：出问题最多是这张卡片不显示，不影响聊天。 */
(() => {
  const VER = "20261119onboard3";
  const API = "/api/onboarding";

  const css = `
  .ob-mask{position:fixed;inset:0;z-index:70;display:flex;align-items:center;justify-content:center;
    padding:16px;background:rgba(18,12,30,.52);-webkit-backdrop-filter:blur(3px);backdrop-filter:blur(3px)}
  .ob-mask.hidden{display:none}
  .ob-card{width:100%;max-width:430px;max-height:90vh;overflow:auto;background:#fff;border-radius:18px;
    padding:20px 18px 16px;box-shadow:0 20px 56px rgba(0,0,0,.30);font-size:14px;color:#241d33}
  .ob-art{display:block;width:100%;max-width:340px;height:auto;margin:-6px auto 2px}
  .ob-title{font-size:17px;font-weight:700;margin:0 0 6px}
  .ob-sub{font-size:13px;line-height:1.6;color:#6b6480;margin:0 0 14px}
  .ob-label{font-size:12px;color:#8a83a0;margin:12px 0 6px}
  .ob-grid{display:flex;flex-wrap:wrap;gap:8px}
  .ob-pv{flex:1 1 44%;min-width:130px;text-align:left;border:1.5px solid #e7e2f2;background:#fbfaff;
    border-radius:12px;padding:9px 11px;cursor:pointer;font-size:13.5px;color:#2c2440;transition:.15s}
  .ob-pv:hover{border-color:#c9bcf0}
  .ob-pv.on{border-color:#7c3aed;background:#f4edff;box-shadow:0 0 0 2px rgba(124,58,237,.12)}
  .ob-pv.off{opacity:.45;cursor:not-allowed}
  .ob-pv small{display:block;font-size:11px;color:#9a93ad;margin-top:2px}
  .ob-input,.ob-sel{width:100%;box-sizing:border-box;border:1.5px solid #e7e2f2;border-radius:11px;
    padding:10px 12px;font-size:14px;background:#fff;color:#241d33;outline:none}
  .ob-input:focus,.ob-sel:focus{border-color:#7c3aed}
  .ob-sel{margin-top:8px}
  .ob-hint{font-size:12px;line-height:1.55;color:#8a83a0;margin-top:8px}
  .ob-status{font-size:13px;line-height:1.5;margin-top:12px;min-height:19px}
  .ob-status.ok{color:#0f9d58}
  .ob-status.bad{color:#d93025}
  .ob-row{display:flex;gap:8px;margin-top:16px;align-items:center}
  .ob-btn{flex:1;border:0;border-radius:12px;padding:11px 12px;font-size:14px;font-weight:600;cursor:pointer}
  .ob-btn.primary{background:#7c3aed;color:#fff}
  .ob-btn.primary:disabled{background:#cbbef0;cursor:default}
  .ob-btn.ghost{background:#f3f0fa;color:#5b5470}
  .ob-skip{background:none;border:0;color:#9a93ad;font-size:13px;cursor:pointer;padding:8px 2px}
  .ob-foot{display:flex;justify-content:space-between;align-items:center;margin-top:10px}
  .ob-link{background:none;border:0;color:#7c3aed;font-size:12.5px;cursor:pointer;padding:4px 0}
  `;

  let state = null;
  let chosen = null;
  let mask = null;

  function injectCss() {
    if (document.getElementById("ob-style")) return;
    const s = document.createElement("style");
    s.id = "ob-style";
    s.textContent = css;
    document.head.appendChild(s);
  }

  async function post(path, body) {
    const r = await fetch(API + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    return r.json();
  }

  async function getState() {
    try {
      const r = await fetch(API + "/state", { cache: "no-store" });
      if (!r.ok) return { ok: false, status: r.status, data: null };
      return { ok: true, status: r.status, data: await r.json() };
    } catch (e) {
      return { ok: false, status: 0, data: null };
    }
  }

  function pvOf(id) {
    return (state.providers || []).find((p) => p.id === id) || null;
  }

  function paint() {
    if (!mask) return;
    const sel = mask.querySelector(".ob-pv.on");
    if (sel) sel.classList.remove("on");
    const btn = mask.querySelector(`.ob-pv[data-id="${chosen}"]`);
    if (btn) btn.classList.add("on");

    const p = pvOf(chosen);
    const selEl = mask.querySelector(".ob-sel");
    const hintEl = mask.querySelector(".ob-hint");
    if (p && p.models && p.models.length > 1) {
      selEl.classList.remove("hidden");
      selEl.innerHTML = p.models.map((m) => `<option value="${m}">${m}</option>`).join("");
      // 2026-12-12 空壳验收：下拉框默认选中第一项，而方舟的第一项是
      // doubao-seed-evolving（不是这家推荐的 default_model）。用户点“试一下”
      // 直接报“模型名不认识”，看起来像 Key 坏了。这里显式选回该家的默认模型。
      if (p.default_model) selEl.value = p.default_model;
      if (!selEl.value && p.models.length) selEl.value = p.models[0];
    } else {
      selEl.classList.add("hidden");
    }
    if (hintEl) hintEl.textContent = p ? p.hint + "（key 只存在这台电脑上，不传给我们）" : "";
  }

  function status(text, kind) {
    const el = mask && mask.querySelector(".ob-status");
    if (!el) return;
    el.textContent = text || "";
    el.className = "ob-status" + (kind ? " " + kind : "");
  }

  function open(s) {
    injectCss();
    state = s || state;
    if (!state) return;
    if (mask) mask.remove();

    const ready = (state.providers || []).filter((p) => p.ready);
    chosen = state.provider && pvOf(state.provider) && pvOf(state.provider).ready
      ? state.provider
      : (ready[0] || {}).id;

    mask = document.createElement("div");
    mask.className = "ob-mask";
    mask.innerHTML = `
      <div class="ob-card" role="dialog" aria-modal="true" aria-label="接上大模型">
        <img class="ob-art" src="/img/about-illustration.png" alt="">
      <div class="ob-title">先把大脑接上</div>
        <div class="ob-sub">小桌说话要靠一个大模型。key 是你自己账号的，钱从你自己那儿扣，
          只存在这台电脑上——我们这边收不到。</div>
        <div class="ob-label">用哪家</div>
        <div class="ob-grid">
          ${(state.providers || []).map((p) => `
            <button class="ob-pv ${p.ready ? "" : "off"}" data-id="${p.id}" ${p.ready ? "" : "disabled"}>
              ${p.label}${p.has_key ? " ·已有" : ""}
              ${p.ready ? "" : "<small>即将支持</small>"}
            </button>`).join("")}
        </div>
        <div class="ob-label">API key</div>
        <input class="ob-input" type="password" placeholder="粘贴 key（sk-…）" autocomplete="off" spellcheck="false">
        <select class="ob-sel hidden"></select>
        <div class="ob-hint"></div>
        <div class="ob-status"></div>
        <div class="ob-row">
          <button class="ob-btn ghost" data-act="test">试一下</button>
          <button class="ob-btn primary" data-act="save">存下来</button>
        </div>
        <div class="ob-foot">
          <button class="ob-link" data-act="why">怎么弄 key？</button>
          <button class="ob-skip" data-act="skip">以后再说</button>
        </div>
      </div>`;

    mask.addEventListener("click", (e) => {
      const pv = e.target.closest(".ob-pv");
      if (pv && !pv.disabled) {
        chosen = pv.dataset.id;
        paint();
        return;
      }
      const act = e.target.closest("[data-act]");
      if (!act) return;
      const kind = act.dataset.act;
      if (kind === "test") doTest();
      if (kind === "save") doSave();
      if (kind === "skip") doSkip();
      if (kind === "why") {
        const p = pvOf(chosen);
        status(p ? p.hint : "", "");
      }
    });

    document.body.appendChild(mask);
    paint();
    const inp = mask.querySelector(".ob-input");
    if (inp) setTimeout(() => inp.focus(), 60);
  }

  function keyValue() {
    const inp = mask && mask.querySelector(".ob-input");
    return inp ? inp.value.trim() : "";
  }

  function modelValue() {
    const sel = mask && mask.querySelector(".ob-sel");
    if (sel && !sel.classList.contains("hidden") && sel.value) return sel.value;
    const p = pvOf(chosen);
    return p ? p.default_model : "";
  }

  async function doTest() {
    const p = pvOf(chosen);
    if (!p) return;
    if (!p.ready) return status("这家还没接上", "bad");
    const key = keyValue() || (p.has_key ? "" : "");
    if (!key && !p.has_key) return status("先把 key 粘进来", "bad");
    status("试一下…", "");
    try {
      const r = await post("/test", { provider: chosen, api_key: key, model: modelValue() });
      status(r.message || (r.ok ? "通了" : "没通"), r.ok ? "ok" : "bad");
    } catch (e) {
      status("试的时候出错了：" + e, "bad");
    }
  }

  async function doSave() {
    const p = pvOf(chosen);
    if (!p || !p.ready) return;
    const key = keyValue();
    if (!key) return status("先把 key 粘进来", "bad");
    status("存一下…", "");
    try {
      // 2026-12-12 空壳验收：原来“存下来”不验证，模型名填错也会存进设置，
      // 用户回到聊天才发现每句都失败。存之前先按同一套参数试一次，不通就不落库。
      const t = await post("/test", { provider: chosen, api_key: key, model: modelValue() });
      if (!t.ok) {
        status(t.message || "没通，先别存；检查 Key 和模型名", "bad");
        return;
      }
      const r = await post("/llm", { provider: chosen, api_key: key, model: modelValue() });
      if (r.ok) {
        status("好了，我现在能说话了", "ok");
        setTimeout(() => {
          if (mask) mask.remove();
          mask = null;
        }, 900);
      } else {
        status(r.error || "没存上", "bad");
      }
    } catch (e) {
      status("存的时候出错了：" + e, "bad");
    }
  }

  async function doSkip() {
    try { await post("/skip", {}); } catch (e) {}
    if (mask) mask.remove();
    mask = null;
  }

  async function maybeOpen() {
    const res = await getState();
    if (!res.ok) { markUnsupported(); return; }
    state = res.data;
    if (state && state.needs_key && !state.skipped) open(state);
  }

  function markUnsupported() {
    const b = document.getElementById("onboardBtn");
    if (b) b.title = "这个版本的程序还不支持在这里填 key（装一次新的安装包就行）";
  }

  /* 后端还是旧版本时（前端热更新了、后端没跟着重启），别留一个点了没反应的按钮。
     2026-11-19 用户实测踩到：旧后端没有 /api/onboarding，fetch 404 被 catch 吞掉。 */
  function openUnsupported(status) {
    injectCss();
    if (mask) mask.remove();
    mask = document.createElement("div");
    mask.className = "ob-mask";
    mask.innerHTML = `
      <div class="ob-card" role="dialog" aria-modal="true" aria-label="接上大模型">
        <div class="ob-title">先把大脑接上</div>
        <div class="ob-sub">这个版本的程序还是旧的（${status === 404 ? "接口没找到" : "没连上它自己的服务"}）——
          装一次新的安装包，就能在这里填 key 了。现在也照常能用，只是它会说"还没接上大脑"。</div>
        <div class="ob-row"><button class="ob-btn primary" data-act="close">知道了</button></div>
      </div>`;
    mask.addEventListener("click", (e) => {
      const act = e.target.closest("[data-act]");
      if (act && act.dataset.act === "close") { mask.remove(); mask = null; return; }
      if (e.target === mask) { mask.remove(); mask = null; }
    });
    document.body.appendChild(mask);
  }

  window.openOnboarding = async function () {
    const res = await getState();
    if (!res.ok) { openUnsupported(res.status); return; }
    state = res.data;
    open(state);
  };

  function bindSettings() {
    const b = document.getElementById("onboardBtn");
    if (b) b.addEventListener("click", () => window.openOnboarding());
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => { bindSettings(); maybeOpen(); });
  } else {
    bindSettings();
    maybeOpen();
  }
  window.__ONBOARDING_VER = VER;
})();
