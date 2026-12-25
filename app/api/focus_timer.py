# -*- coding: utf-8 -*-
"""K657 专注舱 API：番茄钟循环、小纸条、心得、周统计，全部本地 SQLite。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body

from ..tasks import focus_timer as ft

router = APIRouter()


@router.get("/api/focus/timer")
def get_focus_timer() -> dict:
    return ft.overview()


@router.get("/api/focus/timer/snapshot")
def get_focus_timer_snapshot() -> dict:
    return ft.timer_snapshot()


@router.post("/api/focus/timer/start")
def post_focus_timer_start(payload: dict[str, Any] = Body(default={})) -> dict:
    body = payload if isinstance(payload, dict) else {}
    return ft.start(
        phase=body.get("phase"),
        minutes=body.get("minutes"),
        task=body.get("task") or "",
        auto_next=body.get("auto_next") if "auto_next" in body else None,
    )


@router.post("/api/focus/timer/pause")
def post_focus_timer_pause(payload: dict[str, Any] = Body(default={})) -> dict:
    return ft.pause()


@router.post("/api/focus/timer/resume")
def post_focus_timer_resume(payload: dict[str, Any] = Body(default={})) -> dict:
    return ft.resume()


@router.post("/api/focus/timer/end")
def post_focus_timer_end(payload: dict[str, Any] = Body(default={})) -> dict:
    return ft.end_timer()


@router.post("/api/focus/prefs")
def post_focus_prefs(payload: dict[str, Any] = Body(default={})) -> dict:
    return ft.update_prefs(payload if isinstance(payload, dict) else {})


@router.post("/api/focus/notes")
def post_focus_note(payload: dict[str, Any] = Body(default={})) -> dict:
    body = payload if isinstance(payload, dict) else {}
    return ft.add_note(body.get("text") or "")


@router.post("/api/focus/notes/{note_id}/done")
def post_focus_note_done(note_id: int) -> dict:
    return ft.done_note(note_id)


@router.post("/api/focus/sessions/note")
def post_focus_session_note(payload: dict[str, Any] = Body(default={})) -> dict:
    body = payload if isinstance(payload, dict) else {}
    return ft.save_session_note(body.get("text") or "", session_id=body.get("session_id"))