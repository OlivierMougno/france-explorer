"""Aggregate the 2021–2025 daily SIM2 values by exact LAMBX/LAMBY cell.

This script writes the non-spatial Parquet table and its metadata. It fails
closed on geometry: the currently available official reference shapefiles are
point layers with incomplete key coverage, so no cell polygons or GeoPackage
are fabricated.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq


PROJECT_ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = PROJECT_ROOT / "data" / "weather" / "raw"
OUTPUT_DIR = PROJECT_ROOT / "data" / "weather" / "processed"
YEARS = tuple(range(2021, 2026))
CELL_KEY_BASE = 100_000
INPUT_COLUMNS = ("LAMBX", "LAMBY", "DATE", "PRENEI", "PRELIQ", "SSI", "TSUP_H")
GRID_REFERENCE_STATUS = {
    "status": "blocked_geometry_not_created",
    "reference_layers_examined": [
        {
            "name": "SIM2.shp",
            "url": "https://meteofrance.s3.sbg.io.cloud.ovh.net/data/REF_CC/SIM/Shapefile/SIM2.shp",
            "geometry": "Point",
            "features": 8813,
            "crs_file": "SIM2.prj declares NTF Lambert II étendu, metre units",
            "key_coverage": "8813 of these point coordinates match the Parquet LAMBX/LAMBY pairs as stored",
            "note": "The shape coordinates are numerically in hectometres although the PRJ declares metres; no DBF attributes were supplied.",
        },
        {
            "name": "SHP_SIM_FRANCE.shp",
            "url": "https://meteofrance.s3.sbg.io.cloud.ovh.net/data/REF_CC/SIM/Shapefile/SHP_SIM_FRANCE.shp",
            "geometry": "Point",
            "features": 8981,
            "crs_file": "No PRJ sidecar; geometry matches lat_dg/lon_dg, likely WGS84 but not formally declared",
            "key_coverage": "8981 exact LAMBX/LAMBY matches; 911 Parquet cells are absent",
        },
    ],
    "reason": "Neither examined layer provides polygons for all 9892 Parquet cells. A GeoPackage is not generated until an authoritative complete geometry source is confirmed.",
}


def year_path(year: int) -> Path:
    return RAW_DIR / f"QUOT_SIM2_{year}.parquet"


def _column(batch: pa.RecordBatch, name: str) -> np.ndarray:
    return batch.column(batch.schema.get_field_index(name)).to_numpy(zero_copy_only=False)


def _cell_codes(lambx: np.ndarray, lamby: np.ndarray) -> np.ndarray:
    rounded_x = np.rint(lambx)
    if not np.all(np.isfinite(lambx)) or not np.array_equal(lambx, rounded_x):
        raise ValueError("LAMBX contient une valeur absente ou non entière en hectomètres")
    y = np.asarray(lamby, dtype=np.int64)
    if np.any(y < 0) or np.any(y >= CELL_KEY_BASE):
        raise ValueError("LAMBY hors de la plage de codage de clé vérifiée")
    return rounded_x.astype(np.int64) * CELL_KEY_BASE + y


def _source_grid(first_path: Path) -> np.ndarray:
    table = pq.read_table(first_path, columns=["LAMBX", "LAMBY"])
    lambx = table["LAMBX"].combine_chunks().to_numpy(zero_copy_only=False)
    lamby = table["LAMBY"].combine_chunks().to_numpy(zero_copy_only=False)
    keys = np.unique(_cell_codes(lambx, lamby))
    if len(keys) != 9_892:
        raise ValueError(f"Nombre inattendu de mailles dans {first_path.name}: {len(keys)} (attendu: 9892)")
    return keys


def _coordinates_from_keys(keys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    lambx = keys // CELL_KEY_BASE
    lamby = keys % CELL_KEY_BASE
    return lambx.astype(np.float64), lamby.astype(np.int64)


def _manual_sample_check(
    grid_keys: np.ndarray,
    liquid_by_year: np.ndarray,
    solid_by_year: np.ndarray,
    radiation_by_year: np.ndarray,
    temperature_by_year: np.ndarray,
) -> list[dict[str, Any]]:
    # Include the 2024 extreme-precipitation cell and two deterministic grid ends.
    candidate_keys = [int(grid_keys[0]), 7400 * CELL_KEY_BASE + 19610, int(grid_keys[-1])]
    samples = list(dict.fromkeys(candidate_keys))
    checks: list[dict[str, Any]] = []
    for key in samples:
        cell_index = int(np.searchsorted(grid_keys, key))
        if cell_index >= len(grid_keys) or int(grid_keys[cell_index]) != key:
            raise ValueError(f"Maille de contrôle absente de la grille source: {key}")
        lambx, lamby = key // CELL_KEY_BASE, key % CELL_KEY_BASE
        annual_liquid: list[float] = []
        annual_solid: list[float] = []
        annual_s: list[float] = []
        max_t: list[float] = []
        day_counts: list[int] = []
        for year_index, year in enumerate(YEARS):
            table = pq.read_table(
                year_path(year),
                columns=["PRENEI", "PRELIQ", "SSI", "TSUP_H"],
                filters=[("LAMBX", "=", float(lambx)), ("LAMBY", "=", int(lamby))],
            )
            if table.num_rows not in (365, 366):
                raise ValueError(f"Maille {lambx}/{lamby}: {year} contient {table.num_rows} lignes")
            solid = table["PRENEI"].to_numpy(zero_copy_only=False)
            liquid = table["PRELIQ"].to_numpy(zero_copy_only=False)
            solar = table["SSI"].to_numpy(zero_copy_only=False)
            temp = table["TSUP_H"].to_numpy(zero_copy_only=False)
            liquid_sum = float(np.sum(liquid, dtype=np.float64))
            solid_sum = float(np.sum(solid, dtype=np.float64))
            s_sum = float(np.sum(solar, dtype=np.float64) * 0.01)
            t_max = float(np.max(temp))
            annual_liquid.append(liquid_sum)
            annual_solid.append(solid_sum)
            annual_s.append(s_sum)
            max_t.append(t_max)
            day_counts.append(table.num_rows)
            if not np.isclose(liquid_sum, liquid_by_year[year_index, cell_index], rtol=0, atol=1e-8):
                raise AssertionError(f"Contrôle manuel précipitations liquides incorrect pour {lambx}/{lamby}/{year}")
            if not np.isclose(solid_sum, solid_by_year[year_index, cell_index], rtol=0, atol=1e-8):
                raise AssertionError(f"Contrôle manuel précipitations solides incorrect pour {lambx}/{lamby}/{year}")
            if not np.isclose(s_sum, radiation_by_year[year_index, cell_index], rtol=0, atol=1e-8):
                raise AssertionError(f"Contrôle manuel rayonnement incorrect pour {lambx}/{lamby}/{year}")
            if not np.isclose(t_max, temperature_by_year[year_index, cell_index], rtol=0, atol=1e-12):
                raise AssertionError(f"Contrôle manuel température incorrect pour {lambx}/{lamby}/{year}")
        checks.append({
            "LAMBX_hm": int(lambx),
            "LAMBY_hm": int(lamby),
            "daily_rows_by_year": dict(zip(YEARS, day_counts)),
            "five_annual_liquid_precipitation_sums_mm": annual_liquid,
            "five_annual_solid_precipitation_sums_mm": annual_solid,
            "five_annual_solar_sums_MJ_m2": annual_s,
            "five_annual_temperature_maxima_C": max_t,
            "final_liquid_precipitation_mean_mm_per_year": float(np.mean(annual_liquid)),
            "final_solid_precipitation_mean_mm_per_year": float(np.mean(annual_solid)),
            "final_solar_mean_MJ_m2_per_year": float(np.mean(annual_s)),
            "final_temperature_max_C": float(np.max(max_t)),
            "comparison": "independent filtered Parquet reads match batch aggregation",
        })
    return checks


def process() -> dict[str, Any]:
    paths = {year: year_path(year) for year in YEARS}
    missing = [str(path) for path in paths.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError("Fichiers Parquet absents: " + ", ".join(missing))

    reference_schema = pq.ParquetFile(paths[YEARS[0]]).schema_arrow
    grid_keys = _source_grid(paths[YEARS[0]])
    cell_count = len(grid_keys)
    annual_liquid = np.zeros((len(YEARS), cell_count), dtype=np.float64)
    annual_solid = np.zeros_like(annual_liquid)
    annual_solar = np.zeros_like(annual_liquid)
    annual_temp_max = np.full_like(annual_liquid, -np.inf)
    source_years: list[dict[str, Any]] = []
    global_extrema: dict[str, dict[str, Any]] = {}

    for year_index, year in enumerate(YEARS):
        path = paths[year]
        parquet = pq.ParquetFile(path)
        if parquet.schema_arrow != reference_schema:
            raise ValueError(f"Schéma différent pour {path.name}")
        expected_days = 366 if year % 4 == 0 else 365
        seen_pairs = np.zeros(expected_days * cell_count, dtype=np.bool_)
        day_rows = np.zeros(expected_days, dtype=np.int32)
        source_rows = 0
        variable_min = {name: np.inf for name in ("PRENEI", "PRELIQ", "SSI", "TSUP_H")}
        variable_max = {name: -np.inf for name in ("PRENEI", "PRELIQ", "SSI", "TSUP_H")}
        variable_nonfinite = Counter()
        variable_negative = Counter()
        extreme_values: dict[str, dict[str, Any]] = {}
        year_start = np.datetime64(f"{year}-01-01", "D")

        for batch in parquet.iter_batches(columns=list(INPUT_COLUMNS), batch_size=100_000):
            source_rows += batch.num_rows
            if any(batch.column(batch.schema.get_field_index(name)).null_count for name in INPUT_COLUMNS):
                raise ValueError(f"Valeur nulle dans une colonne nécessaire au calcul en {year}")
            lambx = _column(batch, "LAMBX").astype(np.float64, copy=False)
            lamby = _column(batch, "LAMBY").astype(np.int64, copy=False)
            codes = _cell_codes(lambx, lamby)
            cell_ids = np.searchsorted(grid_keys, codes)
            if np.any(cell_ids >= cell_count) or not np.array_equal(grid_keys[cell_ids], codes):
                raise ValueError(f"La grille de {year} diffère de la grille 2021")

            dates = _column(batch, "DATE").astype("datetime64[D]")
            day_ids = (dates - year_start).astype("timedelta64[D]").astype(np.int64)
            if np.any(day_ids < 0) or np.any(day_ids >= expected_days):
                raise ValueError(f"Dates hors de l’année {year} dans {path.name}")
            day_rows += np.bincount(day_ids, minlength=expected_days).astype(np.int32)
            flat_ids = day_ids * cell_count + cell_ids
            if len(np.unique(flat_ids)) != len(flat_ids) or seen_pairs[flat_ids].any():
                raise ValueError(f"Doublon date-maille détecté dans {path.name}")
            seen_pairs[flat_ids] = True

            values = {name: _column(batch, name).astype(np.float64, copy=False)
                      for name in ("PRENEI", "PRELIQ", "SSI", "TSUP_H")}
            for name, array in values.items():
                nonfinite = ~np.isfinite(array)
                variable_nonfinite[name] += int(nonfinite.sum())
                if nonfinite.any():
                    raise ValueError(f"Valeur NaN/inf détectée dans {name}, année {year}")
                variable_min[name] = min(variable_min[name], float(array.min()))
                variable_max[name] = max(variable_max[name], float(array.max()))
                variable_negative[name] += int((array < 0).sum())
                if array.size:
                    local_max = int(np.argmax(array))
                    if name not in extreme_values or array[local_max] > extreme_values[name]["value"]:
                        extreme_values[name] = {
                            "value": float(array[local_max]),
                            "date": str(dates[local_max]),
                            "LAMBX_hm": int(round(lambx[local_max])),
                            "LAMBY_hm": int(lamby[local_max]),
                        }

            if np.any(values["PRELIQ"] < 0) or np.any(values["PRENEI"] < 0) or np.any(values["SSI"] < 0):
                raise ValueError(f"Précipitation ou rayonnement négatif dans {year}")
            annual_liquid[year_index] += np.bincount(cell_ids, weights=values["PRELIQ"], minlength=cell_count)
            annual_solid[year_index] += np.bincount(cell_ids, weights=values["PRENEI"], minlength=cell_count)
            annual_solar[year_index] += np.bincount(cell_ids, weights=values["SSI"], minlength=cell_count) * 0.01
            np.maximum.at(annual_temp_max[year_index], cell_ids, values["TSUP_H"])

        expected_rows = expected_days * cell_count
        if source_rows != expected_rows or not seen_pairs.all() or not np.all(day_rows == cell_count):
            raise ValueError(
                f"Complétude incorrecte en {year}: lignes={source_rows}/{expected_rows}, "
                f"dates complètes={(day_rows == cell_count).sum()}/{expected_days}, "
                f"couples date-maille={seen_pairs.sum()}/{expected_rows}"
            )
        source_years.append({
            "year": year,
            "file": path.relative_to(PROJECT_ROOT).as_posix(),
            "size_bytes": path.stat().st_size,
            "rows": source_rows,
            "dates": expected_days,
            "grid_cells": cell_count,
            "row_groups": parquet.metadata.num_row_groups,
            "variable_min": variable_min,
            "variable_max": variable_max,
            "nonfinite_counts": dict(variable_nonfinite),
            "negative_counts": dict(variable_negative),
            "extrema": extreme_values,
        })

    liquid_mean = annual_liquid.mean(axis=0)
    solid_mean = annual_solid.mean(axis=0)
    solar_mean = annual_solar.mean(axis=0)
    temperature_max = annual_temp_max.max(axis=0)
    if not (np.isfinite(liquid_mean).all() and np.isfinite(solid_mean).all() and np.isfinite(solar_mean).all() and np.isfinite(temperature_max).all()):
        raise ValueError("Indicateur final manquant ou non fini")

    manual_checks = _manual_sample_check(
        grid_keys, annual_liquid, annual_solid, annual_solar, annual_temp_max,
    )
    lambx, lamby = _coordinates_from_keys(grid_keys)
    table = pa.table({
        "LAMBX_hm": pa.array(lambx, type=pa.float64()),
        "LAMBY_hm": pa.array(lamby, type=pa.int64()),
        "precipitation_liquid_mean_annual_mm": pa.array(liquid_mean, type=pa.float64()),
        "precipitation_solid_mean_annual_mm": pa.array(solid_mean, type=pa.float64()),
        "solar_radiation_mean_annual_MJ_m2": pa.array(solar_mean, type=pa.float64()),
        "temperature_max_2021_2025_C": pa.array(temperature_max, type=pa.float64()),
    }).replace_schema_metadata({
        b"source": b"Meteo-France SIM2 QUOT",
        b"period": b"2021-2025",
        b"precipitation_liquid_mean_annual_mm": b"mean over five yearly sums of PRELIQ (mm)",
        b"precipitation_solid_mean_annual_mm": b"mean over five yearly sums of PRENEI (mm)",
        b"solar_radiation_mean_annual_MJ_m2": b"mean over five yearly sums of SSI * 0.01 (MJ/m2)",
        b"temperature_max_2021_2025_C": b"maximum of TSUP_H over all dates 2021-2025 (degC)",
        b"geometry": b"none; join by LAMBX_hm/LAMBY_hm; geometry pending official complete grid",
    })

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    metrics_path = OUTPUT_DIR / "climate_metrics_2021_2025.parquet"
    pq.write_table(table, metrics_path, compression="zstd", use_dictionary=False)

    metric_stats = {
        name: {
            "min": float(values.min()),
            "max": float(values.max()),
            "mean": float(values.mean()),
            "unit": unit,
        }
        for name, values, unit in (
            ("precipitation_liquid_mean_annual_mm", liquid_mean, "mm/an"),
            ("precipitation_solid_mean_annual_mm", solid_mean, "mm/an"),
            ("solar_radiation_mean_annual_MJ_m2", solar_mean, "MJ/m²/an"),
            ("temperature_max_2021_2025_C", temperature_max, "°C"),
        )
    }
    metadata = {
        "source": "Météo-France, données quotidiennes SIM2 (Safran-Isba)",
        "source_attribution": "Source : Météo-France",
        "licence": "Licence Ouverte / Open Licence 2.0",
        "period": {"start": "2021-01-01", "end": "2025-12-31", "years": list(YEARS)},
        "source_files": source_years,
        "schema": {
            "columns": list(reference_schema.names),
            "types": {field.name: str(field.type) for field in reference_schema},
            "schemas_identical": True,
        },
        "grid": {
            "cell_count": cell_count,
            "key": ["LAMBX_hm", "LAMBY_hm"],
            "source_coordinate_system": "Lambert II étendu, hectomètres (official SIM parameter documentation)",
            "source_coordinate_epsg": "EPSG:27572, pending cross-check against the authoritative grid sidecar",
            "same_coordinate_set_all_years": True,
            "daily_rows_per_cell": "exactly one for each calendar date in each year",
        },
        "indicators": {
            "precipitation_liquid_mean_annual_mm": {
                "unit": "mm/an",
                "formula": "mean_y(sum_d(PRELIQ)) for y=2021..2025",
                "source_column": "PRELIQ",
                "scale_factor": 1,
                "precision": "float64 accumulation of source doubles",
            },
            "precipitation_solid_mean_annual_mm": {
                "unit": "mm/an",
                "formula": "mean_y(sum_d(PRENEI)) for y=2021..2025",
                "source_column": "PRENEI",
                "scale_factor": 1,
                "precision": "float64 accumulation of source doubles",
            },
            "solar_radiation_mean_annual_MJ_m2": {
                "unit": "MJ/m²/an",
                "formula": "mean_y(sum_d(SSI) * 0.01) for y=2021..2025",
                "source_column": "SSI",
                "source_unit": "J/cm²/day",
                "conversion_factor": 0.01,
                "precision": "float64 accumulation of source doubles",
            },
            "temperature_max_2021_2025_C": {
                "unit": "°C",
                "formula": "max over all TSUP_H records from 2021-01-01 through 2025-12-31",
                "source_column": "TSUP_H",
                "scale_factor": 1,
            },
        },
        "statistics": metric_stats,
        "quality_checks": {
            "rows_total": int(sum(year["rows"] for year in source_years)),
            "unique_cells": cell_count,
            "all_9892_cells_present": cell_count == 9892,
            "each_cell_has_all_five_years": True,
            "each_cell_has_one_row_per_day": True,
            "source_nulls_in_target_columns": 0,
            "source_nonfinite_in_target_columns": 0,
            "negative_precipitation_or_radiation_values": 0,
            "manual_sample_checks": manual_checks,
            "extreme_values_retained": True,
            "precipitation_split": {
                "liquid_column": "precipitation_liquid_mean_annual_mm",
                "solid_column": "precipitation_solid_mean_annual_mm",
                "source_columns": {"liquid": "PRELIQ", "solid": "PRENEI"},
                "note": "Liquid and solid precipitation are aggregated independently; no combined column is produced.",
            },
        },
        "geometry": GRID_REFERENCE_STATUS,
        "outputs": {
            "metrics_parquet": metrics_path.relative_to(PROJECT_ROOT).as_posix(),
            "geopackage": None,
            "geopackage_reason": GRID_REFERENCE_STATUS["reason"],
        },
        "processed_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    metadata_path = OUTPUT_DIR / "metadata.json"
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"Métriques écrites : {metrics_path}")
    print(f"Métadonnées écrites : {metadata_path}")
    print(f"Mailles : {cell_count}; lignes sources : {metadata['quality_checks']['rows_total']}")
    print("GeoPackage non créé : géométrie officielle complète non établie.")
    return metadata


if __name__ == "__main__":
    process()
