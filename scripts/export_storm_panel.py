"""Copy the storm land-use panel (FINDINGS §34, §35, §37) into a stand-alone bundle for the
ag-econ colleague: one field table, one field x year table, one field x storm table, the
descriptive estimates, and a short README written for someone who has not seen this repo.
The bundle is its own git repo (config.RELEASE_DIR); data/insurance/ is never read.

Inputs: data/analysis/sandy_panel/ (scripts/build_sandy_panel.py) and data/analysis/storm_panel/
(scripts/build_storm_panel.py, scripts/plot_storm_panel.py). Full column definitions stay in
those two folders' READMEs.

Writes, under the bundle directory:
  data/fields.csv, data/fields.gpkg   one row per field: static attributes + sample flags
  data/field_year.csv                 one row per field x CDL year: flooding + land use
  data/field_storm.csv                one row per field x modelled storm it wets
  results/                            reports/storm_panel.md, its figure and estimates.csv; storm_panel_off.md
                                      and its estimates (July-February storms, FINDINGS §72)
  data/field_dikes.csv                NJ field: dike class + dike x SLR runs (field_flood_classes.py, DIKE_TAG)
  data/dike_systems.csv               NJ dike system x SLR pay-off (compare_restore.py --payoff, FINDINGS §59)
  docs/details.md                     the full notes (sample rules, flag caveats, results, model checks)
  code/                               plot_storm_panel.py and agri_sfincs/panel.py (reference)
  docs/                               those two folders' READMEs (every column)
  README.md                           a short guide (short_readme(); CHANGES is hand-written per release)
Existing files in the bundle are overwritten; anything else there (e.g. .git) is left alone.
``--tag T``: the sandy_panel_T / storm_panel_T build and its storm_panel_T report.
``--de-tag D`` (2026-11-04): also stack Delaware's sandy_panel_D / storm_panel_D build (build_sandy_panel.py
and build_storm_panel.py --state DE) under the NJ rows. Every data table then starts with ``state`` and
``field_key`` ("NJ-123", "DE-45"); ``field_id`` is 1..N within a state, so join on field_key (or
state + field_id). Columns one state lacks are blank (NJ lulc2015 / lulc2020, DE lulc2017 / lulc2022;
motf_share is NJ only). The results and every number in the README's NJ sections stay NJ only.
Usage:  python scripts/export_storm_panel.py [--out DIR] [--tag m65] [--de-tag de]
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

from agri_sfincs import config, dikes, panel

SANDY, STORM = config.ANALYSIS_DIR / "sandy_panel", config.ANALYSIS_DIR / "storm_panel"
ROUND = 4  # decimals kept for shares and metres
SEASON_COLS = [f"{s}_{c}" for s in ("grow", "nongrow")
               for c in ("peak_m", "tide", "rain", "n_tide", "months_tide", "unmodelled_m")]  # fmt: skip
FLOOD_COLS = [*SEASON_COLS, "spring_peak_m", "spring_storm", "spring_tide", "spring_rain", "spring_tide_maxd_m",
              "off_tide", "off_rain", "off_unmodelled_m", "floods_before_tide"]  # fmt: skip


def build(sandy: Path, storm: Path):
    f = pd.read_csv(sandy / "fields.csv").set_index("field_id")
    fy = pd.read_csv(sandy / "field_year.csv")
    fs = pd.read_csv(storm / "field_season.csv", dtype={"grow_months_tide": str, "nongrow_months_tide": str})
    fl = pd.read_csv(storm / "fields_storm.csv").set_index("field_id")

    f = f.join(fl[["n_storms_tide", "n_storms_rain", "chronic", "chronic_share"]])
    f["low_crop"] = panel.low_crop_fields(f, fy).astype(int)
    f["main_sample"] = ((f.low_crop == 1) & (f.chronic == 0)).astype(int)

    main = fy.assign(main_class=fy[panel.CLASSES].idxmax(axis=1).str.removeprefix("share_"))
    wide = main.pivot(index="field_id", columns="year", values="main_class")
    crop = fy.pivot(index="field_id", columns="year", values="cropland")
    farm = fy.assign(farmland=panel.farmland(fy)).pivot(index="field_id", columns="year", values="farmland")
    derived = pd.concat(
        {"main_changed": panel.switched(wide), "left_cropland": panel.left_cropland(crop),
         "left_farmland": panel.left_cropland(farm)}, axis=1
    ).stack(level=1, future_stack=True)
    derived.index.names = ["field_id", "year"]
    out = (fs[["field_id", "year", *FLOOD_COLS]]
           .merge(main, on=["field_id", "year"], how="outer", validate="1:1")
           .merge(derived.reset_index(), on=["field_id", "year"], how="left", validate="1:1"))  # fmt: skip
    for c in ("main_changed", "left_cropland", "left_farmland"):
        out[c] = out[c].astype("Int64")
    out = out.sort_values(["field_id", "year"])
    assert len(out) == len(fy) == len(fs), "field x year tables do not line up"

    fe = pd.read_csv(sandy / "field_event.csv").sort_values(["field_id", "peak"])
    return f.reset_index().round(ROUND), out.round(ROUND), fe.round(ROUND)


#: the dike scenario build exported with the panel (FINDINGS §52, §59): field_flood_classes_<tag> and restore_payoff_<tag>
DIKE_TAG = "e3v2a30brm65_100m_hrrr"
DIKE_RUNS = [f"{d}_slr{s:03d}" for d in ("intact", "removed", "breach_all_farm") for s in (0, 30, 60, 100)]
PAYOFF_COLS = {"system": "system", "slr_cm": "slr_cm", "leveed ha": "leveed_ha", "fields": "n_fields_2020",
               "field ha": "field_ha_2020", "leveed flooded ha, built": "leveed_wet_ha_built",
               "opened": "leveed_wet_ha_opened", "field flooded ha, built": "field_wet_ha_built",
               "field flooded ha, opened": "field_wet_ha_opened", "Δ field flooded ha": "kept_off_ha",
               "Δ whole-field ha @5%": "whole_field_ha_5", "Δ whole-field ha @10%": "whole_field_ha_10",
               "Δ whole-field ha @25%": "whole_field_ha_25", "Δ whole-field ha @50%": "whole_field_ha_50",
               "Δ nbr field flooded ha": "neighbour_change_ha"}  # fmt: skip


def dike_tables(ids: pd.Series, tag: str = DIKE_TAG) -> tuple[pd.DataFrame, pd.DataFrame]:
    """NJ per-field dike scenarios (scripts/field_flood_classes.py) on the panel's field ids, with the NLD
    system the field's representative point lies in (compare_restore.py's rule), and the per-system pay-off
    (compare_restore.py --payoff), columns renamed. The pay-off counted fields on the 2020 land-use map
    (field_flood_classes.gpkg), so its field counts differ slightly from the panel's 2012 fields."""
    g = gpd.read_file(config.ANALYSIS_DIR / f"field_flood_classes_{tag}.gpkg")
    assert set(g.field_id) == set(ids), "dike classes and panel fields are different field sets"
    lev = dikes.leveed_areas(g.crs)[["SYSTEM_NAME", "geometry"]]
    pt = gpd.GeoDataFrame(g[["field_id"]], geometry=g.representative_point(), crs=g.crs)
    sys_ = gpd.sjoin(pt, lev, predicate="within").drop_duplicates("field_id").set_index("field_id").SYSTEM_NAME
    out = pd.DataFrame({"field_id": g.field_id, "dike_system": g.field_id.map(sys_),
                        "farmed2020": g.farmed2020.astype(int),
                        "dike_class": g.cls, "flooded_ha_first": g.flooded_ha_first, "first_flood_slr_m_dikes": g.first_intact,
                        "first_flood_slr_m_no_dikes": g.first_removed, "first_flood_slr_m_one_gap": g.first_breach,
                        **{f"share_{r}": g[f"share_{r}"] for r in DIKE_RUNS},
                        **{f"wetdays_{r}": g[f"wetdays_{r}"] for r in DIKE_RUNS}})  # fmt: skip
    out = out.sort_values("field_id").round(ROUND)
    p = pd.read_csv(config.ANALYSIS_DIR / f"restore_payoff_{tag}.csv")
    assert set(p.columns) == set(PAYOFF_COLS), set(p.columns) ^ set(PAYOFF_COLS)
    p = p.rename(columns=PAYOFF_COLS)[list(PAYOFF_COLS.values())].round(1)
    return keyed(out, "NJ"), p


def keyed(d: pd.DataFrame, state: str) -> pd.DataFrame:
    """``d`` with ``state`` and ``field_key`` ("NJ-123") in front."""
    d = d.copy()
    d.insert(0, "field_key", state + "-" + d.field_id.astype(str))
    d.insert(0, "state", state)
    return d


def stack(nj: pd.DataFrame, de: pd.DataFrame) -> pd.DataFrame:
    """NJ rows then DE rows, keyed; NJ's column order, then DE-only columns."""
    a, b = keyed(nj, "NJ"), keyed(de, "DE")
    return pd.concat([a, b], ignore_index=True)[[*a.columns, *[c for c in b.columns if c not in a.columns]]]


#: Heads each copied column README: they describe our working folders, not this bundle's layout.
DOC_NOTE = """> **In this bundle:** these notes describe our working folders. `field_season.csv` and the land-use part
> of `field_year.csv` are merged into `data/field_year.csv`; `fields_storm.csv` is merged into
> `data/fields.csv`; `field_event.csv` is `data/field_storm.csv`; paths like `../sandy_panel/` mean `data/`.
> `main_class`, `main_changed`, `left_cropland`, `left_farmland`, `low_crop` and `main_sample` are defined in the top README.
> "FINDINGS §" points to our internal notes: ask us if you need one.

"""
#: Added to DOC_NOTE when Delaware is stacked (claims review 2026-11-04).
STACK_NOTE = """> **Two states:** `fields_README.md` and `storm_panel_README.md` describe the NJ rows, the `_DE` files the
> Delaware rows; the counts in each are that state's. **Join on `field_key`** (or `state` + `field_id`): `field_id`
> repeats across states, so where these notes say "join on `field_id`", read `field_key`. Paths under `data/analysis/`
> are our working folders, not in this bundle.

"""


def readme(f: pd.DataFrame, fy: pd.DataFrame, fe: pd.DataFrame, est: pd.DataFrame, sens: pd.DataFrame) -> str:
    low, main = int(f.low_crop.sum()), int(f.main_sample.sum())
    high = f[f.m_above_mhhw >= panel.MAX_H]
    all_ = est[(est.storm == "all") & (est["flooded by"] == "tide") & (est.comparison == "prone-dry")]
    mc = all_[(all_.outcome == "main crop changed") & (all_.k == 0)].iloc[0]
    mc_rain = est[(est.storm == "all") & (est["flooded by"] == "rain") & (est.comparison == "prone-dry")
                  & (est.outcome == "main crop changed") & (est.k == 0)].iloc[0]  # fmt: skip
    nv = est[(est.storm == "all") & (est["flooded by"] == "tide") & (est.comparison == "never") & (est.k == 1)
             & (est.outcome == "cropland")].iloc[0]  # fmt: skip
    lc = {int(x.k): x for x in all_[all_.outcome == "left cropland"].itertuples()}
    lf = {int(x.k): x for x in all_[all_.outcome == "left farmland"].itertuples()}
    never_all = est[(est.storm == "all") & (est["flooded by"] == "tide") & (est.comparison == "never")]
    lf_nv = {int(x.k): x for x in never_all[never_all.outcome == "left farmland"].itertuples()}
    never = f[(f.main_sample == 1) & (f.n_storms_tide == 0)]
    ci = lambda x: f"{x.pp:+.1f} [{x.lo:+.1f}, {x.hi:+.1f}]"  # noqa: E731
    pick = lambda c, comp, k, o: sens[(sens.check == c) & (sens.comparison == comp) & (sens.k == k) & (sens.outcome == o)].iloc[0]  # noqa: E731
    pre = sens[(sens.check == "before change") & (sens.comparison == "prone-dry") & sens.outcome.isin(["corn", "soybeans", "cropland"])]
    nv_pre, nv_eq = pick("before change", "never", 1, "cropland"), pick("before change, every field once", "never", 1, "cropland")
    grass, mc_eq = pick("every field once", "prone-dry", 0, "grass (hay + pasture + idle)"), pick("every field once", "prone-dry", 0, "main crop changed")
    drops = sens[sens.check.str.contains("without")]
    wo = ", ".join(f"{c.rsplit(' ', 1)[1]}: {ci(x)}" for c, x in zip(drops.check, drops.itertuples()))
    eff = est[(est.storm != "all") & (est["flooded by"] == "tide") & (est.k == 0) & (est.outcome == "corn")]
    eff_r = {c: f"{eff[eff.comparison == c].eff_comparison.min():.0f}-{eff[eff.comparison == c].eff_comparison.max():.0f}" for c in ("never", "prone-dry")}
    sample = f[f.main_sample == 1]
    prone = int(((f.main_sample == 1) & (f.n_storms_tide > 0)).sum())
    spring = fy.dropna(subset=["spring_storm"]).groupby("spring_storm").year.first().sort_values()
    spring_by_year = dict(zip(spring.values, spring.index))
    off_years = set(fy.loc[fy.off_tide == 1, "year"].unique())
    lc_eq, lf_eq = pick("every field once", "never", 1, "left cropland"), pick("every field once", "never", 1, "left farmland")
    pd_eq = pick("before change, every field once", "prone-dry", 1, "cropland")
    peak_share = fe.groupby("field_id").tide_share.max().reindex(sample.field_id).fillna(0).values
    at = {s: (int((peak_share >= s).sum()), sample.ha.values[peak_share >= s].sum()) for s in (0.05, 0.10, 0.25, 0.50)}
    back_any, back_end = back_rate(fy, sample.field_id)
    back_last = back_rate(fy, sample.field_id, int(fy.year.max()))[0]
    fs = fe[fe.field_id.isin(sample.field_id)].merge(sample[["field_id", "ha"]], on="field_id")
    wet_ha = (fs.tide_share.fillna(0) * fs.ha).groupby([fs.event, fs.peak]).sum()
    quiet = sorted(int(t) for t in fy.year.unique() if not isinstance(spring_by_year.get(t), str) and t not in off_years)
    eff_t = est[(est.storm != "all") & (est["flooded by"] == "tide") & (est.k == 0) & (est.outcome == "corn")].eff_flooded.min()
    return f"""# Bayshore storm panel

Map polygons farmed in 2012 (NJDEP land-use map; not farms) on the Delaware-draining side of Salem,
Cumberland and Gloucester counties, NJ, {fy.year.min()}-{fy.year.max()}: was the field flooded by a storm tide that year (from our computer flood model, SFINCS), and what was
grown on it (USDA Cropland Data Layer, CDL). Public data plus our model runs.

## Files

| file | one row per |
|---|---|
| `data/field_year.csv` | field x year ({len(fy):,} rows): flooding + crops. **Start here.** |
| `data/fields.csv` | field ({len(f):,}): county, size, height, soils, sample flags. `fields.gpkg` = polygons |
| `data/field_storm.csv` | field x storm tide it wets (no row = no modelled water over 5 cm in either run; a share of 0 with a depth is a share under 0.00005, rounded; key `event` + `peak`): flooded share and depth, the peak's date, month and season |
| `results/` | what we found so far (descriptive, no regression yet) |
| `code/` | the scripts that made `results/`, for reference |
| `docs/` | column definitions; the flood and land-use columns of the tables above |

Join on `field_id` (and `year`; for `field_storm.csv`, `first_cdl_year` or `season_year`).

## Which fields to use

"Flooded" below means at least 10% of the field under more than 5 cm of water in the model (the 10% line).

- `main_sample = 1` ({main:,} fields): low (median height < 1.5 m above average higher high tide, 2021-25), at
  least half cropland in 2008-12 (a window that holds the 2010-12 storms, so early leavers are screened out), and not
  wet on the highest tides of an ordinary month in the model. {prone:,} of them flood in at least one modelled storm
  tide at the 10% line; {at[0.05][0]} at 5%, {at[0.25][0]} at 25%, {at[0.50][0]} at 50% (fields totalling {at[0.05][1]:,.0f}, {at[0.10][1]:,.0f}, {at[0.25][1]:,.0f} and {at[0.50][1]:,.0f} ha at 5, 10, 25, 50%). The modelled
  water itself covers about {wet_ha.min():,.0f}-{wet_ha.max():,.0f} ha of the main sample per storm tide. Estimates
  have not been rerun at other lines, and the count is sensitive to this one: try `tide_share` in `field_storm.csv`.
- `low_crop = 1` ({low:,}) also keeps the {low - main:,} fields (`chronic = 1`) the model wets on those ordinary high
  tides in one simulated month (perhaps partly an error in the model, on small marsh-edge fields).

Of the {len(high):,} fields at {panel.MAX_H} m or higher, {int((high.n_storms_tide > 0).sum())} flood on a storm tide alone; with the storm's rain, the model puts water on at least 10% of {int((high.n_storms_rain > 0).sum()):,} of them (not
checked against observations).

Dikes are as they stand today for every year, mapped from elevation data, not surveyed, and gate sizes are assumed. So a
2010 flood means "a 2010 tide on today's banks, ground and creeks".

The main sample is uneven: median {sample.ha.median():.2f} ha (the model computes water level on squares of about 1 ha), and the 10 largest
fields hold {sample.ha.nlargest(10).sum() / sample.ha.sum():.0%} of its area. {int(sample.county.str.contains("Glouc").sum())} of its fields are in Gloucester, on the river.

## Key columns (`field_year.csv`)

Flooded = at least 10% of the field under more than 5 cm in the model. 0 means no modelled flood, not dry: tides just
under the line are not modelled. Every storm tide (high water from any cause) of at least
1.68 m NAVD88 (a standard survey height; at Ship John Shoal that is a storm tide well above the normal high tide) in our
series for the Ship John Shoal gauge in the bay (gauge plus estimates where it was out: 2008-09, 2021; heights
uncertain by about 0.1 m), 2008-2025, is modelled ({fe.groupby(["event", "peak"]).ngroups} in this build), all year round.

By growing season (April-October; November-March before it is the non-growing season, so a
December storm counts toward the next year):
- `grow_tide`, `nongrow_tide`: 1 if a storm tide in that season flooded the field.
- `grow_n_tide`, `nongrow_n_tide`: how many; `grow_months_tide`, `nongrow_months_tide`: which
  months (e.g. `8`, or `4;8` for two storms).
- `grow_rain`, `nongrow_rain`: the same, counting the storm's rain too. Only rain during these storm-tide runs: not a
  general rain-flood measure, and not checked against observations.
- `grow_peak_m`, `nongrow_peak_m`: the season's highest water at Ship John (m), for weaker storms.

By planting (the main definition, used in `results/`):
- `spring_tide`: 1 if a storm tide in March-June of that year flooded the field (the season, not the tide cycle). Spring storms:
  {", ".join(map(str, spring.values))}.
- `off_tide`: 1 if a storm the previous Jul-Feb flooded it (before this year's planting).
- `spring_rain`, `off_rain`: the same, counting the storm's rain too.
- `share_corn`, `share_soybeans`, ..., `cropland`: share of the field in each crop that year.
- `main_class`: the field's largest land use. `main_changed`: 1 if it differs from last year (an ordinary corn-soybean
  rotation counts).
- `left_cropland`: 1 if the field went from at least half cropland to under half, for 2+ years. Cropland includes hay and
  idle land.
- `left_farmland`: the same on cropland + pasture. By area it removes most of the 2013 jump and much of 2024's, but not
  2011's or 2019's, and 2024 is still high. It can hide a field given up to grass.

**Neither flag means the field stopped farming; use both.** Two years out is all they require. Of `left_cropland` flags
through 2022 in the main sample, {back_any:.0f}% come back to at least half cropland by 2023 ({back_last:.0f}% by {fy.year.max()}, across CDL's 2024 change), and {back_end:.0f}% are there in 2023. A
field can be flagged twice, and abandoned grass labelled hay triggers neither. In a small aerial-photo check of low fields
(30 across NJ and Delaware, one reader, one later photo each, exits 2010-19), none of the 9 flagged by both was clearly
abandoned, 5 still looked farmed (5 of 7 in NJ) and 3 did not look like farmland at all. Too few to set a rate.

**CDL has breaks.** USDA changed how it makes the crop map in 2024, and `left_cropland` (over all NJ crop
fields) also jumps in 2011-13, on upland too (2011 by field count, 2013 by area), and in 2019 on low ground. In the main sample `left_cropland` is {100 * fy[(fy.year == 2024) & fy.field_id.isin(sample.field_id)].left_cropland.mean():.0f}% in 2024 and `main_changed` {100 * fy[(fy.year == 2024) & fy.field_id.isin(sample.field_id)].main_changed.mean():.0f}%.
A `left_cropland` flag in 2023 also reads the 2024 map. Use year effects and compare fields within a year.

## What we found

Each field is measured against its own average in nearby quiet years ({", ".join(map(str, quiet))}: no modelled spring storm and
no modelled flood the previous July-February; some hold storm tides just below the modelled cutoff, so they may not be dry),
flooded minus comparison, reweighted to the same height mix. Crop-share results are percentage points of field area; the
yes/no results (main crop changed, left cropland, left farmland) are percentage points of the chance, weighted by area.
Brackets are 95% intervals from a bootstrap over fields, holding the {len(spring)} storms fixed.
Flooded groups are repeat-flood fields, and the baseline does not remove a different trend.

By area, we could not detect a change in crop mix from a spring storm tide in the flood model's map. In our
main comparison (storm tide alone; flooded fields against fields of similar height this storm missed but
others flood), pooled differences in corn, soybeans and cropland, that season or the
next, have intervals that include zero. Without 2024 and later they are at most {pre.pp.abs().max():.1f} percentage points,
with intervals from {pre.lo.min():+.1f} to {pre.hi.max():+.1f}. Unweighted instead (each field counts equally), same-season grass (hay + pasture + idle; {ci(grass)})
and main crop changed ({ci(mc_eq)}) exclude zero, and without 2024 and later so does next-season cropland ({ci(pd_eq)}), so the gap
below is not only against never-flooded fields. These intervals do not bound the effect of flooding: they may be too narrow,
random errors in the modelled flooding would shrink differences toward zero, errors tied to place could also create them, and
the comparison fields also flood in other storms.

Against fields none of the {fe.groupby(["event", "peak"]).ngroups} storm tides floods on tide alone ({int((never.n_storms_rain > 0).sum())} of these {len(never)} do flood with
rain), next-season cropland is {nv.pp:+.1f} [{nv.lo:+.1f}, {nv.hi:+.1f}]. We have not explained this, and it is not a stable number.
Without 2024 and later ({int(nv_pre.storms)} storms) it is {ci(nv_pre)}, or {ci(nv_eq)} unweighted; the {int(nv_pre.storms)}-storm and full figures are different
storm sets that happen to agree. Leaving one of those storms out by area: {wo}. In {sum(int(t) + 1 in set(spring.values) for t in spring.values)} of the {len(spring)} storms the next season
has its own spring storm, so "next season" is not recovery from one flood.

Neither exit flag shows flooded fields leaving more in our main comparison, by area: left cropland {lc[0].pp:+.1f} [{lc[0].lo:+.1f}, {lc[0].hi:+.1f}] the
same season and {lc[1].pp:+.1f} [{lc[1].lo:+.1f}, {lc[1].hi:+.1f}] the next; left farmland {lf[0].pp:+.1f} [{lf[0].lo:+.1f}, {lf[0].hi:+.1f}] and {lf[1].pp:+.1f} [{lf[1].lo:+.1f}, {lf[1].hi:+.1f}], leaving out 2023 on because a 2023
flag needs the 2024 map. Against never-flooded fields, left farmland is {lf_nv[0].pp:+.1f} [{lf_nv[0].lo:+.1f}, {lf_nv[0].hi:+.1f}] and {lf_nv[1].pp:+.1f} [{lf_nv[1].lo:+.1f}, {lf_nv[1].hi:+.1f}]. But unweighted, against
never-flooded fields, next-season exits read slightly higher: left cropland {lc_eq.pp:+.1f} [{lc_eq.lo:+.2f}, {lc_eq.hi:+.1f}], left farmland {lf_eq.pp:+.1f} [{lf_eq.lo:+.2f}, {lf_eq.hi:+.1f}],
barely excluding zero among many rows, beside the cropland gap above. Exits are rare (about 1% a year in quiet years) and these
flags are noisy. The intervals are wide against that base rate (up to {max(lc[1].hi, lf[1].hi):+.1f} points next season), so a
several-fold rise in exits cannot be ruled out. **Not a finding either way.**

**That is not evidence of no effect.** The flood map is a model result, noisy field by field, which
could hide real differences. Satellite water on this version (a satellite water index, 3 Landsat and 4 Sentinel-2 scenes, hours to 1.5 days after the peak) is informative mainly in
cool-season scenes. On low fields in April 2011, January 2024 and March 2024, the model covers 20-59% of the new water the satellites
see at the overpass hour, but its own wet area is 5-7 times larger, and the satellites confirm only 4-11% of it. Field by field at
the 10% line, few agree (January 2024, all fields: 234 seen, 209 modelled, 16 both). Satellites miss water under crops and water that has drained, so this is not an error rate, but
do not read the field flags as observed floods. Peak water has been compared with three creek-mouth gauges for 7 storm tides in 2018-25, only 3 of them spring
storms (mean errors about 0.1 m, single storms up to 0.2 m, high on the Maurice and Cohansey, low on the Alloway), which matters
on flat fields; that does not test water on fields, and the 2010-14 storms are unchecked. The model moves surface water only: no
salt, groundwater or crop response, so "flooded" does not mean salt damage, and it records the peak depth, not how long water stays. CDL is USDA's
satellite estimate of the crop, noisy on small fields; it does not measure yield. "Missed" means
missed by this storm: in 2022, 90% of comparison fields had flooded in the months before (46% in 2024;
0-7% in the other storms). In 2012 and 2024, flooded fields had flooded before far more often than
the comparison, so those storms are not clean single-flood tests.

"Main crop changed" reads higher on flooded fields ({mc.pp:+.0f} points the same season, interval {mc.lo:+.0f} to
{mc.hi:+.0f}; with rain counted, {mc_rain.pp:+.0f} [{mc_rain.lo:+.0f}, {mc_rain.hi:+.0f}]). It is much smaller if every field counts equally and
changes a lot with the 2-4 baseline years used. **Not a finding yet.** Results against never-flooded fields rest on as few
fields, in effect, as the main comparison ({eff_r["never"]} vs {eff_r["prone-dry"]} per storm, since a few large fields dominate; the flooded groups as few as
{eff_t:.0f}), so lean on neither. Details and caveats in `results/storm_panel.md`.

NJ flood runs use the current NJ model version (`e3v2a30brm65_100m`): rebuilt creek channels, water levels from NOAA gauges along the bay with
estimated points where there is no gauge, and wind (a 3 km weather product from 2016; before that, coarser wind data scaled up
30%, which still underestimates peak winds). So the earlier and later storms are not treated alike. More fields flood than in
the earlier tables. On a one-month ordinary-tide test the rise was mostly the new bay water levels, with some from the rebuilt
creeks, and much of its size in field counts comes from fields just crossing the 10% line; this is not yet tested on the storm runs.
"""


def with_delaware(text: str, f_nj: pd.DataFrame, fy_nj: pd.DataFrame, fe_nj: pd.DataFrame,
                  f: pd.DataFrame, fy: pd.DataFrame, fe: pd.DataFrame) -> str:
    """The NJ README plus Delaware: the intro, the join key, totals in the file table, NJ-only labels on the NJ
    sections, and a Delaware section at the end (claims review 2026-11-04: placed before the key columns it made
    every later NJ number read as pooled). The Delaware model checks are hard-coded from
    reports/storm_gauges_de_v2ap45mk45o_100m_m70_wind.md and reports/creek_tides_de.md (FINDINGS §69, §73): rewrite
    them when the Delaware model changes."""
    main = f[f.main_sample == 1]
    prone_m = main[main.n_storms_tide > 0]
    n_tides = fe.groupby(["event", "peak"]).ngroups
    chronic = "not yet run" if f.chronic.isna().all() else f"{int((f.low_crop.eq(1) & f.chronic.eq(1)).sum())}"
    main_nj = f_nj[f_nj.main_sample == 1]
    prone_nj = int((main_nj.n_storms_tide > 0).sum())
    hi, hi_nj = f[f.m_above_mhhw >= panel.MAX_H], f_nj[f_nj.m_above_mhhw >= panel.MAX_H]
    back_any, back_end = back_rate(fy, main.field_id)
    back_last = back_rate(fy, main.field_id, int(fy.year.max()))[0]
    y24 = fy[(fy.year == 2024) & fy.field_id.isin(main.field_id)]
    section = f"""## Delaware

The same tables for Delaware's bay-draining side, the C&D Canal to Lewes (New Castle, Kent and Sussex), stacked under
the NJ rows: `state` = `DE`. Fields are Delaware's own land-use map polygons farmed in 2012 (FirstMap, editions 2012,
2017, 2022, so the land-use columns are `lulc2017`, `lulc2022` instead of NJ's `lulc2015`, `lulc2020`), with Delaware CDL.
**Join on `field_key`** (`NJ-123`, `DE-45`): `field_id` restarts at 1 in each state. Column definitions: the key columns
above and `docs/` (`fields_README_DE.md`, `storm_panel_README_DE.md`).

- {len(f):,} fields (median {f.ha.median():.1f} ha against NJ's {f_nj.ha.median():.1f}); `main_sample = 1`: {len(main):,}, of which {len(prone_m):,}
  ({len(prone_m) / len(main):.0%}; {prone_m.ha.sum() / main.ha.sum():.0%} of the area) flood in at least one of the {n_tides} modelled storm tides at the
  10% line, against {prone_nj / len(main_nj):.0%} in NJ. Only {len(main) - len(prone_m)} Delaware main-sample fields never flood, so there is almost no
  never-flooded comparison group, and the 10 largest main-sample fields hold {main.ha.nlargest(10).sum() / main.ha.sum():.0%} of its area (NJ:
  {main_nj.ha.nlargest(10).sum() / main_nj.ha.sum():.0%}), so area-weighted Delaware results rest on about 10 fields. Of the {len(hi):,} fields at {panel.MAX_H} m or higher, {int((hi.n_storms_tide > 0).sum())} flood on a storm tide alone (NJ: {int((hi_nj.n_storms_tide > 0).sum())} of {len(hi_nj):,}).
  `low_crop` fields wet on ordinary high tides (`chronic = 1`): {chronic}. With the model errors below, the Delaware flood counts
  are probably too high near the lower-bay creek mouths; up the Leipsic, where most of the fields wet on ordinary high
  tides lie, the model's tide is unchecked (the model's creek is too coarse there to read the tide at the station), and up Blackbird
  Creek the direction of any error is unknown.
- **Exit flags in Delaware's main sample** (the NJ figures are in the key columns above): of `left_cropland` flags through
  2022, {back_any:.0f}% come back to at least half cropland by 2023 ({back_last:.0f}% by {fy.year.max()}), and {back_end:.0f}% are there in 2023.
  In 2024 (CDL's change) `left_cropland` is {100 * y24.left_cropland.mean():.0f}% and `main_changed` {100 * y24.main_changed.mean():.0f}%.
- Same storm tides, same flood rule, same wind data as NJ, on Delaware's own model (`de_v2ap45mk45o_100m`, current
  version: the Murderkill's channel deepened to match its Frederica gauge, and the storm surge fed in at the model's
  bay edge off Port Mahon cut to 70% of Ship John Shoal's, matched to the Bowers gauge).
- **Delaware's banks are different from NJ's dikes.** They are traced from a wetland map's diked / impounded outlines
  (much of each outline is marsh, not bank), and no tide gates or other water-control structures are modelled. Every
  field has `behind_levee` = False and `leveed_share` = 0 (the federal levee map has almost nothing in Delaware), and the
  `sandy_nodikes_*` columns are blank (no no-dikes Sandy run in Delaware).
- **The two states' models are not driven by one bay water level.** Each is tuned to the tide gauges on its own shore; where
  they meet in the bay off the Bowers - Port Mahon shore (39.0-39.2 N) their tidal ranges differ by about 0.11 m. Do not
  read a flood in NJ and one in Delaware as the same water. Within Delaware, the model's errors below differ by place.
- **Checks so far** (water levels in the creeks and bay, not water on fields: nothing yet checks Delaware's modelled
  water on fields). Over 8 calm days in May 2023, the modelled tide range at Woodland Beach and the Murderkill and
  Mispillion entrances is 0.98-1.06 of NOAA's published range, at St. Georges (canal) 1.21, and up Blackbird Creek
  (Taylors Bridge) 0.32. All four creek gauges (Odessa, Bowers, Frederica, Slaughter Beach) were used to tune the
  model (Frederica to set the Murderkill's depth), so none of them is an independent check. Over 7-14 storms per
  gauge, high tides are about right (within 0.05 m on average; the highest five of each storm window, the ones that
  reach fields, +0.07 m at Bowers and +0.09 m at Slaughter Beach), and so are low tides on the Murderkill (Bowers,
  Frederica), but low tides sit about 0.33-0.38 m too high at Odessa (Appoquinimink) and Slaughter Beach (Cedar
  Creek). So in the model water may drain off fields up those two creeks too slowly. In Irene (2011) the with-rain
  run's highest water at Frederica is about 0.7 m above the gauge's highest reading (Sandy, 2012: about 0.3 m), so the
  with-rain columns (`grow_rain`, `spring_rain`, `off_rain`, `sandy_rain_*`) up the Murderkill are likely too wet.
  Storm peaks: about right at Odessa and Frederica (+0.02 and +0.00 m on average), but about 0.15 m too high on
  average at Bowers and Slaughter Beach near the lower-bay mouths, up to +0.35 m in single storms (Sandy at Bowers).
  NJ's creek gauges average -0.09 to +0.11 m each over 7 recent storms. So the model may over-flood low Delaware fields
  near the lower bay in storms. Before 2017 only the Murderkill gauges have records: the 2010-14 storms are unchecked
  at Odessa and Slaughter Beach, and March 2010 everywhere.
- **A known input error, to be fixed:** the bay floor at the bay mouth off Cape May (east of about 75.0 W) is set flat
  at about sea level instead of its real depth in both states' models (probably where two depth datasets meet). Its
  effect on field flooding has not been measured yet.
- As in NJ, the model moves surface water only: no salt, groundwater or crop response, so "flooded" does not mean salt
  damage, and it records the peak depth, not how long water stays. Do not read the field flags as observed floods.
- **No Delaware estimates in this bundle:** `results/` is NJ only. A first internal look (on the previous Delaware model version) found flooded Delaware fields keeping *more*
  cropland than the comparison fields (fields that flood in other storms but not this one); unexplained, probably the
  comparison group (90% of main-sample fields flood, and the flood counts are probably high). Ask us before reading
  Delaware contrasts.
"""
    for a, b in (("## Which fields to use", "## Which fields to use (NJ; Delaware at the end)"),
                 ("## Key columns (`field_year.csv`)", "## Key columns (`field_year.csv`; definitions and the storm list for both states, other numbers NJ only)"),
                 ("## What we found", "## What we found (NJ only)"),
                 (f"field x year ({len(fy_nj):,} rows)", f"field x year ({len(fy_nj) + len(fy):,} rows: NJ {len(fy_nj):,} + DE {len(fy):,})"),
                 (f"| field ({len(f_nj):,}):", f"| field ({len(f_nj) + len(f):,}: NJ {len(f_nj):,} + DE {len(f):,}):"),
                 ("| field x storm tide it wets (", f"| field x storm tide it wets ({len(fe_nj) + len(fe):,} rows: NJ {len(fe_nj):,} + DE {len(fe):,}; "),
                 ("Join on `field_id` (and `year`; for `field_storm.csv`, `first_cdl_year` or `season_year`).",
                  "Join on `field_key` (and `year`; for `field_storm.csv`, `first_cdl_year` or `season_year`). Every table starts with\n"
                  "`state` (`NJ` / `DE`). Column definitions, the storm-tide cutoff and the storm list hold for both states;\n"
                  "the aerial-photo check spans both; every other number outside the Delaware section is NJ only."),
                 ("grown on it (USDA Cropland Data Layer, CDL). Public data plus our model runs.",
                  "grown on it (USDA Cropland Data Layer, CDL). Public data plus our model runs. Delaware's bay side is stacked\n"
                  "under it: see Delaware, at the end."),):
        assert a in text, a
        text = text.replace(a, b)
    return text + "\n" + section


#: Hand-written per release: what changed since the last push (the claims-reviewed details stay in docs/details.md).
CHANGES = """## What changed in this version (2026-11-12)

- **Dikes, new:** `data/field_dikes.csv`, `data/dike_systems.csv` and `docs/dikes_README.md` (NJ only).
- **Storm tides outside the planting season (July-February), new:** `results/storm_panel_off.md`, NJ.
- **Delaware rebuilt on the current Delaware model** (the Murderkill's channel deepened; the storm surge fed in at the
  model's lower-bay edge reduced). Fewer Delaware fields flood: 327 flood in at least one storm tide on tide alone,
  against 359 before; the Delaware main sample is now 122 fields (was 120). NJ rows are unchanged.
- **This README is now a short guide.** The full notes moved to `docs/details.md` (Delaware numbers and model checks
  updated there).
"""

#: docs/dikes_README.md (claims review 2026-11-12, items 5, 10, 15)
DIKES_DOC = """# Dike tables: columns (NJ only)

Model: the NJ flood model (`e3v2a30brm65_100m`, wind from HRRR), one month of ordinary tides (October 2024: no storm,
no rain), at today's sea level and +0.3, +0.6, +1.0 m. "Dikes" are the federal levee map's (USACE National Levee
Database) banks, with crests from elevation data (not surveyed) and assumed gate sizes. Flooded = water over 5 cm at
least once in the month.

## `field_dikes.csv` (one row per NJ field; join on `field_key`)

| column | meaning |
|---|---|
| `dike_system` | the levee-map system whose leveed area holds the field's centre point; blank = not inside one. **Blank does not mean no dike protects it:** a bank can keep water off ground outside the area drawn behind it (142 of the 466 dike-dependent fields farmed in 2020 are blank) |
| `farmed2020` | 1 if the field was still farmland on NJ's 2020 land-use map (the class tables count only these) |
| `dike_class` | see below; from the as-built and all-dikes-removed runs at the 10% line |
| `flooded_ha_first` | hectares of the field under water in the run and at the sea level that set its class |
| `first_flood_slr_m_dikes` | lowest sea-level rise (m) at which at least 10% of the field floods with dikes as built; blank = not by +1.0 m |
| `first_flood_slr_m_no_dikes` | the same with every levee-map crest lowered to about marsh level (0.9 m NAVD88) |
| `first_flood_slr_m_one_gap` | the same with one 100 m gap in every farm dike (not used in the class) |
| `share_<run>` | share of the field's 10 m pixels flooded in that run |
| `wetdays_<run>` | days wet in the month, averaged over all the field's pixels (dry ones count as 0): not "days the field was wet" |

`<run>` = `intact` (as built), `removed` (crests lowered), `breach_all_farm` (one gap per farm dike), then `_slr000`,
`_slr030`, `_slr060`, `_slr100` (sea-level rise in cm). `behind_levee` (at least half the field in a leveed area) is in
`fields.csv`.

`dike_class`, earliest threat first:
- `flooded today`: floods with the dikes as built, today.
- `dike-dependent today` / `+0.3 m` / ...: at that sea level it floods without the dikes but not with them. **It can
  still flood with the dikes at a higher level, and most do:** see `first_flood_slr_m_dikes`.
- `overtopped +L`: first floods at +L, even with the dikes (over them or round their ends), inside a leveed area.
- `exposed +L`: the same, outside any leveed area.
- `safe to +1.0 m`: dry in every run. `outside model`: the field lies mostly outside the model's area.

## `dike_systems.csv` (one row per dike system and sea level)

Each of 18 farm dike systems was opened alone at its outlet: a 100 m cut down to local low tide (MLLW), gate removed,
every other dike as built (a worst-case failure). Compared with the as-built run at the same sea level. Fields here are
those on NJ's 2020 land-use map whose centre point is in the leveed area, a slightly different field set from
`field_dikes.csv` (built on fields farmed in 2012), so counts differ: Middle Neck 98 here against 88 farmed-2020 fields
there, Gibbstown 58 against 51. The 13 other systems named in `field_dikes.csv` were not opened one at a time.

| column | meaning |
|---|---|
| `system`, `slr_cm` | system name; sea-level rise (cm) |
| `leveed_ha` | area of the system's leveed area |
| `leveed_wet_ha_built`, `leveed_wet_ha_opened` | ha of the leveed area flooded, as built and opened |
| `n_fields_2020`, `field_ha_2020` | farm fields inside, and their area |
| `field_wet_ha_built`, `field_wet_ha_opened` | ha of those fields flooded, as built and opened |
| `kept_off_ha` | opened minus built: the water the dike keeps off its fields. Small negatives (to -2 ha) mean no effect |
| `whole_field_ha_5`, `_10`, `_25`, `_50` | change in ha of whole fields counted flooded at a 5, 10, 25 or 50% line: swings a lot with the line |
| `neighbour_change_ha` | change in flooded ha on fields outside the bank, within 3 km (up to 88 ha, Locust Island at +0.3 m) |

**Do not sum all rows.** `Locust Island + Silver Lake` is the two opened together (they drain as one). Use either that
row or its two parts. With the joint row, the dikes keep about 302 ha off today, 306 at +0.3 m, 89 at +0.6 m, 22 at +1.0 m.

Known problems: Gibbstown has six outlets and was cut at one; in the as-built run bay water enters it through a swamp
side with no bank, and a 2004 regional planning report says its creek is not tidal above its gates, so its row and
its fields' classes are doubtful. Richard Wood's fields flood as built because the model dropped one of its bank
segments (aerial photos show marsh there). From +0.3 m most small systems are reached round bank ends or unbanked
sides; the elevation data show those routes open but cannot see gates or culverts. No repair costs per dike: a public
figure exists for 5 of the 18 systems, mostly for gates.
"""

CLASS_ORDER = ["flooded today", "dike-dependent today", "dike-dependent +0.3 m", "dike-dependent +0.6 m",
               "dike-dependent +1.0 m", "overtopped +0.3 m", "overtopped +0.6 m", "overtopped +1.0 m",
               "exposed +0.3 m", "exposed +0.6 m", "exposed +1.0 m", "safe to +1.0 m", "outside model"]  # fmt: skip


def short_readme(f: pd.DataFrame, fy: pd.DataFrame, fd: pd.DataFrame, ds: pd.DataFrame) -> str:
    """The top README: a short guide for someone opening the bundle cold (keyed, possibly stacked tables).
    Claims review 2026-11-12 applied (Delaware pooling, Cape May, the joint dike row, flooded ha beside field ha)."""
    ms = f[f.main_sample == 1].groupby("state").size()
    n_ms = " + ".join(f"{ms[s]:,} {s}" for s in ("NJ", "DE") if s in ms)
    yrs = f"{fy.year.min()}-{fy.year.max()}"
    d = fd.merge(f[["field_key", "ha"]], on="field_key")
    d = d[d.farmed2020 == 1]
    cls = d.groupby("dike_class").agg(fields=("field_key", "size"), ha=("ha", "sum"), wet=("flooded_ha_first", "sum"))
    cls = cls.reindex(CLASS_ORDER).dropna()
    cls_rows = "\n".join(f"| {c} | {int(r.fields):,} | {r.ha:,.0f} | {r.wet:,.0f} |" for c, r in cls.iterrows())
    big = d.loc[d[d.dike_class == "dike-dependent +1.0 m"].ha.idxmax()]
    joint = ds[~ds.system.isin(["Locust Island", "Silver Lake"])].groupby("slr_cm").kept_off_ha.sum()
    mn = ds[(ds.system == "Middle Neck") & (ds.slr_cm == 0)].kept_off_ha.iloc[0]
    de_main = f[(f.state == "DE") & (f.main_sample == 1)]
    de_note = (f"\n   **Delaware:** {int((de_main.n_storms_tide > 0).sum())} of its {len(de_main)} main-sample fields flood in some "
               "storm, so it has almost no never-flooded comparison group, and its flood counts are probably high near the\n"
               "   lower-bay creek mouths. Analyse NJ alone first, or keep the states apart (state x year effects at least)."
               ) if len(de_main) else ""  # fmt: skip
    states = "New Jersey (Salem, Cumberland, Gloucester)" + (" and Delaware (New Castle, Kent, Sussex)" if "DE" in ms else "")
    return f"""# Bayshore storm panel

Farm fields (land-use map polygons farmed in 2012, not farms) on the Delaware Bay side of {states}, {yrs}. For each
field and year: did a storm tide flood it in our computer flood model (SFINCS), and what was grown on it (USDA Cropland
Data Layer, CDL). For New Jersey, also what the farm dikes do for each field, today and with sea-level rise, on
ordinary tides (not storms). Public data plus our model runs; all flooding here is modelled, not observed.

## Start here

1. Open `data/field_year.csv` (one row per field per year) and join `data/fields.csv` on `field_key` (`NJ-123`,
   `DE-45`; `field_id` restarts in each state).
2. Keep `main_sample == 1` ({n_ms} fields): low ground (median height under 1.5 m above the usual high tide), mostly
   cropland in 2008-12, and not wet on ordinary high tides in the model.{de_note}
3. Storms: every storm tide of at least 1.68 m (NAVD88) at the Ship John Shoal gauge in the bay, 2008-2025 (18). Flood
   columns are 1 when the model puts more than 5 cm of water on at least 10% of the field. **0 means no modelled flood,
   not dry**: smaller storm tides were not modelled. `spring_tide`: flooded by a storm tide in March-June of that year
   (the season, not the twice-monthly "spring tide"). `off_tide`: by one the previous July-February (for 2008 only
   January-February 2008 is covered). `*_rain`: the same with the storm's own rain added; not a general rain-flood
   measure, and not checked against observations.
4. Land use is a share of the field each year: `share_corn`, `share_soybeans`, `share_hay`, `share_pasture`,
   `share_idle`, ..., and `cropland` (all crops, including hay and idle land).
5. Use year effects: CDL changed its method in 2024, with smaller jumps in 2011-13 and 2019.

```python
import pandas as pd
fy = pd.read_csv("data/field_year.csv", low_memory=False).merge(
    pd.read_csv("data/fields.csv", low_memory=False), on=["state", "field_key", "field_id"])
main = fy[fy.main_sample == 1]
```
```r
fy <- merge(read.csv("data/field_year.csv"), read.csv("data/fields.csv"), by = c("state", "field_key", "field_id"))
main <- subset(fy, main_sample == 1)
```

## Files

| file | one row per | what |
|---|---|---|
| `data/field_year.csv` | field x year | storm-tide flooding by season, crop shares, exit flags |
| `data/fields.csv` | field | state, county, area, ground height, soils, sample flags, Hurricane Sandy flooding; `fields.gpkg` = the polygons |
| `data/field_storm.csv` | field x storm tide that wets it | flooded share and depth, date of the peak |
| `data/field_dikes.csv` | NJ field | dike class, the dike system it sits in, flooding with and without dikes at 4 sea levels |
| `data/dike_systems.csv` | NJ dike system x sea level | water each system's dike keeps off its farm fields |
| `results/` | | NJ storm-tide results so far (descriptive): spring storms (`storm_panel.md`), July-February storms (`storm_panel_off.md`) |
| `docs/details.md` | | the full notes: sample rules, flag caveats, results, model checks. **Read before using a result.** |
| `docs/dikes_README.md` | | the dike tables' columns and known problems |
| `docs/*_README*.md` | | every column of the panel tables, per state |

## Dikes (NJ only)

One month of ordinary tides (October 2024: no storm, no rain) at today's sea level and +0.3, +0.6 and +1.0 m, run three
ways: dikes as built, every dike crest lowered to about marsh level, and one 100 m gap in every farm dike. Separately,
each of 18 farm dike systems was opened alone at its outlet (a 100 m cut to low-tide level, gate removed: a worst-case
failure) with every other dike as built.

**`field_dikes.csv`**: `dike_class` sums each field up. The level in the name (+0.3 m, ...) is the
lowest sea-level rise at which the field floods, with or without dikes, and the class describes that level only. There,
"dike-dependent" fields flood without the dikes but not with them; "overtopped" fields flood even with the dike (over
it or round its ends); "exposed" fields flood with no dike in the way. **Dike-dependent does not mean safe at higher
levels:** every "dike-dependent +0.3 m" field floods by +1.0 m with the dikes in place. For when a field floods with
the dikes, use `first_flood_slr_m_dikes` (blank = not by +1.0 m). On fields farmed in 2020, with the
whole fields' area and the area actually under water:

| dike_class | fields | ha (whole fields) | ha under water |
|---|---:|---:|---:|
{cls_rows}

A field counts at 10% wet, so whole-field hectares swing with that line: dike-dependent today is about 1,500 ha at a 5%
line and under 400 ha at 50%. Single large fields drive some rows: `{big.field_key}` ({big.ha:,.0f} ha) is
{big.ha / cls.loc["dike-dependent +1.0 m", "ha"]:.0%} of "dike-dependent +1.0 m" and sits right on the 10% line. Report the
area under water first.

**`dike_systems.csv`**, per system and sea level: `kept_off_ha` is the water the dike keeps off its farm fields.
**Do not sum all rows:** "Locust Island + Silver Lake" is those two opened together (they drain as one); use either it or
its two parts. With the joint row, the dikes keep about {joint[0]:,.0f} ha of water off farm fields today,
{joint[30]:,.0f} ha at +0.3 m, {joint[60]:,.0f} ha at +0.6 m and {joint[100]:,.0f} ha at +1.0 m: by +0.6 m most are
overtopped anyway. Middle Neck alone is {mn:,.0f} ha today ({mn / joint[0]:.0%}).

Limits: dikes are mapped from elevation data, not surveyed; gate sizes are assumed; ordinary tides only; no repair
costs per dike yet. Gibbstown and Richard Wood are doubtful, and a blank `dike_system` does not mean no dike: see
`docs/dikes_README.md`. Delaware has no dike runs.

## Before you test something

- **Hay and slow responses:** `share_hay`, `share_pasture` and `share_idle` are there every year, so a shift to hay one to
  three years after a flood can be built by lagging within `field_key`. `left_cropland` counts hay as cropland, so it
  cannot see such a shift, and CDL labels abandoned grass "Other Hay", so a move to hay can also be a field let go.
- **Exit flags are noisy:** of the `left_cropland` flags through 2022 on low NJ fields, 58% return to at least half
  cropland in some later year to 2023, and 39% are there in 2023 itself.
- **Floods are modelled:** in NJ a satellite check found the right places in part, but little field-by-field agreement;
  Delaware's modelled water on fields has not been checked.
- **A known input error, to be fixed:** the bay floor at the bay mouth off Cape May is set flat at about sea level
  instead of its real depth in both states' models. Its effect on field flooding has not been measured; these tables
  may change when it is fixed.
- **Compare within a state:** the two states' models are tuned to their own shores; where they meet in the bay their
  tide ranges differ by about 0.1 m.

## What we found so far

- NJ, spring storm tides: no clear change in crop mix and no extra exits, that season or the next. The intervals are
  wide and the flood map is noisy, so this is not evidence of no effect. One exception, unexplained and not stable:
  against never-flooded fields, next-season cropland is about 3 points lower. Details: `docs/details.md`,
  `results/storm_panel.md`.
- NJ, storm tides outside the planting season: no extra exits either. Lower soybean and cropland shares the first
  season show only against flood-prone fields, on thin groups, and not against never-flooded fields: not a finding
  (`results/storm_panel_off.md`).
- Same-season grass (hay + pasture + idle) was tested above; later seasons only inside a salt test not included here
  (up to three seasons; null).
- NJ, place rather than timing: among low crop fields under 0.5 m above the usual high tide, those mostly outside a
  leveed area were out of farming (under half cropland + pasture) in 2023 about 2.5 times as often as those behind one
  (20% against 8%). At 0.5-1.0 m it runs the other way (12% against 20%). It is a difference between places, not a
  response to a storm, and not tested in Delaware.
- Delaware: no estimates yet; ask us before reading Delaware contrasts.

{CHANGES}"""


def back_rate(fy: pd.DataFrame, ids, last: int = 2023) -> tuple[float, float]:
    """Of ``left_cropland`` flags through 2022 on these fields: % back at >= 50% cropland at some
    later year to ``last``, and % at >= 50% in 2023 itself."""
    d = fy[fy.field_id.isin(ids)]
    w = d.pivot(index="field_id", columns="year", values="cropland")
    fl = d[(d.left_cropland == 1) & (d.year <= 2022)]
    later = [(w.loc[r.field_id, [t for t in w.columns if r.year < t <= last]] >= panel.LEFT_THR).any() for r in fl.itertuples()]
    return 100 * np.mean(later), 100 * np.mean([w.loc[r.field_id, 2023] >= panel.LEFT_THR for r in fl.itertuples()])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=config.RELEASE_DIR)
    ap.add_argument("--tag", default="")
    ap.add_argument("--de-tag", default="", help="Delaware's sandy_panel_D / storm_panel_D build (docstring)")
    a = ap.parse_args()
    global SANDY, STORM
    out, tag = a.out, f"_{a.tag}" if a.tag else ""
    SANDY, STORM = SANDY.with_name(f"sandy_panel{tag}"), STORM.with_name(f"storm_panel{tag}")
    for d in ("data", "results/figs", "code", "docs"):
        (out / d).mkdir(parents=True, exist_ok=True)

    f, fy, fe = build(SANDY, STORM)
    tables = {"fields": f, "field_year": fy, "field_storm": fe}
    gpkg = gpd.read_file(SANDY / "fields.gpkg")
    de = None
    if a.de_tag:
        de_sandy, de_storm = SANDY.with_name(f"sandy_panel_{a.de_tag}"), STORM.with_name(f"storm_panel_{a.de_tag}")
        de = build(de_sandy, de_storm)
        tables = {k: stack(v, d) for (k, v), d in zip(tables.items(), de)}
        gpkg = stack(gpkg, gpd.read_file(de_sandy / "fields.gpkg"))
        note = DOC_NOTE + STACK_NOTE
    else:
        tables, gpkg = {k: keyed(v, "NJ") for k, v in tables.items()}, keyed(gpkg, "NJ")
    if de is not None:
        (out / "docs/fields_README_DE.md").write_text(note + (de_sandy / "README.md").read_text())
        (out / "docs/storm_panel_README_DE.md").write_text(note + (de_storm / "README.md").read_text().replace(" (once all 18 are in)", ""))
    for k, v in tables.items():
        v.to_csv(out / f"data/{k}.csv", index=False)
    gpd.GeoDataFrame(gpkg, geometry="geometry").to_file(out / "data/fields.gpkg", driver="GPKG")
    md = (config.REPORTS / f"storm_panel{tag}.md").read_text()
    (out / "results/storm_panel.md").write_text(md.replace(f"figs/storm_panel{tag}.png", "figs/storm_panel.png"))
    shutil.copy2(config.REPORTS / f"figs/storm_panel{tag}.png", out / "results/figs/storm_panel.png")
    shutil.copy2(STORM / "estimates.csv", out / "results/storm_panel_estimates.csv")
    off = config.REPORTS / f"storm_panel_off{tag}.md"  # FINDINGS §72 (plot_storm_panel.py off_season())
    if off.exists():
        (out / "results/storm_panel_off.md").write_text(off.read_text().replace(f"storm_panel{tag}.md", "storm_panel.md"))
        shutil.copy2(STORM / "estimates_off.csv", out / "results/storm_panel_off_estimates.csv")
    shutil.copy2(config.ROOT / "scripts/plot_storm_panel.py", out / "code/plot_storm_panel.py")
    shutil.copy2(config.ROOT / "agri_sfincs/panel.py", out / "code/panel.py")
    for src, name in ((SANDY, "fields"), (STORM, "storm_panel")):
        (out / f"docs/{name}_README.md").write_text(DOC_NOTE + (STACK_NOTE if de is not None else "")
                                                    + (src / "README.md").read_text().replace(" (once all 18 are in)", ""))
    shutil.copy2(STORM / "sensitivity.csv", out / "results/storm_panel_sensitivity.csv")
    text = readme(f, fy, fe, pd.read_csv(STORM / "estimates.csv"), pd.read_csv(STORM / "sensitivity.csv"))
    if de is not None:
        text = with_delaware(text, f, fy, fe, *de)
    text = text.replace("# Bayshore storm panel\n", "# Bayshore storm panel: full notes\n\n"
                        "Paths are from the bundle's top folder. The short guide is `README.md`.\n", 1)
    (out / "docs/details.md").write_text(text)
    fd, ds = dike_tables(f.field_id)
    fd.to_csv(out / "data/field_dikes.csv", index=False)
    ds.to_csv(out / "data/dike_systems.csv", index=False)
    (out / "docs/dikes_README.md").write_text(DIKES_DOC)
    (out / "README.md").write_text(short_readme(tables["fields"], tables["field_year"], fd, ds))
    n = {k: len(v) for k, v in tables.items()}
    print(f"wrote {out}: {n['fields']:,} fields, {n['field_year']:,} field-years, {n['field_storm']:,} field-storms")


if __name__ == "__main__":
    main()
