import pytest

from eptools import FXTSource, WXTObservation, WXTSource


def test_fxt_source_accepts_ep260809a():
    source = FXTSource(
        name="EP260809a",
        ra=328.5792,
        dec=17.6023,
        t0="2026-08-09T00:38:21.800",
        nh_galactic=0.1,
    )
    assert source.to_dict()["name"] == "EP260809a"


def test_invalid_coordinates_are_rejected():
    with pytest.raises(ValueError, match="ra"):
        FXTSource("EP260809a", 360.0, 17.6, "2026-08-09T00:38:21", 0.1)


def test_auto_wxt_requires_explicit_roles():
    with pytest.raises(ValueError, match="pre_pointed"):
        WXTSource(
            name="EP260809a",
            observations=[WXTObservation("06800001692", "32")],
            ra=328.573,
            dec=17.607,
            t0="2026-08-09T00:38:21.800",
            auto_obs=True,
        )


def test_valid_auto_wxt_roles_are_serialized_in_order():
    source = WXTSource(
        name="EP260809a",
        observations=[
            WXTObservation("06800001692", "32", "pre_pointed"),
            WXTObservation("01709277768", "14", "post_pointed"),
            WXTObservation("01709277768", "37", "post_pointed"),
        ],
        ra=328.573,
        dec=17.607,
        t0="2026-08-09T00:38:21.800",
        auto_obs=True,
    )
    assert [item["role"] for item in source.to_dict()["observations"]] == [
        "pre_pointed", "post_pointed", "post_pointed"
    ]


def test_legacy_slew_role_names_are_normalized():
    assert WXTObservation("06800001692", "32", "pre_slew").role == "pre_pointed"


def test_normal_wxt_rejects_multiple_observations():
    with pytest.raises(ValueError, match="exactly one"):
        WXTSource(
            name="EP260809a",
            observations=[
                WXTObservation("06800001692", "32"),
                WXTObservation("01709277768", "14"),
            ],
            ra=328.573,
            dec=17.607,
            t0="2026-08-09T00:38:21.800",
        )


def test_auto_wxt_rejects_nonlegacy_post_detectors():
    with pytest.raises(ValueError, match="CMOS14 and CMOS37"):
        WXTSource(
            name="EP260809a",
            observations=[
                WXTObservation("06800001692", "32", "pre_pointed"),
                WXTObservation("01709277768", "10", "post_pointed"),
                WXTObservation("01709277768", "11", "post_pointed"),
            ],
            ra=328.573,
            dec=17.607,
            t0="2026-08-09T00:38:21.800",
            auto_obs=True,
        )
