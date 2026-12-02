"""Meeting-invite notifications: created when someone is invited, listed and
marked read through /notifications, and cleaned up when the invite goes away.

Drives the real app against the in-memory Supabase (fake_supabase.py).
"""
import uuid

import bcrypt
import pytest
from fastapi.testclient import TestClient

import database.supabase_client as sc
import main
from auth import security

from .fake_supabase import FakeSupabase

PW_HASH = bcrypt.hashpw(b"CorrectHorse1", bcrypt.gensalt(rounds=4)).decode()

ORGANIZER = "00000000-0000-4000-8000-000000000001"
INVITEE = "00000000-0000-4000-8000-000000000002"
OTHER = "00000000-0000-4000-8000-000000000003"      # same school
OTHER_SCHOOL = "00000000-0000-4000-8000-000000000004"
READ_ONLY = "00000000-0000-4000-8000-000000000005"


def account(id_, pid, school, ro=False, first="F"):
    return {"id": id_, "public_id": pid, "role": "teacher", "school": school,
            "email": f"{id_}@test", "first_name": first, "last_name": "L",
            "password_hash": PW_HASH, "read_only": ro,
            "failed_login_attempts": 0, "locked_until": None}


SEED = {
    "users": [account(1, ORGANIZER, 1, first="Olive"), account(2, INVITEE, 1),
              account(3, OTHER, 1), account(4, OTHER_SCHOOL, 2),
              account(5, READ_ONLY, 1, ro=True)],
    "students": [],
    "calendar_events": [],
    "event_participants": [],
    "notifications": [],
}


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupabase(SEED)
    monkeypatch.setattr(sc, "supabase", fake)
    return fake


@pytest.fixture
def client(db):
    return TestClient(main.app, raise_server_exceptions=False)


def auth(db, public_id):
    user = next(u for u in db.tables["users"] if u["public_id"] == public_id)
    return {"Authorization": "Bearer " + security.create_access_token(user)}


def create_meeting(client, db, invitees, title="Planning"):
    response = client.post("/calendar-events", headers=auth(db, ORGANIZER), json={
        "school": 1, "event_type": "meeting", "title": title,
        "starts_at": "2999-01-05T10:00:00+00:00",
        "ends_at": "2999-01-05T11:00:00+00:00",
        "participants": [{"user_id": u} for u in invitees],
    })
    assert response.status_code == 200, response.text
    event_id = response.json()["event"]["id"]
    # the real table fills public_id with a default; the fake doesn't
    row = next(e for e in db.tables["calendar_events"] if e["id"] == event_id)
    row.setdefault("public_id", str(uuid.uuid4()))
    return row


def notifications_for(db, user_id):
    return [n for n in db.tables["notifications"] if n["user_id"] == user_id]


def test_inviting_a_user_creates_an_unread_notification(client, db):
    meeting = create_meeting(client, db, [INVITEE, OTHER])

    response = client.get("/notifications", headers=auth(db, INVITEE))

    assert response.status_code == 200
    body = response.json()
    assert body["unread_count"] == 1
    [note] = body["notifications"]
    assert note["type"] == "meeting_invite"
    assert note["read"] is False
    assert note["actor_name"] == "Olive L"
    assert note["message"] == "Olive L invited you to Planning"
    assert note["attendance"] == "invited"
    assert note["event"]["event_id"] == meeting["public_id"]
    assert note["event"]["title"] == "Planning"
    assert len(notifications_for(db, OTHER)) == 1


def test_organizer_is_not_notified_about_their_own_meeting(client, db):
    create_meeting(client, db, [ORGANIZER, INVITEE])

    assert notifications_for(db, ORGANIZER) == []
    body = client.get("/notifications", headers=auth(db, ORGANIZER)).json()
    assert body == {"notifications": [], "unread_count": 0}


def test_unread_count_endpoint(client, db):
    create_meeting(client, db, [INVITEE], title="One")
    create_meeting(client, db, [INVITEE], title="Two")

    response = client.get("/notifications/unread-count", headers=auth(db, INVITEE))

    assert response.status_code == 200
    assert response.json() == {"unread_count": 2}


def test_mark_one_read(client, db):
    create_meeting(client, db, [INVITEE])
    note_id = client.get("/notifications", headers=auth(db, INVITEE)).json()["notifications"][0]["id"]

    response = client.post(f"/notifications/{note_id}/read", headers=auth(db, INVITEE))

    assert response.status_code == 200
    assert response.json()["read_at"] is not None
    body = client.get("/notifications", headers=auth(db, INVITEE)).json()
    assert body["unread_count"] == 0
    assert body["notifications"][0]["read"] is True
    unread = client.get("/notifications?unread_only=true", headers=auth(db, INVITEE)).json()
    assert unread["notifications"] == []


def test_cannot_mark_someone_elses_notification(client, db):
    create_meeting(client, db, [INVITEE])
    note_id = notifications_for(db, INVITEE)[0]["public_id"]

    for user in (OTHER, OTHER_SCHOOL):
        response = client.post(f"/notifications/{note_id}/read", headers=auth(db, user))
        assert response.status_code == 404
    assert notifications_for(db, INVITEE)[0]["read_at"] is None


def test_mark_all_read(client, db):
    create_meeting(client, db, [INVITEE, OTHER], title="One")
    create_meeting(client, db, [INVITEE], title="Two")

    response = client.post("/notifications/read-all", headers=auth(db, INVITEE))

    assert response.status_code == 200
    assert response.json() == {"updated": 2}
    assert client.get("/notifications/unread-count", headers=auth(db, INVITEE)).json() == {"unread_count": 0}
    # only the caller's notifications were touched
    assert notifications_for(db, OTHER)[0]["read_at"] is None


def test_answering_the_invite_marks_it_read(client, db):
    meeting = create_meeting(client, db, [INVITEE])

    response = client.post(f"/calendar-events/{meeting['public_id']}/response",
                           json={"response": "accepted"}, headers=auth(db, INVITEE))

    assert response.status_code == 200
    body = client.get("/notifications", headers=auth(db, INVITEE)).json()
    assert body["unread_count"] == 0
    assert body["notifications"][0]["attendance"] == "accepted"


def test_editing_invite_list_notifies_only_new_invitees_and_clears_removed(client, db):
    meeting = create_meeting(client, db, [INVITEE])
    original = dict(notifications_for(db, INVITEE)[0])

    # OTHER added, INVITEE kept
    response = client.put(f"/calendar-events/{meeting['public_id']}", headers=auth(db, ORGANIZER),
                          json={"participants": [{"user_id": INVITEE}, {"user_id": OTHER}]})
    assert response.status_code == 200, response.text
    assert notifications_for(db, INVITEE) == [original]   # no duplicate, untouched
    assert len(notifications_for(db, OTHER)) == 1

    # INVITEE removed
    response = client.put(f"/calendar-events/{meeting['public_id']}", headers=auth(db, ORGANIZER),
                          json={"participants": [{"user_id": OTHER}]})
    assert response.status_code == 200, response.text
    assert notifications_for(db, INVITEE) == []
    assert len(notifications_for(db, OTHER)) == 1


def test_deleting_the_meeting_removes_its_notifications(client, db):
    meeting = create_meeting(client, db, [INVITEE])

    response = client.delete(f"/calendar-events/{meeting['public_id']}", headers=auth(db, ORGANIZER))

    assert response.status_code == 200, response.text
    assert db.tables["notifications"] == []


def test_notifications_for_missing_meetings_are_hidden(client, db):
    meeting = create_meeting(client, db, [INVITEE])
    db.tables["calendar_events"].remove(meeting)

    body = client.get("/notifications", headers=auth(db, INVITEE)).json()
    assert body["notifications"] == []


def test_notification_failure_does_not_block_creating_the_meeting(client, db, monkeypatch):
    import routes.calendar as calendar_routes

    def boom(*_args, **_kwargs):
        raise RuntimeError("notifications table missing")

    monkeypatch.setattr(calendar_routes, "create_meeting_invite_notifications", boom)

    create_meeting(client, db, [INVITEE])
    assert len(db.tables["calendar_events"]) == 1
    assert len(db.tables["event_participants"]) == 1


def test_other_school_sees_nothing(client, db):
    create_meeting(client, db, [INVITEE])

    body = client.get("/notifications", headers=auth(db, OTHER_SCHOOL)).json()
    assert body == {"notifications": [], "unread_count": 0}


def test_read_only_user_can_list_but_not_mark_read(client, db):
    create_meeting(client, db, [READ_ONLY])

    assert client.get("/notifications", headers=auth(db, READ_ONLY)).json()["unread_count"] == 1
    response = client.post("/notifications/read-all", headers=auth(db, READ_ONLY))
    assert response.status_code == 403


def test_notifications_require_sign_in(client):
    assert client.get("/notifications").status_code == 401
    assert client.get("/notifications/unread-count").status_code == 401
    assert client.post("/notifications/read-all").status_code == 401
