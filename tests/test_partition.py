from collections import Counter
from pathlib import Path

import h3
import pytest

from openhome_databuckets import partition as P


def _cells(n_rings=6, seed_cell=None):
    """A patch of resolution-5 cells around Utrecht with uneven counts and four regions."""
    centre = seed_cell or h3.latlng_to_cell(52.09, 5.12, P.RESOLUTION)
    cells = sorted(h3.grid_disk(centre, n_rings))
    out = []
    for i, c in enumerate(cells):
        lat, lon = h3.cell_to_latlng(c)
        region = ("noord" if lat > 52.2 else "zuid") if lon < 5.1 else ("oost" if lat > 52.0 else "west")
        out.append(P.Cell(c, 1000 + (i * 7919) % 50_000, region))
    return out


def test_no_neighbours_in_a_bucket_every_region_and_balanced():
    cells = _cells()
    assign = P.make_partition(cells, n=8)
    rep = P.report(assign, cells, n=8)
    assert rep["adjacent_pairs_in_one_bucket"] == 0
    assert rep["missing_regions"] == 0
    assert rep["max_deviation_from_mean"] < 0.05
    assert set(assign.values()) == set(range(8))


def test_the_partition_is_deterministic():
    cells = _cells(4)
    assert P.make_partition(cells, n=4) == P.make_partition(list(reversed(cells)), n=4)


def test_written_and_read_back(tmp_path):
    cells = _cells(3)
    assign = P.make_partition(cells, n=4)
    P.write_partition(assign, tmp_path / "p.csv", cells)
    back, counts = P.read_partition(tmp_path / "p.csv")
    assert back == assign
    assert counts == {c.h3: c.dwellings for c in cells}


def test_a_postcode_goes_whole_to_the_bucket_of_its_main_cell():
    cells = _cells(2)
    assign = P.make_partition(cells, n=4)
    a, b = [c.h3 for c in cells if assign[c.h3] == 0][0], [c.h3 for c in cells if assign[c.h3] == 1][0]
    lookup = P.Lookup(assign, {c.h3: c.dwellings for c in cells})
    lookup.fit_pc6({"1234AB": Counter({a: 3, b: 5}), "1234AC": Counter({a: 2, b: 2})})
    assert lookup.bucket("1234AB", a) == 1          # most of its dwellings are in cell b
    assert lookup.bucket("1234AC", b) == lookup.bucket("1234AC", a)   # a tie: one bucket
    assert lookup.bucket(None, a) == 0


def test_a_new_cell_goes_to_the_smallest_bucket_and_is_reported():
    cells = _cells(2)
    assign = P.make_partition(cells, n=4)
    lookup = P.Lookup(assign, {c.h3: c.dwellings for c in cells})
    far = h3.latlng_to_cell(53.4, 6.9, P.RESOLUTION)
    assert lookup.bucket(None, far) == lookup.smallest
    assert lookup.new_cells == {far}


def test_landsdelen_cover_all_provinces():
    provinces = {"Groningen", "Fryslân", "Drenthe", "Overijssel", "Flevoland", "Gelderland",
                 "Utrecht", "Noord-Holland", "Zuid-Holland", "Zeeland", "Noord-Brabant", "Limburg"}
    assert provinces <= set(P.LANDSDEEL)
    assert set(P.LANDSDEEL.values()) == set(P.REGIONS)


STORED = Path(__file__).parents[1] / "partition"


@pytest.mark.parametrize("version", [1, 2])
def test_the_stored_partition_meets_the_requirements(version):
    n = 16
    path = STORED / f"partition-v{version}.csv"
    assign, counts = P.read_partition(path)
    import csv
    with open(path, encoding="utf-8") as f:
        regions = {r["h3_r5"]: r["region"] or None for r in csv.DictReader(f)}
    cells = [P.Cell(c, counts[c], regions[c]) for c in assign]
    rep = P.report(assign, cells, n=n)
    assert rep["adjacent_pairs_in_one_bucket"] == 0
    assert rep["missing_regions"] == 0
    assert rep["max_deviation_from_mean"] < 0.01


def _two_neighbours():
    """A lookup, and two neighbouring cells with their buckets, the first with the lowest id."""
    assign, counts = P.read_partition(STORED / "partition-v2.csv")
    a = "85196953fffffff"                                   # Amsterdam
    b = min(c for c in P.neighbours(a) if c in assign and c > a)
    return P.Lookup(assign, counts), a, b, assign[a], assign[b]


def test_a_postcode_keeps_its_bucket_while_it_has_a_dwelling_there():
    lookup, a, b, in_a, in_b = _two_neighbours()
    cells = {"1000AA": Counter({a: 1, b: 9}),               # the majority moved away: kept
             "1000AB": Counter({a: 5, b: 5}),               # a tie: the bucket it had
             "1000AC": Counter({b: 4}),                     # nothing left in a: moves
             "1000AD": Counter({a: 2, b: 3})}               # new: the majority
    lookup.fit_pc6(cells, {"1000AA": in_a, "1000AB": in_b, "1000AC": in_a, "9999ZZ": 3})
    assert lookup.pc6 == {"1000AA": in_a, "1000AB": in_b, "1000AC": in_b, "1000AD": in_b}
    assert lookup.kept == {"1000AA", "1000AB"}
    assert lookup.moved == {"1000AC": (in_a, in_b)}


def test_version_2_keeps_the_postcodes_of_version_1():
    v1, v2 = (P.Lookup(*P.read_partition(STORED / f"partition-v{v}.csv")) for v in (1, 2))
    _, a, b, _, _ = _two_neighbours()
    v1.fit_pc6({"1000AA": Counter({a: 6, b: 5}), "1000AB": Counter({a: 5, b: 6})})
    v2.fit_pc6({"1000AA": Counter({a: 5, b: 6}), "1000AB": Counter({a: 6, b: 5})}, v1.pc6)
    assert v2.pc6 == v1.pc6 and not v2.moved
