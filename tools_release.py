"""发布流程：备份 → 打包 → 安装包 → 热更新前端。

规矩（2026-11-19 用户定）：**每次更新前必须先备份**，保证随时能回去。
所以这个脚本第一件事就是备份，不做完不往下走。

用法：
    python tools_release.py            # 备份 + 完整打包 + 装安装包
    python tools_release.py hot        # 只热更新前端（不重装）
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP = Path(os.environ.get("APPDATA") or Path.home()) / "DeskPet"
ISCC = Path(r"C:/Program Files (x86)/Inno Setup 6/ISCC.exe")


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 900) -> bool:
    print("→", " ".join(str(c) for c in cmd))
    try:
        r = subprocess.run(cmd, cwd=str(cwd or ROOT), timeout=timeout)
        return r.returncode == 0
    except Exception as e:
        print("  失败：", e)
        return False


def backup(note: str) -> bool:
    return run([sys.executable, "tools_backup.py", "backup", note])


def hot_web() -> bool:
    """只把前端复制到外部目录，用户刷新页面即生效——不用重装、不用重启。

    注意：桌宠前端**优先读** %APPDATA%/DeskPet/web（热更新目录），
    这个目录不同步的话，装完新包页面还是旧前端——2026-11-19 踩过一次。
    所以 full() 发布时必须也调这个。
    """
    src = ROOT / "web"
    dst = APP / "web"
    if not src.exists():
        print("没有 web 目录")
        return False
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, dirs_exist_ok=True)
    # K326：写热更新来源标记（版本 + 时间），启动时 app/web_bundle.py 据此判断
    # 外部 web/ 该不该盖过安装包里的 web.pak，不再靠单个文件 mtime 猜。
    try:
        m = re.search(r'VERSION\s*=\s*"([^"]+)"', (ROOT / "app" / "version.py").read_text(encoding="utf-8"))
        ver = m.group(1) if m else ""
        marker = {"version": ver, "at": int(time.time())}
        (dst / ".hot_update.json").write_text(json.dumps(marker, ensure_ascii=False), encoding="utf-8")
        print(f"✅ 热更新标记：{marker}")
    except Exception as exc:
        print(f"⚠ 写热更新标记失败（新装包仍会走 web.pak）：{exc}")
    n = sum(1 for p in src.rglob("*") if p.is_file())
    print(f"✅ 热更新完成：{n} 个文件 → {dst}")
    print("   刷新浏览器页面即生效（Ctrl+F5）。后端代码改动仍需重装。")
    return True


def full() -> bool:
    """完整发布：备份 → PyInstaller → Inno → 装。"""
    if not backup("发布前自动备份"):
        print("❌ 备份失败，停止发布")
        return False

    # 打包目录按时间戳，避免覆盖删除（沙箱不允许删旧目录）
    import time
    tag = time.strftime("r%m%d%H%M")
    dist = ROOT / f"dist_{tag}"
    build = ROOT / f"build_{tag}"

    # 2026-12-07 补的坑：2.1.5 之前 full() 只做 hot_web，**没有重新生成 web.pak**。
    # 结果安装包里躺的是上一次的加密前端（9:43 那份），后端又优先读 pak，
    # 于是"装完新版还是旧界面"，而且还是 404 找不到新加的 mini.html。
    # 前端真相只有一份：先 pack_web 再从 spec 打进包。
    if not run([sys.executable, "packaging/pack_web.py"]):
        print("❌ web.pak 生成失败")
        return False

    # 2026-12-07 补的坑：docs\小桌使用说明书.html 是 web/manual.html 的一份副本，
    # 之前没人同步它 —— 说明书在网页里改了、进了 web.pak，安装包 docs 里却还是几天前那份。
    # 每次 full 之前先对齐，保证装机版说明书和代码同步。
    manual_src = ROOT / "web" / "manual.html"
    manual_dst = ROOT / "docs" / "小桌使用说明书.html"
    if manual_src.exists():
        manual_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(manual_src, manual_dst)
        print(f"✅ 说明书已同步：{manual_dst.name}（{manual_dst.stat().st_size} B）")

    if not run([sys.executable, "-m", "PyInstaller", "packaging/deskpet.spec",
                "--noconfirm", "--distpath", str(dist), "--workpath", str(build)]):
        print("❌ 打包失败")
        return False

    # 主窗口外壳（P0，2026-11-22）：Electron 运行时 + app 一起进安装包。
    # 放在 dist_<tag>/DeskPet/electron/ 下，iss 的 [Files] 会连带收进去。
    staged = dist / "DeskPet" / "electron"
    src_electron = ROOT / "electron"
    if (src_electron / "runtime" / "electron.exe").exists():
        if staged.exists():
            shutil.rmtree(staged, ignore_errors=True)
        shutil.copytree(src_electron / "runtime", staged)
        shutil.copytree(src_electron / "app", staged / "app")
        print(f"✅ Electron 运行时已加入暂存：{staged}")
        # 2.1.24：开发机跑过 Electron 留下的 debug.log 不能进安装包（与 packaging/build.bat 对齐）
        _dbg = staged / "debug.log"
        if _dbg.exists():
            _dbg.unlink()
            print("已清掉 electron/debug.log")
    else:
        print("⚠ 没找到 electron/runtime/electron.exe，安装包里不会有主窗口")

    iss = ROOT / "packaging" / "installer.iss"
    text = iss.read_text(encoding="utf-8")
    import re
    text2 = re.sub(r'Source: "\.\.\\dist[^\\]*\\', f'Source: "..\\\\{dist.name}\\\\', text)
    iss.write_text(text2, encoding="utf-8")

    if not ISCC.exists():
        print("找不到 Inno Setup，跳过安装包")
        return False
    if not run([str(ISCC), str(iss)]):
        print("❌ 安装包失败")
        return False

    # 2026-12-07：这里原来硬编码 "DeskPet-Setup-2.1.0.exe"，升到 2.1.1 / 2.1.2 之后
    # 每次发布都报一个早就不存在的旧文件名，看日志的人会以为包没生成。改成从 version.py 读。
    import re as _re2
    _m = _re2.search(r'VERSION\s*=\s*"([^"]+)"', (ROOT / "app" / "version.py").read_text(encoding="utf-8"))
    setup = ROOT / "dist" / "installer" / ("DeskPet-Setup-%s.exe" % (_m.group(1) if _m else "unknown"))
    # 前端优先读外部热更新目录，不同步的话装完还是旧页面
    hot_web()
    print(f"✅ 安装包：{setup}")
    _report_installer_size(setup)
    print("   装的话：Stop-Process -Name DeskPet -Force 后静默运行安装包")
    return True


def _report_installer_size(setup) -> None:
    """把安装包体积记一行，并和上一次比（#81）。

    体积是要盯的：素材一多、依赖一升级，包就会悄悄胖一圈，
    等用户抱怨"下载太慢"时已经说不清是哪次胖的。
    """
    try:
        if not setup.exists():
            return
        mb = setup.stat().st_size / 1048576
        log = setup.parent / "size-log.txt"
        prev = None
        if log.exists():
            # 2026-12-02：原来按 split() 取倒数第二段，带「（+x MB）」后缀的行取不到数字，
            # 于是一路 continue 回第一条记录，delta 永远拿 38.8 MB 当基线（显示 +104.5）。
            for ln in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines()):
                m = re.search(r"\.exe\s+([\d.]+)\s*MB", ln)
                if m:
                    prev = float(m.group(1))
                    break
        delta = "" if prev is None else f"（{mb - prev:+.1f} MB）"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"{stamp} {setup.name} {mb:.1f} MB{delta}"
        with open(log, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        print(f"   体积：{mb:.1f} MB{delta}")
    except Exception as exc:  # noqa: BLE001 - 统计失败不能影响发布
        print(f"   （体积统计失败：{exc}）")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "full"
    if cmd == "hot":
        ok = hot_web()
    else:
        ok = full()
    sys.exit(0 if ok else 1)
