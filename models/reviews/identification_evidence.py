"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Self

from pydantic import NaiveDatetime, ValidationError
from sqlmodel import Field, ForeignKeyConstraint, Index, SQLModel, col, select, update

from models.dbservice import DBService
from models.reviews.errors import field_errors


class IdentificationEvidenceBase(SQLModel):
    """Validate attachment fields and nullable verification metadata."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }

    request_id: int = Field(default=None, gt=0)
    document_type: str = Field(default=None, min_length=1, max_length=100)
    document_reference: str = Field(
        default=None, repr=False, exclude=True, min_length=1, max_length=500
    )
    encrypted_id_value: str | None = Field(
        default=None, repr=False, exclude=True, max_length=500
    )
    verification_result: str | None = Field(default=None, max_length=100)
    verified_by_user_id: int | None = Field(default=None, gt=0)
    verified_at: NaiveDatetime | None = None


class IdentificationEvidence(SQLModel, table=True):
    """Stored document attachment and its internal verification metadata."""

    __tablename__: ClassVar[str] = "identification_evidence"
    __table_args__ = (
        Index("request_id", "request_id"),
        Index("verified_by_user_id", "verified_by_user_id"),
        ForeignKeyConstraint(
            ["request_id"],
            ["profile_request.request_id"],
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        ForeignKeyConstraint(
            ["verified_by_user_id"],
            ["account.user_id"],
            ondelete="SET NULL",
            onupdate="CASCADE",
        ),
    )
    evidence_id: int = Field(default=None, primary_key=True)
    request_id: int = Field(nullable=False)
    document_type: str = Field(max_length=100, nullable=False)
    document_reference: str = Field(
        repr=False, exclude=True, max_length=500, nullable=False
    )
    encrypted_id_value: str | None = Field(
        default=None, repr=False, exclude=True, max_length=500
    )
    verification_result: str | None = Field(default=None, max_length=100)
    verified_by_user_id: int | None = Field(default=None)
    verified_at: NaiveDatetime | None = Field(default=None)

    @classmethod
    def create(cls, **values: object) -> Self:
        """Validate attachment fields, persist excluded values, and return the row.

        Accepts attachment fields. Raises ValueError with
        sanitized field messages for invalid input. The database validates the
        request foreign key; callers validate and store document contents first.
        """
        errors = {
            field: "Field required"
            for field in ("request_id", "document_type", "document_reference")
            if field not in values
        }
        errors.update(
            {
                field: "Extra inputs are not permitted"
                for field in (
                    "verification_result",
                    "verified_by_user_id",
                    "verified_at",
                )
                if field in values
            }
        )
        if errors:
            raise ValueError(errors)
        try:
            submitted = IdentificationEvidenceBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        record = cls(
            document_reference=submitted.document_reference,
            encrypted_id_value=submitted.encrypted_id_value,
            **submitted.model_dump(exclude_unset=True),
        )
        DBService.execute(record)
        return record

    def update(self, **values: object) -> None:
        """Validate supplied verification metadata and save it by evidence_id.

        Omitted fields stay unchanged. Caller authorization is required before
        using this internal persistence method. Approval should instead use the
        full ProfileRequest decision workflow.

        Raises ValueError for invalid identity/input or a missing stored row.
        """
        if self.evidence_id is None or self.evidence_id <= 0:
            raise ValueError("Existing identification evidence is required")
        errors = {
            field: "Extra inputs are not permitted"
            for field in (
                "request_id",
                "document_type",
                "document_reference",
                "encrypted_id_value",
            )
            if field in values
        }
        if errors:
            raise ValueError(errors)
        try:
            submitted = IdentificationEvidenceBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None
        changes = submitted.model_dump(exclude_unset=True)
        if not changes:
            return
        result = DBService.execute(
            update(type(self))
            .where(col(type(self).evidence_id) == self.evidence_id)
            .values(**changes)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 0:
            raise ValueError("Identification evidence does not exist")
        self.sqlmodel_update(changes)

    @classmethod
    def get_by_id(cls, evidence_id: int) -> Self | None:
        """Return an evidence row by primary key, or None if absent."""
        return DBService.execute(
            select(cls).where(col(cls.evidence_id) == evidence_id)
        ).first()

    @classmethod
    def get_by_request_id(cls, request_id: int) -> list[Self]:
        """Return evidence for a request in primary-key order for internal use."""
        return list(
            DBService.execute(
                select(cls)
                .where(col(cls.request_id) == request_id)
                .order_by(col(cls.evidence_id))
            ).all()
        )


@dataclass
class Evidence:
    """Authorized review display data; excludes encrypted identifier contents."""

    evidence_id: int
    document_type: str
    document_reference: str = field(repr=False)
