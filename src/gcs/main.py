import logging
import signal
import threading
import time

from gcs.core.config import ConfigManager
from gcs.core.event_bus import EventBus
from gcs.core.events import (
    AdminResult,
    AxesChanged,
    ButtonPressed,
    ButtonReleased,
    ControllerConnected,
    ControllerDisconnected,
    KeyDown,
    KeyUp,
    ProfileChanged,
    Telemetry,
)
from gcs.core.logging_setup import setup_logging
from gcs.input.actions import ActionMapper
from gcs.input.controller import ControllerInput
from gcs.input.keyboard import KeyboardInput
from gcs.input.profiles import ProfileManager
from gcs.input.service import InputService
from gcs.link.admin_client import AdminClient
from gcs.link.admin_service import AdminService
from gcs.link.vehicle import VehicleLink

log = logging.getLogger(__name__)


def on_profile_changed(event):
    log.info("profile is now %s (%s)", event.profile, event.reason)


def on_controller_connected(event):
    log.info("controller connected: %s", event.name)


def on_controller_disconnected(event):
    log.warning("controller disconnected: %s", event.name)


def on_button_pressed(event):
    log.info("button %s is pressed", event.button)


def on_button_released(event):
    log.info("button %s is released", event.button)


def on_key_down(event):
    log.info("key %s is down", event.key)


def on_key_up(event):
    log.info("key %s is up", event.key)


def on_axes_changed(event):
    if not event.axes:
        log.info("axes: no controller")
        return
    active = {name: value for name, value in event.axes.items() if value != 0}
    log.info("axes: %s", active if active else "centered")


def on_admin_result(event):
    log.info("admin %s -> %s: %s", event.command, "ok" if event.ok else "FAILED", event.detail)
    if event.command == "status" and event.data:
        log.info("bottomside status: %s", event.data)


class TelemetryLogger:
    """Logs armed / mode changes right away and the depth every couple of seconds."""

    def __init__(self, every_seconds=2.0):
        self._every = every_seconds
        self._armed = None
        self._mode = None
        self._next = 0.0

    def __call__(self, event):
        if event.armed != self._armed or event.mode != self._mode:
            self._armed, self._mode = event.armed, event.mode
            log.info("vehicle: armed=%s mode=%s", event.armed, event.mode)
        now = time.monotonic()
        if now >= self._next:
            self._next = now + self._every
            depth = "?" if event.depth_m is None else f"{event.depth_m:.2f} m"
            battery = "?" if event.battery_v is None else f"{event.battery_v:.1f} V"
            log.info("telemetry: depth=%s battery=%s heartbeat %.1f s ago",
                     depth, battery, event.heartbeat_age)


def main():
    config = ConfigManager("config/settings.json")
    config.load()
    setup_logging(
        level=config.get("logging.level", "INFO"),
        log_file=config.get("logging.file", "logs/gcs.log"),
        max_bytes=config.get("logging.max_bytes", 1_000_000),
        backup_count=config.get("logging.backup_count", 3),
    )
    log.info("starting")

    stop_event = threading.Event()
    signal.signal(signal.SIGINT, lambda signum, frame: stop_event.set())

    bus = EventBus(queue_size=config.get("bus.queue_size", 1000))
    bus.subscribe(ProfileChanged, on_profile_changed)
    bus.subscribe(ControllerConnected, on_controller_connected)
    bus.subscribe(ControllerDisconnected, on_controller_disconnected)
    bus.subscribe(ButtonPressed, on_button_pressed)
    bus.subscribe(ButtonReleased, on_button_released)
    bus.subscribe(KeyDown, on_key_down)
    bus.subscribe(KeyUp, on_key_up)
    bus.subscribe(AxesChanged, on_axes_changed)
    bus.subscribe(Telemetry, TelemetryLogger())
    bus.subscribe(AdminResult, on_admin_result)

    profiles = ProfileManager("config/profiles.json", bus)
    profiles.load()
    ActionMapper(bus, profiles)          # turns inputs + the active profile into actions

    vehicle = None
    if config.get("vehicle.enabled", True):
        vehicle = VehicleLink(
            bus,
            connection=config.get("vehicle.connection", "udpin:0.0.0.0:14550"),
            control_mode=config.get("vehicle.control_mode", "manual_control"),
            control_rate_hz=config.get("vehicle.control_rate_hz", 20),
            telemetry_rate_hz=config.get("vehicle.telemetry_rate_hz", 5),
            gain=config.get("vehicle.gain", 0.5),
            invert=config.get("vehicle.invert", []),
            heartbeat_timeout=config.get("vehicle.heartbeat_timeout", 3.0),
            ack_timeout=config.get("vehicle.ack_timeout", 2.0),
            confirm_timeout=config.get("vehicle.confirm_timeout", 3.0),
            command_retries=config.get("vehicle.command_retries", 3),
        )

    admin = None
    if config.get("admin.enabled", True):
        admin = AdminService(bus, AdminClient(
            config.get("admin.host", "192.168.2.2"),
            config.get("admin.port", 7788),
            config.get("admin.token", ""),
            config.get("admin.timeout", 5.0),
        ))

    bus.start()

    devices = [
        ControllerInput(deadzone=config.get("input.default_deadzone", 0.5)),
        KeyboardInput(),
    ]
    service = InputService(devices, bus, rate_hz=config.get("input.rate_hz", 50))
    service.start()
    if vehicle is not None:
        vehicle.start()
    if admin is not None:
        admin.start()

    log.info("running - press Ctrl+C to stop")
    try:
        while not stop_event.is_set():
            profiles.check_for_changes()
            stop_event.wait(0.5)
    finally:
        log.info("shutting down")
        service.stop()                  # stop creating input first
        if vehicle is not None:
            vehicle.stop()              # leaves the vehicle with neutral commands
        if admin is not None:
            admin.stop()
        for device in devices:
            device.close()
        bus.stop()
        log.info("stopped")


if __name__ == "__main__":
    main()