# eptools

Submit Einstein Probe WXT and FXT jobs over SSH, inspect their analysis settings,
review diagnostics, and download verified products using the Python client.
Version 0.5.0 targets the EFXT beta pipelines. Upgrade the client before sending
new jobs to a server that has switched to this version. Existing jobs can be
reopened by ID.

## Installation

```bash
python -m pip install --upgrade eptatools
```

The Python import name is `eptools`. To install from a local checkout, run
`python -m pip install -e .` from the repository root.

See the [usage guide](https://github.com/xinxiangsun/eptools/blob/v0.5.0/docs/USAGE.md) and [example notebook](https://github.com/xinxiangsun/eptools/blob/v0.5.0/examples/quickstart.ipynb) for SSH configuration, all supported WXT
and FXT input cases, interactive review states, recovery, and result download.

## Inspect remote settings

Read the current deployment or the settings saved for an existing job.
Use the corresponding SSH alias and set `JOB_ID` to the job UUID.

```bash
python -m eptools config wxt --remote timing.rebin.sn_threshold
python -m eptools config fxt --job "$JOB_ID" fit_all.default_z
```

The remote commands work with the client alone. Omit the dotted key for the full configuration. Python callers can use
`client.config("wxt")` and `job.config("timing.rebin.sn_threshold")`.

## Documentation build

Read the Docs builds the Sphinx site from `.readthedocs.yaml`. To build the
same HTML locally:

```bash
python -m pip install -r docs/requirements.txt
python -m sphinx -W -n -b html docs docs/_build/html
```

## Example

Replace the synthetic source values with your observation parameters.

```python
from getpass import getpass
from eptools import EPPipelineClient

client = EPPipelineClient(input("SSH username: "), getpass("SSH password: "))
params = client.parameters(
    "wxt",
    name="example-source",
    obs_id=["00000000001"], cmos_id=["32"],
    ra=123.45, dec=-12.3, T0_GCN="2000-01-01T00:00:00.000",
    nH_Galactic=None, z=None,
)
job = client.submit(params)
print(job.job_id)
state = client.status(job)
print(state)
if state["state"] == "completed":
    print(client.download(job))
```

## Source objects and review

Each job processes one source. Pass a nested dictionary with `config_overrides=`
for instrument settings. With the corresponding EFXT beta package installed,
`client.submit(source, config=cfg)` also accepts native WXTSource or FXTSource
objects and the matching WXTConfig or FXTConfig. The public client contains
no instrument pipeline or calibration database.

FXT requires Galactic column density in units of 10²² cm⁻² and EP data-center
credentials in addition to SSH access. Use `job.wait(ask_captcha=True)` to be
prompted only if the login service requires it. Jupyter displays the image
inline in VS Code or the browser, including for remote kernels. Set up SSH
on the machine running the kernel. Interactive SSH sessions display it in the terminal
using Pillow. Background clients return `awaiting_captcha` so you can connect
with `client.attach(job_id, pipeline="fxt")` from an interactive session
under the same SSH account. Review the returned pile-up
diagnostics before calling `job.resume()` to approve them. WXT background
review accepts an optional DS9 region file.

## Deployment

Only maintainers deploy the shared runner and pipeline. Users need read and
execute access to the software and write access to their own job directories.
The client records the chosen snapshot and runner for resumption.

```python
maintainer = EPPipelineClient(
    local_pipeline_roots={
        "wxt": input("Local WXT checkout: "),
        "fxt": input("Local FXT checkout: "),
    },
)
print(maintainer.deploy(("wxt", "fxt")))
```

Downloads follow the result manifest. Obtain
the SSH connection settings from your administrator.

For FXT, build `ep-fxt-pipeline:v2.0-eptatools-0.5.0` on `server` from
`docker/fxt-pipeline.Dockerfile`. The image extends `fxtsoft:v2.0`, initializes
HEASoft on startup and uses the matching FXT CALDB v2.0. MultiNest is built from
a pinned upstream commit. See the [deployment instructions](https://github.com/xinxiangsun/eptools/blob/v0.5.0/docs/USAGE.md#10-部署失败和安全检查).
