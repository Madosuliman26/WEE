class MotionCommand:
    """The motion the pilot is asking for. Every value is between -1 and 1."""

    def __init__(self, surge=0.0, sway=0.0, heave=0.0, yaw=0.0):
        self.surge = surge    # forward (+) / back (-)
        self.sway = sway      # right (+) / left (-)
        self.heave = heave    # up (+) / down (-)
        self.yaw = yaw        # turn right (+) / left (-)

    def as_tuple(self):
        return (self.surge, self.sway, self.heave, self.yaw)

    def __repr__(self):
        return (f"MotionCommand(surge={self.surge}, sway={self.sway}, "
                f"heave={self.heave}, yaw={self.yaw})")


class ActionTriggered:
    """A one-shot action from a button or key, for example "arm" or "claw_toggle"."""

    def __init__(self, action):
        self.action = action

    def __repr__(self):
        return f"ActionTriggered(action={self.action})"


class LinkStatus:
    """The vehicle link went up or down (decided by the heartbeat)."""

    def __init__(self, connected, system_id=None, component_id=None, reason=""):
        self.connected = connected
        self.system_id = system_id
        self.component_id = component_id
        self.reason = reason

    def __repr__(self):
        return f"LinkStatus(connected={self.connected}, reason={self.reason})"


class Telemetry:
    """The latest values from the vehicle. A value is None until the vehicle has sent it."""

    def __init__(self, armed, mode, depth_m, alt_m, battery_v, heartbeat_age):
        self.armed = armed
        self.mode = mode
        self.depth_m = depth_m          # metres below the surface (positive = deeper)
        self.alt_m = alt_m              # altitude exactly as the vehicle reports it
        self.battery_v = battery_v
        self.heartbeat_age = heartbeat_age  # seconds since the last heartbeat

    def __repr__(self):
        return (f"Telemetry(armed={self.armed}, mode={self.mode}, depth_m={self.depth_m}, "
                f"battery_v={self.battery_v})")


class CommandResult:
    """The outcome of an arm, disarm or mode-change request."""

    def __init__(self, name, ok, detail):
        self.name = name
        self.ok = ok
        self.detail = detail

    def __repr__(self):
        return f"CommandResult(name={self.name}, ok={self.ok}, detail={self.detail})"


class FailsafeAlert:
    """The failsafe switched on: the vehicle is being told to stop."""

    def __init__(self, reason, message):
        self.reason = reason    # "link_lost" or "input_lost"
        self.message = message

    def __repr__(self):
        return f"FailsafeAlert(reason={self.reason})"


class FailsafeCleared:
    def __init__(self, reason):
        self.reason = reason

    def __repr__(self):
        return f"FailsafeCleared(reason={self.reason})"