# eptools

`eptools` is a local Python client for submitting Einstein Probe WXT and FXT
processing jobs over SSH. The scientific pipeline code remains unchanged: a
small, Python-3.6-compatible runner creates an isolated workspace on the
server and invokes the existing entrypoints.

The server-side installation is shared, not stored in any user's home:

- WXT: `/mnt/eptools/software`
- FXT: `/NFS/ep-pipeline/software/eptools`

Jobs remain private under a username-specific directory in the shared job
area. The default client reuses the deployed `CURRENT` pipeline revision and
does not update shared code automatically.

## Installation

```bash
python -m pip install eptatools
```

The Python import name is `eptools`. To install from a local checkout, run
`python -m pip install -e .` from the repository root.

See [docs/USAGE.md](docs/USAGE.md) for SSH configuration, all supported WXT
and FXT input cases, interactive review states, recovery, and result download.

## Example

```python
from getpass import getpass
from eptools import EPPipelineClient

client = EPPipelineClient(input("SSH username: "), getpass("SSH password: "))
params = client.parameters(
    "wxt",
    name="EP260809a",
    obs_id=["06800001692"], cmos_id=["32"],
    ra=328.573, dec=17.607, T0_GCN="2026-08-09T00:38:21.800",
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

By default WXT is routed to the SSH alias `epserver`, while FXT is routed to
`server`. The client uploads a versioned snapshot of the selected pipeline,
submits one source per job, and downloads only files listed in the server-side
result manifest. Credentials are kept out of request files and result
manifests.

For FXT, build `ep-fxt-pipeline:v2.0` on `server` from
`docker/fxt-pipeline.Dockerfile`. The image extends `fxtsoft:v2.0`, initializes
HEASoft on startup and uses the matching FXT CALDB v2.0. MultiNest is built from
a pinned upstream commit. See the [deployment instructions](docs/USAGE.md#10-部署失败和安全检查).
