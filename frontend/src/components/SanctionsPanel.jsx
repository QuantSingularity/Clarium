import React from "react";
import { Alert, colors } from "./UI";

const PROBLEMS = {
  unavailable: "Not screened: the sanctions list could not be used.",
  unscreenable:
    "Not screened: the name is not in the Latin alphabet, so it was not compared.",
};

export default function SanctionsPanel({ screening, dateOfBirth }) {
  if (!screening) return null;
  if (screening.status === "clear") {
    return (
      <p style={{ fontSize: "13px", color: colors.muted }}>
        Sanctions: no match in list {screening.list_version}
      </p>
    );
  }
  if (screening.status !== "possible_match") {
    return <Alert type="error" message={PROBLEMS[screening.status]} />;
  }

  const hidden = screening.match_count - screening.matches.length;
  return (
    <section aria-label="Sanctions matches" style={{ marginBottom: "16px" }}>
      <Alert type="error" message="Possible sanctions match" />
      <p style={{ fontSize: "12px", color: colors.muted }}>
        Applicant born {dateOfBirth || "-"}. List {screening.list_version}.
      </p>
      <ul style={{ paddingLeft: "18px", fontSize: "13px" }}>
        {screening.matches.map((match) => (
          <li key={match.ent_num} style={{ marginBottom: "8px" }}>
            <strong>{match.listed_name}</strong> ({match.program}, entry{" "}
            {match.ent_num})<div>{match.explanation}</div>
            {match.listed_births?.length > 0 && (
              <div>Listed birth: {match.listed_births.join(", ")}</div>
            )}
          </li>
        ))}
      </ul>
      {hidden > 0 && (
        <p style={{ fontSize: "12px" }}>{hidden} more matches not shown.</p>
      )}
    </section>
  );
}
