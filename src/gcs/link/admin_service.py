import logging
import queue
import threading

from gcs.core.events import AdminRequested, AdminResult

log = logging.getLogger(__name__)


class AdminService:
    """Listens for AdminRequested events, asks the server, and answers with AdminResult.

    The network call runs on its own thread so a slow bottomside never blocks the event bus.
    """

    def __init__(self, bus, client):
        self._bus = bus
        self._client = client
        self._requests = queue.Queue()
        self._stop = threading.Event()
        self._thread = None
        bus.subscribe(AdminRequested, self._on_request)

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="admin", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _on_request(self, event):
        self._requests.put(event)

    def _run(self):
        while not self._stop.is_set():
            try:
                request = self._requests.get(timeout=0.1)
            except queue.Empty:
                continue
            reply = self._client.request(request.command, request.service)
            ok = bool(reply.get("ok"))
            detail = str(reply.get("detail", ""))
            (log.info if ok else log.warning)("admin %s: %s", request.command, detail)
            self._bus.publish(AdminResult(request.command, ok, detail, reply.get("data")))