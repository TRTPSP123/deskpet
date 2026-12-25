/* K656：小桌养成共享前端小工具（装扮徽章 + fetch 封装）。
   只包含本地静态 SVG 与同源 API 调用；不引外链、不存用户数据。 */
(function () {
  "use strict";
  var SVGS = {
    leaf: '<svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="22" fill="#eef9ea" stroke="#b9dfa9"/><path d="M24 34c0-8 0-13 0-18" stroke="#5c9b4c" stroke-width="2.4" stroke-linecap="round" fill="none"/><path d="M24 21c-7-1-10-5-10-10 6 0 10 3 10 10z" fill="#7fc66b"/><path d="M24 26c7-1 10-5 10-10-6 0-10 3-10 10z" fill="#9bda86"/></svg>',
    scarf: '<svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="22" fill="#fff0ef" stroke="#f2b8b2"/><path d="M13 20c7 4 15 4 22 0l-2 8c-6 3-12 3-18 0z" fill="#e56b64"/><path d="M29 26l3 11-6 2-2-11z" fill="#cf554f"/><path d="M13 27c2 2 4 7 4 11" stroke="#f3c3bd" stroke-width="2" stroke-linecap="round" fill="none"/></svg>',
    bow: '<svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="22" fill="#fff0f6" stroke="#f4b7d2"/><path d="M23 24c-5-6-11-6-12-2-1 4 5 7 12 2z" fill="#f08ab7"/><path d="M25 24c5-6 11-6 12-2 1 4-5 7-12 2z" fill="#f08ab7"/><circle cx="24" cy="24" r="3" fill="#d95f95"/></svg>',
    bell: '<svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="22" fill="#fff9e6" stroke="#f0d48a"/><path d="M24 13c-5 0-8 4-8 9v5l-3 3h22l-3-3v-5c0-5-3-9-8-9z" fill="#f4c84f" stroke="#d7a72c" stroke-width="1.6"/><circle cx="24" cy="33" r="2.4" fill="#a97c1f"/><path d="M24 11v2" stroke="#d7a72c" stroke-width="2" stroke-linecap="round"/></svg>',
    glasses: '<svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="22" fill="#eef3ff" stroke="#b7c7ef"/><circle cx="16.5" cy="24" r="6" fill="none" stroke="#4b5a8a" stroke-width="2.2"/><circle cx="31.5" cy="24" r="6" fill="none" stroke="#4b5a8a" stroke-width="2.2"/><path d="M22.5 24h3M10.5 23l2 1M37.5 23l-2 1" stroke="#4b5a8a" stroke-width="2" stroke-linecap="round"/></svg>',
    star_pin: '<svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="22" fill="#fff8e8" stroke="#f3d69a"/><path d="M24 11l3.7 7.6 8.3 1.2-6 5.8 1.4 8.3L24 30l-7.4 3.9 1.4-8.3-6-5.8 8.3-1.2z" fill="#ffc94d" stroke="#e3aa2d" stroke-width="1.5" stroke-linejoin="round"/></svg>',
    moon: '<svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="22" fill="#f1f0ff" stroke="#c8c1f0"/><path d="M29 12a13 13 0 1 0 7 22 11 11 0 1 1-7-22z" fill="#f2c94c" stroke="#d6a92f" stroke-width="1.5"/><path d="M33 15l1.2 2.6 2.8.4-2 2 .5 2.8-2.5-1.3-2.5 1.3.5-2.8-2-2 2.8-.4z" fill="#fff" opacity=".9"/></svg>',
    crown: '<svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="22" fill="#fff7ea" stroke="#f0d09a"/><path d="M12 31l1.5-13 6.5 6 4-9 4 9 6.5-6L36 31z" fill="#ffcc4d" stroke="#d9a127" stroke-width="1.6" stroke-linejoin="round"/><path d="M13 34h22" stroke="#d9a127" stroke-width="3" stroke-linecap="round"/><circle cx="24" cy="25" r="2" fill="#e86060"/></svg>'
  };
  function renderAccessory(el, id) {
    if (!el) return;
    var key = String(id || "");
    if (!key || !SVGS[key]) {
      el.hidden = true;
      el.setAttribute("data-item", "");
      el.innerHTML = "";
      return;
    }
    el.innerHTML = SVGS[key];
    el.setAttribute("data-item", key);
    el.hidden = false;
  }
  function api(path, opt) {
    return fetch(path, Object.assign({ cache: "no-store" }, opt || {})).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: "HTTP " + r.status }; }).then(function (d) {
        if (!r.ok && d && typeof d === "object" && d.ok !== false) d.ok = false;
        return d;
      });
    });
  }
  window.CareKit = { renderAccessory: renderAccessory, api: api };
})();