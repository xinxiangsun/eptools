from pathlib import Path

import pytest

from eptools import EPPipelineClient, PipelineJob


@pytest.mark.parametrize("pipeline", ["wxt", "fxt"])
def test_prepared_parameters_use_existing_submit_path(pipeline, monkeypatch):
    client = EPPipelineClient(ep_username="test", ep_password="test")
    fields = dict(name="EP260809a", ra=328.573, dec=17.607, t0="2026-08-09T00:38:21.800")
    if pipeline == "wxt":
        fields["observations"] = [{"obs_id": "06800001692", "cmos_id": "32"}]
    else:
        fields["nh_galactic"] = 0.0
    monkeypatch.setattr(client, "_submit", lambda *request: request)

    params = client.parameters(pipeline, **fields)
    request = client.submit(params, options={"include_raw": True})

    assert request == client.submit(pipeline, params, options={"include_raw": True})
    assert request[0] == pipeline
    assert request[1]["name"] == fields["name"]
    assert request[2]["include_raw"] is True
    if pipeline == "wxt":
        assert request[1]["observations"][0]["role"] == "pointed"


def test_status_and_download_accept_a_handle_or_job_id(monkeypatch, tmp_path):
    client = EPPipelineClient()
    job_id = "00000000-0000-0000-0000-000000000001"
    job = PipelineJob(client, job_id, "wxt", "epserver", "/remote/job", tmp_path)
    state = {"job_id": job_id, "state": "completed"}
    monkeypatch.setattr(job, "status", lambda: state)
    monkeypatch.setattr(job, "download", lambda destination=None: Path(destination or tmp_path))

    def attach(requested_id, pipeline):
        assert (requested_id, pipeline) == (job_id, "wxt")
        return job

    monkeypatch.setattr(client, "attach", attach)
    assert client.status(job) == client.status(job_id, pipeline="wxt") == state
    assert client.download(job) == tmp_path
    assert client.download(job_id, str(tmp_path / "results"), pipeline="wxt") == tmp_path / "results"
    with pytest.raises(ValueError, match="pipeline is required"):
        client.status(job_id)


def test_wxt_catalog_columns_keep_blank_metadata_and_observation_roles():
    params = EPPipelineClient.parameters(
        "wxt", name="EP260809a", ra=328.573, dec=17.607,
        T0_GCN="2026-08-09T00:38:21.800", auto_obs="1",
        obs_id="['06800001692', '01709277768', '01709277768']",
        cmos_id=["32", "14", "37"],
        pos_error="", nH_Galactic=None, z="", GRB="0", GBM_cover=None,
    )
    assert [item.role for item in params.observations] == [
        "pre_pointed", "post_pointed", "post_pointed",
    ]
    assert params.position_error is params.nh_galactic is params.redshift is params.gbm_cover is None
    assert params.is_grb is False


def test_fxt_catalog_columns_keep_missing_nh_and_redshift_as_null():
    fields = dict(name="EP260809a", best_ra=328.5792, best_dec=17.6023, T0="2026-08-09T00:38:21.800")
    params = EPPipelineClient.parameters("fxt", **fields, nH_Galactic=" ", z=None)
    assert (params.ra, params.dec) == (fields["best_ra"], fields["best_dec"])
    assert params.to_dict()["nh_galactic"] is None
    assert params.to_dict()["redshift"] is None
    with pytest.raises(ValueError, match=r"t0 \(T0\) is required"):
        EPPipelineClient.parameters("fxt", **dict(fields, T0=None))
