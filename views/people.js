"use strict";

const roles = ["Administrator", "Poll Manager", "Voter"];
// Only an Administrator creates or manages Administrator and Poll Manager IDs.
const assignableRoles = (d) => (d.role === "Administrator" ? roles : ["Voter"]);
const canManageRole = (d, roleName) =>
  d.role === "Administrator" || roleName === "Voter";
const statuses = ["Pending", "Approved", "Denied", "Suspended"];
function personForm(d, action) {
  const values = d.account || {};
  selectOptions(
    '[name="carrier"]',
    (d.carriers || []).map((s) => [s, s.replaceAll("_", " ")]),
    values.carrier,
  );
  selectOptions(
    '[name="role_name"]',
    action === "/users/create" ? assignableRoles(d) : roles,
    values.role_name,
  );
  const f = $(`main form[action="${action}"]`);
  const hidden = { csrf_token: d.csrf_token };
  if (d.section) hidden.section = d.section;
  fillForm(f, { ...values, ...hidden }, d.errors);
}
screens.register = (d) => personForm(d, "/register");
screens.AccountCreationView = (d) => personForm(d, "/users/create");
function showAccountDetails(account) {
  for (const field of ["name", "dob", "email", "phone", "carrier"]) {
    const value = account[field] || "Not provided";
    text(
      `[data-profile="${field}"]`,
      field === "carrier" ? value.replaceAll("_", " ") : value,
    );
  }
}
screens.AccountProfileView = ({ account }) => {
  showAccountDetails(account);
  text('[data-profile="address"]', account.address || "Not provided");
  text(
    '[data-profile="zip"]',
    [account.zip_code, account.zip_plus4].filter(Boolean).join("-") || "Not provided",
  );
};
screens.AccountUpdateView = (d) => {
  const template = $(`#edit-${d.section}`);
  title(template.dataset.title);
  $("[data-profile-fields]").append(template.content.cloneNode(true));
  if (d.current_account) showAccountDetails(d.current_account);
  if (d.current_address) {
    const { address, zip_code, zip_plus4 } = d.current_address;
    text("[data-current-address]", address || "No address on file");
    text("[data-current-zip]", [zip_code, zip_plus4].filter(Boolean).join("-"));
  }
  const form = $('main form[action="/users/update"]');
  if (d.section !== "password") {
    form.append($("#profile-confirmation-template").content.cloneNode(true));
    $('button[type="submit"]', form).setAttribute("aria-haspopup", "dialog");
  }
  personForm(d, "/users/update");
  if (d.section === "password") return;
  const dialog = $("#confirm-profile-save");
  const password = $('[name="password"]', dialog);
  const openPrompt = () => {
    password.disabled = false;
    dialog.showModal();
  };
  form.addEventListener("submit", (event) => {
    if (dialog.open) return;
    event.preventDefault();
    openPrompt();
  });
  const closePrompt = () => {
    password.value = "";
    password.disabled = true;
    dialog.close();
  };
  $("[data-cancel-profile-save]", dialog).addEventListener("click", closePrompt);
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    closePrompt();
  });
  if (d.errors?.password) {
    text("#profile-password-error", d.errors.password);
    visible("#profile-password-error", true);
    openPrompt();
  }
};
function accountCredentialNotice(d) {
  message(
    {
      sent: "Temporary-password email submitted. The owner must change the password before using the account.",
      failed:
        "The account is saved, but its email could not be sent. You can resend it.",
      superseded: "Credentials have changed. No older password was sent.",
    }[d.result.notification_status],
  );
  visible("[data-resend]", d.result.notification_status === "failed");
  fillForm("[data-resend] form, form[data-resend]", {
    user_id: d.result.user_id,
    csrf_token: d.csrf_token,
  });
}
screens.AccountCreationResultView = (d) => {
  title(d.heading);
  accountCredentialNotice(d);
  setLink("[data-back]", "/users", "User accounts");
};
const EDITABLE_STATUSES = ["Approved", "Suspended"];
function inlineSelect(settings) {
  const options = settings.choices
    .map(
      ([value, label]) =>
        `<option value="${e(value)}"${
          String(value) === String(settings.selected) ? " selected" : ""
        }>${e(label)}</option>`,
    )
    .join("");
  return (
    `<form class="inline-change" method="post" action="${e(settings.action)}" data-inline="">` +
    `<input type="hidden" name="csrf_token" value="${e(settings.token)}" />` +
    `<input type="hidden" name="user_id" value="${e(settings.userId)}" />` +
    `<input type="hidden" name="return_to" value="${e(settings.returnTo)}" />` +
    `<select name="${e(settings.field)}" aria-label="${e(settings.label)} for account ${e(settings.userId)}">${options}</select>` +
    `<button class="button quiet" type="submit">Save</button></form>`
  );
}
function syncInlineForm(form) {
  const select = $("select", form);
  const button = $('button[type="submit"]', form);
  if (!select || !button) return;
  const saved = [...select.options].find((option) => option.defaultSelected);
  button.hidden = select.value === (saved ? saved.value : "");
}
screens.AccountListView = (d) => {
  selectOptions('[name="role"]', roles, d.query.role, "All roles");
  selectOptions('[name="status"]', statuses, d.query.status, "All statuses");
  fillForm("main form", d.query, d.errors);
  const result = d.result;
  const extras = result.extras || {};
  const precincts = result.precincts || [];
  const precinctNames = Object.fromEntries(
    precincts.map(([value, label]) => [value, label]),
  );
  const returnTo = new URLSearchParams({
    ...d.query,
    page: result.page,
  }).toString();
  const precinctCell = (a) => {
    if (a.role_name !== "Poll Manager") return "—";
    if (a.account_status !== "Approved" || !d.precinct_csrf_token)
      return e(precinctNames[a.precinct_id] || "None");
    return inlineSelect({
      action: "/users/account/precinct",
      token: d.precinct_csrf_token,
      userId: a.user_id,
      returnTo,
      field: "precinct_id",
      label: "Precinct",
      choices: [["", "No precinct"], ...precincts],
      selected: a.precinct_id ?? "",
    });
  };
  table(
    "records",
    ["Account", "Email", "Role", "Status", "Precinct", "ZIP", "Submitted", "Actions"],
    result.accounts.map((a) => {
      const extra = extras[a.user_id] || {};
      const editable =
        EDITABLE_STATUSES.includes(a.account_status) &&
        canManageRole(d, a.role_name) &&
        Boolean(d.role_csrf_token && d.status_csrf_token);
      const pending = a.account_status === "Pending";
      const actions = [];
      if (pending && extra.request_id && a.role_name === "Voter")
        actions.push(
          link(
            "Review application",
            url("/requests/review", { request_id: extra.request_id }),
          ),
        );
      actions.push(
        link(
          "Manage",
          url("/users/account", {
            ...d.query,
            page: result.page,
            user_id: a.user_id,
          }),
        ),
      );
      return [
        e(a.name),
        e(a.email),
        editable
          ? inlineSelect({
              action: "/users/account/role",
              token: d.role_csrf_token,
              userId: a.user_id,
              returnTo,
              field: "role_name",
              label: "Role",
              choices: assignableRoles(d).map((role) => [role, role]),
              selected: a.role_name,
            })
          : e(a.role_name),
        editable
          ? inlineSelect({
              action: "/users/account/status",
              token: d.status_csrf_token,
              userId: a.user_id,
              returnTo,
              field: "account_status",
              label: "Status",
              choices: EDITABLE_STATUSES.map((item) => [item, item]),
              selected: a.account_status,
            })
          : pill(a.account_status),
        precinctCell(a),
        e(extra.zip_code || "") || "—",
        pending && extra.submitted_at ? e(dateTime(extra.submitted_at)) : "—",
        actions.join(""),
      ];
    }),
  );
  const records = $('[data-table="records"]');
  $$("form[data-inline]", records).forEach(syncInlineForm);
  records.onchange = (event) => {
    const form = event.target.closest("form[data-inline]");
    if (form) syncInlineForm(form);
  };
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
  selectOptions('[name="role_name"]', assignableRoles(d), a.role_name);
  selectOptions(
    '[name="account_status"]',
    ["Approved", "Suspended"],
    a.account_status,
  );
  const roleForm = $('form[action="/users/account/role"]'),
    statusForm = $('form[action="/users/account/status"]');
  const manageable = canManageRole(d, a.role_name);
  roleForm.hidden = !d.role_csrf_token || !manageable;
  statusForm.hidden = !d.status_csrf_token || !manageable;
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
  visible("[data-resend]", d.resend_user_id !== null && manageable);
  fillForm("[data-resend] form", {
    user_id: d.resend_user_id,
    csrf_token: d.csrf_token,
  });
};
screens["request-review"] = (d) => {
  if (!d.request_id) return;
  visible("[data-review-details]", true);
  visible("[data-review-decision]", d.decision_open);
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
