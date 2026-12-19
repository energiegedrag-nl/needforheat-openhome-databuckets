"""The monthly build: from an AnonyMate population to the bucket files.

1. :func:`fetch_package` downloads AnonyMate's published data package (no EP-Online in it) and
   checks it against its manifest; :func:`install_package` turns it into a population with
   AnonyMate itself, so every input is what AnonyMate uses.
2. :func:`build` reads the population in batches, computes the signature with AnonyMate
   (``signature.compute(..., "passend", detail=True)``, the same code the app's fixtures come
   from), adds the grid operator, the formulas, and the bucket of every dwelling, and writes the
   layers per bucket (see :mod:`openhome_databuckets.columns`).
3. The files of each layer are padded to one size, and ``manifest.json`` names every file with
   its size and sha256, the sources and their dates, the partition and the label switch.

Memory stays bounded: one batch at a time, and per bucket the parts are joined at the end.
"""
from __future__ import annotations

import json
import shutil
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from . import columns as cols
from . import formulas, pad
from .config import LABEL_SWITCH_ENV, label_switch
from .util import sha256_file
from .gridoperator import GridOperators
from .partition import RESOLUTION, Lookup, cells_from_counts, make_partition, read_partition
from .partition import read_pc6
from .partition import report as partition_report
from .partition import write_partition, LANDSDEEL

ANONYMATE_RELEASE = "https://github.com/anonymate-nl/anonymate/releases/download/datapakket/"
PACKAGE = "anonymate-datapakket.zip"
SIGNATURE_METHOD = "passend"
FORMAT_VERSION = 1

ATTRIBUTION = """\
# Sources and attribution

These files are an edited extract (bewerkte uitsnede) of open data:

- **BAG** (Basisregistratie Adressen en Gebouwen), Kadaster, CC0.
- **3DBAG** by TU Delft and 3DGI, CC BY 4.0 (https://3dbag.nl). Edited extract: figures per
  building, derived values and façade areas; no geometry.
- **Netbeheergebieden elektriciteit**, Stichting Mijn Aansluiting, Public Domain Mark 1.0.
- The heat signature and the derived dwelling type are computed with **AnonyMate** (EUPL-1.2,
  https://github.com/anonymate-nl/anonymate) from the sources above.

No data from EP-Online (energy labels) is in these files unless `manifest.json` says
`"label_switch": true`.
"""


# --- 1. the population ------------------------------------------------------------------------

def fetch_package(work: Path, base_url: str = ANONYMATE_RELEASE, progress=print) -> Path:
    """Download AnonyMate's data package and its manifest into ``work``; checked."""
    from anonymate import datapakket
    from anonymate.store import download
    work.mkdir(parents=True, exist_ok=True)
    manifest = work / "anonymate-manifest.json"
    with urllib.request.urlopen(base_url + "manifest.json", timeout=120) as r:  # noqa: S310
        manifest.write_bytes(r.read())
    zip_path = work / PACKAGE
    if zip_path.exists():
        try:
            datapakket.verify(zip_path, manifest)
            return zip_path
        except ValueError:
            zip_path.unlink()
    download(base_url + PACKAGE, zip_path, progress=progress)
    datapakket.verify(zip_path, manifest)
    return zip_path


def install_package(zip_path: Path, store_dir: Path, progress=print) -> Path:
    """The population of the package, made by AnonyMate in its own store (``store_dir``)."""
    from anonymate import datapakket
    from anonymate.store import Store
    store = Store.open(store_dir)
    store.raw.mkdir(parents=True, exist_ok=True)
    return datapakket.install(zip_path, store, progress=progress)


def anonymate_version() -> str:
    try:
        from importlib.metadata import version
        return version("anonymate")
    except Exception:  # noqa: BLE001
        return "unknown"


# --- 2. the partition -------------------------------------------------------------------------

def _batches(population: Path, columns: list[str] | None = None, batch_rows: int = 250_000):
    f = pq.ParquetFile(population)
    try:
        have = set(f.schema_arrow.names)
        use = [c for c in columns if c in have] if columns else None
        for b in f.iter_batches(batch_size=batch_rows, columns=use):
            yield b.to_pandas()
    finally:
        f.close()


def _cells(df: pd.DataFrame) -> pd.Series:
    col = f"h3_r{RESOLUTION}__str"
    if col in df:
        return df[col].astype("string")
    import h3
    return pd.Series([h3.latlng_to_cell(a, b, RESOLUTION) if np.isfinite(a) and np.isfinite(b)
                      else None for a, b in zip(df["lat__degN"], df["lon__degE"])],
                     index=df.index, dtype="string")


def count(population: Path, batch_rows: int = 250_000):
    """Dwellings and landsdelen per cell, and cells per postcode, in one pass."""
    counts: Counter = Counter()
    regions: dict[str, Counter] = defaultdict(Counter)
    pc6_cells: dict[str, Counter] = defaultdict(Counter)
    need = ["postcode6__str", "provincie__cat", "lat__degN", "lon__degE", f"h3_r{RESOLUTION}__str"]
    for df in _batches(population, need, batch_rows):
        cell = _cells(df)
        ok = cell.notna()
        for c, n in cell[ok].value_counts().items():
            counts[c] += int(n)
        region = df.get("provincie__cat", pd.Series(index=df.index, dtype="string")).map(LANDSDEEL)
        for (c, r), n in pd.DataFrame({"c": cell, "r": region})[ok & region.notna()] \
                .value_counts().items():
            regions[c][r] += int(n)
        pc = df["postcode6__str"].astype("string")
        for (p, c), n in pd.DataFrame({"p": pc, "c": cell})[ok & pc.notna()] \
                .value_counts().items():
            pc6_cells[p][c] += int(n)
    return counts, regions, pc6_cells


def create_partition(population: Path, path: Path, progress=print) -> dict:
    """Make the partition table from a population (once; it is then kept under version)."""
    counts, regions, _ = count(population)
    cells = cells_from_counts(counts, regions)
    assign = make_partition(cells)
    write_partition(assign, path, cells)
    rep = partition_report(assign, cells)
    progress(f"partition: {rep}")
    return rep


# --- 3. the build -----------------------------------------------------------------------------

def needed_columns() -> list[str]:
    """The population columns the build reads: the layers' own, and the signature's inputs."""
    from anonymate.signature import INPUT
    want = set(INPUT) | {f"h3_r{RESOLUTION}__str", "provincie__cat", "woningtype_bron__cat",
                         "pand_vbo__0", "vbo_id__str", "pand_id__str"}
    for layer in (cols.BUCKET, cols.INPUTS, cols.BUILDINGS):
        want |= set(layer)
    for f in formulas.FORMULAS:
        want |= set(f.inputs)
    return sorted(want)


def _signature(df: pd.DataFrame, with_label: bool) -> pd.DataFrame:
    from anonymate import signature
    inputs = df.copy()
    if not with_label:
        # nothing from the label: the dwelling type from the shape only (flats from the BAG),
        # as in AnonyMate's own data package
        vbo = pd.to_numeric(inputs.get("pand_vbo__0", inputs.get("pand_woningen__0")),
                            errors="coerce")
        inputs["woningtype__cat"] = np.where(vbo > 1, "appartement", None)
        for c in ("energielabel__cat", "energie_index__0", "compactheid__m2_m_2",
                  "label_oppervlakte__m2", "warmtebehoefte__kWh_m_2_a_1", "nta8800__bool"):
            inputs[c] = None
    return signature.compute(inputs, SIGNATURE_METHOD, detail=True)


def _layer_frames(df: pd.DataFrame, sig: pd.DataFrame, grid: GridOperators,
                  sig_label: pd.DataFrame | None) -> dict[str, pd.DataFrame]:
    df = df.copy()
    for c in ("vbo_id", "pand_id"):
        if f"{c}__str" in df:
            df[f"{c}__int"] = pd.to_numeric(df[f"{c}__str"], errors="raise").astype("Int64")
    df["netbeheerder_elektriciteit__cat"] = grid.lookup(df["lat__degN"], df["lon__degE"])
    res = sig.set_index(df.index)
    for c in ("H__W_K_1", "C__Wh_K_1", "Asol__m2", "Ainf__cm2", "qv10__dm3_s_1_m_2"):
        df[c] = res[c].astype("float64")
    for f in formulas.FORMULAS:
        df[f.name] = f.compute(df)
    bucket_cols = [c for c in list(cols.BUCKET) + list(formulas.columns()) if c in df]
    detail = res[[c for c in cols.SIGNATURE_DETAIL if c in res]]
    inputs = pd.concat([df[[c for c in cols.INPUTS if c in df]], detail], axis=1)
    inputs = inputs.loc[:, ~inputs.columns.duplicated()]
    buildings = df[[c for c in cols.BUILDINGS if c in df]]
    out = {"bucket": _compact(df[bucket_cols]), "inputs": inputs, "buildings": buildings}
    if sig_label is not None:
        lab = sig_label.set_index(df.index)
        label = pd.DataFrame({"vbo_id__int": df["vbo_id__int"]})
        for c in ("energielabel__cat", "energie_index__0", "compactheid__m2_m_2",
                  "label_oppervlakte__m2", "warmtebehoefte__kWh_m_2_a_1", "nta8800__bool"):
            if c in df:
                label[c] = df[c]
        if "woningtype_bron__cat" in df:
            label["woningtype_label__cat"] = df["woningtype__cat"].where(
                df["woningtype_bron__cat"] == "ep-online")
        for src, dst in (("H__W_K_1", "H_label__W_K_1"), ("C__Wh_K_1", "C_label__Wh_K_1"),
                         ("Asol__m2", "Asol_label__m2"), ("Ainf__cm2", "Ainf_label__cm2"),
                         ("qv10__dm3_s_1_m_2", "qv10_label__dm3_s_1_m_2")):
            label[dst] = lab[src].astype("float64")
        out["label"] = label
    for layer, frame in out.items():
        allowed = list(cols.LAYERS[layer]) + (list(formulas.columns()) if layer == "bucket" else [])
        unknown = [c for c in frame.columns if c not in allowed]
        if unknown:
            raise cols.ColumnError(f"{layer}: columns not on the list: {unknown}")
        cols.check_layer(layer, [c for c in frame.columns if c not in formulas.columns()])
    return out


INDEX_FILE = "postcode-bucket.json"   # postcode -> bucket, fetched by apps (Lookup.postcode_index)

RESULTS = ("H__W_K_1", "C__Wh_K_1", "Asol__m2", "Ainf__cm2", "qv10__dm3_s_1_m_2")


def _significant(x: np.ndarray, digits: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        mag = np.where(np.isfinite(x) & (x != 0), np.floor(np.log10(np.abs(x))), 0)
    factor = 10.0 ** (digits - 1 - mag)
    return np.round(x * factor) / factor


def _compact(df: pd.DataFrame) -> pd.DataFrame:
    """The app bucket, small (see columns.py): coordinates to 5 decimals, results to 4
    significant digits, other measures to 1 decimal, all float32; whole numbers as small
    integers. The shadow layers keep full precision."""
    df = df.copy()
    for c in df.columns:
        if c in ("lat__degN", "lon__degE"):
            df[c] = df[c].astype(float).round(5).astype("float32")
        elif c in RESULTS or c in formulas.columns():
            df[c] = _significant(df[c].to_numpy(dtype=float), 4).astype("float32")
        elif c in ("bouwjaar__yr",):
            df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int16")
        elif c in ("pand_woningen__0", "pand_vbo__0"):
            df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int32")
        elif pd.api.types.is_float_dtype(df[c]):
            df[c] = df[c].round(1).astype("float32")
    return df


def _finish(parts: list[Path], dest: Path, layer: str) -> int:
    """Join the parts of one bucket, sorted by address (buildings: by building, once), in Arrow
    only: about half the memory of the same table in pandas."""
    import pyarrow.compute as pc
    table = pa.concat_tables([pq.read_table(p) for p in parts], promote_options="default")
    table = table.replace_schema_metadata(None)
    if layer == "buildings":
        table = table.sort_by([("pand_id__int", "ascending")])
        ids = table.column("pand_id__int")
        if len(ids) > 1:
            keep = pc.not_equal(ids.slice(1), ids.slice(0, len(ids) - 1))
            keep = pa.concat_arrays([pa.array([True])] + keep.fill_null(True).chunks)
            table = table.filter(keep)
    else:
        keys = []
        if "postcode6__str" in table.column_names:
            keys.append(("postcode6__str", "ascending"))
        if "huisnummer__str" in table.column_names:
            # house numbers as text sort 10 before 9: pad them
            table = table.append_column("_nr", pc.utf8_lpad(table.column("huisnummer__str"), 6, "0"))
            keys.append(("_nr", "ascending"))
        for c in ("huisletter__str", "toevoeging__str", "vbo_id__int"):
            if c in table.column_names:
                keys.append((c, "ascending"))
        table = table.sort_by(keys)
        if "_nr" in table.column_names:
            table = table.drop_columns(["_nr"])
    pq.write_table(table, dest, compression="zstd", row_group_size=64_000)
    return table.num_rows


def build(population: Path, out_dir: Path, *, partition_path: Path, grid_path: Path,
          previous_pc6: Path | None = None,
          sources: dict | None = None, month: str | None = None, batch_rows: int = 100_000,
          with_label: bool | None = None, roofs_path: Path | None = None,
          progress=print) -> dict:
    """Write the bucket files of one month into ``out_dir`` (``out_dir`` must not exist).

    With ``roofs_path`` (``roofs.parquet`` of :mod:`.roofs`, release ``roofs-<version>``) also
    ``roofs-NN.parquet``: the roof parts of the buildings of each bucket's dwellings.
    """
    with_label = label_switch() if with_label is None else with_label
    if out_dir.exists():
        raise FileExistsError(f"{out_dir} exists already")
    work = out_dir.with_name(out_dir.name + ".work")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    assign, created = read_partition(partition_path)
    lookup = Lookup(assign, created)
    _, _, pc6_cells = count(population, batch_rows)
    if previous_pc6 is None:
        progress("warning: no pc6-bucket.csv of the month before; a postcode in two cells can get "
                 "another bucket than it had")
    lookup.fit_pc6(pc6_cells, read_pc6(previous_pc6) if previous_pc6 else None)
    progress(f"postcodes: {len(lookup.pc6):,}; kept in the bucket they had though another cell "
             f"has more of their dwellings: {len(lookup.kept)}; moved: {len(lookup.moved)}")
    grid = GridOperators.from_file(grid_path)

    schema_names = set(pq.read_schema(population).names)
    has_label_data = "energielabel__cat" in schema_names
    # without the façades per orientation the signature ignores orientation and differs from the
    # app's (AnonyMate data packages before 12-2026 do not carry them)
    has_facades = "gevel_z__m2" in schema_names
    if not has_facades:
        progress("warning: the population has no façades per orientation; the signature "
                 "ignores orientation (see the manifest)")
    if with_label and not has_label_data:
        raise ValueError(f"{LABEL_SWITCH_ENV} is on, but the population has no label data "
                         "(ingest EP-Online into the AnonyMate store first)")

    parts: dict[tuple[str, int], list[Path]] = defaultdict(list)
    rows = 0
    for i, df in enumerate(_batches(population, needed_columns(), batch_rows)):
        cell = _cells(df)
        pc = df["postcode6__str"].astype("string")
        bucket = pc.map(lookup.pc6).astype("Int64")
        missing = bucket.isna()
        if missing.any():
            bucket[missing] = [lookup.cell_bucket(c) if isinstance(c, str) else lookup.smallest
                               for c in cell[missing]]
        sig = _signature(df, with_label=False)
        sig_label = _signature(df, with_label=True) if with_label else None
        frames = _layer_frames(df, sig, grid, sig_label)
        for layer, frame in frames.items():
            for b, part in frame.groupby(bucket.to_numpy(), sort=True):
                p = work / layer / f"{int(b):02d}" / f"part-{i:04d}.parquet"
                p.parent.mkdir(parents=True, exist_ok=True)
                pq.write_table(pa.Table.from_pandas(part, preserve_index=False), p)
                parts[(layer, int(b))].append(p)
        rows += len(df)
        progress(f"buckets: {rows:,} dwellings")

    out_dir.mkdir(parents=True)
    files: dict[str, dict] = {}
    by_layer: dict[str, list[Path]] = defaultdict(list)
    for (layer, b), ps in sorted(parts.items()):
        dest = out_dir / f"{layer}-{b:02d}.parquet"
        n = _finish(ps, dest, layer)
        by_layer[layer].append(dest)
        files[dest.name] = {"rows": n}
    shutil.rmtree(work)
    roofs_info = None
    if roofs_path is not None:
        from . import roofs as rf
        roofs_info = json.loads(Path(str(roofs_path) + ".json").read_text(encoding="utf-8")) \
            if Path(str(roofs_path) + ".json").exists() else {}
        for dest in list(by_layer["bucket"]):
            b = int(dest.stem.split("-")[1])
            ids = pq.read_table(dest, columns=["pand_id__int"]).column(0).drop_null().to_numpy()
            table = rf.roofs_for(roofs_path, ids).replace_schema_metadata(None)
            cols.check_layer("roofs", table.column_names)
            rdest = out_dir / f"roofs-{b:02d}.parquet"
            pq.write_table(table, rdest, compression="zstd", row_group_size=64_000)
            by_layer["roofs"].append(rdest)
            files[rdest.name] = {"rows": table.num_rows}
        progress(f"roofs: {sum(files[p.name]['rows'] for p in by_layer['roofs']):,} roof parts")

    sizes = {layer: pad.pad_layer(paths) for layer, paths in by_layer.items()}
    for layer, paths in by_layer.items():
        for p in paths:
            files[p.name].update(bytes=p.stat().st_size, sha256=sha256_file(p))

    (out_dir / "ATTRIBUTION.md").write_text(ATTRIBUTION, encoding="utf-8")
    shutil.copyfile(partition_path, out_dir / partition_path.name)
    pc6_path = out_dir / "pc6-bucket.csv"
    with open(pc6_path, "w", encoding="utf-8", newline="") as f:
        f.write("postcode6,bucket\n")
        for p6 in sorted(lookup.pc6):
            f.write(f"{p6},{lookup.pc6[p6]}\n")
    index_path = out_dir / INDEX_FILE
    index_path.write_text(json.dumps(lookup.postcode_index(), separators=(",", ":")), encoding="utf-8")
    for extra in (out_dir / partition_path.name, pc6_path, index_path, out_dir / "ATTRIBUTION.md"):
        files[extra.name] = {"bytes": extra.stat().st_size, "sha256": sha256_file(extra)}

    layer_columns = {layer: {c: (cols.LAYERS[layer].get(c) or formulas.columns().get(c))
                             for c in pq.read_schema(paths[0]).names}
                     for layer, paths in by_layer.items()}
    manifest = {
        "format": FORMAT_VERSION,
        "month": month or datetime.now(timezone.utc).strftime("%Y-%m"),
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dwellings": rows,
        "buckets": lookup.n,
        "partition": {"file": partition_path.name, "h3_resolution": RESOLUTION,
                      "new_cells": sorted(lookup.new_cells),
                      "note": ("cells not in the partition went to the smallest bucket; "
                               "a new partition version is due") if lookup.new_cells else None},
        # the month before that the postcodes follow: the sha256 of its pc6-bucket.csv
        "postcodes": {"previous_sha256": sha256_file(previous_pc6) if previous_pc6 else None,
                      "kept_against_majority": len(lookup.kept), "moved": len(lookup.moved)},
        "label_switch": bool(with_label),
        "signature": {"method": SIGNATURE_METHOD, "with_label": False,
                      "computed_with": f"anonymate {anonymate_version()}",
                      "facades_per_orientation": has_facades,
                      "urban_heat_island": "not applied (see docs/urban-heat-island.md)"},
        "formulas": [{"name": f.name, "version": f.version} for f in formulas.FORMULAS],
        "sources": {**(sources or {}), "netbeheergebieden_elektriciteit": grid.version,
                    **({"3dbag_roofs": roofs_info.get("version", "unknown")}
                       if roofs_info is not None else {})},
        "app_layers": list(cols.APP_LAYERS),
        "app_index": INDEX_FILE,
        "layer_size_bytes": sizes,
        "columns": layer_columns,
        "files": dict(sorted(files.items())),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False),
                                           encoding="utf-8")
    return manifest
