"""进程为什么走的，统一写在这儿。

为什么单独开一个文件（2026-12-07）：
    这条线原来散在三个地方——`run.py` 的 atexit、`api/admin.py` 的 `os._exit(0)`、
    还有页面关闭后的 idle watchdog。后两处走的是 `os._exit`，**atexit 根本不会执行**，
    于是"正常关窗"和"被任务管理器杀掉"在日志上长得一模一样：
    都是进程没了、什么都没留下。查 Bug 2.1.6（服务无声消失）时，
    这个歧义让人分不清"它被杀了"还是"它只是被我们自己关掉了"。

现在的规矩：
    - 任何**有意**让进程结束的地方，都调 `exit_now(原因)` 而不是裸 `os._exit(0)`；
    - 它先写一行「正常退出（原因）」到 logs/exit.log，再删掉 logs/run.marker，最后退出。
    - `run.py` 启动时若发现 run.marker 还在，就是"上次没打招呼就走了"。

日志格式固定成 `YYYY-MM-DD HH:MM:SS 内容`，和 `run.py` 写的那几行同一个格式、
同一个时区，所以按字符串比时间就够了，不用解析。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from ..config import DATA_HOME


def log_dir() -> Path:
    d = DATA_HOME / "logs"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return d


def marker_path() -> Path:
    return log_dir() / "run.marker"


def exit_log_path() -> Path:
    return log_dir() / "exit.log"


def exit_log(line: str) -> None:
    """一句一行写进 logs/exit.log。写不进去也不能影响退出流程。"""
    try:
        with open(exit_log_path(), "a", encoding="utf-8", buffering=1) as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))
    except Exception:  # noqa: BLE001
        pass


def mark_clean(reason: str) -> None:
    """记一笔"是我让它走的"，并撤掉启动标记。

    顺序要紧：先写日志再删标记。反过来的话，中间断电就变成
    "标记没了、也没有正常退出记录"，会被误判成干净退出。
    """
    exit_log("正常退出（%s）" % reason)
    try:
        marker_path().unlink()
    except OSError:
        pass


def flush_pending_annotations(timeout: float = 6.0) -> dict:
    """退出前尽量把还在 20 秒合并窗口里的记忆标注冲掉。

    `exit_now` 走的是 `os._exit`，会跳过 lifespan 清理；用户刚聊完就关窗时，
    最后几条消息原本会随着进程退出直接丢掉，记忆 3.0 等于白标。这里开一个短线程
    限时等待，超时也不阻塞退出（宁可这次没标上，也不能卡死关窗）。
    """
    try:
        from ..memory import annotator_runner
        pending = int(annotator_runner.pending_count())
        if pending <= 0:
            return {"pending": 0, "flushed": True, "result": {}}
        box: dict = {}

        def _run() -> None:
            try:
                box["result"] = annotator_runner.flush_all()
            except Exception as exc:  # noqa: BLE001
                box["error"] = f"{type(exc).__name__}: {exc}"

        th = threading.Thread(target=_run, daemon=True, name="deskpet-annotation-flush")
        th.start()
        th.join(max(0.0, float(timeout)))
        return {
            "pending": pending,
            "flushed": not th.is_alive(),
            "result": box.get("result", {}),
            "error": box.get("error", ""),
        }
    except Exception as exc:  # noqa: BLE001
        return {"pending": 0, "flushed": False, "result": {}, "error": f"{type(exc).__name__}: {exc}"}


def exit_now(reason: str, code: int = 0) -> None:
    """留痕之后立刻结束进程。给 admin / quit 这类硬退路径用。"""
    flush_pending_annotations()
    mark_clean(reason)
    os._exit(code)


def last_exit_was_clean(marker_text: str) -> bool:
    """上次是不是"打招呼"走的。

    marker_text 形如 `2026-12-07 09:46:13 pid=16268`。
    只看这个时间点之后写的那些行——更早的「正常退出」是上一轮的事，不能拿来顶账。
    """
    ts = " ".join(marker_text.replace("pid=", "").split()[:2])
    if len(ts) != 19:
        return False
    try:
        with open(exit_log_path(), encoding="utf-8") as f:
            for line in f:
                if len(line) < 20 or line[:19] < ts:
                    continue
                if "正常退出" in line or "[electron] 主动关闭" in line:
                    return True
    except Exception:  # noqa: BLE001
        pass
    return False
