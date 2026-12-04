import { renderBallotContents } from "./ballot_preview.js?v=4";
import { formatUtcTime } from "./local_time.js";

function element(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
}

export function ballotURL(path, pair) {
  const query = new URLSearchParams({
    election_id: pair.election_id,
    precinct_id: pair.precinct_id,
  });
  return `${path}?${query}`;
}

function title(pair) {
  return `${pair.election} · ${pair.precinct}`;
}

function displayTime(value) {
  return formatUtcTime(value) ?? value;
}

function facts(entries) {
  return element("dl", { class: "ballot-fields ballot-facts" },
    ...entries.map(([label, value]) => element("div", {},
      element("dt", {}, label), element("dd", {}, value),
    )),
  );
}

function statusBadge(status) {
  return element("span", { class: "ballot-badge" }, status ?? "Not generated");
}

function link(href, text) {
  return element("a", { href }, text);
}

function back(href, text = "Back to ballots") {
  return element("p", {}, link(href, text));
}

function list(rows, renderRow) {
  const items = rows.length ? rows.map(renderRow) : [element("li", {}, "No matching ballots.")];
  return element("ul", {}, ...items);
}

function input(name, value, attributes = {}) {
  return element("input", { name, value, ...attributes });
}

function label(text, control) {
  return element("label", {}, `${text} `, control);
}

function button(text) {
  return element("button", { type: "submit" }, text);
}

function actionForm(action, pair, csrf, text, ...fields) {
  return element("form", { action: `/ballots/${action}`, method: "post" },
    input("csrf_token", csrf, { type: "hidden" }),
    input("election_id", pair.election_id, { type: "hidden" }),
    input("precinct_id", pair.precinct_id, { type: "hidden" }),
    ...fields,
    button(text),
  );
}

function confirmation(text) {
  return element("p", {}, element("label", {},
    input("confirmed", "yes", { type: "checkbox", required: "" }), ` ${text}`,
  ));
}

function scheduleField(id, name, text, value) {
  return element("p", {},
    element("label", { for: id }, text),
    input(name, value.replace(" ", "T"), {
      id,
      type: "datetime-local",
      step: "1",
      "aria-describedby": "schedule-help",
      required: "",
    }),
  );
}

const lifecycle = [
  ["Draft", "Generated and awaiting approval."],
  ["Pending", "Approved and waiting for the opening time."],
  ["Active", "Voting is open until the cutoff."],
  ["Inactive", "Voting has closed."],
];

function statusTable(pairs) {
  if (!pairs.length) return element("p", {}, "No matching ballots.");
  const columns = ["Election", "Precinct", "Election date (UTC)", "Status", "Actions"];
  return element("div", {
    class: "table-scroll", role: "region", "aria-label": "Ballot status table", tabindex: "0",
  }, element("table", {},
    element("thead", {}, element("tr", {},
      ...columns.map(column => element("th", { scope: "col" }, column)),
    )),
    element("tbody", {}, ...pairs.map(pair => element("tr", {},
      element("td", {}, pair.election),
      element("td", {}, pair.precinct),
      element("td", {}, pair.election_date),
      element("td", {}, statusBadge(pair.status),
        ...(pair.outdated ? [element("p", { class: "ballot-meta" }, "Outdated · Voting unavailable")] : []),
      ),
      element("td", {}, element("div", { class: "ballot-row-actions" },
        link(ballotURL("/ballots", pair), "View status"),
        ...(pair.ready_for_approval ? [link(ballotURL("/ballots/approve", pair), "Review and approve")] : []),
        ...(pair.can_edit ? [link(ballotURL("/ballots/setup", pair), "Regenerate ballot")] : []),
      )),
    ))),
  ));
}

function renderStatus(data) {
  const heading = element("h2", {}, "Ballot status");
  if (!data.pairs) {
    const detail = element("div", {}, heading,
      back("/ballots", "Choose a ballot"),
      element("h3", {}, title(data)),
      element("p", { role: "status" }, statusBadge(data.status)),
    );
    if (data.outdated) {
      detail.append(element("p", { role: "alert" }, "Outdated. Voting unavailable."));
    }
    if (data.activation_start !== null) {
      detail.append(facts([
        ["Opening time", displayTime(data.activation_start)],
        ["Voting cutoff", displayTime(data.activation_end)],
      ]));
    }
    if (data.status) {
      detail.append(element("ol", { class: "ballot-lifecycle", "aria-label": "Ballot lifecycle" },
        ...lifecycle.map(([stage, description]) => element("li",
          stage === data.status ? { "aria-current": "step" } : {},
          element("strong", {}, stage), ` · ${description}`,
        )),
      ));
    }
    if (data.status) {
      detail.append(back(ballotURL("/ballots/preview", data), "View ballot"));
    }
    if (data.status === "Draft" && !data.outdated) {
      detail.append(back(ballotURL("/ballots/approve", data), "Review and approve"));
    }
    if (data.can_edit) {
      detail.append(element("p", {}, element("a", {
        class: "ballot-edit",
        href: ballotURL("/ballots/setup", data),
      }, "Regenerate ballot")));
    }
    return detail;
  }

  const search = { type: "search", maxlength: "255" };
  return element("div", {}, heading,
    element("form", { action: "/ballots", method: "get" },
      element("div", { class: "ballot-fields" },
        element("p", {}, label("Election name", input("election_name", data.election_name, search))),
        element("p", {}, label("Precinct or location", input("precinct_search", data.precinct_search, search))),
      ),
      button("Filter ballots"),
    ),
    statusTable(data.pairs),
  );
}

function renderCreate({ pairs }) {
  const content = element("div", {}, element("h2", {}, "Create ballot"));
  if (!pairs.length) {
    content.append(element("p", {}, "No upcoming election and precinct pairs need a ballot."));
    return content;
  }
  const elections = new Map(pairs.map(pair => [pair.election_id, pair.election]));
  const election = element("select", { name: "election_id" },
    ...Array.from(elections, ([id, name]) => element("option", { value: id }, name)),
  );
  const precinct = element("select", { name: "precinct_id" });
  const window = element("p", { role: "status" });
  const manage = link("/elections?tab=races", "Manage races and candidates in Elections");
  function showPrecincts() {
    const available = pairs.filter(pair => String(pair.election_id) === election.value);
    precinct.replaceChildren(...available.map(pair =>
      element("option", { value: pair.precinct_id }, pair.precinct),
    ));
    const { start, end } = available[0];
    window.textContent = `${displayTime(start)} to ${displayTime(end)}`;
    manage.href = `/elections?tab=races&election_id=${encodeURIComponent(election.value)}`;
  }
  election.addEventListener("change", showPrecincts);
  showPrecincts();
  content.append(element("form", { action: "/ballots/generate", method: "post" },
    element("div", { class: "ballot-fields" },
      element("p", {}, label("Election", election)),
      element("p", {}, label("Precinct", precinct)),
    ),
    element("h3", {}, "Election window"),
    window,
    element("p", {}, manage),
    button("Create ballot"),
  ));
  return content;
}

function renderSetup(data) {
  const saved = data.revision !== null;
  const content = element("div", {},
    element("h2", {}, saved ? "Regenerate ballot" : "Create ballot"),
    back("/ballots"),
    facts([["Election", data.election], ["Participating precinct", data.precinct]]),
    element("h3", {}, "Election window"),
    element("p", {}, `${displayTime(data.start)} to ${displayTime(data.end)}`),
    element("p", {}, "This ballot uses the races assigned to this precinct and their candidates. ",
      link(`/elections?tab=races&election_id=${data.election_id}`, "Manage races and candidates in Elections"),
    ),
    saved
      ? actionForm("setup", data, data.csrf, "Regenerate ballot",
        input("expected_revision", data.revision, { type: "hidden" }),
        confirmation("Regenerate from the current election configuration and clear any saved approval and schedule."),
      )
      : actionForm("generate", data, data.csrf, "Create ballot"),
  );
  return content;
}

function renderApproval(data) {
  const content = element("div", {},
    element("h2", {}, "Review and approve ballot"),
    back("/ballots/approve", "Choose a ballot to approve"),
    element("h3", {}, title(data)),
  );
  const review = element("div", { class: "ballot-review" });
  if (data.snapshot) review.append(renderBallotContents(data.snapshot));
  if (data.form) {
    const { revision, proof, csrf } = data.form;
    review.append(actionForm("activate", data, csrf, "Approve ballot",
      input("expected_revision", revision, { type: "hidden" }),
      input("proof", proof, { type: "hidden" }),
      element("h3", {}, "Voting schedule (UTC)"),
      element("p", { id: "schedule-help" }, "Times default to the election window. Keep any changes within that window."),
      scheduleField("opening", "local_start", "Opens", data.start),
      scheduleField("cutoff", "local_end", "Closes", data.end),
      confirmation("I reviewed this ballot and approve this voting interval."),
    ));
  } else {
    review.append(element("p", { role: "status" }, data.message));
  }
  content.append(review);
  return content;
}

const pickers = {
  "/ballots/preview": ["Preview a ballot", (pair) => pair.status !== null],
  "/ballots/approve": ["Choose a ballot to approve", (pair) => pair.ready_for_approval],
  "/ballots/setup": ["Manage saved ballots", (pair) => pair.can_edit],
};

export function renderScreen(path, data) {
  if (path === "/ballots") return renderStatus(data);
  if (path === "/ballots/new") return renderCreate(data);
  if (data.pairs) {
    const [heading, include] = pickers[path];
    return element("div", {}, element("h2", {}, heading),
      list(data.pairs.filter(include), (pair) => element("li", {},
        link(ballotURL(path, pair), title(pair)),
      )),
    );
  }
  if (path === "/ballots/setup") return renderSetup(data);
  if (path === "/ballots/approve") return renderApproval(data);
  throw new Error(`Unsupported ballot screen: ${path}`);
}
