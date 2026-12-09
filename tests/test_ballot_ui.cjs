"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

test("deactivation uses the form URL when its action control shadows the property", async () => {
  let submit, requested, redirected;
  const error = { textContent: "", focus() {} };
  const location = "/ballots?notice=deactivated";
  const context = {
    screens: {},
    document: {
      addEventListener(_name, listener) {
        submit = listener;
      },
    },
    $: () => error,
    FormData: class {
      constructor() {
        return new Map();
      }
    },
    URLSearchParams,
    fetch: async (url, options) => {
      requested = { url, body: options.body.toString() };
      return { ok: true, json: async () => ({ location }) };
    },
    location: {
      assign(url) {
        redirected = url;
      },
    },
  };
  vm.runInNewContext(
    fs.readFileSync(path.join(__dirname, "..", "views", "ballots.js"), "utf8"),
    context,
  );
  await submit({
    target: {
      action: { name: "action", value: "deactivate" },
      matches: () => true,
      getAttribute: (name) => (name === "action" ? "/ballots/activate" : null),
    },
    submitter: { name: "action", value: "deactivate", disabled: false },
    preventDefault() {},
  });
  assert.equal(requested.url, "/ballots/activate");
  assert.equal(requested.body, "action=deactivate");
  assert.equal(error.textContent, "");
  assert.equal(redirected, location);
});

for (const outcome of ["activated", "deactivated"]) {
  test(`the ballots list confirms when a ballot was ${outcome}`, async () => {
    let notice;
    const context = {
      screens: {},
      document: { addEventListener() {} },
      location: { href: `http://localhost/ballots?notice=${outcome}` },
      URL,
      fetchData: async () => ({ pairs: [] }),
      visible() {},
      fillForm() {},
      table() {},
      message(value) {
        notice = value;
      },
    };
    vm.runInNewContext(
      fs.readFileSync(path.join(__dirname, "..", "views", "ballots.js"), "utf8"),
      context,
    );
    await context.screens.ballots({});
    assert.equal(notice, `Ballot ${outcome} successfully.`);
  });
}
