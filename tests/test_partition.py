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
