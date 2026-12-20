"""把 docs/AI工作台接入指南.md 生成同风格的离线 HTML（标准库实现，无第三方依赖）。

用法：
  python scripts/build_guide_html.py
产物：
  docs/AI工作台接入指南.html
"""
from __future__ import annotations

import html
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "docs" / "AI工作台接入指南.md"
OUT = ROOT / "docs" / "AI工作台接入指南.html"

STYLE = """
:root{--ink:#22201c;--dim:#6b665e;--line:#e3ddd0;--paper:#fbf8f1;--accent:#3f6f63;--accent2:#8a6a3b;--warn:#a3502f;--card:#fff}
*{box-sizing:border-box}
body{margin:0;background:#efe9dd;color:var(--ink);font:15px/1.78 -apple-system,"PingFang SC","Microsoft YaHei","Source Han Sans SC",sans-serif}
.page{max-width:980px;margin:0 auto;background:var(--paper);padding:60px 68px 76px;box-shadow:0 10px 40px rgba(0,0,0,.08)}
h1{font-size:33px;line-height:1.28;margin:0 0 8px;letter-spacing:.4px}
.sub{color:var(--dim);font-size:14px;margin-bottom:30px}
h2{font-size:22px;margin:46px 0 12px;padding-bottom:8px;border-bottom:2px solid var(--ink)}
h3{font-size:17px;margin:26px 0 8px;color:var(--accent)}
h4{font-size:15px;margin:18px 0 6px;color:var(--accent2)}
p{margin:9px 0}
blockquote{margin:14px 0;padding:10px 16px;background:#f6f1e4;border-left:4px solid var(--accent2);color:#5b5548;border-radius:0 8px 8px 0}
blockquote p{margin:4px 0}
table{width:100%;border-collapse:collapse;margin:12px 0 20px;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden;font-size:13.5px}
th,td{padding:9px 11px;vertical-align:top;border-bottom:1px solid var(--line);text-align:left}
th{background:#f4efe4;font-weight:600}
tr:last-child td{border-bottom:0}
code{background:#f0ebe0;padding:1px 6px;border-radius:5px;font-size:12.5px}
pre{background:#24221e;color:#f5efe2;padding:14px 16px;border-radius:10px;overflow:auto;font-size:12.8px;line-height:1.6}
pre code{background:transparent;padding:0;color:inherit;font-size:12.8px}
ul,ol{padding-left:24px;margin:8px 0}
li{margin:4px 0}
li > ul, li > ol{margin:4px 0}
hr{border:0;border-top:1px solid var(--line);margin:36px 0}
footer{margin-top:52px;padding-top:16px;border-top:1px solid var(--line);color:var(--dim);font-size:13px}
@media print{body{background:#fff}.page{box-shadow:none;padding:0;max-width:none}h2{break-after:avoid}table{break-inside:auto}tr{break-inside:avoid}pre{break-inside:avoid}}
@media (max-width:720px){.page{padding:30px 18px}table{font-size:12.5px}th,td{padding:7px 8px}h1{font-size:27px}}
"""


def inline(text: str) -> str:
    """转义并转换行内 **粗体** 与 `代码`。"""
    out = html.escape(text)
    out = re.sub(r"`([^`]+)`", lambda m: f"<code>{m.group(1)}</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", lambda m: f"<b>{m.group(1)}</b>", out)
    return out


def _is_table_sep(line: str) -> bool:
    return bool(re.match(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$", line))


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def convert(md: str) -> str:
    lines = md.splitlines()
    out: list[str] = []
    i = 0
    n = len(lines)
    para: list[str] = []

    def flush_para() -> None:
        nonlocal para
        if not para:
            return
        chunks: list[str] = []
        for idx, raw in enumerate(para):
            hard_break = raw.endswith("  ")
            t = raw.strip()
            chunks.append(inline(t) + ("<br>" if hard_break and idx < len(para) - 1 else ""))
        separators = [" " for _ in para[:-1]]
        html_parts: list[str] = []
        for k, t in enumerate(para):
            t_strip = t.strip()
            hard = t.endswith("  ")
            html_parts.append(inline(t_strip))
            if k < len(para) - 1:
                html_parts.append("<br>" if hard else " ")
        out.append("<p>" + "".join(html_parts) + "</p>")
        para = []

    while i < n:
        line = lines[i]
        stripped = line.strip()

        # 代码块
        if stripped.startswith("```"):
            flush_para()
            lang = stripped[3:].strip()
            i += 1
            buf: list[str] = []
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            cls = f' class="language-{html.escape(lang)}"' if lang else ""
            out.append(f"<pre><code{cls}>" + html.escape("\n".join(buf)) + "</code></pre>")
            continue

        # 空行
        if not stripped:
            flush_para()
            i += 1
            continue

        # 标题
        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            flush_para()
            level = len(m.group(1))
            out.append(f"<h{level}>{inline(m.group(2).strip())}</h{level}>")
            i += 1
            continue

        # 分隔线
        if re.match(r"^-{3,}$|^\*{3,}$|^_{3,}$", stripped):
            flush_para()
            out.append("<hr>")
            i += 1
            continue

        # 引用块
        if stripped.startswith(">"):
            flush_para()
            q: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q.append(lines[i].strip().lstrip(">").strip())
                i += 1
            body = "".join(inline(x) + ("<br>" if k < len(q) - 1 else "") for k, x in enumerate(q))
            out.append(f"<blockquote><p>{body}</p></blockquote>")
            continue

        # 表格
        if "|" in line and i + 1 < n and _is_table_sep(lines[i + 1]):
            flush_para()
            header = _split_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < n and "|" in lines[i] and lines[i].strip():
                rows.append(_split_row(lines[i]))
                i += 1
            t = ["<table><tr>"]
            t += [f"<th>{inline(c)}</th>" for c in header]
            t.append("</tr>")
            for row in rows:
                t.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>")
            t.append("</table>")
            out.append("".join(t))
            continue

        # 列表（支持缩进嵌套）
        if re.match(r"^\s*([-*+]|\d+\.)\s+", line):
            flush_para()
            stack: list[dict] = []
            while i < n:
                raw = lines[i]
                if not raw.strip():
                    break
                lm = re.match(r"^(\s*)([-*+]|\d+\.)\s+(.*)$", raw)
                if not lm:
                    # 列表项续行
                    if stack and raw.startswith("  "):
                        stack[-1]["text"] += "<br>" + inline(raw.strip())
                        i += 1
                        continue
                    break
                indent = len(lm.group(1).replace("\t", "    "))
                marker = lm.group(2)
                ordered = marker[0].isdigit()
                text = inline(lm.group(3).strip())
                # 缩进变化：关闭更深层
                while len(stack) > 1 and indent < stack[-1]["indent"] and not (indent == stack[-1]["indent"] and ordered == stack[-1]["ordered"]):
                    top = stack.pop()
                    out.append(f"</li></{top['tag']}>")
                if not stack:
                    tag = "ol" if ordered else "ul"
                    stack.append({"indent": indent, "ordered": ordered, "tag": tag, "text": text})
                    out.append(f"<{tag}><li>{text}")
                elif indent > stack[-1]["indent"]:
                    tag = "ol" if ordered else "ul"
                    stack.append({"indent": indent, "ordered": ordered, "tag": tag, "text": text})
                    out.append(f"<{tag}><li>{text}")
                elif indent == stack[-1]["indent"] and ordered != stack[-1]["ordered"]:
                    top = stack.pop()
                    out.append(f"</li></{top['tag']}>")
                    tag = "ol" if ordered else "ul"
                    stack.append({"indent": indent, "ordered": ordered, "tag": tag, "text": text})
                    out.append(f"<{tag}><li>{text}")
                else:
                    out.append(f"</li><li>{text}")
                    stack[-1]["text"] = text
                i += 1
            while stack:
                top = stack.pop()
                out.append(f"</li></{top['tag']}>")
            continue

        # 普通段落行
        para.append(line)
        i += 1

    flush_para()
    return "\n".join(out)


def main() -> int:
    md = SRC.read_text(encoding="utf-8")
    body = convert(md)
    title = "小桌 DeskPet · AI 工作台总管接入指南"
    page = (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{title}</title>\n<style>{STYLE}</style>\n</head>\n<body>\n<div class=\"page\">\n"
        + body
        + "\n<footer>小桌 DeskPet 2.1.32 · AI 工作台总管接入指南 · 2026-12-20<br>"
          "配套文档：docs/AI工作台接入指南.md；说明书：docs/小桌使用说明书.html</footer>\n"
          "</div>\n</body>\n</html>\n"
    )
    OUT.write_text(page, encoding="utf-8")
    print(f"OK {OUT} {OUT.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())