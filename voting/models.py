"""Voting participation, per-precinct tallies, and precinct result declarations."""

from typing import Any

from django.conf import settings
from django.db import models


class AppendOnlyQuerySet(models.QuerySet["ElectionParticipation"]):
    def update(self, **kwargs: Any) -> int:
        raise ValueError("Election participation records are append-only.")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise ValueError("Election participation records are append-only.")


class AppendOnlyManager(models.Manager["ElectionParticipation"]):
    def get_queryset(self) -> AppendOnlyQuerySet:
        return AppendOnlyQuerySet(self.model, using=self._db)

    def update(self, **kwargs: Any) -> int:
        raise ValueError("Election participation records are append-only.")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise ValueError("Election participation records are append-only.")


class ElectionParticipation(models.Model):
    """Records only that a voter voted in an election; never linked to choices."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.CASCADE,
        db_column="election_id",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        db_column="user_id",
    )

    objects = AppendOnlyManager()

    class Meta:
        db_table = "election_participation"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "user"],
                name="uq_election_participation_election_user",
            ),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.pk is not None:
            raise ValueError("Election participation records are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise ValueError("Election participation records are append-only.")


class PrecinctTally(models.Model):
    """Per-precinct candidate vote counts; counts only, never voters."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.CASCADE,
        db_column="election_id",
    )
    precinct = models.ForeignKey(
        "geography.Precinct",
        on_delete=models.CASCADE,
        db_column="precinct_id",
    )
    candidate = models.ForeignKey(
        "elections.Candidate",
        on_delete=models.CASCADE,
        db_column="candidate_id",
    )
    vote_count = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "precinct_tally"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "precinct", "candidate"],
                name="uq_precinct_tally_election_precinct_candidate",
            ),
        ]


class PrecinctDeclaration(models.Model):
    """Record of a precinct's declared results for an election."""

    election = models.ForeignKey(
        "elections.Election",
        on_delete=models.CASCADE,
        db_column="election_id",
    )
    precinct = models.ForeignKey(
        "geography.Precinct",
        on_delete=models.CASCADE,
        db_column="precinct_id",
    )
    declared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="declared_by_user_id",
    )
    declared_at = models.DateTimeField()

    class Meta:
        db_table = "precinct_declaration"
        constraints = [
            models.UniqueConstraint(
                fields=["election", "precinct"],
                name="uq_precinct_declaration_election_precinct",
            ),
        ]
