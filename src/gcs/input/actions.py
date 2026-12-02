import logging

from gcs.core.events import (
    ActionTriggered,
    AxesChanged,
    ButtonPressed,
    ButtonReleased,
    KeyDown,
    KeyUp,
    MotionCommand,
    ProfileChanged,
)

log = logging.getLogger(__name__)

MOTION_AXES = ("surge", "sway", "heave", "yaw")

# Actions that mean "move while this button or key is held".
MOTION_ACTIONS = {
    "surge_forward": ("surge", 1),
    "surge_back": ("surge", -1),
    "sway_right": ("sway", 1),
    "sway_left": ("sway", -1),
    "heave_up": ("heave", 1),
    "heave_down": ("heave", -1),
    "yaw_right": ("yaw", 1),
    "yaw_left": ("yaw", -1),
}


class ActionMapper:
    """Reads the raw input events and the active profile, and announces what the pilot wants.

    - MotionCommand: the combined surge / sway / heave / yaw, whenever it changes.
    - ActionTriggered: one-shot actions such as "arm" or "mode_manual", once per press.
    Everything here runs on the bus thread, one event at a time, so it needs no locks.
    """

    def __init__(self, bus, profiles):
        self._bus = bus
        self._profiles = profiles
        self._mapping = profiles.get_mapping()
        self._axes = {}
        self._keys = set()
        self._buttons = set()
        self._last = (0.0, 0.0, 0.0, 0.0)
        bus.subscribe(AxesChanged, self._on_axes)
        bus.subscribe(KeyDown, self._on_key_down)
        bus.subscribe(KeyUp, self._on_key_up)
        bus.subscribe(ButtonPressed, self._on_button_pressed)
        bus.subscribe(ButtonReleased, self._on_button_released)
        bus.subscribe(ProfileChanged, self._on_profile_changed)

    def _on_axes(self, event):
        self._axes = dict(event.axes)
        self._update_motion()

    def _on_key_down(self, event):
        self._keys.add(event.key)
        self._trigger(self._mapping.get("keys", {}).get(event.key))
        self._update_motion()

    def _on_key_up(self, event):
        self._keys.discard(event.key)
        self._update_motion()

    def _on_button_pressed(self, event):
        self._buttons.add(event.button)
        self._trigger(self._mapping.get("buttons", {}).get(event.button))
        self._update_motion()

    def _on_button_released(self, event):
        self._buttons.discard(event.button)
        self._update_motion()

    def _on_profile_changed(self, event):
        self._mapping = self._profiles.get_mapping()
        self._update_motion()

    def _trigger(self, action):
        # Motion actions are handled by _update_motion; everything else is a one-shot.
        if action and action not in MOTION_ACTIONS:
            self._bus.publish(ActionTriggered(action))

    def _update_motion(self):
        totals = dict.fromkeys(MOTION_AXES, 0.0)
        invert = set(self._mapping.get("invert", []))

        for stick, target in self._mapping.get("axes", {}).items():
            if target in totals:
                value = self._axes.get(stick, 0)
                if stick in invert:
                    value = -value
                totals[target] += value

        held = [
            self._mapping.get("keys", {}).get(key) for key in self._keys
        ] + [
            self._mapping.get("buttons", {}).get(button) for button in self._buttons
        ]
        for action in held:
            if action in MOTION_ACTIONS:
                axis, sign = MOTION_ACTIONS[action]
                totals[axis] += sign

        motion = tuple(max(-1.0, min(1.0, float(totals[axis]))) for axis in MOTION_AXES)
        if motion != self._last:
            self._last = motion
            self._bus.publish(MotionCommand(*motion))