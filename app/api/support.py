"""给排障用的支持接口（#88）。"""
from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse

from ..config import DATA_HOME

router = APIRouter(prefix="/api/support", tags=["support"])

_TAIL = 200 * 1024  # 只给最后 200KB，日志整份几 MB，传不动


@router.get("/log", response_class=PlainTextResponse)
def tail_log() -> str:
    """返回最近的日志尾巴，给用户"导出来发给我"用。"""
    path = DATA_HOME / "logs" / "app.log"
    if not path.exists():
        raise HTTPException(404, detail="还没有日志（这次启动没写文件）")
    try:
        size = path.stat().st_size
        keep = min(size, _TAIL)
        with path.open("rb") as f:
            if size > _TAIL:
                f.seek(size - _TAIL)
            tail = f.read(keep)
    except OSError as exc:  # pragma: no cover - 权限之类
        raise HTTPException(500, detail=f"读不到日志：{exc}") from exc
    text = tail.decode("utf-8", errors="replace")
    if size > _TAIL:
        text = "（只显示最后 200KB）\n" + text
    return text
