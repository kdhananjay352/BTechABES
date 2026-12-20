"""Helpers for creating persistent in-app notifications."""

# Purpose: Create and retrieve persisted notifications for routes/auth.py and routes/main.py.

from extensions import db
from models import Notification


def recent_notifications(user_id: int, limit: int = 10) -> tuple[list[Notification], bool]:
    """Return recent uncleared notifications and whether older items exist."""
    items = Notification.query.filter(
        Notification.user_id == user_id,
        Notification.status != 'cleared',
    ).order_by(
        Notification.created_at.desc(),
        Notification.id.desc(),
    ).limit(limit + 1).all()
    return items[:limit], len(items) > limit


def create_notification(
    user_id: int,
    category: str,
    title: str,
    message: str,
) -> None:
    """Add a notification to the current transaction without committing it."""
    db.session.add(
        Notification(
            user_id=user_id,
            category=category,
            title=title,
            message=message,
        )
    )


def unread_notification_count(user_id: int) -> int:
    """Return the number of unread, non-archived notifications for a user."""
    return Notification.query.filter_by(
        user_id=user_id,
        status='unread',
    ).count()
