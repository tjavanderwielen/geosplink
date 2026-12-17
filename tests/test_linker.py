import logging
from collections import UserList
from unittest.mock import Mock, patch

import pytest
import splink
from splink import DuckDBAPI as SplinkDuckDBAPI
from splink import Linker as SplinkLinker, SettingsCreator
from splink.comparison_library import ExactMatch
from splink.internals.comparison_library import CustomComparison
from splink.internals.comparison_level_library import CustomLevel

from geosplink import DuckDBAPI, GeoJaccard, GeoOverlap, GeoSizeRatio, Linker, gcll


@pytest.fixture
def db_api():
    api = DuckDBAPI()
    yield api
    api._con.close()


def _data():
    return {
        "unique_id": [1, 2],
        "geometry": ["POINT (0 0)", "POINT (1 1)"],
        "bounds_minx": [0.0, 1.0],
        "bounds_miny": [0.0, 1.0],
        "bounds_maxx": [0.0, 1.0],
        "bounds_maxy": [0.0, 1.0],
    }


def _settings(comparison, link_type="dedupe_only"):
    return SettingsCreator(
        link_type=link_type,
        comparisons=[comparison],
        blocking_rules_to_generate_predictions=["l.unique_id < r.unique_id"],
    )


@pytest.mark.parametrize("comparison", [GeoOverlap, GeoJaccard])
def test_missing_bbox_columns_identified_for_each_input(db_api, comparison):
    left, right = _data(), _data()
    del left["bounds_minx"]
    del right["bounds_maxy"]
    with pytest.raises(ValueError) as exc:
        Linker(
            [left, right],
            _settings(comparison("geometry", bbox_prefix="bounds"), "link_only"),
            db_api,
            input_table_aliases=["left_data", "right_data"],
        )
    message = str(exc.value)
    assert "left_data" in message and "bounds_minx" in message
    assert "right_data" in message and "bounds_maxy" in message


def test_null_bbox_for_non_null_geometry_is_rejected(db_api):
    data = _data()
    data["bounds_miny"][0] = None
    with pytest.raises(ValueError, match="bounds_miny.*NULL"):
        Linker(data, _settings(GeoOverlap("geometry", bbox_prefix="bounds")), db_api)


@pytest.mark.parametrize(
    "geometry", ["not wkt", "POINT EMPTY", "POLYGON ((0 0,1 1,1 0,0 1,0 0))"]
)
def test_invalid_geometry_is_rejected_before_linkage(db_api, geometry):
    data = _data()
    data["geometry"][0] = geometry
    with pytest.raises(ValueError, match="geometry.*(invalid|empty)"):
        Linker(data, _settings(GeoOverlap("geometry", bbox_prefix="bounds")), db_api)


def test_invalid_geometry_is_rejected_without_bbox(db_api):
    data = _data()
    data["geometry"][0] = "not wkt"
    with pytest.raises(ValueError, match="geometry.*invalid"):
        Linker(data, _settings(GeoSizeRatio("geometry")), db_api)


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_bbox_is_rejected(db_api, value):
    data = _data()
    data["bounds_minx"][0] = value
    with pytest.raises(ValueError, match="bounds_minx.*(NULL|non-finite)"):
        Linker(data, _settings(GeoOverlap("geometry", bbox_prefix="bounds")), db_api)


def test_non_numeric_bbox_is_rejected(db_api):
    data = _data()
    data["bounds_minx"] = ["0", "1"]
    with pytest.raises(ValueError, match="bounds_minx.*numeric"):
        Linker(data, _settings(GeoOverlap("geometry", bbox_prefix="bounds")), db_api)


def test_null_geometry_may_have_null_bbox(db_api):
    data = _data()
    data["geometry"][0] = None
    for suffix in ("minx", "miny", "maxx", "maxy"):
        data[f"bounds_{suffix}"][0] = None
    linker = Linker(
        data, _settings(GeoOverlap("geometry", bbox_prefix="bounds")), db_api
    )
    assert isinstance(linker, SplinkLinker)
    assert len(linker.inference.predict().as_duckdbpyrelation().fetchall()) == 1


@pytest.mark.skipif(
    int(splink.__version__.split(".", maxsplit=1)[0]) < 5,
    reason="Splink 5 requires registered input tables",
)
def test_registered_splink_dataframe_input():
    db_api = SplinkDuckDBAPI()
    try:
        input_table = db_api.register(
            {"unique_id": [1, 2], "name": ["Alice", "Alice"]},
            dataset_display_name="input_data",
        )
        linker = Linker(input_table, _settings(ExactMatch("name")))

        assert isinstance(linker, SplinkLinker)
        assert len(linker.inference.predict().as_record_list()) == 1
    finally:
        db_api._con.close()


@pytest.mark.skipif(
    int(splink.__version__.split(".", maxsplit=1)[0]) < 5,
    reason="Splink 5 accepts a positional log level",
)
@pytest.mark.parametrize(
    ("args", "kwargs", "expected"),
    [
        ((), {}, logging.INFO),
        ((None,), {}, None),
        ((logging.DEBUG,), {}, logging.DEBUG),
        ((), {"log_level": None}, None),
        ((), {"set_up_basic_logging": False}, None),
    ],
)
def test_splink_5_log_level_normalization(args, kwargs, expected):
    db_api = SplinkDuckDBAPI()
    try:
        input_table = db_api.register({"unique_id": [1], "name": ["Alice"]})
        settings = _settings(ExactMatch("name"))
        with patch.object(SplinkLinker, "__init__", return_value=None) as init:
            Linker(input_table, settings, *args, **kwargs)
        assert init.call_args.kwargs["log_level"] == expected
    finally:
        db_api._con.close()


@pytest.mark.skipif(
    int(splink.__version__.split(".", maxsplit=1)[0]) < 5,
    reason="Splink 5 accepts a positional log level",
)
def test_splink_5_rejects_duplicate_none_log_level():
    with pytest.raises(TypeError, match="log_level was provided more than once"):
        Linker(None, _settings(ExactMatch("name")), None, log_level=None)


@pytest.mark.skipif(
    int(splink.__version__.split(".", maxsplit=1)[0]) < 5,
    reason="Splink 5 accepts positional settings validation",
)
def test_splink_5_positional_validation_and_legacy_logging_keyword():
    db_api = SplinkDuckDBAPI()
    try:
        input_table = db_api.register({"unique_id": [1], "name": ["Alice"]})
        settings = _settings(ExactMatch("name"))
        with patch.object(SplinkLinker, "__init__", return_value=None) as init:
            Linker(
                input_table, settings, logging.DEBUG, False, set_up_basic_logging=True
            )
        assert init.call_args.kwargs == {
            "log_level": logging.DEBUG,
            "validate_settings": False,
        }
        with pytest.raises(
            TypeError, match="validate_settings was provided more than once"
        ):
            Linker(input_table, settings, None, False, validate_settings=True)
    finally:
        db_api._con.close()


@pytest.mark.skipif(
    int(splink.__version__.split(".", maxsplit=1)[0]) < 5,
    reason="Splink 5 requires registered input tables",
)
def test_registered_input_sequence():
    db_api = SplinkDuckDBAPI()
    try:
        tables = UserList(
            [
                db_api.register({"unique_id": [1], "name": ["Alice"]}),
                db_api.register({"unique_id": [2], "name": ["Alice"]}),
            ]
        )
        linker = Linker(tables, _settings(ExactMatch("name"), "link_only"))
        assert len(linker.inference.predict().as_record_list()) == 1
    finally:
        db_api._con.close()


@pytest.mark.parametrize("table", ["table_name", b"table_name"])
def test_splink_5_string_and_bytes_inputs_are_single_tables(table):
    db_api = Mock()
    registered = Linker._register_v5_inputs(table, db_api, None)
    db_api.register.assert_called_once_with(table)
    assert registered is db_api.register.return_value


@pytest.mark.parametrize("splink_5", [False, True])
def test_legacy_positional_constructor_arguments(splink_5):
    db_api = Mock()
    settings = _settings(ExactMatch("name"))
    with patch("geosplink.linker._SPLINK_5", splink_5), patch.object(
        SplinkLinker, "__init__", return_value=None
    ) as init:
        Linker("input", settings, db_api, False, "customers", False)
        if splink_5:
            db_api.register.assert_called_once_with(
                "input", dataset_display_name="customers"
            )
            assert init.call_args.kwargs == {
                "log_level": None,
                "validate_settings": False,
            }
        else:
            assert init.call_args.kwargs == {
                "set_up_basic_logging": False,
                "input_table_aliases": "customers",
                "validate_settings": False,
            }
        with pytest.raises(
            TypeError, match="set_up_basic_logging was provided more than once"
        ):
            Linker("input", settings, db_api, False, set_up_basic_logging=True)


@pytest.mark.skipif(
    int(splink.__version__.split(".", maxsplit=1)[0]) < 5,
    reason="Splink 5 requires registered input tables",
)
def test_legacy_raw_input_is_registered_for_splink_5():
    db_api = SplinkDuckDBAPI()
    try:
        linker = Linker(
            {"unique_id": [1, 2], "name": ["Alice", "Alice"]},
            _settings(ExactMatch("name")),
            db_api,
        )

        assert len(linker.inference.predict().as_record_list()) == 1
    finally:
        db_api._con.close()


def test_inline_bbox_needs_no_precomputed_columns(db_api):
    data = _data()
    for suffix in ("minx", "miny", "maxx", "maxy"):
        del data[f"bounds_{suffix}"]
    linker = Linker(data, _settings(GeoOverlap("geometry")), db_api)
    assert len(linker.inference.predict().as_duckdbpyrelation().fetchall()) == 1


def test_custom_geo_level_validates_bbox(db_api):
    data = _data()
    del data["bounds_maxx"]
    comparison = CustomComparison(
        comparison_levels=[
            gcll.GeoNullLevel("geometry"),
            gcll.GeoAnyOverlapLevel("geometry", bbox_prefix="bounds"),
            CustomLevel("ELSE"),
        ],
        output_column_name="geometry",
    )
    with pytest.raises(ValueError, match="bounds_maxx"):
        Linker(data, _settings(comparison), db_api)


def test_splink_comparison_still_works(db_api):
    data = {"unique_id": [1, 2], "name": ["Alice", "Alice"]}
    linker = Linker(data, _settings(ExactMatch("name")), db_api)
    assert len(linker.inference.predict().as_duckdbpyrelation().fetchall()) == 1
