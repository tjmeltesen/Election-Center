"use strict";

screens["vote-problem"] = (d) => {
  title(d.heading, "");
  visible("[data-vote-list]", false);
  visible("[data-vote-back]", true);
};

screens["vote-list"] = (d) => {
  const hasOpenBallot = d.elections.some((item) => item.state === "Open");
  const elections = hasOpenBallot ? d.elections : [];
  visible('[data-table="records"]', hasOpenBallot);
  table(
    "records",
    ["Election", "Precinct", "Opens", "Closes", "Action"],
    elections.map((item) => [
      e(item.name),
      e(item.precinct_name),
      e(dateTime(item.start_date)),
      e(dateTime(item.end_date)),
      item.state === "Open"
        ? link(
            "Open ballot",
            url("/vote/ballot", { election_id: item.election_id }),
          )
        : pill(item.state),
    ]),
  );
};
screens["vote-ballot"] = (d) => {
  title(d.snapshot.election_name, d.snapshot.precinct_name);
  fillForm("main form", d.hidden);
  const root = $("[data-races]");
  const profile = $("#candidate-profile");
  root.replaceChildren();
  d.snapshot.races.forEach((race) => {
    const fieldset =
      $("#race-template").content.firstElementChild.cloneNode(true);
    text("legend", race.name, fieldset);
    const choices = $(".choices", fieldset);
    for (const candidate of [
      ...race.candidates,
      { candidate_id: d.abstain, name: "Leave this race blank" },
    ]) {
      const row =
        $("#candidate-template").content.firstElementChild.cloneNode(true);
      const input = $("input", row);
      input.name = d.race_prefix + race.race_id;
      input.value = candidate.candidate_id;
      input.checked = String(d.selections?.[input.name]) === input.value;
      text("[data-candidate-name]", candidate.name, row);
      if (candidate.candidate_id !== d.abstain) {
        text("[data-candidate-party]", candidate.party_affiliation, row);
        visible(
          "[data-candidate-party]",
          Boolean(candidate.party_affiliation),
          row,
        );
        const button = $("[data-view-profile]", row);
        button.hidden = false;
        button.setAttribute("aria-label", `View profile for ${candidate.name}`);
        button.addEventListener("click", () => {
          text("#candidate-profile-name", candidate.name, profile);
          text("[data-profile-race]", race.name, profile);
          text(
            "[data-profile-party]",
            candidate.party_affiliation || "Not provided",
            profile,
          );
          text("[data-profile-bio]", candidate.biography || "Not provided", profile);
          text(
            "[data-profile-platform]",
            candidate.platform_summary || "Not provided",
            profile,
          );
          profile.showModal();
        });
      }
      choices.append(row);
    }
    root.append(fieldset);
  });
};
screens["vote-review"] = (d) => {
  title("Review your ballot", `${d.election} · ${d.precinct}`);
  const progress = $("[data-review-steps]");
  const review = $("[aria-current=step]", progress);
  text("span", d.choices.length + 1, review);
  const steps = d.choices.map(({ race }, index) => {
    const step = document.createElement("li");
    const number = document.createElement("span");
    number.textContent = index + 1;
    step.append(number, race);
    return step;
  });
  progress.replaceChildren(...steps, review);
  table(
    "records",
    ["Race", "Selection"],
    d.choices.map(({ race, choice, party_affiliation }) => [
      e(race),
      e(choice) + (party_affiliation ? ` ${pill(party_affiliation)}` : ""),
    ]),
  );
  $("[data-print-summary]").addEventListener("click", () => window.print());
  const f = $("main form");
  fillForm(f, d.hidden);
  const root = $("[data-selections]");
  root.replaceChildren();
  Object.entries(d.selections).forEach(([name, value]) => {
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    root.append(input);
  });
};
screens["vote-done"] = () => {};
screens["vote-problem"] = (d) => {
  title(d.heading || d.title);
  text("[data-result-message]", d.message);
  setLink("[data-back]", "/vote", "My ballot");
};
screens["election-results"] = (d) => {
  if (!d.election) {
    visible("[data-results-list]", true);
    table(
      "results",
      ["Election", "Polling ended", "Action"],
      d.elections.map((election) => [
        e(election.name),
        e(dateTime(election.end_date)),
        link("View results", url("/results", { election_id: election.election_id })),
      ]),
    );
    return;
  }
  title(d.election.name, `Polling ended ${dateTime(d.election.end_date)}`);
  visible("[data-result-back]", true);
  visible("[data-no-races]", d.races.length === 0);
  const root = $("[data-result-races]");
  d.races.forEach((race, index) => {
    const panel = $("#result-race-template").content.firstElementChild.cloneNode(true);
    const tableName = `result-race-${index}`;
    text("h2", race.name, panel);
    $(".table-wrap", panel).setAttribute("aria-label", race.name);
    $("table", panel).dataset.table = tableName;
    $("[data-empty]", panel).dataset.empty = tableName;
    root.append(panel);
    const total = race.candidates.reduce((sum, candidate) => sum + candidate.votes, 0);
    table(
      tableName,
      ["Candidate", "Total votes", "Share"],
      race.candidates.map(({ name, votes }) => [
        e(name),
        e(votes),
        total ? `${((votes / total) * 100).toFixed(1)}%` : "—",
      ]),
    );
  });
};
