"use strict";

screens["vote-list"] = (d) =>
  table(
    "records",
    ["Election", "Precinct", "Opens", "Closes", "Action"],
    d.elections.map((item) => [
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
screens["vote-ballot"] = (d) => {
  title(d.snapshot.election_name, d.snapshot.precinct_name);
  fillForm("main form", d.hidden);
  const root = $("[data-races]");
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
      const row = $("#candidate-template").content.firstElementChild.cloneNode(
          true,
        ),
        input = $("input", row);
      input.name = d.race_prefix + race.race_id;
      input.value = candidate.candidate_id;
      text("span", candidate.name, row);
      choices.append(row);
    }
    root.append(fieldset);
  });
};
screens["vote-review"] = (d) => {
  title("Review your ballot", `${d.election} · ${d.precinct}`);
  table(
    "records",
    ["Race", "Selection"],
    d.choices.map((item) => [e(item.race), e(item.choice)]),
  );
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
  setLink("main form .actions a", d.back_url, "Change choices");
};
screens["vote-done"] = () => {};
screens["vote-problem"] = (d) => {
  title(d.heading || d.title);
  text("[data-result-message]", d.message);
  setLink("[data-back]", "/vote", "My ballot");
};
