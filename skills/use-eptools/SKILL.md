---
name: use-eptools
description: Use, configure, deploy, debug, or document the eptools Python client for remote Einstein Probe WXT and FXT processing. Trigger for EPPipelineClient, PipelineJob, WXTSource, FXTSource, SSH routing, WXT pointed or autonomous-follow-up inputs, pre-pointed/slew/post-pointed handling, FXT captcha or pile-up review, job resume, and result synchronization.
---

# Use eptools

Operate `eptools` through its public Python API while preserving the WXT/FXT scientific pipeline contracts.

## Start from the current checkout

1. Record `git status`, branch, commit, and remotes before changing or deploying code.
2. Read `../../docs/USAGE.md` completely for the current public API and case examples.
3. Inspect `src/eptools/models.py`, `client.py`, `job.py`, and `_server_runner.py` when behavior matters; treat documentation as intent and code as the active contract.
4. Confirm the two source pipeline revisions and server environments before a real job. Never assume a successful SSH connection proves WXTDAS/FXTDAS readiness.
5. Keep server code in the configured shared install roots and jobs in the configured shared job roots. Never deploy eptools under a personal home directory.

## Select the input case

- Normal WXT: require exactly one `WXTObservation(..., role="pointed")`.
- Autonomous-follow-up WXT: provide stable `pre_pointed` and `post_pointed` observations only. Do not invent a separate slew observation; the server discovers Level-1 `sl_uf.evt` files.
- Beta follow-up uses the supplied pre and post detectors from two observation IDs. Only legacy snapshots require post CMOS14 plus CMOS37. Check the actual source coverage and the selected background scaling for slew jobs.
- FXT: require source name, coordinates, ISO UTC T0, and Galactic NH in `10^22 cm^-2`. Treat a missing redshift as an explicit scientific assumption because the downstream fitter may use a fallback.

Read [references/case-matrix.md](references/case-matrix.md) when selecting parameters or handling a paused job.

## Submit and follow the state machine

1. Use eptatools 0.5.0 for the beta deployment. Construct one `EPPipelineClient` with separate `HostProfile` entries when the two instruments need different keys.
2. Submit one source per job. The client accepts native EFXT source/config objects or client parameters and dictionary overrides. Inspect server defaults with `client.config(pipeline)` and effective settings with `job.config()`.
3. For interactive FXT use `wait(ask_captcha=True)`. Remote Jupyter displays the challenge in VS Code or the browser. Configure SSH on the Python kernel host. An interactive SSH terminal displays the image inline. A background process can hand off `awaiting_captcha` via the job ID to an interactive client using the same SSH account. Avoid logging the image or answer.
   - `awaiting_captcha` requires the user to enter the code from the current image. Supply the corresponding challenge ID to `provide_captcha()` within 300 seconds.
   - `needs_review` requires checking the downloaded diagnostics. Approve beta FXT recommendations via `resume()`. WXT accepts an optional DS9 background file. Only legacy FXT jobs use a review CSV.
   - `completed`: download and validate products.
   - `failed`: download logs and diagnose the named stage; do not label the source complete.
4. Use `attach(job_id, pipeline=...)` to reconnect after restarting the local process.

## Preserve safety and provenance

- Never print, log, commit, or place SSH/EP passwords in request parameters. Pass credentials at runtime.
- Preserve the shared-install/private-job boundary: runner and pipeline snapshots are readable shared releases; each `<job-root>/<SSH-user>` directory is mode `0700`.
- Follow the site administrator’s approval rules for writes, deployment, and test jobs. Treat the observation archive as read-only.
- Leave `auto_deploy=False` for ordinary users. Only a maintainer with shared-directory write access should call `deploy()` or enable automatic deployment.
- Verify SSH host keys; do not weaken Paramiko host-key policy to make a connection succeed.
- Initialize WXTDAS and an isolated Python 3.10+ runtime for WXT. Use job-local writable caches, PFILES and XSELECT history. For FXT verify the specified image, matching CALDB, and BaySpec absorption data.
- Do not modify WXT/FXT scientific scripts merely to accommodate deployment. Change the eptools adapter unless the user explicitly authorizes a scientific-pipeline change.
- Validate output manifests and scientific handoffs, not only process exit codes.
- For WXT slew work, verify Level-1 events and attitude, calibrated columns, time references, GTIs, response holes, and segment ARFs.
- For FXT, verify pile-up decisions, detector-specific responses, spectral-fit status, flux definition, redshift source, and upper-limit flags.

## Validate changes

Run:

```bash
python -m pytest -q
python /path/to/skill-creator/scripts/quick_validate.py skills/use-eptools
python -m pip wheel --no-deps --no-build-isolation . -w /tmp/eptools-wheel
```

Exercise request validation and state transitions locally. Run one pointed WXT source, one known-layout autonomous-follow-up WXT source, and one FXT source with the relevant pause/resume path before claiming end-to-end readiness.
