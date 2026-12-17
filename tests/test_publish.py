import builtins
import importlib
import json
import os
import sys

import pytest

from openhome_databuckets import publish
from openhome_databuckets.util import sha256_file


def test_the_mirror_needs_only_the_standard_library(monkeypatch):
    real = builtins.__import__

    def guard(name, *a, **k):
        if name.split(".")[0] in ("numpy", "pandas", "pyarrow", "h3", "shapely", "anonymate"):
            raise ImportError(f"not in a --no-deps install: {name}")
        return real(name, *a, **k)

    for m in [m for m in sys.modules if m.startswith("openhome_databuckets")]:
        monkeypatch.delitem(sys.modules, m)
    monkeypatch.setattr(builtins, "__import__", guard)
    importlib.import_module("openhome_databuckets.publish")
    importlib.import_module("openhome_databuckets.cli")


def _month(path, month, extra=None):
    path.mkdir(parents=True)
    (path / "bucket-00.parquet").write_bytes(b"PAR1 data PAR1")
    files = {"bucket-00.parquet": {"bytes": 14, "sha256": sha256_file(path / "bucket-00.parquet")}}
    m = {"month": month, "label_switch": False, "files": files,
         "columns": {"bucket": {"vbo_id__str": "BAG"}}}
    if extra:
        m.update(extra)
    (path / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    return path


def _can_symlink(tmp_path):
    try:
        os.symlink("x", tmp_path / "probe", target_is_directory=True)
        return True
    except OSError:
        return False


def test_a_month_is_installed_made_current_and_old_ones_pruned(tmp_path):
    if not _can_symlink(tmp_path):
        pytest.skip("no symlinks here (Windows without developer mode)")
    root = tmp_path / "root"
    for m in ("2026-10", "2026-11", "2026-12", "2027-01"):
        publish.install_month(_month(tmp_path / "src" / m, m), root, keep=3)
    assert os.readlink(root / "current") == "2027-01"
    assert sorted(p.name for p in root.iterdir() if not p.is_symlink()) == ["2026-11", "2026-12", "2027-01"]


def test_a_damaged_file_is_refused(tmp_path):
    src = _month(tmp_path / "m", "2027-01")
    (src / "bucket-00.parquet").write_bytes(b"PAR1 dat4 PAR1")
    with pytest.raises(ValueError, match="does not match"):
        publish.verify(src)


def test_label_columns_are_refused_when_the_switch_was_off(tmp_path):
    src = _month(tmp_path / "m", "2027-01",
                 {"columns": {"bucket": {"vbo_id__str": "BAG", "energielabel__cat": "EP"}}})
    with pytest.raises(ValueError, match="label"):
        publish.verify(src)
