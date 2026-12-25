/* 桌宠的「身份/头像/背景」统一入口（K669 重写；原名 petid.js）
 *
 * 主人要求：上传了某个头像，全站所有头像都用那一张；改头像后全部跟着改；
 * 背景按性别用内置的男女两张，用户自己传了背景就用上传的，不要这里一套那里一套。
 *
 * 唯一数据源：GET /api/identity（后端 app/api/identity.py）
 *   { user:{avatar,display_avatar,default_avatar}, pet:{nickname,avatar,display_avatar,default_avatar,gender,look,face},
 *     background:{gender,default_url,defaults,effective,sources}, pet_window:{animation_url,cover_url,avatar_url,source} }
 *
 * 页面里只写占位：
 *   <span data-petname>小桌</span>      桌宠名字
 *   <span data-petname-short>桌</span>  名字最后一个字
 *   <img data-petavatar>               桌宠头像（上传的 → 性别/长相系统默认）
 *   <img data-useravatar>              用户头像（上传的 → 系统默认）
 * 动态卡片读 window.PET.avatarUrl() / PET.userAvatarUrl() / PET.bgUrl(page) / PET.ready
 */
(function () {
  var CACHE_KEY = 'deskpet.identity.cache';
  var PING_KEY = 'deskpet.identity.ping';
  var ROLE_KEY = 'deskpet.identity.role';
  var USER_DEFAULT = '/icons/avatar-user.png';

  function makeDefault(gender, look) {
    var fem = gender === 'female';
    var stem = fem ? '/icons/avatar-bot-f' : '/icons/avatar-bot';
    if (look && String(look) !== '1') stem += '-' + String(look);
    return stem + '.png';
  }

  var PET = {
    name: '小桌', gender: 'male', look: '1', avatar: '', face: true,
    charId: '', _roleChanged: false,
    userAvatar: '', userNickname: '',
    data: null, ready: null, _rev: '', _at: 0, _loading: null
  };
  window.PET = PET;

  function normProfile(data) {
    var d = data && typeof data === 'object' ? data : {};
    var user = d.user || {}, pet = d.pet || {};
    if (!user.display_avatar) {
      var up = user.avatar || '';
      user = {
        nickname: user.nickname || '', avatar: up,
        default_avatar: USER_DEFAULT,
        display_avatar: up || USER_DEFAULT,
        source: up ? 'uploaded' : 'default'
      };
    }
    if (!pet.display_avatar) {
      var g = pet.gender === 'female' ? 'female' : 'male';
      var lk = String(pet.look || '1');
      var bup = pet.avatar || '';
      pet = {
        nickname: pet.nickname || '', avatar: bup,
        default_avatar: pet.default_avatar || makeDefault(g, lk),
        display_avatar: bup || pet.default_avatar || makeDefault(g, lk),
        gender: g, look: lk, face: pet.face !== false,
        source: bup ? 'uploaded' : 'default'
      };
    }
    return { user: user, pet: pet, background: d.background || null, pet_window: d.pet_window || null, character: d.character || null, rev: d.rev || '' };
  }

  function applyIdentity(data) {
    var n = normProfile(data);
    var prevChar = PET.charId;
    PET.data = n;
    PET._rev = n.rev || '';
    PET.charId = (n.character && n.character.id) ? String(n.character.id) : '';
    if (prevChar && PET.charId && prevChar !== PET.charId) PET._roleChanged = true;
    PET.name = String(n.pet.nickname || '小桌').slice(0, 12) || '小桌';
    PET.gender = n.pet.gender === 'female' ? 'female' : 'male';
    PET.look = String(n.pet.look || '1');
    PET.face = n.pet.face !== false;
    PET.avatar = n.pet.avatar || '';
    PET.userAvatar = n.user.avatar || '';
    PET.userNickname = n.user.nickname || '';
  }

  /* 头像必须和主页同一套：先看上传的，再按性别 + 长相取基础图。 */
  PET.avatarUrl = function (expr) {
    if (PET.avatar) return PET.avatar;
    var base = PET.data && PET.data.pet && PET.data.pet.default_avatar;
    if (expr && PET.face !== false && expr !== 'calm') {
      var FACE = { happy: 1, low: 1, tired: 1, think: 1, surprised: 1 };
      if (FACE[expr]) {
        var g = PET.gender === 'female', lk = (PET.look && PET.look !== '1') ? ('-' + PET.look) : '';
        return (g ? '/icons/avatar-bot-f' : '/icons/avatar-bot') + lk + '-' + expr + '.png';
      }
    }
    return base || makeDefault(PET.gender, PET.look);
  };
  PET.defaultAvatar = function () {
    return (PET.data && PET.data.pet && PET.data.pet.default_avatar) || makeDefault(PET.gender, PET.look);
  };
  PET.userAvatarUrl = function () {
    if (PET.userAvatar) return PET.userAvatar;
    return (PET.data && PET.data.user && PET.data.user.default_avatar) || USER_DEFAULT;
  };
  PET.bg = function (page) {
    var bg = PET.data && PET.data.background;
    if (!bg) return { url: '', source: '' };
    var key = { chat: 'background.chat', moments: 'background.moments' }[page || ''] || '';
    var url = (key && bg.effective && bg.effective[key]) || bg.default_url || '';
    var src = (key && bg.sources && bg.sources[key]) || '';
    return { url: url, source: src };
  };
  PET.bgUrl = function (page) { return PET.bg(page).url; };

  function apply() {
    document.querySelectorAll('[data-petname]').forEach(function (el) {
      el.textContent = PET.name;
    });
    document.querySelectorAll('[data-petname-short]').forEach(function (el) {
      el.textContent = (PET.name || '小桌').slice(-1);
    });
    document.querySelectorAll('[data-petavatar]').forEach(function (el) {
      var src = PET.avatarUrl(el.getAttribute('data-petavatar-expr') || '');
      if (el.tagName === 'IMG') { if (el.src !== src) el.src = src; }
      else el.style.backgroundImage = 'url("' + src + '")';
    });
    document.querySelectorAll('[data-useravatar]').forEach(function (el) {
      var src = PET.userAvatarUrl();
      if (el.tagName === 'IMG') { if (el.src !== src) el.src = src; }
      else el.style.backgroundImage = 'url("' + src + '")';
    });
    document.querySelectorAll('[data-petsuffix]').forEach(function (el) {
      el.textContent = PET.name + el.dataset.petsuffix;
    });
    document.querySelectorAll('[data-petseal]').forEach(function (el) {
      el.innerHTML = PET.name + '<br>手记';
    });
    document.querySelectorAll('.article .sig').forEach(function (el) {
      el.textContent = PET.name + ' · 写于这一天的末尾';
    });
    if (/^小桌/.test(document.title)) document.title = document.title.replace(/^小桌/, PET.name);
    document.dispatchEvent(new CustomEvent('petid'));
    if (PET._roleChanged) {
      PET._roleChanged = false;
      document.dispatchEvent(new CustomEvent('deskpet:role-changed', { detail: { id: PET.charId } }));
      // K670：换了出场角色，整页数据（聊天/朋友圈/设置/养成…）都属于另一个角色 —— 默认整页重载
      if (!window.DESKPET_NO_ROLE_RELOAD) {
        try { location.reload(); } catch (e) {}
      }
    }
  }

  function fetchJson(u) {
    return fetch(u, { cache: 'no-store' }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
  }

  function readCache() {
    try {
      var raw = JSON.parse(localStorage.getItem(CACHE_KEY) || 'null');
      if (raw && raw.data && raw.data.pet) return raw.data;
    } catch (e) {}
    return null;
  }

  function writeCache(data) {
    try { localStorage.setItem(CACHE_KEY, JSON.stringify({ ts: Date.now(), data: data })); } catch (e) {}
  }

  // 老接口兜底：万一 /api/identity 还没部署（旧内核），照样能用
  function legacyFetch() {
    return Promise.all([fetchJson('/api/settings/profile'), fetchJson('/api/settings'), fetchJson('/api/backgrounds')]).then(function (res) {
      var p = res[0] || {}, v = (res[1] && res[1].values) || {}, b = res[2] || {};
      return {
        user: { nickname: p.nickname || '', avatar: p.avatar || '', display_avatar: p.avatar || USER_DEFAULT, default_avatar: USER_DEFAULT },
        pet: { nickname: p.bot_nickname || '', avatar: p.bot_avatar || '', gender: v['pet.gender'] || 'male', look: String(v['pet.look'] || '1'), face: v['chat.avatar_face'] !== false },
        background: b.effective ? b : {
          gender: v['pet.gender'] === 'female' ? 'female' : 'male',
          default_url: v['pet.gender'] === 'female' ? '/img/empty-chat-f.webp' : '/img/empty-chat.png',
          effective: b.urls || {}, sources: {}
        },
        pet_window: null, rev: ''
      };
    });
  }

  function refresh(force) {
    var now = Date.now();
    if (!force && PET._at && now - PET._at < 350) return Promise.resolve(PET);
    if (PET._loading) return PET._loading;
    PET._loading = fetchJson('/api/identity').then(function (d) {
      if (!d || !d.pet) return legacyFetch();
      return d;
    }).then(function (d) {
      if (!d) return PET;
      PET._at = Date.now();
      applyIdentity(d);
      writeCache(d);
      apply();
      return PET;
    }).catch(function () { return PET; }).then(function (r) { PET._loading = null; return r; });
    return PET._loading;
  }
  PET.refresh = function (force) { return refresh(force !== false); };

  // 首帧：先用缓存（上次的头像/性别/背景），不闪系统默认
  var cached = readCache();
  if (cached) applyIdentity(cached);

  apply();
  PET.ready = refresh(true);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', apply);
  }

  // 别处改了资料/背景 → 同步
  window.addEventListener('message', function (ev) {
    var d = ev && ev.data;
    if (d && d.type === 'deskpet:profile') refresh(true);
  });
  window.addEventListener('storage', function (ev) {
    if (!ev) return;
    // K670：切换出场角色 —— 不先读旧缓存，直接拉新身份；角色 id 变了会派发 deskpet:role-changed
    if (ev.key === ROLE_KEY) { refresh(true); return; }
    if (ev.key !== PING_KEY && ev.key !== CACHE_KEY) return;
    var c = readCache();
    if (c) { applyIdentity(c); apply(); }
    refresh(true);
  });
  window.addEventListener('focus', function () { refresh(false); });
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') refresh(false);
  });

  /* 通知别的窗口/iframe：资料或背景刚改过——写一个 storage 键，同源页面都会收到 storage 事件 */
  PET.notifyChanged = function () {
    try { localStorage.setItem(PING_KEY, String(Date.now()) + ':' + Math.random().toString(36).slice(2, 7)); } catch (e) {}
    try {
      if (window.parent && window.parent !== window) window.parent.postMessage({ type: 'deskpet:profile' }, '*');
    } catch (e) {}
  };
  /* K670：切换了出场角色——别的窗口（迷你窗/桌面挂件/独立页）收到后整个换成新角色的界面 */
  PET.notifyRoleChanged = function (charId) {
    try {
      localStorage.setItem(ROLE_KEY, JSON.stringify({ id: charId || '', at: Date.now(), n: Math.random().toString(36).slice(2, 7) }));
    } catch (e) {}
    PET.notifyChanged();
  };
})();