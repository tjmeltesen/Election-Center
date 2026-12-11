"""Geographic hierarchy, precinct profiles, and ZIP+4 coverage models."""

from django.core.exceptions import ValidationError
from django.db import models


class State(models.Model):
    """Top-level geographic state unit."""

    state_id = models.AutoField(primary_key=True)
    state_code = models.CharField(max_length=2, unique=True)
    state_name = models.CharField(max_length=255, unique=True)

    class Meta:
        db_table = "state"
        ordering = ["state_name", "state_id"]

    def __str__(self) -> str:
        return f"{self.state_name} ({self.state_code})"


class County(models.Model):
    """County belonging to a state."""

    county_id = models.AutoField(primary_key=True)
    state = models.ForeignKey(
        State,
        on_delete=models.PROTECT,
        db_column="state_id",
        related_name="counties",
    )
    county_name = models.CharField(max_length=255)

    class Meta:
        db_table = "county"
        ordering = ["county_name", "county_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["state", "county_name"],
                name="uq_county_state_name",
            )
        ]

    def __str__(self) -> str:
        return self.county_name


class City(models.Model):
    """City belonging to a county."""

    city_id = models.AutoField(primary_key=True)
    county = models.ForeignKey(
        County,
        on_delete=models.PROTECT,
        db_column="county_id",
        related_name="cities",
    )
    city_name = models.CharField(max_length=255)

    class Meta:
        db_table = "city"
        ordering = ["city_name", "city_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["county", "city_name"],
                name="uq_city_county_name",
            )
        ]

    def __str__(self) -> str:
        return self.city_name


class ElectoralConstituency(models.Model):
    """Electoral constituency within a city."""

    constituency_id = models.AutoField(primary_key=True)
    city = models.ForeignKey(
        City,
        on_delete=models.PROTECT,
        db_column="city_id",
        related_name="constituencies",
    )
    constituency_name = models.CharField(max_length=255)

    class Meta:
        db_table = "electoral_constituency"
        ordering = ["constituency_name", "constituency_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["city", "constituency_name"],
                name="uq_constituency_city_name",
            )
        ]

    def __str__(self) -> str:
        return self.constituency_name


class Precinct(models.Model):
    """Precinct within a city, optionally mapped to a same-city constituency."""

    precinct_id = models.AutoField(primary_key=True)
    city = models.ForeignKey(
        City,
        on_delete=models.PROTECT,
        db_column="city_id",
        related_name="precincts",
    )
    constituency = models.ForeignKey(
        ElectoralConstituency,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        db_column="constituency_id",
        related_name="precincts",
    )
    precinct_name = models.CharField(max_length=255)

    class Meta:
        db_table = "precinct"
        ordering = ["precinct_name", "precinct_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["city", "precinct_name"],
                name="uq_precinct_city_name",
            )
        ]

    def clean(self) -> None:
        """Enforce that any linked constituency belongs to the precinct's city."""
        super().clean()
        if (
            self.constituency_id is not None
            and self.city_id is not None
            and self.constituency is not None
            and self.constituency.city_id != self.city_id
        ):
            raise ValidationError(
                {
                    "constituency": (
                        "A precinct can only be mapped to a constituency in its own city."
                    )
                }
            )

    def __str__(self) -> str:
        return self.precinct_name


class PrecinctProfile(models.Model):
    """Polling location and election-office contact for a precinct."""

    precinct = models.OneToOneField(
        Precinct,
        primary_key=True,
        on_delete=models.CASCADE,
        db_column="precinct_id",
        related_name="profile",
    )
    polling_location = models.CharField(max_length=255)
    office_name = models.CharField(max_length=255)
    office_phone = models.CharField(max_length=50)
    office_email = models.CharField(max_length=255)
    office_mailing_address = models.CharField(max_length=255)

    class Meta:
        db_table = "precinct_profile"

    def __str__(self) -> str:
        return f"Profile for {self.precinct_id}: {self.polling_location}"


class PrecinctZipCoverage(models.Model):
    """Non-overlapping ZIP+4 coverage assignments per precinct."""

    zip_code = models.CharField(max_length=5, db_column="zip")
    zip_plus4 = models.CharField(max_length=4)
    precinct = models.ForeignKey(
        Precinct,
        on_delete=models.CASCADE,
        db_column="precinct_id",
        related_name="zip_coverages",
    )

    class Meta:
        db_table = "precinct_zip_coverage"
        constraints = [
            models.UniqueConstraint(
                fields=["zip_code", "zip_plus4"],
                name="uq_precinct_zip_coverage_zip_plus4",
            )
        ]
        indexes = [
            models.Index(
                fields=["precinct", "zip_code", "zip_plus4"],
                name="ix_zip_coverage_precinct",
            )
        ]

    def __str__(self) -> str:
        return f"{self.zip_code}-{self.zip_plus4} -> {self.precinct_id}"
