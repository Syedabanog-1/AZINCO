"""Passwords for the synthetic users the tests register.

None is written in the repository: the password comes from AZINCO_TEST_USER_PASSWORD
(set in .env, which generate_env.py fills with a random value) or is made fresh for the run.
"""

from __future__ import annotations

import os
import secrets


def _fresh() -> str:
    return f"T{secrets.token_urlsafe(18)}9!"


TEST_PASSWORD = os.environ.get("AZINCO_TEST_USER_PASSWORD") or _fresh()
WRONG_PASSWORD = _fresh()
