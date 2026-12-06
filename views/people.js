"use strict";

const roles = ["Administrator", "Poll Manager", "Voter"];
const statuses = ["Pending", "Approved", "Denied", "Suspended"];
function personForm(d, action) {
  const values = d.account || {};
  selectOptions(
    '[name="carrier"]',
    (d.carriers || []).map((s) => [s, s.replaceAll("_", " ")]),
    values.carrier,
  );
  selectOptions('[name="role_name"]', roles, values.role_name);
  const f = $(`main form[action="${action}"]`);
  fillForm(f, { ...values, csrf_token: d.csrf_token }, d.errors);
}
screens.register = (d) => personForm(d, "/register");
screens.AccountCreationView = (d) => personForm(d, "/users/create");
screens.AccountUpdateView = (d) => personForm(d, "/users/update");
screens.AccountCreationResultView = (d) => {
  title(d.heading);
  text(
    "[data-result-message]",
    {
      sent: "Temporary-password email submitted. The owner must change the password before using the account.",
      failed:
        "The account is saved, but its email could not be sent. You can resend it.",
      superseded: "Credentials have changed. No older password was sent.",
    }[d.result.notification_status],
  );
  visible("[data-resend]", d.result.notification_status === "failed");
  fillForm("[data-resend] form", {
    user_id: d.result.user_id,
    csrf_token: d.csrf_token,
  });
  setLink("[data-back]", "/users", "User accounts");
};
screens.AccountListView = (d) => {
  selectOptions('[name="role"]', roles, d.query.role, "All roles");
  selectOptions('[name="status"]', statuses, d.query.status, "All statuses");
  fillForm("main form", d.query);
  table(
    "records",
    ["Name", "Email", "Role", "Status", "Actions"],
    d.result.accounts.map((a) => [
      e(a.name),
      e(a.email),
      e(a.role_name),
      pill(a.account_status),
      link(
        "Manage",
        url("/users/account", {
          ...d.query,
          page: d.result.page,
          user_id: a.user_id,
        }),
      ),
    ]),
  );
  pagination(d.result, "/users", d.query);
};
screens.AccountDetailView = (d) => {
  const a = d.account;
  if (!a) {
    visible("main form", false);
    return;
  }
  title(a.name);
  facts("summary", [
    ["Email", a.email],
    ["User ID", a.user_id],
    ["Role", a.role_name],
    ["Status", a.account_status],
  ]);
  selectOptions('[name="role_name"]', roles, a.role_name);
  selectOptions(
    '[name="account_status"]',
    ["Approved", "Suspended"],
    a.account_status,
  );
  const roleForm = $('form[action="/users/account/role"]'),
    statusForm = $('form[action="/users/account/status"]');
  roleForm.hidden = !d.role_csrf_token;
  statusForm.hidden = !d.status_csrf_token;
  fillForm(roleForm, {
    user_id: a.user_id,
    role_name: a.role_name,
    csrf_token: d.role_csrf_token,
  });
  fillForm(statusForm, {
    user_id: a.user_id,
    account_status: a.account_status,
    csrf_token: d.status_csrf_token,
  });
  visible("[data-resend]", d.resend_user_id !== null);
  fillForm("[data-resend] form", {
    user_id: d.resend_user_id,
    csrf_token: d.csrf_token,
  });
};
screens.PendingRequestView = (d) => {
  selectOptions(
    '[name="role"]',
    d.reviewer_role === "Administrator" ? roles : ["Voter"],
    d.filters.role,
    "All roles",
  );
  fillForm("main form", d.filters, d.errors);
  table(
    "records",
    ["Applicant", "Submitted", "ZIP code", "Role"],
    (d.result?.requests || []).map((item) => [
      item.role_name === "Voter"
        ? link(
            item.name,
            url("/requests/review", { request_id: item.request_id }),
          )
        : e(item.name),
      e(dateTime(item.submitted_at)),
      e(item.zip_code),
      e(item.role_name),
    ]),
  );
  pagination(d.result, "/requests/pending", d.filters);
};
screens["request-review"] = (d) => {
  title(d.name);
  facts("summary", [
    ["Email", d.email],
    ["Phone", d.phone],
    ["Date of birth", d.dob],
    ["Address", d.street],
    ["ZIP code", d.zip_code],
  ]);
  const root = $("[data-documents]");
  root.replaceChildren();
  for (const doc of d.documents) {
    const card = document.createElement("section");
    card.className = "mini-card";
    const label = document.createElement("h3");
    label.textContent = `Document ${doc.number}`;
    card.append(label);
    if (doc.available) {
      const a = document.createElement("a");
      a.className = "button secondary";
      a.href = url("/requests/document", {
        request_id: d.request_id,
        evidence_id: doc.evidence_id,
      });
      a.textContent = "Open evidence";
      card.append(a);
    } else {
      const p = document.createElement("p");
      p.textContent = "Document is missing or unreadable.";
      card.append(p);
    }
    root.append(card);
  }
  fillForm("main form", { request_id: d.request_id });
  $("[data-approve]").disabled = !d.can_approve;
};
const searchLabels = {
  name: "Name",
  voter_id: "Voter ID",
  min_age: "Minimum age",
  max_age: "Maximum age",
  state_id: "State",
  county_id: "County",
  city_id: "City",
  zip: "ZIP code",
  precinct_id: "Precinct",
  status: "Registration status",
};
screens.VoterSearchView = (d) => {
  const request = d.request,
    values = { ...request.criteria, ...request.values },
    current = { ...values, sort: request.sort, dir: request.direction };
  for (const [key, list] of Object.entries({
    state_id: "states",
    county_id: "counties",
    city_id: "cities",
    precinct_id: "precincts",
  }))
    selectOptions(
      `[name="${key}"]`,
      d.options[list].map((item) => [
        item.id,
        `${item.label}${item.group ? ` (${item.group})` : ""}`,
      ]),
      values[key],
      "All " + list,
    );
  selectOptions('[name="status"]', statuses, values.status, "All statuses");
  fillForm(
    "main form",
    { ...values, sort: request.sort, dir: request.direction },
    request.errors,
  );
  showErrors(request.errors);
  const columns = {
    voter_id: "Voter ID",
    name: "Name",
    zip: "ZIP code",
    precinct: "Precinct",
    status: "Registration status",
  };
  const headers = Object.entries(columns).map(([key, label]) => ({
    sort:
      request.sort === key
        ? request.direction === "asc"
          ? "ascending"
          : "descending"
        : "none",
    html: link(
      label,
      url("/voters", {
        ...current,
        sort: key,
        dir:
          request.sort === key && request.direction === "asc" ? "desc" : "asc",
      }),
    ),
  }));
  table(
    "records",
    headers,
    (d.result?.voters || []).map((item) => [
      e(item.voter_id),
      link(
        item.name,
        url("/voters/profile", {
          ...current,
          page: d.result.page,
          user_id: item.voter_id,
        }),
      ),
      e(item.zip || "Unassigned"),
      e(item.precinct || "Unassigned"),
      pill(item.status),
    ]),
  );
  pagination(d.result, "/voters", current);
  const chips = $("[data-filter-chips]");
  chips.replaceChildren();
  Object.entries(values)
    .filter(([, v]) => v !== null && v !== "")
    .forEach(([key, value]) => {
      const a = document.createElement("a");
      a.className = "button quiet";
      a.href = url("/voters", { ...current, [key]: "" });
      a.textContent = `Remove ${searchLabels[key] || key}: ${value} ×`;
      chips.append(a);
    });
};
screens.VoterProfileView = (d) => {
  facts(
    "summary",
    (d.fields || []).map((item) => [item.label, item.value]),
  );
  visible(
    "[data-limited-profile]",
    Boolean(d.fields) && d.role !== "Administrator",
  );
  setLink(".back-link", d.back_url, "Back to voter directory");
};
