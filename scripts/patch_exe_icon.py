"""把 packaging/deskpet.ico 换进已打包好的 exe 里（不重新跑 PyInstaller）。

PyInstaller 只在打包时嵌图标。机器内存紧张时跑不动打包（隔离子进程会 OOM 死掉），
所以改成直接改 PE 资源：Win32 的 BeginUpdateResource/UpdateResource 就能替换
RT_ICON / RT_GROUP_ICON，不需要 pywin32，全 ctypes。

小尺寸帧要转成 DIB（32 位 BMP + AND 掩码），跟 PyInstaller 的做法一致；
256 那帧直接塞 PNG。Windows 只对 256 认 PNG，小尺寸塞 PNG 在某些场景（资源管理器
列表、任务栏）会画不出来。
"""
from __future__ import annotations

import ctypes
import struct
import sys
from ctypes import wintypes
from pathlib import Path

from PIL import Image

RT_ICON = 3
RT_GROUP_ICON = 14
LANG = 0          # DeskPet.exe 用 0；electron.exe 的资源挂在 1033 下，命令行可改

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.BeginUpdateResourceW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
k32.BeginUpdateResourceW.restype = wintypes.HANDLE
k32.UpdateResourceW.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.LPVOID,
                                wintypes.WORD, wintypes.LPVOID, wintypes.DWORD]
k32.UpdateResourceW.restype = wintypes.BOOL
k32.EndUpdateResourceW.argtypes = [wintypes.HANDLE, wintypes.BOOL]
k32.EndUpdateResourceW.restype = wintypes.BOOL


def parse_ico(path: Path) -> list[tuple[int, bytes]]:
    """读 ICO，返回 [(尺寸, 帧数据)]。帧数据是 PNG 或 DIB，原样搬进 RT_ICON。"""
    raw = path.read_bytes()
    reserved, typ, count = struct.unpack_from("<HHH", raw, 0)
    assert reserved == 0 and typ == 1, "不是 ICO 文件"
    out = []
    for i in range(count):
        w, h, colors, res, planes, bits, size, offset = struct.unpack_from("<BBBBHHII", raw, 6 + 16 * i)
        out.append((w or 256, raw[offset:offset + size]))
    return out


def to_dib(img: Image.Image) -> bytes:
    """RGBA 图 → ICO 用的 DIB：BITMAPINFOHEADER + 自下而上的 BGRA + 1bpp AND 掩码。"""
    img = img.convert("RGBA")
    w, h = img.size
    px = img.load()
    xor = bytearray()
    for y in range(h - 1, -1, -1):          # 自下而上
        for x in range(w):
            r, g, b, a = px[x, y]
            xor += bytes((b, g, r, a))
    and_row = ((w + 31) // 32) * 4
    andmask = b"\x00" * (and_row * h)       # 全 0 = 不透明，透明交给 alpha
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, len(xor), 0, 0, 0, 0)
    return header + bytes(xor) + andmask


def build_frames(ico_path: Path) -> list[tuple[int, bytes]]:
    """统一成 Windows 认的格式：256 走 PNG，其余转 DIB。"""
    frames = []
    for size, blob in parse_ico(ico_path):
        if blob[:8] == b"\x89PNG\r\n\x1a\n":
            if size >= 256:
                frames.append((size, blob))
            else:
                import io
                img = Image.open(io.BytesIO(blob))
                frames.append((size, to_dib(img)))
        else:
            frames.append((size, blob))
    return frames


def group_blob(frames: list[tuple[int, bytes]]) -> bytes:
    head = struct.pack("<HHH", 0, 1, len(frames))
    entries = b""
    for idx, (size, data) in enumerate(frames, start=1):
        entries += struct.pack("<BBBBHHIH", 0 if size >= 256 else size,
                               0 if size >= 256 else size, 0, 0, 1, 32, len(data), idx)
    return head + entries



def _image_end(path: Path) -> int:
    """PE 映像结束位置（最后一个节的 raw 末）。之后的字节是"追加数据"，
    PyInstaller 的 CArchive 就挂在这儿，UpdateResource 不认它、会直接丢掉。"""
    import pefile
    pe = pefile.PE(str(path), fast_load=True)
    return max((s.PointerToRawData + s.SizeOfRawData) for s in pe.sections if s.PointerToRawData)


def patch_keep_overlay(exe: Path, ico: Path, lang: int = LANG) -> list[int]:
    """改图标，同时保住 exe 尾部的追加数据。

    踩过的坑：直接对 PyInstaller 打的 exe 调 UpdateResource，文件从 10.7MB 变成 429KB——
    追加的 CArchive 被连带删了，双击毫无反应、连报错都没有。
    """
    raw = exe.read_bytes()
    cut = _image_end(exe)
    image, overlay = raw[:cut], raw[cut:]
    tmp = exe.with_suffix(exe.suffix + ".tmpicon")
    tmp.write_bytes(image)
    try:
        sizes = patch(tmp, ico, lang)
        tmp.write_bytes(tmp.read_bytes() + overlay)     # 追加数据原样接回去
        exe.write_bytes(tmp.read_bytes())
        return sizes
    finally:
        tmp.unlink(missing_ok=True)


def patch(exe: Path, ico: Path, lang: int = LANG) -> list[int]:
    frames = build_frames(ico)
    hupd = k32.BeginUpdateResourceW(str(exe), False)
    if not hupd:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        for idx, (size, data) in enumerate(frames, start=1):
            ok = k32.UpdateResourceW(hupd, ctypes.c_void_p(RT_ICON), ctypes.c_void_p(idx),
                                     lang, data, len(data))
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())
        blob = group_blob(frames)
        ok = k32.UpdateResourceW(hupd, ctypes.c_void_p(RT_GROUP_ICON), ctypes.c_void_p(1),
                                 lang, blob, len(blob))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
    except Exception:
        k32.EndUpdateResourceW(hupd, True)   # 失败就丢弃
        raise
    if not k32.EndUpdateResourceW(hupd, False):
        raise ctypes.WinError(ctypes.get_last_error())
    return [s for s, _ in frames]


def verify(exe: Path, lang: int | None = None) -> list[int]:
    import io
    import pefile
    pe = pefile.PE(str(exe), fast_load=True)
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
    sizes = []
    for e in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        if e.struct.Id != RT_GROUP_ICON:
            continue
        for grp in e.directory.entries:
            for lg in grp.directory.entries:
                if lang is not None and lg.struct.Id != lang:
                    continue
                data = pe.get_data(lg.data.struct.OffsetToData, lg.data.struct.Size)
                n = struct.unpack_from("<H", data, 4)[0]
                for i in range(n):
                    w = data[6 + 14 * i]
                    sizes.append(w or 256)
    # 抽一帧看是不是圆（四角透明）
    for e in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        if e.struct.Id != RT_ICON:
            continue
        for item in e.directory.entries:
            for lg in item.directory.entries:
                blob = pe.get_data(lg.data.struct.OffsetToData, lg.data.struct.Size)
                if blob[:8] == b"\x89PNG\r\n\x1a\n":
                    im = Image.open(io.BytesIO(blob)).convert("RGBA")
                    print(f"  PNG 帧 {im.size} 四角 alpha=", [im.getpixel(p)[3] for p in
                          [(1, 1), (im.width - 2, 1), (1, im.height - 2), (im.width - 2, im.height - 2)]])
    return sorted(sizes)


if __name__ == "__main__":
    exe = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(r"D:\DeskPet\DeskPet.exe")
    ico = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("packaging/deskpet.ico")
    lang = int(sys.argv[3]) if len(sys.argv) > 3 else LANG
    print(f"{exe.name} (lang={lang}) 写入帧：", patch_keep_overlay(exe, ico, lang))
    print("校验帧：", verify(exe, lang))
