"""Cells of the partition that hold land but no dwellings yet.

The first partition only has the cells with dwellings. A later version adds the cells that touch
Dutch land, so that a new house (or a map pin) there has a fixed bucket that is not the bucket
of a neighbouring cell. The cells that are in the partition already keep their bucket.

Land: the municipal areas without generalisation of CBS (open data, PDOK), as GeoJSON in WGS84.
"""
from __future__ import annotations

import csv
import json
import shutil
import urllib.request
from collections import Counter
from pathlib import Path

import h3
import shapely
from shapely.geometry import Polygon, shape

from .partition import (N_BUCKETS, RESOLUTION, Cell, neighbours, read_partition, report,
                        write_partition)


LAND_URL = ("https://service.pdok.nl/cbs/gebiedsindelingen/2025/wfs/v1_0?service=WFS&version=2.0.0"
            "&request=GetFeature&typeNames=gebiedsindelingen:gemeente_niet_gegeneraliseerd"
            "&outputFormat=application/json&srsName=EPSG:4326&count=1000")


def download_land(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with urllib.request.urlopen(LAND_URL, timeout=300) as r, open(tmp, "wb") as f:  # noqa: S310
        shutil.copyfileobj(r, f, 1 << 20)
    tmp.replace(path)
    return path


def read_land(path: Path) -> list:
    """The polygons of the land areas."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("numberMatched", len(data["features"])) != len(data["features"]):
        raise ValueError(f"{path}: not all areas are in the file")
    areas = [shape(f["geometry"]) for f in data["features"]]
    return [p for a in areas for p in getattr(a, "geoms", [a])]


def land_cells(polygons: list) -> set[str]:
    """Every cell that touches one of the polygons, however little."""
    west, south, east, north = shapely.total_bounds(polygons)
    m = 0.3      # degrees, more than a cell's radius: every touching cell has its centre inside
    corners = h3.LatLngPoly([(south - m, west - m), (south - m, east + m),
                             (north + m, east + m), (north + m, west - m)])
    candidates = h3.polygon_to_cells(corners, RESOLUTION)
    tree = shapely.STRtree(polygons)
    return {c for c in candidates
            if len(tree.query(Polygon([(lon, lat) for lat, lon in h3.cell_to_boundary(c)]),
                              predicate="intersects"))}


def extend(assign: dict[str, int], cells: list[Cell], new: set[str],
           n: int = N_BUCKETS) -> tuple[dict[str, int], list[Cell]]:
    """The partition with the ``new`` cells added (0 dwellings); nothing else changes.

    A new cell gets, of the buckets that none of its neighbours has, the one with the fewest
    cells (then the fewest dwellings, then the lowest number). Its part of the country is that of
    most of its neighbours. Cells are added in order of id, so the result is deterministic.
    """
    assign, cells = dict(assign), list(cells)
    region = {c.h3: c.region for c in cells}
    n_cells, dwellings = Counter(assign.values()), Counter()
    for c in cells:
        dwellings[assign[c.h3]] += c.dwellings
    for c in sorted(set(new) - set(assign)):
        near = [m for m in neighbours(c) if m in assign]
        free = set(range(n)) - {assign[m] for m in near}
        b = min(free, key=lambda k: (n_cells[k], dwellings[k], k))
        votes = Counter(region[m] for m in near if region.get(m))
        region[c] = min(votes, key=lambda r: (-votes[r], r)) if votes else None
        assign[c] = b
        n_cells[b] += 1
        cells.append(Cell(c, 0, region[c]))
    return assign, cells


def read_cells(path: Path) -> list[Cell]:
    with open(path, encoding="utf-8") as f:
        return [Cell(r["h3_r5"], int(r["dwellings_at_creation"]), r["region"] or None)
                for r in csv.DictReader(f)]


def extend_partition(base: Path, land: Path, out: Path) -> dict:
    """Write ``out``: the partition ``base`` plus every land cell that is not in it."""
    if out.exists():
        raise FileExistsError(f"{out} exists already; a partition version does not change")
    assign, _ = read_partition(base)
    new = land_cells(read_land(land)) - set(assign)
    assign, cells = extend(assign, read_cells(base), new)
    write_partition(assign, out, cells)
    return {**report(assign, cells), "added": {c: assign[c] for c in sorted(new)}}
