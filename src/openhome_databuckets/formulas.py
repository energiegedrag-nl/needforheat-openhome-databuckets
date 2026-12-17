"""Campaign formulas, computed in the publication phase for every dwelling.

The apps no longer evaluate formulas: a campaign picks result columns from the bucket, and the
app rounds and uploads those. A formula is listed here with a name, a version and the function
that computes it from the population (one batch, a pandas DataFrame with the AnonyMate column
names and the signature results). Its output column is ``f_<name>__<unit>`` and it is checked
against the column list like every other column; the inputs it uses go into the shadow bucket
through :data:`Formula.inputs`.

None are listed yet: the formulas of running campaigns are moved here one by one, each with a
test with known answers.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import pandas as pd


@dataclass(frozen=True)
class Formula:
    name: str             # f_<name>__<unit>, the column in the bucket
    version: int
    description: str
    inputs: tuple[str, ...]
    compute: Callable[[pd.DataFrame], pd.Series]


FORMULAS: list[Formula] = []


def columns() -> dict[str, str]:
    return {f.name: f"formula {f.name} v{f.version}: {f.description}" for f in FORMULAS}
