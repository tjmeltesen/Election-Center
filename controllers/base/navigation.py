"""Shared navigation between authenticated account sections."""

from controllers.base.rendering import template


def account_navigation(active: str, role: str) -> str:
    sections = [("home", "/home", "Home")]
    sections.append(("account_settings", "/account_settings", "Account Settings"))
    if role == "Administrator":
        sections.append(("users", "/users", "User Management"))
    if role in {"Administrator", "Poll Manager"}:
        sections.append(("requests", "/requests/pending", "Pending Requests"))
        # admins and poll managers also get the geography tab
        sections.append(("geography", "/geography", "Electoral Geography"))
        # and the election setup tab
        sections.append(("elections", "/elections", "Elections"))
        sections.append(("ballots", "/ballots", "Ballot System"))
        sections.append(("voters", "/voters", "Voter Search"))
    if role == "Administrator":
        sections.append(("precincts", "/precincts", "Precincts"))
    if role == "Voter":
        sections.append(("vote", "/vote", "Vote"))
    item = template("navigation/item.html")
    items = []
    for section, url, label in sections:
        items.append(
            item.substitute(
                url=url,
                label=label,
                active=" active" if section == active else "",
                current=' aria-current="page"' if section == active else "",
            )
        )
    return template("navigation/tabs.html").substitute(items="".join(items))
