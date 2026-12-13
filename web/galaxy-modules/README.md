# 星图外挂模块

完整规范见 `docs/记忆星图-模块化开发规范.md`。

最小步骤：

1. 新建 `renderer.js`，按 `window.GalaxyModules.register({...})` 注册；
2. 在 `manifest.json` 增加一项；
3. 刷新 `galaxy.html`；
4. 用 `?style=<模块id>` 先预览，再把 `enabled` 改成 `true` 上按钮。

```text
manifest.json     模块清单
loader.js         核心加载器（不要改）
sample-helix.js   默认关闭的双螺旋示例
```

外挂模块只负责 `layout(api)` 和 `draw(api, points)`；数据、相机、悬停、详情、时间轴都由核心处理。
