"""SQLModel mapping and input for manager assignment."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Self

from sqlmodel import (
    Field,
    ForeignKeyConstraint,
    Index,
    Relationship,
    SQLModel,
    col,
    delete,
    select,
)

from models.dbservice import DBService

if TYPE_CHECKING:
    from models.elections.election_precinct import ElectionPrecinct


class ManagerAssignmentBase(SQLModel):
    """Validate supplied manager assignment fields."""

    model_config = {
        "extra": "forbid",
        "revalidate_instances": "always",
        "hide_input_in_errors": True,
        "str_strip_whitespace": True,
    }

    election_id: int = Field(gt=0, le=2_147_483_647)
    precinct_id: int = Field(gt=0, le=2_147_483_647)
    manager_account_id: int = Field(gt=0, le=2_147_483_647)


class ManagerAssignment(SQLModel, table=True):
    """A manager's one precinct assignment within an election."""

    __tablename__: ClassVar[str] = "manager_assignment"
    __table_args__ = (
        ForeignKeyConstraint(
            ("election_id", "precinct_id"),
            ("election_precinct.election_id", "election_precinct.precinct_id"),
            ondelete="CASCADE",
        ),
        Index("ix_manager_assignment_precinct", "election_id", "precinct_id"),
    )

    election_id: int = Field(primary_key=True)
    precinct_id: int
    manager_account_id: int = Field(
        primary_key=True, foreign_key="account.user_id", ondelete="CASCADE"
    )

    participation: ElectionPrecinct = Relationship()

    @classmethod
    def assign(cls, *, actor_user_id: int, **values: object) -> Self:
        """Assign a current Poll Manager or return the same existing assignment."""
        return cls._save(values, actor_user_id, replace=False)

    @classmethod
    def reassign(cls, *, actor_user_id: int, **values: object) -> Self:
        """Move an existing manager assignment within the election atomically."""
        return cls._save(values, actor_user_id, replace=True)

    @classmethod
    def unassign(cls, *, actor_user_id: int, **values: object) -> None:
        """Remove the specified assignment, including after a change of role."""
        from models.ballot_aggregation import lock_source_election

        data = ManagerAssignmentBase.model_validate(values)
        with DBService.transaction():
            lock_source_election(data.election_id, actor_user_id)
            result = DBService.execute(
                delete(cls).where(
                    *cls._key(data),  # type: ignore[arg-type]
                    col(cls.precinct_id) == data.precinct_id,
                )
            )
            if result.rowcount == 0:
                raise ValueError("The specified manager assignment does not exist")

    @classmethod
    def list_for_election(cls, election_id: int) -> list[Self]:
        """Return election assignments ordered by manager account ID."""
        from models.ballot_aggregation import positive_id

        return list(
            DBService.execute(
                select(cls)
                .where(col(cls.election_id) == positive_id(election_id))
                .order_by(col(cls.manager_account_id))
            ).all()
        )

    @classmethod
    def _save(
        cls, values: dict[str, object], actor_user_id: int, *, replace: bool
    ) -> Self:
        from models.ballot_aggregation import (
            lock_source_election,
            locked_account_role,
            require_participation,
        )

        data = ManagerAssignmentBase.model_validate(values)
        with DBService.transaction():
            lock_source_election(data.election_id, actor_user_id)
            require_participation(data.election_id, data.precinct_id)
            if locked_account_role(data.manager_account_id) != "Poll Manager":
                raise ValueError("Select an existing Poll Manager account")
            record = DBService.execute(
                select(cls).where(*cls._key(data)).with_for_update()  # type: ignore[arg-type]
            ).first()
            if record is None:
                if replace:
                    raise ValueError("Manager assignment does not exist")
                return DBService.execute(cls.model_validate(data))
            if record.precinct_id != data.precinct_id:
                if not replace:
                    raise ValueError(
                        "Manager already assigned; explicitly reassign them"
                    )
                record.precinct_id = data.precinct_id
                DBService.execute(record)
            return record

    @classmethod
    def _key(cls, data: ManagerAssignmentBase) -> tuple[object, ...]:
        return (
            col(cls.election_id) == data.election_id,
            col(cls.manager_account_id) == data.manager_account_id,
        )
