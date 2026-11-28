import pytest

from eptools import FXTSource, WXTObservation, WXTSource


def test_fxt_source_accepts_ep260809a():
    source = FXTSource(
        name="example-source",
        ra=123.456,
        dec=-12.34,
        t0="2000-01-01T00:00:00.000",
        nh_galactic=0.1,
    )
    assert source.to_dict()["name"] == "example-source"


def test_invalid_coordinates_are_rejected():
    with pytest.raises(ValueError, match="ra"):
        FXTSource("example-source", 360.0, 17.6, "2000-01-01T00:00:00", 0.1)


def test_auto_wxt_requires_explicit_roles():
    with pytest.raises(ValueError, match="pre_pointed"):
        WXTSource(
            name="example-source",
            observations=[WXTObservation("00000000001", "32")],
            ra=123.45,
            dec=-12.3,
            t0="2000-01-01T00:00:00.000",
            auto_obs=True,
        )


def test_valid_auto_wxt_roles_are_serialized_in_order():
    source = WXTSource(
        name="example-source",
        observations=[
            WXTObservation("00000000001", "32", "pre_pointed"),
            WXTObservation("00000000002", "14", "post_pointed"),
            WXTObservation("00000000002", "37", "post_pointed"),
        ],
        ra=123.45,
        dec=-12.3,
        t0="2000-01-01T00:00:00.000",
        auto_obs=True,
    )
    assert [item["role"] for item in source.to_dict()["observations"]] == [
        "pre_pointed", "post_pointed", "post_pointed"
    ]


def test_legacy_slew_role_names_are_normalized():
    assert WXTObservation("00000000001", "32", "pre_slew").role == "pre_pointed"


def test_normal_wxt_rejects_multiple_observations():
    with pytest.raises(ValueError, match="exactly one"):
        WXTSource(
            name="example-source",
            observations=[
                WXTObservation("00000000001", "32"),
                WXTObservation("00000000002", "14"),
            ],
            ra=123.45,
            dec=-12.3,
            t0="2000-01-01T00:00:00.000",
        )


def test_auto_wxt_rejects_nonlegacy_post_detectors():
    with pytest.raises(ValueError, match="CMOS14 and CMOS37"):
        WXTSource(
            name="example-source",
            observations=[
                WXTObservation("00000000001", "32", "pre_pointed"),
                WXTObservation("00000000002", "10", "post_pointed"),
                WXTObservation("00000000002", "11", "post_pointed"),
            ],
            ra=123.45,
            dec=-12.3,
            t0="2000-01-01T00:00:00.000",
            auto_obs=True,
        )
