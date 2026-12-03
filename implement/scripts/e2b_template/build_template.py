#!/usr/bin/env python3
"""Build the sandbox template that `node3 --sandbox e2b` runs in: a machine with a running Docker daemon.

usage: build_template.py [--name node3-docker] [--base quickstart] [--cpus 2] [--memory-mb 8192]
                         [--index https://index.example] [--header Name=value ...]

Needs the e2b package and the usual E2B settings in the environment (E2B_API_KEY, E2B_API_URL,
E2B_DOMAIN; SSL_CERT_FILE where the service has its own certificate authority).

The template is built on top of an existing one (--base), which must be Debian or Ubuntu with apt and
python3 working: Docker comes from the distribution's docker.io package. What goes into it:

  start.sh        the template's start command: the daemon, its image store in memory, the relay
  ready.sh        node3 runs it in every new sandbox: proxy settings for the daemon, builds, containers
  index_relay.py  --index names a package index server that needs this machine's certificates; image
                  builds then reach it over plain HTTP at http://172.17.0.1:3141 (same paths)

One build at a time; a build that fails or takes longer than --minutes is deleted again.
"""

import argparse
import signal
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# daemon.json: the builder that newer Docker versions use by default, so that a Dockerfile means the same here
INSTALL = ("export DEBIAN_FRONTEND=noninteractive && apt-get update -qq && "
           "apt-get install -y -qq --no-install-recommends docker.io && "
           "(systemctl disable docker.service docker.socket containerd.service > /dev/null 2>&1 || true) && "
           "rm -rf /var/lib/apt/lists/* && mkdir -p /opt/node3 /etc/docker && "
           """echo '{"features": {"buildkit": true}}' > /etc/docker/daemon.json""")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--name", default="node3-docker")
    ap.add_argument("--base", default="quickstart", help="an existing template to build on")
    ap.add_argument("--cpus", type=int, default=2)
    ap.add_argument("--memory-mb", type=int, default=8192)
    ap.add_argument("--index", default="", help="package index server to relay, e.g. https://index.example")
    ap.add_argument("--header", action="append", default=[], help="extra API header, Name=value (may repeat)")
    ap.add_argument("--minutes", type=float, default=15.0)
    args = ap.parse_args(argv)

    from e2b import ConnectionConfig, Template
    from e2b.api.client.api.templates import delete_templates_template_id
    from e2b.api.client_sync import get_api_client

    headers = dict(h.split("=", 1) for h in args.header)
    # seen by the start command only: a sandbox's own commands do not get the template's variables
    envs = {"INDEX_UPSTREAM": args.index.rstrip("/")} if args.index else {}
    template = (Template(file_context_path=str(HERE)).from_template(args.base).set_user("root").set_workdir("/root")
                .run_cmd(INSTALL)
                .copy("start.sh", "/opt/node3/start.sh", mode=0o755)
                .copy("ready.sh", "/opt/node3/ready.sh", mode=0o755)
                .copy("index_relay.py", "/opt/node3/index_relay.py"))
    if envs:
        template = template.set_envs(envs)
    template = template.set_start_cmd("/opt/node3/start.sh", "test -e /run/node3-docker-ready")

    def stop(*_):  # so that Ctrl-C and `timeout` also reach the clean-up below
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    started, info, done = time.time(), None, False
    try:
        info = Template.build_in_background(template, args.name, cpu_count=args.cpus, memory_mb=args.memory_mb, api_headers=headers)
        seen = 0
        while time.time() - started < args.minutes * 60:
            status = Template.get_build_status(info, logs_offset=seen, api_headers=headers)
            for entry in status.log_entries:
                print(f"  [{time.time() - started:6.1f}s] {str(entry.message)[:200]}", flush=True)
            seen += len(status.log_entries)
            state = getattr(status.status, "value", str(status.status))
            if state == "ready":
                done = True
                break
            if state == "error":
                reason = status.reason.message if status.reason else "no reason given"
                print(f"build failed: {reason}", file=sys.stderr)
                break
            time.sleep(2)
        else:
            print(f"build not finished after {args.minutes:g} minutes", file=sys.stderr)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
    finally:
        if info is not None and not done:
            res = delete_templates_template_id.sync_detailed(info.template_id, client=get_api_client(ConnectionConfig(api_headers=headers)))
            print(f"unfinished template deleted (HTTP {res.status_code})", file=sys.stderr)
    if done:
        print(f"template {args.name} is ready ({time.time() - started:.0f}s): {args.cpus} cpu, {args.memory_mb} MB")
    return 0 if done else 1


if __name__ == "__main__":
    raise SystemExit(main())
