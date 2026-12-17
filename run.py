"""本地启动入口。

开发态：`python run.py`，控制台看日志（设 DESKPET_OPEN_BROWSER=1 才开浏览器）。
打包态：双击 DeskPet.exe，无控制台，日志写 %APPDATA%\\DeskPet\\logs\\app.log，
       起服务→探活→不再自启浏览器（已有 Electron 客户端）；端口被占自动顺延。

对应底层原则 14：用户不该看到命令行，也不该自己去点链接。
"""
from __future__ import annotations

import sys

# 2026-12-05：打包成 windowed（console=False）后 sys.stdout/stderr 是 None，
# 只要启动早期有任何一句 print，就会 AttributeError；PyInstaller 再把异常弹成
# 一个"看不到"的窗口，进程就卡在那儿——表现是「双击了，没反应，也没日志」。
# 所以在其余 import 之前先兜底接一个文件，保证后面怎么 print 都不炸。
if sys.stdout is None or sys.stderr is None:  # noqa: SIM102 - 明确两路都补
    try:
        import os as _os0

        _boot_dir = _os0.path.join(
            _os0.environ.get("APPDATA") or _os0.path.expanduser("~"), "DeskPet", "logs"
        )
        _os0.makedirs(_boot_dir, exist_ok=True)
        _boot_out = open(  # noqa: SIM115 - 常驻到进程结束
            _os0.path.join(_boot_dir, "boot.log"), "a", encoding="utf-8", buffering=1
        )
        if sys.stdout is None:
            sys.stdout = _boot_out
        if sys.stderr is None:
            sys.stderr = _boot_out
    except Exception:
        pass

import atexit
import os
import signal
import socket
import threading
import time
import webbrowser

import uvicorn

_BOOT_TS = time.time()          # 进程落地时刻，退出时用来算"活了多少秒"
_SERVER_ERROR: dict = {}        # 服务线程崩了就记在这里（见 _run_server）
_FAULT_FH = None                # faulthandler 的文件句柄，必须保活

from app.config import DATA_HOME, config
from app.core import lifecycle
from app.main import app as fastapi_app


def _should_open_browser() -> bool:
    """默认不自启浏览器（2026-11-25）。

    现在有 Electron 客户端了，用户双击的 DeskPet.exe 是后端；后端起来再用系统
    默认浏览器（夸克）弹一个聊天页，既多余又带着 PWA 的「装到桌面」提示，很困扰。
    只有开发态显式设 DESKPET_OPEN_BROWSER=1 才开；DESKPET_NO_BROWSER=1 仍然压住。
    """
    if os.environ.get("DESKPET_NO_BROWSER") == "1":
        return False
    return os.environ.get("DESKPET_OPEN_BROWSER") == "1"


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


# 打包态实际在用的日志写入器（health 要读它的真实上限，而不是设置里的期望值）
_LOG_OUT = None


class _RotatingOut:
    """把 stdout/stderr 接到一个会自己轮转的文件上（2026-11-22，#77）。

    原来的做法只在**启动时**看一眼大小、超过 5MB 就把旧的重命名成 `app.log.1`——
    程序连续跑几天就再也不轮转，`app.log` 能长到几百 MB；而且只留 1 份。
    现在：每写一次就记一下长度，超限当场轮转，旧文件按 `.1/.2/…` 顺延，只留 N 份。
    """

    def __init__(self, path, max_bytes: int = 10 * 1024 * 1024, keep: int = 5):
        import threading

        self.path = path
        self.max_bytes = max(1024, int(max_bytes))
        self.keep = max(1, min(20, int(keep)))
        self._lock = threading.Lock()
        self._f = None
        self._size = 0
        self._tick = 0
        self._open()

    def _sync_state(self) -> None:
        try:
            from app.core import logstate

            logstate.set_limits(self.max_bytes, self.keep, str(self.path))
        except Exception:  # noqa: BLE001 - 只影响健康检查的显示
            pass

    def _open(self) -> None:
        self._f = open(self.path, "a", encoding="utf-8", buffering=1)
        try:
            self._size = self.path.stat().st_size
        except OSError:
            self._size = 0
        self._sync_state()

    def _rotate(self) -> None:
        try:
            self._f.close()
        except Exception:  # noqa: BLE001
            pass
        # .N 丢，.N-1 → .N …… .1 → .2，当前 → .1
        for i in range(self.keep, 0, -1):
            src = self.path.with_name(self.path.name + f".{i}")
            dst = self.path.with_name(self.path.name + f".{i + 1}")
            if i == self.keep:
                if src.exists():
                    try:
                        src.unlink()
                    except OSError:
                        pass
                continue
            if src.exists():
                try:
                    if dst.exists():
                        dst.unlink()
                    src.rename(dst)
                except OSError:
                    pass
        try:
            target = self.path.with_name(self.path.name + ".1")
            if target.exists():
                target.unlink()
            self.path.rename(target)
        except OSError:
            pass
        self._open()

    def write(self, s):  # noqa: D401 - file-like
        if not s:
            return 0
        with self._lock:
            self._tick += 1
            # 每 64 次写重读一次策略：设置里改了上限/份数，不用重启就生效
            if self._tick % 64 == 0:
                try:
                    mb, keep = _log_policy()
                    self.max_bytes = max(1024, mb * 1024 * 1024)
                    self.keep = max(1, min(20, keep))
                    self._sync_state()
                except Exception:  # noqa: BLE001
                    pass
            try:
                self._f.write(s)
                self._size += len(s)
            except Exception:  # noqa: BLE001 - 打日志失败不能拖垮程序
                return len(s)
            if self._size >= self.max_bytes:
                self._rotate()
        return len(s)

    def flush(self):
        with self._lock:
            try:
                self._f.flush()
            except Exception:  # noqa: BLE001
                pass

    def isatty(self) -> bool:
        return False

    def close(self):
        with self._lock:
            try:
                self._f.close()
            except Exception:  # noqa: BLE001
                pass


def _log_policy() -> tuple[int, int]:
    """日志上限（MB）与保留份数。默认 10MB / 5 份，设置里可改。"""
    mb, keep = 10, 5
    try:
        from app import settings_store  # 延迟 import：打包态启动早期也能用

        s = settings_store.load() or {}
        raw_mb = s.get("log.max_mb")
        raw_keep = s.get("log.keep")
        if raw_mb not in (None, ""):
            mb = max(1, min(200, int(raw_mb)))
        if raw_keep not in (None, ""):
            keep = max(1, min(20, int(raw_keep)))
    except Exception:  # noqa: BLE001 - 读不到就用默认，绝不因为设置坏了不写日志
        pass
    return mb, keep


def _setup_log() -> None:
    """打包态没有控制台，把 stdout/stderr 落到文件，出错才查得到。"""
    if not _is_frozen():
        return
    log_dir = DATA_HOME / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "app.log"
    mb, keep = _log_policy()
    out = _RotatingOut(log_file, max_bytes=mb * 1024 * 1024, keep=keep)
    global _LOG_OUT
    _LOG_OUT = out
    sys.stdout = out
    sys.stderr = out


def _pick_port(host: str, start: int, tries: int = 20) -> int | None:
    """端口被占就顺延，最多试 tries 个；全占满返回 None（由调用方明确报错）。

    注意：必须用与 uvicorn 相同的 host 去试绑，且不能开 SO_REUSEADDR——
    Windows 上 0.0.0.0:8600 被占时，绑 127.0.0.1:8600 会「假成功」，导致后面照样冲突。
    """
    for offset in range(tries):
        port = start + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    return None


def _port_busy(start: int, tries: int = 20) -> None:
    """20 个端口全占满时，给人看得懂的一句话（2026-11-22，#74）。

    以前这里会"照样往下跑"，uvicorn 在线程里抛 OSError 静默死掉，
    用户只看到窗口一闪——日志里才有 traceback。现在直接说清楚。
    """
    msg = ("小桌起不来了：%d–%d 这 %d 个端口全被别的程序占着。\n\n"
           "常见原因：另一个小桌还在跑，或者别的程序占了 %d。\n"
           "怎么办：把小桌彻底退出（任务管理器里结束 DeskPet），或重启电脑后再打开。\n\n"
           "日志：%s" % (start, start + tries - 1, tries, start,
                         str(DATA_HOME / "logs" / "app.log")))
    print("[deskpet] " + msg.replace("\n", " "), flush=True)
    try:
        (DATA_HOME / "logs").mkdir(parents=True, exist_ok=True)
        (DATA_HOME / "logs" / "port-busy.txt").write_text(msg, encoding="utf-8")
    except OSError:
        pass
    if os.environ.get("DESKPET_NO_MSGBOX") != "1":
        try:  # 打包成 GUI 后没有控制台，弹一个框才看得见
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, msg, "小桌 · 端口被占用", 0x10)
        except Exception:
            pass
    raise SystemExit(1)


# 单实例锁（#94，2026-11-22 改成"每用户一把锁" #79）：
# 原来固定占 127.0.0.1:8619 当锁。Windows 上同一个程序可能被多个用户账号同时用
# （家用电脑切账号、远程桌面），8619 是**全机器共享**的，第二个用户一启动就以为
# "已经有一个在跑了"，其实跑的是别人的。现在：
#   ① 锁端口从 8620 起，按用户数据目录算一个偏移，先试自己那把；
#   ② 端口被占不是直接判定"已有实例"，而是先握手问一句"你是哪个用户的"——
#      同一用户才算真的第二个实例，不同用户就让开、继续找下一个端口。
_GUARD_PORT = 8620
_GUARD_SPAN = 20
_GUARD_SOCKET = None
_PORT_FILE = DATA_HOME / ".port"
_TAG_OVERRIDE = None  # 测试用：强制指定"我是哪个用户"


def _user_tag() -> str:
    """这个用户的标识：拿数据目录算，换账号/换位置就是另一把锁。"""
    if _TAG_OVERRIDE:
        return str(_TAG_OVERRIDE)
    import zlib

    return format(zlib.crc32(str(DATA_HOME).encode("utf-8")) & 0xFFFFFFFF, "08x")


def _guard_candidates() -> list[int]:
    """自己的锁端口排前面，其余从 8620 顺延——别的用户的锁不该挡住我。"""
    tag = _user_tag()
    off = int(tag[-2:], 16) % _GUARD_SPAN
    return [_GUARD_PORT + ((off + i) % _GUARD_SPAN) for i in range(_GUARD_SPAN)]


def _guard_greeting(port: int, timeout: float = 0.6) -> str:
    """问一下占着这个端口的是谁。拿不到/不是小桌就返回空串。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.settimeout(timeout)
            data = s.recv(128)
        return data.decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _start_guard_server(sock: socket.socket, tag: str) -> None:
    """占着锁端口，同时回答"我是哪个用户的"——只回一句就断开。"""

    def loop():
        while True:
            try:
                c, _ = sock.accept()
            except OSError:
                return
            try:
                c.sendall(f"deskpet:{tag}\n".encode())
            except OSError:
                pass
            finally:
                try:
                    c.close()
                except OSError:
                    pass

    threading.Thread(target=loop, name="guard", daemon=True).start()


def _acquire_single_instance() -> bool:
    """抢到锁返回 True；**同一个用户**已有实例在跑才返回 False。"""
    global _GUARD_SOCKET
    tag = _user_tag()
    for port in _guard_candidates():
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            sock.listen(8)
        except OSError:
            sock.close()
            who = _guard_greeting(port)
            if who == f"deskpet:{tag}":
                return False  # 自己的另一个实例，真的不该再起
            continue  # 别人的锁（或别的程序），让开换下一个
        _GUARD_SOCKET = sock  # 故意不关：进程退出时由内核回收
        _start_guard_server(sock, tag)
        return True
    return False


def _running_port() -> int | None:
    """读上次写下的端口，顺便探一下它还活着。"""
    try:
        port = int(_PORT_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
            return port if r.status == 200 else None
    except Exception:
        return None


def _cleanup_temp() -> int:
    """退出时清掉自己留下的临时文件（#80）。

    会扫三类地方：数据目录下的 `*.tmp`（快照/导出写一半留下的）、
    `backup/` 下同样的残留、以及上一次"端口全占"写下的 `logs/port-busy.txt`——
    那是一次性提示，问题解决后留着会让人以为现在还起不来。

    只删 `.tmp` 和那一个标记文件，别的一律不碰（尤其不碰 `-wal`/`-shm`）。
    """
    from app.config import DATA_HOME

    removed = 0
    try:
        for pat in ("**/*.tmp", "*.tmp"):
            for f in DATA_HOME.glob(pat):
                if f.is_file():
                    try:
                        f.unlink()
                        removed += 1
                    except OSError:
                        pass
        bk = DATA_HOME.parent / "backup"
        if bk.exists():
            for f in bk.glob("**/*.tmp"):
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    pass
        mark = DATA_HOME / "logs" / "port-busy.txt"
        if mark.exists():
            try:
                mark.unlink()
                removed += 1
            except OSError:
                pass
    except Exception:  # noqa: BLE001 - 清理失败不影响退出
        pass
    return removed


def _checkpoint_on_exit() -> None:
    """#100 关机/关窗前把 WAL 落进主库。

    SQLite 在正常关闭连接时会自己 checkpoint，但进程被任务管理器杀掉、
    或者系统关机时不一定给这个机会。这里注册一个"体面的收尾"：
    能跑就跑，跑不了就算了——不能因为收尾把退出流程搞卡住。
    """
    try:
        import sqlite3

        from app.config import config as cfg

        conn = sqlite3.connect(str(cfg.db_path), timeout=2)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - 收尾失败不影响退出
        pass


# ---------- 退出留痕（2026-12-07，冲着 Bug 史 2.1.6「服务无声消失」来的） ----------
# 原来的收尾只有 atexit 落 WAL，主线程是 `while server.is_alive(): sleep(1)`：
# uvicorn 线程一死，循环自然结束，进程以 0 退出，app.log 里一个字都没有。
# 用户第二天发现双击没反应时，我们手里什么证据都没有。
# 现在补四路：
#   1. 服务线程为什么结束 —— 异常文本 + 完整栈
#   2. 进程是被信号叫走的 —— SIGTERM / SIGINT / SIGBREAK
#   3. 硬崩（段错误这类）—— faulthandler 写 fault.log
#   4. 上次是不是没打招呼就走了 —— run.marker 残留检测

def _log_dir():
    return lifecycle.log_dir()


def _exit_log(line: str) -> None:
    lifecycle.exit_log(line)


def _install_exit_notes() -> None:
    global _FAULT_FH
    _marker = lifecycle.marker_path()

    # 1) 硬崩留栈
    try:
        import faulthandler

        _FAULT_FH = open(_log_dir() / "fault.log", "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_FAULT_FH, all_threads=True)
    except Exception:  # noqa: BLE001
        pass

    # 2) 上次有没有走到收尾：marker 在 = 上次没删掉 = 没正常退出
    #    但"正常关窗"走的也是 os._exit(0)（见 api/admin.py），所以不能只看标记，
    #    还要看这个标记之后有没有「正常退出」那一行，否则每次关窗都会被误报。
    try:
        if _marker.exists():
            old = _marker.read_text(encoding="utf-8").strip()
            if lifecycle.last_exit_was_clean(old):
                _exit_log("上次（%s）是打完招呼走的" % old)
            else:
                _exit_log("上次（%s）没留下退出记录——被外部结束，或者自己没了" % old)
    except Exception:  # noqa: BLE001
        pass
    try:
        _marker.write_text("%s pid=%s" % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid()),
                           encoding="utf-8")
    except OSError:
        pass

    # 3) 被信号叫走
    def _by_signal(signum, _frame):
        try:
            _exit_log("收到信号 %s，进程准备退出（不是自己结束的）" % signum)
        except Exception:  # noqa: BLE001
            pass
        raise SystemExit(0)

    for nm in ("SIGTERM", "SIGINT", "SIGBREAK", "SIGHUP"):
        sig = getattr(signal, nm, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _by_signal)
        except (OSError, RuntimeError, ValueError):
            pass

    # 4) 正常退出
    def _mark_clean() -> None:
        lifecycle.mark_clean("进程走到末尾，活了 %d 秒" % int(time.time() - _BOOT_TS))

    atexit.register(_mark_clean)


def _run_server(**kw) -> None:
    """uvicorn.run 的包皮：它要是抛了，得有人记下来。

    直接 `target=uvicorn.run` 的话，线程里的异常只会打到 stderr；
    打包态 stderr 接的是 boot.log，而用户和我们看的是 app.log，
    真正的原因就这么被埋掉了。
    """
    import traceback as _tb

    try:
        uvicorn.run(**kw)
    except BaseException as exc:  # noqa: BLE001 - 记下来再往外抛
        _SERVER_ERROR["exc"] = "%s: %s" % (type(exc).__name__, exc)
        _SERVER_ERROR["tb"] = _tb.format_exc()
        try:
            with open(_log_dir() / "exit.log", "a", encoding="utf-8", buffering=1) as f:
                f.write("%s 服务线程崩了：%s\n%s\n"
                        % (time.strftime("%Y-%m-%d %H:%M:%S"), _SERVER_ERROR["exc"],
                           _SERVER_ERROR["tb"]))
        except Exception:  # noqa: BLE001
            pass


def _wait_ready(url: str, timeout: float = 30.0) -> bool:
    import urllib.request

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.3)
    return False


def main() -> None:
    t_boot = time.time()  # #83 冷启动计时：从这一行到 /api/health 能回 200
    _setup_log()
    _install_exit_notes()

    # #94 单实例：第二次双击不该再起一个服务、不该再占一个端口
    if not _acquire_single_instance():
        alive = _running_port()
        print(f"[deskpet] 已经有一个在跑了（{alive or '端口未知'}），不再启动第二个", flush=True)
        if alive and _should_open_browser():
            webbrowser.open(f"http://127.0.0.1:{alive}/")
        return

    port = _pick_port(config.server_host, config.server_port)
    if port is None:
        _port_busy(config.server_port)
    try:
        _PORT_FILE.write_text(str(port), encoding="utf-8")
    except OSError:
        pass
    url = f"http://127.0.0.1:{port}/"

    print(f"[deskpet] 启动 {url}  data={DATA_HOME}", flush=True)

    server = threading.Thread(
        target=_run_server,
        kwargs={
            # 传对象而非 "app.main:app" 字符串：打包后字符串导入会失败
            "app": fastapi_app,
            "host": config.server_host,
            "port": port,
            "log_level": "info",
            # 2026-12-16：打包环境没有 httptools，uvicorn 默认 auto 会先试它、失败后回退 h11，
            # 每条新连接都往 app.log 打一行 AttributeError（0.4 日志噪音）。这里直接点名 h11。
            "http": "h11",
            # 访问日志不落盘：它会把 app.log 刷满（一秒十几行），
            # 而真正要查的是 [swallowed] 那几行 —— 见 app/core/safe.py
            "access_log": False,
        },
        daemon=True,
    )
    server.start()
    atexit.register(_checkpoint_on_exit)
    atexit.register(_cleanup_temp)

    ready = _wait_ready(f"http://127.0.0.1:{port}/api/health", timeout=30)
    if ready:
        # #83 记一笔冷启动耗时：健康检查能回 200 就算"起来了"
        try:
            import datetime as _dt

            from app import version as _ver
            from app.core import startup as _startup

            ms = int((time.time() - t_boot) * 1000)
            at = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _startup.record(ms, port=port, at=at)
            log_dir = DATA_HOME / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            with open(log_dir / "startup.log", "a", encoding="utf-8") as f:
                f.write(f"{at} {_ver.BUILD} {port} {ms}ms\n")
            print(f"[deskpet] 冷启动 {ms}ms", flush=True)
        except Exception as exc:  # noqa: BLE001 - 计时失败不该拦启动
            print(f"[deskpet] 冷启动计时失败：{exc}", flush=True)
        if _should_open_browser():
            print(f"[deskpet] 就绪，打开浏览器 {url}", flush=True)
            webbrowser.open(url)
        # #84 内存采样：每 5 分钟一行 mem.log。72 小时的"有没有慢慢涨"靠它，
        # 不靠单点数字，也不引第三方库。
        try:
            from app.core import memwatch as _mem

            _mem_path = DATA_HOME / "logs" / "mem.log"
            _mem.record(_mem_path)
            _mem.start(_mem_path, interval_s=300)
        except Exception as exc:  # noqa: BLE001
            print(f"[deskpet] 内存采样没起来：{exc}", flush=True)
    else:
        print("[deskpet] 30 秒内未就绪，请查看日志或手动访问上面的地址", flush=True)

    # 2026-12-07：走到这里说明服务线程没了。原代码什么都不说就退，
    # 现在必须留下"是谁让它停的"。这条日志就是下次查 2.1.6 的证据。
    stopped_by = "服务线程自己结束了（没收到退出指令）"
    try:
        while server.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        stopped_by = "收到键盘中断"
        print("[deskpet] 收到退出信号，停止服务", flush=True)
    if "exc" in _SERVER_ERROR:
        detail = "服务线程异常退出：%s" % _SERVER_ERROR["exc"]
    else:
        detail = stopped_by
    print("[deskpet] " + detail, flush=True)
    _exit_log(detail)


if __name__ == "__main__":
    main()
