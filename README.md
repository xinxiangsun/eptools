# eptools

`eptools` is a local Python client for submitting Einstein Probe WXT and FXT
processing jobs over SSH. The scientific pipeline code remains unchanged: a
small, Python-3.6-compatible runner creates an isolated workspace on the
server and invokes the existing entrypoints.

The server-side installation is shared, not stored in any user's home:

- WXT: `/mnt/epdata_pipeline/software/eptools`
- FXT: `/NFS/ep-pipeline/software/eptools`

Jobs remain private under a username-specific directory in the shared job
area. The default client reuses the deployed `CURRENT` pipeline revision and
does not update shared code automatically.

## Installation

```bash
python -m pip install -e .
```

See [docs/USAGE.md](docs/USAGE.md) for SSH configuration, all supported WXT
and FXT input cases, interactive review states, recovery, and result download.

## Example

```python
from eptools import EPPipelineClient, FXTSource

client = EPPipelineClient(
    ssh_username="xxsun",
    ssh_key="~/.ssh/id_ed25519_server_20260814",
    ep_username="your_ep_account",
    ep_password="your_ep_password",
)

job = client.submit_fxt(
    FXTSource(
        name="EP260809a",
        ra=328.5792,
        dec=17.6023,
        t0="2026-08-09T00:38:21.800",
        nh_galactic=0.0,
        redshift=None,
    )
)

print(job.status())
job.wait()
job.download()
```

A maintainer deploys a new runner and pipeline snapshot explicitly:

```python
maintainer = EPPipelineClient(
    ssh_username="xxsun",
    ssh_key="~/.ssh/id_ed25519_server_20260814",
    auto_deploy=True,
)
print(maintainer.deploy(("wxt", "fxt")))
```

By default WXT is routed to the SSH alias `epserver`, while FXT is routed to
`server`. The client uploads a versioned snapshot of the selected pipeline,
submits one source per job, and downloads only files listed in the server-side
result manifest. Credentials are kept out of request files and result
manifests.

For FXT, the server runner expects a derived image named
`ep-fxt-pipeline:v1.30`. Build it on `server` from
`docker/fxt-pipeline.Dockerfile`; it extends the existing `fxtsoft:v1.30`
image instead of trying to install FXTDAS into the CentOS host. MultiNest is
built from a pinned upstream commit because Ubuntu 22.04 does not provide the
previously assumed `libmultinest-dev` package.
