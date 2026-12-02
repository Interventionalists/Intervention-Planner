function StudentsList({
  list,
  selectedStudent,
  onSelect,
  showInterventionStatus = false,
  updatingStatus = {},
  statusErrors = {},
  onInterventionStatusChange,
}) {
  return (
    <div className="students-layout">
      <div className="card student-table-card">
        <div className={`table-head ${showInterventionStatus ? "table-head-with-status" : ""}`}>
          <span className="student-name-header">Student</span>
          <span>Grade</span>
          <span>Teacher</span>
          <span>Groups</span>
          <span>Lowest Grade</span>
          {showInterventionStatus && <span>Needs interventions</span>}
        </div>
        {list.map((student) => {
          const [lowestClass, lowestScore] = Object.entries(student.scores ?? {}).reduce(
            ([currentClass, currentScore], [subject, score]) =>
              score < currentScore ? [subject, score] : [currentClass, currentScore],
            ["", Infinity]
          );

          const studentName = (
            <span className="student-name-cell">
              <img src={student.avatar} alt="" />
              {student.name}
            </span>
          );
          const lowestGrade = (
            <span className="lowest-grade-cell">
              {Number.isFinite(lowestScore) ? (
                <>
                  <strong>{lowestScore.toFixed(2)}%</strong>
                  <small>{lowestClass}</small>
                </>
              ) : (
                <small>No grades</small>
              )}
            </span>
          );
          const className = `student-row ${selectedStudent?.id === student.id ? "selected" : ""}`;

          if (!showInterventionStatus) {
            return (
              <button
                className={className}
                key={student.id ?? student.name}
                onClick={() => onSelect(student)}
              >
                {studentName}
                <span>{student.grade}</span>
                <span>{student.teacher}</span>
                <span>{student.group}</span>
                {lowestGrade}
              </button>
            );
          }

          return (
            <div className={`${className} student-row-with-status`} key={student.id ?? student.name}>
              <button
                className="student-name-cell student-row-profile"
                type="button"
                onClick={() => onSelect(student)}
                aria-label={`View profile for ${student.name}`}
              >
                <img src={student.avatar} alt="" />
                {student.name}
              </button>
              <span>{student.grade}</span>
              <span>{student.teacher}</span>
              <span>{student.group}</span>
              {lowestGrade}
              <label className="intervention-status-toggle student-row-status">
                <input
                  type="checkbox"
                  checked={student.needs_interventions === true}
                  disabled={updatingStatus[student.id]}
                  onChange={(event) =>
                    onInterventionStatusChange(student, event.target.checked)
                  }
                />
                <span>
                  {updatingStatus[student.id]
                    ? "Saving..."
                    : student.needs_interventions
                      ? "Yes"
                      : "No"}
                </span>
              </label>
              {statusErrors[student.id] && (
                <span className="student-row-status-error" role="alert">
                  {statusErrors[student.id]}
                </span>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default StudentsList;