"""Append-only audit logging models and helpers."""

from datetime import timedelta
from typing import Any

from django.db import models
from django.utils import timezone

SYSTEM_ACTOR_ID = 0
SEARCH_REPEAT_WINDOW_MINUTES = 30


class AuditAction(models.TextChoices):
    ACCOUNT_CREATED = "account_created", "Account Created"
    ACCOUNT_UPDATED = "account_updated", "Account Updated"
    APPROVAL = "approval", "Approval"
    DENIAL = "denial", "Denial"
    ROLE_CHANGED = "role_changed", "Role Changed"
    STATUS_CHANGED = "status_changed", "Status Changed"
    CREDENTIAL_REISSUED = "credential_reissued", "Credential Reissued"
    VOTER_SEARCH = "voter_search", "Voter Search"
    GEOGRAPHY_CREATED = "geography_created", "Geography Created"
    GEOGRAPHY_UPDATED = "geography_updated", "Geography Updated"
    GEOGRAPHY_DELETED = "geography_deleted", "Geography Deleted"
    ELECTION_CREATED = "election_created", "Election Created"
    ELECTION_UPDATED = "election_updated", "Election Updated"
    ELECTION_DELETED = "election_deleted", "Election Deleted"
    RACE_CREATED = "race_created", "Race Created"
    RACE_UPDATED = "race_updated", "Race Updated"
    RACE_DELETED = "race_deleted", "Race Deleted"
    CANDIDATE_CREATED = "candidate_created", "Candidate Created"
    CANDIDATE_UPDATED = "candidate_updated", "Candidate Updated"
    CANDIDATE_DELETED = "candidate_deleted", "Candidate Deleted"
    PRECINCT_PROFILE_SAVED = "precinct_profile_saved", "Precinct Profile Saved"
    PRECINCT_COVERAGE_ADDED = "precinct_coverage_added", "Precinct Coverage Added"
    PRECINCT_COVERAGE_REMOVED = "precinct_coverage_removed", "Precinct Coverage Removed"
    PRECINCT_CONSTITUENCY_LINKED = (
        "precinct_constituency_linked",
        "Precinct Constituency Linked",
    )
    PRECINCT_CONSTITUENCY_UNLINKED = (
        "precinct_constituency_unlinked",
        "Precinct Constituency Unlinked",
    )
    PRECINCT_MANAGER_ASSIGNED = "precinct_manager_assigned", "Precinct Manager Assigned"
    PRECINCT_MANAGER_UNASSIGNED = (
        "precinct_manager_unassigned",
        "Precinct Manager Unassigned",
    )
    VOTER_PRECINCT_ASSIGNED = "voter_precinct_assigned", "Voter Precinct Assigned"
    ELIGIBILITY_SNAPSHOT_TAKEN = (
        "eligibility_snapshot_taken",
        "Eligibility Snapshot Taken",
    )
    BALLOT_ACTIVATED = "ballot_activated", "Ballot Activated"
    BALLOT_DEACTIVATED = "ballot_deactivated", "Ballot Deactivated"
    VOTE_CAST = "vote_cast", "Vote Cast"
    PRECINCT_RESULTS_DECLARED = "precinct_results_declared", "Precinct Results Declared"
    ELECTION_RESULTS_DECLARED = "election_results_declared", "Election Results Declared"
    RACE_RESULTS_RELEASED = "race_results_released", "Race Results Released"


class AppendOnlyQuerySet(models.QuerySet["AuditEvent"]):
    def update(self, **kwargs: Any) -> int:
        raise ValueError("Audit records are append-only.")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise ValueError("Audit records are append-only.")


class AppendOnlyManager(models.Manager["AuditEvent"]):
    def get_queryset(self) -> AppendOnlyQuerySet:
        return AppendOnlyQuerySet(self.model, using=self._db)


class AuditEvent(models.Model):
    audit_id = models.AutoField(primary_key=True)
    actor_user_id = models.IntegerField(null=True, blank=True, db_index=True)
    affected_user_id = models.IntegerField(null=True, blank=True, db_index=True)
    request_id = models.IntegerField(null=True, blank=True, db_index=True)
    action = models.TextField()
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)
    table_name = models.CharField(max_length=100, null=True, blank=True)
    row_id = models.IntegerField(null=True, blank=True)
    result_count = models.IntegerField(null=True, blank=True)
    redacted_change_summary = models.TextField(null=True, blank=True)

    objects = AppendOnlyManager()

    class Meta:
        db_table = "audit_event"
        ordering = ["-occurred_at", "-audit_id"]

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.pk is not None:
            raise ValueError("Audit records are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise ValueError("Audit records are append-only.")

    @classmethod
    def log(
        cls,
        *,
        action: str,
        actor_user_id: int | None = None,
        affected_user_id: int | None = None,
        request_id: int | None = None,
        table_name: str | None = None,
        row_id: int | None = None,
        result_count: int | None = None,
        summary: str | None = None,
    ) -> "AuditEvent":
        trimmed = summary[:1000] if summary is not None else None
        return cls.objects.create(
            action=action,
            actor_user_id=actor_user_id,
            affected_user_id=affected_user_id,
            request_id=request_id,
            table_name=table_name,
            row_id=row_id,
            result_count=result_count,
            redacted_change_summary=trimmed,
        )

    @classmethod
    def log_search(
        cls,
        *,
        actor_user_id: int,
        criteria_json: str,
        result_count: int,
    ) -> "AuditEvent | None":
        cutoff = timezone.now() - timedelta(minutes=SEARCH_REPEAT_WINDOW_MINUTES)
        recent = cls.objects.filter(
            actor_user_id=actor_user_id,
            action=AuditAction.VOTER_SEARCH,
            redacted_change_summary=criteria_json[:1000],
            occurred_at__gte=cutoff,
        ).exists()
        if recent:
            return None
        return cls.log(
            action=AuditAction.VOTER_SEARCH,
            actor_user_id=actor_user_id,
            table_name="account",
            result_count=result_count,
            summary=criteria_json,
        )
