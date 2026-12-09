"use strict";

screens.ballots = async (d) => {
  const current = new URL(location.href),
    path = current.pathname;
  const ids = {
    election_id: current.searchParams.get("election_id"),
    precinct_id: current.searchParams.get("precinct_id"),
  };
  const pair = Boolean(ids.election_id && ids.precinct_id);
  if (path === "/ballots/new" || !pair) {
    const creating = path === "/ballots/new";
    const notice = current.searchParams.get("notice");
    if (!creating && (notice === "activated" || notice === "deactivated")) {
      message(`Ballot ${notice} successfully.`);
    }
    const data = await fetchData(
      creating ? "/ballots/new/data" : "/ballots/data" + current.search,
    );
    visible("main form", !creating);
    if (creating)
      title(
        "Prepare a ballot",
        "Select the election and precinct, then review its races.",
      );
    fillForm("main form", data);
    table(
      "records",
      creating
        ? [
            "Election",
            "Precinct",
            "Opens (CST)",
            "Closes (CST)",
            "Action",
          ]
        : ["Election", "Precinct", "Date", "Created", "Activated", "Action"],
      data.pairs.map((item) =>
        creating
          ? [
              e(item.election),
              e(item.precinct),
              e(dateTime(item.start)),
              e(dateTime(item.end)),
              link(
                "Review ballot",
                url("/ballots/preview", {
                  election_id: item.election_id,
                  precinct_id: item.precinct_id,
                }),
              ),
            ]
          : [
              e(item.election),
              e(item.precinct),
              e(centralDateTimeInput(item.start).slice(0, 10)),
              pill(item.created ? "Created" : "Not created"),
              pill(item.activated ? "Active" : "Inactive"),
              link(
                "Open",
                url("/ballots", {
                  election_id: item.election_id,
                  precinct_id: item.precinct_id,
                }),
              ),
            ],
      ),
    );
    return;
  }
  $$("[data-ballot-link]").forEach((a) => {
    a.href = url(a.dataset.ballotLink, ids);
  });
  const preview = path === "/ballots/preview";
  const data = await fetchData(
    url(preview ? "/ballots/preview/data" : "/ballots/data", ids),
  );
  title("Precinct ballot", `${data.election} · ${data.precinct}`);
  facts("summary", [
    ["Created", data.created ? "Yes" : "No"],
    ["Polling opens (CST)", dateTime(data.start)],
    ["Polling closes (CST)", dateTime(data.end)],
    ...(!preview
      ? [
          [
            "Activation opens (CST)",
            data.activation_start ? dateTime(data.activation_start) : null,
          ],
          [
            "Activation cutoff (CST)",
            data.activation_end ? dateTime(data.activation_end) : null,
          ],
        ]
      : []),
  ]);
  const root = $("[data-ballot-preview]");
  root.closest("section.panel").hidden = !preview;
  root.replaceChildren();
  if (preview) {
    for (const race of data.races) {
      const section = $(
        "#preview-race-template",
      ).content.firstElementChild.cloneNode(true);
      text("h3", race.name, section);
      race.candidates.forEach((candidate) => {
        const item = document.createElement("li");
        item.textContent = candidate.name;
        $("ul", section).append(item);
      });
      root.append(section);
    }
    visible("[data-setup]", Boolean(data.csrf) && !data.created);
    if (data.csrf && !data.created) {
      const f = $("[data-setup-form]");
      fillForm(f, { ...ids, csrf_token: data.csrf });
      visible("[data-regenerate-confirm]", true);
      const confirm = $('[name="confirmed"]', f);
      confirm.disabled = false;
      confirm.required = true;
    }
  }
  visible("[data-approval]", !preview && data.created);
  if (!preview && data.created) {
    const f = $('form[action="/ballots/activate"]');
    fillForm(f, {
      ...ids,
      csrf_token: data.csrf,
      time_zone: centralTimeZone,
      local_start: centralDateTimeInput(data.activation_start || data.start),
      local_end: centralDateTimeInput(data.activation_end || data.end),
    });
    fillForm("[data-deactivate]", { ...ids, csrf_token: data.csrf });
    visible("[data-deactivate]", data.activated);
  }
};
document.addEventListener("submit", async (event) => {
  const target = event.target;
  if (!target.matches("[data-json-submit]")) return;
  event.preventDefault();
  const button = event.submitter,
    error = $(".form-error", target);
  if (button?.disabled) return;
  const data = new FormData(target);
  if (button?.name) data.set(button.name, button.value);
  if (button) button.disabled = true;
  try {
    const response = await fetch(target.getAttribute("action"), {
      method: "POST",
      body: new URLSearchParams(data),
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    });
    const payload = await response.json();
    if (!response.ok)
      throw new Error(
        payload.error || payload.data?.message || "Unable to save ballot.",
      );
    if (!payload.location?.startsWith("/ballots"))
      throw new Error("Reload the ballot to check its status.");
    location.assign(payload.location);
  } catch (problem) {
    error.textContent = problem.message;
    error.focus();
    if (button) button.disabled = false;
  }
});

// UC14: a Poll Manager reviews and declares their precinct after polls close.
screens["precinct-declaration"] = (d) => {
  if (!d.detail && !d.precincts) {
    visible("[data-declare-back]", true);
    return;
  }
  if (!d.detail) {
    visible("[data-declare-list]", true);
    table(
      "declarations",
      ["Election", "Precinct", "Declaration", "Action"],
      d.precincts.map((row) => {
        const style =
          row.status === "Declared"
            ? "green"
            : row.status === "Awaiting declaration"
              ? "amber"
              : "";
        const action =
          row.status === "Polling not closed"
            ? "—"
            : link(
                row.status === "Declared" ? "View counts" : "Review and declare",
                url("/results/declare", {
                  election_id: row.election_id,
                  precinct_id: row.precinct_id,
                }),
              );
        return [
          `<strong>${e(row.election)}</strong><small>Polling ends ${e(dateTime(row.end_date))}</small>`,
          e(row.precinct),
          pill(row.status, style),
          action,
        ];
      }),
    );
    return;
  }
  const detail = d.detail;
  title(
    `${detail.precinct} · ${detail.election}`,
    detail.declared_at
      ? `Declared ${dateTime(detail.declared_at)}`
      : `Polling ended ${dateTime(detail.end_date)}`,
  );
  visible("[data-declare-back]", true);
  visible("[data-no-races]", detail.races.length === 0);
  const root = $("[data-declare-races]");
  detail.races.forEach((race, index) => {
    const panel = $("#declare-race-template").content.firstElementChild.cloneNode(true);
    const tableName = `declare-race-${index}`;
    text("h2", race.name, panel);
    $(".table-wrap", panel).setAttribute("aria-label", race.name);
    $("table", panel).dataset.table = tableName;
    $("[data-empty]", panel).dataset.empty = tableName;
    root.append(panel);
    table(
      tableName,
      ["Candidate", "Precinct votes"],
      race.candidates.map(({ name, votes }) => [e(name), e(votes)]),
    );
  });
  visible("[data-declare-form]", Boolean(d.form));
  if (d.form) fillForm("[data-declare-form] form", d.form);
};
