from pathlib import Path
from types import ModuleType
import sys

import pytest

from eptools import EPPipelineClient, PipelineJob
from eptools import client as client_module
from eptools.__main__ import main as cli_main


@pytest.mark.parametrize("pipeline", ["wxt", "fxt"])
def test_prepared_parameters_use_existing_submit_path(pipeline, monkeypatch):
    client = EPPipelineClient(ep_username="test", ep_password="test")
    fields = dict(name="example-source", ra=123.45, dec=-12.3, t0="2000-01-01T00:00:00.000")
    if pipeline == "wxt":
        fields["observations"] = [{"obs_id": "00000000001", "cmos_id": "32"}]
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
        "wxt", name="example-source", ra=123.45, dec=-12.3,
        T0_GCN="2000-01-01T00:00:00.000", auto_obs="1",
        obs_id="['00000000001', '00000000002', '00000000002']",
        cmos_id=["32", "14", "37"],
        pos_error="", nH_Galactic=None, z="", GRB="0", GBM_cover=None,
    )
    assert [item.role for item in params.observations] == [
        "pre_pointed", "post_pointed", "post_pointed",
    ]
    assert params.position_error is params.nh_galactic is params.redshift is params.gbm_cover is None
    assert params.is_grb is False


def test_fxt_catalog_columns_keep_missing_nh_and_redshift_as_null():
    fields = dict(name="example-source", best_ra=123.456, best_dec=-12.34, T0="2000-01-01T00:00:00.000")
    params = EPPipelineClient.parameters("fxt", **fields, nH_Galactic=" ", z=None)
    assert (params.ra, params.dec) == (fields["best_ra"], fields["best_dec"])
    assert params.to_dict()["nh_galactic"] is None
    assert params.to_dict()["redshift"] is None
    with pytest.raises(ValueError, match=r"t0 \(T0\) is required"):
        EPPipelineClient.parameters("fxt", **dict(fields, T0=None))


def test_submit_copies_config_overrides_and_keeps_credentials_separate(monkeypatch):
    client = EPPipelineClient(ep_username="test", ep_password="test")
    source = client.parameters("fxt", name="example", ra=2.0, dec=3.0,
                               t0="2000-01-01T00:00:00", nh_galactic=0.1)
    monkeypatch.setattr(client, "_submit", lambda *request: request)
    overrides = {"fit_all": {"default_z": 0.5}}
    _, _, options = client.submit(source, config_overrides=overrides)
    overrides["fit_all"]["default_z"] = 1.0
    assert options["config_overrides"] == {"fit_all": {"default_z": 0.5}}
    with pytest.raises(ValueError, match="EP credentials"):
        client.submit(source, config_overrides={"download": {"ep_password": "test"}})
    with pytest.raises(ValueError, match="only once"):
        client.submit(source, config_overrides={}, options={"config_overrides": {}})


@pytest.fixture
def config_packages(monkeypatch):
    configs = {}
    for pipeline in ("wxt", "fxt"):
        name = f"{pipeline}_pipeline"
        module = ModuleType(name)
        config_name = f"{pipeline.upper()}Config"

        class Config:
            def __init__(self, overrides=None):
                self.overrides = {} if overrides is None else overrides

            def to_overrides(self):
                return self.overrides

        setattr(module, config_name, Config)
        monkeypatch.setitem(sys.modules, name, module)
        configs[pipeline] = Config
    return configs


def source_for(client, pipeline):
    fields = dict(name="example", ra=2.0, dec=3.0, t0="2000-01-01T00:00:00")
    if pipeline == "wxt":
        fields["observations"] = [{"obs_id": "00000000001", "cmos_id": "32"}]
    else:
        fields["nh_galactic"] = 0.1
    return client.parameters(pipeline, **fields)


@pytest.mark.parametrize(("pipeline", "other", "overrides"), [
    ("wxt", "fxt", {"timing": {"rebin": {"sn_threshold": 4.0}}}),
    ("fxt", "wxt", {"fit_all": {"default_z": 0.5}}),
])
def test_submit_accepts_only_its_config_and_omits_defaults(
        monkeypatch, config_packages, pipeline, other, overrides):
    client = EPPipelineClient(ep_username="test", ep_password="test")
    monkeypatch.setattr(client, "_submit", lambda *request: request)
    source = source_for(client, pipeline)
    config = config_packages[pipeline](overrides)
    _, _, options = client.submit(source, config=config)
    assert options["config_overrides"] == overrides
    assert options["config_overrides"] is not overrides
    _, _, defaults = client.submit(source, config=config_packages[pipeline]())
    assert "config_overrides" not in defaults
    with pytest.raises(TypeError, match=f"{pipeline.upper()}Config"):
        client.submit(source, config=config_packages[other]())
    with pytest.raises(ValueError, match="either config or config_overrides"):
        client.submit(source, config=config, config_overrides={})
    with pytest.raises(ValueError, match="either config or config_overrides"):
        client.submit(source, config=config, options={"config_overrides": {}})


@pytest.mark.parametrize("pipeline", ["wxt", "fxt"])
def test_submit_without_config_object_does_not_import_pipeline(monkeypatch, pipeline):
    client = EPPipelineClient(ep_username="test", ep_password="test")
    monkeypatch.setattr(client, "_submit", lambda *request: request)

    def missing_pipeline(name):
        pytest.fail(f"Unexpected optional import: {name}")

    monkeypatch.setattr(client_module, "import_module", missing_pipeline)
    source = source_for(client, pipeline)
    _, _, options = client.submit(source)
    assert "config_overrides" not in options
    _, _, options = client.submit(source, config_overrides={"example": {"threshold": 3.0}})
    assert options["config_overrides"] == {"example": {"threshold": 3.0}}


def test_config_cli_delegates_key_and_name_filter(monkeypatch, config_packages, capsys):
    def describe(self, key=None, *, names_only=False):
        if key != "timing.rebin":
            raise ValueError(f"Unknown config key {key!r}")
        return "timing.rebin.sn_threshold" if names_only else "timing.rebin.sn_threshold = 3.0"

    monkeypatch.setattr(config_packages["wxt"], "describe", describe, raising=False)
    cli_main(["config", "wxt", "timing.rebin", "--names"])
    assert capsys.readouterr().out.strip() == "timing.rebin.sn_threshold"
    with pytest.raises(SystemExit) as exc:
        cli_main(["config", "wxt", "invalid"])
    assert exc.value.code == 2
    assert "Unknown config key 'invalid'" in capsys.readouterr().err


@pytest.mark.parametrize("pipeline", ["wxt", "fxt"])
def test_native_source_uses_the_same_single_job_contract(pipeline, config_packages, monkeypatch):
    from types import SimpleNamespace

    client = EPPipelineClient(ep_username="test", ep_password="test")
    monkeypatch.setattr(client, "_submit", lambda *request: request)
    module = sys.modules[pipeline + "_pipeline"]
    name = pipeline.upper() + "Source"
    native = type(name, (SimpleNamespace,), {})
    setattr(module, name, native)
    source = native(name="transient+1", ra_deg=1.23, dec_deg=0.5,
                    trigger_time="2026-01-01T00:00:00", nh_galactic_1e22=0.1, redshift=None)
    if pipeline == "wxt":
        source.observations = [("00000000001", "32"), ("00000000002", "8")]
        source.auto_obs, source.grb, source.gbm_cover = True, None, False
    config = config_packages[pipeline]()
    request = client.submit(source, config=config)
    assert request == getattr(client, "submit_" + pipeline)(source)
    assert request[0] == pipeline
    assert request[1]["name"] == "transient+1"
    assert request[1]["nh_galactic"] == 0.1
    if pipeline == "wxt":
        assert request[1]["observations"][1] == {
            "obs_id": "00000000002", "cmos_id": "8", "role": "post_pointed"}
    with pytest.raises(TypeError):
        client.submit("fxt" if pipeline == "wxt" else "wxt", source)
    with pytest.raises(TypeError):
        client.submit([source])


def test_missing_nh_is_rejected_before_ssh():
    client = EPPipelineClient()
    source = client.parameters("fxt", name="example", ra=2, dec=3, t0="2026-01-01T00:00:00")
    with pytest.raises(ValueError, match="nH_Galactic"):
        client.submit(source)
