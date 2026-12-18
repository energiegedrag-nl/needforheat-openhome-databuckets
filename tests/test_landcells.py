import json
from pathlib import Path

import h3
import pytest
from shapely.geometry import Point, box, mapping

from openhome_databuckets import landcells as L
from openhome_databuckets import partition as P
from openhome_databuckets.cli import DEFAULT_PARTITION

ROOT = Path(__file__).parents[1]
V1, V2 = (ROOT / "partition" / f"partition-v{v}.csv" for v in (1, 2))


def test_a_cell_that_is_only_just_touched_counts():
    centre = h3.latlng_to_cell(52.09, 5.12, P.RESOLUTION)
    lat, lon = h3.cell_to_latlng(centre)
    assert L.land_cells([Point(lon, lat).buffer(0.001)]) == {centre}
    vlat, vlon = h3.cell_to_boundary(centre)[0]       # a corner: three cells meet
    assert len(L.land_cells([Point(vlon, vlat).buffer(0.0001)])) == 3


def test_extending_keeps_every_bucket_and_avoids_the_neighbours():
    centre = h3.latlng_to_cell(52.09, 5.12, P.RESOLUTION)
    cells = [P.Cell(c, 1000 + i, "west") for i, c in enumerate(sorted(h3.grid_disk(centre, 3)))]
    assign = P.make_partition(cells, n=16)
    new = set(h3.grid_ring(centre, 4))                # new cells that also touch each other
    after, after_cells = L.extend(assign, cells, new)
    assert {c: after[c] for c in assign} == assign
    assert set(after) == set(assign) | new
    assert P.report(after, after_cells)["adjacent_pairs_in_one_bucket"] == 0
    assert L.extend(assign, cells, new)[0] == after


def test_a_version_is_never_overwritten_and_an_incomplete_land_file_is_refused(tmp_path):
    with pytest.raises(FileExistsError):
        L.extend_partition(V1, tmp_path / "none", V2)
    land = tmp_path / "land.geojson"
    land.write_text(json.dumps({"numberMatched": 2, "features": [
        {"geometry": mapping(box(5, 52, 5.1, 52.1))}]}), encoding="utf-8")
    with pytest.raises(ValueError):
        L.read_land(land)


def test_version_2_is_version_1_plus_the_empty_land_cells():
    (a1, n1), (a2, n2) = P.read_partition(V1), P.read_partition(V2)
    assert {c: a2[c] for c in a1} == a1
    assert {c: n2[c] for c in n1} == n1
    added = set(a2) - set(a1)
    assert added == {"85196b8ffffffff", "85196d4bfffffff", "85196dd3fffffff",
                     "851f324ffffffff", "851f326bfffffff"}
    assert all(n2[c] == 0 for c in added)
    assert P.Lookup(a2, n2).smallest == P.Lookup(a1, n1).smallest
    assert DEFAULT_PARTITION.name == V2.name
