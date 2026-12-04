from dataclasses import dataclass
from html import escape
from http import HTTPStatus

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from controllers.election_views import (
    TAB_NOUNS,
    candidate_edit_url,
    election_edit_url,
    race_edit_url,
)

# link back to each kind's edit form
EDIT_URLS = {
    "elections": election_edit_url,
    "races": race_edit_url,
    "candidates": candidate_edit_url,
}


@dataclass
class ElectionReleaseView:
    role: str
    record_id: int
    name: str
    csrf_token: str
    blocked: str = ""
    error: str = ""

    # builds the page, everything goes through escape
    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        noun = "race"
        title = escape(f"Release {noun}")
        link = escape(race_edit_url(self.record_id))
        if self.blocked:
            blocked = template("election/delete_blocked.html").substitute(
                message=escape(self.blocked)
            )
            question = escape(f"{noun.capitalize()} {self.name}")
            form = ""
        else:
            blocked = (
                template("election/delete_error.html").substitute(
                    message=escape(self.error)
                )
                if self.error
                else ""
            )
            question = escape(f"Are you sure you want to release {noun} {self.name}? ")
            form = template("election/release_form.html").substitute(
                title=title,
                csrf_token=escape(self.csrf_token),
                race_id=self.record_id,
                race_url=link,
            )
        return render_page(
            "election/delete.html",
            navigation=account_navigation("elections", self.role),
            status=status,
            title=title,
            edit_url=link,
            blocked=blocked,
            question=question,
            form=form,
        )
