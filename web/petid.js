/* 桌宠的"改名/头像"统一入口：页面里只写占位，名字由这里填。
   用法：
     <span data-petname>小桌</span>          → 用户给桌宠起的名字（默认"小桌"）
     <span data-petname-short>桌</span>      → 名字最后一个字，给圆形头像用
     <img data-petavatar>                    → 桌宠头像（有自定义就用自己的，没有按性别取默认）
   动态生成的卡片：读 window.PET.name / window.PET.avatarUrl() / window.PET.ready
*/
(function () {
  var PET = {
    name: '小桌', gender: 'male', look: '1', avatar: '', face: true, ready: null
  };
  window.PET = PET;

  /* 头像必须和主页同一套：先看自定义，再按性别 + 长相取基础图。
     长相 2/3 的文件名带 -2 / -3（与 app.js 的 botPathFor 完全一致），
     不读 pet.look 就会出现“主页是形象二、朋友圈还是默认形象”的两张脸。 */
  PET.avatarUrl = function (expr) {
    if (PET.avatar) return PET.avatar;
    var fem = PET.gender === 'female';
    var stem = fem ? '/icons/avatar-bot-f' : '/icons/avatar-bot';
    if (PET.look && PET.look !== '1') stem += '-' + PET.look;
    if (expr && PET.face !== false && expr !== 'calm') {
      var FACE = { happy: 1, low: 1, tired: 1, think: 1, surprised: 1 };
      if (FACE[expr]) stem += '-' + expr;
    }
    return stem + '.png';
  };

  function apply() {
    document.querySelectorAll('[data-petname]').forEach(function (el) {
      el.textContent = PET.name;
    });
    document.querySelectorAll('[data-petname-short]').forEach(function (el) {
      el.textContent = (PET.name || '小桌').slice(-1);
    });
    document.querySelectorAll('[data-petavatar]').forEach(function (el) {
      if (el.tagName === 'IMG') el.src = PET.avatarUrl();
      else el.style.backgroundImage = 'url("' + PET.avatarUrl() + '")';
    });
    document.querySelectorAll('[data-petsuffix]').forEach(function (el) {
      el.textContent = PET.name + el.dataset.petsuffix;
    });
    document.querySelectorAll('[data-petseal]').forEach(function (el) {
      el.innerHTML = PET.name + '<br>手记';
    });
    /* 日记里的署名是渲染时拼出来的，这里补一次（只动日记页的签名） */
    document.querySelectorAll('.article .sig').forEach(function (el) {
      el.textContent = PET.name + ' · 写于这一天的末尾';
    });
    if (/^小桌/.test(document.title)) document.title = document.title.replace(/^小桌/, PET.name);
    document.dispatchEvent(new CustomEvent('petid'));
  }

  function fetchJson(u) {
    return fetch(u).then(function (r) { return r.json(); }).catch(function () { return {}; });
  }

  PET.ready = Promise.all([
    fetchJson('/api/settings/profile'),
    fetchJson('/api/settings')
  ]).then(function (res) {
    var p = res[0] || {}, s = res[1] || {};
    var v = s.values || {};
    if (p.bot_nickname) PET.name = String(p.bot_nickname).slice(0, 12);
    if (p.bot_avatar) PET.avatar = p.bot_avatar;
    PET.gender = v['pet.gender'] || 'male';
    PET.look = String(v['pet.look'] || '1');
    PET.face = v['chat.avatar_face'] !== false;
    apply();
    return PET;
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', apply);
  } else {
    apply();
  }
})();
