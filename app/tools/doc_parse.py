# -*- coding: utf-8 -*-
"""文档解析 · 主流格式读成纯文字。

支持：txt / md / docx / pptx / xlsx / epub / pdf（pdf 若有 pypdf 则用，否则如实说不支持）。
只用标准库（zipfile + XML），零新增依赖，避免打包环境缺库。
只取文字——图片、图表里的字、视频一律读不出来，这点在界面上说清楚。
"""
from __future__ import annotations

import html
import io
import re
import zipfile

MAX_CHARS = 12000   # 文档比网页长，但也别把上下文撑爆


def _clean(text: str) -> str:
    # 不对纯文本做 html.unescape：.txt/.md 里的 "A&amp;B" 就是原样字面量。
    # XML 类文档在各自的 _from_* 里各解码一次，避免 pptx/xlsx 被解码两遍。
    t = text
    t = re.sub(r"[ \t\xa0]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n", t)
    return t.strip()


def _from_docx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
    # 逐段取文字，保留段落换行；XML 实体在这里统一解码一次
    parts = []
    for para in re.split(r"</w:p>", xml):
        ts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, re.S)
        if ts:
            parts.append(html.unescape("".join(ts)))
    return "\n".join(parts)


def _from_pptx(data: bytes) -> str:
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = sorted(
            [n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)],
            key=lambda s: int(re.search(r"slide(\d+)", s).group(1)),
        )
        for n in names:
            xml = z.read(n).decode("utf-8", "ignore")
            ts = re.findall(r"<a:t>(.*?)</a:t>", xml, re.S)
            if ts:
                out.append("\n".join(html.unescape(t) for t in ts))
    return "\n\n".join(out)


def _from_xlsx(data: bytes) -> str:
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            sx = z.read("xl/sharedStrings.xml").decode("utf-8", "ignore")
            for si in re.findall(r"<si>(.*?)</si>", sx, re.S):
                shared.append("".join(re.findall(r"<t[^>]*>(.*?)</t>", si, re.S)))
        sheets = sorted([n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)])
        for sn in sheets:
            xml = z.read(sn).decode("utf-8", "ignore")
            rows = []
            for row in re.findall(r"<row[^>]*>(.*?)</row>", xml, re.S):
                cells = []
                for c in re.findall(r"<c\b([^>]*)>(.*?)</c>", row, re.S):
                    attrs, body = c
                    v = re.search(r"<v>(.*?)</v>", body, re.S)
                    val = v.group(1) if v else ""
                    if 't="s"' in attrs and val.isdigit():
                        idx = int(val)
                        val = shared[idx] if idx < len(shared) else ""
                    elif 't="inlineStr"' in attrs:
                        it = re.search(r"<t[^>]*>(.*?)</t>", body, re.S)
                        val = it.group(1) if it else ""
                    cells.append(html.unescape(val))
                if any(x.strip() for x in cells):
                    rows.append("\t".join(cells))
            if rows:
                out.append(f"[{sn}]\n" + "\n".join(rows))
    return "\n\n".join(out)


def _from_epub(data: bytes) -> str:
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if n.lower().endswith((".html", ".xhtml", ".htm"))]
        # 按文件名顺序，epub 的章节顺序其实在 OPF 里，这里取近似（够读内容）
        for n in sorted(names):
            xml = z.read(n).decode("utf-8", "ignore")
            xml = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", xml)
            txt = re.sub(r"<[^>]+>", " ", xml)
            txt = html.unescape(txt)
            if txt.strip():
                out.append(txt)
    return "\n".join(out)


def _from_pdf(data: bytes) -> str | None:
    try:
        import pypdf
        r = pypdf.PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in r.pages)
    except Exception:
        return None


def parse(filename: str, data: bytes, max_chars: int = MAX_CHARS) -> dict:
    """返回 {ok, text, name, kind, error}。只取文字。"""
    name = filename or "文档"
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    try:
        if ext in ("txt", "md", "markdown"):
            text = data.decode("utf-8", "ignore")
            kind = "纯文本/Markdown"
        elif ext == "docx":
            text = _from_docx(data); kind = "Word 文档"
        elif ext == "pptx":
            text = _from_pptx(data); kind = "PPT 演示"
        elif ext == "xlsx":
            text = _from_xlsx(data); kind = "Excel 表格"
        elif ext == "epub":
            text = _from_epub(data); kind = "电子书"
        elif ext == "pdf":
            text = _from_pdf(data); kind = "PDF"
            if text is None:
                return {"ok": False, "name": name, "error": "PDF 解析组件没装，暂时读不了 PDF"}
        else:
            # 兜底：当纯文本试试，但要排除图片/二进制（它们解出来全是乱码）
            text = data.decode("utf-8", "ignore"); kind = ext or "文本"
            readable = sum(1 for ch in text if ch.isprintable() or ch in "\n\r\t")
            if not text.strip() or (text and readable / max(1, len(text)) < 0.9):
                return {"ok": False, "name": name,
                        "error": f"它只能读文字，.{ext} 这种（图片/视频/二进制）读不出来"}
    except zipfile.BadZipFile:
        return {"ok": False, "name": name, "error": "文件好像坏了，打不开"}
    except Exception as e:
        return {"ok": False, "name": name, "error": f"读取失败：{type(e).__name__}"}

    text = _clean(text)
    if not text:
        return {"ok": False, "name": name, "kind": kind,
                "error": "文件里没读出文字（可能是扫描图/纯图片，它读不了图片里的字）"}
    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars] + "\n（文档太长，先读到这儿）"
    return {"ok": True, "name": name, "kind": kind, "text": text, "truncated": truncated}
