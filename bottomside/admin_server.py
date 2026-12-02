"""Bottomside admin server. Runs on the ROV's computer (for example a Raspberry Pi).

It listens on its OWN TCP port, separate from the MAVLink / payload traffic, and understands a
tiny fixed set of commands: status, reboot, poweroff and restart_service. Only services that are
listed in the config file can be restarted. Python standard library only.

    sudo python3 admin_server.py --config admin_server.json
    python3 admin_server.py --config admin_server.json --dry-run     (prints, does nothing)

Protocol: one line of JSON in, one line of JSON out, then the connection closes.
    request : {"token": "...", "command": "status"}
              {"token": "...", "command": "restart_service", "service": "bridge"}
    reply   : {"ok": true, "command": "status", "detail": "...", "data": {...}}
"""
import argparse
import hmac
import json
import logging
import os
import shutil
import socketserver
import subprocess
import threading
import time

log = logging.getLogger("admin_server")

COMMANDS = ("status", "reboot", "poweroff", "restart_service")
MAX_REQUEST_BYTES = 4096
CLIENT_TIMEOUT = 5.0
BAD_TOKEN_DELAY = 0.5


def run_command(argv, timeout):
    """Run a program (never through a shell) and return the finished process."""
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


class _DryRunProcess:
    returncode = 0
    stdout = "dry-run"
    stderr = ""


def dry_run_command(argv, timeout):
    log.warning("DRY RUN: would run %s", argv)
    return _DryRunProcess()


class AdminServer:
    def __init__(self, host, port, token, services=None, dry_run=False,
                 runner=None, shutdown_delay=1.0):
        if not token:
            raise ValueError("a token is required")
        self._token = str(token)
        self._services = dict(services or {})    # friendly name -> systemd unit
        self._dry_run = dry_run
        self._run = runner or (dry_run_command if dry_run else run_command)
        self._shutdown_delay = shutdown_delay
        self._started = time.time()
        self._server = _Server((host, port), _Handler, self)
        self._thread = None

    @property
    def address(self):
        return self._server.server_address

    def serve_forever(self):
        log.info("admin server on %s:%s%s", *self.address, " (DRY RUN)" if self._dry_run else "")
        self._server.serve_forever()

    def start_in_thread(self):
        self._thread = threading.Thread(target=self.serve_forever, name="admin-server", daemon=True)
        self._thread.start()

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    # ---------- one request ----------

    def handle_request(self, request):
        """Turn one decoded request into a reply dict. No sockets here, so it is easy to test."""
        if not isinstance(request, dict):
            return self._error("?", "request must be a JSON object")
        command = request.get("command")
        supplied = request.get("token")
        if not isinstance(supplied, str) or not hmac.compare_digest(supplied, self._token):
            log.warning("rejected a request with a bad token (command=%r)", command)
            time.sleep(BAD_TOKEN_DELAY)
            return self._error(command, "bad token")
        if command not in COMMANDS:
            return self._error(command, f"unknown command (allowed: {', '.join(COMMANDS)})")

        if command == "status":
            return {"ok": True, "command": command, "detail": "status", "data": self._status()}
        if command == "restart_service":
            return self._restart_service(request.get("service"))
        argv = ["systemctl", "reboot" if command == "reboot" else "poweroff"]
        self._later(argv)
        return {"ok": True, "command": command,
                "detail": f"{command} in {self._shutdown_delay:g} s", "data": {}}

    def _error(self, command, detail):
        return {"ok": False, "command": command, "detail": detail, "data": {}}

    def _later(self, argv):
        """Run a command after a short delay so the reply can reach the client first."""
        def go():
            log.warning("running %s", argv)
            try:
                self._run(argv, 30)
            except Exception:
                log.exception("%s failed", argv)
        timer = threading.Timer(self._shutdown_delay, go)
        timer.daemon = True
        timer.start()

    def _restart_service(self, name):
        if not isinstance(name, str) or name not in self._services:
            allowed = ", ".join(sorted(self._services)) or "none"
            return self._error("restart_service", f"service not allowed (allowed: {allowed})")
        unit = self._services[name]
        try:
            done = self._run(["systemctl", "restart", unit], 30)
        except Exception as error:
            return self._error("restart_service", f"could not run systemctl: {error}")
        if done.returncode == 0:
            log.info("restarted %s (%s)", name, unit)
            return {"ok": True, "command": "restart_service",
                    "detail": f"restarted {name}", "data": {}}
        message = (done.stderr or done.stdout or "").strip() or f"exit code {done.returncode}"
        return self._error("restart_service", f"restart of {name} failed: {message}")

    # ---------- status ----------

    def _status(self):
        data = {
            "hostname": os.uname().nodename if hasattr(os, "uname") else "unknown",
            "server_uptime_s": round(time.time() - self._started),
            "dry_run": self._dry_run,
        }
        data.update(_system_info())
        data["services"] = {
            name: self._service_state(unit) for name, unit in self._services.items()
        }
        return data

    def _service_state(self, unit):
        if self._dry_run:
            return "dry-run"
        try:
            done = self._run(["systemctl", "is-active", unit], 3)
            return (done.stdout or "").strip() or "unknown"
        except Exception:
            return "unknown"


def _system_info():
    info = {}
    try:
        with open("/proc/uptime") as f:
            info["uptime_s"] = round(float(f.read().split()[0]))
    except (OSError, ValueError, IndexError):
        pass
    try:
        info["load_1m"] = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):
        pass
    try:
        values = {}
        with open("/proc/meminfo") as f:
            for line in f:
                key, _, rest = line.partition(":")
                values[key] = int(rest.split()[0])
        free = values["MemAvailable"] / values["MemTotal"]
        info["memory_used_percent"] = round(100 * (1 - free), 1)
    except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError):
        pass
    try:
        usage = shutil.disk_usage("/")
        info["disk_used_percent"] = round(100 * usage.used / usage.total, 1)
    except OSError:
        pass
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            info["cpu_temp_c"] = round(int(f.read().strip()) / 1000.0, 1)
    except (OSError, ValueError):
        pass
    return info


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, handler, admin):
        self.admin = admin
        super().__init__(address, handler)


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(CLIENT_TIMEOUT)
        try:
            line = self.rfile.readline(MAX_REQUEST_BYTES + 1)
            if len(line) > MAX_REQUEST_BYTES:
                reply = self.server.admin._error("?", "request too long")
            else:
                try:
                    reply = self.server.admin.handle_request(json.loads(line.decode("utf-8")))
                except (ValueError, UnicodeDecodeError):
                    reply = self.server.admin._error("?", "request is not valid JSON")
            self.wfile.write(json.dumps(reply).encode("utf-8") + b"\n")
        except OSError:
            pass   # the client went away or timed out


def main():
    parser = argparse.ArgumentParser(description="ROV bottomside admin server")
    parser.add_argument("--config", default="admin_server.json")
    parser.add_argument("--dry-run", action="store_true",
                        help="log commands instead of running them")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s")
    with open(args.config) as f:
        config = json.load(f)
    server = AdminServer(
        config.get("host", "0.0.0.0"),
        config.get("port", 7788),
        config["token"],
        config.get("services", {}),
        dry_run=args.dry_run or config.get("dry_run", False),
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()