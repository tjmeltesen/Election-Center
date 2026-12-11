"""Election, race, candidate, eligibility, manager assignment, and ballot models."""

from django.conf import settings
from django.db import models


class ElectionStatus(models.TextChoices):
    SCHEDULED = "Scheduled", "Scheduled"
    OPEN = "Open", "Open"
    CLOSED = "Closed", "Closed"
    DECLARED = "Declared", "Declared"


ELECTION_STATUSES = tuple(ElectionStatus.values)
ELECTION_MANAGE_ROLES = frozenset({"Administrator"})
ELECTION_VIEW_ROLES = frozenset({"Administrator", "Poll Manager"})


class Election(models.Model):
    """Scheduled or active election window and lifecycle state."""

    election_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=255, unique=True)
    start_date = models.DateTimeField()
    end_date = models.DateTimeField()
    election_status = models.CharField(
        max_length=50,
        choices=ElectionStatus.choices,
        default=ElectionStatus.SCHEDULED,
        db_index=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        db_column="created_by",
        related_name="created_elections",
    )

    class Meta:
        db_table = "election"

    def __str__(self) -> str:
        return self.name


class ElectionPrecinct(models.Model):
    """Participating precinct link for an election."""

    election = models.ForeignKey(
        Election,
        on_delete=models.CASCADE,
        db_column="election_id",
        related_name="election_precincts",
    )
    precinct = models.ForeignKey(
        "geography.Precinct",
        on_delete=models.PROTECT,
        db_column="precinct_id",
        related_name="election_precincts",
    )

    class Meta:
        db_table = "election_precinct"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "precinct"],
                name="uq_election_precinct",
            )
        ]


class ElectionEligibility(models.Model):
    """Fixed eligible-voter snapshot entry captured when an election starts."""

    election = models.ForeignKey(
        Election,
        on_delete=models.CASCADE,
        db_column="election_id",
        related_name="eligibilities",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="election_eligibilities",
    )
    zip_at_start = models.CharField(max_length=5)
    precinct = models.ForeignKey(
        "geography.Precinct",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        db_column="precinct_id",
        related_name="eligibilities",
    )

    class Meta:
        db_table = "election_eligibility"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "user"],
                name="uq_election_eligibility",
            )
        ]


class EligibilitySnapshot(models.Model):
    """Marker recording that an election's eligibility snapshot was taken."""

    election = models.OneToOneField(
        Election,
        primary_key=True,
        on_delete=models.CASCADE,
        db_column="election_id",
        related_name="eligibility_snapshot",
    )
    taken_at = models.DateTimeField()
    voter_count = models.IntegerField()

    class Meta:
        db_table = "election_eligibility_snapshot"


class Race(models.Model):
    """Named contest within an election."""

    race_id = models.AutoField(primary_key=True)
    election = models.ForeignKey(
        Election,
        on_delete=models.CASCADE,
        db_column="election_id",
        related_name="races",
    )
    name = models.CharField(max_length=255)
    display_order = models.IntegerField(default=0)
    office_name = models.CharField(max_length=255, null=True, blank=True)
    constituency = models.ForeignKey(
        "geography.ElectoralConstituency",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        db_column="constituency_id",
        related_name="races",
    )
    term_length_years = models.IntegerField(null=True, blank=True)
    unopposed = models.BooleanField(default=True)

    class Meta:
        db_table = "race"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "name"],
                name="uq_race_election_name",
            )
        ]
        indexes = [
            models.Index(
                fields=["election", "display_order", "race_id"],
                name="ix_race_order",
            )
        ]

    def __str__(self) -> str:
        return self.name


class Candidate(models.Model):
    """Named candidate contesting a race."""

    candidate_id = models.AutoField(primary_key=True)
    race = models.ForeignKey(
        Race,
        on_delete=models.CASCADE,
        db_column="race_id",
        related_name="candidates",
    )
    name = models.CharField(max_length=255)
    display_order = models.IntegerField(default=0)
    vote_count = models.IntegerField(default=0)
    party_affiliation = models.CharField(max_length=255, null=True, blank=True)
    biography = models.TextField(null=True, blank=True)
    platform_summary = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "candidate"
        constraints = [
            models.UniqueConstraint(
                fields=["race", "name"],
                name="uq_candidate_race_name",
            )
        ]
        indexes = [
            models.Index(
                fields=["race", "display_order", "candidate_id"],
                name="ix_candidate_order",
            )
        ]

    def __str__(self) -> str:
        return self.name


class RaceApplicability(models.Model):
    """Explicit link mapping a race to a participating precinct."""

    election = models.ForeignKey(
        Election,
        on_delete=models.CASCADE,
        db_column="election_id",
        related_name="race_applicabilities",
    )
    precinct = models.ForeignKey(
        "geography.Precinct",
        on_delete=models.CASCADE,
        db_column="precinct_id",
        related_name="race_applicabilities",
    )
    race = models.ForeignKey(
        Race,
        on_delete=models.CASCADE,
        db_column="race_id",
        related_name="race_applicabilities",
    )

    class Meta:
        db_table = "race_applicability"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "precinct", "race"],
                name="uq_race_applicability",
            )
        ]
        indexes = [
            models.Index(
                fields=["election", "race"],
                name="ix_race_applicability_race",
            )
        ]


class ManagerAssignment(models.Model):
    """Per-election Poll Manager precinct assignment."""

    election = models.ForeignKey(
        Election,
        on_delete=models.CASCADE,
        db_column="election_id",
        related_name="manager_assignments",
    )
    precinct = models.ForeignKey(
        "geography.Precinct",
        on_delete=models.CASCADE,
        db_column="precinct_id",
        related_name="manager_assignments",
    )
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        db_column="manager_account_id",
        related_name="manager_assignments",
    )

    class Meta:
        db_table = "manager_assignment"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "manager"],
                name="uq_manager_assignment",
            )
        ]
        indexes = [
            models.Index(
                fields=["election", "precinct"],
                name="ix_manager_assignment_precinct",
            )
        ]


class Ballot(models.Model):
    """Generated precinct ballot and optional manager activation window."""

    ballot_id = models.AutoField(primary_key=True)
    election = models.ForeignKey(
        Election,
        on_delete=models.CASCADE,
        db_column="election_id",
        related_name="ballots",
    )
    precinct = models.ForeignKey(
        "geography.Precinct",
        on_delete=models.PROTECT,
        db_column="precinct_id",
        related_name="ballots",
    )
    activation_start = models.DateTimeField(null=True, blank=True)
    activation_end = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "ballot"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "precinct"],
                name="uq_ballot_election_precinct",
            )
        ]
