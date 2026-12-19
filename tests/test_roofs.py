"""Roof parts per building from the 3DBAG (roofs.py), and the roofs layer of a month."""
import gzip
import json
import math
import sqlite3
import struct

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from openhome_databuckets import build as B
from openhome_databuckets import publish
from openhome_databuckets import roofs as R
from test_build import setup  # noqa: F401  (fixture; pytest puts tests/ on the path)

PITCHED, FLAT, NO_DWELLING = 664100000013408, 664100000013553, 664100000099999


def gp_polygon(ring, hole=None):
    """A GeoPackage blob of a polygon (RD New), optionally with one hole."""
    rings = [ring] + ([hole] if hole is not None else [])
    body = struct.pack("<BII", 1, 3, len(rings))
    for r in rings:
        body += struct.pack("<I", len(r)) + np.asarray(r, dtype="<f8").tobytes()
    return b"GP" + bytes([0, 0b1]) + struct.pack("<i", 28992) + body


def square(x0, y0, w, h):
    return [[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h], [x0, y0]]


PARTS = [
    (PITCHED, 224.0, 45.0, square(0, 0, 10, 5), None),     # 50 m² seen from above
    (PITCHED, 44.0, 45.0, square(0, 5, 10, 5), None),
    (PITCHED, 215.3, 0.44, square(10, 0, 2, 4), None),
    (FLAT, 0.0, 0.0, square(20, 0, 10, 10), square(22, 2, 2, 2)),   # with a 4 m² hole
    (NO_DWELLING, 180.0, 30.0, square(40, 0, 10, 10), None),
]


def make_tile(path, parts=PARTS):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE lod22_2d (fid INTEGER PRIMARY KEY, geom BLOB, b3_azimut REAL, "
                "b3_hellingshoek REAL, identificatie TEXT)")
    for pid, az, slope, ring, hole in parts:
        con.execute("INSERT INTO lod22_2d VALUES (NULL, ?, ?, ?, ?)",
                    (gp_polygon(ring, hole), az, slope, f"NL.IMBAG.Pand.{pid:016d}"))
    con.commit()
    con.close()


def test_a_tile_gives_the_sloped_area(tmp_path):
    make_tile(tmp_path / "t.gpkg")
    d = R.read_tile(tmp_path / "t.gpkg")
    p = d[d.pand_id__int == PITCHED].sort_values("azimut__deg")
    assert list(p.azimut__deg.round()) == [44, 215, 224]
    assert p.oppervlak__m2.iloc[0] == pytest.approx(50 / math.cos(math.radians(45)))
    assert d.loc[d.pand_id__int == FLAT, "oppervlak__m2"].iloc[0] == pytest.approx(96.0)
    assert set(R.read_tile(tmp_path / "t.gpkg", np.array([FLAT])).pand_id__int) == {FLAT}


def test_a_tile_without_lod22_gives_nothing(tmp_path):
    sqlite3.connect(tmp_path / "e.gpkg").execute("CREATE TABLE pand (fid INTEGER)").close()
    assert R.read_tile(tmp_path / "e.gpkg").empty


def test_make_roofs_from_a_folder_once_per_building_rounded(tmp_path):
    tiles = tmp_path / "tiles"
    tiles.mkdir()
    make_tile(tmp_path / "a.gpkg")
    (tiles / "a.gpkg.gz").write_bytes(gzip.compress((tmp_path / "a.gpkg").read_bytes()))
    make_tile(tiles / "b.gpkg", [p for p in PARTS if p[0] == FLAT])     # FLAT on two tiles
    info = R.make_roofs(tmp_path / "roofs.parquet", source=tiles,
                        keep=np.array([PITCHED, FLAT]), progress=lambda _: None)
    d = pd.read_parquet(tmp_path / "roofs.parquet")
    assert info["rows"] == 4 and info["buildings"] == 2 and info["buildings_kept"] == "with a dwelling"
    assert list(d.pand_id__int) == sorted(d.pand_id__int)
    assert d[d.pand_id__int == PITCHED].oppervlak__m2.is_monotonic_decreasing
    assert sorted(d.azimut__deg) == [0.0, 44.0, 215.0, 224.0]               # whole degrees
    assert sorted(d.helling__deg) == pytest.approx([0.0, 0.4, 45.0, 45.0])  # 0.1 degree


def test_downloaded_tiles_are_not_kept(tmp_path, monkeypatch):
    make_tile(tmp_path / "a.gpkg")
    data = gzip.compress((tmp_path / "a.gpkg").read_bytes())
    monkeypatch.setattr(R, "tile_urls", lambda version: ["u/a", "u/b"])
    fetched = []

    def download(url, dest):
        fetched.append(url)
        dest.write_bytes(data)
    R.make_roofs(tmp_path / "out" / "roofs.parquet", keep=None, download=download,
                 progress=lambda _: None)
    assert fetched == ["u/a", "u/b"]
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["roofs.parquet"]


def test_a_month_with_roofs_has_them_per_bucket(setup, tmp_path):
    pop, part, grid, tmp = setup
    ids = pq.read_table(pop, columns=["pand_id__str"]).column(0).to_pylist()
    rows = [(int(i), 180.0, 35.0, 40.0 + k) for k, i in enumerate(ids[:300])]
    rows += [(999999999999, 90.0, 20.0, 10.0)]                      # not a dwelling's building
    roofs = tmp_path / "roofs.parquet"
    pd.DataFrame(rows, columns=["pand_id__int", "azimut__deg", "helling__deg", "oppervlak__m2"]
                 ).astype({"azimut__deg": "float32", "helling__deg": "float32",
                           "oppervlak__m2": "float32"}).to_parquet(roofs)
    roofs.with_name("roofs.parquet.json").write_text(json.dumps({"version": "v20250903"}))
    out = tmp / "r" / "2026-12"
    m = B.build(pop, out, partition_path=part, grid_path=grid, month="2026-12", batch_rows=300,
                with_label=False, roofs_path=roofs, progress=lambda _: None)
    publish.verify(out)
    files = sorted(out.glob("roofs-*.parquet"))
    assert len(files) == 4 and len({p.stat().st_size for p in files}) == 1
    assert m["sources"]["3dbag_roofs"] == "v20250903"
    assert set(m["columns"]["roofs"]) == {"pand_id__int", "azimut__deg", "helling__deg", "oppervlak__m2"}
    for f in files:
        b = f.stem.split("-")[1]
        mine = set(pq.read_table(out / f"bucket-{b}.parquet", columns=["pand_id__int"]).column(0).to_pylist())
        got = set(pq.read_table(f, columns=["pand_id__int"]).column(0).to_pylist())
        assert got <= mine
    total = sum(pq.read_metadata(f).num_rows for f in files)
    assert total == 300
    assert "roofs" not in m["app_layers"]
