"""Splink linker with input validation for GeoSplink comparisons."""

import inspect
import logging
from collections.abc import Sequence

import duckdb
from splink import DuckDBAPI as SplinkDuckDBAPI
from splink import Linker as SplinkLinker
from splink import SettingsCreator
from splink.internals.comparison_library import CustomComparison

from geosplink import geo_comparison_level_library as levels
from geosplink.geo_comparison_library import (
    GeoDistance,
    GeoJaccard,
    GeoOverlap,
    GeoSizeRatio,
)

_GEO_COMPARISONS = (GeoOverlap, GeoJaccard, GeoSizeRatio, GeoDistance)
_GEO_LEVELS = (
    levels.GeoNullLevel,
    levels.GeoExactOverlapLevel,
    levels.GeoAnyOverlapLevel,
    levels.GeoOverlapLevel,
    levels.GeoJaccardLevel,
    levels.GeoSizeExactLevel,
    levels.GeoSizeRatioLevel,
    levels.GeoDistanceExactLevel,
    levels.GeoDistanceLevel,
)
_BBOX_SUFFIXES = ("minx", "miny", "maxx", "maxy")
_NUMERIC_TYPES = {
    "tinyint",
    "smallint",
    "integer",
    "bigint",
    "hugeint",
    "utinyint",
    "usmallint",
    "uinteger",
    "ubigint",
    "uhugeint",
    "float",
    "double",
    "decimal",
}
_SPLINK_5 = "db_api" not in inspect.signature(SplinkLinker.__init__).parameters
_DB_API_UNSET = object()
_LOG_LEVEL_UNSET = object()
_ARG_UNSET = object()


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class Linker(SplinkLinker):
    """Splink Linker that validates input data used by GeoSplink creators."""

    def __init__(
        self,
        input_table_or_tables,
        settings,
        db_api=_DB_API_UNSET,
        *args,
        set_up_basic_logging=_ARG_UNSET,
        input_table_aliases=_ARG_UNSET,
        validate_settings=_ARG_UNSET,
        log_level=_LOG_LEVEL_UNSET,
    ):
        v5_positional = (
            _SPLINK_5 and db_api is not _DB_API_UNSET and not hasattr(db_api, "register")
        )
        names = (
            ("validate_settings",)
            if v5_positional
            else ("set_up_basic_logging", "input_table_aliases", "validate_settings")
        )
        values = {
            "set_up_basic_logging": set_up_basic_logging,
            "input_table_aliases": input_table_aliases,
            "validate_settings": validate_settings,
        }
        if len(args) > len(names):
            raise TypeError("too many positional arguments")
        for name, value in zip(names, args):
            if values[name] is not _ARG_UNSET:
                raise TypeError(f"{name} was provided more than once")
            values[name] = value
        set_up_basic_logging = values["set_up_basic_logging"]
        input_table_aliases = values["input_table_aliases"]
        validate_settings = values["validate_settings"]
        if set_up_basic_logging is _ARG_UNSET:
            set_up_basic_logging = True
        if input_table_aliases is _ARG_UNSET:
            input_table_aliases = None
        if validate_settings is _ARG_UNSET:
            validate_settings = True

        self._geo_requirements = {}
        if isinstance(settings, SettingsCreator):
            for comparison in settings.comparisons:
                if isinstance(comparison, _GEO_COMPARISONS + (CustomComparison,)):
                    for level in comparison.create_comparison_levels():
                        if isinstance(level, _GEO_LEVELS):
                            prefixes = self._geo_requirements.setdefault(
                                level._col_name, set()
                            )
                            prefix = getattr(level, "bbox_prefix", None)
                            if prefix is not None:
                                prefixes.add(prefix)

        if _SPLINK_5:
            if db_api is _DB_API_UNSET:
                db_api = None
            elif not hasattr(db_api, "register"):
                if log_level is not _LOG_LEVEL_UNSET:
                    raise TypeError("log_level was provided more than once")
                log_level, db_api = db_api, None
            input_table_or_tables = self._register_v5_inputs(
                input_table_or_tables, db_api, input_table_aliases
            )
            if log_level is _LOG_LEVEL_UNSET:
                log_level = logging.INFO if set_up_basic_logging else None
            super().__init__(
                input_table_or_tables,
                settings,
                log_level=log_level,
                validate_settings=validate_settings,
            )
        else:
            if db_api is _DB_API_UNSET or db_api is None:
                raise TypeError("db_api is required when using Splink 4")
            super().__init__(
                input_table_or_tables,
                settings,
                db_api,
                set_up_basic_logging=set_up_basic_logging,
                input_table_aliases=input_table_aliases,
                validate_settings=validate_settings,
            )

    @staticmethod
    def _register_v5_inputs(input_tables, db_api, input_table_aliases):
        from splink.internals.splink_dataframe import SplinkDataFrame

        is_single_table = isinstance(
            input_tables, (SplinkDataFrame, str, bytes)
        ) or not isinstance(
            input_tables, Sequence
        )
        tables = [input_tables] if is_single_table else list(input_tables)
        if isinstance(input_table_aliases, str):
            input_table_aliases = [input_table_aliases]
        if input_table_aliases is not None and len(input_table_aliases) != len(tables):
            raise ValueError("input_table_aliases must match the number of input tables")

        existing_tables = [
            table for table in tables if isinstance(table, SplinkDataFrame)
        ]
        if db_api is None and existing_tables:
            db_api = existing_tables[0].db_api
        if db_api is None:
            raise TypeError(
                "Splink 5 inputs must be registered with a DuckDBAPI before "
                "constructing Linker"
            )

        registered_tables = []
        for i, table in enumerate(tables):
            alias = (
                input_table_aliases[i]
                if input_table_aliases is not None
                else None
            )
            if isinstance(table, SplinkDataFrame):
                if alias is not None:
                    table.dataset_display_name = alias
                registered_tables.append(table)
            else:
                kwargs = {"dataset_display_name": alias} if alias is not None else {}
                registered_tables.append(db_api.register(table, **kwargs))

        return registered_tables[0] if is_single_table else registered_tables

    def _validate_input_dfs(self):
        super()._validate_input_dfs()
        if not self._geo_requirements:
            return
        if not isinstance(self._db_api, SplinkDuckDBAPI):
            raise TypeError("GeoSplink input validation requires a DuckDB backend")

        errors = []
        for alias, table in self._input_tables_dict.items():
            relation = table.as_duckdbpyrelation()
            columns = {
                name.lower(): (name, str(col_type).split("(")[0].lower())
                for name, col_type in zip(relation.columns, relation.types)
            }
            for geometry, prefixes in self._geo_requirements.items():
                bbox_columns = [
                    f"{prefix}_{suffix}"
                    for prefix in sorted(prefixes)
                    for suffix in _BBOX_SUFFIXES
                ]
                missing = [
                    name
                    for name in [geometry, *bbox_columns]
                    if name.lower() not in columns
                ]
                if missing:
                    errors.append(f"{alias}: missing columns: {', '.join(missing)}")
                if geometry.lower() not in columns:
                    continue
                geom_name, geom_type = columns[geometry.lower()]
                if geom_type != "varchar":
                    errors.append(f"{alias}: {geometry} must contain WKT strings")
                    continue
                geom = _quote(geom_name)
                invalid_geometry = (
                    f"{geom} IS NOT NULL AND "
                    f"(ST_IsEmpty(ST_GeomFromText({geom})) OR "
                    f"NOT ST_IsValid(ST_GeomFromText({geom})))"
                )
                checks = [
                    (
                        invalid_geometry,
                        f"{alias}: {geometry} contains invalid or empty geometry",
                    )
                ]
                for bbox in bbox_columns:
                    if bbox.lower() not in columns:
                        continue
                    bbox_name, bbox_type = columns[bbox.lower()]
                    if bbox_type not in _NUMERIC_TYPES:
                        errors.append(f"{alias}: {bbox} must be a numeric column")
                        continue
                    col = _quote(bbox_name)
                    checks.extend(
                        [
                            (
                                f"{geom} IS NOT NULL AND {col} IS NULL",
                                f"{alias}: {bbox} contains NULL for a non-NULL {geometry}",
                            ),
                            (
                                f"{geom} IS NOT NULL AND {col} IS NOT NULL "
                                f"AND NOT isfinite({col})",
                                f"{alias}: {bbox} contains non-finite values",
                            ),
                        ]
                    )
                aggregates = ", ".join(
                    f"coalesce(bool_or({condition}), FALSE) AS check_{i}"
                    for i, (condition, _) in enumerate(checks)
                )
                try:
                    result = relation.aggregate(aggregates).fetchall()[0]
                except duckdb.InvalidInputException as exc:
                    raise ValueError(
                        f"GeoSplink input validation failed: {alias}: {geometry} "
                        "contains invalid geometry"
                    ) from exc
                for failed, (_, message) in zip(result, checks):
                    if failed:
                        errors.append(message)
        if errors:
            raise ValueError("GeoSplink input validation failed:\n" + "\n".join(errors))
