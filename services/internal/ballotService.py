"""Assemble precinct ballots and coordinate atomic ballot operations."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from itertools import groupby
import json

from pydantic import ValidationError

from models import ballot_aggregation as store
from models.auditing import ballot_audit
from models.auditing.audit_action import AuditAction
from models.ballot_aggregation import BallotAccessError, BallotError
from models.dbservice import DBService
from models.elections.ballot import (
    Ballot,
    BallotApproval,
    BallotCandidate,
    BallotRace,
    BallotSnapshot,
    BallotStatus,
    effective_status,
)
from models.elections.election import Election
from models.geographic.precinct import Precinct
from services.security.ballot_tokens import verify_preview_proof


class BallotConflictError(BallotError):
    """The ballot changed or its current lifecycle prevents this operation."""


@dataclass(frozen=True)
class AvailableBallot:
    """Immutable ballot reference for a caller holding acceptance locks."""

    ballot_id: int
    revision: int


@dataclass
class BallotView:
    """A retained ballot at the sampled database time."""

    election: Election
    precinct: Precinct
    checked_at: datetime
    ballot: Ballot | None = None
    snapshot: BallotSnapshot | None = None
    outdated: bool = False

    @property
    def before_election_start(self) -> bool:
        return self.checked_at < self.election.start_date

    @property
    def status(self) -> BallotStatus | None:
        stored = self.ballot
        if stored is None:
            return None
        return effective_status(
            self.checked_at,
            election_start=self.election.start_date,
            election_end=self.election.end_date,
            opening=stored.activation_start,
            cutoff=stored.activation_end,
        )

    @property
    def can_regenerate(self) -> bool:
        return self.before_election_start and self.status in {
            BallotStatus.DRAFT,
            BallotStatus.PENDING,
        }

    def with_updates(self, **changes: object) -> "BallotView":
        values = {
            "election": self.election,
            "precinct": self.precinct,
            "checked_at": self.checked_at,
            "ballot": self.ballot,
            "snapshot": self.snapshot,
            "outdated": self.outdated,
        }
        values.update(changes)
        return BallotView(**values)  # type: ignore[arg-type]


def snapshot_digest(snapshot: BallotSnapshot) -> str:
    """Canonical SHA-256 of a ballot snapshot for freshness checks."""
    canonical = json.dumps(
        snapshot.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return sha256(canonical.encode()).hexdigest()


def build_snapshot(
    election: Election, precinct: Precinct, *, lock: bool
) -> BallotSnapshot:
    """Assemble the current source races and candidates into a snapshot."""
    rows = store.source_rows(election, precinct, lock=lock)
    if not rows:
        raise BallotError("Configure at least one applicable race for this precinct")
    try:
        races = []
        for _, entries in groupby(rows, key=lambda row: row[0].race_id):
            race_rows = list(entries)
            race = race_rows[0][0]
            candidates = [
                BallotCandidate.model_validate(candidate, from_attributes=True)
                for _, candidate in race_rows
                if candidate is not None
            ]
            if not candidates:
                raise BallotError(
                    "Configure at least one candidate in every applicable race"
                )
            races.append(
                BallotRace(
                    race_id=race.race_id,
                    name=race.name,
                    display_order=race.display_order,
                    candidates=candidates,
                )
            )
        return BallotSnapshot(
            election_id=election.election_id,
            election_name=election.name,
            precinct_id=precinct.precinct_id,
            precinct_name=precinct.precinct_name,
            election_start=election.start_date,
            election_end=election.end_date,
            scheduling_timezone="UTC",
            races=races,
        )
    except ValidationError:
        raise BallotError("The election has invalid ballot configuration") from None


def load_ballot(
    election: Election,
    precinct: Precinct,
    *,
    lock: bool,
    checked_at: datetime | None = None,
) -> BallotView:
    """Load the retained ballot and mark whether its sources have drifted."""
    ballot = store.read_ballot(election, precinct, lock=lock)
    snapshot = None
    outdated = False
    if ballot is not None:
        try:
            snapshot = BallotSnapshot.model_validate(ballot.snapshot)
        except ValidationError:
            raise BallotError("The stored ballot definition is invalid") from None
        try:
            outdated = snapshot_digest(
                build_snapshot(election, precinct, lock=lock)
            ) != snapshot_digest(snapshot)
        except BallotError:
            outdated = True
    return BallotView(
        election=election,
        precinct=precinct,
        checked_at=checked_at or store.database_utc_now(),
        ballot=ballot,
        snapshot=snapshot,
        outdated=outdated,
    )


def authorize_pair(
    actor: int,
    election_id: int,
    precinct_id: int,
    *,
    required_role: str = "",
    lock: bool,
) -> str:
    """Confirm the actor may act on this pair; lock=True rechecks after row locks."""
    role = store.role_for(actor, lock=lock)
    if required_role and role != required_role:
        raise BallotAccessError("Access denied for this ballot action")
    if role == "Poll Manager":
        store.check_assignment(actor, election_id, precinct_id, lock=lock)
    return role


def require_authorized_pair(
    actor: int,
    election_id: int,
    precinct_id: int,
    *,
    required_role: str = "",
    lock: bool = True,
) -> tuple[Election, Precinct]:
    """Read an authorized pair, rechecking under locks before a write."""
    authorize_pair(
        actor, election_id, precinct_id, required_role=required_role, lock=False
    )
    if not lock:
        return store.read_pair(election_id, precinct_id)
    pair = store.lock_pair(election_id, precinct_id)
    authorize_pair(
        actor, election_id, precinct_id, required_role=required_role, lock=True
    )
    return pair


def list_ballots(
    actor_user_id: int,
    *,
    election_name: str = "",
    precinct_search: str = "",
) -> list[BallotView]:
    """Return authorized participating pairs, including ungenerated ballots."""
    with DBService.transaction():
        role = store.role_for(actor_user_id, lock=False)
        checked_at = store.database_utc_now()
        return [
            load_ballot(election, precinct, lock=False, checked_at=checked_at)
            for election, precinct in store.participating_pairs(
                manager_id=actor_user_id if role == "Poll Manager" else None,
                election_name=election_name,
                precinct_search=precinct_search,
            )
        ]


def list_creation_pairs(actor_user_id: int) -> list[tuple[Election, Precinct]]:
    """List upcoming participating pairs without a retained ballot."""
    with DBService.transaction():
        if store.role_for(actor_user_id, lock=False) != "Administrator":
            raise BallotAccessError("Access denied for this ballot action")
        return store.participating_pairs(manager_id=None, ungenerated_only=True)


def ballot_setup(actor: int, election_id: int, precinct_id: int) -> BallotView:
    """Read the selected pair and check whether setup is still open."""
    with DBService.transaction():
        election, precinct = require_authorized_pair(
            actor,
            election_id,
            precinct_id,
            required_role="Administrator",
            lock=False,
        )
        view = BallotView(
            election=election,
            precinct=precinct,
            checked_at=store.database_utc_now(),
            ballot=store.read_ballot(election, precinct, lock=False),
        )
        if not view.before_election_start or (view.ballot and not view.can_regenerate):
            raise BallotConflictError("Ballot setup is closed for this precinct.")
        return view


def preview_ballot(
    actor_user_id: int, election_id: int, precinct_id: int
) -> BallotView:
    """Return the stored ballot and a separate freshness indication."""
    with DBService.transaction():
        election, precinct = require_authorized_pair(
            actor_user_id, election_id, precinct_id, lock=False
        )
        return load_ballot(election, precinct, lock=False)


def generate_ballot(
    actor_user_id: int, election_id: int, precinct_id: int
) -> BallotView:
    """Generate a first Draft or return the retained ballot, including after expiry."""
    with DBService.transaction():
        election, precinct = require_authorized_pair(
            actor_user_id,
            election_id,
            precinct_id,
            required_role="Administrator",
        )
        previous = load_ballot(election, precinct, lock=True)
        if previous.ballot is not None:
            return previous
        snapshot = build_snapshot(election, precinct, lock=True)
        now = store.database_utc_now()
        if now >= election.start_date:
            raise BallotConflictError("Generate the ballot before the election starts")
        ballot = store.insert_ballot(
            Ballot(
                election_id=election_id,
                precinct_id=precinct_id,
                revision=1,
                snapshot=snapshot.model_dump(mode="json"),
            )
        )
        ballot_audit.record_ballot(
            actor_user_id=actor_user_id,
            action=AuditAction.BALLOT_GENERATED,
            ballot_id=ballot.ballot_id,
            election_id=election_id,
            precinct_id=precinct_id,
            revision=ballot.revision,
        )
        return previous.with_updates(ballot=ballot, snapshot=snapshot, checked_at=now)


def regenerate_ballot(
    actor_user_id: int,
    election_id: int,
    precinct_id: int,
    *,
    expected_revision: int,
    confirmed: bool,
) -> BallotView:
    """Replace a confirmed current ballot before the election starts."""
    if confirmed is not True:
        raise BallotError("Confirm ballot regeneration")
    with DBService.transaction():
        election, precinct = require_authorized_pair(
            actor_user_id,
            election_id,
            precinct_id,
            required_role="Administrator",
        )
        ballot = store.read_ballot(election, precinct, lock=True)
        if ballot is None:
            raise BallotError("Generate a ballot before requesting regeneration")
        if ballot.revision != expected_revision:
            raise BallotConflictError(
                "The ballot version changed. Reload and review it"
            )
        snapshot = build_snapshot(election, precinct, lock=True)
        return _replace_ballot(actor_user_id, election, precinct, ballot, snapshot)


def _replace_ballot(
    actor: int,
    election: Election,
    precinct: Precinct,
    ballot: Ballot,
    snapshot: BallotSnapshot,
) -> BallotView:
    """Replace the ballot and audit the new revision within the caller's locks."""
    now = store.database_utc_now()
    previous = BallotView(
        election=election, precinct=precinct, checked_at=now, ballot=ballot
    )
    if not previous.can_regenerate:
        raise BallotConflictError(
            "Editing requires a Draft or Pending ballot before election start"
        )
    changes = dict(
        revision=ballot.revision + 1,
        snapshot=snapshot.model_dump(mode="json"),
        activation_start=None,
        activation_end=None,
    )
    store.update_ballot(ballot.ballot_id, changes)
    ballot_audit.record_ballot(
        actor_user_id=actor,
        action=AuditAction.BALLOT_REGENERATED,
        ballot_id=ballot.ballot_id,
        election_id=election.election_id,
        precinct_id=precinct.precinct_id,
        revision=ballot.revision + 1,
    )
    return previous.with_updates(
        ballot=ballot.model_copy(update=changes), snapshot=snapshot
    )


def approve_ballot(
    actor_user_id: int,
    election_id: int,
    precinct_id: int,
    submitted: BallotApproval,
    *,
    session_token: str,
) -> BallotView:
    """Approve the reviewed Draft once, saving UTC times and the audit atomically."""
    if submitted.confirmed is not True:
        raise BallotError("Confirm the ballot approval")
    with DBService.transaction():
        election, precinct = require_authorized_pair(
            actor_user_id, election_id, precinct_id
        )
        previous = load_ballot(election, precinct, lock=True)
        now = previous.checked_at
        ballot = previous.ballot
        if ballot is None or previous.snapshot is None:
            raise BallotError("Generate a ballot before requesting approval")
        if previous.status == BallotStatus.INACTIVE:
            raise BallotConflictError("This ballot is Inactive and cannot be reopened")
        if previous.outdated:
            raise BallotConflictError(
                "The ballot is outdated or changed. Reload and review it"
            )
        opening, cutoff = submitted.local_start, submitted.local_end
        approved = previous.status in {BallotStatus.PENDING, BallotStatus.ACTIVE}
        revision = ballot.revision
        digest = snapshot_digest(previous.snapshot)
        if (
            approved
            and submitted.expected_revision in {revision, revision - 1}
            and (opening, cutoff) == (ballot.activation_start, ballot.activation_end)
        ):
            if not verify_preview_proof(
                session_token,
                submitted.proof,
                ballot_id=ballot.ballot_id,
                revision=submitted.expected_revision,
                digest=digest,
            ):
                raise BallotConflictError(
                    "Preview the current ballot before approving it"
                )
            return previous
        if submitted.expected_revision != revision:
            raise BallotConflictError(
                "The ballot is outdated or changed. Reload and review it"
                if not approved
                else "Ballot settings changed. Reload and review them"
            )
        if not verify_preview_proof(
            session_token,
            submitted.proof,
            ballot_id=ballot.ballot_id,
            revision=revision,
            digest=digest,
        ):
            raise BallotConflictError("Preview the current ballot before approving it")
        if approved:
            raise BallotConflictError(
                "The approved interval is fixed until the ballot expires"
            )
        if opening < election.start_date or cutoff > election.end_date:
            raise BallotError("Keep the opening and cutoff within the election window")
        if cutoff <= now:
            raise BallotError("Choose a cutoff after the current time")
        changes = dict(
            revision=ballot.revision + 1,
            activation_start=opening,
            activation_end=cutoff,
        )
        store.update_ballot(ballot.ballot_id, changes)
        ballot_audit.record_ballot(
            actor_user_id=actor_user_id,
            action=AuditAction.BALLOT_APPROVED,
            ballot_id=ballot.ballot_id,
            election_id=election_id,
            precinct_id=precinct_id,
            revision=ballot.revision + 1,
            activation_start=opening,
            activation_end=cutoff,
        )
        return previous.with_updates(ballot=ballot.model_copy(update=changes))


def require_available_ballot(election_id: int, precinct_id: int) -> AvailableBallot:
    """Lock and check a fresh Active ballot in the caller's vote transaction.

    The caller must perform its vote write inside the same DBService transaction
    and must let any failure abort that transaction. The returned ballot/revision
    identifies the immutable approved ballot. Voter authorization and vote
    persistence are the caller's responsibility.
    """
    if not DBService.in_transaction():
        raise BallotError("Ballot availability requires the owning vote transaction")
    with DBService.transaction():
        election, precinct = store.lock_pair(election_id, precinct_id)
        view = load_ballot(election, precinct, lock=True)
        if view.ballot is None or view.outdated or view.status != BallotStatus.ACTIVE:
            raise BallotConflictError("This ballot is unavailable")
        return AvailableBallot(view.ballot.ballot_id, view.ballot.revision)
