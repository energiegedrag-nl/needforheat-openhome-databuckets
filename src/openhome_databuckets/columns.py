"""Which column goes into which file, with its source.

Per month and per bucket ``NN`` there are these files (all keyed by the BAG id ``vbo_id__int``).

To keep the files small: the BAG ids are stored as numbers (``vbo_id__int``, ``pand_id__int``; the
BAG id is that number written with 16 digits, leading zeros included), coordinates as float32
rounded to 5 decimals (about 1 m), the results as float32 with 4 significant digits (far finer than
the model's error; apps round them further with the campaign's rules), and other measures as
float32 with 1 decimal.

``bucket-NN.parquet``
    What an app fetches: the address, a few derived dwelling characteristics, a few roof
    figures (to check e.g. an entered number of solar panels), and the computed results (the
    heat signature and the campaign formulas). One row per dwelling.
``inputs-NN.parquet``
    The *shadow bucket*: per dwelling every input of every published computation, and the
    intermediate values of the signature (areas, U-values, reference dwelling, ...). Not fetched
    by apps; for researchers who want to tell a wrong computation from an unusual input.
``buildings-NN.parquet``
    Also shadow: per building (``pand_id__int``) the 3D-BAG figures and the exposed façades per
    orientation, so they are not repeated per dwelling.
``label-NN.parquet``
    Only when :data:`openhome_databuckets.config.LABEL_SWITCH` is on: label data and the
    signature computed with the label. Off by default; see ``docs/label-switch.md``.

The builder refuses any column that is not listed here (:func:`check_layer`), and refuses
label columns in every layer but ``label``.
"""
from __future__ import annotations

BAG = "BAG (Kadaster, CC0)"
BAG_3DBAG = "BAG (CC0) and 3DBAG (TU Delft and 3DGI, CC BY 4.0; edited extract)"
DBAG = "3DBAG (TU Delft and 3DGI, CC BY 4.0; edited extract)"
GRID = "Netbeheergebieden elektriciteit (Stichting Mijn Aansluiting, Public Domain Mark 1.0)"
ANONYMATE = "computed with AnonyMate (EUPL-1.2) from BAG and 3DBAG"
ID = "BAG (Kadaster, CC0); the 16-digit id stored as a number"

BUCKET: dict[str, str] = {
    # address and location
    "vbo_id__int": ID, "pand_id__int": ID,
    "postcode6__str": BAG, "huisnummer__str": BAG, "huisletter__str": BAG,
    "toevoeging__str": BAG, "straat__str": BAG, "woonplaats__cat": BAG,
    "gemeente_code__str": BAG,
    "lat__degN": BAG + ", rounded to 5 decimals (float32)",
    "lon__degE": BAG + ", rounded to 5 decimals (float32)",
    "netbeheerder_elektriciteit__cat": GRID + ", point in area; not authoritative per connection",
    # derived dwelling characteristics
    "bouwjaar__yr": BAG, "oppervlakte__m2": BAG + " (usable area of the verblijfsobject)",
    "status__cat": BAG, "gebruiksdoelen__str": BAG,
    "pand_woningen__0": BAG, "pand_vbo__0": BAG,
    "bouwvorm__cat": BAG + " (grondgebonden or gestapeld)",
    "woningtype__cat": BAG_3DBAG + "; from the building's shape and neighbours (AnonyMate), "
                                   "never from the energy label",
    "woningtype_bron__cat": "how woningtype__cat was found",
    # roof and size, for checks
    "opp_dak_plat__m2": DBAG, "opp_dak_schuin__m2": DBAG, "bouwlagen__0": DBAG,
    "hoogte__m": DBAG,
    # results
    "H__W_K_1": ANONYMATE + "; heat transfer coefficient, method 'passend' without label",
    "C__Wh_K_1": ANONYMATE + "; thermal mass",
    "Asol__m2": ANONYMATE + "; solar aperture",
    "Ainf__cm2": ANONYMATE + "; infiltration aperture",
    "qv10__dm3_s_1_m_2": ANONYMATE + "; air tightness (NTA 8800 forfaitary)",
}

# the intermediate values of anonymate.signature.compute(detail=True) that go into the shadow
SIGNATURE_DETAIL = [
    "A_gevel__m2", "A_raam__m2", "A_deur__m2", "A_grond__m2", "A_dak__m2",
    "U_gevel__W_m_2_K_1", "U_raam__W_m_2_K_1", "U_deur__W_m_2_K_1", "U_grond__W_m_2_K_1",
    "U_dak__W_m_2_K_1", "g_raam__0", "woningtype_gebruikt__cat", "referentiewoning__str",
    "isolatieniveau__0", "bron__cat", "methode_gebruikt__cat", "oppervlakte_gebruikt__m2",
    "oppervlakte_bron__str", "ELA__cm2", "bouwlagenklasse__cat", "Ainf_bron__str",
    "asol_bron__str",
]

INPUTS: dict[str, str] = {
    "vbo_id__int": ID, "pand_id__int": ID,
    "bouwjaar__yr": BAG, "oppervlakte__m2": BAG, "woningtype__cat": BAG_3DBAG,
    "pand_woningen__0": BAG, "knmi_station__cat": "KNMI (nearest station with temperature)",
    **{c: ANONYMATE + "; intermediate value of the signature" for c in SIGNATURE_DETAIL},
}

_ORIENTATIONS = ("n", "no", "o", "zo", "z", "zw", "w", "nw")
BUILDINGS: dict[str, str] = {
    "pand_id__int": ID,
    "daktype__cat": DBAG, "bouwlagen__0": DBAG, "hoogte__m": DBAG,
    "aaneengebouwd__bool": DBAG, "opp_grond__m2": DBAG, "opp_dak_plat__m2": DBAG,
    "opp_dak_schuin__m2": DBAG, "opp_buitenmuur__m2": DBAG, "opp_scheidingsmuur__m2": DBAG,
    "buren__0": BAG + " (footprints: buildings with a dwelling sharing a wall)",
    "blok_panden__0": BAG + " (footprints: buildings with a dwelling in the block)",
    **{f"gevel_{r}__m2": BAG_3DBAG + "; exposed façade per orientation" for r in _ORIENTATIONS},
    **{f"gevelzij_{r}__m2": BAG_3DBAG + "; of which side façade" for r in _ORIENTATIONS},
}

# one row per roof part of the LoD 2.2 model, for the buildings of the bucket's dwellings
# (roofs.py); a building has several, the largest first
ROOFS: dict[str, str] = {
    "pand_id__int": ID,
    "azimut__deg": DBAG + "; b3_azimut of the roof part (0 = north, 90 = east), whole degrees",
    "helling__deg": DBAG + "; b3_hellingshoek of the roof part, 0.1 degree",
    "oppervlak__m2": DBAG + "; sloped area: the footprint of the roof part divided by the cosine "
                            "of its slope, 0.1 m²",
}

EP = "EP-Online (RVO); not openly licensed"
LABEL: dict[str, str] = {
    "vbo_id__int": ID,
    "energielabel__cat": EP, "energie_index__0": EP, "compactheid__m2_m_2": EP,
    "label_oppervlakte__m2": EP, "warmtebehoefte__kWh_m_2_a_1": EP, "nta8800__bool": EP,
    "woningtype_label__cat": EP,
    "H_label__W_K_1": EP + "; signature 'passend' computed with the label",
    "C_label__Wh_K_1": EP + "; idem", "Asol_label__m2": EP + "; idem",
    "Ainf_label__cm2": EP + "; idem", "qv10_label__dm3_s_1_m_2": EP + "; idem",
}
# never outside the label layer
LABEL_ONLY = set(LABEL) - {"vbo_id__int"}

LAYERS: dict[str, dict[str, str]] = {
    "bucket": BUCKET, "inputs": INPUTS, "buildings": BUILDINGS, "roofs": ROOFS, "label": LABEL,
}
# what apps fetch; the rest is the shadow
APP_LAYERS = ("bucket",)


class ColumnError(ValueError):
    pass


def check_layer(layer: str, columns: list[str]) -> None:
    allowed = LAYERS[layer]
    unknown = [c for c in columns if c not in allowed]
    if unknown:
        raise ColumnError(f"{layer}: columns not on the list: {unknown}")
    if layer != "label":
        leaked = [c for c in columns if c in LABEL_ONLY]
        if leaked:
            raise ColumnError(f"{layer}: label columns outside the label layer: {leaked}")
