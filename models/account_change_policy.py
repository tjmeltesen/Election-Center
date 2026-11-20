"""Account-management rules shared by every account-model update."""

from typing import TYPE_CHECKING

from models.dbservice import DBService
from services.security.submissionValidation import ALLOWED_ROLES

if TYPE_CHECKING:
    from models.accountdata import AccountData


def require_account_change(
    previous: "AccountData",
    proposed: "AccountData",
    actor_user_id: int,
) -> None:
    """Validate management state and preserve usable administration before writes."""
    if proposed.role_name not in ALLOWED_ROLES:
        raise ValueError("Select exactly one supported role.")
    if previous.account_status not in {"Approved", "Suspended"}:
        raise PermissionError("Only Approved or Suspended accounts can be managed.")
    if proposed.account_status not in {"Approved", "Suspended"}:
        raise ValueError("Select Approved or Suspended.")
    removes_administrator = previous.role_name == "Administrator" and (
        proposed.role_name != "Administrator"
        or (
            previous.account_status == "Approved"
            and proposed.account_status == "Suspended"
        )
    )
    if not removes_administrator:
        return
    if actor_user_id == previous.user_id:
        raise PermissionError("You cannot demote or suspend your own account.")
    administrator = DBService.get_row(
        "SELECT a.user_id FROM account AS a JOIN role AS r ON r.role_id = a.role_id "
        "WHERE a.user_id <> %s AND r.role_name = 'Administrator' "
        "AND a.account_status = 'Approved' AND a.must_change_password = FALSE LIMIT 1",
        (previous.user_id,),
    )
    if administrator is None:
        raise PermissionError(
            "Another Approved Administrator with completed password setup is required."
        )
