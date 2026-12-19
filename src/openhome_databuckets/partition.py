"""The fixed partition: H3 cells (resolution 5) to buckets, and postcodes (PC6) to buckets.

A bucket is the unit an app fetches: always a whole bucket, so the server only learns "one of
the N". The partition is made once, from the dwelling counts per cell, and stored with a version
number (``partition/partition-v2.csv``); it does not change from month to month, and a
postcode keeps its bucket (below), so the same address keeps asking for the same file.

Version 2 is version 1 plus the cells with land but without dwellings (see :mod:`.landcells`).

Requirements, in order of weight:

1. **No two neighbouring cells in one bucket** (H3 ``grid_disk`` k=1): a bucket says nothing
   about one region.
2. **Every bucket has cells in every part of the country** (the four CBS landsdelen), where the
   number of cells allows it.
3. **Equal numbers of dwellings per bucket**: every bucket is an anonymity set of the same size.
   (The files are also padded to equal sizes, see :mod:`openhome_databuckets.pad`.)

Method: sort the cells by number of dwellings and deal them out in snake order (0..N-1,
N-1..0, ...), so every bucket gets one cell of each size class (a mix of city and countryside);
then swap cells between buckets as long as that lowers the penalty. Everything is deterministic:
the same counts give the same table.

A postcode (PC6) can straddle two cells. It goes, whole, to the bucket of the cell that holds most
of its dwellings, so an app that knows the postcode knows the bucket without asking anything. After
that it keeps the bucket of the month before for as long as one of its dwellings is still in a cell
of that bucket, also when another cell has more of them by then: a few new or demolished houses do
not move a postcode (:meth:`Lookup.fit_pc6`).
"""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import h3

RESOLUTION = 5
N_BUCKETS = 16

# CBS landsdelen
LANDSDEEL = {
    "Groningen": "noord", "Fryslân": "noord", "Friesland": "noord", "Drenthe": "noord",
    "Overijssel": "oost", "Flevoland": "oost", "Gelderland": "oost",
    "Utrecht": "west", "Noord-Holland": "west", "Zuid-Holland": "west", "Zeeland": "west",
    "Noord-Brabant": "zuid", "Limburg": "zuid",
}
REGIONS = ("noord", "oost", "west", "zuid")

W_ADJACENT = 1000.0
W_REGION = 100.0


@dataclass(frozen=True)
class Cell:
    h3: str
    dwellings: int
    region: str | None


_NEIGHBOURS: dict[str, frozenset[str]] = {}


def neighbours(cell: str) -> frozenset[str]:
    if cell not in _NEIGHBOURS:
        _NEIGHBOURS[cell] = frozenset(h3.grid_disk(cell, 1)) - {cell}
    return _NEIGHBOURS[cell]


def _penalty_parts(assign: dict[str, int], cells: dict[str, Cell], n: int):
    sizes = [0] * n
    regions: list[Counter] = [Counter() for _ in range(n)]
    for c, b in assign.items():
        sizes[b] += cells[c].dwellings
        if cells[c].region:
            regions[b][cells[c].region] += 1
    adjacent = sum(1 for c, b in assign.items() for m in neighbours(c)
                   if m in assign and assign[m] == b and m > c)
    present = {cells[c].region for c in cells if cells[c].region}
    missing = sum(len(present - set(r)) for r in regions)
    mean = sum(sizes) / n
    imbalance = sum(abs(s - mean) for s in sizes) / mean if mean else 0.0
    return adjacent, missing, imbalance, sizes


def penalty(assign: dict[str, int], cells: dict[str, Cell], n: int) -> float:
    adjacent, missing, imbalance, _ = _penalty_parts(assign, cells, n)
    return W_ADJACENT * adjacent + W_REGION * missing + imbalance


def make_partition(cells: list[Cell], n: int = N_BUCKETS, max_passes: int = 50) -> dict[str, int]:
    """Cell -> bucket (0..n-1)."""
    by_id = {c.h3: c for c in cells}
    order = sorted(cells, key=lambda c: (-c.dwellings, c.h3))
    assign: dict[str, int] = {}
    for i, c in enumerate(order):
        rnd, pos = divmod(i, n)
        assign[c.h3] = pos if rnd % 2 == 0 else n - 1 - pos
    best = penalty(assign, by_id, n)
    ids = [c.h3 for c in order]
    for _ in range(max_passes):
        improved = False
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                if assign[a] == assign[b]:
                    continue
                assign[a], assign[b] = assign[b], assign[a]
                p = penalty(assign, by_id, n)
                if p < best - 1e-12:
                    best, improved = p, True
                else:
                    assign[a], assign[b] = assign[b], assign[a]
        if not improved:
            break
    return assign


def report(assign: dict[str, int], cells: list[Cell], n: int = N_BUCKETS) -> dict:
    """The checks, for the manifest and the build log."""
    adjacent, missing, imbalance, sizes = _penalty_parts(assign, {c.h3: c for c in cells}, n)
    mean = sum(sizes) / n
    return {
        "buckets": n,
        "cells": len(assign),
        "adjacent_pairs_in_one_bucket": adjacent,
        "missing_regions": missing,
        "dwellings_min": min(sizes), "dwellings_max": max(sizes),
        "max_deviation_from_mean": round(max(abs(s - mean) for s in sizes) / mean, 4),
    }


# --- the stored table ------------------------------------------------------------------------

def write_partition(assign: dict[str, int], path: Path, cells: list[Cell]) -> None:
    by_id = {c.h3: c for c in cells}
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["h3_r5", "bucket", "dwellings_at_creation", "region"])
        for c in sorted(assign):
            w.writerow([c, assign[c], by_id[c].dwellings, by_id[c].region or ""])


def read_partition(path: Path) -> tuple[dict[str, int], dict[str, int]]:
    """(cell -> bucket, cell -> dwellings when the partition was made)."""
    assign, counts = {}, {}
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            assign[row["h3_r5"]] = int(row["bucket"])
            counts[row["h3_r5"]] = int(row["dwellings_at_creation"])
    return assign, counts


def read_pc6(path: Path) -> dict[str, int]:
    """Postcode -> bucket, from the ``pc6-bucket.csv`` of a built month."""
    with open(path, encoding="utf-8", newline="") as f:
        out = {row["postcode6"]: int(row["bucket"]) for row in csv.DictReader(f)}
    if not out:
        raise ValueError(f"{path}: no postcodes")
    return out


class Lookup:
    """Bucket of a dwelling, from its postcode (PC6) or, without one, its cell.

    A cell that is not in the table (new houses outside the cells of the partition) goes to the
    bucket that had the fewest dwellings when the partition was made; :attr:`new_cells` lists
    them, so the manifest can say that a new partition version is due.
    """

    def __init__(self, assign: dict[str, int], counts: dict[str, int]):
        self.assign = dict(assign)
        n = max(assign.values()) + 1
        sizes = [0] * n
        for c, b in assign.items():
            sizes[b] += counts.get(c, 0)
        self.smallest = min(range(n), key=lambda b: (sizes[b], b))
        self.n = n
        self.new_cells: set[str] = set()
        self.pc6: dict[str, int] = {}
        self.kept: set[str] = set()                     # kept, though another cell has more
        self.moved: dict[str, tuple[int, int]] = {}     # postcode -> (bucket before, bucket now)

    def cell_bucket(self, cell: str) -> int:
        b = self.assign.get(cell)
        if b is None:
            self.new_cells.add(cell)
            return self.smallest
        return b

    def fit_pc6(self, pc6_cells: dict[str, Counter],
                previous: dict[str, int] | None = None) -> None:
        """Every postcode to one bucket.

        A postcode in ``previous`` (the month before, :func:`read_pc6`) keeps that bucket while at
        least one of its dwellings is in a cell of it. Otherwise: the bucket of the cell with most
        of its dwellings (ties: the lowest cell id, so the result does not depend on the reading
        order). Neighbouring cells never share a bucket, so the bucket tells which cell it was.
        """
        previous = previous or {}
        for pc6, counter in pc6_cells.items():
            before = previous.get(pc6)
            most = self.cell_bucket(min(counter, key=lambda c: (-counter[c], c)))
            if before is None or before == most:
                self.pc6[pc6] = most
            elif any(self.cell_bucket(c) == before for c in counter):
                self.pc6[pc6] = before
                self.kept.add(pc6)
            else:
                self.pc6[pc6] = most
                self.moved[pc6] = (before, most)

    def bucket(self, pc6: str | None, cell: str) -> int:
        if pc6 and pc6 in self.pc6:
            return self.pc6[pc6]
        return self.cell_bucket(cell)


    def postcode_index(self) -> dict:
        """The small table an app uses to find its bucket without asking (postcode-bucket.json).

        Per four-digit postcode the bucket most of its PC6s are in, and only the PC6s that differ;
        plus the cell table, for a map pin without a postcode, and the bucket of unknown cells.
        Every app fetches the same file, so fetching it tells nothing.
        """
        by_pc4: dict[str, Counter] = defaultdict(Counter)
        for p6, b in self.pc6.items():
            by_pc4[p6[:4]][b] += 1
        pc4 = {k: min(c.items(), key=lambda kv: (-kv[1], kv[0]))[0] for k, c in sorted(by_pc4.items())}
        pc6 = {p6: b for p6, b in sorted(self.pc6.items()) if pc4[p6[:4]] != b}
        return {"format": 1, "buckets": self.n, "h3_resolution": RESOLUTION,
                "pc4": pc4, "pc6": pc6, "cells": dict(sorted(self.assign.items())),
                "other_cells": self.smallest}


def bucket_from_index(index: dict, postcode: str) -> int | None:
    """What an app does with postcode-bucket.json (reference for the app's tests)."""
    p = postcode.replace(" ", "").upper()
    if p in index["pc6"]:
        return index["pc6"][p]
    return index["pc4"].get(p[:4])


def cells_from_counts(counts: dict[str, int], regions: dict[str, Counter]) -> list[Cell]:
    """Cells with their majority landsdeel (from the provinces of their dwellings)."""
    out = []
    for c, n in counts.items():
        r = regions.get(c)
        region = min(r, key=lambda k: (-r[k], k)) if r else None
        out.append(Cell(c, n, region))
    return out


def count_cells(points, resolution: int = RESOLUTION):
    """Dwellings, provinces and postcodes per cell, from (lat, lon, province, pc6) tuples."""
    counts: Counter = Counter()
    regions: dict[str, Counter] = defaultdict(Counter)
    pc6_cells: dict[str, Counter] = defaultdict(Counter)
    for lat, lon, province, pc6 in points:
        c = h3.latlng_to_cell(lat, lon, resolution)
        counts[c] += 1
        if province in LANDSDEEL:
            regions[c][LANDSDEEL[province]] += 1
        if pc6:
            pc6_cells[pc6][c] += 1
    return counts, regions, pc6_cells
