"""Settings from the environment."""
from __future__ import annotations

import os

# The label switch. Off: no label data, and no signature computed with a label, in anything
# that is published. Turn it on only when the terms of EP-Online allow passing the label (or a
# value derived from it) on per dwelling. See docs/label-switch.md.
LABEL_SWITCH_ENV = "NFH_BUCKETS_LABEL_IN_PUBLICATION"


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def label_switch() -> bool:
    return _flag(LABEL_SWITCH_ENV)
