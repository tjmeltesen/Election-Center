"""Profile-request persistence and atomic review decisions."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import ClassVar, Literal, Self

from pydantic import NaiveDatetime, ValidationError, model_validator
from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    Text,
    UniqueConstraint,
    col,
    func,
    select,
    update,
)

from models.dbservice import DBService
from models.reviews.errors import ReviewConflict, field_errors
from models.reviews.identification_evidence import IdentificationEvidence
from models.users.account import Account
from models.users.role import Role
from models.users.session import Session


class ProfileRequestBase(SQLModel):
    """Validate the supplied fields for a request or its decision."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
        "str_strip_whitespace": True,
    }

    applicant_user_id: int = Field(default=None, gt=0)
    request_status: Literal["Pending", "Approved", "Denied"] = "Pending"
    reviewer_user_id: int = Field(default=None, gt=0)
    decision_notes: str | None = None
    notification_outcome: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def check_decision_fields(self) -> Self:
        """Require a reviewer for a decision and a decision for reviewer notes."""
        if self.request_status != "Pending":
            if "reviewer_user_id" not in self.model_fields_set:
                raise ValueError("A reviewer is required for a decision")
        elif self.model_fields_set & {"reviewer_user_id", "decision_notes"}:
            raise ValueError("Reviewer and decision notes require a decision")
        return self


class ProfileRequest(SQLModel, table=True):
    """Profile-request table and its guarded first-decision workflow."""

    __tablename__: ClassVar[str] = "profile_request"
    __table_args__ = (
        Index("reviewer_user_id", "reviewer_user_id"),
        ForeignKeyConstraint(
            ["applicant_user_id"],
            ["account.user_id"],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        ForeignKeyConstraint(
            ["reviewer_user_id"],
            ["account.user_id"],
            ondelete="SET NULL",
            onupdate="CASCADE",
        ),
        UniqueConstraint("applicant_user_id", name="uq_profile_request_applicant"),
    )
    request_id: int = Field(default=None, primary_key=True)
    applicant_user_id: int = Field(nullable=False)
    reviewer_user_id: int | None = Field(default=None)
    request_status: str = Field(max_length=50, nullable=False)
    submitted_at: NaiveDatetime = Field(
        default=None,
        nullable=False,
        sa_column_kwargs={"server_default": func.current_timestamp()},
    )
    reviewed_at: NaiveDatetime | None = Field(default=None)
    notification_outcome: str | None = Field(default=None, max_length=100)
    decision_notes: str | None = Field(default=None, sa_type=Text)

    applicant: Account = Relationship(
        sa_relationship_kwargs={"foreign_keys": "ProfileRequest.applicant_user_id"}
    )

    @classmethod
    def create(cls, **values: object) -> Self:
        """Validate applicant fields and insert a new Pending profile request.

        Returns the stored request, including its generated request_id and
        submitted_at. Raises ValueError for invalid input; the database enforces
        applicant existence and one request per applicant.
        """
        errors: dict[str, str] = {
            field: "Extra inputs are not permitted"
            for field in ("reviewer_user_id", "decision_notes", "notification_outcome")
            if field in values
        }
        if "applicant_user_id" not in values:
            errors["applicant_user_id"] = "Field required"
        if values.get("request_status", "Pending") != "Pending":
            errors["request_status"] = "A new request must be Pending"
        if errors:
            raise ValueError(errors)
        try:
            submitted = ProfileRequestBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        record = cls(
            applicant_user_id=submitted.applicant_user_id, request_status="Pending"
        )
        DBService.execute(record)
        return record

    def update(self, **values: object) -> None:
        """Save validated decision or notification fields for this request.

        A decision requires request_status and reviewer_user_id. Callers must
        authenticate and authorize that reviewer, and check document usability
        before approval. This method locks and rechecks Pending Voter state,
        changes request/account together, marks evidence verified on approval,
        and revokes sessions in the same transaction. reviewed_at is generated
        here. Auditing and after-commit notification remain the calling workflow's
        responsibility.

        Omitted fields remain unchanged. Notification outcome alone may be updated
        after a decision. Returns None; updates this instance only after success.

        Raises:
            ValueError: Identity/input is invalid or the request no longer exists.
            ReviewConflict: A decision was already made or the application is no
                longer a Pending Voter request owned by this instance's applicant.
        """
        if self.request_id is None or self.request_id <= 0:
            raise ValueError("An existing profile request is required")
        if "applicant_user_id" in values:
            raise ValueError({"applicant_user_id": "Extra inputs are not permitted"})
        if values.get("request_status") == "Pending":
            raise ValueError(
                {"request_status": "A decision must be Approved or Denied"}
            )
        try:
            submitted = ProfileRequestBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        changes = submitted.model_dump(exclude_unset=True)
        if not changes:
            return
        with DBService.transaction():
            record = DBService.execute(
                select(type(self))
                .where(col(type(self).request_id) == self.request_id)
                .with_for_update()
            ).first()
            if record is None:
                raise ValueError("Profile request does not exist")
            if record.applicant_user_id != self.applicant_user_id:
                raise ReviewConflict("Profile request applicant does not match")
            if "request_status" in changes:
                account = DBService.execute(
                    select(Account)
                    .where(col(Account.user_id) == record.applicant_user_id)
                    .with_for_update()
                ).first()
                role = Role.get_by_id(account.role_id) if account is not None else None
                if (
                    account is None
                    or role is None
                    or record.request_status != "Pending"
                    or account.account_status != "Pending"
                    or role.role_name != "Voter"
                ):
                    raise ReviewConflict(
                        "This request has already been processed or is no longer Pending."
                    )
                reviewed_at = datetime.now(timezone.utc).replace(tzinfo=None)
                changes["reviewed_at"] = reviewed_at
                changes["decision_notes"] = submitted.decision_notes or None
                account.account_status = submitted.request_status
                DBService.execute(account)
                if submitted.request_status == "Approved":
                    DBService.execute(
                        update(IdentificationEvidence)
                        .where(
                            col(IdentificationEvidence.request_id) == self.request_id
                        )
                        .values(
                            verification_result="Verified",
                            verified_by_user_id=submitted.reviewer_user_id,
                            verified_at=reviewed_at,
                        )
                        .execution_options(synchronize_session=False)
                    )
                Session.revoke(user_id=record.applicant_user_id)
            record.sqlmodel_update(changes)
            DBService.execute(record)
        self.sqlmodel_update(changes)

    @classmethod
    def get_by_id(cls, request_id: int) -> Self | None:
        """Return a profile request by its primary key, or None if absent."""
        return DBService.execute(
            select(cls).where(col(cls.request_id) == request_id)
        ).first()

    @classmethod
    def get_by_applicant_id(cls, applicant_user_id: int) -> Self | None:
        """Return the applicant's unique profile request, or None if absent."""
        return DBService.execute(
            select(cls).where(col(cls.applicant_user_id) == applicant_user_id)
        ).first()
