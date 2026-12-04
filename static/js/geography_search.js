"use strict";

(() => {
  const rows = Array.from(document.querySelectorAll("#geography-rows tr"));
  if (!rows.length) return;

  const control = document.getElementById("geography-search-control");
  const search = document.getElementById("geography-search");
  const summary = document.getElementById("geography-summary");
  const defaultSummary = summary.textContent;

  function filter() {
    const query = search.value.trim().toLowerCase();
    let matches = 0;
    for (const row of rows) {
      row.hidden = !row.cells[0].textContent.toLowerCase().includes(query);
      if (!row.hidden) matches += 1;
    }
    summary.textContent = !query ? defaultSummary
      : matches === 0 ? "No records match this search."
        : `${matches} matching ${matches === 1 ? "record" : "records"}.`;
  }

  search.addEventListener("input", filter);
  window.addEventListener("pageshow", filter);
  control.hidden = false;
  filter();
})();
