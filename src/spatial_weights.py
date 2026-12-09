"""Spatial downscaling & aggregation weights: grid cells -> districts -> states.

Handles:
1. Exact equal-area (EPSG:6933) polygon intersection between native weather grid squares
   and geoBoundaries ADM2 districts / ADM1 states.
2. Coastline handling: ocean/sea area outside land polygons receives 0 weight so sea grid
   cells do not bias coastal districts such as Visakhapatnam (Vizag).
3. Small & hilly districts: when a district is smaller than a single 0.25° cell (e.g.
   New Delhi, Central Delhi, Shahdara) or has < 2 overlapping cells, falls back to
   inverse-distance weighting (IDW) over the 4 nearest land-valid grid centers and flags
   spatial resolution / orographic (elevation) trust caveats.
4. Optional population-weighted state aggregation for electricity demand modeling.
"""

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import box

from config import BOUNDARIES_DIR


def build_spatial_crosswalk() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Compute grid-to-region spatial weights and district-to-state population weights."""
    states = gpd.read_file(BOUNDARIES_DIR / "states_adm1.geojson")
    districts = gpd.read_file(BOUNDARIES_DIR / "districts_adm2.geojson")
    grid_df = pd.read_parquet(BOUNDARIES_DIR / "grid_cells.parquet")

    # Build grid-cell square polygons in WGS84
    cell_geoms = [
        box(r.lon - r.grid_res_deg / 2.0, r.lat - r.grid_res_deg / 2.0,
            r.lon + r.grid_res_deg / 2.0, r.lat + r.grid_res_deg / 2.0)
        for r in grid_df.itertuples()
    ]
    grid_gdf = gpd.GeoDataFrame(grid_df, geometry=cell_geoms, crs="EPSG:4326")

    # Project everything to equal-area CRS (EPSG:6933) for accurate km^2 area overlap
    grid_eq = grid_gdf.to_crs("EPSG:6933")
    dist_eq = districts.to_crs("EPSG:6933")
    state_eq = states.to_crs("EPSG:6933")

    # Prefer land cells when available for coastline protection
    land_grid_eq = grid_eq[grid_eq["is_land_cell"]].copy()
    land_centers = land_grid_eq.geometry.centroid

    weight_rows = []

    def compute_weights_for_gdf(regions_eq: gpd.GeoDataFrame, level: str):
        for r in regions_eq.itertuples():
            region_id = r.region_id
            region_name = r.district_name if level == "district" else r.state_name
            state_name = r.state_name
            is_coastal = bool(getattr(r, "is_coastal", state_name == "Andhra Pradesh"))
            is_hilly = bool(getattr(r, "is_hilly", state_name == "Sikkim"))
            area_km2 = float(r.area_km2)

            # Use 0.25° grid cells where they cover the region (Vizag, Sikkim, Delhi), else 0.50°
            candidates = grid_eq[grid_eq.geometry.intersects(r.geometry)].copy()
            if (candidates["grid_res_deg"] == 0.25).sum() >= 1 and (
                state_name in ("Sikkim", "Delhi") or region_name == "Visakhapatnam"
            ):
                candidates = candidates[candidates["grid_res_deg"] == 0.25].copy()
            elif level == "state" and state_name == "Andhra Pradesh":
                # Use uniform 0.50° grid for state-wide AP area weighting to avoid double-counting Vizag's nested 0.25° box
                candidates = candidates[candidates["grid_res_deg"] == 0.50].copy()

            # Compute exact land-only overlap area (clips out Bay of Bengal ocean area automatically!)
            candidates["overlap_area"] = candidates.geometry.intersection(r.geometry).area
            candidates = candidates[candidates["overlap_area"] > 0].copy()

            # Coastline safeguard: if land cells exist in candidates, down-weight or exclude pure-ocean centers
            if is_coastal and candidates["is_land_cell"].any():
                land_overlap_share = candidates.loc[candidates["is_land_cell"], "overlap_area"].sum() / candidates["overlap_area"].sum()
                if land_overlap_share >= 0.5:
                    candidates = candidates[candidates["is_land_cell"]].copy()

            # Small-district IDW fallback when district < 300 km^2 or fewer than 2 cells overlap
            if len(candidates) < 2 or area_km2 < 300.0:
                centroid = r.geometry.centroid
                dists_m = land_centers.distance(centroid)
                nearest_idx = dists_m.nsmallest(4).index
                nearest = land_grid_eq.loc[nearest_idx].copy()
                d_km = (dists_m.loc[nearest_idx] / 1000.0).clip(lower=1.0)
                inv_d2 = 1.0 / (d_km ** 2)
                w = inv_d2 / inv_d2.sum()
                method = "small_district_idw_4nn"
                trust_note = (
                    f"Sub-grid district ({area_km2:.0f} km² < 1 grid cell); 4-nearest land-cell IDW applied."
                )
                if is_hilly:
                    trust_note += " Steep Himalayan terrain: 0.25° elevation smoothing caveat."
                for (_, cell), wt, dk in zip(nearest.iterrows(), w, d_km):
                    weight_rows.append(
                        {
                            "region_id": region_id,
                            "region_name": region_name,
                            "state_name": state_name,
                            "region_level": level,
                            "grid_id": cell["grid_id"],
                            "weight": float(wt),
                            "aggregation_method": method,
                            "is_coastal": is_coastal,
                            "is_hilly": is_hilly,
                            "area_km2": area_km2,
                            "mean_cell_dist_km": float(dk),
                            "spatial_trust_note": trust_note,
                        }
                    )
            else:
                total_overlap = candidates["overlap_area"].sum()
                method = "land_area_weighted_intersection"
                notes = []
                if is_coastal:
                    notes.append("Coastal land-mask applied (pure ocean grid centers excluded).")
                if is_hilly:
                    notes.append("Hilly/Himalayan orography: 0.25° cell represents valley-to-ridge mean.")
                trust_note = " ".join(notes) if notes else "Standard equal-area grid intersection."
                for _, cell in candidates.iterrows():
                    weight_rows.append(
                        {
                            "region_id": region_id,
                            "region_name": region_name,
                            "state_name": state_name,
                            "region_level": level,
                            "grid_id": cell["grid_id"],
                            "weight": float(cell["overlap_area"] / total_overlap),
                            "aggregation_method": method,
                            "is_coastal": is_coastal,
                            "is_hilly": is_hilly,
                            "area_km2": area_km2,
                            "mean_cell_dist_km": 0.0,
                            "spatial_trust_note": trust_note,
                        }
                    )

    compute_weights_for_gdf(dist_eq, "district")
    compute_weights_for_gdf(state_eq, "state")

    weights_df = pd.DataFrame(weight_rows)

    # Verify every region's weights sum to 1.0
    sums = weights_df.groupby("region_id")["weight"].sum()
    assert np.allclose(sums.values, 1.0, atol=1e-6), f"Weight sum error: {sums}"

    # Build district-to-state population weights for demand-oriented state aggregation
    pop_df = districts[["region_id", "district_name", "state_name", "population_k", "area_km2"]].copy()
    pop_df["state_region_id"] = pop_df["state_name"].str.upper().str.replace(" ", "_", regex=False)
    pop_df["pop_weight"] = pop_df.groupby("state_name")["population_k"].transform(lambda s: s / s.sum())

    weights_df.to_parquet(BOUNDARIES_DIR / "spatial_weights.parquet", index=False)
    pop_df.to_parquet(BOUNDARIES_DIR / "district_population_weights.parquet", index=False)
    print(
        f"[Spatial] Built {len(weights_df):,} grid-region links covering "
        f"{weights_df[weights_df['region_level']=='district']['region_id'].nunique()} districts and "
        f"{weights_df[weights_df['region_level']=='state']['region_id'].nunique()} states."
    )
    return weights_df, pop_df


if __name__ == "__main__":
    build_spatial_crosswalk()
