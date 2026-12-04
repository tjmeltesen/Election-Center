"use strict";

// S3-UC02 precinct picker: add a dropdown pick to a visible list where each
// entry carries a hidden precinct_ids input, so the form posts every pick.
(() => {
  for (const picker of document.querySelectorAll(".precinct-picker")) {
    const select = picker.querySelector(".precinct-search");
    const list = picker.querySelector(".precinct-list");
    const status = picker.querySelector(".precinct-picker-status");
    if (!select || !list) continue;

    const announce = (message) => {
      if (status) status.textContent = message;
    };

    const buildItem = (label, id) => {
      const item = document.createElement("li");
      const name = document.createElement("span");
      name.className = "precinct-name";
      name.textContent = label;
      const hidden = document.createElement("input");
      hidden.type = "hidden";
      hidden.name = "precinct_ids";
      hidden.value = id;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "remove-precinct";
      remove.setAttribute("aria-label", `Remove ${label}`);
      remove.textContent = "Remove";
      item.append(name, " ", hidden, remove);
      return item;
    };

    const add = () => {
      const id = select.value;
      if (!id) {
        announce("Pick a precinct from the list first.");
        return;
      }
      const label = select.options[select.selectedIndex].textContent.trim();
      const already = Array.from(
        list.querySelectorAll('input[name="precinct_ids"]'),
      ).some((hidden) => hidden.value === id);
      if (already) {
        announce(`${label} is already in the list.`);
        select.value = "";
        return;
      }
      list.append(buildItem(label, id));
      announce(`${label} added.`);
      select.value = "";
    };

    picker.querySelector(".add-precinct")?.addEventListener("click", add);

    list.addEventListener("click", (event) => {
      const button = event.target.closest(".remove-precinct");
      if (!button) return;
      const item = button.closest("li");
      const label = item?.querySelector(".precinct-name")?.textContent ?? "";
      item?.remove();
      announce(`${label} removed.`);
    });
  }
})();
