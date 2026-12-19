# needforheat-openhome-databuckets

Monthly static **data buckets** of open Dutch building data and heat signatures, for the
NeedForHeat apps and other tools that need dwelling data per address without telling anyone the
address.

Every dwelling of the Netherlands (about 8.4 million) is computed once a month and the result is
cut into 16 fixed buckets. An app fetches **one whole bucket** as a static file from its own
NeedForHeat server, picks its dwelling locally, rounds the values with the campaign's rules and
uploads only those. The server learns "one of 16", no source learns anything.

- **What is in it:** address and location, the electricity grid operator, construction year,
  usable area, dwelling type from the building's shape, roof areas, and the heat signature
  (H, C, Asol, Ainf, qv10). A shadow bucket, not fetched by apps, holds every input of the
  computation for researchers, and the roof parts of every building (orientation, slope, area,
  read from the 3DBAG directly) for solar panels. See [docs/design.md](docs/design.md).
- **Where it comes from:** [AnonyMate](https://github.com/anonymate-nl/anonymate)'s monthly
  population of BAG and 3DBAG, and its heat signature code (the same code the app's signature is
  tested against). No EP-Online data: see [the label switch](docs/label-switch.md).
- **Sources and licences:** BAG (CC0), 3DBAG (TU Delft and 3DGI, CC BY 4.0, edited extract),
  grid operator areas (Stichting Mijn Aansluiting, Public Domain Mark 1.0). Every month carries
  `ATTRIBUTION.md`.

## Use

```
pip install -e ".[dev]"

# a NeedForHeat server: fetch the newest published month, check it, make it current
openhome-databuckets mirror --root /srv/buckets

# or build yourself
openhome-databuckets population --work work          # AnonyMate's data package, installed
openhome-databuckets grid                             # grid operator areas
# --previous: the pc6-bucket.csv of the month before, so that postcodes keep their bucket
openhome-databuckets build --population work/anonymate-store/population.parquet --out out/2027-01 \
    --previous /srv/buckets/current/pc6-bucket.csv
openhome-databuckets verify out/2027-01
openhome-databuckets install out/2027-01 --root /srv/buckets
```

The served root holds one directory per month and a `current` link. An app reads
`current/manifest.json` (not cached), takes the month from it, and fetches
`<month>/bucket-NN.parquet`, with `NN` from `<month>/pc6-bucket.csv`; a month's files never
change, so they can be cached.
Serve the files without login, without compression (they are compressed and padded to equal
sizes) and without IP addresses in the access log.

The GitHub workflow `buckets` builds the open layers on the 12th of every month and publishes
them as release `buckets-YYYY-MM`.

## Licence

EUPL-1.2.
