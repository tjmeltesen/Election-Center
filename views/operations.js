"use strict";

const electionPaths = {
  elections: "/elections",
  races: "/elections/races",
  candidates: "/elections/candidates",
};
screens.ElectionDashboardView = (d) => {
  const tab = d.tab,
    admin = d.role === "Administrator";
  let headers, rows;
  if (tab === "elections") {
    selectOptions('[name="status"]', d.statuses, d.status, "All statuses");
    fillForm("form", {
      tab,
      q: d.title_filter,
      status: d.status,
      date: d.polling_date,
    });
    headers = ["Election", "Opens", "Closes", "Status", "Precincts", "Actions"];
    rows = d.elections.map((item) => [
      e(item.name),
      e(dateTime(item.start_date)),
      e(dateTime(item.end_date)),
      pill(item.election_status),
      e(d.election_precincts[item.election_id] || 0),
      link(
        "Races",
        url("/elections", { tab: "races", election_id: item.election_id }),
      ) +
        (admin
          ? link(
              "Edit",
              url("/elections/edit", { election_id: item.election_id }),
            )
          : ""),
    ]);
  } else if (tab === "races") {
    selectOptions(
      '[name="election_id"]',
      d.election_choices,
      d.election_id,
      "All elections",
    );
    fillForm("form", { tab, election_id: d.election_id, office: d.office });
    headers = ["Race", "Election", "Constituency", "Office", "Term", "Actions"];
    rows = d.races.map((item) => [
      e(item.name),
      e(d.election_names[item.election_id]),
      e(d.constituency_names[item.constituency_id]),
      e(item.office_name),
      e(item.term_length_years),
      link(
        "Candidates",
        url("/elections", { tab: "candidates", race_id: item.race_id }),
      ) +
        link(
          "Release",
          url("/elections/races/release", { race_id: item.race_id }),
        ) +
        (admin
          ? link(
              "Edit",
              url("/elections/races/edit", { race_id: item.race_id }),
            )
          : ""),
    ]);
  } else {
    selectOptions(
      '[name="race_id"]',
      d.race_choices,
      d.race_id,
      "Select a race",
    );
    fillForm("form", { tab, race_id: d.race_id });
    headers = ["Candidate", "Party", "Biography", "Platform", "Actions"];
    rows = d.candidates.map((item) => [
      e(item.name),
      e(item.party_affiliation),
      e(item.biography),
      e(item.platform_summary),
      admin
        ? link(
            "Edit",
            url("/elections/candidates/edit", {
              candidate_id: item.candidate_id,
            }),
          )
        : "",
    ]);
  }
  table("records", headers, rows);
};
function electionForm(d, kind, idName) {
  const f = $("main form"),
    editing = d[idName] !== null,
    values = {
      ...d.data,
      csrf_token: d.csrf_token,
      ...(editing ? { [idName]: d[idName] } : {}),
    };
  f.action = electionPaths[kind] + (editing ? "/edit" : "/new");
  title(
    (editing ? "Edit " : "Add ") +
      { elections: "election", races: "race", candidates: "candidate" }[kind],
  );
  if (kind === "races") {
    selectOptions(
      '[name="election_id"]',
      editing ? [[d.data.election_id, d.election_label]] : d.election_choices,
      d.data.election_id,
    );
    selectOptions(
      '[name="constituency_id"]',
      editing
        ? [[d.data.constituency_id, d.constituency_label]]
        : d.constituency_choices,
      d.data.constituency_id,
    );
    $('[name="election_id"]').disabled = editing;
    $('[name="constituency_id"]').disabled = editing;
  } else if (kind === "candidates") {
    selectOptions(
      '[name="race_id"]',
      editing ? [[d.data.race_id, d.race_label]] : d.race_choices,
      d.data.race_id,
    );
    $('[name="race_id"]').disabled = editing;
  }
  fillForm(f, values, d.errors);
  if (d.precinct_choices)
    precinctChoices(d.precinct_choices, d.data.precinct_ids);
  visible("[data-delete]", editing);
  if (editing)
    setLink(
      "[data-delete]",
      url("/elections/delete", { kind, record_id: d[idName] }),
    );
}
screens.ElectionFormView = (d) => electionForm(d, "elections", "election_id");
screens.RaceFormView = (d) => electionForm(d, "races", "race_id");
screens.CandidateFormView = (d) =>
  electionForm(d, "candidates", "candidate_id");
function confirmation(d, kind) {
  const release = kind === "release",
    geography = kind === "geography";
  const action = geography
    ? "/geography/delete"
    : release
      ? "/elections/races/release"
      : "/elections/delete";
  title(release ? "Release race" : "Delete record");
  text(
    "[data-result-message]",
    `${d.name}. ${d.blocked || d.error || (release ? "Confirm this race is ready for release." : "This action cannot be undone.")}`,
  );
  const fields = geography
    ? { level: d.level, unit_id: d.unit_id }
    : release
      ? { race_id: d.record_id }
      : { kind: d.kind, record_id: d.record_id };
  const f = $("[data-confirm]");
  f.action = action;
  f.hidden = Boolean(d.blocked);
  fillForm(f, { csrf_token: d.csrf_token, ...fields });
  const back = geography
    ? url("/geography", { level: d.level })
    : url("/elections", { tab: d.kind || "races" });
  setLink("[data-back]", back);
}
screens.ElectionDeleteView = (d) => confirmation(d, "election");
screens.ElectionReleaseView = (d) => confirmation(d, "release");
screens.GeographyDeleteView = (d) => confirmation(d, "geography");

const geographyPlural = {
  state: "states",
  county: "counties",
  city: "cities",
  constituency: "constituencies",
  precinct: "precincts",
};
const geographyParent = {
  county: "state",
  city: "county",
  constituency: "city",
  precinct: "city",
};
const geoOptions = (items, level) =>
  (items || []).map((item) => [item[`${level}_id`], item[`${level}_name`]]);
screens.GeographyView = (d) => {
  const level = d.level,
    parent = geographyParent[level],
    items = d[geographyPlural[level]];
  text(".panel-head h2", geographyPlural[level]);
  const f = $("main form");
  visible("main form", Boolean(parent));
  if (parent) {
    const s = $("select", f);
    s.name = `${parent}_id`;
    selectOptions(
      "main form select",
      geoOptions(d[`${parent}_choices`], parent),
      d[`${parent}_id`],
      "All " + geographyPlural[parent],
    );
    fillForm(f, { level, [`${parent}_id`]: d[`${parent}_id`] });
  }
  setLink(
    "[data-add-geography]",
    url("/geography/new", {
      level,
      parent_id: parent ? d[`${parent}_id`] : "",
    }),
    "Add " + level,
  );
  const child = { state: "county", county: "city", city: "precinct" }[level];
  table(
    "records",
    ["Name", parent || "Code", "Actions"],
    items.map((item) => {
      const id = item[`${level}_id`],
        p = parent
          ? d[`${parent}_choices`]?.find(
              (p) => p[`${parent}_id`] === item[`${parent}_id`],
            )
          : null;
      let actions = link(
        "Edit",
        url("/geography/edit", { level, unit_id: id }),
      );
      if (child)
        actions += link(
          "View " + geographyPlural[child],
          url("/geography", { level: child, [`${level}_id`]: id }),
        );
      if (level === "city")
        actions += link(
          "Constituencies",
          url("/geography", { level: "constituency", city_id: id }),
        );
      if (level === "precinct" && d.role === "Administrator")
        actions += link(
          "Manage",
          url("/precincts/manage", { precinct_id: id }),
        );
      return [
        e(item[`${level}_name`]),
        e(parent ? p?.[`${parent}_name`] : item.state_code),
        actions,
      ];
    }),
  );
};
screens.GeographyFormView = (d) => {
  const editing = d.unit_id !== null,
    parent = geographyParent[d.level],
    f = $("main form");
  title((editing ? "Edit " : "Add ") + d.level);
  message(d.dependency_note);
  f.action = "/geography/" + (editing ? "edit" : "new");
  $('[name="code"]').closest("label").hidden = d.level !== "state";
  $('[name="code"]').disabled = d.level !== "state";
  $('[name="parent_id"]').closest("label").hidden = !parent;
  $('[name="parent_id"]').disabled = !parent;
  $('[name="constituency_id"]').closest("label").hidden =
    d.level !== "precinct";
  $('[name="constituency_id"]').disabled = d.level !== "precinct";
  selectOptions('[name="parent_id"]', d.parent_choices, d.data.parent_id);
  selectOptions(
    '[name="constituency_id"]',
    d.mapping_choices,
    d.data.constituency_id,
    "Not mapped",
  );
  fillForm(
    f,
    {
      ...d.data,
      level: d.level,
      csrf_token: d.csrf_token,
      ...(editing ? { unit_id: d.unit_id } : {}),
    },
    d.errors,
  );
  visible("[data-delete]", editing);
  setLink(
    "[data-delete]",
    url("/geography/delete", { level: d.level, unit_id: d.unit_id }),
  );
};
screens["precinct-list"] = (d) => {
  message(d.message || `${d.unassigned} voters have no assigned precinct.`);
  table(
    "records",
    [
      "Precinct",
      "City",
      "Polling location",
      "Covered codes",
      "Voters",
      "Managers",
    ],
    d.rows.map((r) => [
      link(
        r.precinct.precinct_name,
        url("/precincts/manage", { precinct_id: r.precinct.precinct_id }),
      ),
      e(r.city_name),
      e(r.profile?.polling_location || "Not set"),
      e(r.covered_codes),
      e(r.voters),
      e(r.managers),
    ]),
  );
};
screens["precinct-new"] = (d) => {
  selectOptions('[name="city_id"]', d.cities, d.values.city_id);
  fillForm("main form", { ...d.values, csrf_token: d.csrf_token }, d.errors);
};
function removeForm(action, common, fields) {
  const f = $("#remove-form-template").content.firstElementChild.cloneNode(
    true,
  );
  f.action = action;
  Object.entries(fields).forEach(([name, value]) => {
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    f.append(input);
  });
  fillForm(f, { ...common, ...fields });
  return f.outerHTML;
}
screens["precinct-manage"] = (d) => {
  const detail = d.detail,
    id = detail.precinct.precinct_id,
    common = { csrf_token: d.csrf_token, precinct_id: id },
    values = d.values || detail.profile || {};
  title(detail.precinct.precinct_name, detail.city_name);
  facts("summary", [
    ["Voters", detail.voters],
    ["Managers", detail.managers.length],
    [
      "Elections",
      detail.elections
        .map(([el, phase]) => `${el.name} (${phase})`)
        .join("; ") || "None",
    ],
  ]);
  selectOptions(
    '[name="constituency_id"]',
    detail.constituency_choices,
    d.values?.constituency_id,
  );
  selectOptions(
    '[name="manager_id"]',
    detail.manager_choices,
    d.values?.manager_id,
  );
  $$("main form").forEach((f) =>
    fillForm(f, { ...values, ...d.values, ...common }, d.errors),
  );
  visible("[data-frozen]", detail.frozen);
  visible("[data-unfrozen]", !detail.frozen);
  table(
    "coverage",
    ["ZIP", "First", "Last", "Actions"],
    detail.coverage.map((r) => [
      e(r.zip_code),
      e(r.first),
      e(r.last),
      detail.frozen
        ? ""
        : removeForm("/precincts/coverage/remove", common, {
            zip_start: `${r.zip_code}-${r.first}`,
            zip_end: r.last,
          }),
    ]),
  );
  table(
    "links",
    ["Elected body", "Constituency", "Actions"],
    detail.links.map(([item, name]) => [
      e(item.elected_body),
      e(name),
      detail.frozen
        ? ""
        : removeForm("/precincts/constituency/unlink", common, {
            elected_body: item.elected_body,
          }),
    ]),
  );
  table(
    "managers",
    ["Manager", "Actions"],
    detail.managers.map(([manager_id, name]) => [
      e(name),
      removeForm("/precincts/manager/unassign", common, { manager_id }),
    ]),
  );
};
