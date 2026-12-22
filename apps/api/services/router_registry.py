"""Application router registration."""

from __future__ import annotations

from fastapi import FastAPI

from routers import (
    admin,
    agenda,
    auth,
    block_routes,
    canvas,
    chat,
    chunked_upload,
    concepts,
    courses,
    exams,
    export,
    flashcards,
    goals,
    health,
    import_center,
    notes,
    notifications,
    onboarding,
    preferences,
    problem_sets,
    progress,
    question_bank,
    quiz,
    scrape,
    tasks,
    today,
    upload,
    usage,
    workflows,
    wrong_answers,
)


CORE_ROUTERS = (
    (health.router, "/api", ["health"]),
    (upload.router, "/api/content", ["content"]),
    (chunked_upload.router, "/api/uploads", ["uploads"]),
    (import_center.router, "/api/import-center", ["import-center"]),
    (chat.router, "/api/chat", ["chat"]),
    (courses.router, "/api/courses", ["courses"]),
    (concepts.router, "/api/courses", ["concepts"]),
    (preferences.router, "/api/preferences", ["preferences"]),
    (quiz.router, "/api/quiz", ["quiz"]),
    (exams.router, "/api/exams", ["exams"]),
    (problem_sets.router, "/api/problem-sets", ["problem-sets"]),
    (question_bank.router, "/api/question-bank", ["question-bank"]),
    (notes.router, "/api/notes", ["notes"]),
    (progress.router, "/api/progress", ["progress"]),
    (flashcards.router, "/api/flashcards", ["flashcards"]),
    (canvas.router, "/api/canvas", ["canvas"]),
    (scrape.router, "/api/scrape", ["scrape"]),
    (wrong_answers.router, "/api/wrong-answers", ["wrong-answers"]),
    (tasks.router, "/api/tasks", ["tasks"]),
    (today.router, "/api/today", ["today"]),
    (goals.router, "/api/goals", ["goals"]),
    (agenda.router, "/api/agent", ["agenda"]),
    (usage.router, None, None),
    (export.router, "/api", ["export"]),
    (notifications.router, "/api", ["notifications"]),
    (workflows.router, "/api/workflows", ["workflows"]),
    (block_routes.router, "/api/blocks", ["blocks"]),
    (onboarding.router, "/api/onboarding", ["onboarding"]),
)


def _include_router(app: FastAPI, router, prefix: str | None = None, tags: list[str] | None = None) -> None:
    kwargs = {}
    if prefix is not None:
        kwargs["prefix"] = prefix
    if tags is not None:
        kwargs["tags"] = tags
    app.include_router(router, **kwargs)


def register_routers(app: FastAPI) -> None:
    # Mounted unconditionally. With auth switched off the token endpoints answer
    # 503 and `GET /api/auth/status` still works, which is what lets the login
    # page tell "auth is off" apart from "this build has no auth at all".
    _include_router(app, auth.router, prefix="/api/auth", tags=["auth"])
    _include_router(app, admin.router, prefix="/api/admin", tags=["admin"])

    for router, prefix, tags in CORE_ROUTERS:
        _include_router(app, router, prefix=prefix, tags=tags)

    # Built-in lightweight UI for CLI mode (no Node.js required).
    # Disabled when the full Next.js frontend handles the UI.
    import os

    if os.environ.get("SERVE_BUILTIN_UI", "false") != "false":
        from routers.ui import router as ui_router

        _include_router(app, ui_router, tags=["ui"])
