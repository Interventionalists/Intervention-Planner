"""An admin locking an account ends that user's active sessions immediately,
instead of leaving their token valid for the rest of its 8 hours. A lockout
from failed password attempts must NOT end sessions, or anyone who knows a
user's email could sign them out by guessing wrong 5 times.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import database.supabase_client as sc
import main
from auth.security import token_revoked

from .fake_supabase import FakeSupabase
from .test_tenant_isolation import PW, SEED, auth, row


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupabase(SEED)
    monkeypatch.setattr(sc, "supabase", fake)
    return fake


@pytest.fixture
def client(db):
    return TestClient(main.app, raise_server_exceptions=False)


def lock(client, db, user_id, until="2999-01-01T00:00:00Z"):
    return client.patch(f"/admins-users-lock/{user_id}", headers=auth(db, 3),
                        params={"locked_until": until})


def test_admin_lock_ends_existing_session(client, db):
    teacher = auth(db, 1)
    assert client.get("/notifications", headers=teacher).status_code == 200
    assert lock(client, db, 1).status_code == 200
    assert client.get("/notifications", headers=teacher).status_code == 401


def test_admin_unlock_does_not_revoke_sessions(client, db):
    teacher = auth(db, 1)
    assert lock(client, db, 1, until="2000-01-01T00:00:00Z").status_code == 200
    assert row(db, "users", id=1).get("sessions_revoked_at") is None
    assert client.get("/notifications", headers=teacher).status_code == 200


def test_failed_password_lockout_keeps_existing_session(client, db):
    teacher = auth(db, 1)
    for _ in range(5):
        client.post("/login", json={"email": "t1@one.test", "password": "wrong"})
    assert client.post("/login", json={"email": "t1@one.test", "password": PW}).status_code == 423
    assert client.get("/notifications", headers=teacher).status_code == 200


def test_new_login_after_unlock_works(client, db):
    #revoked an hour ago, since unlocked; a fresh token must be accepted
    hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    row(db, "users", id=1).update(sessions_revoked_at=hour_ago)
    login = client.post("/login", json={"email": "t1@one.test", "password": PW})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.get("/notifications", headers=headers).status_code == 200


def test_login_ignores_email_case_and_surrounding_spaces(client, db):
    row(db, "users", id=1)["email"] = "T1@One.Test"

    login = client.post("/login", json={"email": "  t1@ONE.TEST  ", "password": PW})

    assert login.status_code == 200


def test_token_revoked_compares_issue_time():
    now = datetime.now(timezone.utc)
    issued = int(now.timestamp())
    assert token_revoked(issued, None) is False
    assert token_revoked(issued, (now + timedelta(minutes=1)).isoformat()) is True
    assert token_revoked(issued, (now - timedelta(minutes=1)).isoformat()) is False
    assert token_revoked(None, now.isoformat()) is True
