function appendText(parent, tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  parent.append(element);
  return element;
}

export function renderPreview({ snapshot, status, outdated }) {
  const content = document.createDocumentFragment();
  appendText(content, "h2", "Ballot preview");
  const back = appendText(
    content.appendChild(document.createElement("p")),
    "a",
    "Back to ballot status",
  );
  back.href = "/ballots";
  if (status) appendText(content, "p", status).setAttribute("role", "status");
  if (outdated) {
    appendText(content, "p", "Outdated. Voting unavailable.").setAttribute(
      "role", "alert",
    );
  }
  if (!snapshot) {
    appendText(content, "p", "No ballot has been generated for this precinct.");
    return content;
  }

  appendText(content, "p", `${snapshot.election_name} · ${snapshot.precinct_name}`);
  content.append(renderBallotContents(snapshot));
  return content;
}

export function renderBallotContents(snapshot) {
  const section = document.createElement("section");
  section.setAttribute("aria-labelledby", "snapshot-title");
  const title = appendText(section, "h3", "Ballot contents");
  title.id = "snapshot-title";
  appendText(section, "p", `Ballot revision ${snapshot.revision}`).className = "ballot-meta";
  for (const race of snapshot.races) {
    const contest = document.createElement("section");
    contest.className = "ballot-contest";
    appendText(contest, "h4", race.name);
    appendText(contest, "p", "Vote for one. You may skip this race.");
    const candidates = document.createElement("ul");
    for (const candidate of race.candidates) {
      appendText(candidates, "li", candidate.name);
    }
    contest.append(candidates);
    section.append(contest);
  }
  return section;
}
