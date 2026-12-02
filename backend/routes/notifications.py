"""In-app notifications for the signed-in user.

Rows are written by the calendar routes when someone is invited to a meeting
(see routes/calendar.py). These endpoints only ever read or update the
signed-in user's own notifications.
"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from auth.security import get_current_user
from database.supabase_client import (
    count_unread_notifications,
    fetch_notifications,
    fetch_user_school_by_public_id,
    mark_all_notifications_read,
    mark_notification_read,
)

router = APIRouter()


def _school_for(user: dict) -> int:
    school_id = fetch_user_school_by_public_id(user["public_id"])
    if school_id is None:
        raise HTTPException(
            status_code=403,
            detail="The signed-in user does not have a school assigned.",
        )
    return school_id


@router.get("/notifications")
def list_notifications(
    unread_only: bool = Query(False),
    limit: int = Query(50, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    """Newest first, plus the unread total for the badge."""
    try:
        school_id = _school_for(user)
        notifications = fetch_notifications(
            user["public_id"], school_id, unread_only=unread_only, limit=limit
        )
        unread_count = count_unread_notifications(user["public_id"], school_id)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error)) from error
    return {"notifications": notifications, "unread_count": unread_count}


@router.get("/notifications/unread-count")
def get_unread_notification_count(user: dict = Depends(get_current_user)):
    """Cheap endpoint for polling the bell badge."""
    try:
        school_id = _school_for(user)
        unread_count = count_unread_notifications(user["public_id"], school_id)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error)) from error
    return {"unread_count": unread_count}


@router.post("/notifications/read-all")
def read_all_notifications(user: dict = Depends(get_current_user)):
    try:
        school_id = _school_for(user)
        updated = mark_all_notifications_read(user["public_id"], school_id)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error)) from error
    return {"updated": updated}


@router.post("/notifications/{notification_id}/read")
def read_notification(
    notification_id: UUID,
    user: dict = Depends(get_current_user),
):
    try:
        notification = mark_notification_read(str(notification_id), user["public_id"])
        #same 404 whether it doesn't exist or belongs to someone else
        if notification is None:
            raise HTTPException(status_code=404, detail="Notification not found.")
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error)) from error
    return {"id": str(notification_id), "read_at": notification.get("read_at")}
