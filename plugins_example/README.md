# plugins 示例

这个目录是**样例**，不参与运行。想启用就把 `.py` 复制到：

```
%APPDATA%\DeskPet\plugins\
```

然后调一次热更新（不用装包）：

```
POST http://127.0.0.1:8600/api/admin/reload
```

删掉文件再 reload 就恢复原样。

## 写一个插件

三条约定：

1. 文件名任意，扩展名 `.py`，**别以 `_` 开头**；
2. 可以定义 `apply(ctx)`，加载时调用一次（打印日志、读配置；抛错也不影响主程序）；
3. 想挂哪个钩子就定义同名函数。

现在开放的钩子：

| 钩子 | 参数 | 返回 |
|---|---|---|
| `post_reply` | `text, session_id, user` | 新文本（返回空/None 表示不改） |

`strip_period.py` 就是最小例子：把回复末尾的句号去掉。

## 为什么用插件而不是改代码

主程序里 `post_reply` 的调用点是固定的：

```python
for _name, _out in hotload.REGISTRY.call("post_reply", text=reply, ...):
    if _out: reply = _out
```

插件文件一换，调用点不用动——这才是真正的"热更新逻辑"。
而 `importlib.reload` 只换模块属性，`from x import f` 绑定的旧引用不会跟着变。
