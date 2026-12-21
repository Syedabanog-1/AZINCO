"""Where the tests find the governed `rule-packs/` folder.

`AZINCO_RULE_PACKS_DIR` in the test container (the folder is copied to /app/rule-packs); otherwise
the repository's `rule-packs/` next to `services/`.
"""

from __future__ import annotations

import os
from pathlib import Path

RULE_PACKS = Path(
    os.environ.get("AZINCO_RULE_PACKS_DIR") or Path(__file__).resolve().parents[3] / "rule-packs"
)
