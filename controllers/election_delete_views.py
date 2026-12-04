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

# what else goes with it, shown before they confirm
CASCADE_NOTES = {
    "elections": " Its races, candidates and precinct links are deleted too.",
    "races": " Its candidates and precinct links are deleted too.",
    "candidates": "",
}


# everything the delete page needs
# blocked = why it can't be deleted (no delete button), error = last try failed (form stays)
@dataclass
class ElectionDeleteView:
    role: str
    kind: str
    record_id: int
    name: str
    csrf_token: str
    blocked: str = ""
    error: str = ""

    # builds the page, everything goes through escape
    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        noun, _ = TAB_NOUNS[self.kind]
        title = escape(f"Delete {noun}")
        link = escape(EDIT_URLS[self.kind](self.record_id))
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
            question = escape(
                f"Are you sure you want to delete {noun} {self.name}? "
                f"This can't be undone.{CASCADE_NOTES[self.kind]}"
            )
            form = template("election/delete_form.html").substitute(
                title=title,
                csrf_token=escape(self.csrf_token),
                kind=escape(self.kind),
                record_id=self.record_id,
                edit_url=link,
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
