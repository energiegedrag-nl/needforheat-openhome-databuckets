"""Roof parts per building from the 3DBAG: orientation, slope and sloped area, for solar panels.

The 3DBAG GeoPackage tiles have a layer ``lod22_2d``: one row per roof part of the LoD 2.2 model,
with ``b3_azimut`` (0 = north, 90 = east), ``b3_hellingshoek`` (slope in degrees) and the footprint
of the part. The sloped area is that footprint divided by the cosine of the slope; on three
buildings it was within 0.5 % of the roof surfaces of the LoD 2.2 geometry the 3DBAG API serves.

The roof parts change only with a new 3DBAG version (a few times a year), so they are made once
per version (:func:`make_roofs`, workflow ``roofs.yml``) and published as release
``roofs-<version>``. The monthly build takes that file and writes ``roofs-NN.parquet`` per bucket,
only for the buildings of the bucket's dwellings.

Tiles are read one at a time and not kept: the whole 3DBAG is about 20 GB as GeoPackages.
"""
from __future__ import annotations

import gzip
import hashlib
import shutil
import sqlite3
import struct
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Iterator

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

THREEDBAG_VERSION = "v20250903"
TILE_INDEX = "https://data.3dbag.nl/{version}/tile_index.fgb"
RELEASE_PREFIX = "roofs-"
FILE_NAME = "roofs.parquet"

SCHEMA = pa.schema([("pand_id__int", pa.int64()), ("azimut__deg", pa.float32()),
                    ("helling__deg", pa.float32()), ("oppervlak__m2", pa.float32())])


# --- reading one tile -------------------------------------------------------------------------

def _rings(blob: bytes | None) -> list[tuple[np.ndarray, bool]]:
    """The rings of a GeoPackage (multi)polygon as ``[(xy, is_hole), ...]``; empty otherwise."""
    if not blob or blob[:2] != b"GP" or blob[3] & 0b10000:
        return []
    env = (blob[3] >> 1) & 0b111
    off = 8 + ((0, 32, 48, 48, 64)[env] if env <= 4 else 0)
    out: list[tuple[np.ndarray, bool]] = []
    try:
        _wkb(blob, off, out)
    except (struct.error, ValueError):
        return []
    return out


def _wkb(b: bytes, off: int, out: list) -> int:
    e = "<" if b[off] == 1 else ">"
    t = struct.unpack_from(e + "I", b, off + 1)[0]
    off += 5
    code = t & 0x0FFFFFFF
    base, iso = code % 1000, code // 1000
    dim = 2 + bool(t & 0x80000000 or iso in (1, 3)) + bool(t & 0x40000000 or iso in (2, 3))
    if base == 3:                                    # polygon
        (nr,) = struct.unpack_from(e + "I", b, off)
        off += 4
        for k in range(nr):
            (n,) = struct.unpack_from(e + "I", b, off)
            off += 4
            xy = np.frombuffer(b, dtype=e + "f8", count=n * dim, offset=off).reshape(n, dim)
            off += 8 * n * dim
            out.append((xy[:, :2], k > 0))
        return off
    if base == 6:                                    # multipolygon
        (np_,) = struct.unpack_from(e + "I", b, off)
        off += 4
        for _ in range(np_):
            off = _wkb(b, off, out)
        return off
    raise ValueError(f"not a polygon: {t}")


def footprint_area(blob: bytes | None) -> float:
    """The area of a GeoPackage polygon in its own units (m² in RD New), holes subtracted."""
    total = 0.0
    for xy, hole in _rings(blob):
        x, y = xy[:, 0], xy[:, 1]
        a = 0.5 * abs(float(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1))))
        total += -a if hole else a
    return total


def _in_sorted(x: np.ndarray, keep: np.ndarray) -> np.ndarray:
    if len(keep) == 0:
        return np.zeros(len(x), dtype=bool)
    i = np.clip(np.searchsorted(keep, x), 0, len(keep) - 1)
    return keep[i] == x


def read_tile(path: str | Path, keep: np.ndarray | None = None) -> pd.DataFrame:
    """The roof parts of one 3DBAG GeoPackage tile. ``keep``: only these building ids (sorted)."""
    con = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "lod22_2d" not in tables:
            return SCHEMA.empty_table().to_pandas()
        d = pd.read_sql_query("SELECT identificatie, b3_azimut, b3_hellingshoek, geom "
                              "FROM lod22_2d", con)
    finally:
        con.close()
    ids = pd.to_numeric(d["identificatie"].astype(str).str.extract(r"(\d{16})$")[0],
                        errors="coerce")
    d = d[ids.notna()]
    ids = ids[ids.notna()].astype(np.int64).to_numpy()
    if keep is not None:
        sel = _in_sorted(ids, keep)
        d, ids = d[sel], ids[sel]
    slope = pd.to_numeric(d["b3_hellingshoek"], errors="coerce").to_numpy(dtype=float)
    flat = np.array([footprint_area(g) for g in d["geom"]], dtype=float)
    area = flat / np.cos(np.radians(np.clip(slope, 0.0, 89.0)))
    out = pd.DataFrame({
        "pand_id__int": ids,
        "azimut__deg": pd.to_numeric(d["b3_azimut"], errors="coerce").to_numpy(dtype=float),
        "helling__deg": slope,
        "oppervlak__m2": area,
    })
    return out[np.isfinite(out["helling__deg"]) & (out["oppervlak__m2"] > 0)].reset_index(drop=True)


def rounded(df: pd.DataFrame) -> pd.DataFrame:
    """Whole degrees for the orientation, 0.1 degree and 0.1 m² for slope and area: far finer
    than the 3DBAG itself, and small."""
    return pd.DataFrame({
        "pand_id__int": df["pand_id__int"].astype(np.int64),
        "azimut__deg": df["azimut__deg"].round(0).astype(np.float32),
        "helling__deg": df["helling__deg"].round(1).astype(np.float32),
        "oppervlak__m2": df["oppervlak__m2"].round(1).astype(np.float32),
    })


# --- all tiles --------------------------------------------------------------------------------

def tile_urls(version: str = THREEDBAG_VERSION) -> list[str]:
    """The GeoPackage URLs of every tile, from the 3DBAG tile index (FlatGeobuf, read with
    DuckDB's spatial extension). Since 11-2026 the index of v20250903 lists only the CityJSON
    files; the GeoPackage sits next to each (``.city.json.gz`` -> ``.gpkg.gz``)."""
    import duckdb
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    idx = con.execute(f"SELECT * EXCLUDE geom FROM ST_Read('{TILE_INDEX.format(version=version)}') "
                      "ORDER BY tile_id").fetchdf()
    if "gpkg_download" in idx.columns:
        return list(idx["gpkg_download"])
    return list(idx["cj_download"].str.replace(r"\.city\.json\.gz$", ".gpkg.gz", regex=True))


RETRIES = 6            # a reset connection now and then is normal over 9,000 downloads
PARALLEL = 4           # tiles downloaded ahead while one is read


def _download(url: str, dest: Path, *, retries: int = RETRIES, wait=time.sleep) -> None:
    """Download ``url`` to ``dest``, trying again after a network error (5, 10, 20... s)."""
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=300) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f)
            return
        except (OSError, urllib.error.URLError):
            if attempt == retries - 1:
                raise
            wait(5 * 2 ** attempt)


def _tiles(source: Path | None, version: str, tmp: Path,
           download: Callable[[str, Path], None]) -> Iterator[tuple[Path, int, int]]:
    """(GeoPackage path, number, total) for every tile: from a folder of ``*.gpkg``/``*.gpkg.gz``
    (a local copy) or downloaded one at a time."""
    g = tmp / "tile.gpkg"
    if source is not None:
        files = sorted(source.glob("*.gpkg")) + sorted(source.glob("*.gpkg.gz"))
        for i, f in enumerate(files):
            if f.suffix == ".gz":
                with gzip.open(f) as src, open(g, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                yield g, i, len(files)
            else:
                yield f, i, len(files)
        return
    from concurrent.futures import ThreadPoolExecutor
    urls = tile_urls(version)

    def fetch(i: int) -> Path:
        gz = tmp / f"tile-{i}.gpkg.gz"
        download(urls[i], gz)
        return gz

    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        ahead = {i: pool.submit(fetch, i) for i in range(min(PARALLEL * 2, len(urls)))}
        for i in range(len(urls)):
            gz = ahead.pop(i).result()
            nxt = i + PARALLEL * 2
            if nxt < len(urls):
                ahead[nxt] = pool.submit(fetch, nxt)
            with gzip.open(gz) as src, open(g, "wb") as dst:
                shutil.copyfileobj(src, dst)
            gz.unlink()
            yield g, i, len(urls)


def make_roofs(out: Path, *, source: Path | None = None, keep: np.ndarray | None = None,
               version: str = THREEDBAG_VERSION, download=_download, progress=print,
               memory_limit: str = "2GB") -> dict:
    """Write ``out`` (``roofs.parquet``): the roof parts of every building in ``keep`` (all
    when None), sorted by building, the largest part first. A building on two tiles keeps the
    parts of the first. Returns a small manifest (rows, buildings, version, sha256).

    Memory stays bounded: each tile goes to disk straight away; the de-duplication and sorting at
    the end is DuckDB's, within ``memory_limit`` (it spills to disk beyond that)."""
    import duckdb
    keep = None if keep is None else np.unique(np.asarray(keep, dtype=np.int64))
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    schema = SCHEMA.append(pa.field("tile", pa.int32()))
    writer = pq.ParquetWriter(part, schema, compression="zstd")
    try:
        with tempfile.TemporaryDirectory() as t:
            for path, i, n in _tiles(source, version, Path(t), download):
                df = read_tile(path, keep)
                if len(df):
                    df = rounded(df)
                    df["tile"] = np.int32(i)
                    writer.write_table(pa.Table.from_pandas(df, schema=schema,
                                                            preserve_index=False))
                if (i + 1) % 250 == 0 or i + 1 == n:
                    progress(f"roofs: {i + 1:,} / {n:,} tiles")
    finally:
        writer.close()
    with tempfile.TemporaryDirectory() as spill:
        con = duckdb.connect()
        con.execute(f"SET memory_limit = '{memory_limit}'")
        con.execute(f"SET temp_directory = '{Path(spill).as_posix()}'")
        con.execute("SET preserve_insertion_order = false")
        rows = con.execute(f"""
            COPY (SELECT pand_id__int, azimut__deg, helling__deg, oppervlak__m2
                  FROM read_parquet('{part.as_posix()}')
                  QUALIFY tile = min(tile) OVER (PARTITION BY pand_id__int)
                  ORDER BY pand_id__int, oppervlak__m2 DESC)
            TO '{out.as_posix()}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 256000)
            """).fetchone()[0]
        buildings = con.execute(f"SELECT count(DISTINCT pand_id__int) FROM "
                                f"read_parquet('{out.as_posix()}')").fetchone()[0]
        con.close()
    part.unlink()
    h = hashlib.sha256()
    with open(out, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    progress(f"roofs: {rows:,} roof parts of {buildings:,} buildings")
    return {"file": out.name, "version": version, "rows": int(rows),
            "buildings": int(buildings), "sha256": h.hexdigest(),
            "buildings_kept": "with a dwelling" if keep is not None else "all"}


def buildings_of_buckets(bucket_dir: Path) -> np.ndarray:
    """The building ids of every dwelling in a built (or mirrored) month: ``bucket-NN.parquet``."""
    ids = [pq.read_table(p, columns=["pand_id__int"]).column(0).drop_null().to_numpy()
           for p in sorted(bucket_dir.glob("bucket-*.parquet"))]
    return np.unique(np.concatenate(ids)) if ids else np.array([], dtype=np.int64)


def roofs_for(roofs: Path, buildings: np.ndarray) -> pa.Table:
    """The rows of ``roofs.parquet`` for these buildings (one bucket's), in file order."""
    import pyarrow.compute as pc
    import pyarrow.dataset as ds
    want = pa.array(np.unique(np.asarray(buildings, dtype=np.int64)))
    return ds.dataset(roofs).to_table(filter=pc.is_in(ds.field("pand_id__int"), value_set=want))
