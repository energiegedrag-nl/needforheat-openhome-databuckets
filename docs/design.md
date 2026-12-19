# Design

## Why buckets

The NeedForHeat apps used to query BAG, 3DBAG and EP-Online from the phone, per address: each
source saw the exact address or building id, with the phone's IP address, and EP-Online needed
an API key on every phone. Instead, every dwelling of the Netherlands is computed once a month in
the publication phase, and the result is cut into **16 fixed buckets**. An app fetches one whole
bucket as a static file, picks its own dwelling locally, rounds the values with the campaign's
rules, and uploads only those rounded values to its NeedForHeat server, as before. No source and
no server learns the address from the fetch; the server only learns "one of 16".

## Where the numbers come from

The builder does not compute building data itself. It builds on
[AnonyMate](https://github.com/anonymate-nl/anonymate), which already builds the whole Dutch
dwelling population monthly in GitHub Actions from BAG, 3DBAG and the building footprints
(neighbours, exposed façades per orientation), and publishes it as a data package without any
EP-Online data. The builder:

1. downloads that data package and checks it against its manifest;
2. installs it with AnonyMate itself (`anonymate.datapakket.install`);
3. computes the heat signature with AnonyMate (`signature.compute(..., "passend", detail=True)`).
   The app's TypeScript signature is a port of this code and is tested against fixtures computed
   by it, so the bucket and the app compute the same thing;
4. adds the electricity grid operator (point in area, open areas of Stichting Mijn Aansluiting)
   and the campaign formulas;
5. assigns every dwelling to its bucket and writes the layers.

No API key is needed: BAG (PDOK), 3DBAG and the grid operator areas are open downloads.

## Files

Per month, per bucket `NN` (see `src/openhome_databuckets/columns.py` for every column and its
source):

| File | Fetched by apps | Contents |
|---|---|---|
| `bucket-NN.parquet` | yes | address and location, grid operator, construction year, usable area, dwelling type from the building's shape, dwellings in the building, roof areas, storeys, height, and the results: H, C, Asol, Ainf, qv10 and the formulas |
| `inputs-NN.parquet` | no (shadow) | per dwelling every input and intermediate value of the signature |
| `buildings-NN.parquet` | no (shadow) | per building the 3DBAG figures, neighbours and exposed façades per orientation |
| `roofs-NN.parquet` | no (shadow) | per building every roof part of the 3DBAG LoD 2.2 model: orientation, slope and sloped area, for solar panels (see [Roof parts](#roof-parts)) |
| `label-NN.parquet` | no | only with the [label switch](label-switch.md) on |

Plus `manifest.json` (every file with size and sha256, the sources and their dates, the partition,
the label switch, the signature method), `partition-v2.csv`, `pc6-bucket.csv` and
`ATTRIBUTION.md`.

Format: Parquet with zstd, sorted by postcode and house number. The app bucket is kept small:
BAG ids as numbers (`vbo_id__int`; the BAG id is that number with 16 digits, leading zeros
included), coordinates as float32 to 5 decimals (about 1 m), the results as float32 with 4
significant digits (far finer than the model's error; apps round further with the campaign's
rules). The shadow layers keep full precision. Every file of a layer is padded
to one size (`pad.py`), because HTTPS hides what is fetched but not how much.

## Partition

H3 cells of resolution 5 (about 250 km²) are dealt over 16 buckets once. Version 1
(`partition/partition-v1.csv`, made with `openhome-databuckets partition`) has the 231 cells with
dwellings. Version 2 (`partition/partition-v2.csv`, the one in use, made with
`openhome-databuckets extend-partition`) adds the 5 cells that touch Dutch land but had no
dwellings (Eemshaven, Rottumerplaat, the east of Ameland, the coast at Kijkduin, the Afsluitdijk),
236 in all; every cell of version 1 keeps its bucket, so no address moves. Land is the municipal
areas of CBS 2025 without generalisation. The rules:

- no two neighbouring cells in one bucket;
- every bucket has cells in all four parts of the country (CBS landsdelen);
- equal numbers of dwellings (v1 and v2: 524,997 to 525,252 per bucket).

A postcode (PC6) goes, whole, to the bucket of the cell with most of its dwellings
(`pc6-bucket.csv`), so an app that knows the postcode knows the bucket without asking. In later months it keeps that
bucket for as long as one of its dwellings is in a cell of that bucket, also when another cell has
more of them by then; only a postcode with no dwelling left there moves. The monthly build reads
the `pc6-bucket.csv` of the last release for this (`--previous`), starting from 2026-12; the
manifest (`postcodes`) has the sha256 of that file and how many postcodes were kept or moved. All
layers, the shadow ones too, follow the bucket of the dwelling. Apps use
the small `postcode-bucket.json` (manifest key `app_index`, about 290 KB): per PC4 its usual bucket,
only the PC6s that differ, and the cell table for a map pin. The
partition does not change from month to month; a cell that is new (houses outside the 236
cells) goes to the smallest bucket and the manifest says a new partition version is due.

Limit: combined with a rough location from the IP address, a bucket can narrow down to one or two
cells. Servers therefore serve the buckets without login and without IP addresses in the access
log, and apps fetch from their own NeedForHeat server, never from GitHub.

## Updates

AnonyMate's monthly run reads the full BAG extract (the free one; mutation files are a paid
subscription) and reuses its 3DBAG figures until 3DBAG publishes a new version (a few times a
year). The buckets follow that run once a month.

## Build and serve

- **mirror** (default for NeedForHeat servers): the GitHub workflow of this repository builds the
  open layers monthly and publishes them as release `buckets-YYYY-MM`. A server runs
  `openhome-databuckets mirror --root <dir>`: it downloads the newest release, checks every file
  against the manifest and switches `current` atomically; older months are kept as a fallback.
- **build**: a server builds itself (`population`, `grid`, `build`, `install`). Needed for a
  label layer.

The server side (nginx without access log, the mirror timer) is in
[needforheat-server-configuration](https://github.com/energiegedrag-nl/needforheat-server-configuration).

## Roof parts

`roofs.py` reads the layer `lod22_2d` of every 3DBAG GeoPackage tile: one row per roof part, with
`b3_azimut` (0 = north, 90 = east), `b3_hellingshoek` (slope) and the footprint of the part. The
sloped area is the footprint divided by the cosine of the slope; on three buildings that was
within 0.5 % of the roof surfaces of the LoD 2.2 geometry the 3DBAG API serves. Orientation in
whole degrees, slope and area to 0.1.

The roof parts change only with a new 3DBAG version, so they are not made every month. The
workflow `roofs.yml` (run by hand with the 3DBAG version) reads all tiles, one at a time without
keeping them, for the buildings of the dwellings in the newest month, and publishes `roofs.parquet`
as release `roofs-<version>`. The monthly workflow takes the newest `roofs-*` release and writes
`roofs-NN.parquet` for the buildings of each bucket; without such a release the month is built
without roof parts. A building new since the last `roofs` run has no roof parts until the next.

Locally, from a copy of the tiles: `openhome-databuckets roofs --tiles <folder> --keep-from
<month>`.

## Not yet

- [Urban heat island](urban-heat-island.md): not applied.
- The campaign formulas themselves (`formulas.py` has the mechanism, none are moved yet).
