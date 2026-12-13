"""中文分词：jieba 预分词，写入 FTS5 search_text。

对应文档 5.5：写入前用 jieba 分词生成 search_text，解决中文 1~2 字短查询失效。
无 jieba 时降级为逐字切分，保证服务仍可启动。
"""
from __future__ import annotations

try:
    import jieba

    # 2026-12-05：打包环境里可能混进精简版 jieba（没有 setLogLevel），
    # 这一句以前直接写在模块级，一崩整个服务就起不来。有 cut 就当可用。
    try:
        jieba.setLogLevel(60)  # 关闭 jieba 初始化日志
    except Exception:  # noqa: BLE001 - 没有就算了，不影响分词
        pass
    _HAS_JIEBA = hasattr(jieba, "cut")
except ImportError:  # pragma: no cover
    _HAS_JIEBA = False


def tokenize(text: str) -> str:
    """返回以空格连接的分词结果，供 FTS5 unicode61 使用。

    jieba 分词之外再并入逐字，保证 1~2 字短查询也能命中（对应文档 F-RET-01 兜底）。
    """
    if not text:
        return ""
    tokens: list[str] = []
    if _HAS_JIEBA:
        tokens = [w.strip() for w in jieba.cut(text) if w.strip()]
    # 并入单字兜底，解决「养」这类被切进「我养」后无法单独命中的问题
    tokens.extend(list(text))
    return " ".join(tokens)
