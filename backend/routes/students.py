from math import isfinite
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from auth.security import (
    OWNER_COLUMN_BY_ROLE,
    get_current_user,
    require_admin,
    require_self_or_admin,
    require_student_access,
    user_school,
)
from database.supabase_client import (
    assign_student_to_interventionist,
    create_state_test_score,
    create_student,
    delete_state_test_score,
    create_student_goals as insert_student_goals,
    fetch_assigned_students,
    fetch_interventionists,
    fetch_state_test_scores,
    fetch_state_test_score_student,
    fetch_student_name,
    fetch_student_goals as get_student_goals_record,
    fetch_students,
    fetch_unassigned_students,
    fetch_user_role_and_school_by_public_id,
    fetch_user_school_by_public_id,
    update_state_test_score,
    update_student_profile,
    update_student_goals as save_student_goals,
)

router = APIRouter()


class StudentCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    grade_level: int | None = Field(default=None, ge=-32768, le=32767)
    teacher: UUID | None = None
    interventionist: UUID | None = None
    school: int | None = Field(default=None, ge=1, le=9223372036854775807)
    profile_api_link: str | None = None


class StudentAssignmentRequest(BaseModel):
    interventionist_id: UUID
    requester_id: UUID


class StudentProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    requester_id: UUID
    interventionist: UUID | None = None
    group_number: int | None = Field(default=None, ge=1)
    first_name: str | None = Field(default=None, min_length=1, max_length=100)
    last_name: str | None = Field(default=None, min_length=1, max_length=100)
    parent_name: str | None = Field(default=None, max_length=200)


class StudentInterventionStatusRequest(BaseModel):
    requester_id: UUID
    needs_interventions: bool


class StudentGoalsRequest(BaseModel):
    goals: dict[str, float]

    @field_validator("goals")
    @classmethod
    def validate_goals(cls, goals):
        subjects = {"math", "english", "social_studies", "science", "art", "p_e"}
        if not goals.keys() <= subjects:
            raise ValueError("Goals must use the supported student subjects.")
        if any(
            not isfinite(grade) or not 0 <= grade <= 100
            for grade in goals.values()
        ):
            raise ValueError("Each goal must be a grade between 0 and 100.")
        return goals


class StateTestScoreCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    student: int = Field(ge=1)
    test_name: str = Field(min_length=1, max_length=100)
    grade: int = Field(ge=0, le=2147483647)
    year_taken: int = Field(ge=1900, le=9999)


class StateTestScoreUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    test_name: str = Field(min_length=1, max_length=100)
    grade: int = Field(ge=0, le=2147483647)
    year_taken: int = Field(ge=1900, le=9999)


#every role, admins included, only sees students in their own school.
@router.get("/students-fetch")
def get_all_students(user: dict = Depends(get_current_user)):
    try:
        school_id = fetch_user_school_by_public_id(user["public_id"])
        students = (
            []
            if school_id is None
            else fetch_students(
                school_id,
                needs_interventions_only=user.get("role") == "interventionist",
            )
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return {"students": students}


@router.get("/students-fetch/{interventionist_id}")
def get_students(interventionist_id: UUID, user: dict = Depends(get_current_user)):
    require_self_or_admin(user, interventionist_id)
    try:
        target_user = fetch_user_role_and_school_by_public_id(str(interventionist_id))
        school_id = target_user.get("school") if target_user else None
        if school_id is None:
            raise HTTPException(
                status_code=403,
                detail="The signed-in user does not have a school assigned.",
            )
        #teachers own students through students.teacher, interventionists
        #through students.interventionist. Other roles have no assigned students.
        owner_column = OWNER_COLUMN_BY_ROLE.get(target_user.get("role"))
        students = (
            fetch_assigned_students(str(interventionist_id), owner_column, school_id)
            if owner_column
            else []
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return {"students": students}


@router.get("/students-unassigned-fetch/{requester_id}")
def get_unassigned_students(requester_id: UUID, user: dict = Depends(get_current_user)):
    require_self_or_admin(user, requester_id)
    try:
        requester = fetch_user_role_and_school_by_public_id(str(requester_id))
        school_id = requester.get("school") if requester else None
        if school_id is None:
            raise HTTPException(
                status_code=403,
                detail="The signed-in user does not have a school assigned.",
            )
        students = fetch_unassigned_students(
            school_id,
            needs_interventions_only=True,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return {"students": students}


@router.patch("/students-assign/{student_id}")
def assign_student(
    student_id: int,
    payload: StudentAssignmentRequest,
    user: dict = Depends(get_current_user),
):
    require_self_or_admin(user, payload.requester_id)
    if user.get("role") not in {"admin", "interventionist"}:
        raise HTTPException(403, "Not allowed to change assignments.")
    try:
        school_id = fetch_user_school_by_public_id(str(payload.requester_id))
        if school_id is None:
            raise HTTPException(
                status_code=403,
                detail="The signed-in user does not have a school assigned.",
            )
        student = assign_student_to_interventionist(
            student_id, str(payload.interventionist_id), school_id
        )
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if student is None:
        raise HTTPException(
            status_code=404,
            detail="Unassigned student not found.",
        )
    return {"student": student}


@router.patch("/students-needs-interventions/{student_id}")
def update_student_intervention_status(
    student_id: int,
    payload: StudentInterventionStatusRequest,
    user: dict = Depends(get_current_user),
):
    if user.get("role") not in {"teacher", "admin"}:
        raise HTTPException(
            status_code=403,
            detail="Only teachers and administrators can change intervention status.",
        )
    require_self_or_admin(user, payload.requester_id)
    if user["role"] == "teacher":
        require_student_access(user, student_id)

    try:
        school_id = fetch_user_school_by_public_id(user["public_id"])
        if school_id is None:
            raise HTTPException(
                status_code=403,
                detail="The signed-in user does not have a school assigned.",
            )
        student = update_student_profile(
            student_id,
            school_id,
            {"needs_interventions": payload.needs_interventions},
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if student is None:
        raise HTTPException(status_code=404, detail="Student not found.")
    return {"student": student}


@router.patch("/students-profile/{student_id}")
def update_student(
    student_id: int,
    payload: StudentProfileUpdateRequest,
    user: dict = Depends(get_current_user),
):
    require_self_or_admin(user, payload.requester_id)
    updates = payload.model_dump(
        exclude={"requester_id"},
        exclude_unset=True,
    )
    if not updates:
        raise HTTPException(
            status_code=422,
            detail="Provide an interventionist or group number to update.",
        )
    if user["role"] != "admin" and set(updates) & {
        "first_name",
        "last_name",
        "parent_name",
    }:
        raise HTTPException(status_code=403, detail="Admin access required")
    if "interventionist" in updates:
        if user.get("role") not in {"admin", "interventionist"}:
            raise HTTPException(403, "Not allowed to change assignments.")
    if "interventionist" in updates and updates["interventionist"] is None:
        updates["group_number"] = None

    try:
        require_student_access(user, student_id)
        school_id = fetch_user_school_by_public_id(str(payload.requester_id))
        if school_id is None:
            raise HTTPException(
                status_code=403,
                detail="The signed-in user does not have a school assigned.",
            )

        interventionist_id = updates.get("interventionist")
        if interventionist_id is not None:
            interventionist = fetch_interventionists(school_id)
            if not any(
                str(candidate["public_id"]) == str(interventionist_id)
                for candidate in interventionist
            ):
                raise HTTPException(
                    status_code=400,
                    detail="The interventionist must belong to your school.",
                )
            updates["interventionist"] = str(interventionist_id)

        student = update_student_profile(student_id, school_id, updates)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if student is None:
        raise HTTPException(status_code=404, detail="Student not found.")
    return {"student": student}


@router.get("/students-state-test-scoring/{student_id}")
def get_state_test_scores(
    student_id: int,
    user: dict = Depends(get_current_user),
):
    if user.get("role") not in {"admin", "interventionist", "teacher"}:
        raise HTTPException(status_code=403, detail="Not authorized to view state test scores.")

    try:
        require_student_access(user, student_id)
        school_id = (
            None
            if user["role"] == "admin"
            else fetch_user_school_by_public_id(user["public_id"])
        )
        if user["role"] != "admin" and school_id is None:
            raise HTTPException(
                status_code=403,
                detail="The signed-in user does not have a school assigned.",
            )
        scores = fetch_state_test_scores(student_id, school_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if scores is None:
        raise HTTPException(status_code=404, detail="Student not found.")
    return {"scores": scores}


@router.post("/students-state-test-scoring", status_code=status.HTTP_201_CREATED)
def add_state_test_score(
    payload: StateTestScoreCreateRequest,
    user: dict = Depends(get_current_user),
):
    if user.get("role") not in {"admin", "interventionist"}:
        raise HTTPException(
            status_code=403,
            detail="Only interventionists and administrators can enter state test scores.",
        )

    if payload.test_name.strip().upper() == "SAT" and (
        payload.grade < 400
        or payload.grade > 1600
        or payload.grade % 10 != 0
    ):
        raise HTTPException(
            status_code=422,
            detail="SAT scores must be from 400 to 1600 in increments of 10.",
        )
    
    if payload.test_name.strip().upper() == "ACT" and (
            payload.grade < 1
            or payload.grade > 36
        ):
            raise HTTPException(
                status_code=422,
                detail="ACT scores must be from 1 to 36.",
            )
    if payload.test_name.strip().upper() in {
        "MCA-READING",
        "MCA-MATH",
        "MCA-SCIENCE",
    } and (
            payload.grade < 200
            or payload.grade > 1300
        ):
            raise HTTPException(
                status_code=422,
                detail="MCA scores must be from 200 to 1300.",
            )
    try:
        require_student_access(user, payload.student)
        school_id = (
            None
            if user["role"] == "admin"
            else fetch_user_school_by_public_id(user["public_id"])
        )
        if user["role"] != "admin" and school_id is None:
            raise HTTPException(
                status_code=403,
                detail="The signed-in user does not have a school assigned.",
            )
        score = create_state_test_score(
            payload.student,
            payload.test_name,
            payload.grade,
            payload.year_taken,
            school_id,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if score is None:
        raise HTTPException(status_code=404, detail="Student not found.")
    return {"score": score}


@router.patch("/students-state-test-scoring/{score_id}")
def edit_state_test_score(
    score_id: int,
    payload: StateTestScoreUpdateRequest,
    user: dict = Depends(get_current_user),
):
    if user.get("role") not in {"admin", "interventionist"}:
        raise HTTPException(
            status_code=403,
            detail="Only interventionists and administrators can edit state test scores.",
        )

    test_name = payload.test_name.strip()
    normalized_test_name = test_name.upper()
    if normalized_test_name == "SAT" and (
        payload.grade < 400
        or payload.grade > 1600
        or payload.grade % 10 != 0
    ):
        raise HTTPException(
            status_code=422,
            detail="SAT scores must be from 400 to 1600 in increments of 10.",
        )
    if normalized_test_name == "ACT" and not 1 <= payload.grade <= 36:
        raise HTTPException(
            status_code=422,
            detail="ACT scores must be from 1 to 36.",
        )
    if normalized_test_name in {"MCA-READING", "MCA-MATH", "MCA-SCIENCE"} and not (
        200 <= payload.grade <= 1300
    ):
        raise HTTPException(
            status_code=422,
            detail="MCA scores must be from 200 to 1300.",
        )

    try:
        student_id = fetch_state_test_score_student(score_id)
        if student_id is None:
            raise HTTPException(status_code=404, detail="State test score not found.")
        require_student_access(user, student_id)
        school_id = (
            None
            if user["role"] == "admin"
            else fetch_user_school_by_public_id(user["public_id"])
        )
        if user["role"] != "admin" and school_id is None:
            raise HTTPException(
                status_code=403,
                detail="The signed-in user does not have a school assigned.",
            )
        score = update_state_test_score(
            score_id,
            test_name,
            payload.grade,
            payload.year_taken,
            school_id,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if score is None:
        raise HTTPException(status_code=404, detail="State test score not found.")
    return {"score": score}


@router.delete("/students-state-test-scoring/{score_id}")
def remove_state_test_score(
    score_id: int,
    user: dict = Depends(get_current_user),
):
    if user.get("role") not in {"admin", "interventionist"}:
        raise HTTPException(
            status_code=403,
            detail="Only interventionists and administrators can delete state test scores.",
        )

    try:
        student_id = fetch_state_test_score_student(score_id)
        if student_id is None:
            raise HTTPException(status_code=404, detail="State test score not found.")
        require_student_access(user, student_id)
        school_id = (
            None
            if user["role"] == "admin"
            else fetch_user_school_by_public_id(user["public_id"])
        )
        if user["role"] != "admin" and school_id is None:
            raise HTTPException(
                status_code=403,
                detail="The signed-in user does not have a school assigned.",
            )
        deleted_score = delete_state_test_score(score_id, school_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if deleted_score is None:
        raise HTTPException(status_code=404, detail="State test score not found.")
    return {"deleted": True, "score_id": deleted_score["id"]}


@router.get("/students-fetchName/{student_id}")
def get_student_name(
    student_id: int,
    user: dict = Depends(get_current_user),
):
    require_student_access(user, student_id)
    try:
        student_name = fetch_student_name(student_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"student_name": student_name}

#insert a new student into the database. Admin only, and always into the
#admin's own school; the assigned teacher/interventionist must work there too.
@router.post("/students-insert", status_code=status.HTTP_201_CREATED)
def insert_student(payload: StudentCreateRequest, user: dict = Depends(require_admin)):
    school_id = user_school(user)
    if school_id is None:
        raise HTTPException(
            status_code=403,
            detail="The signed-in user does not have a school assigned.",
        )
    if payload.school is not None and str(payload.school) != str(school_id):
        raise HTTPException(
            status_code=403,
            detail="Students can only be created in your school.",
        )
    for owner_role, owner_id in (
        ("teacher", payload.teacher),
        ("interventionist", payload.interventionist),
    ):
        if owner_id is None:
            continue
        owner = fetch_user_role_and_school_by_public_id(str(owner_id))
        if (
            owner is None
            or owner.get("role") != owner_role
            or str(owner.get("school")) != str(school_id)
        ):
            raise HTTPException(
                status_code=400,
                detail=f"The {owner_role} must belong to your school.",
            )
    student_data = payload.model_dump(mode="json", exclude_none=True)
    student_data["school"] = school_id
    try:
        student = create_student(**student_data)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to create student.",
        ) from e
    return {"student": student}

def _save_student_goals(student_id: int, goals: dict, user: dict):
    require_student_access(user, student_id)
    try:
        existing = get_student_goals_record(student_id)
        student_goals = (
            save_student_goals(student_id, goals)
            if existing is not None
            else insert_student_goals(student_id, goals)
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return {"student_goals": student_goals}


@router.post("/students-setGoals/{student_id}")
def set_student_goals(
    student_id: int,
    payload: StudentGoalsRequest,
    user: dict = Depends(get_current_user),
):
    return _save_student_goals(student_id, payload.goals, user)


@router.get("/students-fetchGoals/{student_id}")
def fetch_student_goals(
    student_id: int,
    user: dict = Depends(get_current_user),
):
    require_student_access(user, student_id)
    try:
        student_goals = get_student_goals_record(student_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return {"student_goals": student_goals}