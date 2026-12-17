# Urban heat island: not applied yet

The heat signature in the buckets does **not** include an urban heat island (UHI) correction.
AnonyMate's population carries a summer UHI value per postcode (RIVM map of 2022), but a summer
value is not what matters for heating, and the method is about to be standardised. It is left out
until it can be done in line with the standard.

For whoever picks this up later:

- **The standard.** The draft **NEN 5060:2026 Ontw.** (reference climate data, replacing
  NEN 5060:2018+A1:2021) adds a method to determine the urban heat island effect per location,
  for heat loss and for tailored advice (maatwerkadvies), among other uses.
- **The method** in that draft is the diagnostic equation of **Theeuwes, Steeneveld, Ronda and
  Holtslag (2017)**, *A diagnostic equation for the daily maximum urban heat island effect for
  cities in northwestern Europe*, International Journal of Climatology 37, 443-454,
  https://doi.org/10.1002/joc.4717:

      UHImax = (2 − SVF − f_veg) · (S↓ · DTR³ / U)^(1/4)

  with the sky view factor SVF and the vegetation fraction f_veg around the location, and the
  daily weather (incoming solar radiation S↓, diurnal temperature range DTR, wind speed U). An
  hourly profile follows from Koopmans, Heusinkveld and Steeneveld (2020), *Building and
  Environment* 181, 106984, https://doi.org/10.1016/j.buildenv.2020.106984.
- **Open inputs:** the KNMI *Sky View Factor of the Netherlands* and the RIVM vegetation map.

Applying it would add a per-dwelling input (the location factor 2 − SVF − f_veg) to the shadow
bucket and change the signature method version in the manifest.
