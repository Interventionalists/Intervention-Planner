from datetime import date, datetime, timedelta, timezone
import math
import os
from uuid import uuid4

import bcrypt
import httpx
from supabase import create_client, Client, ClientOptions
from dotenv import load_dotenv

load_dotenv()

#HTTP/1.1 on purpose: supabase-py defaults to HTTP/2, and sharing one HTTP/2
#connection across FastAPI's threadpool causes intermittent
#"[Errno 11] Resource temporarily unavailable" 500s. HTTP/1.1 gives each
#concurrent request its own pooled connection.
_http_client = httpx.Client(
    http2=False,
    timeout=httpx.Timeout(30.0),
    follow_redirects=True,
)

supabase: Client = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_SERVICE_KEY"],
    options=ClientOptions(httpx_client=_http_client),
)


################################## USER FUNCTIONS ########################################

PUBLIC_USER_COLUMNS = "id, public_id, first_name, last_name, email, role, school"

#looks up a single user by email for login verification.
def fetch_user_by_email(email):
    response = supabase.table("users").select("*").eq("email", email).limit(1).execute()
    return response.data[0] if response.data else None

#the authorization-relevant fields for a signed-in user, read on every request
#so role/read_only/school changes take effect without waiting for the token.
#selects * so environments without a read_only column still work; only the
#allowlisted fields leave this function.
def fetch_user_auth(user_id):
    response = (
        supabase.table("users")
        .select("*")
        .eq("id", user_id)
        .limit(1)
        .execute()
    )
    if not response.data:
        return None
    row = response.data[0]
    return {
        key: row.get(key)
        for key in ("id", "public_id", "role", "read_only", "school", "sessions_revoked_at")
    }

#hashes a plaintext password for storage in password_hash. bcrypt generates
#and embeds a random salt per call, so no separate salt column is needed.
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

#checks a plaintext password against a stored bcrypt hash.
def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))

#replaces the stored password_hash for the user with the given email.
#expects an already-hashed value; callers should use hash_password first.
def update_user_password(email: str, password_hash: str):
    response = supabase.table("users").update({"password_hash": password_hash}).eq("email", email).execute()
    return response.data[0] if response.data else None

#records a login attempt via the record_login_attempt Postgres function, which
#increments/resets the counter and sets locked_until in one atomic update.
#returns {"failed_login_attempts": int, "locked_until": str | None}.
def record_login_attempt(user_id: int, success: bool, max_attempts: int, lock_minutes: int):
    response = supabase.rpc("record_login_attempt", {
        "p_user_id": user_id,
        "p_success": success,
        "p_max_attempts": max_attempts,
        "p_lock_minutes": lock_minutes,
    }).execute()
    return response.data[0] if response.data else None


def _escape_filter_value(value: str) -> str:
    # Supabase's .or_ filters use a string expression, so escape its delimiters.
    return value.replace("\\", "\\\\").replace('"', '\\"')


#admins manage their own school's users plus unassigned ones (school is null),
#so they can bring new accounts into their school. school_id is an int from the
#caller's own row, never from the request.
def fetch_users_page(school_id: int, page: int, search: str = "", role: str | None = None):
    page_size = 25
    school_id = int(school_id)
    school_scope = f"or(school.eq.{school_id},school.is.null)"
    query = (
        supabase.table("users")
        .select(PUBLIC_USER_COLUMNS, count="exact")
        .order("id")
    )
    if role:
        query = query.eq("role", role)
    if not search:
        query = query.or_(f"school.eq.{school_id},school.is.null")
    if search:
        search_filters = [
            f'{field}.ilike."%{_escape_filter_value(search)}%"'
            for field in ("first_name", "last_name", "email", "role")
        ]
        search_terms = search.split()
        if len(search_terms) > 1:
            # Match both "First Last" and "Last First" name orderings.
            name_matches = (
                (search_terms[0], " ".join(search_terms[1:])),
                (" ".join(search_terms[:-1]), search_terms[-1]),
            )
            search_filters.extend(
                "and("
                f'first_name.ilike."%{_escape_filter_value(first)}%",'
                f'last_name.ilike."%{_escape_filter_value(last)}%"'
                ")"
                for first, last in name_matches
            )
        if search.isdigit():
            search_filters.append(f"school.eq.{int(search)}")
        #one logical tree so the school scope is ANDed with the search terms
        query = query.or_(f"and({school_scope},or({','.join(search_filters)}))")

    offset = (page - 1) * page_size
    response = query.range(offset, offset + page_size - 1).execute()
    return {
        "users": response.data,
        "total": response.count or 0,
        "page_size": page_size,
    }

def update_user(user_id, updates: dict):
    response = (
        supabase.table("users")
        .update(updates)
        .eq("id", user_id)
        .select(PUBLIC_USER_COLUMNS)
        .execute()
    )
    return response.data[0] if response.data else None

################################## STUDENT FUNCTIONS ########################################
def _add_student_user_names(students):
    user_ids = {
        str(student[field])
        for student in students
        for field in ("teacher", "interventionist")
        if student.get(field)
    }
    if not user_ids:
        return students

    users_response = (
        supabase.table("users")
        .select("public_id, first_name, last_name")
        .in_("public_id", list(user_ids))
        .execute()
    )
    user_names = {
        str(user["public_id"]): " ".join(
            part for part in (user.get("first_name"), user.get("last_name")) if part
        )
        for user in users_response.data
    }

    return [
        {
            **student,
            "teacher_name": user_names.get(str(student.get("teacher"))),
            "interventionist_name": user_names.get(
                str(student.get("interventionist"))
            ),
        }
        for student in students
    ]


def _add_student_group_names(students, school_id: int | None = None):
    if not students:
        return students

    student_ids = [student["id"] for student in students]
    school_ids = sorted({
        student.get("school")
        for student in students
        if student.get("school") is not None
    })
    if school_id is not None:
        school_ids = [school_id]
    if not school_ids:
        return [{**student, "group_names": []} for student in students]

    groups_response = (
        supabase.table("session_groups")
        .select("id, name")
        .in_("school", school_ids)
        .execute()
    )
    group_names_by_id = {
        group["id"]: group["name"]
        for group in (groups_response.data or [])
        if group.get("name")
    }
    if not group_names_by_id:
        return [{**student, "group_names": []} for student in students]

    memberships_response = (
        supabase.table("session_group_members")
        .select("student_id, group_id")
        .in_("student_id", student_ids)
        .in_("group_id", list(group_names_by_id))
        .execute()
    )
    names_by_student_id = {str(student_id): [] for student_id in student_ids}
    for membership in memberships_response.data or []:
        student_key = str(membership["student_id"])
        group_name = group_names_by_id.get(membership["group_id"])
        if group_name and student_key in names_by_student_id:
            names_by_student_id[student_key].append(group_name)

    return [
        {
            **student,
            "group_names": sorted(
                names_by_student_id[str(student["id"])],
                key=str.casefold,
            ),
        }
        for student in students
    ]


#student_subject_averages column -> subject name shown in the UI
SUBJECT_NAMES = {
    "math": "Math",
    "english": "English",
    "social_studies": "Social Studies",
    "science": "Science",
    "art": "Art",
    "p_e": "P.E.",
}

#builds each student's "scores" ({subject: average grade}) from the
#student_subject_averages view. subjects with no average (null) are left out.
def _add_assignment_grades(students):
    if not students:
        return students

    average_response = (
        supabase.table("student_subject_averages")
        .select("student_id, " + ", ".join(SUBJECT_NAMES))
        .in_("student_id", [student["id"] for student in students])
        .execute()
    )
    grades_by_student = {
        str(average["student_id"]): {
            subject: average[column]
            for column, subject in SUBJECT_NAMES.items()
            if average.get(column) is not None
        }
        for average in average_response.data
    }

    return [
        {
            **student,
            "scores": grades_by_student.get(str(student["id"]), {}),
        }
        for student in students
    ]


def fetch_students(
    school_id: int | None = None,
    needs_interventions_only: bool = False,
):
    query = supabase.table("students").select("*")
    if school_id is not None:
        query = query.eq("school", school_id)
    if needs_interventions_only:
        query = query.eq("needs_interventions", True)
    response = query.execute()
    students = _add_assignment_grades(_add_student_user_names(response.data))
    return _add_student_group_names(students, school_id)

def fetch_student_name(student_id):
    response = (
        supabase.table("students")
        .select("first_name, last_name")
        .eq("id", student_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None

def fetch_user_school_by_public_id(public_id: str):
    response = (
        supabase.table("users")
        .select("school")
        .eq("public_id", public_id)
        .limit(1)
        .execute()
    )
    return response.data[0]["school"] if response.data else None

def fetch_user_role_and_school_by_public_id(public_id: str):
    response = (
        supabase.table("users")
        .select("role, school")
        .eq("public_id", public_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None

def fetch_unassigned_students(
    school_id: int,
    needs_interventions_only: bool = False,
):
    query = (
        supabase.table("students")
        .select("*")
        .eq("school", school_id)
        .is_("interventionist", "null")
    )
    if needs_interventions_only:
        query = query.eq("needs_interventions", True)
    response = query.execute()
    students = _add_assignment_grades(_add_student_user_names(response.data))
    return _add_student_group_names(students, school_id)

def assign_student_to_interventionist(
    student_id: int,
    interventionist_id: str,
    school_id: int,
):
    interventionist = (
        supabase.table("users")
        .select("public_id")
        .eq("public_id", interventionist_id)
        .eq("role", "interventionist")
        .eq("school", school_id)
        .limit(1)
        .execute()
    )
    if not interventionist.data:
        raise ValueError("Interventionist not found.")

    response = (
        supabase.table("students")
        .update({"interventionist": interventionist_id})
        .eq("id", student_id)
        .eq("school", school_id)
        .is_("interventionist", "null")
        .eq("needs_interventions", True)
        .select("*")
        .execute()
    )
    if not response.data:
        return None
    students = _add_assignment_grades(_add_student_user_names(response.data))
    return _add_student_group_names(students, school_id)[0]


def update_student_profile(student_id: int, school_id: int, updates: dict):
    response = (
        supabase.table("students")
        .update(updates)
        .eq("id", student_id)
        .eq("school", school_id)
        .select("*")
        .execute()
    )
    if not response.data:
        return None
    students = _add_assignment_grades(_add_student_user_names(response.data))
    return _add_student_group_names(students, school_id)[0]


def create_state_test_score(
    student: int,
    test_name: str,
    grade: int,
    year_taken: int,
    school_id: int | None = None,
):
    student_query = (
        supabase.table("students")
        .select("id")
        .eq("id", student)
    )
    if school_id is not None:
        student_query = student_query.eq("school", school_id)
    if not student_query.limit(1).execute().data:
        return None

    response = (
        supabase.table("state_test_scoring")
        .insert({
            "student": student,
            "test_name": test_name,
            "grade": grade,
            "year_taken": year_taken,
        })
        .select("*")
        .execute()
    )
    return response.data[0] if response.data else None


def update_state_test_score(
    score_id: int,
    test_name: str,
    grade: int,
    year_taken: int,
    school_id: int | None = None,
):
    score_response = (
        supabase.table("state_test_scoring")
        .select("student")
        .eq("id", score_id)
        .limit(1)
        .execute()
    )
    if not score_response.data:
        return None

    student_id = score_response.data[0]["student"]
    student_query = (
        supabase.table("students")
        .select("id")
        .eq("id", student_id)
    )
    if school_id is not None:
        student_query = student_query.eq("school", school_id)
    if not student_query.limit(1).execute().data:
        return None

    response = (
        supabase.table("state_test_scoring")
        .update({
            "test_name": test_name,
            "grade": grade,
            "year_taken": year_taken,
        })
        .eq("id", score_id)
        .eq("student", student_id)
        .select("*")
        .execute()
    )
    return response.data[0] if response.data else None


def delete_state_test_score(score_id: int, school_id: int | None = None):
    score_response = (
        supabase.table("state_test_scoring")
        .select("student")
        .eq("id", score_id)
        .limit(1)
        .execute()
    )
    if not score_response.data:
        return None

    student_id = score_response.data[0]["student"]
    student_query = (
        supabase.table("students")
        .select("id")
        .eq("id", student_id)
    )
    if school_id is not None:
        student_query = student_query.eq("school", school_id)
    if not student_query.limit(1).execute().data:
        return None

    response = (
        supabase.table("state_test_scoring")
        .delete()
        .eq("id", score_id)
        .eq("student", student_id)
        .select("id")
        .execute()
    )
    return response.data[0] if response.data else None


def fetch_state_test_scores(student: int, school_id: int | None = None):
    student_query = (
        supabase.table("students")
        .select("id")
        .eq("id", student)
    )
    if school_id is not None:
        student_query = student_query.eq("school", school_id)
    if not student_query.limit(1).execute().data:
        return None

    response = (
        supabase.table("state_test_scoring")
        .select("*")
        .eq("student", student)
        .order("year_taken", desc=True)
        .order("test_name")
        .execute()
    )
    return response.data


def fetch_state_test_score_student(score_id: int):
    response = (
        supabase.table("state_test_scoring")
        .select("student")
        .eq("id", score_id)
        .limit(1)
        .execute()
    )
    return response.data[0]["student"] if response.data else None


def create_student(
    first_name: str,
    last_name: str,
    grade_level: int | None = None,
    teacher: str | None = None,
    interventionist: str | None = None,
    school: int | None = None,
    profile_api_link: str | None = None,
):
    student = {
        "first_name": first_name,
        "last_name": last_name,
        "grade_level": grade_level,
        "teacher": teacher,
        "interventionist": interventionist,
        "school": school,
        "profile_api_link": profile_api_link,
    }
    response = (
        supabase.table("students")
        .insert(student)
        .select("*")
        .execute()
    )
    if not response.data:
        raise RuntimeError("Student insert returned no row.")
    return response.data[0]

STUDENT_GOAL_SUBJECTS = (
    "math",
    "english",
    "social_studies",
    "science",
    "art",
    "p_e",
)


def _fetch_student_public_id(student_id: int):
    response = (
        supabase.table("students")
        .select("public_id")
        .eq("id", student_id)
        .limit(1)
        .execute()
    )
    return response.data[0]["public_id"] if response.data else None


def create_student_goals(student_id: int, goals: dict):
    student_public_id = _fetch_student_public_id(student_id)
    if student_public_id is None:
        raise ValueError("Student not found.")

    subject_goals = {
        subject: goals.get(subject)
        for subject in STUDENT_GOAL_SUBJECTS
    }
    response = (
        supabase.table("student-subject-goals")
        .insert({"student_id": student_public_id, **subject_goals})
        .select("*")
        .execute()
    )
    if not response.data:
        raise RuntimeError("Student goals insert returned no row.")
    return {
        "goals": {
            subject: response.data[0].get(subject)
            for subject in STUDENT_GOAL_SUBJECTS
        }
    }


def update_student_goals(student_id: int, goals: dict):
    student_public_id = _fetch_student_public_id(student_id)
    if student_public_id is None:
        return None

    subject_goals = {
        subject: goals.get(subject)
        for subject in STUDENT_GOAL_SUBJECTS
    }
    response = (
        supabase.table("student-subject-goals")
        .update(subject_goals)
        .eq("student_id", student_public_id)
        .select("*")
        .execute()
    )
    if not response.data:
        return None
    return {
        "goals": {
            subject: response.data[0].get(subject)
            for subject in STUDENT_GOAL_SUBJECTS
        }
    }


def fetch_student_goals(student_id: int):
    student_public_id = _fetch_student_public_id(student_id)
    if student_public_id is None:
        return None

    response = (
        supabase.table("student-subject-goals")
        .select("*")
        .eq("student_id", student_public_id)
        .limit(1)
        .execute()
    )
    if not response.data:
        return None
    return {
        "goals": {
            subject: response.data[0].get(subject)
            for subject in STUDENT_GOAL_SUBJECTS
        }
    }

################################# TEACHER FUNCTIONS ########################################
#columns safe to return for other users; never includes password_hash or
#lockout state.
def fetch_teachers(school_id: int | None = None):
    query = supabase.table("users").select(PUBLIC_USER_COLUMNS).eq("role", "teacher")
    if school_id is not None:
        query = query.eq("school", school_id)
    response = query.execute()
    return response.data



################################ INTERVENTIONIST FUNCTIONS ########################################
def fetch_interventionists(school_id: int | None = None):
    query = (
        supabase.table("users")
        .select("id, public_id, first_name, last_name, email")
        .eq("role", "interventionist")
    )
    if school_id is not None:
        query = query.eq("school", school_id)
    response = query.execute()
    return response.data

def fetch_interventionist_students(interventionist_id: str, school_id: int | None = None):
    return fetch_assigned_students(interventionist_id, "interventionist", school_id)


#owner_column is the students column linking a student to the user:
#"teacher" for teachers, "interventionist" for interventionists.
def fetch_assigned_students(
    owner_id: str,
    owner_column: str,
    school_id: int | None = None,
):
    if owner_column not in {"teacher", "interventionist"}:
        raise ValueError(f"Unsupported student owner column: {owner_column}")
    query = (
        supabase.table("students")
        .select("*")
        .eq(owner_column, owner_id)
    )
    if school_id is not None:
        query = query.eq("school", school_id)
    if owner_column == "interventionist":
        query = query.eq("needs_interventions", True)
    response = query.execute()
    students = _add_assignment_grades(_add_student_user_names(response.data))
    return _add_student_group_names(students, school_id)


################################ ADMIN FUNCTIONS ########################################
def fetch_admins(school_id: int):
    response = (
        supabase.table("users")
        .select(PUBLIC_USER_COLUMNS)
        .eq("role", "admin")
        .eq("school", school_id)
        .execute()
    )
    return response.data



########################### SCHOOL FUNCTIONS #######################################33
def fetch_schools():
    response = supabase.table("schools").select("*").execute()
    return response.data

def fetch_user_school(user_id):
    response = supabase.table("users").select("school").eq("id", user_id).execute()
    return response.data[0]["school"] if response.data else None

def fetch_school_name(school_id):
    response = supabase.table("schools").select("school_name").eq("school_id", school_id).execute()
    return response.data[0]["school_name"] if response.data else None


def fetch_school_logo_api(school_id):
    response = (
        supabase.table("schools")
        .select("school_logo_api")
        .eq("school_id", school_id)
        .limit(1)
        .execute()
    )
    return response.data[0]["school_logo_api"] if response.data else None


def save_school_logo_api(school_id, logo_api):
    response = (
        supabase.table("schools")
        .update({"school_logo_api": logo_api})
        .eq("school_id", school_id)
        .select("school_logo_api")
        .execute()
    )
    if not response.data:
        raise RuntimeError("The school logo could not be saved.")
    return response.data[0]["school_logo_api"]


def fetch_school_theme(school_id):
    response = (
        supabase.table("themes")
        .select("*")
        .eq("school_id", school_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


def save_school_theme(school_id, colors):
    theme_values = {
        "color_primary": colors[0],
        "color_secondary": colors[1],
        "color_tertiary": colors[2],
    }
    existing_theme = fetch_school_theme(school_id)
    if existing_theme:
        response = (
            supabase.table("themes")
            .update(theme_values)
            .eq("id", existing_theme["id"])
            .select("*")
            .execute()
        )
    else:
        response = (
            supabase.table("themes")
            .insert({"school_id": school_id, **theme_values})
            .select("*")
            .execute()
        )
    if not response.data:
        raise RuntimeError("The school theme could not be saved.")
    return response.data[0]


########################### NOTES FUNCTIONS #######################################

def fetch_notes_from_user(public_id):
    response = supabase.table("notes").select("*").eq("created_by", public_id).execute()
    return response.data

def fetch_notes_for_student(student_id):
    response = (supabase.table("notes").select("*").eq("student_id", student_id).order("date", desc=True).execute())
    return response.data


def fetch_notes_for_session(session_id):
    response = (
        supabase.table("notes")
        .select("*")
        .eq("session_id", session_id)
        .order("date", desc=True)
        .execute()
    )
    return response.data


def fetch_note_for_author(note_id, author_id):
    response = (
        supabase.table("notes")
        .select("id, student_id")
        .eq("id", note_id)
        .eq("created_by", author_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


def create_note(student_id, created_by, text, is_private=False, session_id=None):
    payload = {
        "student_id": student_id,
        "created_by": created_by,
        "text": text,
        "privateNote": is_private,
    }
    if session_id is not None:
        payload["session_id"] = session_id
    response = supabase.table("notes").insert(payload).execute()
    return response.data[0] if response.data else None

def edit_text(note_id, new_text, user_id):
    response = supabase.table("notes").update({"text": new_text}).eq("id", note_id).eq("created_by", user_id).execute()
    return response.data

def delete_note(note_id, user_id):
    response = (
        supabase.table("notes")
        .delete()
        .eq("id", note_id)
        .eq("created_by", user_id)
        .execute()
    )
    return bool(response.data)


########################### HEALTH CHECK FUNCTIONS #######################################
#these use the shared service_role client above. health_checks has RLS on with no
#policies, so service_role is the only key that can read or write it. They only
#ever touch health_checks, never student or user tables.

HEALTH_CHECK_COLUMNS = "service, check_type, status, latency_ms, details, checked_at"

#cheapest possible round trip, used by the public /health endpoint
def ping_database():
    supabase.table("health_checks").select("id").limit(1).execute()
    return True

def insert_health_checks(rows: list[dict]):
    if rows:
        supabase.table("health_checks").insert(rows).execute()

def delete_health_checks_before(cutoff_iso: str):
    supabase.table("health_checks").delete().lt("checked_at", cutoff_iso).execute()

def fetch_health_history(service: str, since_iso: str, limit: int = 500):
    response = (
        supabase.table("health_checks")
        .select(HEALTH_CHECK_COLUMNS)
        .eq("service", service)
        .gte("checked_at", since_iso)
        .order("checked_at", desc=True)
        .limit(limit)
        .execute()
    )
    return response.data

def fetch_health_events(since_iso: str, limit: int = 20):
    response = (
        supabase.table("health_checks")
        .select(HEALTH_CHECK_COLUMNS)
        .neq("status", "ok")
        .gte("checked_at", since_iso)
        .order("checked_at", desc=True)
        .limit(limit)
        .execute()
    )
    return response.data


############################# ASSIGNMENT FUNCTIONS #######################################

#student_assignments stores the subject in "class" and the name in "Assignment".
#the API uses subject/assignment, so these map between the two shapes.
#subject values are the class codes (math, english, social_studies, science, art, p_e).
ASSIGNMENT_COLUMNS = {"subject": "class", "assignment": "Assignment"}

def _to_assignment_row(data: dict):
    return {ASSIGNMENT_COLUMNS.get(key, key): value for key, value in data.items()}

def _from_assignment_row(row: dict):
    api_names = {column: key for key, column in ASSIGNMENT_COLUMNS.items()}
    return {api_names.get(key, key): value for key, value in row.items()}

#fetches all assignments for a given student, ordered by created_at descending.
def fetch_assignments_for_student(student_id: int):
    response = (
        supabase.table("student_assignments")
        .select("*")
        .eq("student_id", student_id)
        .order("created_at", desc=True)
        .execute()
    )
    return [_from_assignment_row(row) for row in response.data]

#fetches all assignments for a given student, in a given subject, ordered by created_at descending.
def fetch_assignments_for_student_subject(student_id: int, subject: str):
    response = (
        supabase.table("student_assignments")
        .select("*")
        .eq("student_id", student_id)
        .eq("class", subject)
        .order("created_at", desc=True)
        .execute()
    )
    return [_from_assignment_row(row) for row in response.data]

#fetches a student's assignments created on/after start_iso and before end_iso,
#optionally limited to one subject, ordered by created_at descending.
#either bound may be None to leave that side of the range open.
def fetch_assignments_for_student_in_range(student_id: int, start_iso: str | None = None, end_iso: str | None = None, subject: str | None = None):
    query = supabase.table("student_assignments").select("*").eq("student_id", student_id)
    if start_iso:
        query = query.gte("created_at", start_iso)
    if end_iso:
        query = query.lt("created_at", end_iso)
    if subject:
        query = query.eq("class", subject)
    response = query.order("created_at", desc=True).execute()
    return [_from_assignment_row(row) for row in response.data]

#Inserts a new assignment for a student. Expects a dictionary with keys:
#student_id, subject, assignment (name), and grade. Returns the inserted row.
def create_assignment(assignment_data: dict):
    response = (
        supabase.table("student_assignments")
        .insert(_to_assignment_row(assignment_data))
        .select("*")
        .execute()
    )
    return _from_assignment_row(response.data[0]) if response.data else None

#Updates an existing assignment. Expects the assignment ID and a dictionary of fields to update. Returns the updated row.
def update_assignment(assignment_id: str, updates: dict):
    response = (
        supabase.table("student_assignments")
        .update(_to_assignment_row(updates))
        .eq("id", assignment_id)
        .select("*")
        .execute()
    )
    return _from_assignment_row(response.data[0]) if response.data else None

#fetches a single assignment by ID, or None if it doesn't exist.
def fetch_assignment(assignment_id: str):
    response = supabase.table("student_assignments").select("*").eq("id", assignment_id).limit(1).execute()
    return _from_assignment_row(response.data[0]) if response.data else None

#deletes an assignment by ID. Returns True if a row was removed.
def delete_assignment(assignment_id: str):
    response = (
        supabase.table("student_assignments")
        .delete()
        .eq("id", assignment_id)
        .select("id")
        .execute()
    )
    return bool(response.data)

#returns who a student is assigned to ({"school", "teacher", "interventionist"}),
#or None if the student doesn't exist. Used to scope access to a student's records.
def fetch_student_ownership(student_id: int):
    response = (
        supabase.table("students")
        .select("school, teacher, interventionist, needs_interventions")
        .eq("id", student_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


def fetch_student_ids_needing_interventions(school_id: int) -> set[int]:
    response = (
        supabase.table("students")
        .select("id")
        .eq("school", school_id)
        .eq("needs_interventions", True)
        .execute()
    )
    return {student["id"] for student in response.data or []}

############################### SESSION FUNCTIONS ######################################

def _to_session_row(data: dict):
    row = dict(data)
    if "id" in row:
        row["event_id"] = row.pop("id")
    if "event_id" not in row:
        raise ValueError("A calendar event ID is required to create a session.")
    if "focus" in row:
        row["session_details"] = row.pop("focus")
    if "duration_minutes" in row:
        row["duration"] = row.pop("duration_minutes")
    if "scheduled_at" in row:
        row["scheduled_time"] = row.pop("scheduled_at")
    return row


def _from_session_row(row: dict):
    session = dict(row)
    if "event_id" in session:
        session["id"] = session.pop("event_id")
    if "session_details" in session:
        session["focus"] = session.pop("session_details")
    if "duration" in session:
        session["duration_minutes"] = session.pop("duration")
    if "scheduled_time" in session:
        session["scheduled_at"] = session.pop("scheduled_time")
    return session


def _attach_session_recurrences(sessions: list[dict]):
    if not sessions:
        return sessions

    events_response = (
        supabase.table("calendar_events")
        .select("id, recurrence_id")
        .in_("id", [session["id"] for session in sessions])
        .execute()
    )
    recurrence_by_event = {
        event["id"]: event.get("recurrence_id")
        for event in (events_response.data or [])
    }
    recurrence_ids = list({
        recurrence_id
        for recurrence_id in recurrence_by_event.values()
        if recurrence_id is not None
    })
    recurrence_response = (
        supabase.table("event_recurrence")
        .select("id, weekdays, every_n_weeks, ends_on")
        .in_("id", recurrence_ids)
        .execute()
    ) if recurrence_ids else None
    recurrence_by_id = {
        recurrence["id"]: recurrence
        for recurrence in (recurrence_response.data if recurrence_response else [])
    }
    for session in sessions:
        recurrence_id = recurrence_by_event.get(session["id"])
        session["recurrence"] = recurrence_by_id.get(recurrence_id)
    return sessions


def fetch_sessions_for_student(student_id: int):
    response = (
        supabase.table("session_details")
        .select("*")
        .eq("student_id", student_id)
        .execute()
    )
    return _attach_session_recurrences(
        [_from_session_row(row) for row in (response.data or [])]
    )


def create_session(session_data: dict):
    response = (
        supabase.table("session_details")
        .insert(_to_session_row(session_data))
        .select("*")
        .execute()
    )
    return _attach_session_recurrences(
        [_from_session_row(response.data[0])]
    )[0] if response.data else None


def fetch_session(session_id: int):
    response = (
        supabase.table("session_details")
        .select("*")
        .eq("event_id", session_id)
        .limit(1)
        .execute()
    )
    return _from_session_row(response.data[0]) if response.data else None


def update_session_details(session_id: int, updates: dict):
    row_updates = _to_session_row({"event_id": session_id, **updates})
    row_updates.pop("event_id")
    response = (
        supabase.table("session_details")
        .update(row_updates)
        .eq("event_id", session_id)
        .select("*")
        .execute()
    )
    return _from_session_row(response.data[0]) if response.data else None


def update_session_status(session_id: int, status: str):
    response = (
        supabase.table("session_details")
        .update({"status": status})
        .eq("event_id", session_id)
        .select("*")
        .execute()
    )
    return _from_session_row(response.data[0]) if response.data else None

######################################## CALENDAR ENDPOINTS ########################################

def fetch_calendar_invitees(
    school_id: int,
    needs_interventions_only: bool = False,
):
    users_response = (
        supabase.table("users")
        .select("public_id, first_name, last_name, role")
        .eq("school", school_id)
        .order("first_name")
        .execute()
    )
    students_query = (
        supabase.table("students")
        .select("id, first_name, last_name, grade_level, profile_api_link")
        .eq("school", school_id)
        .order("first_name")
    )
    if needs_interventions_only:
        students_query = students_query.eq("needs_interventions", True)
    students_response = students_query.execute()
    return {
        "users": users_response.data,
        "students": students_response.data,
    }


def fetch_calendar_events(
    school_id: int,
    range_start: str,
    range_end: str,
    user_public_id: str,
    attendee_user_id: str | None = None,
    attendee_student_id: int | None = None,
    attendee_user_ids: set[str] | None = None,
    attendee_student_ids: set[int] | None = None,
    session_group_ids: set[int] | None = None,
    allowed_student_ids: set[int] | None = None,
):
    if session_group_ids is not None and not session_group_ids:
        return []

    single_events_query = (
        supabase.table("calendar_events")
        .select("*")
        .eq("school", school_id)
        .is_("recurrence_id", "null")
        .lt("starts_at", range_end)
        .gt("ends_at", range_start)
    )
    recurring_events_query = (
        supabase.table("calendar_events")
        .select("*")
        .eq("school", school_id)
        .not_.is_("recurrence_id", "null")
        .lt("starts_at", range_end)
    )
    if session_group_ids is not None:
        single_events_query = single_events_query.in_(
            "session_group_id", list(session_group_ids)
        )
        recurring_events_query = recurring_events_query.in_(
            "session_group_id", list(session_group_ids)
        )
    single_events_response = single_events_query.order("starts_at").execute()
    recurring_events_response = recurring_events_query.order("starts_at").execute()
    requested_start = datetime.fromisoformat(range_start)
    requested_end = datetime.fromisoformat(range_end)
    events = [*single_events_response.data, *recurring_events_response.data]
    if not events:
        return []

    event_ids = [event["id"] for event in events]
    participants_response = (
        supabase.table("event_participants")
        .select("event_id, user_id, student_id, attendance")
        .in_("event_id", event_ids)
        .execute()
    )
    participant_rows = participants_response.data
    target_user_ids = set(attendee_user_ids or ())
    target_student_ids = set(attendee_student_ids or ())
    if attendee_user_id is not None:
        target_user_ids.add(str(attendee_user_id))
    if attendee_student_id is not None:
        target_student_ids.add(attendee_student_id)
    if session_group_ids is None:
        if target_user_ids or target_student_ids:
            attending_event_ids = {
                row["event_id"]
                for row in participant_rows
                if (
                    row.get("user_id") is not None
                    and str(row["user_id"]) in target_user_ids
                )
                or (
                    row.get("student_id") is not None
                    and row["student_id"] in target_student_ids
                )
            }
            attending_event_ids.update(
                event["id"]
                for event in events
                if event.get("regarding_student") in target_student_ids
            )
            events = [
                event
                for event in events
                if (
                    event.get("organizer") is not None
                    and str(event["organizer"]) in target_user_ids
                )
                or event["id"] in attending_event_ids
            ]
        else:
            attending_event_ids = {
                row["event_id"]
                for row in participant_rows
                if str(row.get("user_id")) == str(user_public_id)
            }
            events = [
                event
                for event in events
                if str(event.get("organizer")) == str(user_public_id)
                or event["id"] in attending_event_ids
            ]
    if not events:
        return []

    event_ids = [event["id"] for event in events]
    relevant_event_ids = set(event_ids)
    participant_rows = [
        row for row in participant_rows if row["event_id"] in relevant_event_ids
    ]
    user_ids = list({
        str(row["user_id"])
        for row in participant_rows
        if row.get("user_id")
    } | {
        str(event["organizer"])
        for event in events
        if event.get("organizer")
    })
    student_ids = list({
        row["student_id"]
        for row in participant_rows
        if row.get("student_id") is not None
    } | {
        event["regarding_student"]
        for event in events
        if event.get("regarding_student") is not None
    })
    users_response = (
        supabase.table("users")
        .select("public_id, first_name, last_name")
        .eq("school", school_id)
        .in_("public_id", user_ids)
        .execute()
    ) if user_ids else None
    students_response = (
        supabase.table("students")
        .select("id, first_name, last_name")
        .eq("school", school_id)
        .in_("id", student_ids)
        .execute()
    ) if student_ids else None
    user_names = {
        str(user["public_id"]): " ".join(
            part for part in (user.get("first_name"), user.get("last_name")) if part
        )
        for user in (users_response.data if users_response else [])
    }
    student_names = {
        student["id"]: " ".join(
            part for part in (student.get("first_name"), student.get("last_name")) if part
        )
        for student in (students_response.data if students_response else [])
    }
    recurrence_ids = list({
        event["recurrence_id"]
        for event in events
        if event.get("recurrence_id") is not None
    })
    recurrences_response = (
        supabase.table("event_recurrence")
        .select("id, weekdays, every_n_weeks, ends_on")
        .in_("id", recurrence_ids)
        .execute()
    ) if recurrence_ids else None
    recurrences = {
        recurrence["id"]: recurrence
        for recurrence in (recurrences_response.data if recurrences_response else [])
    }

    participants_by_event = {}
    for participant in participant_rows:
        user_id = participant.get("user_id")
        student_id = participant.get("student_id")
        name = user_names.get(str(user_id)) if user_id else student_names.get(student_id)
        if not name:
            continue
        participants_by_event.setdefault(participant["event_id"], []).append({
            "user_id": user_id,
            "student_id": student_id,
            "name": name,
            "attendance": participant.get("attendance"),
        })

    result = []
    for event in events:
        event_record = {
            **event,
            "participants": participants_by_event.get(event["id"], []),
            "organizer_name": user_names.get(str(event.get("organizer"))),
            "regarding_student_name": student_names.get(event.get("regarding_student")),
            "recurrence": recurrences.get(event.get("recurrence_id")),
        }
        recurrence = event_record["recurrence"]
        if recurrence is None:
            result.append(event_record)
            continue

        starts_at = datetime.fromisoformat(event["starts_at"])
        ends_at = datetime.fromisoformat(event["ends_at"])
        duration = ends_at - starts_at
        local_range_start = requested_start.astimezone(starts_at.tzinfo).date()
        local_range_end = requested_end.astimezone(starts_at.tzinfo).date()
        first_date = max(starts_at.date(), local_range_start)
        last_date = min(
            local_range_end,
            date.fromisoformat(recurrence["ends_on"]) + timedelta(days=1)
            if recurrence.get("ends_on")
            else local_range_end,
        )
        weekdays = set(recurrence.get("weekdays") or [])
        every_n_weeks = max(1, recurrence.get("every_n_weeks") or 1)
        first_week = starts_at.date() - timedelta(days=starts_at.weekday())
        occurrence_date = first_date
        while occurrence_date < last_date:
            week_number = (occurrence_date - first_week).days // 7
            if (
                occurrence_date.weekday() in weekdays
                and week_number >= 0
                and week_number % every_n_weeks == 0
            ):
                occurrence_start = datetime.combine(
                    occurrence_date,
                    starts_at.timetz().replace(tzinfo=None),
                    tzinfo=starts_at.tzinfo,
                )
                occurrence_end = occurrence_start + duration
                if occurrence_end > requested_start:
                    result.append({
                        **event_record,
                        "series_starts_at": starts_at.isoformat(),
                        "series_ends_at": ends_at.isoformat(),
                        "starts_at": occurrence_start.isoformat(),
                        "ends_at": occurrence_end.isoformat(),
                    })
            occurrence_date += timedelta(days=1)

    if allowed_student_ids is not None:
        result = [
            {
                **event,
                "participants": [
                    participant
                    for participant in event["participants"]
                    if participant.get("student_id") is None
                    or participant["student_id"] in allowed_student_ids
                ],
            }
            for event in result
            if event.get("regarding_student") is None
            or event["regarding_student"] in allowed_student_ids
        ]
    return sorted(result, key=lambda event: event["starts_at"])


def create_calendar_event(event_data: dict):
    response = (
        supabase.table("calendar_events")
        .insert(event_data)
        .select("*")
        .execute()
    )
    return response.data[0] if response.data else None


def create_calendar_recurrence(recurrence_data: dict):
    response = (
        supabase.table("event_recurrence")
        .insert(recurrence_data)
        .select("*")
        .execute()
    )
    return response.data[0] if response.data else None


def delete_calendar_recurrence(recurrence_id: int):
    response = (
        supabase.table("event_recurrence")
        .delete()
        .eq("id", recurrence_id)
        .select("id")
        .execute()
    )
    return bool(response.data)


def fetch_calendar_recurrence(recurrence_id: int):
    response = (
        supabase.table("event_recurrence")
        .select("*")
        .eq("id", recurrence_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


def update_calendar_recurrence(recurrence_id: int, updates: dict):
    response = (
        supabase.table("event_recurrence")
        .update(updates)
        .eq("id", recurrence_id)
        .select("*")
        .execute()
    )
    return response.data[0] if response.data else None


def create_calendar_event_participants(participants: list[dict]):
    if not participants:
        return []
    response = (
        supabase.table("event_participants")
        .insert(participants)
        .select("event_id, user_id, student_id, attendance")
        .execute()
    )
    return response.data


def fetch_calendar_event_participants(event_id: int):
    response = (
        supabase.table("event_participants")
        .select("event_id, user_id, student_id, attendance")
        .eq("event_id", event_id)
        .execute()
    )
    return response.data


def fetch_pending_event_invitations(user_public_id: str, school_id: int):
    """Events in the user's school they were invited to but have not answered.

    Events that have already finished (or recurring series whose last date has
    passed) are left out, as are events the user organizes themselves.
    """
    invitations_response = (
        supabase.table("event_participants")
        .select("event_id, attendance")
        .eq("user_id", user_public_id)
        .eq("attendance", "invited")
        .execute()
    )
    event_ids = list({row["event_id"] for row in (invitations_response.data or [])})
    if not event_ids:
        return []

    events_response = (
        supabase.table("calendar_events")
        .select("*")
        .eq("school", school_id)
        .in_("id", event_ids)
        .execute()
    )
    events = [
        event
        for event in (events_response.data or [])
        if str(event.get("organizer")) != str(user_public_id)
    ]
    if not events:
        return []

    recurrence_ids = list({
        event["recurrence_id"]
        for event in events
        if event.get("recurrence_id") is not None
    })
    recurrences_response = (
        supabase.table("event_recurrence")
        .select("id, weekdays, every_n_weeks, ends_on")
        .in_("id", recurrence_ids)
        .execute()
    ) if recurrence_ids else None
    recurrences = {
        recurrence["id"]: recurrence
        for recurrence in (recurrences_response.data if recurrences_response else [])
    }

    now = datetime.now(timezone.utc)
    upcoming = []
    for event in events:
        recurrence = recurrences.get(event.get("recurrence_id"))
        if recurrence is not None:
            ends_on = recurrence.get("ends_on")
            if ends_on and date.fromisoformat(ends_on) < now.date():
                continue
        elif datetime.fromisoformat(event["ends_at"]) <= now:
            continue
        upcoming.append({**event, "recurrence": recurrence})
    if not upcoming:
        return []

    organizer_ids = list({
        str(event["organizer"]) for event in upcoming if event.get("organizer")
    })
    organizers_response = (
        supabase.table("users")
        .select("public_id, first_name, last_name")
        .eq("school", school_id)
        .in_("public_id", organizer_ids)
        .execute()
    ) if organizer_ids else None
    organizer_names = {
        str(user["public_id"]): " ".join(
            part for part in (user.get("first_name"), user.get("last_name")) if part
        )
        for user in (organizers_response.data if organizers_response else [])
    }

    return sorted(
        (
            {
                "event_id": event["public_id"],
                "title": event.get("title"),
                "event_type": event.get("event_type"),
                "starts_at": event["starts_at"],
                "ends_at": event["ends_at"],
                "location": event.get("location"),
                "color": event.get("color"),
                "organizer": event.get("organizer"),
                "organizer_name": organizer_names.get(str(event.get("organizer"))),
                "recurrence": event["recurrence"],
                "attendance": "invited",
            }
            for event in upcoming
        ),
        key=lambda invitation: invitation["starts_at"],
    )


def fetch_event_participant(event_id: int, user_public_id: str):
    response = (
        supabase.table("event_participants")
        .select("event_id, user_id, student_id, attendance")
        .eq("event_id", event_id)
        .eq("user_id", user_public_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


def update_event_participant_attendance(
    event_id: int,
    user_public_id: str,
    attendance: str,
):
    response = (
        supabase.table("event_participants")
        .update({"attendance": attendance})
        .eq("event_id", event_id)
        .eq("user_id", user_public_id)
        .select("event_id, user_id, student_id, attendance")
        .execute()
    )
    return response.data[0] if response.data else None


def delete_calendar_event_participants(event_id: int):
    response = (
        supabase.table("event_participants")
        .delete()
        .eq("event_id", event_id)
        .select("event_id")
        .execute()
    )
    return len(response.data)


def fetch_calendar_event_by_id(event_id: int):
    response = (
        supabase.table("calendar_events")
        .select("*")
        .eq("id", event_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


def fetch_calendar_event(public_id: str):
    response = (
        supabase.table("calendar_events")
        .select("*")
        .eq("public_id", public_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


def fetch_calendar_events_for_series(
    series_id: str | None,
    recurrence_id: int | None,
    school_id: int,
    organizer_id: str | None = None,
):
    events = {}
    for column, value in (
        ("series_id", series_id),
        ("recurrence_id", recurrence_id),
    ):
        if value is None:
            continue
        query = (
            supabase.table("calendar_events")
            .select("*")
            .eq(column, value)
            .eq("school", school_id)
        )
        if organizer_id is not None:
            query = query.eq("organizer", organizer_id)
        response = query.execute()
        events.update({event["id"]: event for event in (response.data or [])})
    return list(events.values())


def update_calendar_event(
    public_id: str,
    school_id: int,
    updates: dict,
    organizer_id: str | None = None,
):
    query = (
        supabase.table("calendar_events")
        .update(updates)
        .eq("public_id", public_id)
        .eq("school", school_id)
    )
    if organizer_id is not None:
        query = query.eq("organizer", organizer_id)
    response = query.select("*").execute()
    return response.data[0] if response.data else None


def delete_calendar_event(
    public_id: str,
    school_id: int,
    organizer_id: str | None = None,
):
    query = (
        supabase.table("calendar_events")
        .delete()
        .eq("public_id", public_id)
        .eq("school", school_id)
    )
    if organizer_id is not None:
        query = query.eq("organizer", organizer_id)
    response = query.select("public_id").execute()
    return bool(response.data)



############################## NOTIFICATION FUNCTIONS ##################################

NOTIFICATION_COLUMNS = "id, public_id, user_id, school, type, event_id, actor, created_at, read_at"
MEETING_INVITE = "meeting_invite"


def create_meeting_invite_notifications(
    event: dict,
    user_public_ids: list[str],
    actor_public_id: str | None,
):
    """One unread "you were invited" notification per user for this event.

    Any older invite notification for the same user + event is replaced, so
    being removed and re-invited shows up as a fresh, unread notification.
    """
    user_ids = list(dict.fromkeys(str(user_id) for user_id in user_public_ids if user_id))
    if not user_ids:
        return []
    delete_meeting_invite_notifications(event["id"], user_ids)
    now = datetime.now(timezone.utc).isoformat()
    response = (
        supabase.table("notifications")
        .insert([
            {
                "public_id": str(uuid4()),
                "user_id": user_id,
                "school": event["school"],
                "type": MEETING_INVITE,
                "event_id": event["id"],
                "actor": str(actor_public_id) if actor_public_id else None,
                "created_at": now,
                "read_at": None,
            }
            for user_id in user_ids
        ])
        .select(NOTIFICATION_COLUMNS)
        .execute()
    )
    return response.data or []


def delete_meeting_invite_notifications(event_id: int, user_public_ids: list[str]):
    user_ids = [str(user_id) for user_id in user_public_ids if user_id]
    if not user_ids:
        return 0
    response = (
        supabase.table("notifications")
        .delete()
        .eq("event_id", event_id)
        .eq("type", MEETING_INVITE)
        .in_("user_id", user_ids)
        .select("id")
        .execute()
    )
    return len(response.data or [])


def delete_event_notifications(event_id: int):
    response = (
        supabase.table("notifications")
        .delete()
        .eq("event_id", event_id)
        .select("id")
        .execute()
    )
    return len(response.data or [])


def mark_meeting_invite_notification_read(event_id: int, user_public_id: str):
    response = (
        supabase.table("notifications")
        .update({"read_at": datetime.now(timezone.utc).isoformat()})
        .eq("event_id", event_id)
        .eq("user_id", user_public_id)
        .eq("type", MEETING_INVITE)
        .is_("read_at", "null")
        .select("id")
        .execute()
    )
    return len(response.data or [])


def count_unread_notifications(user_public_id: str, school_id: int) -> int:
    response = (
        supabase.table("notifications")
        .select("id", count="exact")
        .eq("user_id", user_public_id)
        .eq("school", school_id)
        .is_("read_at", "null")
        .execute()
    )
    if response.count is not None:
        return response.count
    return len(response.data or [])


def fetch_notifications(
    user_public_id: str,
    school_id: int,
    unread_only: bool = False,
    limit: int = 50,
):
    """The user's notifications, newest first, with the meeting details joined in.

    Notifications whose meeting no longer exists (or has moved to another
    school) are left out rather than shown half-empty.
    """
    query = (
        supabase.table("notifications")
        .select(NOTIFICATION_COLUMNS)
        .eq("user_id", user_public_id)
        .eq("school", school_id)
    )
    if unread_only:
        query = query.is_("read_at", "null")
    rows = query.order("created_at", desc=True).limit(limit).execute().data or []
    if not rows:
        return []

    event_ids = list({row["event_id"] for row in rows if row.get("event_id") is not None})
    events = {}
    attendance = {}
    if event_ids:
        events_response = (
            supabase.table("calendar_events")
            .select("id, public_id, title, event_type, starts_at, ends_at, location, color, organizer, recurrence_id")
            .eq("school", school_id)
            .in_("id", event_ids)
            .execute()
        )
        events = {event["id"]: event for event in (events_response.data or [])}
        participants_response = (
            supabase.table("event_participants")
            .select("event_id, attendance")
            .eq("user_id", user_public_id)
            .in_("event_id", event_ids)
            .execute()
        )
        attendance = {
            row["event_id"]: row.get("attendance")
            for row in (participants_response.data or [])
        }

    actor_ids = list({str(row["actor"]) for row in rows if row.get("actor")})
    actor_names = {}
    if actor_ids:
        actors_response = (
            supabase.table("users")
            .select("public_id, first_name, last_name")
            .in_("public_id", actor_ids)
            .execute()
        )
        actor_names = {
            str(actor["public_id"]): " ".join(
                part for part in (actor.get("first_name"), actor.get("last_name")) if part
            )
            for actor in (actors_response.data or [])
        }

    notifications = []
    for row in rows:
        event = events.get(row.get("event_id"))
        if row["type"] == MEETING_INVITE and event is None:
            continue
        actor_name = actor_names.get(str(row.get("actor"))) if row.get("actor") else None
        meeting_name = (event or {}).get("title") or "a meeting"
        notifications.append({
            "id": row["public_id"],
            "type": row["type"],
            "message": f"{actor_name or 'Someone'} invited you to {meeting_name}",
            "created_at": row["created_at"],
            "read_at": row.get("read_at"),
            "read": row.get("read_at") is not None,
            "actor": row.get("actor"),
            "actor_name": actor_name,
            "attendance": attendance.get(row.get("event_id")),
            "event": {
                "event_id": event["public_id"],
                "title": event.get("title"),
                "event_type": event.get("event_type"),
                "starts_at": event["starts_at"],
                "ends_at": event["ends_at"],
                "location": event.get("location"),
                "color": event.get("color"),
                "organizer": event.get("organizer"),
                "recurring": event.get("recurrence_id") is not None,
            } if event else None,
        })
    return notifications


def mark_notification_read(notification_public_id: str, user_public_id: str):
    """Marks one of the user's notifications read. None if it isn't theirs."""
    existing = (
        supabase.table("notifications")
        .select(NOTIFICATION_COLUMNS)
        .eq("public_id", notification_public_id)
        .eq("user_id", user_public_id)
        .limit(1)
        .execute()
    ).data
    if not existing:
        return None
    if existing[0].get("read_at"):
        return existing[0]
    response = (
        supabase.table("notifications")
        .update({"read_at": datetime.now(timezone.utc).isoformat()})
        .eq("public_id", notification_public_id)
        .eq("user_id", user_public_id)
        .select(NOTIFICATION_COLUMNS)
        .execute()
    )
    return response.data[0] if response.data else None


def mark_all_notifications_read(user_public_id: str, school_id: int) -> int:
    response = (
        supabase.table("notifications")
        .update({"read_at": datetime.now(timezone.utc).isoformat()})
        .eq("user_id", user_public_id)
        .eq("school", school_id)
        .is_("read_at", "null")
        .select("id")
        .execute()
    )
    return len(response.data or [])


################################ GROUPS FUNCTIONS #####################################

def fetch_groups(school_id: int | None = None):
    query = supabase.table("session_groups").select("*")
    if school_id is not None:
        query = query.eq("school", school_id)
    response = query.execute()
    return response.data


def fetch_group(group_id: int, school_id: int):
    response = (
        supabase.table("session_groups")
        .select("*")
        .eq("id", group_id)
        .eq("school", school_id)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


def fetch_group_student_ids(group_ids: list[int]) -> dict[int, list[int]]:
    if not group_ids:
        return {}
    response = (
        supabase.table("session_group_members")
        .select("group_id, student_id")
        .in_("group_id", group_ids)
        .execute()
    )
    student_ids_by_group: dict[int, list[int]] = {
        group_id: [] for group_id in group_ids
    }
    for membership in response.data:
        student_ids_by_group.setdefault(membership["group_id"], []).append(
            membership["student_id"]
        )
    return student_ids_by_group


def fetch_group_students(
    student_ids: list[int],
    school_id: int,
    needs_interventions_only: bool = False,
) -> dict[int, dict]:
    if not student_ids:
        return {}
    query = (
        supabase.table("students")
        .select("id, first_name, last_name, grade_level, profile_api_link")
        .eq("school", school_id)
        .in_("id", student_ids)
    )
    if needs_interventions_only:
        query = query.eq("needs_interventions", True)
    response = query.execute()
    return {student["id"]: student for student in (response.data or [])}


def create_groups(
    school_id: int,
    name: str,
    purpose: str,
    interventionist_id: str | None = None,
):
    group_data = {
        "school": school_id,
        "name": name,
        "purpose": purpose,
        "interventionist": interventionist_id,
    }
    response = (
        supabase.table("session_groups")
        .insert(group_data)
        .select("*")
        .execute()
    )
    return response.data[0] if response.data else None

def add_students_to_group( group_id: int, student_ids: list[int], added_by: str | None = None):
    if not student_ids:
        return []
    response = (
        supabase.table("session_group_members")
        .insert([{"group_id": group_id, "student_id": student_id, "added_by": added_by} for student_id in student_ids])
        .select("*")
        .execute()
    )
    return response.data if response.data else None

def replace_group_students(
    group_id: int,
    student_ids: list[int],
    added_by: str | None = None,
):
    existing_ids = fetch_group_student_ids([group_id]).get(group_id, [])
    existing_set = set(existing_ids)
    desired_set = set(student_ids)

    added_ids = desired_set - existing_set
    if added_ids:
        if not add_students_to_group(group_id, sorted(added_ids), added_by):
            raise RuntimeError("Unable to add students to the group.")

    removed_ids = existing_set - desired_set
    if removed_ids:
        (
            supabase.table("session_group_members")
            .delete()
            .eq("group_id", group_id)
            .in_("student_id", list(removed_ids))
            .execute()
        )

    return student_ids

def edit_group(group_id: int, school_id: int, updates: dict):
    response = (
        supabase.table("session_groups")
        .update(updates)
        .eq("id", group_id)
        .eq("school", school_id)
        .select("*")
        .execute()
    )
    return response.data[0] if response.data else None

def delete_group(group_id: int, school_id: int) -> bool:
    group = (
        supabase.table("session_groups")
        .select("id")
        .eq("id", group_id)
        .eq("school", school_id)
        .limit(1)
        .execute()
    )
    if not group.data:
        return False

    events_response = (
        supabase.table("calendar_events")
        .select("id, public_id, recurrence_id, school")
        .eq("session_group_id", group_id)
        .execute()
    )
    events = events_response.data or []
    recurrence_ids = {
        event["recurrence_id"]
        for event in events
        if event.get("recurrence_id") is not None
    }

    for event in events:
        delete_calendar_event_participants(event["id"])
        if not delete_calendar_event(event["public_id"], event.get("school", school_id)):
            raise RuntimeError("Unable to delete a calendar session for this group.")

    for recurrence_id in recurrence_ids:
        remaining_events = (
            supabase.table("calendar_events")
            .select("id")
            .eq("recurrence_id", recurrence_id)
            .limit(1)
            .execute()
        )
        if not remaining_events.data:
            delete_calendar_recurrence(recurrence_id)

    (
        supabase.table("session_group_members")
        .delete()
        .eq("group_id", group_id)
        .execute()
    )
    response = (
        supabase.table("session_groups")
        .delete()
        .eq("id", group_id)
        .eq("school", school_id)
        .select("id")
        .execute()
    )
    return bool(response.data)

################################## LAYOUT FUNCTIONS ########################################

#returns the saved layout json for one user on one page, or None if they
#have never customized that page.
def fetch_user_layout(user_id: str, page_key: str):
    response = (
        supabase.table("user_layouts")
        .select("layout, updated_at")
        .eq("user_id", user_id)
        .eq("page_key", page_key)
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None

#creates or replaces the layout for (user_id, page_key); relies on the
#unique (user_id, page_key) constraint so each page has one row per user.
def upsert_user_layout(user_id: str, page_key: str, layout: dict):
    response = (
        supabase.table("user_layouts")
        .upsert(
            {
                "user_id": user_id,
                "page_key": page_key,
                "layout": layout,
                "updated_at": datetime.now().astimezone().isoformat(),
            },
            on_conflict="user_id,page_key",
        )
        .execute()
    )
    return response.data[0] if response.data else None

#clears a saved layout so the page falls back to its defaults.
def delete_user_layout(user_id: str, page_key: str) -> bool:
    response = (
        supabase.table("user_layouts")
        .delete()
        .eq("user_id", user_id)
        .eq("page_key", page_key)
        .execute()
    )
    return bool(response.data)

#deletes every layout for this user whose page_key starts with prefix (e.g.
#"student-" clears all student profile pages). prefix is a fixed server-side
#value, never user input. Returns how many rows were removed.
def delete_user_layouts_with_prefix(user_id: str, prefix: str) -> int:
    response = (
        supabase.table("user_layouts")
        .delete()
        .eq("user_id", user_id)
        .like("page_key", f"{prefix}%")
        .execute()
    )
    return len(response.data or [])


################################## TODO LIST FUNCTIONS ########################################

#every todo query is filtered by user_id so a caller can only ever see or
#change rows they own; user_id is the internal users.id (bigint), not public_id.

#flips a user's incomplete todos whose due_date has passed to "late" in one
#update. done todos are left alone, and todos with no due_date never match
#(a null due_date fails the lt comparison). Returns the rows that changed.
def mark_overdue_todos_late(user_id: int):
    now = datetime.now().astimezone().isoformat()
    response = (
        supabase.table("todo_list")
        .update({"status": "late"})
        .eq("user_id", user_id)
        .eq("status", "incomplete")
        .lt("due_date", now)
        .execute()
    )
    return response.data or []

#returns a user's todos, soonest due first (undated items last), optionally
#narrowed to one status. Overdue items are marked late first so the
#returned statuses are always current.
def fetch_todos_for_user(user_id: int, status: str | None = None):
    mark_overdue_todos_late(user_id)
    query = supabase.table("todo_list").select("*").eq("user_id", user_id)
    if status is not None:
        query = query.eq("status", status)
    response = (
        query.order("due_date", desc=False, nullsfirst=False)
        .order("created_at", desc=False)
        .execute()
    )
    return response.data or []

def create_todo(user_id: int, description: str | None, due_date: str | None, status: str):
    payload = {
        "user_id": user_id,
        "description": description,
        "due_date": due_date,
        "status": status,
    }
    response = supabase.table("todo_list").insert(payload).execute()
    return response.data[0] if response.data else None

#applies a partial update; returns None when the todo doesn't exist or
#belongs to someone else.
def update_todo(todo_id: int, user_id: int, fields: dict):
    response = (
        supabase.table("todo_list")
        .update(fields)
        .eq("id", todo_id)
        .eq("user_id", user_id)
        .execute()
    )
    return response.data[0] if response.data else None

def delete_todo(todo_id: int, user_id: int) -> bool:
    response = (
        supabase.table("todo_list")
        .delete()
        .eq("id", todo_id)
        .eq("user_id", user_id)
        .execute()
    )
    return bool(response.data)
