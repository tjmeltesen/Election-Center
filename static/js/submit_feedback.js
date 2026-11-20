"use strict";

(() => {
  const pending = new Map();
  const submitControls =
    'button:not([type]), button[type="submit"], input[type="submit"]';

  function restore(form) {
    const state = pending.get(form);
    if (!state) return;
    for (const [button, disabled] of state.buttons) button.disabled = disabled;
    if (state.submitter) {
      if (state.submitter.tagName === "INPUT")
        state.submitter.value = state.label;
      else state.submitter.textContent = state.label;
    }
    state.valueField?.remove();
    form.removeAttribute("aria-busy");
    state.status.textContent = "";
    pending.delete(form);
  }

  for (const form of document.querySelectorAll("form[data-submit-feedback]")) {
    const status = document.createElement("p");
    status.className = "submission-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    status.setAttribute("aria-atomic", "true");
    form.append(status);

    // Native validation runs before submit, including keyboard submission.
    form.addEventListener("submit", (event) => {
      if (event.defaultPrevented) return;
      if (pending.has(form)) {
        event.preventDefault();
        return;
      }
      const submitter = event.submitter;
      const buttons = Array.from(
        form.querySelectorAll(submitControls),
        (button) => [button, button.disabled],
      );
      const label = submitter
        ? submitter.tagName === "INPUT"
          ? submitter.value
          : submitter.textContent
        : "";
      let valueField;
      // Disabled buttons are omitted from POST data. Keep the chosen action.
      if (submitter?.name) {
        valueField = document.createElement("input");
        valueField.type = "hidden";
        valueField.name = submitter.name;
        valueField.value = submitter.value;
        form.append(valueField);
      }
      pending.set(form, { buttons, submitter, label, valueField, status });
      const message =
        submitter?.dataset.submitFeedback || form.dataset.submitFeedback;
      form.setAttribute("aria-busy", "true");
      status.textContent = message;
      for (const [button] of buttons) button.disabled = true;
      if (submitter) {
        if (submitter.tagName === "INPUT") submitter.value = message;
        else submitter.textContent = message;
      }
      // A later submit listener may cancel native navigation.
      queueMicrotask(() => {
        if (event.defaultPrevented) restore(form);
      });
    });
  }

  // A new error response has fresh controls; cached back/forward pages need reset.
  window.addEventListener("pageshow", () => {
    for (const form of pending.keys()) restore(form);
  });
})();
