import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from openhome_databuckets import columns, pad
from openhome_databuckets.gridoperator import GridOperators


def _file(path, n):
    t = pa.table({"vbo_id__str": [f"{i:016d}" for i in range(n)],
                  "H__W_K_1": np.linspace(100, 400, n)})
    pq.write_table(t, path, compression="zstd")
    return t


def test_files_of_a_layer_get_one_size_and_keep_their_data(tmp_path):
    tables = {tmp_path / f"bucket-{i:02d}.parquet": _file(tmp_path / f"bucket-{i:02d}.parquet", n)
              for i, n in enumerate((50, 400, 3000))}
    size = pad.pad_layer(list(tables))
    for p, t in tables.items():
        assert p.stat().st_size == size
        back = pq.read_table(p)
        assert back.select(t.column_names).equals(t)
        assert pad.PAD_KEY.encode() in pq.ParquetFile(p).metadata.metadata


def test_padding_to_a_smaller_size_is_refused(tmp_path):
    p = tmp_path / "x.parquet"
    _file(p, 100)
    with pytest.raises(ValueError):
        pad.pad_to(p, pad._rewrite(p, 0) - 1)


def test_label_columns_are_refused_outside_the_label_layer():
    with pytest.raises(columns.ColumnError, match="not on the list"):
        columns.check_layer("bucket", ["vbo_id__str", "energielabel__cat"])
    with pytest.raises(columns.ColumnError):
        columns.check_layer("inputs", ["vbo_id__str", "H_label__W_K_1"])
    columns.check_layer("label", ["vbo_id__str", "energielabel__cat"])


def test_no_label_column_is_listed_in_an_open_layer():
    for layer in ("bucket", "inputs", "buildings"):
        assert not set(columns.LAYERS[layer]) & columns.LABEL_ONLY


def _square(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def test_grid_operator_point_in_area():
    g = GridOperators({"features": [
        {"properties": {"netbeheerderLabel": "Noord", "lastUpdated": "2026-11-17"},
         "geometry": _square(5.0, 52.0, 6.0, 53.0)},
        {"properties": {"netbeheerderLabel": "Zuid", "lastUpdated": "2026-11-18"},
         "geometry": _square(5.0, 51.0, 6.0, 52.0)},
    ]})
    got = g.lookup(np.array([52.5, 51.5, 50.0, np.nan]), np.array([5.5, 5.5, 5.5, 5.5]))
    assert list(got) == ["Noord", "Zuid", None, None]
    assert g.version == "2026-11-18"
