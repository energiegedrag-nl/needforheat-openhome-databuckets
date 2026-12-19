"""The whole build on a small synthetic population (AnonyMate's own generator)."""
import json

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from anonymate import synthetic

from openhome_databuckets import build as B
from openhome_databuckets import publish
from openhome_databuckets.columns import LABEL_ONLY


def _population(tmp_path, n=800, labels=False):
    rng = np.random.default_rng(3)
    pop = synthetic.with_places(synthetic.population(n, seed=5))
    pop["pand_woningen__0"] = np.where(pop["woningtype__cat"] == "appartement", 12, 1)
    pop["pand_vbo__0"] = pop["pand_woningen__0"]
    pop["pand_id__str"] = [f"{i:016d}" for i in range(n)]
    pop["aaneengebouwd__bool"] = pop["woningtype__cat"] != "vrijstaand"
    for c, lo, hi in (("opp_grond__m2", 40, 120), ("opp_dak_plat__m2", 0, 30),
                      ("opp_dak_schuin__m2", 40, 140), ("opp_buitenmuur__m2", 60, 220),
                      ("opp_scheidingsmuur__m2", 0, 120)):
        pop[c] = rng.uniform(lo, hi, n).round(1)
    pop["daktype__cat"], pop["bouwlagen__0"], pop["hoogte__m"] = "slanted", 2.0, 8.5
    pop["straat__str"], pop["gemeente_code__str"] = "Dorpsstraat", "0344"
    pop["woningtype_bron__cat"] = "vorm"
    if not labels:
        pop = pop.drop(columns=["energielabel__cat"])
    else:
        pop["woningtype_bron__cat"] = np.where(pop["energielabel__cat"].notna(), "ep-online", "vorm")
    path = tmp_path / "population.parquet"
    pop.to_parquet(path, index=False)
    return path


def _grid(tmp_path):
    g = {"type": "FeatureCollection", "features": [{
        "properties": {"netbeheerderLabel": "Overal", "lastUpdated": "2026-11-17"},
        "geometry": {"type": "Polygon", "coordinates": [[[3, 50], [8, 50], [8, 54], [3, 54], [3, 50]]]},
    }]}
    p = tmp_path / "grid.geojson"
    p.write_text(json.dumps(g), encoding="utf-8")
    return p


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr("openhome_databuckets.partition.N_BUCKETS", 4)
    pop = _population(tmp_path)
    part = tmp_path / "partition-v1.csv"
    counts, regions, _ = B.count(pop)
    from openhome_databuckets import partition as P
    cells = P.cells_from_counts(counts, regions)
    P.write_partition(P.make_partition(cells, n=4), part, cells)
    return pop, part, _grid(tmp_path), tmp_path


def test_a_month_is_built_checked_and_has_no_label(setup):
    pop, part, grid, tmp = setup
    m = B.build(pop, tmp / "out" / "2026-12", partition_path=part, grid_path=grid,
                month="2026-12", batch_rows=300, with_label=False, progress=lambda _: None)
    out = tmp / "out" / "2026-12"
    publish.verify(out)
    assert m["dwellings"] == 800 and m["label_switch"] is False
    buckets = sorted(out.glob("bucket-*.parquet"))
    assert len(buckets) == 4
    assert len({p.stat().st_size for p in buckets}) == 1          # padded to one size
    df = pd.concat([pq.read_table(p).to_pandas() for p in buckets])
    assert len(df) == 800 and df["vbo_id__int"].is_unique
    # small: numeric ids, float32 coordinates and results
    schema = pq.read_schema(buckets[0])
    assert str(schema.field("vbo_id__int").type) == "int64"
    assert str(schema.field("lat__degN").type) == "float" and str(schema.field("H__W_K_1").type) == "float"
    h = df["H__W_K_1"].dropna().to_numpy(dtype=float)
    assert np.allclose(h, B._significant(h, 4), rtol=1e-6)
    assert not set(df.columns) & LABEL_ONLY
    assert df["netbeheerder_elektriciteit__cat"].eq("Overal").all()

    single = df[df["pand_woningen__0"] == 1]
    assert single["H__W_K_1"].notna().mean() > 0.9 and single["qv10__dm3_s_1_m_2"].notna().all()
    assert df.loc[df["pand_woningen__0"] > 1, "H__W_K_1"].isna().all()
    # every postcode is in exactly one bucket, as pc6-bucket.csv says
    pc6 = pd.read_csv(out / "pc6-bucket.csv", dtype=str)
    for p in buckets:
        b = int(p.stem.split("-")[1])
        codes = set(pq.read_table(p, columns=["postcode6__str"]).column(0).to_pylist())
        assert codes <= set(pc6.loc[pc6["bucket"] == str(b), "postcode6"])
    # the shadow: inputs per dwelling and buildings once
    inputs = pd.concat([pq.read_table(p).to_pandas() for p in out.glob("inputs-*.parquet")])
    assert {"referentiewoning__str", "A_gevel__m2", "U_raam__W_m_2_K_1"} <= set(inputs.columns)
    assert not list(out.glob("label-*.parquet"))


def test_the_signature_is_anonymates(setup):
    """The numbers in the bucket are AnonyMate's 'passend' without label, nothing else."""
    from anonymate import signature
    pop, part, grid, tmp = setup
    B.build(pop, tmp / "o" / "2026-12", partition_path=part, grid_path=grid, batch_rows=1000,
            with_label=False, progress=lambda _: None)
    df = pd.concat([pq.read_table(p).to_pandas() for p in (tmp / "o" / "2026-12").glob("bucket-*")])
    ids = df["vbo_id__int"].map(lambda i: f"{int(i):016d}")
    src = pd.read_parquet(pop).set_index("vbo_id__str").loc[ids].reset_index()
    src["woningtype__cat"] = np.where(src["pand_vbo__0"] > 1, "appartement", None)
    want = signature.compute(src, "passend", detail=True)
    # equal to 4 significant digits (the bucket's precision)
    for c in ("H__W_K_1", "Asol__m2", "C__Wh_K_1", "qv10__dm3_s_1_m_2"):
        assert np.allclose(df[c].to_numpy(dtype=float), want[c].to_numpy(dtype=float),
                           rtol=6e-4, equal_nan=True), c


def test_the_label_switch_on_without_label_data_stops(setup):
    pop, part, grid, tmp = setup
    with pytest.raises(ValueError, match="no label data"):
        B.build(pop, tmp / "x" / "m", partition_path=part, grid_path=grid, with_label=True,
                progress=lambda _: None)


def test_the_label_switch_on_writes_a_separate_label_layer(setup, tmp_path):
    _, part, grid, tmp = setup
    (tmp_path / "l").mkdir()
    pop = _population(tmp_path / "l", labels=True)
    B.build(pop, tmp / "lab" / "m", partition_path=part, grid_path=grid, with_label=True,
            batch_rows=1000, progress=lambda _: None)
    out = tmp / "lab" / "m"
    m = publish.verify(out)
    assert m["label_switch"] is True
    assert len(list(out.glob("label-*.parquet"))) == 4
    for p in out.glob("bucket-*.parquet"):
        assert not set(pq.read_schema(p).names) & LABEL_ONLY


def test_verify_refuses_label_files_when_the_switch_was_off(setup):
    pop, part, grid, tmp = setup
    out = tmp / "v" / "m"
    B.build(pop, out, partition_path=part, grid_path=grid, with_label=False, batch_rows=1000,
            progress=lambda _: None)
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    m["files"]["label-00.parquet"] = m["files"]["bucket-00.parquet"]
    (out / "label-00.parquet").write_bytes((out / "bucket-00.parquet").read_bytes())
    (out / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(ValueError, match="label"):
        publish.verify(out)


def test_every_postcode_finds_its_bucket_through_the_app_index(setup):
    pop, part, grid, tmp = setup
    out = tmp / "out" / "2026-12"
    m = B.build(pop, out, partition_path=part, grid_path=grid, month="2026-12", batch_rows=300,
                with_label=False, progress=lambda _: None)
    assert m["app_index"] in m["files"]
    index = json.loads((out / m["app_index"]).read_text(encoding="utf-8"))
    from openhome_databuckets.partition import bucket_from_index
    for p in sorted(out.glob("bucket-*.parquet")):
        nn = int(p.stem.split("-")[1])
        for pc in pq.read_table(p, columns=["postcode6__str"]).column(0).to_pylist():
            if pc:
                assert bucket_from_index(index, pc) == nn, pc
    assert len(index["cells"]) == sum(1 for _ in open(part, encoding="utf-8")) - 1


def test_the_next_month_keeps_the_buckets_of_the_month_before(setup):
    """Postcodes over two cells, whose majority shifts between the months."""
    import h3
    from openhome_databuckets.partition import RESOLUTION, read_partition, read_pc6
    pop, part, grid, tmp = setup
    assign, _ = read_partition(part)
    df = pd.read_parquet(pop)
    cell_col = f"h3_r{RESOLUTION}__str"
    cells = [h3.latlng_to_cell(a, o, RESOLUTION) for a, o in zip(df["lat__degN"], df["lon__degE"])]
    first = pd.Series(cells).value_counts().index
    a = first[0]
    b = next(c for c in first if assign[c] != assign[a])

    def month(name, n_in_a, previous):
        d = df.copy()
        rows = d.index[:10]
        d.loc[rows, "postcode6__str"] = "1234ZZ"
        for i, r in enumerate(rows):
            c = a if i < n_in_a else b
            d.loc[r, ["lat__degN", "lon__degE"]] = h3.cell_to_latlng(c)
            if cell_col in d:
                d.loc[r, cell_col] = c
        path = tmp / f"{name}.parquet"
        d.to_parquet(path, index=False)
        out = tmp / "months" / name
        m = B.build(path, out, partition_path=part, grid_path=grid, month=name, batch_rows=300,
                    with_label=False, previous_pc6=previous, progress=lambda _: None)
        publish.verify(out)
        return m, out / "pc6-bucket.csv"

    m1, f1 = month("2026-12", 7, None)
    m2, f2 = month("2027-01", 3, f1)
    _, alone = month("2027-02", 3, None)
    assert read_pc6(f1)["1234ZZ"] == assign[a]
    assert read_pc6(f2) == read_pc6(f1)
    assert read_pc6(alone)["1234ZZ"] == assign[b]           # without the month before it moves
    assert m1["postcodes"]["previous_sha256"] is None
    assert m2["postcodes"] == {"previous_sha256": m1["files"]["pc6-bucket.csv"]["sha256"],
                               "kept_against_majority": 1, "moved": 0}
    # every layer follows: the ten dwellings are in the files of that bucket
    nn = f"{assign[a]:02d}"
    ids = set(df["vbo_id__str"][:10].astype("int64"))
    for layer in ("bucket", "inputs"):
        t = pq.read_table(f2.parent / f"{layer}-{nn}.parquet").to_pandas()
        assert ids <= set(t["vbo_id__int"].astype("int64")), layer
