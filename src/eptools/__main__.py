"""Inspect local or deployed pipeline defaults and saved job settings."""

import argparse
import json

from .client import EPPipelineClient, _pipeline_config_type
from .config import describe


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m eptools", description=__doc__)
    parser.add_argument("command", choices=("config",))
    parser.add_argument("pipeline", choices=("wxt", "fxt"))
    parser.add_argument("key", nargs="?", help="dotted path to a setting or section")
    parser.add_argument("--remote", action="store_true", help="read defaults from the deployed version")
    parser.add_argument("--job", "--job-id", metavar="UUID", help="read the settings saved for a remote job")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--names", action="store_true", help="show setting names only")
    output.add_argument("--json", action="store_true", help="print the configuration as JSON")
    args = parser.parse_intermixed_args(argv)

    try:
        if args.remote or args.job is not None:
            from paramiko import SSHException

            try:
                values = EPPipelineClient().config(args.pipeline, args.key, job_id=args.job)
            except SSHException as exc:
                parser.error(f"SSH connection failed: {exc}")
            if args.json:
                print(json.dumps(values, indent=2, ensure_ascii=False))
            else:
                print(describe(values, args.key, names_only=args.names))
        else:
            config = _pipeline_config_type(args.pipeline)()
            if args.json and args.key is None:
                print(json.dumps(config.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(config.describe(args.key, names_only=args.names))
    except ModuleNotFoundError as exc:
        if exc.name != f"{args.pipeline}_pipeline":
            raise
        parser.error(f"Install the local EFXT {args.pipeline.upper()} beta package to show its defaults")
    except (KeyError, ValueError, OSError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
