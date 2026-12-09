from datetime import date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import calendar
from database import supabase_client


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(calendar.router)
    app.dependency_overrides[calendar.get_current_user] = lambda: {
        "id": 1,
        "public_id": "user-123",
        "role": "interventionist",
    }

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


def test_list_calendar_events_scopes_by_school_and_returns_participants(
    client, monkeypatch
):
    requested = {}
    events = [
        {
            "id": 9,
            "public_id": "event-123",
            "title": "Reading group",
            "starts_at": "2026-11-04T09:00:00-06:00",
            "ends_at": "2026-11-04T09:30:00-06:00",
            "participants": [{"name": "Student Example", "attendance": "invited"}],
        }
    ]

    monkeypatch.setattr(
        calendar,
        "fetch_user_school_by_public_id",
        lambda public_id: 7 if public_id == "user-123" else None,
    )
    monkeypatch.setattr(
        calendar,
        "fetch_student_ids_needing_interventions",
        lambda _school_id: {42},
    )

    def fake_fetch_calendar_events(
        school_id,
        range_start,
        range_end,
        user_public_id,
        time_zone=None,
        allowed_student_ids=None,
    ):
        requested.update(
            school_id=school_id,
            range_start=range_start,
            range_end=range_end,
            user_public_id=user_public_id,
        )
        return events

    monkeypatch.setattr(calendar, "fetch_calendar_events", fake_fetch_calendar_events)

    response = client.get(
        "/calendar-events",
        params={
            "starts_at": "2026-11-02T00:00:00-06:00",
            "ends_at": "2026-11-09T00:00:00-06:00",
        },
    )

    assert response.status_code == 200
    assert requested == {
        "school_id": 7,
        "range_start": "2026-11-02T00:00:00-06:00",
        "range_end": "2026-11-09T00:00:00-06:00",
        "user_public_id": "user-123",
    }
    assert response.json()["events"] == events


def test_list_calendar_events_rejects_reversed_range(client, monkeypatch):
    monkeypatch.setattr(
        calendar,
        "fetch_user_school_by_public_id",
        lambda _public_id: pytest.fail("Invalid range reached school lookup"),
    )

    response = client.get(
        "/calendar-events",
        params={
            "starts_at": "2026-11-09T00:00:00-06:00",
            "ends_at": "2026-11-02T00:00:00-06:00",
        },
    )

    assert response.status_code == 422


def test_list_calendar_invitees_uses_signed_in_school(client, monkeypatch):
    invitees = {
        "users": [{"public_id": "staff-123", "first_name": "Staff"}],
        "students": [{
            "id": 42,
            "first_name": "Student",
            "profile_api_link": "https://example.test/student-avatar.png",
        }],
    }
    requested = {}

    monkeypatch.setattr(calendar, "fetch_user_school_by_public_id", lambda _id: 7)

    def fake_fetch_invitees(school_id, needs_interventions_only=False):
        requested["school_id"] = school_id
        return invitees

    monkeypatch.setattr(
        calendar,
        "fetch_calendar_invitees",
        fake_fetch_invitees,
    )

    response = client.get("/calendar-invitees")

    assert response.status_code == 200
    assert response.json() == invitees
    assert requested["school_id"] == 7


def test_calendar_availability_returns_busy_times_for_all_school_invitees(
    client, monkeypatch
):
    invitee_id = "123e4567-e89b-12d3-a456-426614174000"
    second_invitee_id = "223e4567-e89b-12d3-a456-426614174000"
    declined_invitee_id = "323e4567-e89b-12d3-a456-426614174000"
    requested = {}
    monkeypatch.setattr(calendar, "fetch_user_school_by_public_id", lambda _id: 7)
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_invitees",
        lambda _school_id, **_kwargs: {
            "users": [
                {"public_id": invitee_id},
                {"public_id": second_invitee_id},
                {"public_id": declined_invitee_id},
            ],
            "students": [{"id": 42}],
        },
    )

    def fake_fetch_events(
        school_id,
        range_start,
        range_end,
        user_public_id,
        attendee_user_id=None,
        attendee_student_id=None,
        attendee_user_ids=None,
        attendee_student_ids=None,
        allowed_student_ids=None,
        time_zone=None,
    ):
        requested.update(
            school_id=school_id,
            range_start=range_start,
            range_end=range_end,
            user_public_id=user_public_id,
            attendee_user_id=attendee_user_id,
            attendee_student_id=attendee_student_id,
            attendee_user_ids=attendee_user_ids,
            attendee_student_ids=attendee_student_ids,
            allowed_student_ids=allowed_student_ids,
            time_zone=time_zone,
        )
        return [
            {
                "id": 1,
                "title": "Private event",
                "organizer": invitee_id,
                "regarding_student": 42,
                "starts_at": "2026-11-09T09:00:00-06:00",
                "ends_at": "2026-11-09T09:30:00-06:00",
                "participants": [
                    {
                        "user_id": second_invitee_id,
                        "student_id": None,
                        "attendance": "invited",
                    },
                    {
                        "user_id": declined_invitee_id,
                        "student_id": None,
                        "attendance": "declined",
                    },
                ],
            }
        ]

    monkeypatch.setattr(calendar, "fetch_calendar_events", fake_fetch_events)

    response = client.get(
        "/calendar-availability",
        params={
            "user_ids": [invitee_id, second_invitee_id, declined_invitee_id],
            "student_ids": [42],
            "time_zone": "America/Chicago",
            "starts_at": "2026-11-09T00:00:00-06:00",
            "ends_at": "2026-11-16T00:00:00-06:00",
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "busy": [
            {
                "event_id": 1,
                "user_id": invitee_id,
                "student_id": None,
                "starts_at": "2026-11-09T09:00:00-06:00",
                "ends_at": "2026-11-09T09:30:00-06:00",
            },
            {
                "event_id": 1,
                "user_id": second_invitee_id,
                "student_id": None,
                "starts_at": "2026-11-09T09:00:00-06:00",
                "ends_at": "2026-11-09T09:30:00-06:00",
            },
            {
                "event_id": 1,
                "user_id": None,
                "student_id": 42,
                "starts_at": "2026-11-09T09:00:00-06:00",
                "ends_at": "2026-11-09T09:30:00-06:00",
            }
        ]
    }
    assert requested["school_id"] == 7
    assert requested["attendee_user_ids"] == {
        invitee_id,
        second_invitee_id,
        declined_invitee_id,
    }
    assert requested["attendee_student_ids"] == {42}


def test_calendar_availability_rejects_non_school_invitee(client, monkeypatch):
    monkeypatch.setattr(calendar, "fetch_user_school_by_public_id", lambda _id: 7)
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_invitees",
        lambda _school_id, **_kwargs: {"users": [], "students": []},
    )
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_events",
        lambda *_args, **_kwargs: pytest.fail("Unknown invitee reached event lookup"),
    )

    response = client.get(
        "/calendar-availability",
        params={
            "user_id": "123e4567-e89b-12d3-a456-426614174000",
            "starts_at": "2026-11-09T00:00:00-06:00",
            "ends_at": "2026-11-16T00:00:00-06:00",
        },
    )

    assert response.status_code == 404


def test_create_calendar_meeting_saves_invitees_and_recurrence(client, monkeypatch):
    event_id = "123e4567-e89b-12d3-a456-426614174000"
    invitee_id = "123e4567-e89b-12d3-a456-426614174001"
    saved = {}

    monkeypatch.setattr(calendar, "fetch_user_school_by_public_id", lambda _id: 7)
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_invitees",
        lambda _school_id, **_kwargs: {
            "users": [{"public_id": invitee_id}],
            "students": [{"id": 42}],
        },
    )

    def fake_create_recurrence(values):
        saved["recurrence"] = values
        return {"id": 13, **values}

    def fake_create_event(values):
        saved["event"] = values
        return {"id": 9, "public_id": event_id, **values}

    def fake_create_participants(values):
        saved["participants"] = values
        return values

    monkeypatch.setattr(
        calendar,
        "create_calendar_recurrence",
        fake_create_recurrence,
    )
    monkeypatch.setattr(calendar, "create_calendar_event", fake_create_event)
    monkeypatch.setattr(calendar, "create_calendar_event_participants", fake_create_participants)

    response = client.post(
        "/calendar-events",
        json={
            "school": 7,
            "event_type": "meeting",
            "title": "Weekly reading group",
            "starts_at": "2026-11-04T09:00:00-06:00",
            "ends_at": "2026-11-04T09:30:00-06:00",
            "location": "Room 12",
            "color": "#aabbcc",
            "participants": [
                {"user_id": invitee_id},
                {"student_id": 42},
            ],
            "recurrence": {
                "weekdays": [2, 3],
                "every_n_weeks": 1,
                "ends_on": "2026-12-31",
            },
        },
    )

    assert response.status_code == 200
    assert saved["recurrence"] == {
        "weekdays": [2, 3],
        "every_n_weeks": 1,
        "ends_on": "2026-12-31",
    }
    assert saved["event"]["color"] == "#aabbcc"
    assert saved["event"]["recurrence_id"] == 13
    assert saved["event"]["series_id"]
    assert saved["participants"] == [
        {
            "event_id": 9,
            "user_id": invitee_id,
            "student_id": None,
            "attendance": "invited",
        },
        {
            "event_id": 9,
            "user_id": None,
            "student_id": 42,
            "attendance": "invited",
        },
    ]


def test_calendar_events_rejects_unknown_time_zone(client):
    response = client.get(
        "/calendar-events",
        params={
            "starts_at": "2026-11-02T00:00:00-06:00",
            "ends_at": "2026-11-09T00:00:00-06:00",
            "time_zone": "Not/A_Time_Zone",
        },
    )

    assert response.status_code == 422


def test_series_edit_occurrence_matching_uses_local_time_across_dst():
    recurrence = {
        "weekdays": [2],
        "every_n_weeks": 1,
        "ends_on": "2026-12-31",
    }

    spring_start = datetime.fromisoformat("2026-03-04T15:00:00+00:00")
    spring_event = {"starts_at": spring_start.isoformat()}
    spring_occurrence_at = datetime.fromisoformat("2026-03-11T09:00:00-05:00")
    assert calendar._occurrence_date(
        spring_event, recurrence, spring_occurrence_at, "America/Chicago"
    ) == date(2026, 3, 11)
    assert calendar._next_series_occurrence(
        spring_start, recurrence, date(2026, 3, 11), "America/Chicago"
    ).isoformat() == "2026-03-18T09:00:00-05:00"

    fall_start = datetime.fromisoformat("2026-10-28T14:00:00+00:00")
    fall_event = {"starts_at": fall_start.isoformat()}
    fall_occurrence_at = datetime.fromisoformat("2026-11-04T09:00:00-06:00")
    assert calendar._occurrence_date(
        fall_event, recurrence, fall_occurrence_at, "America/Chicago"
    ) == date(2026, 11, 4)
    assert calendar._next_series_occurrence(
        fall_start, recurrence, date(2026, 11, 4), "America/Chicago"
    ).isoformat() == "2026-11-11T09:00:00-06:00"


def test_create_student_calendar_event_creates_editable_session(client, monkeypatch):
    event_id = "123e4567-e89b-12d3-a456-426614174000"
    saved = {}
    monkeypatch.setattr(calendar, "fetch_user_school_by_public_id", lambda _id: 7)
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_invitees",
        lambda _school_id, needs_interventions_only=False: {
            "users": [],
            "students": [{"id": 42}],
        },
    )
    monkeypatch.setattr(calendar, "require_student_access", lambda *_args: None)
    monkeypatch.setattr(
        calendar,
        "fetch_student_ownership",
        lambda _student_id: {"school": 7},
    )

    def fake_create_event(event_data):
        saved["event"] = event_data
        return {"id": 9, "public_id": event_id, **event_data}

    def fake_create_session(session_data):
        saved["session"] = session_data
        return session_data

    monkeypatch.setattr(calendar, "create_calendar_event", fake_create_event)
    monkeypatch.setattr(
        calendar,
        "create_calendar_event_participants",
        lambda participants: participants,
    )
    monkeypatch.setattr(calendar, "create_session", fake_create_session)

    response = client.post(
        "/calendar-events",
        json={
            "school": 7,
            "event_type": "meeting",
            "title": "Reading fluency",
            "starts_at": "2026-11-10T09:00:00-06:00",
            "ends_at": "2026-11-10T09:30:00-06:00",
            "participants": [{"student_id": 42}],
        },
    )

    assert response.status_code == 200
    assert saved["event"]["regarding_student"] == 42
    assert saved["session"] == {
        "event_id": 9,
        "student_id": 42,
        "plan_type": "Reading fluency",
        "focus": "",
        "duration_minutes": 30,
        "scheduled_at": "2026-11-10T09:00:00-06:00",
        "status": "planned",
        "created_by": "user-123",
    }


def test_create_calendar_event_for_group(client, monkeypatch):
    saved = {}
    monkeypatch.setattr(
        calendar,
        "fetch_user_school_by_public_id",
        lambda _public_id: 7,
    )
    monkeypatch.setattr(
        calendar,
        "fetch_groups",
        lambda school_id: [
            {"id": 3, "school": school_id, "interventionist": "user-123"}
        ],
    )

    def fake_create_calendar_event(event_data):
        saved.update(event_data)
        return {"public_id": "event-123", **event_data}

    monkeypatch.setattr(calendar, "create_calendar_event", fake_create_calendar_event)

    response = client.post(
        "/calendar-events",
        json={
            "school": 7,
            "event_type": "Group session",
            "title": "Reading group",
            "starts_at": "2026-11-10T09:00:00-06:00",
            "ends_at": "2026-11-10T09:30:00-06:00",
            "location": "Room 12",
            "session_group_id": 3,
        },
    )

    assert response.status_code == 200
    assert saved["school"] == 7
    assert saved["session_group_id"] == 3
    assert saved["organizer"] == "user-123"
    assert response.json()["event"]["public_id"] == "event-123"


def test_create_calendar_event_rejects_group_from_another_school(
    client, monkeypatch
):
    monkeypatch.setattr(
        calendar,
        "fetch_user_school_by_public_id",
        lambda _public_id: 7,
    )
    monkeypatch.setattr(calendar, "fetch_groups", lambda _school_id: [])
    monkeypatch.setattr(
        calendar,
        "create_calendar_event",
        lambda *_args: pytest.fail("Unknown group reached event creation"),
    )

    response = client.post(
        "/calendar-events",
        json={
            "school": 7,
            "event_type": "Group session",
            "title": "Reading group",
            "starts_at": "2026-11-10T09:00:00-06:00",
            "ends_at": "2026-11-10T09:30:00-06:00",
            "session_group_id": 3,
        },
    )

    assert response.status_code == 404


def test_create_calendar_event_rejects_group_owned_by_another_interventionist(
    client, monkeypatch
):
    monkeypatch.setattr(
        calendar,
        "fetch_user_school_by_public_id",
        lambda _public_id: 7,
    )
    monkeypatch.setattr(
        calendar,
        "fetch_groups",
        lambda school_id: [
            {"id": 3, "school": school_id, "interventionist": "other-user"}
        ],
    )
    monkeypatch.setattr(
        calendar,
        "create_calendar_event",
        lambda *_args: pytest.fail("Unauthorized group schedule reached event creation"),
    )

    response = client.post(
        "/calendar-events",
        json={
            "school": 7,
            "event_type": "Group session",
            "title": "Reading group",
            "starts_at": "2026-11-10T09:00:00-06:00",
            "ends_at": "2026-11-10T09:30:00-06:00",
            "session_group_id": 3,
        },
    )

    assert response.status_code == 403


def test_update_calendar_event_accepts_hex_color_for_organizer(client, monkeypatch):
    event_id = "123e4567-e89b-12d3-a456-426614174000"
    saved = {}
    existing_event = {
        "public_id": event_id,
        "school": 7,
        "organizer": "user-123",
        "starts_at": "2026-11-04T09:00:00-06:00",
        "ends_at": "2026-11-04T09:30:00-06:00",
        "regarding_student": None,
    }

    monkeypatch.setattr(calendar, "fetch_calendar_event", lambda _event_id: existing_event)
    monkeypatch.setattr(
        calendar,
        "fetch_user_school_by_public_id",
        lambda _public_id: 7,
    )

    def fake_update_calendar_event(public_id, school_id, updates, organizer_id):
        saved.update(
            public_id=public_id,
            school_id=school_id,
            updates=updates,
            organizer_id=organizer_id,
        )
        return {**existing_event, **updates}

    monkeypatch.setattr(calendar, "update_calendar_event", fake_update_calendar_event)

    response = client.put(
        f"/calendar-events/{event_id}",
        json={"color": "#aabbcc"},
    )

    assert response.status_code == 200
    assert response.json()["event"]["color"] == "#aabbcc"
    assert saved == {
        "public_id": event_id,
        "school_id": 7,
        "updates": {"color": "#aabbcc"},
        "organizer_id": "user-123",
    }


def test_update_calendar_event_rejects_invalid_color(client, monkeypatch):
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_event",
        lambda _event_id: pytest.fail("Invalid color reached event lookup"),
    )

    response = client.put(
        "/calendar-events/123e4567-e89b-12d3-a456-426614174000",
        json={"color": "red; background: url(x)"},
    )

    assert response.status_code == 422


def test_delete_calendar_current_occurrence_preserves_rest_of_series(client, monkeypatch):
    event_id = "123e4567-e89b-12d3-a456-426614174000"
    event = {
        "id": 9,
        "public_id": event_id,
        "school": 7,
        "organizer": "user-123",
        "series_id": "series-123",
        "recurrence_id": 5,
        "event_type": "meeting",
        "title": "Weekly meeting",
        "starts_at": "2026-11-04T09:00:00-06:00",
        "ends_at": "2026-11-04T09:30:00-06:00",
    }
    recurrence = {
        "id": 5,
        "weekdays": [2],
        "every_n_weeks": 1,
        "ends_on": "2026-12-31",
    }
    participants = [
        {
            "event_id": 9,
            "user_id": "participant-123",
            "student_id": None,
            "attendance": "invited",
        }
    ]
    changed = {}
    created = {}

    monkeypatch.setattr(calendar, "fetch_calendar_event", lambda _id: event)
    monkeypatch.setattr(calendar, "fetch_user_school_by_public_id", lambda _id: 7)
    monkeypatch.setattr(calendar, "fetch_calendar_recurrence", lambda _id: recurrence)
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_event_participants",
        lambda _event_id: participants,
    )

    def update_recurrence(recurrence_id, updates):
        changed["recurrence"] = (recurrence_id, updates)
        return {**recurrence, **updates}

    def create_recurrence(values):
        created["recurrence"] = values
        return {"id": 6, **values}

    def create_event(values):
        created["event"] = values
        return {"id": 10, "public_id": "continued-event", **values}

    def create_participants(values):
        created["participants"] = values
        return values

    monkeypatch.setattr(calendar, "update_calendar_recurrence", update_recurrence)
    monkeypatch.setattr(calendar, "create_calendar_recurrence", create_recurrence)
    monkeypatch.setattr(calendar, "create_calendar_event", create_event)
    monkeypatch.setattr(calendar, "create_calendar_event_participants", create_participants)
    monkeypatch.setattr(
        calendar,
        "delete_calendar_event",
        lambda *_args: pytest.fail("A current-occurrence delete removed the series."),
    )

    response = client.delete(
        f"/calendar-events/{event_id}",
        params={
            "scope": "occurrence",
            "occurrence_at": "2026-11-11T09:00:00-06:00",
        },
    )

    assert response.status_code == 200
    assert response.json() == {"deleted": True, "scope": "occurrence"}
    assert changed["recurrence"] == (
        5,
        {"ends_on": "2026-11-10"},
    )
    assert created["recurrence"] == {
        "weekdays": [2],
        "every_n_weeks": 1,
        "ends_on": "2026-12-31",
    }
    assert created["event"]["starts_at"] == "2026-11-18T09:00:00-06:00"
    assert created["event"]["recurrence_id"] == 6
    assert created["participants"] == [
        {
            "event_id": 10,
            "user_id": "participant-123",
            "student_id": None,
            "attendance": "invited",
        }
    ]


def test_delete_calendar_series_removes_all_referencing_events_before_recurrences(
    client, monkeypatch
):
    event_id = "123e4567-e89b-12d3-a456-426614174000"
    event = {
        "id": 9,
        "public_id": event_id,
        "school": 7,
        "organizer": "user-123",
        "series_id": "series-123",
        "recurrence_id": 5,
    }
    sibling = {
        "id": 10,
        "public_id": "sibling-event",
        "school": 7,
        "organizer": "user-123",
        "series_id": "series-123",
        "recurrence_id": 6,
    }
    operations = []
    queried_series = []

    monkeypatch.setattr(calendar, "fetch_calendar_event", lambda _id: event)
    monkeypatch.setattr(calendar, "fetch_user_school_by_public_id", lambda _id: 7)
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_recurrence",
        lambda recurrence_id: {"id": recurrence_id},
    )
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_events_for_series",
        lambda *args: queried_series.append(args) or [event, sibling],
    )
    monkeypatch.setattr(
        calendar,
        "delete_calendar_event_participants",
        lambda event_id: operations.append(("participants", event_id)),
    )

    def delete_event(public_id, school_id, organizer_id):
        operations.append(("event", public_id, school_id, organizer_id))
        return True

    monkeypatch.setattr(calendar, "delete_calendar_event", delete_event)
    monkeypatch.setattr(
        calendar,
        "delete_calendar_recurrence",
        lambda recurrence_id: operations.append(("recurrence", recurrence_id)),
    )

    response = client.delete(f"/calendar-events/{event_id}")

    assert response.status_code == 200
    assert queried_series == [("series-123", 5, 7, "user-123")]
    assert operations == [
        ("participants", 9),
        ("event", event_id, 7, "user-123"),
        ("participants", 10),
        ("event", "sibling-event", 7, "user-123"),
        ("recurrence", 5),
        ("recurrence", 6),
    ]


def test_delete_future_segment_does_not_delete_other_series_segments(
    client, monkeypatch
):
    event_id = "123e4567-e89b-12d3-a456-426614174000"
    event = {
        "id": 9,
        "public_id": event_id,
        "school": 7,
        "organizer": "user-123",
        "series_id": "series-123",
        "recurrence_id": 5,
        "starts_at": "2026-11-04T09:00:00-06:00",
        "ends_at": "2026-11-04T09:30:00-06:00",
    }
    sibling = {
        "id": 10,
        "public_id": "sibling-event",
        "school": 7,
        "organizer": "user-123",
        "series_id": "series-123",
        "recurrence_id": 6,
    }
    queried_series = []
    deleted_events = []
    deleted_recurrences = []

    monkeypatch.setattr(calendar, "fetch_calendar_event", lambda _id: event)
    monkeypatch.setattr(calendar, "fetch_user_school_by_public_id", lambda _id: 7)
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_recurrence",
        lambda _id: {
            "id": 5,
            "weekdays": [2],
            "every_n_weeks": 1,
            "ends_on": "2026-11-04",
        },
    )
    monkeypatch.setattr(calendar, "fetch_calendar_event_participants", lambda _id: [])

    def fetch_series(series_id, recurrence_id, school_id, organizer_id):
        queried_series.append(series_id)
        return [event] if series_id is None else [event, sibling]

    monkeypatch.setattr(calendar, "fetch_calendar_events_for_series", fetch_series)
    monkeypatch.setattr(
        calendar,
        "delete_calendar_event_participants",
        lambda _event_id: None,
    )
    monkeypatch.setattr(
        calendar,
        "delete_calendar_event",
        lambda public_id, *_args: deleted_events.append(public_id) or True,
    )
    monkeypatch.setattr(
        calendar,
        "delete_calendar_recurrence",
        lambda recurrence_id: deleted_recurrences.append(recurrence_id),
    )

    response = client.delete(
        f"/calendar-events/{event_id}",
        params={
            "scope": "future",
            "occurrence_at": "2026-11-04T09:00:00-06:00",
        },
    )

    assert response.status_code == 200
    assert queried_series == [None]
    assert deleted_events == [event_id]
    assert deleted_recurrences == [5]


def test_edit_recurring_meeting_future_occurrences_splits_series(client, monkeypatch):
    event_id = "123e4567-e89b-12d3-a456-426614174000"
    event = {
        "id": 9,
        "public_id": event_id,
        "school": 7,
        "organizer": "user-123",
        "series_id": "series-123",
        "recurrence_id": 5,
        "event_type": "meeting",
        "title": "Weekly meeting",
        "starts_at": "2026-11-04T09:00:00-06:00",
        "ends_at": "2026-11-04T09:30:00-06:00",
    }
    recurrence = {
        "id": 5,
        "weekdays": [2],
        "every_n_weeks": 1,
        "ends_on": "2026-12-31",
    }
    saved = {}

    monkeypatch.setattr(calendar, "fetch_calendar_event", lambda _id: event)
    monkeypatch.setattr(calendar, "fetch_user_school_by_public_id", lambda _id: 7)
    monkeypatch.setattr(calendar, "fetch_calendar_recurrence", lambda _id: recurrence)
    monkeypatch.setattr(calendar, "fetch_calendar_event_participants", lambda _id: [])

    def create_recurrence(values):
        saved["recurrence"] = values
        return {"id": 6, **values}

    def create_event(values):
        saved["event"] = values
        return {"id": 10, "public_id": "future-event", **values}

    def update_recurrence(recurrence_id, updates):
        saved["truncated"] = (recurrence_id, updates)
        return {**recurrence, **updates}

    monkeypatch.setattr(calendar, "create_calendar_recurrence", create_recurrence)
    monkeypatch.setattr(calendar, "create_calendar_event", create_event)
    monkeypatch.setattr(calendar, "update_calendar_recurrence", update_recurrence)

    response = client.put(
        f"/calendar-events/{event_id}",
        params={
            "scope": "future",
            "occurrence_at": "2026-11-11T09:00:00-06:00",
        },
        json={
            "title": "Updated weekly meeting",
            "starts_at": "2026-11-11T10:00:00-06:00",
            "ends_at": "2026-11-11T10:45:00-06:00",
            "participants": [],
            "recurrence": {
                "weekdays": [2],
                "every_n_weeks": 1,
                "ends_on": "2026-12-31",
            },
        },
    )

    assert response.status_code == 200
    assert saved["recurrence"]["weekdays"] == [2]
    assert saved["event"]["starts_at"] == "2026-11-11T10:00:00-06:00"
    assert saved["event"]["ends_at"] == "2026-11-11T10:45:00-06:00"
    assert saved["event"]["title"] == "Updated weekly meeting"
    assert saved["event"]["recurrence_id"] == 6
    assert saved["truncated"] == (5, {"ends_on": "2026-11-10"})


def test_fetch_calendar_events_resolves_school_participants(monkeypatch):
    tables = {
        "calendar_events": [
            {
                "id": 9,
                "public_id": "event-123",
                "school": 7,
                "organizer": "user-456",
                "regarding_student": 42,
                "session_group_id": 3,
                "recurrence_id": 4,
                "starts_at": "2026-11-04T09:00:00-06:00",
                "ends_at": "2026-11-04T09:30:00-06:00",
            },
            {
                "id": 10,
                "public_id": "other-school-event",
                "school": 8,
                "starts_at": "2026-11-04T10:00:00-06:00",
                "ends_at": "2026-11-04T10:30:00-06:00",
            },
            {
                "id": 11,
                "public_id": "not-attending-event",
                "school": 7,
                "organizer": "user-789",
                "session_group_id": 3,
                "starts_at": "2026-11-04T11:00:00-06:00",
                "ends_at": "2026-11-04T11:30:00-06:00",
            },
            {
                "id": 12,
                "public_id": "organized-event",
                "school": 7,
                "organizer": "user-123",
                "starts_at": "2026-11-04T12:00:00-06:00",
                "ends_at": "2026-11-04T12:30:00-06:00",
            },
            {
                "id": 13,
                "public_id": "student-session",
                "school": 7,
                "event_type": "intervention_session",
                "organizer": "user-456",
                "regarding_student": 44,
                "starts_at": "2026-11-04T13:00:00-06:00",
                "ends_at": "2026-11-04T13:30:00-06:00",
            },
            {
                "id": 14,
                "public_id": "spring-dst-series",
                "school": 7,
                "organizer": "user-456",
                "recurrence_id": 5,
                "starts_at": "2026-03-04T15:00:00+00:00",
                "ends_at": "2026-03-04T15:30:00+00:00",
            },
            {
                "id": 15,
                "public_id": "fall-dst-series",
                "school": 7,
                "organizer": "user-fall",
                "recurrence_id": 6,
                "starts_at": "2026-10-28T14:00:00+00:00",
                "ends_at": "2026-10-28T14:30:00+00:00",
            },
        ],
        "event_participants": [
            {"event_id": 9, "user_id": "user-456", "student_id": None, "attendance": "yes"},
            {"event_id": 9, "user_id": "user-123", "student_id": None, "attendance": "invited"},
            {"event_id": 9, "user_id": None, "student_id": 42, "attendance": "invited"},
            {"event_id": 11, "user_id": "user-789", "student_id": None, "attendance": "yes"},
        ],
        "event_recurrence": [
            {
                "id": 4,
                "weekdays": [2],
                "every_n_weeks": 1,
                "ends_on": "2026-12-31",
            },
            {
                "id": 5,
                "weekdays": [2],
                "every_n_weeks": 1,
                "ends_on": "2026-03-31",
            },
            {
                "id": 6,
                "weekdays": [2],
                "every_n_weeks": 1,
                "ends_on": "2026-11-30",
            },
        ],
        "users": [
            {"public_id": "user-456", "first_name": "Taylor", "last_name": "Teacher", "school": 7},
            {"public_id": "user-123", "first_name": "Signed", "last_name": "In", "school": 7},
            {"public_id": "user-fall", "first_name": "Casey", "last_name": "Teacher", "school": 7},
            {"public_id": "user-other", "first_name": "Other", "last_name": "School", "school": 8},
        ],
        "students": [
            {"id": 42, "first_name": "Sam", "last_name": "Student", "school": 7},
            {"id": 44, "first_name": "Jordan", "last_name": "Student", "school": 7},
            {"id": 43, "first_name": "Other", "last_name": "Student", "school": 8},
        ],
    }

    class Query:
        def __init__(self, table):
            self.table = table
            self.filters = []
            self.columns = "*"
            self.negate_next_filter = False

        @property
        def not_(self):
            self.negate_next_filter = True
            return self

        def select(self, columns="*", **_kwargs):
            self.columns = columns
            return self

        def eq(self, field, value):
            self.filters.append(("eq", field, value))
            return self

        def lt(self, field, value):
            self.filters.append(("lt", field, value))
            return self

        def gt(self, field, value):
            self.filters.append(("gt", field, value))
            return self

        def is_(self, field, value):
            operation = "not_is" if self.negate_next_filter else "is"
            self.filters.append((operation, field, value))
            self.negate_next_filter = False
            return self

        def in_(self, field, values):
            self.filters.append(("in", field, values))
            return self

        def order(self, *_args, **_kwargs):
            return self

        def execute(self):
            rows = tables[self.table]
            for operation, field, value in self.filters:
                if operation == "eq":
                    rows = [row for row in rows if row.get(field) == value]
                elif operation == "lt":
                    rows = [row for row in rows if row.get(field) < value]
                elif operation == "gt":
                    rows = [row for row in rows if row.get(field) > value]
                elif operation == "is":
                    rows = [row for row in rows if row.get(field) is None]
                elif operation == "not_is":
                    rows = [row for row in rows if row.get(field) is not None]
                else:
                    rows = [row for row in rows if row.get(field) in value]
            if self.columns != "*":
                fields = self.columns.replace(" ", "").split(",")
                rows = [
                    {field: row.get(field) for field in fields}
                    for row in rows
                ]
            return type("Response", (), {"data": rows})()

    rpc_calls = []

    def calendar_event_candidates(args):
        #mirrors public.calendar_event_candidates in
        #backend/database/migrations/2026-12-04_calendar_query_scaling.sql
        range_start = datetime.fromisoformat(args["p_range_start"])
        range_end = datetime.fromisoformat(args["p_range_end"])
        user_ids = set(args["p_user_ids"] or [])
        student_ids = set(args["p_student_ids"] or [])
        group_ids = args["p_group_ids"]
        recurrences = {row["id"]: row for row in tables["event_recurrence"]}
        rows = []
        for event in tables["calendar_events"]:
            if event["school"] != args["p_school"]:
                continue
            if datetime.fromisoformat(event["starts_at"]) >= range_end:
                continue
            if event.get("recurrence_id") is None:
                if datetime.fromisoformat(event["ends_at"]) <= range_start:
                    continue
            else:
                ends_on = (recurrences.get(event["recurrence_id"]) or {}).get("ends_on")
                if ends_on and date.fromisoformat(ends_on) < (
                    range_start - timedelta(days=1)
                ).date():
                    continue
            if group_ids is not None:
                if event.get("session_group_id") not in group_ids:
                    continue
            elif not (
                event.get("organizer") in user_ids
                or event.get("regarding_student") in student_ids
                or any(
                    row["event_id"] == event["id"]
                    and (row["user_id"] in user_ids or row["student_id"] in student_ids)
                    for row in tables["event_participants"]
                )
            ):
                continue
            rows.append(event)
        return sorted(rows, key=lambda row: row["starts_at"])

    class FakeSupabase:
        def table(self, table_name):
            return Query(table_name)

        def rpc(self, fn, args):
            assert fn == "calendar_event_candidates"
            rpc_calls.append(args)
            data = calendar_event_candidates(args)
            return type(
                "Rpc", (), {"execute": lambda _self: type("Response", (), {"data": data})()}
            )()

    monkeypatch.setattr(supabase_client, "supabase", FakeSupabase())

    result = supabase_client.fetch_calendar_events(
        7,
        "2026-11-02T00:00:00-06:00",
        "2026-11-09T00:00:00-06:00",
        "user-123",
    )

    assert [event["id"] for event in result] == [9, 12]
    assert result[0]["participants"] == [
        {
            "user_id": "user-456",
            "student_id": None,
            "name": "Taylor Teacher",
            "attendance": "yes",
        },
        {
            "user_id": "user-123",
            "student_id": None,
            "name": "Signed In",
            "attendance": "invited",
        },
        {
            "user_id": None,
            "student_id": 42,
            "name": "Sam Student",
            "attendance": "invited",
        },
    ]
    assert result[0]["organizer_name"] == "Taylor Teacher"
    assert result[0]["regarding_student_name"] == "Sam Student"
    assert "session_details" not in result[0]
    assert "session_group" not in result[0]
    assert result[0]["recurrence"] == {
        "id": 4,
        "weekdays": [2],
        "every_n_weeks": 1,
        "ends_on": "2026-12-31",
    }
    assert result[0]["series_starts_at"] == "2026-11-04T09:00:00-06:00"
    assert result[0]["series_ends_at"] == "2026-11-04T09:30:00-06:00"
    spring_occurrences = supabase_client.fetch_calendar_events(
        7,
        "2026-03-08T00:00:00-06:00",
        "2026-03-15T00:00:00-05:00",
        "user-123",
        attendee_user_ids={"user-456"},
        time_zone="America/Chicago",
    )
    assert [
        (event["starts_at"], event["ends_at"])
        for event in spring_occurrences
    ] == [("2026-03-11T09:00:00-05:00", "2026-03-11T09:30:00-05:00")]
    fall_occurrences = supabase_client.fetch_calendar_events(
        7,
        "2026-11-01T00:00:00-05:00",
        "2026-11-08T00:00:00-06:00",
        "user-123",
        attendee_user_ids={"user-fall"},
        time_zone="America/Chicago",
    )
    assert [
        (event["starts_at"], event["ends_at"])
        for event in fall_occurrences
    ] == [("2026-11-04T09:00:00-06:00", "2026-11-04T09:30:00-06:00")]
    student_sessions = supabase_client.fetch_calendar_events(
        7,
        "2026-11-02T00:00:00-06:00",
        "2026-11-09T00:00:00-06:00",
        "user-123",
        attendee_student_ids={44},
    )
    assert [event["id"] for event in student_sessions] == [13]
    assert student_sessions[0]["regarding_student"] == 44
    next_occurrences = supabase_client.fetch_calendar_events(
        7,
        "2026-11-09T00:00:00-06:00",
        "2026-11-16T00:00:00-06:00",
        "user-123",
    )
    assert [(event["id"], event["starts_at"]) for event in next_occurrences] == [
        (9, "2026-11-11T09:00:00-06:00")
    ]
    assert next_occurrences[0]["series_starts_at"] == "2026-11-04T09:00:00-06:00"
    group_sessions = supabase_client.fetch_calendar_events(
        7,
        "2026-11-02T00:00:00-06:00",
        "2026-11-09T00:00:00-06:00",
        "user-123",
        session_group_ids={3},
    )
    assert [event["id"] for event in group_sessions] == [9, 11]

    #the default view only asks the database for the signed-in user's events
    assert rpc_calls[0]["p_user_ids"] == ["user-123"]
    assert rpc_calls[0]["p_student_ids"] == []
    assert rpc_calls[0]["p_group_ids"] is None
    assert rpc_calls[-1]["p_group_ids"] == [3]

    #series that ended before the range are not loaded at all
    after_series = supabase_client.fetch_calendar_events(
        7,
        "2027-02-01T00:00:00-06:00",
        "2027-02-08T00:00:00-06:00",
        "user-123",
    )
    assert after_series == []


def test_select_in_chunks_splits_long_id_lists():
    seen = []

    class Query:
        def in_(self, field, values):
            seen.append((field, list(values)))
            return self

        def execute(self):
            return type("Response", (), {"data": [{"id": value} for value in seen[-1][1]]})()

    rows = supabase_client._select_in_chunks(lambda: Query(), "id", range(5), chunk_size=2)

    assert [chunk for _field, chunk in seen] == [[0, 1], [2, 3], [4]]
    assert [row["id"] for row in rows] == [0, 1, 2, 3, 4]
    assert supabase_client._select_in_chunks(lambda: Query(), "id", []) == []


def test_calendar_events_rejects_ranges_longer_than_the_cap(client, monkeypatch):
    monkeypatch.setattr(
        calendar,
        "fetch_calendar_events",
        lambda *_args, **_kwargs: pytest.fail("range should be rejected first"),
    )
    response = client.get(
        "/calendar-events",
        params={
            "starts_at": "2026-01-01T00:00:00-06:00",
            "ends_at": "2026-12-31T00:00:00-06:00",
        },
    )

    assert response.status_code == 422
    assert "at most 62 days" in response.json()["detail"]
