import { useEffect, useState } from "react";
import { X } from "lucide-react";
import { apiFetch } from "../api";
import { ASSIGNMENT_SUBJECTS } from "../utils/assignmentGrades";

const API_BASE_URL = (
  import.meta.env.VITE_API_URL || "http://localhost:8000"
).replace(/\/+$/, "");

function getRequestErrorMessage(detail, fallback) {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail)) {
    return (
      detail
        .map((item) => {
          if (typeof item === "string") return item;
          const location = Array.isArray(item.loc) ? item.loc.join(".") : "";
          return [location, item.msg || item.message].filter(Boolean).join(": ");
        })
        .filter(Boolean)
        .join("; ") || fallback
    );
  }
  if (detail && typeof detail === "object") {
    return detail.message || detail.msg || JSON.stringify(detail);
  }
  return fallback;
}

function getCurrentDateInputValue() {
  const date = new Date();
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function ClassAssignmentSheet({ classmates, onClose, onAssignmentsCreated }) {
  const [classAssignment, setClassAssignment] = useState({
    assignment: "",
    subject: "",
    created_at: getCurrentDateInputValue(),
  });
  const [classGrades, setClassGrades] = useState(() =>
    Object.fromEntries(classmates.map((classmate) => [String(classmate.id), ""]))
  );
  const [savedClassmateIds, setSavedClassmateIds] = useState([]);
  const [sheetError, setSheetError] = useState("");
  const [isSaving, setIsSaving] = useState(false);

  useEffect(() => {
    const closeOnEscape = (event) => {
      if (event.key === "Escape" && !isSaving) onClose();
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [isSaving, onClose]);

  const saveClassAssignment = async (event) => {
    event.preventDefault();
    setSheetError("");

    const enteredClassmates = classmates.filter(
      (classmate) => (classGrades[String(classmate.id)] ?? "").trim() !== ""
    );
    const pendingClassmates = enteredClassmates.filter(
      (classmate) => !savedClassmateIds.includes(String(classmate.id))
    );
    if (!enteredClassmates.length) {
      setSheetError("Enter a grade for at least one student.");
      return;
    }
    if (!classAssignment.assignment.trim() || !classAssignment.subject) {
      setSheetError("Enter an assignment name and class.");
      return;
    }
    if (!classAssignment.created_at) {
      setSheetError("Choose a date for the assignment.");
      return;
    }

    const gradesByStudentId = {};
    for (const classmate of pendingClassmates) {
      const studentKey = String(classmate.id);
      const gradeValue = classGrades[studentKey]?.trim() ?? "";
      const grade = Number(gradeValue);
      if (!Number.isFinite(grade) || grade < 0 || grade > 999.99) {
        setSheetError(
          `Enter a grade from 0 to 999.99 for ${classmate.name || "each student"}.`
        );
        return;
      }
      gradesByStudentId[studentKey] = grade;
    }

    setIsSaving(true);
    const results = await Promise.allSettled(
      pendingClassmates.map(async (classmate) => {
        const response = await apiFetch(`${API_BASE_URL}/assignments-create`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            student_id: classmate.id,
            assignment: classAssignment.assignment.trim(),
            subject: classAssignment.subject,
            grade: gradesByStudentId[String(classmate.id)],
            created_at: new Date(
              `${classAssignment.created_at}T12:00:00`
            ).toISOString(),
          }),
        });
        const result = await response.json();
        if (!response.ok) {
          throw new Error(
            getRequestErrorMessage(
              result.detail,
              `Request failed (${response.status}).`
            )
          );
        }
        if (!result.assignment) {
          throw new Error("The create response did not include the new point.");
        }
        return { classmate, assignment: result.assignment };
      })
    );

    const savedIds = [];
    const savedAssignments = [];
    const failures = [];
    results.forEach((result, index) => {
      const classmate = pendingClassmates[index];
      if (result.status === "fulfilled") {
        savedIds.push(String(classmate.id));
        savedAssignments.push({
          studentId: classmate.id,
          assignment: result.value.assignment,
        });
      } else {
        console.error(
          `Error saving assignment for ${classmate.name}:`,
          result.reason
        );
        failures.push(
          `${classmate.name || "Student"}: ${
            result.reason.message || "Could not save."
          }`
        );
      }
    });

    if (savedAssignments.length) onAssignmentsCreated(savedAssignments);
    const nextSavedIds = [...savedClassmateIds, ...savedIds];
    setSavedClassmateIds(nextSavedIds);
    setSheetError(
      failures.length
        ? `Saved for ${nextSavedIds.length} of ${enteredClassmates.length} students. Could not save for: ${failures.join(" ")}`
        : ""
    );
    setIsSaving(false);
    if (
      enteredClassmates.every((classmate) =>
        nextSavedIds.includes(String(classmate.id))
      )
    ) {
      onClose();
    }
  };

  return (
    <div
      className="grade-points-modal-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget && !isSaving) onClose();
      }}
    >
      <section
        className="grade-points-sheet grade-class-assignment-sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby="class-assignment-title"
      >
        <div className="grade-points-sheet-header">
          <div>
            <h3 id="class-assignment-title">Add assignment for class</h3>
            <p className="muted">
              Leave a grade blank to skip that student. Enter at least one grade.
            </p>
          </div>
          <button
            type="button"
            className="grade-points-close"
            aria-label="Close class assignment"
            onClick={onClose}
            disabled={isSaving}
          >
            <X size={17} />
          </button>
        </div>
        {sheetError && (
          <p className="grade-chart-error" role="alert">{sheetError}</p>
        )}
        {savedClassmateIds.length > 0 && (
          <p className="grade-class-assignment-saved" role="status">
            Saved for {savedClassmateIds.length} student
            {savedClassmateIds.length === 1 ? "" : "s"}.
          </p>
        )}
        <form onSubmit={saveClassAssignment}>
          <div className="grade-class-assignment-fields">
            <label>
              Assignment
              <input
                value={classAssignment.assignment}
                onChange={(event) =>
                  setClassAssignment((current) => ({
                    ...current,
                    assignment: event.target.value,
                  }))
                }
                maxLength={200}
                required
                disabled={isSaving}
              />
            </label>
            <label>
              Class
              <select
                value={classAssignment.subject}
                onChange={(event) =>
                  setClassAssignment((current) => ({
                    ...current,
                    subject: event.target.value,
                  }))
                }
                required
                disabled={isSaving}
              >
                <option value="">Choose a class</option>
                {ASSIGNMENT_SUBJECTS.map(([subject, label]) => (
                  <option key={subject} value={label}>{label}</option>
                ))}
              </select>
            </label>
            <label>
              Date
              <input
                type="date"
                value={classAssignment.created_at}
                onChange={(event) =>
                  setClassAssignment((current) => ({
                    ...current,
                    created_at: event.target.value,
                  }))
                }
                required
                disabled={isSaving}
              />
            </label>
          </div>
          <div className="grade-points-table-wrap">
            <table className="grade-points-table grade-class-assignment-table">
              <thead>
                <tr>
                  <th scope="col">Student</th>
                  <th scope="col">Grade</th>
                  <th scope="col">Status</th>
                </tr>
              </thead>
              <tbody>
                {classmates.map((classmate) => {
                  const saved = savedClassmateIds.includes(
                    String(classmate.id)
                  );
                  return (
                    <tr key={classmate.id}>
                      <td>{classmate.name || "Unnamed student"}</td>
                      <td>
                        <input
                          aria-label={`Grade for ${classmate.name || "student"}`}
                          type="number"
                          min="0"
                          max="999.99"
                          step="any"
                          value={classGrades[String(classmate.id)] ?? ""}
                          onChange={(event) =>
                            setClassGrades((current) => ({
                              ...current,
                              [String(classmate.id)]: event.target.value,
                            }))
                          }
                          disabled={saved || isSaving}
                        />
                      </td>
                      <td>
                        {saved
                          ? "Saved"
                          : classGrades[String(classmate.id)]?.trim()
                            ? "Pending"
                            : "Skipped"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="grade-points-footer">
            <button
              type="button"
              className="grade-points-add"
              onClick={onClose}
              disabled={isSaving}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="grade-points-save-all"
              disabled={isSaving}
            >
              {isSaving
                ? "Saving..."
                : savedClassmateIds.length
                  ? "Retry failed students"
                  : "Save for class"}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}

export default ClassAssignmentSheet;
