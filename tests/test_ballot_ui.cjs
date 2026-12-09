"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

test("deactivation uses the form URL when its action control shadows the property", async () => {
  let submit, requested, redirected;
  const error = { textContent: "", focus() {} };
  const location = "/ballots?election_id=7&precinct_id=3";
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
