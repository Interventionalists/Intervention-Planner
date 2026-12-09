# ------------------------------------------------------------------------------
#
# Name:        test_notes.py
# Purpose:     ensure note creation and privacy work properly
# Author:      Dudley D. (09/23/2026)
#
# ------------------------------------------------------------------------------

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routes import notes
from auth import security

# gets the client up and running with fake user data
@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(notes.router)
    app.dependency_overrides[notes.get_current_user] = lambda: {
        "id": 1,
        "public_id": "user-123",
        "role": "interventionist",
    }

    # Allows FastApi to route directly without needing a web server
    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


# This uses monkeypath to do a fake note creation
def test_create_note(client, monkeypatch):
    saved = {}

    def fake_fetch_student_ownership(student_id):
        if student_id != 42:
            return None
        return {
            "school": 1,
            "teacher": None,
            "interventionist": "user-123",
            "needs_interventions": True,
        }

    # Sets up a fake note creation call, without using the actual database
    def fake_create_note(student_id, created_by, text, is_private=False, session_id=None):
        saved.update(
            student_id=student_id,
            created_by=created_by,
            text=text,
            is_private=is_private,
            session_id=session_id,
        )
        return {
            "id": 7,
            "student_id": student_id,
            "session_id": session_id,
            "created_by": created_by,
            "text": text,
            "privateNote": is_private,
        }

    # Built in pytest feature, replaces enviornment values. 
    monkeypatch.setattr(notes, "create_note", fake_create_note)
    monkeypatch.setattr(security, "fetch_student_ownership", fake_fetch_student_ownership)

    # Now tests using the mock database
    response = client.post(
        "/notes-create",
        json={
            "student_id": 42,
            "created_by": "user-123",
            "text": "Met with student today",
            "is_private": True,
        },
    )

    # Assert depending on the outcome
    assert response.status_code == 200
    assert saved == {
        "student_id": 42,
        "created_by": "user-123",
        "text": "Met with student today",
        "is_private": True,
        "session_id": None,
    }
    assert response.json()["note"]["id"] == 7
    assert response.json()["note"]["privateNote"] is True


def test_admin_cannot_impersonate_note_author(client, monkeypatch):
    client.app.dependency_overrides[notes.get_current_user] = lambda: {
        "id": 2,
        "public_id": "admin-456",
        "role": "admin",
        "school": 1,
    }
    saved = {}
    monkeypatch.setattr(
        security,
        "fetch_student_ownership",
        lambda _student_id: {"school": 1},
    )

    def fake_create_note(student_id, created_by, text, is_private=False, session_id=None):
        saved["created_by"] = created_by
        return {"student_id": student_id, "created_by": created_by, "text": text}

    monkeypatch.setattr(notes, "create_note", fake_create_note)

    response = client.post(
        "/notes-create",
        json={
            "student_id": 42,
            "created_by": "user-123",
            "text": "Admin-created note",
        },
    )

    assert response.status_code == 200
    assert saved["created_by"] == "admin-456"
    assert response.json()["note"]["created_by"] == "admin-456"


def test_create_session_note(client, monkeypatch):
    saved = {}

    def fake_fetch_session(session_id):
        if str(session_id) != "99":
            return None
        return {"id": 99, "student_id": 42}

    def fake_create_note(student_id, created_by, text, is_private=False, session_id=None):
        saved.update(
            student_id=student_id,
            created_by=created_by,
            text=text,
            is_private=is_private,
            session_id=session_id,
        )
        return {
            "id": 8,
            "student_id": student_id,
            "session_id": session_id,
            "created_by": created_by,
            "text": text,
            "privateNote": is_private,
        }

    monkeypatch.setattr(notes, "fetch_session", fake_fetch_session)
    monkeypatch.setattr(notes, "create_note", fake_create_note)
    monkeypatch.setattr(notes, "require_student_access", lambda *_args, **_kwargs: None)

    response = client.post(
        "/notes-create",
        json={
            "student_id": 42,
            "session_id": 99,
            "created_by": "user-123",
            "text": "Session follow-up note",
            "is_private": False,
        },
    )

    assert response.status_code == 200
    assert saved["session_id"] == 99
    assert response.json()["note"]["session_id"] == 99


def test_edit_note_uses_request_body(client, monkeypatch):
    saved = {}

    monkeypatch.setattr(
        notes,
        "fetch_note_for_author",
        lambda note_id, user_id: {
            "id": note_id,
            "created_by": user_id,
            "student_id": 42,
        },
    )
    monkeypatch.setattr(notes, "require_student_access", lambda *_args, **_kwargs: None)

    def fake_edit_text(note_id, new_text, user_id):
        saved.update(note_id=note_id, new_text=new_text, user_id=user_id)
        return {"id": note_id, "text": new_text}

    monkeypatch.setattr(notes, "edit_text", fake_edit_text)

    response = client.put(
        "/notes-editText",
        json={"note_id": "7", "new_text": "Sensitive updated note"},
    )

    assert response.status_code == 200
    assert saved == {
        "note_id": "7",
        "new_text": "Sensitive updated note",
        "user_id": "user-123",
    }


def test_delete_note_uses_request_body(client, monkeypatch):
    monkeypatch.setattr(notes, "require_self_or_admin", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        notes,
        "fetch_note_for_author",
        lambda note_id, user_id: {
            "id": note_id,
            "created_by": user_id,
            "student_id": 42,
        },
    )
    monkeypatch.setattr(notes, "require_student_access", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(notes, "delete_note", lambda note_id, user_id: True)

    response = client.request(
        "DELETE",
        "/notes-delete",
        json={"note_id": "7", "user_id": "user-123"},
    )

    assert response.status_code == 200
    assert response.json() == {"deleted": True}