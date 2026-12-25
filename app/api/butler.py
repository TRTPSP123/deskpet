"""K683–K684 桌宠生活管家 API：AI 管家开关、媒体、文件、日程、记账、早报晚报、电脑体检、提醒/日历、屏幕/剪贴板。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from ..core import (butler_commands, butler_files, butler_system, daily_paper, daily_planner,
                    money_book, pc_control, reminders, screen_assist)

router = APIRouter(prefix="/api/butler", tags=["butler"])


class AssistantIn(BaseModel):
    enabled: bool


class OpenIn(BaseModel):
    target: str


class MediaSearchIn(BaseModel):
    kind: str = "music"
    query: str
    service: str = ""
    prefer_app: bool = False


class MediaControlIn(BaseModel):
    action: str


class FileSearchIn(BaseModel):
    query: str
    root: str = ""
    exts: list[str] | None = None
    limit: int = 30


class FileOrganizeIn(BaseModel):
    folder: str
    mode: str = "type"
    dry_run: bool = True


class FileCleanupIn(BaseModel):
    folder: str
    dry_run: bool = True
    include_junk: bool = True


class FileTransferIn(BaseModel):
    action: str
    sources: Any
    dest_dir: str


class UndoIn(BaseModel):
    op_id: str


class PlanIn(BaseModel):
    text: str = ""
    items: list[str] | None = None
    day: str = ""


class ActualIn(BaseModel):
    text: str
    day: str = ""


class ItemStatusIn(BaseModel):
    id: int
    status: str


class PlanDoneIn(BaseModel):
    title: str
    day: str = ""


class ExpenseReportIn(BaseModel):
    text: str
    day: str = ""


class PaperGenerateIn(BaseModel):
    kind: str = "morning"
    day: str = ""
    force: bool = False
    use_llm: bool = True


class CommandIn(BaseModel):
    text: str
    session_id: str = ""


class ReminderIn(BaseModel):
    text: str
    session_id: str = ""


class ReminderCancelIn(BaseModel):
    id: int = 0
    keyword: str = ""


class CalendarPathIn(BaseModel):
    path: str


class ClipboardIn(BaseModel):
    text: str


class OcrIn(BaseModel):
    path: str = ""


class InterpretIn(BaseModel):
    text: str = ""
    mode: str = "summary"
    question: str = ""
    use_clipboard: bool = False


@router.get("/status")
def butler_status():
    return {"ok": True, "assistant_enabled": pc_control.assistant_enabled(),
            "media_apps": pc_control.installed_media_apps(),
            "paper_schedule": daily_paper._sched_cfg()}


@router.post("/assistant")
def set_assistant(body: AssistantIn):
    return {"ok": True, "assistant_enabled": pc_control.set_assistant_enabled(bool(body.enabled))}


@router.post("/open")
def open_target(body: OpenIn):
    return pc_control.open_target(body.target)


@router.get("/media/apps")
def media_apps():
    return {"ok": True, "apps": pc_control.installed_media_apps()}


@router.post("/media/search")
def media_search(body: MediaSearchIn):
    return pc_control.search_media(body.kind, body.query, body.service, body.prefer_app)


@router.post("/media/control")
def media_control(body: MediaControlIn):
    return pc_control.playback_control(body.action)


@router.post("/files/search")
def files_search(body: FileSearchIn):
    return butler_files.search_files(body.query, root=body.root, exts=body.exts, limit=body.limit)


@router.post("/files/organize")
def files_organize(body: FileOrganizeIn):
    return butler_files.organize(body.folder, mode=body.mode, dry_run=body.dry_run)


@router.post("/files/cleanup")
def files_cleanup(body: FileCleanupIn):
    return butler_files.cleanup(body.folder, dry_run=body.dry_run, include_junk=body.include_junk)


@router.post("/files/transfer")
def files_transfer(body: FileTransferIn):
    return butler_files.transfer(body.action, body.sources, body.dest_dir)


@router.post("/files/undo")
def files_undo(body: UndoIn):
    return butler_files.undo_operation(body.op_id)


@router.get("/daily/summary")
def daily_summary(day: str = ""):
    return daily_planner.summarize(day)


@router.post("/daily/plan")
def daily_plan(body: PlanIn):
    if body.items:
        added = []
        for t in body.items:
            added.append(daily_planner.add_plan(body.day, t))
        return {"ok": True, "day": daily_planner.valid_day(body.day), "added": added, "count": len(added)}
    return daily_planner.add_plans_from_text(body.text, day=body.day)


@router.post("/daily/actual")
def daily_actual(body: ActualIn):
    return daily_planner.report_actual(body.text, day=body.day)


@router.post("/daily/item-status")
def daily_item_status(body: ItemStatusIn):
    return daily_planner.set_item_status(body.id, body.status)


@router.post("/daily/plan-done")
def daily_plan_done(body: PlanDoneIn):
    return daily_planner.complete_plan_by_title(body.title, day=body.day)


@router.get("/expenses")
def expenses(day: str = "", start: str = "", end: str = "", limit: int = 100):
    return {"ok": True, "entries": money_book.list_entries(day=day, start=start, end=end, limit=limit)}


@router.get("/expenses/summary")
def expenses_summary(day: str = "", start: str = "", end: str = ""):
    return money_book.summary(day=day, start=start, end=end)


@router.post("/expenses/report")
def expenses_report(body: ExpenseReportIn):
    if body.day:
        parsed = money_book.parse_report(body.text)
        if parsed:
            entry = money_book.add_entry(body.day, parsed["amount_cents"], parsed["kind"],
                                         parsed["category"], parsed["note"], parsed["raw_text"])
            return {"ok": bool(entry.get("ok")), "entry": entry, "day_summary": money_book.summary(day=body.day)}
    return money_book.report_from_text(body.text)


@router.delete("/expenses/last")
def expenses_delete_last(day: str = ""):
    return money_book.delete_last(day)


@router.get("/papers")
def papers(day: str = ""):
    return {"ok": True, "day": daily_paper.valid_day(day) if day else "", "papers": daily_paper.list_papers(day)}


@router.post("/papers/generate")
def papers_generate(body: PaperGenerateIn):
    p = daily_paper.generate_paper(body.kind, body.day, force=body.force, use_llm=body.use_llm)
    return p


@router.post("/command")
def command(body: CommandIn):
    r = butler_commands.handle(body.text, session_id=body.session_id)
    if not r:
        return {"ok": False, "matched": False, "reply": ""}
    return {"ok": True, "matched": True, **r}


# ---------- K684 电脑体检与系统管家（只读） ----------
@router.get("/system/health")
def system_health():
    return butler_system.health_report()


@router.get("/system/disks")
def system_disks():
    return {"ok": True, "text": butler_system.disks_text(), "disks": butler_system.disk_infos()}


@router.get("/system/startup")
def system_startup():
    text = butler_system.startup_text()
    return {"ok": True, "text": text, "items": butler_system.startup_items()}


@router.get("/system/processes")
def system_processes(limit: int = 8):
    items = butler_system.top_processes(limit=limit)
    return {"ok": True, "items": items}


@router.get("/system/large-files")
def system_large_files(root: str = "", limit: int = 10, min_size_mb: float = 100.0, max_files: int = 20000):
    return butler_system.large_files(root=root, limit=limit, min_size_mb=min_size_mb, max_files=max_files)


@router.get("/system/duplicates")
def system_duplicates(root: str = "", min_size_mb: float = 1.0, max_files: int = 8000, limit_groups: int = 20):
    return butler_system.duplicate_files(root=root, min_size_mb=min_size_mb, max_files=max_files,
                                        limit_groups=limit_groups)


# ---------- K684 提醒 / 日历 ----------
@router.get("/reminders")
def reminders_list(day: str = "", include_done: bool = False, limit: int = 50):
    return {"ok": True, "items": reminders.list_reminders(day=day, include_done=include_done, limit=limit)}


@router.post("/reminders")
def reminders_add(body: ReminderIn):
    return reminders.add_reminder(body.text, session_id=body.session_id)


@router.post("/reminders/cancel")
def reminders_cancel(body: ReminderCancelIn):
    return reminders.cancel_reminder(reminder_id=body.id, keyword=body.keyword)


@router.delete("/reminders/{reminder_id}")
def reminders_delete(reminder_id: int):
    return reminders.cancel_reminder(reminder_id=reminder_id)


@router.get("/calendar/events")
def calendar_events(day: str = "", limit: int = 100):
    return {"ok": True, "day": day, "events": reminders.list_events(day=day, limit=limit)}


@router.get("/calendar/agenda")
def calendar_agenda(day: str = ""):
    return {"ok": True, **reminders.agenda_for_day(day)}


@router.post("/calendar/import")
def calendar_import(body: CalendarPathIn):
    return reminders.import_ics(body.path)


@router.post("/calendar/export")
def calendar_export(body: CalendarPathIn):
    return reminders.export_ics(body.path)


# ---------- K684 屏幕 / 剪贴板 / 截图 ----------
@router.get("/screen/clipboard")
def screen_clipboard_read():
    return screen_assist.read_clipboard()


@router.post("/screen/clipboard")
def screen_clipboard_write(body: ClipboardIn):
    return screen_assist.write_clipboard(body.text)


@router.post("/screen/screenshot")
def screen_screenshot():
    return screen_assist.screenshot()


@router.post("/screen/ocr")
def screen_ocr(body: OcrIn):
    if body.path:
        return screen_assist.ocr_image(body.path)
    shot = screen_assist.screenshot()
    if not shot.get("ok"):
        return {"ok": False, "error": shot.get("error", "截屏失败"), "screenshot": shot}
    ocr = screen_assist.ocr_image(shot["path"])
    return {"ok": bool(ocr.get("ok")), "screenshot": shot, "ocr": ocr,
            "text": ocr.get("text", ""), "error": ocr.get("error", "")}


@router.post("/screen/interpret")
def screen_interpret(body: InterpretIn):
    text = body.text
    clip = None
    if body.use_clipboard or not (text or "").strip():
        clip = screen_assist.read_clipboard()
        if not clip.get("ok"):
            return {"ok": False, "error": clip.get("error", "剪贴板读取失败"), "clipboard": clip}
        text = clip.get("text", "")
    r = screen_assist.interpret_text(text, mode=body.mode, question=body.question)
    if clip is not None:
        r["clipboard"] = clip
    return r