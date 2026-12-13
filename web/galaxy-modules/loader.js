/* DeskPet 记忆星图外挂渲染器加载器
 * 协议：deskpet.galaxy-renderer/1
 * 只负责按 manifest 顺序加载 renderer.js，并收集 window.GalaxyModules.register() 的模块。
 * 核心星图在加载完成后读取模块列表；模块不存在时内置四版式照常运行。
 */
(function () {
  'use strict';
  var registry = new Map();
  var loading = null;

  function normalizeEntry(entry) {
    if (!entry) return '';
    if (/^[a-z][a-z0-9+.-]*:/i.test(entry) || entry.charAt(0) === '/') return entry;
    return '/galaxy-modules/' + entry.replace(/^\.?\//, '');
  }

  function loadScript(src) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      s.src = src;
      s.async = false;
      s.onload = function () { resolve(src); };
      s.onerror = function () { reject(new Error('无法加载渲染器：' + src)); };
      document.head.appendChild(s);
    });
  }

  function register(def) {
    if (!def || !def.id) throw new Error('星图模块缺少 id');
    if (typeof def.layout !== 'function') throw new Error('星图模块缺少 layout(api)');
    if (registry.has(def.id)) console.warn('[galaxy-module] 重复 id，已保留先注册的：', def.id);
    else registry.set(def.id, def);
    return def;
  }

  function loadAll() {
    if (loading) return loading;
    loading = (async function () {
      var list = [];
      try {
        var r = await fetch('/galaxy-modules/manifest.json', { cache: 'no-store' });
        if (!r.ok) throw new Error('manifest HTTP ' + r.status);
        var j = await r.json();
        list = Array.isArray(j.modules) ? j.modules : [];
      } catch (e) {
        console.warn('[galaxy-module] manifest 读取失败，使用内置版式：', e);
        return [];
      }

      var out = [];
      for (var k = 0; k < list.length; k++) {
        var m = list[k] || {};
        if (!m.id) continue;
        try {
          if (m.entry) await loadScript(normalizeEntry(m.entry));
        } catch (e) {
          console.warn('[galaxy-module] 跳过模块：', m.id, e);
          continue;
        }
        var def = registry.get(m.id);
        if (!def) {
          console.warn('[galaxy-module] manifest 声明了 ' + m.id + '，但没有 register');
          continue;
        }
        // manifest 只覆盖展示层元信息，不覆盖 renderer 的函数实现
        if (m.label) def.label = m.label;
        if (m.description) def.description = m.description;
        if (m.author) def.author = m.author;
        def.enabled = m.enabled !== false;
        out.push(def);
      }
      return out;
    })();
    return loading;
  }

  window.GalaxyModules = {
    schema: 'deskpet.galaxy-module-loader/1',
    register: register,
    loadAll: loadAll,
    get: function (id) { return registry.get(id) || null; },
    all: function () { return Array.from(registry.values()); }
  };
})();
