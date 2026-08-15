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
    with pytest.raises(ValueError, match="pre_slew"):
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
            WXTObservation("06800001692", "32", "pre_slew"),
            WXTObservation("01709277768", "14", "post_slew"),
            WXTObservation("01709277768", "37", "post_slew"),
        ],
        ra=328.573,
        dec=17.607,
        t0="2026-08-09T00:38:21.800",
        auto_obs=True,
    )
    assert [item["role"] for item in source.to_dict()["observations"]] == [
        "pre_slew", "post_slew", "post_slew"
    ]

