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
        (admin
          ? link(
              "Release",
              url("/elections/races/release", { race_id: item.race_id }),
            ) +
            link(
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
function geographyParentOptions(d, parent) {
  const states = new Map(d.state_choices.map((state) => [state.state_id, state])),
    counties = new Map(d.county_choices.map((county) => [county.county_id, county]));
  return (d[`${parent}_choices`] || []).map((item) => {
    let label = item[`${parent}_name`];
    if (parent === "state") label += ` (${item.state_code})`;
    else {
      const county = parent === "county" ? item : counties.get(item.county_id),
        state = states.get(county?.state_id);
      const place = [
        parent === "city" ? county?.county_name : "",
        state?.state_code,
      ]
        .filter(Boolean)
        .join(", ");
      if (place) label += ` (${place})`;
    }
    return [item[`${parent}_id`], label];
  });
}
function filterGeographyWarnings() {
  const warningsOnly = $("[data-warnings-only]").checked,
    rows = $$('[data-table="records"] tbody tr');
  for (const row of rows)
    row.hidden = warningsOnly && !row.querySelector(".pill.amber");
  text(
    '[data-empty="records"]',
    warningsOnly ? "No records with warnings to show." : "No records to show.",
  );
  visible('[data-empty="records"]', !rows.some((row) => !row.hidden));
}
function geographyRows(d) {
  const level = d.level,
    parent = geographyParent[level],
    label = level[0].toUpperCase() + level.slice(1),
    items = d[geographyPlural[level]],
    choices = geographyParentOptions(d, parent);
  table(
    "records",
    [
      "Name",
      parent ? parent[0].toUpperCase() + parent.slice(1) : "Code",
      ...(level === "precinct"
        ? ["Constituency", "Polling location", "Poll manager"]
        : []),
      "Actions",
    ],
    [],
  );
  const body = $('[data-table="records"] tbody');
  const precincts = new Map(
    d.precinct_rows.map((row) => [row.precinct.precinct_id, row]),
  );
  for (const item of items) {
    const id = item[`${level}_id`],
      row = $("#geography-row-template").content.firstElementChild.cloneNode(true),
      form = $("form", row),
      name = $('[name="name"]', row),
      code = $('[name="code"]', row),
      select = $('[name="parent_id"]', row),
      mapping = $('[name="constituency_id"]', row),
      controls = [
        name,
        parent ? select : code,
        ...(level === "precinct" ? [mapping] : []),
      ],
      save = $('button[type="submit"]', form),
      cancel = $('button[type="reset"]', form),
      error = $(".form-error", form);
    const saved = {
      name: item[`${level}_name`],
      code: item.state_code,
      parent_id: parent ? String(item[`${parent}_id`]) : "",
      constituency_id: String(item.constituency_id || ""),
    };
    form.id = `geography-edit-${level}-${id}`;
    code.disabled = Boolean(parent);
    select.disabled = !parent;
    mapping.disabled = level !== "precinct";
    visible("[data-state-code]", !parent, row);
    visible("[data-parent-geography]", Boolean(parent), row);
    visible("[data-precinct-only]", level === "precinct", row);
    if (level === "precinct") {
      const detail = precincts.get(id);
      if (!detail)
        throw new Error("Unable to load precinct details. Reload and try again.");
      text(
        "[data-polling-location]",
        detail.profile?.polling_location || "Not set",
        row,
      );
      $("[data-poll-managers]", row).innerHTML = pill(
        detail.manager_names.length
          ? detail.manager_names.join(", ")
          : "Unassigned",
        detail.manager_names.length ? "" : "amber",
      );
    }
    for (const [value, text] of choices) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = text;
      select.append(option);
    }
    const updateMappingChoices = (selected = mapping.value) => {
      mapping.replaceChildren(new Option("Not mapped", ""));
      for (const constituency of d.constituency_choices) {
        const sameCity = String(constituency.city_id) === select.value;
        if (sameCity || String(constituency.constituency_id) === selected)
          mapping.append(
            new Option(
              constituency.constituency_name +
                (sameCity ? "" : " (different city)"),
              String(constituency.constituency_id),
            ),
          );
      }
      mapping.value = selected;
    };
    if (level === "precinct") {
      select.value = saved.parent_id;
      updateMappingChoices(saved.constituency_id);
    }
    const updateLabels = () => {
      for (const input of controls)
        input.setAttribute(
          "aria-label",
          `${label} ${input === select ? parent : input === mapping ? "constituency" : input.name} for ${saved.name}`,
        );
    };
    for (const input of controls) {
      input.setAttribute("form", form.id);
    }
    fillForm(row, {
      ...saved,
      level,
      unit_id: id,
      csrf_token: d.edit_csrf_token,
    });
    updateLabels();
    const renderAssignmentCounts = (counts = d.assignment_counts) => {
      let badges = Object.entries(counts)
        .map(([kind, counts]) => {
          const total = counts[id] || 0,
            singular = {
              counties: "county",
              cities: "city",
              constituencies: "constituency",
              precincts: "precinct",
              voters: "voter",
            }[kind];
          return pill(
            `${total} ${total === 1 ? singular : kind}`,
            total === 0 && kind !== "voters" ? "amber" : "",
          );
        })
        .join("");
      if (level === "precinct") {
        const total = precincts.get(id).covered_codes;
        badges += pill(
          total === 0
            ? "no zip codes covered"
            : `${total} zip ${total === 1 ? "code" : "codes"} covered`,
          total === 0 ? "amber" : "",
        );
      }
      $("[data-assignment-counts]", row).innerHTML = badges;
      if (row.isConnected) filterGeographyWarnings();
    };
    renderAssignmentCounts();
    const child = { state: "county", county: "city", city: "precinct" }[level];
    let links = child
      ? link(
          "View " + geographyPlural[child],
          url("/geography", { level: child, [`${level}_id`]: id }),
        )
      : "";
    if (level === "city")
      links += link(
        "Constituencies",
        url("/geography", { level: "constituency", city_id: id }),
      );
    if (level === "precinct" && d.role === "Administrator")
      links += link("Manage", url("/precincts/manage", { precinct_id: id }));
    $("[data-geography-links]", row).innerHTML = links;
    $("[data-delete-geography]", row).href = url("/geography/delete", {
      level,
      unit_id: id,
    });
    const dirty = () => {
      save.hidden = cancel.hidden = controls.every(
        (input) => input.value === saved[input.name],
      );
    };
    const clearFeedback = () => {
      error.textContent = "";
      text("[data-save-status]", "", row);
      for (const input of controls) input.removeAttribute("aria-invalid");
    };
    for (const input of controls)
      input.addEventListener(input.tagName === "SELECT" ? "change" : "input", () => {
        if (input === select && level === "precinct") updateMappingChoices();
        clearFeedback();
        dirty();
      });
    form.addEventListener("reset", (event) => {
      event.preventDefault();
      for (const input of controls) input.value = saved[input.name];
      if (level === "precinct") updateMappingChoices(saved.constituency_id);
      clearFeedback();
      dirty();
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (save.disabled) return;
      const submission = new URLSearchParams(new FormData(form));
      clearFeedback();
      save.disabled = cancel.disabled = true;
      for (const input of controls) input.disabled = true;
      try {
        const response = await fetch(form.action, {
          method: "POST",
          body: submission,
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        });
        const payload = await response.json();
        if (!response.ok) {
          const errors = payload.data?.errors || {};
          for (const input of controls)
            if (errors[input.name]) input.setAttribute("aria-invalid", "true");
          throw new Error(
            Object.values(errors).join(" ") ||
              payload.data?.message ||
              payload.error ||
              `Unable to save this ${level}. Check the list before retrying.`,
          );
        }
        if (payload.screen !== "GeographyResultView")
          throw new Error(
            "Unable to confirm the save. Check the list before retrying.",
          );
        const mappingChanged =
          level === "precinct" &&
          saved.constituency_id !== submission.get("constituency_id");
        saved.name = name.value = payload.data.name;
        if (parent) saved.parent_id = select.value = submission.get("parent_id");
        else saved.code = code.value = submission.get("code").trim().toUpperCase();
        if (level === "precinct") {
          saved.constituency_id = submission.get("constituency_id");
          updateMappingChoices(saved.constituency_id);
        }
        updateLabels();
        text("[data-save-status]", `${label} saved.`, row);
        if (parent && d[`${parent}_id`] && saved.parent_id !== d[`${parent}_id`]) {
          row.remove();
          filterGeographyWarnings();
          message(
            `${label} saved. It is no longer in the selected ${parent} filter.`,
          );
        }
        if (mappingChanged) {
          const summary = await fetch(url("/geography", { level: "precinct" }), {
            headers: { Accept: "application/json" },
            credentials: "same-origin",
          });
          if (!summary.ok)
            throw new Error(
              "Precinct saved, but counts could not be refreshed. Reload the page.",
            );
          const updated = await summary.json();
          if (
            updated.screen !== "GeographyView" ||
            !updated.data.assignment_counts
          )
            throw new Error(
              "Precinct saved, but counts could not be refreshed. Reload the page.",
            );
          renderAssignmentCounts(updated.data.assignment_counts);
        }
      } catch (problem) {
        error.textContent = problem.message;
        error.focus();
      } finally {
        save.disabled = cancel.disabled = false;
        for (const input of controls) input.disabled = false;
        dirty();
      }
    });
    body.append(row);
  }
  filterGeographyWarnings();
}
screens.GeographyView = (d) => {
  const level = d.level,
    parent = geographyParent[level];
  const plural = geographyPlural[level];
  $("[data-warnings-only]").onchange = filterGeographyWarnings;
  text(".panel-head h2", plural[0].toUpperCase() + plural.slice(1));
  $$('nav[aria-label="Geography level"] a').forEach((a) => {
    if (new URL(a.href).searchParams.get("level") === level)
      a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  if (level === "precinct" && d.unassigned !== null)
    message(d.message || `${d.unassigned} voters have no assigned precinct.`);
  const f = $("[data-geography-filter]");
  f.hidden = !parent;
  if (parent) {
    const s = $("select", f);
    s.name = `${parent}_id`;
    selectOptions(
      "[data-geography-filter] select",
      geographyParentOptions(d, parent),
      d[`${parent}_id`],
      "All " + geographyPlural[parent],
    );
    fillForm(f, { level, [`${parent}_id`]: d[`${parent}_id`] });
  }
  setLink(
    "[data-add-geography]",
    level === "precinct"
      ? url("/precincts/new", { city_id: d.city_id })
      : url("/geography/new", {
          level,
          parent_id: parent ? d[`${parent}_id`] : "",
        }),
    "Add " + level,
  );
  geographyRows(d);
};
screens.GeographyFormView = (d) => {
  const editing = d.unit_id !== null,
    parent = geographyParent[d.level],
    f = $("main form");
  title((editing ? "Edit " : "Add ") + d.level);
  setLink(
    'main form a[href="/geography"]',
    url("/geography", { level: d.level }),
  );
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
  setLink(
    "[data-edit-geography]",
    url("/geography/edit", { level: "precinct", unit_id: id }),
  );
  title(detail.precinct.precinct_name, detail.city_name);
  facts("summary", [
    ["Constituency", detail.constituency_name || "Not mapped"],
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
    "managers",
    ["Manager", "Actions"],
    detail.managers.map(([manager_id, name]) => [
      e(name),
      removeForm("/precincts/manager/unassign", common, { manager_id }),
    ]),
  );
};
