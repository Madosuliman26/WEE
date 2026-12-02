import json
import logging
import socket

log = logging.getLogger(__name__)

MAX_REPLY_BYTES = 65536


class AdminClient:
    """Talks to the bottomside admin server (bottomside/admin_server.py).

    Every request opens a short TCP connection, sends one line of JSON and reads one line back.
    It never raises: problems come back as {"ok": False, "detail": "..."}.
    """

    def __init__(self, host, port, token, timeout=5.0):
        self._host = host
        self._port = port
        self._token = token
        self._timeout = timeout

    def request(self, command, service=None):
        payload = {"token": self._token, "command": command}
        if service is not None:
            payload["service"] = service
        try:
            with socket.create_connection((self._host, self._port), timeout=self._timeout) as sock:
                sock.settimeout(self._timeout)
                sock.sendall(json.dumps(payload).encode("utf-8") + b"\n")
                data = b""
                while not data.endswith(b"\n") and len(data) < MAX_REPLY_BYTES:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            reply = json.loads(data.decode("utf-8"))
            if not isinstance(reply, dict):
                raise ValueError("reply is not a JSON object")
            return reply
        except (OSError, ValueError) as error:
            log.warning("admin %s failed: %s", command, error)
            return {"ok": False, "command": command, "detail": f"{type(error).__name__}: {error}"}

    def status(self):
        return self.request("status")

    def reboot(self):
        return self.request("reboot")

    def poweroff(self):
        return self.request("poweroff")

    def restart_service(self, name):
        return self.request("restart_service", name)