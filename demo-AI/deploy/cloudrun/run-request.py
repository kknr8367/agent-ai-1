#!/usr/bin/env python3
"""Execute a queued manual release on the Linux VM from a reviewed Git revision.

Single-shot (`--id N`) is unchanged for manual or scheduled-job use. `--poll`
continuously asks the control plane for the next queued release and executes
it — by the time a release reaches 'queued', all required gating (including
the one-click production approval) has already happened; this script applies
no policy itself, it only executes what the control plane has already cleared.
"""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def api(port, request_id, action, token, body=None):
    request = Request(f"http://127.0.0.1:{port}/api/release-runner/{request_id}/{action}",
                      data=json.dumps(body or {}).encode(),
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                      method="POST")
    with build_opener(NoRedirect).open(request, timeout=10) as response:
        return json.load(response)


def next_queued(port, token):
    request = Request(f"http://127.0.0.1:{port}/api/release-runner/next",
                      headers={"Authorization": f"Bearer {token}"}, method="GET")
    with build_opener(NoRedirect).open(request, timeout=10) as response:
        return json.load(response)["id"]


def git(checkout, *args, **kwargs):
    return subprocess.run(["git", "-C", str(checkout), *args], check=True, **kwargs)


def release(options, args, revision):
    environment, mode = options["environment"], options["mode"]
    if options["revision"] != revision:
        raise ValueError(f"VM HEAD is {revision}; request requires {options['revision']}.")
    if environment not in {"staging", "prod"} or mode not in {"stage", "promote"}:
        raise ValueError("Invalid release request.")
    if environment == "prod" and not args.allow_prod:
        raise ValueError("The VM runner was not explicitly enabled for a production release.")
    with tempfile.TemporaryDirectory(prefix="cloudops-release-") as directory:
        root = Path(directory)
        archive = root / "revision.tar"
        with archive.open("wb") as stream:
            git(args.checkout, "archive", "--format=tar", revision, stdout=stream)
        source = root / "source"
        source.mkdir()
        with tarfile.open(archive) as tar:
            tar.extractall(source, filter="data")
        command = ["bash", str(source / "deploy/cloudrun/deploy.sh"),
                   "--env", environment, "--project", args.project, "--region", args.region,
                   "--config", str(args.config)]
        if mode == "promote":
            command.append("--promote")
        env = {key: value for key, value in os.environ.items() if key != "OPS_RELEASE_RUNNER_TOKEN"}
        output = subprocess.run(command, cwd=source, env=env, check=True, text=True, stdout=subprocess.PIPE)
        report = json.loads(output.stdout)
        if (report.get("state") != ("promoted" if mode == "promote" else "staged")
                or report.get("environment") != environment
                or not re.fullmatch(r"co-[a-f0-9-]{8,40}", report.get("release", ""))):
            raise ValueError("The release script did not return verification for this request.")
        return report["release"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", type=int, help="Specific request ID (manual or scheduled-job use).")
    parser.add_argument("--poll", action="store_true",
                        help="Continuously claim and execute queued releases as they appear.")
    parser.add_argument("--poll-seconds", type=float, default=15.0)
    parser.add_argument("--checkout", type=Path)
    parser.add_argument("--config", type=Path, default=os.getenv("CLOUD_RUN_RELEASE_CONFIG"))
    parser.add_argument("--project", default=os.getenv("GCP_PROJECT_ID"))
    parser.add_argument("--region", default=os.getenv("GCP_REGION", "us-central1"))
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--allow-prod", action="store_true")
    parser.add_argument("--interrupt", action="store_true", help="Mark running request interrupted after checking Cloud Run.")
    args = parser.parse_args(argv)
    token = os.getenv("OPS_RELEASE_RUNNER_TOKEN")
    if not token or not 1 <= args.port <= 65535:
        parser.error("A runner token and a valid local port are required.")
    if args.poll and (args.id or args.interrupt):
        parser.error("--poll claims releases itself; do not combine it with --id or --interrupt.")
    if not args.poll and (args.id is None or args.id < 1):
        parser.error("Specify --id with a positive request ID, or --poll to run continuously.")
    if args.poll or not args.interrupt:
        if not (args.checkout and args.config and args.config.is_file() and args.project):
            parser.error("--checkout, release --config and --project are required.")
        args.config = args.config.resolve()
        args.checkout = args.checkout.resolve()

    state = Path.home() / ".cloudops-release"
    state.mkdir(mode=0o700, exist_ok=True)
    try:
        with (state / "runner.lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.poll:
                return poll(args, token)
            if args.interrupt:
                print(json.dumps(api(args.port, args.id, "interrupt", token)))
                return 0
            return run_once(args.id, args, token)
    except (OSError, ValueError, HTTPError, URLError, subprocess.SubprocessError) as exc:
        print(f"Runner could not complete request: {exc}", file=sys.stderr)
        return 1


def run_once(request_id, args, token):
    revision = git(args.checkout, "rev-parse", "HEAD", capture_output=True, text=True).stdout.strip()
    options = api(args.port, request_id, "claim", token)
    try:
        release_id = release(options, args, revision)
        outcome = {"success": True, "release_id": release_id}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Release #{request_id} failed: {exc}", file=sys.stderr)
        outcome = {"success": False}
    print(json.dumps(api(args.port, request_id, "finish", token, {**outcome, "lease": options["lease"]})))
    return 0 if outcome["success"] else 1


def poll(args, token):
    print(f"Polling for queued releases every {args.poll_seconds:.0f}s. Ctrl-C to stop.", file=sys.stderr)
    while True:
        try:
            request_id = next_queued(args.port, token)
            if request_id is not None:
                run_once(request_id, args, token)
                continue
        except (OSError, ValueError, HTTPError, URLError, subprocess.SubprocessError) as exc:
            print(f"Poll iteration failed: {exc}", file=sys.stderr)
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
