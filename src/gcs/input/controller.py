import logging
import time

import pyglet

# pyglet's device scan runs a Windows WMI query on EVERY call, just to spot Xbox (XInput)
# pads. That query is very slow (hundreds of ms to seconds) and it froze the input loop
# once a second. Turning XInput off skips it. Side effect: Xbox pads would be read through
# DirectInput instead. This line must stay above the pyglet.input imports below.
pyglet.options["win32_disable_xinput"] = True

from pyglet.input.base import Controller  # noqa: E402
from pyglet.input.controller import get_mapping  # noqa: E402
from pyglet.libs.win32 import dinput  # noqa: E402

from gcs.input.base import InputDevice

log = logging.getLogger(__name__)

RESCAN_SECONDS = 1.0
SLOW_SCAN_SECONDS = 1  # warn if a scan takes longer than this
TRIGGER_THRESHOLD = 0.5
GAMEPAD_TYPES = (
    dinput.DI8DEVTYPE_JOYSTICK,
    dinput.DI8DEVTYPE_1STPERSON,
    dinput.DI8DEVTYPE_GAMEPAD,
    dinput.DI8DEVTYPE_SUPPLEMENTAL,
)

# pyglet's Controller uses one standard set of names (Xbox style).
BUTTONS = (
    "a", "b", "x", "y", "back", "start", "guide",
    "leftshoulder", "rightshoulder", "leftstick", "rightstick",
)
STICKS = ("leftx", "lefty", "rightx", "righty")
TRIGGERS = ("lefttrigger", "righttrigger")  # L2 and R2, treated as buttons

# For PlayStation pads we rename them to the labels printed on the pad.
PS_NAMES = {
    "a": "cross",
    "b": "circle",
    "x": "square",
    "y": "triangle",
    "leftshoulder": "l1",
    "rightshoulder": "r1",
    "leftstick": "l3",
    "rightstick": "r3",
    "back": "share",
    "start": "options",
    "guide": "ps",
    "lefttrigger": "l2",
    "righttrigger": "r2",
}
PLAYSTATION_WORDS = (
    "ps3", "ps4", "ps5", "dualshock", "dualsense", "playstation", "wireless controller",
)


def is_playstation(*names):
    """True if any of the given model names looks like a PlayStation pad."""
    text = " ".join(name.lower() for name in names if name)
    return any(word in text for word in PLAYSTATION_WORDS)


def axis_to_direction(value, deadzone):
    """Turn an analogue axis into -1, 0 or 1. Inside the dead-zone it is 0."""
    if not 0 <= deadzone < 1:
        raise ValueError("deadzone must be at least 0 and less than 1")
    if value > deadzone:
        return 1
    if value < -deadzone:
        return -1
    return 0


class ControllerInput(InputDevice):
    def __init__(self, deadzone=0.5):
        self._deadzone = deadzone
        self._controller = None
        self._device_name = None
        self._rename = {}
        self._unmapped = set()
        self._last_scan = 0.0
        self._loop = pyglet.app.platform_event_loop
        self._loop.start()
        self._scan(force=True)

    @property
    def name(self):
        return "controller"

    @property
    def connected(self):
        return self._controller is not None

    @property
    def controller_name(self):
        return self._device_name

    @staticmethod
    def _attached_gamepads():
        """A fresh scan of the gamepads attached right now (this is what makes hot-plug work)."""
        return [
            device
            for device in pyglet.input.get_devices()
            if getattr(device, "_type", None) in GAMEPAD_TYPES
        ]

    def _scan(self, force=False):
        now = time.monotonic()
        if not force and now - self._last_scan < RESCAN_SECONDS:
            return
        self._last_scan = now
        try:
            gamepads = self._attached_gamepads()
        except Exception:
            log.exception("scanning for controllers failed")
            return
        took = time.monotonic() - now
        if took > SLOW_SCAN_SECONDS:
            log.warning("scanning for controllers took %.0f ms", took * 1000)
        log.debug("attached controllers: %s", [device.name for device in gamepads])

        if self._controller is not None:
            if self._device_name not in [device.name for device in gamepads]:
                self._disconnect("it is no longer attached")
        elif gamepads:
            self._connect(gamepads[0])

    def _connect(self, device):
        mapping = get_mapping(device.get_guid())
        if mapping is None:
            if device.name not in self._unmapped:
                self._unmapped.add(device.name)
                log.warning("no controller mapping for %s (guid %s)", device.name, device.get_guid())
            return
        try:
            controller = Controller(device, mapping)
            controller.open()
        except Exception:
            log.exception("could not open controller %s", device.name)
            return
        self._controller = controller
        self._device_name = device.name
        self._rename = PS_NAMES if is_playstation(device.name, controller.name) else {}
        log.info("controller connected: %s (mapped as %s)", device.name, controller.name)

    def _disconnect(self, reason):
        log.warning("controller disconnected: %s (%s)", self._device_name, reason)
        try:
            self._controller.close()
        except Exception:
            log.debug("closing the old controller failed", exc_info=True)
        self._controller = None
        self._device_name = None
        self._rename = {}

    def poll(self):
        pyglet.clock.tick()
        self._loop.step(0.001)
        self._scan()
        if self._controller is None:
            return None
        try:
            return self._read()
        except Exception:
            log.exception("reading the controller failed")
            self._disconnect("reading it raised an error")
            return None

    def _read(self):
        controller = self._controller
        pressed = [name for name in BUTTONS if getattr(controller, name)]
        for name in TRIGGERS:
            if getattr(controller, name) > TRIGGER_THRESHOLD:
                pressed.append(name)
        pressed = [self._rename.get(name, name) for name in pressed]

        dpad_x = getattr(controller, "dpadx", 0)
        dpad_y = getattr(controller, "dpady", 0)
        if dpad_y > 0:
            pressed.append("dpup")
        elif dpad_y < 0:
            pressed.append("dpdown")
        if dpad_x < 0:
            pressed.append("dpleft")
        elif dpad_x > 0:
            pressed.append("dpright")

        axes = {
            stick: axis_to_direction(getattr(controller, stick), self._deadzone)
            for stick in STICKS
        }
        return {"buttons": pressed, "axes": axes}

    def close(self):
        if self._controller is not None:
            self._disconnect("shutting down")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    controller = ControllerInput(deadzone=0.5)
    print("press buttons, unplug and replug the pad (40 seconds)")
    for _ in range(400):
        print(controller.poll(), "          ", end="\r")
        time.sleep(0.1)
    print()
    controller.close()
