import { renderPreview } from "./ballot_preview.js?v=4";
import { ballotURL, renderScreen } from "./ballot_screens.js?v=8";

const app = document.getElementById("ballot-app");
const tabs = document.getElementById("ballot-tabs");
const status = document.getElementById("ballot-status");
const errors = document.getElementById("ballot-errors");
const screen = document.getElementById("ballot-screen");
const pages = new Set([
  "/ballots", "/ballots/new", "/ballots/preview", "/ballots/approve", "/ballots/setup",
]);
const actions = new Set([
  "/ballots/setup", "/ballots/generate", "/ballots/activate",
]);
const unavailable = "Ballot temporarily unavailable. Please try again.";
let currentRequest;
let pendingSubmission;

function link(label, href) {
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.textContent = label;
  return anchor;
}

const isAdmin = app.dataset.role === "Administrator";
function renderTabs(url, isNewSetup = false) {
  const entries = [
    ["Approve", "/ballots/approve"],
    ["Status", "/ballots"],
  ];
  if (isAdmin) entries.unshift(["Create", "/ballots/new"]);
  const pair = {
    election_id: url.searchParams.get("election_id"),
    precinct_id: url.searchParams.get("precinct_id"),
  };
  const activePath = isNewSetup ? "/ballots/new"
    : url.pathname === "/ballots/preview" || url.pathname === "/ballots/setup"
      ? "/ballots" : url.pathname;
  tabs.replaceChildren();
  for (const [label, path] of entries) {
    const href = path !== "/ballots/new" && pair.election_id && pair.precinct_id
      ? ballotURL(path, pair) : path;
    const item = document.createElement("li");
    const anchor = link(label, href);
    item.className = "nav-item";
    anchor.className = "nav-link";
    if (activePath === path) {
      anchor.classList.add("active");
      anchor.setAttribute("aria-current", "page");
    }
    item.append(anchor);
    tabs.append(item);
  }
}

async function readResponse(response) {
  const type = response.headers.get("Content-Type") ?? "";
  const data = type.includes("application/json") ? await response.json() : null;
  if (!response.ok || !data) {
    const message = {
      401: "Sign in again to use the Ballot System.",
      403: "Access denied.",
    }[response.status];
    return { error: data?.error ?? message ?? unavailable };
  }
  return data;
}

async function loadApproval(url, signal) {
  // The preview response sets the signed, session-bound review cookie.
  const preview = await readResponse(await fetch(`/ballots/preview/data${url.search}`, { signal }));
  if (preview.error) return preview;
  const approval = await readResponse(await fetch(`/ballots/approve/data${url.search}`, { signal }));
  if (approval.error) return approval;
  if (approval.form && approval.form.revision !== preview.snapshot?.revision) {
    return { error: "The ballot changed while loading. Reopen this ballot to review the latest revision." };
  }
  if (!approval.form && preview.status === "Draft" && !preview.outdated) {
    approval.message = "This draft could not be opened for approval. Reopen it to check the latest revision.";
  }
  return { ...approval, snapshot: preview.snapshot };
}

function focusHeading() {
  const heading = screen.querySelector("h2");
  if (heading) {
    heading.tabIndex = -1;
    heading.focus();
  }
}

async function navigate(url, { push = false, focus = true } = {}) {
  if (push && url.href !== location.href) history.pushState(null, "", url);
  currentRequest?.abort();
  const request = new AbortController();
  currentRequest = request;
  const path = url.pathname;
  const picker = path !== "/ballots" && path !== "/ballots/new" &&
    !url.searchParams.get("election_id") && !url.searchParams.get("precinct_id");
  renderTabs(url);
  errors.textContent = "";
  screen.replaceChildren();
  status.textContent = "Loading ballots…";
  try {
    const data = path === "/ballots/approve" && !picker
      ? await loadApproval(url, request.signal)
      : await readResponse(await fetch(
        picker ? "/ballots/data" : `${path}/data${url.search}`, { signal: request.signal },
      ));
    if (request.signal.aborted) return;
    if (data.error) {
      errors.textContent = data.error;
    } else {
      if (path === "/ballots/setup" && data.revision === null) renderTabs(url, true);
      const view = path === "/ballots/preview" && !data.pairs
        ? renderPreview(data) : renderScreen(path, data);
      screen.append(view);
    }
  } catch {
    if (!request.signal.aborted) errors.textContent = unavailable;
  } finally {
    if (!request.signal.aborted) {
      status.textContent = "";
      if (focus) {
        if (errors.textContent) errors.focus();
        else focusHeading();
      }
    }
  }
}

app.addEventListener("click", (event) => {
  const anchor = event.target.closest("a[href]");
  if (!anchor || event.defaultPrevented || event.button !== 0 ||
      event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
      anchor.target || anchor.hasAttribute("download")) return;
  const url = new URL(anchor.href);
  if (url.origin !== location.origin || !pages.has(url.pathname)) return;
  event.preventDefault();
  navigate(url, { push: true });
});

function setApprovalError(form, invalid) {
  for (const input of form.querySelectorAll("#opening, #cutoff")) {
    if (invalid) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
    input.setAttribute("aria-describedby", invalid ? "schedule-help ballot-errors" : "schedule-help");
  }
}

app.addEventListener("submit", async (event) => {
  const form = event.target;
  const url = new URL(form.action);
  if (url.origin !== location.origin || event.defaultPrevented) return;
  const isGet = form.method === "get";
  if (!(isGet ? pages : actions).has(url.pathname)) return;
  event.preventDefault();
  const view = currentRequest;
  if (pendingSubmission === view) return;
  const fields = new URLSearchParams(new FormData(form, event.submitter));
  if (isGet) {
    url.search = fields;
    navigate(url, { push: true });
    return;
  }
  pendingSubmission = view;
  const submitter = event.submitter;
  if (submitter) submitter.disabled = true;
  form.setAttribute("aria-busy", "true");
  errors.textContent = "";
  status.textContent = "Saving…";
  setApprovalError(form, false);
  try {
    if (url.pathname === "/ballots/generate" && !fields.has("csrf_token")) {
      const setupURL = ballotURL("/ballots/setup/data", {
        election_id: fields.get("election_id"),
        precinct_id: fields.get("precinct_id"),
      });
      const setup = await readResponse(await fetch(setupURL, { signal: view.signal }));
      if (currentRequest !== view) return;
      if (setup.error) {
        errors.textContent = setup.error;
        return;
      }
      if (setup.revision !== null) {
        navigate(new URL(ballotURL("/ballots/approve", setup), location.origin), { push: true });
        return;
      }
      fields.set("csrf_token", setup.csrf);
    }
    const response = await fetch(url, {
      method: "POST",
      body: fields,
    });
    const data = await readResponse(response);
    if (currentRequest !== view) return;
    if (data.error) {
      errors.textContent = data.error;
      if (response.status === 400) setApprovalError(form, true);
    } else {
      const destination = new URL(data.location, location.origin);
      if (destination.origin !== location.origin || !pages.has(destination.pathname)) {
        throw new Error("Invalid ballot location.");
      }
      if (url.pathname === "/ballots/generate" || url.pathname === "/ballots/setup") {
        destination.pathname = "/ballots/approve";
      }
      navigate(destination, { push: true });
    }
  } catch {
    if (currentRequest === view) errors.textContent = unavailable;
  } finally {
    if (pendingSubmission === view) pendingSubmission = null;
    if (submitter) submitter.disabled = false;
    form.removeAttribute("aria-busy");
    if (currentRequest === view) {
      status.textContent = "";
      if (errors.textContent) errors.focus();
    }
  }
});

window.addEventListener("popstate", () => navigate(new URL(location.href)));
navigate(new URL(location.href), { focus: false });
