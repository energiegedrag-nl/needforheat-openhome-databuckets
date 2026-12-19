"""Command line: ``openhome-databuckets <command>``."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

DEFAULT_PARTITION = Path("partition/partition-v2.csv")
DEFAULT_REPO = "energiegedrag-nl/needforheat-openhome-databuckets"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="openhome-databuckets")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("population", help="download AnonyMate's data package and install it")
    p.add_argument("--work", type=Path, default=Path("work"))

    p = sub.add_parser("partition", help="make the partition table from a population (once)")
    p.add_argument("--population", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("extend-partition",
                       help="a new partition version: an earlier one plus the land cells it lacks")
    p.add_argument("--base", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--land", type=Path, default=Path("work/gemeenten.geojson"),
                   help="land areas (GeoJSON); downloaded when the file is not there")

    p = sub.add_parser("grid", help="download the grid operator areas")
    p.add_argument("--out", type=Path, default=Path("work/netbeheergebieden.geojson"))

    p = sub.add_parser("build", help="build the bucket files of one month")
    p.add_argument("--population", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--partition", type=Path, default=DEFAULT_PARTITION)
    p.add_argument("--previous", type=Path,
                   help="pc6-bucket.csv of the month before: postcodes keep their bucket")
    p.add_argument("--grid", type=Path, default=Path("work/netbeheergebieden.geojson"))
    p.add_argument("--sources", type=Path, help="AnonyMate's manifest.json, for the source dates")
    p.add_argument("--month")
    p.add_argument("--batch-rows", type=int, default=100_000)
    p.add_argument("--roofs", type=Path,
                   help="roofs.parquet (release roofs-<version>): adds roofs-NN.parquet")

    p = sub.add_parser("roofs", help="the roof parts per building from the 3DBAG tiles (once "
                                     "per 3DBAG version)")
    p.add_argument("--out", type=Path, default=Path("work/roofs.parquet"))
    p.add_argument("--tiles", type=Path,
                   help="a folder of 3DBAG GeoPackage tiles (*.gpkg or *.gpkg.gz); without it "
                        "every tile is downloaded and dropped after reading")
    p.add_argument("--keep-from", type=Path,
                   help="a built or mirrored month: only the buildings of its dwellings")
    p.add_argument("--version", default=None, help="3DBAG version (default: the one in roofs.py)")

    p = sub.add_parser("verify", help="check a month against its manifest")
    p.add_argument("dir", type=Path)

    p = sub.add_parser("install", help="put a built month under the served root, make it current")
    p.add_argument("dir", type=Path)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--keep", type=int, default=3)

    p = sub.add_parser("mirror", help="fetch the newest published month and make it current")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--repo", default=DEFAULT_REPO)
    p.add_argument("--month")
    p.add_argument("--keep", type=int, default=3)

    a = ap.parse_args(argv)
    if a.cmd == "population":
        from .build import fetch_package, install_package
        z = fetch_package(a.work)
        print(install_package(z, a.work / "anonymate-store"))
    elif a.cmd == "partition":
        from .build import create_partition
        print(json.dumps(create_partition(a.population, a.out), indent=2))
    elif a.cmd == "extend-partition":
        from .landcells import download_land, extend_partition
        if not a.land.exists():
            download_land(a.land)
        print(json.dumps(extend_partition(a.base, a.land, a.out), indent=2))
    elif a.cmd == "grid":
        from .gridoperator import download
        print(download(a.out))
    elif a.cmd == "build":
        from .build import build
        sources = None
        if a.sources:
            sources = json.loads(a.sources.read_text(encoding="utf-8")).get("bronnen")
        m = build(a.population, a.out, partition_path=a.partition, grid_path=a.grid,
                  previous_pc6=a.previous,
                  sources=sources, month=a.month, batch_rows=a.batch_rows, roofs_path=a.roofs)
        print(json.dumps({k: m[k] for k in ("month", "dwellings", "label_switch",
                                            "layer_size_bytes")}, indent=2))
    elif a.cmd == "roofs":
        from . import roofs as rf
        keep = rf.buildings_of_buckets(a.keep_from) if a.keep_from else None
        info = rf.make_roofs(a.out, source=a.tiles, keep=keep,
                             version=a.version or rf.THREEDBAG_VERSION)
        Path(str(a.out) + ".json").write_text(json.dumps(info, indent=2), encoding="utf-8")
        print(json.dumps(info, indent=2))
    elif a.cmd == "verify":
        from .publish import verify
        m = verify(a.dir)
        print(f"{a.dir}: {len(m['files'])} files match the manifest")
    elif a.cmd == "install":
        from .publish import install_month
        print(install_month(a.dir, a.root, a.keep))
    elif a.cmd == "mirror":
        from .publish import mirror
        mirror(a.repo, a.root, month=a.month, keep=a.keep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
