"""Small command line for the bottomside admin server.

    python -m gcs.admin_cli status
    python -m gcs.admin_cli restart bridge
    python -m gcs.admin_cli reboot --yes
    python -m gcs.admin_cli poweroff --yes
"""
import argparse
import json
import sys

from gcs.core.config import ConfigManager
from gcs.link.admin_client import AdminClient


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gcs.admin_cli")
    parser.add_argument("command", choices=["status", "restart", "reboot", "poweroff"])
    parser.add_argument("service", nargs="?", help="service name (for restart)")
    parser.add_argument("--yes", action="store_true", help="confirm reboot / poweroff")
    parser.add_argument("--config", default="config/settings.json")
    args = parser.parse_args(argv)

    config = ConfigManager(args.config)
    config.load()
    client = AdminClient(
        config.get("admin.host", "192.168.2.2"),
        config.get("admin.port", 7788),
        config.get("admin.token", ""),
        config.get("admin.timeout", 5.0),
    )

    if args.command in ("reboot", "poweroff") and not args.yes:
        print(f"{args.command} needs --yes")
        return 2
    if args.command == "restart":
        if not args.service:
            print("restart needs a service name")
            return 2
        reply = client.restart_service(args.service)
    else:
        reply = getattr(client, args.command)()

    print(json.dumps(reply, indent=2))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())