"""Accounts, addresses, password recovery, and voter verification models."""

from __future__ import annotations

from typing import Any

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models

from common.validators import normalize_email


class AccountRole(models.TextChoices):
    ADMINISTRATOR = "Administrator", "Administrator"
    POLL_MANAGER = "Poll Manager", "Poll Manager"
    VOTER = "Voter", "Voter"


class AccountStatus(models.TextChoices):
    PENDING = "Pending", "Pending"
    APPROVED = "Approved", "Approved"
    DENIED = "Denied", "Denied"
    SUSPENDED = "Suspended", "Suspended"


class RequestStatus(models.TextChoices):
    PENDING = "Pending", "Pending"
    APPROVED = "Approved", "Approved"
    DENIED = "Denied", "Denied"


class AccountManager(BaseUserManager["Account"]):
    """Custom user manager keyed on normalized lowercase email."""

    def create_user(
        self,
        email: str,
        password: str | None = None,
        **extra_fields: Any,
    ) -> Account:
        """Create and save an Account with a normalized email and optional password."""
        normalized = normalize_email(email)
        if not normalized:
            raise ValueError("An email address is required.")
        if "phone" in extra_fields and not extra_fields["phone"]:
            extra_fields["phone"] = None
        extra_fields.setdefault("name", "")
        user = self.model(email=normalized, **extra_fields)
        if password is not None:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(
        self,
        email: str,
        password: str | None = None,
        **extra_fields: Any,
    ) -> Account:
        """Create and save an Approved Administrator superuser."""
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)
        extra_fields.setdefault("role", AccountRole.ADMINISTRATOR)
        extra_fields.setdefault("account_status", AccountStatus.APPROVED)

        if not extra_fields.get("is_staff"):
            raise ValueError("Superuser must have is_staff=True.")
        if not extra_fields.get("is_superuser"):
            raise ValueError("Superuser must have is_superuser=True.")
        if not password:
            raise ValueError("Superuser must have a password.")
        return self.create_user(email, password, **extra_fields)


class Account(AbstractBaseUser, PermissionsMixin):
    """Primary election account used for authentication, RBAC, and voter state."""

    user_id = models.AutoField(primary_key=True)
    email = models.EmailField(max_length=255, unique=True)
    name = models.CharField(max_length=255)
    phone = models.CharField(max_length=50, null=True, blank=True, unique=True)
    carrier = models.CharField(max_length=100, default="Other")
    dob = models.DateField(null=True, blank=True)
    role = models.CharField(
        max_length=50,
        choices=[
            ("Administrator", "Administrator"),
            ("Poll Manager", "Poll Manager"),
            ("Voter", "Voter"),
        ],
        default="Voter",
    )
    precinct = models.ForeignKey(
        "geography.Precinct",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        db_column="precinct_id",
        related_name="accounts",
    )
    account_status = models.CharField(
        max_length=50,
        choices=[
            ("Pending", "Pending"),
            ("Approved", "Approved"),
            ("Denied", "Denied"),
            ("Suspended", "Suspended"),
        ],
        default="Pending",
    )
    must_change_password = models.BooleanField(default=False)
    failed_attempts = models.IntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    date_joined = models.DateTimeField(auto_now_add=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["name"]

    objects = AccountManager()

    class Meta:
        db_table = "account"
        indexes = [
            models.Index(fields=["role", "account_status"], name="ix_account_role_status"),
            models.Index(fields=["dob"], name="ix_user_record_dob"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.email})" if self.name else self.email


class Address(models.Model):
    """Residential address belonging to an account."""

    address_id = models.AutoField(primary_key=True)
    user = models.OneToOneField(
        Account,
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="address",
    )
    city = models.ForeignKey(
        "geography.City",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        db_column="city_id",
        related_name="addresses",
    )
    street = models.CharField(max_length=255)
    zip_code = models.CharField(max_length=5, null=True, blank=True, db_column="zip")
    zip_plus4 = models.CharField(max_length=4, null=True, blank=True)
    verified = models.BooleanField(default=False)

    class Meta:
        db_table = "address"
        indexes = [models.Index(fields=["zip_code"], name="ix_address_zip")]

    def __str__(self) -> str:
        return self.street


class PasswordReset(models.Model):
    """Cookie-bound one-time code session for password recovery."""

    reset_id = models.AutoField(primary_key=True)
    user = models.ForeignKey(
        Account,
        on_delete=models.CASCADE,
        db_column="user_id",
        related_name="password_resets",
    )
    code_hash = models.CharField(max_length=64)
    token_hash = models.CharField(max_length=64, unique=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "password_reset"


class ProfileRequest(models.Model):
    """Pending voter registration application awaiting reviewer decision."""

    request_id = models.AutoField(primary_key=True)
    applicant = models.OneToOneField(
        Account,
        on_delete=models.CASCADE,
        db_column="applicant_user_id",
        related_name="profile_request",
    )
    reviewer = models.ForeignKey(
        Account,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        db_column="reviewer_user_id",
        related_name="reviewed_requests",
    )
    request_status = models.CharField(
        max_length=50,
        choices=RequestStatus.choices,
        default=RequestStatus.PENDING,
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    notification_outcome = models.CharField(max_length=100, null=True, blank=True)
    decision_notes = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "profile_request"


class IdentificationEvidence(models.Model):
    """Private identification document metadata attached to a ProfileRequest."""

    evidence_id = models.AutoField(primary_key=True)
    request = models.ForeignKey(
        ProfileRequest,
        on_delete=models.CASCADE,
        db_column="request_id",
        related_name="evidences",
    )
    document_type = models.CharField(max_length=100)
    document_reference = models.CharField(max_length=500)
    encrypted_id_value = models.CharField(max_length=500, null=True, blank=True)
    verification_result = models.CharField(max_length=100, null=True, blank=True)
    verified_by = models.ForeignKey(
        Account,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        db_column="verified_by_user_id",
        related_name="verified_evidences",
    )
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "identification_evidence"
