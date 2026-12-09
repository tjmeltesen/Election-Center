"""UC03 race input validation."""

import pytest


def test_race_inputs_require_positive_ids_and_nonempty_names() -> None:
    from models.elections.race import Race

    for invalid in (
        {"election_id": 0, "name": "Mayor"},
        {"election_id": 1, "name": " "},
        {"election_id": 1, "name": "A" * 256},
        {"election_id": 1, "name": "Mayor", "display_order": -1},
        {"election_id": 1, "name": "Mayor", "unexpected": "field"},
    ):
        with pytest.raises(ValueError):
            Race.create(actor_user_id=1, **invalid)
