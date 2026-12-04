from dataclasses import dataclass
from html import escape
from http import HTTPStatus

from controllers.base.navigation import account_navigation
from controllers.base.rendering import render_page, template
from controllers.base.response import Response
from controllers.geography_edit_views import edit_url
from models.geographic import GEOGRAPHY_LEVELS


# holds everything the delete page needs
# role = who's looking, decides the top tabs
# level = which kind of unit this is
# unit_id = the unit that would be deleted
# name = the unit's name, shown so they can see what they're about to delete
# csrf_token = the hidden token that proves the form came from this site
# blocked = the warning for a unit that can't be deleted, blank when it can be
# error = a problem with the last try, like a failed delete
# the form stays when there's an error so they can retry
# a blocked unit gets the warning and no delete button
@dataclass
class GeographyDeleteView:
    role: str
    level: str
    unit_id: int
    name: str
    csrf_token: str
    blocked: str = ""
    error: str = ""

    # puts the whole delete page together, every piece of text is made safe with escape
    def render(self, status: HTTPStatus = HTTPStatus.OK) -> Response:
        label = GEOGRAPHY_LEVELS[self.level]
        noun = label.lower()
        title = escape(f"Delete {noun}")
        link = escape(edit_url(self.level, self.unit_id))
        if self.blocked:
            blocked = template("geography/delete_blocked.html").substitute(
                message=escape(self.blocked)
            )
            question = escape(f"{label} {self.name}")
            form = ""
        else:
            blocked = (
                template("geography/delete_error.html").substitute(
                    message=escape(self.error)
                )
                if self.error
                else ""
            )
            question = escape(
                f"Are you sure you want to delete {noun} {self.name}? "
                "This can't be undone."
            )
            form = template("geography/delete_form.html").substitute(
                title=title,
                csrf_token=escape(self.csrf_token),
                level=escape(self.level),
                unit_id=self.unit_id,
                edit_url=link,
            )
        return render_page(
            "geography/delete.html",
            navigation=account_navigation("geography", self.role),
            status=status,
            title=title,
            edit_url=link,
            blocked=blocked,
            question=question,
            form=form,
        )
