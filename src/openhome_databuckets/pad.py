"""Equal file sizes: HTTPS hides what is fetched, not how much. If the buckets differ in size,
anyone on the network path (a Wi-Fi or a provider) can tell which bucket was fetched from the
length of the answer. Every file of a layer is therefore padded to the size of the largest.

Padding goes into the Parquet footer as a key-value entry (``openhome.padding``), so the file
stays a normal Parquet file and its data is unchanged. The files are already compressed (zstd);
the server must not compress them again (that would make the sizes differ again).
"""
from __future__ import annotations

from pathlib import Path

import pyarrow.parquet as pq

PAD_KEY = "openhome.padding"


def _rewrite(path: Path, pad: int) -> int:
    """Write ``path`` again with ``pad`` bytes of padding in the footer. Arrow's own copy of the
    schema (``ARROW:schema``, base64, which would hold the padding a second time) is left out,
    so one byte of padding is one byte of file; the columns read back the same."""
    table = pq.read_table(path)
    table = table.replace_schema_metadata(None)
    tmp = path.with_suffix(path.suffix + ".pad")
    with pq.ParquetWriter(tmp, table.schema, compression="zstd", store_schema=False) as w:
        w.write_table(table, row_group_size=64_000)
        w.add_key_value_metadata({PAD_KEY: " " * pad})
    tmp.replace(path)
    return path.stat().st_size


def pad_to(path: Path, target: int, attempts: int = 8) -> int:
    """Pad ``path`` to exactly ``target`` bytes."""
    size = _rewrite(path, 0)
    if size > target:
        raise ValueError(f"{path.name}: {size} bytes, larger than the target {target}")
    pad = 0
    for _ in range(attempts):
        if size == target:
            return size
        # one byte per byte, except where the length prefix of the padding grows a byte
        pad = max(0, pad + (target - size))
        size = _rewrite(path, pad)
    if size != target:
        raise RuntimeError(f"{path.name}: could not pad to {target} bytes (now {size})")
    return size


def pad_layer(paths: list[Path], margin: int = 4096) -> int:
    """Pad every file to the size of the largest plus ``margin`` (the largest gets padding too,
    so no file is recognisable by having none). Returns the common size."""
    target = max(_rewrite(p, 0) for p in paths) + margin
    for p in paths:
        pad_to(p, target)
    return target
