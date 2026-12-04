"""Session-bound proof that a manager previewed a ballot snapshot."""

import json

from services.security.hashing import matches_form_signature, sign_form_value


def preview_proof(
    session_token: str | None,
    *,
    ballot_id: int,
    revision: int,
    digest: str,
) -> str:
    """Sign the reviewed ballot revision and snapshot digest for this session."""
    snapshot = json.dumps([ballot_id, revision, digest])
    return sign_form_value(session_token, f"uc03-ballot-preview:{snapshot}")


def verify_preview_proof(
    session_token: str | None,
    proof: str | None,
    *,
    ballot_id: int,
    revision: int,
    digest: str,
) -> bool:
    """Verify that the same session reviewed the specified ballot snapshot."""
    expected = preview_proof(
        session_token,
        ballot_id=ballot_id,
        revision=revision,
        digest=digest,
    )
    return matches_form_signature(expected, proof)
