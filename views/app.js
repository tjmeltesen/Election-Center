"use strict";

// HTML owns the screens. These helpers bind values and render repeated records.
const screens = {};
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const e = (value = "") =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const link = (label, href, style = "quiet") =>
  `<a class="button ${style}" href="${e(href)}">${e(label)}</a>`;
const pill = (value, style = "") =>
  `<span class="pill${style ? " " + e(style) : ""}">${e(value)}</span>`;
const url = (path, values = {}) =>
  path +
  "?" +
  new URLSearchParams(
    Object.entries(values).filter(
      ([, v]) => v !== undefined && v !== null && v !== "",
    ),
  );
const centralTimeZone = "America/Chicago";
const utcDate = (value) =>
  new Date(
    /(?:Z|[+-]\d\d:?\d\d)$/.test(value)
      ? value
      : value.replace(" ", "T") + "Z",
  );
const dateTime = (value) =>
  value
    ? utcDate(value).toLocaleString("en-US", {
        timeZone: centralTimeZone,
        timeZoneName: "short",
      })
    : "Not set";
function centralDateTimeInput(value) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone: centralTimeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    })
      .formatToParts(utcDate(value))
      .map(({ type, value }) => [type, value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
}
function text(selector, value, root = document) {
  const node = $(selector, root);
  if (node) node.textContent = value ?? "";
}
function visible(selector, show, root = document) {
  $$(selector, root).forEach((node) => {
    node.hidden = !show;
  });
}
function message(value) {
  text("#page-message p", value);
  visible("#page-message", Boolean(value));
}
function title(value, detail) {
  if (value) text("main h1", value);
  if (detail !== undefined) text(".page-heading .heading-line p", detail);
}
function setLink(selector, href, label) {
  const node = $(selector);
  if (!node) return;
  node.href = href;
  if (label) node.textContent = label;
}
function fillForm(selector, values = {}, errors = {}) {
  const root = typeof selector === "string" ? $(selector) : selector;
  if (!root) return;
  for (const control of $$("[name]", root)) {
    const name = control.name;
    if (control.type === "hidden")
      control.disabled = !Object.hasOwn(values, name);
    if (Object.hasOwn(values, name) && control.type !== "file") {
      if (control.type === "checkbox" || control.type === "radio")
        control.checked = String(values[name]) === control.value;
      else if (control.tagName === "SELECT") {
        $$("option", control).forEach((option) => {
          if (String(option.value) === String(values[name]))
            option.setAttribute("selected", "");
          else option.removeAttribute("selected");
        });
      } else control.value = values[name] ?? "";
    }
    control.removeAttribute("aria-invalid");
    if (errors[name]) control.setAttribute("aria-invalid", "true");
  }
}
function showErrors(errors = {}) {
  const list = $("#page-errors ul");
  list.replaceChildren();
  Object.values(errors).forEach((value) => {
    const item = document.createElement("li");
    item.textContent = value;
    list.append(item);
  });
  visible("#page-errors", list.children.length > 0);
  if (list.children.length) $("#page-errors").focus();
}
function selectOptions(
  selector,
  records,
  selected = "",
  empty = "Select an option",
) {
  const select = $(selector);
  if (!select) return;
  select.replaceChildren();
  for (const [value, label] of [
    ["", empty],
    ...(records || []).map((item) =>
      Array.isArray(item) ? item : [item, item],
    ),
  ]) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    if (String(value) === String(selected)) option.setAttribute("selected", "");
    select.append(option);
  }
}
function facts(name, pairs) {
  const container = $(`[data-facts="${name}"]`);
  if (!container) return;
  container.replaceChildren();
  for (const [label, value] of pairs) {
    const row = $("#fact-template").content.firstElementChild.cloneNode(true);
    text("dt", label, row);
    text("dd", value ?? "Not provided", row);
    container.append(row);
  }
}
function table(name, headers, rows) {
  const element = $(`[data-table="${name}"]`);
  if (!element) return;
  $("thead tr", element).innerHTML = headers
    .map((header) =>
      typeof header === "object"
        ? `<th scope="col" aria-sort="${e(header.sort)}">${header.html}</th>`
        : `<th scope="col">${e(header)}</th>`,
    )
    .join("");
  $("tbody", element).innerHTML = rows
    .map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`)
    .join("");
  visible(`[data-empty="${name}"]`, !rows.length);
}
function pagination(result, path, query = {}) {
  const root = $("[data-pagination]");
  if (!root) return;
  root.replaceChildren();
  if (!result?.total) return;
  const append = (label, href) => {
    const a = document.createElement("a");
    a.className = "button secondary";
    a.href = href;
    a.textContent = label;
    root.append(a);
  };
  if (result.page > 1)
    append("Previous", url(path, { ...query, page: result.page - 1 }));
  const summary = document.createElement("span");
  summary.textContent = `Page ${result.page} of ${result.pages} · ${result.total} records`;
  root.append(summary);
  if (result.page < result.pages)
    append("Next", url(path, { ...query, page: result.page + 1 }));
}
async function fetchData(path) {
  const response = await fetch(path, {
    headers: { Accept: "application/json" },
    cache: "no-store",
    credentials: "same-origin",
  });
  const payload = await response.json();
  if (!response.ok)
    throw new Error(
      payload.error || payload.data?.message || "Unable to load election data.",
    );
  return payload;
}
function site(data, screen) {
  const role = data.role || data.reviewer_role || "";
  visible("[data-public]", !role);
  visible("[data-authenticated]", Boolean(role));
  text(
    "[data-account-name]",
    data.account_name || (screen === "home" ? data.name : "") || role,
  );
  text("[data-account-role]", role);
  $$("[data-roles]").forEach((node) => {
    node.hidden = !node.dataset.roles.split(",").includes(role);
  });
  visible("[data-admin]", role === "Administrator");
  text('.account-navigation a[href="/home"]', "Home");
  const nav = $(".account-navigation .nav-tabs");
  if (nav && ["Administrator", "Poll Manager", "Voter"].includes(role)) {
    const item = document.createElement("li");
    const results = document.createElement("a");
    results.className = "nav-link";
    results.href = "/results";
    results.textContent = "Election results";
    item.append(results);
    nav.append(item);
  }
  const currentPath =
    screen === "home"
      ? "/home"
      : location.pathname.startsWith("/precincts") ||
          location.pathname.startsWith("/geography")
        ? "/geography"
        : location.pathname;
  $$("nav .nav-link").forEach((a) => {
    if (a.getAttribute("href") === currentPath) {
      a.classList.add("active");
      a.setAttribute("aria-current", "page");
    }
  });
}
screens.landing = () => {};
screens.help = () => {};
screens["voting-guide"] = () => {};
screens.home = async (d) => {
  if (d.role === "Voter") {
    title(`Welcome, ${d.name}`);
    const { data } = await fetchData("/vote?overview=1");
    const { in_progress: inProgress, upcoming } = data.schedule;
    const ballots = new Map(
      data.elections.map((item) => [item.election_id, item]),
    );
    text(
      "[data-home-precinct]",
      data.elections[0]?.precinct_name ||
        "No election precinct assigned",
    );
    const headers = ["Election", "Opens", "Closes"];
    const electionCells = (item) => [
      e(item.name),
      e(dateTime(item.start_date)),
      e(dateTime(item.end_date)),
    ];
    table(
      "in-progress",
      [...headers, "Your ballot"],
      inProgress.map((item) => {
        const ballot = ballots.get(item.election_id);
        const action =
          ballot?.state === "Open"
            ? link(
                "Open ballot",
                url("/vote/ballot", { election_id: item.election_id }),
              )
            : pill(ballot?.state || "No ballot available");
        return [...electionCells(item), action];
      }),
    );
    table("upcoming", headers, upcoming.map(electionCells));
    visible("[data-in-progress-elections]", inProgress.length > 0);
    visible("[data-upcoming-elections]", upcoming.length > 0);
    visible("[data-no-elections]", inProgress.length === 0 && upcoming.length === 0);
  }
};
screens["sign-in"] = (d) => fillForm("form", d);
screens.RecoveryRequestView = (d) => fillForm("form", d);
screens.CodeConfirmationView = () => {};
screens.NewPasswordView = () => fillForm("form");
screens.PasswordSetupView = (d) => {
  const f = $("form");
  f.action = "/password-setup";
  fillForm(f, d);
};
screens.message = (d) => {
  title(d.title);
  text("[data-result-message]", d.message);
};
for (const name of ["ElectionResultView", "GeographyResultView"])
  screens[name] = (d) => {
    title(`${d.name} ${d.outcome}`);
    text("[data-result-message]", `The record was ${d.outcome}.`);
    setLink(
      "[data-back]",
      name === "ElectionResultView"
        ? "/elections"
        : url("/geography", { level: d.level }),
      "Back to records",
    );
  };
document.addEventListener("DOMContentLoaded", async () => {
  try {
    const payload = JSON.parse($("#page-data").textContent);
    site(payload.data, payload.screen);
    message(payload.data.message);
    showErrors(payload.data.errors);
    const hydrate = screens[payload.screen];
    if (!hydrate) throw new Error("This screen is unavailable.");
    await hydrate(payload.data);
    document.title =
      ($("main h1")?.textContent || "Elections Center") + " · Elections Center";
  } catch (error) {
    message(error.message);
  }
});
