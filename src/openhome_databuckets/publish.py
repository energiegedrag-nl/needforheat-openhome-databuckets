"""Checking a month, and the server side: serving and mirroring.

Layout on the server (what nginx serves under e.g. ``/buckets/``)::

    <root>/2027-01/manifest.json, bucket-00.parquet, ...
    <root>/2027-02/...
    <root>/current -> 2027-02          (a symlink, switched atomically)

An app reads ``current/manifest.json`` and then ``current/bucket-NN.parquet``. This module needs
only the standard library: a mirror can install the package with ``pip install --no-deps``. A new month only
becomes ``current`` once every file is there and matches the manifest; the previous months stay
as a fallback (``keep``).
"""
from __future__ import annotations

import json
import os
import shutil
import urllib.request
from pathlib import Path

from .util import sha256_file
from .columns import LABEL_ONLY

RELEASE_PREFIX = "buckets-"


def verify(month_dir: Path) -> dict:
    """Every file of the manifest present with its size and sha256; no label data unless the
    manifest says the label switch was on. Raises ValueError."""
    manifest = json.loads((month_dir / "manifest.json").read_text(encoding="utf-8"))
    for name, info in manifest["files"].items():
        p = month_dir / name
        if not p.exists():
            raise ValueError(f"{name}: missing")
        if p.stat().st_size != info["bytes"] or sha256_file(p) != info["sha256"]:
            raise ValueError(f"{name}: does not match the manifest")
    if not manifest.get("label_switch"):
        if any(n.startswith("label-") for n in manifest["files"]):
            raise ValueError("label files in a month built with the label switch off")
        for layer, columns in manifest["columns"].items():
            if set(columns) & LABEL_ONLY:
                raise ValueError(f"{layer}: label columns with the label switch off")
    return manifest


def switch_current(root: Path, month: str) -> None:
    """Point ``root/current`` at ``month``, atomically (a new link renamed over the old)."""
    tmp = root / ".current.new"
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    os.symlink(month, tmp, target_is_directory=True)
    os.replace(tmp, root / "current")


def prune(root: Path, keep: int) -> list[str]:
    months = sorted(p.name for p in root.iterdir()
                    if p.is_dir() and not p.is_symlink() and len(p.name) == 7 and p.name[4] == "-")
    current = os.readlink(root / "current") if (root / "current").is_symlink() else None
    gone = []
    for m in months[:-keep] if keep > 0 else []:
        if m != current:
            shutil.rmtree(root / m)
            gone.append(m)
    return gone


def install_month(src: Path, root: Path, keep: int = 3) -> str:
    """Copy a built and checked month into ``root`` and make it current."""
    manifest = verify(src)
    month = manifest["month"]
    dest = root / month
    root.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    verify(dest)
    switch_current(root, month)
    prune(root, keep)
    return month


def _get(url: str, dest: Path | None = None) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": "openhome-databuckets-mirror"})
    with urllib.request.urlopen(req, timeout=300) as r:  # noqa: S310 (configured URL)
        if dest is None:
            return r.read()
        with open(dest, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 22)
    return None


def mirror(repo: str, root: Path, *, month: str | None = None, keep: int = 3,
           progress=print) -> str:
    """Fetch the newest published month (or ``month``) from the GitHub releases of ``repo``,
    check it and make it current. Does nothing when that month is current already."""
    api = f"https://api.github.com/repos/{repo}/releases"
    releases = json.loads(_get(api + "?per_page=30"))
    tags = sorted((r["tag_name"] for r in releases
                   if r["tag_name"].startswith(RELEASE_PREFIX) and not r.get("draft")),
                  reverse=True)
    if month:
        tags = [t for t in tags if t == RELEASE_PREFIX + month]
    if not tags:
        raise RuntimeError(f"no release {RELEASE_PREFIX}{month or '*'} in {repo}")
    tag = tags[0]
    month = tag[len(RELEASE_PREFIX):]
    current = root / "current"
    if current.is_symlink() and os.readlink(current) == month:
        progress(f"{month} is current already")
        return month
    release = next(r for r in releases if r["tag_name"] == tag)
    work = root / f".{month}.download"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    for asset in release["assets"]:
        progress(f"{asset['name']} ({asset['size'] / 1e6:.1f} MB)")
        _get(asset["browser_download_url"], work / asset["name"])
    try:
        install_month(work, root, keep)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    progress(f"{month} is current")
    return month
