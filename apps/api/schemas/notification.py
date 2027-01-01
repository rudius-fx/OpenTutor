"""Pydantic schemas for notification endpoints."""

from typing import Literal

from pydantic import BaseModel

# Canonical notification categories — add new values here when introducing new
# notification types so the frontend can provide matching locale keys.
NotificationCategory = Literal[
    "scrape_alert",
    "scrape_auth_expired",
    "daily_brief",
    "weekly_report",
    "review_reminder",
    "weekly_prep",
    "task_completed",
    "task_failed",
    "system",
]

ALLOWED_NOTIFICATION_CHANNELS = {"sse"}


# ---------- Notification Item Response ----------


class NotificationResponse(BaseModel):
    """Single notification item returned by the list endpoint."""

    id: str
    title: str
    body: str
    category: str
    read: bool
    course_id: str | None = None
    action_url: str | None = None
    action_label: str | None = None
    data: dict | None = None
    created_at: str | None = None


class NotificationsListResponse(BaseModel):
    """Envelope for paginated notification list."""

    unread_count: int
    notifications: list[NotificationResponse]
