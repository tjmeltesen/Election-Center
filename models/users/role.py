"""Typed mappings of the existing MySQL schema; no schema changes on startup."""

from __future__ import annotations

from typing import ClassVar, Self

from pydantic import ValidationError
from sqlmodel import Field, SQLModel, col, select

from models.dbservice import DBService
from services.security.submissionValidation import field_errors
from services.security.submissionValidation import normalize_role


class RoleBase(SQLModel):
    """Validate a role name."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
    }
    role_name: str = Field(min_length=1, max_length=100)


class Role(SQLModel, table=True):
    __tablename__: ClassVar[str] = "role"
    role_id: int = Field(default=None, primary_key=True)
    role_name: str = Field(max_length=100, nullable=False, unique=True)

    @classmethod
    def create(cls, **values: object) -> Self:
        try:
            submitted = RoleBase.model_validate(values)
        except ValidationError as error:
            raise ValueError(field_errors(error)) from None

        role = cls(**submitted.model_dump())
        DBService.execute(role)
        return role

    @classmethod
    def get_by_id(cls, role_id: int) -> Self | None:
        return DBService.execute(select(cls).where(col(cls.role_id) == role_id)).first()

    @classmethod
    def get_by_name(cls, role_name: str) -> Self | None:
        normalized = normalize_role(role_name) or role_name
        return DBService.execute(
            select(cls).where(col(cls.role_name) == normalized)
        ).first()
