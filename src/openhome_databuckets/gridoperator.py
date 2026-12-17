"""The electricity grid operator per dwelling: point in area.

Source: the open WFS of Stichting Mijn Aansluiting, layer ``netbeheergebieden_elektriciteit``
(Public Domain Mark 1.0): one (multi)polygon per grid operator, about 4 MB as GeoJSON. Not
authoritative per connection (that is the EDSN connection register, which is a lookup service
and is not walked in bulk); near a boundary the area can be wrong.
"""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import shape

WFS_URL = ("https://public.geodata.mijnaansluiting.nl/geoserver/mijnaansluiting_open/ows"
           "?service=WFS&version=2.0.0&request=GetFeature"
           "&typeNames=mijnaansluiting_open:netbeheergebieden_elektriciteit"
           "&outputFormat=application/json&srsName=EPSG:4326")


def download(dest: Path, url: str = WFS_URL) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=300) as r:  # noqa: S310 (fixed public URL)
        body = r.read()
    data = json.loads(body)
    if not data.get("features"):
        raise ValueError("grid operator areas: no features in the answer")
    dest.write_bytes(body)
    return dest


class GridOperators:
    def __init__(self, geojson: dict):
        self.names: list[str] = []
        self.areas = []
        for f in geojson["features"]:
            p = f["properties"]
            self.names.append(p.get("netbeheerderLabel") or p.get("netbeheerderName"))
            geom = shape(f["geometry"])
            shapely.prepare(geom)
            self.areas.append(geom)
        self.version = max((f["properties"].get("lastUpdated") or "")
                           for f in geojson["features"])

    @classmethod
    def from_file(cls, path: Path) -> "GridOperators":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def lookup(self, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
        """Name per point; None outside every area (or without a coordinate). Where areas
        overlap, the first in the source wins."""
        lat = np.asarray(lat, dtype=float)
        lon = np.asarray(lon, dtype=float)
        out = np.full(len(lat), None, dtype=object)
        todo = np.isfinite(lat) & np.isfinite(lon)
        for name, area in zip(self.names, self.areas):
            if not todo.any():
                break
            idx = np.flatnonzero(todo)
            inside = shapely.contains_xy(area, lon[idx], lat[idx])
            out[idx[inside]] = name
            todo[idx[inside]] = False
        return out
