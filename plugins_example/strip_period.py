# -*- coding: utf-8 -*-
"""示例插件：把回复末尾的句号去掉。

放在 `%APPDATA%\\DeskPet\\plugins\\` 里，然后 `POST /api/admin/reload` 就生效；
删掉文件再 reload 就恢复。**不用装包。**

写法约定（只有三条）：
  1. 文件名任意，扩展名 .py，别以 _ 开头；
  2. 可以定义 `apply(ctx)`，加载时调用一次（用来打印日志/读配置，可省略）；
  3. 想挂哪个钩子，就定义同名函数，参数按钩子的约定写。

现在可用的钩子：
  - `post_reply(text, session_id, user)` -> 返回新文本（返回空/None 表示不改）
"""

VERSION = "1.0"


def apply(ctx):
    # 这里可以读 ctx["plugin_dir"]、改自己的配置；抛异常也不会带崩主程序
    pass


def post_reply(text, session_id=None, user=None):
    if not text:
        return text
    t = text.rstrip()
    while t and t[-1] in "。．.":
        t = t[:-1]
    return t or text
