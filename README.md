# eptools

`eptools` is a local Python client for submitting Einstein Probe WXT and FXT
processing jobs over SSH. The scientific pipeline code remains unchanged: a
small, Python-3.6-compatible runner creates an isolated workspace on the
server and invokes the existing entrypoints.

Jobs use isolated working directories. The client selects the deployed
`CURRENT` pipeline snapshot.

## Installation

```bash
python -m pip install eptatools
```

The Python import name is `eptools`. To install from a local checkout, run
`python -m pip install -e .` from the repository root.

See [docs/USAGE.md](docs/USAGE.md) for SSH configuration, all supported WXT
and FXT input cases, interactive review states, recovery, and result download.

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

A maintainer deploys a new runner and pipeline snapshot explicitly:

```python
maintainer = EPPipelineClient(
    local_pipeline_roots={
        "wxt": input("Local WXT checkout: "),
        "fxt": input("Local FXT checkout: "),
    },
)
print(maintainer.deploy(("wxt", "fxt")))
```

Each job handles one source. Downloads follow the result manifest. Obtain
the SSH connection settings from your administrator.

For FXT, build `ep-fxt-pipeline:v2.0` on `server` from
`docker/fxt-pipeline.Dockerfile`. The image extends `fxtsoft:v2.0`, initializes
HEASoft on startup and uses the matching FXT CALDB v2.0. MultiNest is built from
a pinned upstream commit. See the [deployment instructions](docs/USAGE.md#10-部署失败和安全检查).
