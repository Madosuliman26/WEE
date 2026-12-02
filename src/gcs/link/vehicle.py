import logging
import os
import queue
import threading
import time

os.environ.setdefault("MAVLINK20", "1")  # must be set before pymavlink is imported
from pymavlink import mavutil  # noqa: E402

from gcs.core.events import (  # noqa: E402
    ActionTriggered,
    CommandResult,
    ControllerConnected,
    ControllerDisconnected,
    FailsafeAlert,
    FailsafeCleared,
    LinkStatus,
    MotionCommand,
    Telemetry,
)
from gcs.link.control import NEUTRAL, motion_to_manual_control, motion_to_rc_override  # noqa: E402

log = logging.getLogger(__name__)
mavlink = mavutil.mavlink

LOOP_SECONDS = 0.02          # the link thread wakes up 50 times a second
HEARTBEAT_SECONDS = 1.0      # how often we tell the vehicle that the GCS is alive
RECONNECT_SECONDS = 2.0
MAX_MESSAGES_PER_STEP = 200
MODE_ALIASES = {"DEPTH_HOLD": "ALT_HOLD"}   # ArduSub calls Depth Hold "ALT_HOLD"


class _Command:
    """One arm / disarm / mode request waiting for the vehicle's answer."""

    def __init__(self, name, mav_cmd, params, confirm, done_text, already_text, mode_name=None):
        self.name = name
        self.mav_cmd = mav_cmd
        self.params = list(params) + [0] * (7 - len(params))
        self.confirm = confirm        # function(link) -> True once the heartbeat shows the change
        self.done_text = done_text        # reported when the change is confirmed
        self.already_text = already_text  # reported when the vehicle was already in that state
        self.mode_name = mode_name
        self.attempts = 0
        self.acked = False
        self.ack_deadline = 0.0
        self.confirm_deadline = 0.0


class VehicleLink:
    """Talks MAVLink to the vehicle through MAVProxy's network output.

    One thread ("vehicle") does everything on the socket: it reads messages, sends our
    heartbeat, sends the motion command at a steady rate and runs arm / disarm / mode changes.
    Other threads only hand it work through small, thread-safe calls.
    """

    def __init__(
        self,
        bus,
        connection="udpin:0.0.0.0:14550",
        control_mode="manual_control",
        control_rate_hz=20,
        telemetry_rate_hz=5,
        gain=0.5,
        invert=(),
        heartbeat_timeout=3.0,
        ack_timeout=2.0,
        confirm_timeout=3.0,
        command_retries=3,
        connect=None,
        clock=time.monotonic,
    ):
        if control_rate_hz <= 0 or telemetry_rate_hz <= 0:
            raise ValueError("rates must be greater than zero")
        if control_mode not in ("manual_control", "rc_override"):
            raise ValueError("control_mode must be manual_control or rc_override")
        self._bus = bus
        self._connection = connection
        self._control_mode = control_mode
        self._control_period = 1.0 / control_rate_hz
        self._telemetry_period = 1.0 / telemetry_rate_hz
        self._gain = gain
        self._invert = tuple(invert)
        self._heartbeat_timeout = heartbeat_timeout
        self._ack_timeout = ack_timeout
        self._confirm_timeout = confirm_timeout
        self._retries = command_retries
        self._connect_fn = connect or mavutil.mavlink_connection
        self._clock = clock

        self._lock = threading.Lock()
        self._motion = NEUTRAL
        self._failsafe = set()

        self._conn = None
        self._stop = threading.Event()
        self._thread = None
        self._pending = queue.Queue()
        self._active = None

        # What we know about the vehicle (only the link thread writes these).
        self._target_system = None
        self._target_component = None
        self._vehicle_type = None
        self._last_heartbeat = None
        self._connected = False
        self._ever_connected = False
        self._streams_requested = False
        self._armed = None
        self._mode = None
        self._alt = None
        self._battery = None
        self._last_text = ""

        self._next_connect = 0.0
        self._next_heartbeat = 0.0
        self._next_motion = 0.0
        self._next_telemetry = 0.0

        bus.subscribe(MotionCommand, self._on_motion)
        bus.subscribe(ActionTriggered, self._on_action)
        bus.subscribe(ControllerConnected, self._on_controller_connected)
        bus.subscribe(ControllerDisconnected, self._on_controller_disconnected)

    # ---------- public ----------

    @property
    def connected(self):
        return self._connected

    @property
    def armed(self):
        return self._armed

    @property
    def mode(self):
        return self._mode

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="vehicle", daemon=True)
        self._thread.start()
        log.info("vehicle link started (%s, %s)", self._connection, self._control_mode)

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        self._shutdown_connection()

    def arm(self):
        if not self._allow_arming():
            return
        self._pending.put(_Command(
            "arm", mavlink.MAV_CMD_COMPONENT_ARM_DISARM, [1],
            lambda link: link.armed is True, "armed", "already armed"))

    def disarm(self):
        self._pending.put(_Command(
            "disarm", mavlink.MAV_CMD_COMPONENT_ARM_DISARM, [0],
            lambda link: link.armed is False, "disarmed", "already disarmed"))

    def set_mode(self, name):
        wanted = name.upper()
        wanted = MODE_ALIASES.get(wanted, wanted)
        self._pending.put(_Command(
            f"mode {wanted}", mavlink.MAV_CMD_DO_SET_MODE, [],
            lambda link: link.mode == wanted, f"mode is now {wanted}",
            f"already in mode {wanted}", mode_name=wanted))

    # ---------- bus callbacks (run on the bus thread) ----------

    def _on_motion(self, event):
        with self._lock:
            self._motion = event.as_tuple() if not self._failsafe else NEUTRAL

    def _on_action(self, event):
        action = event.action
        if action == "arm":
            self.arm()
        elif action == "disarm":
            self.disarm()
        elif action.startswith("mode_"):
            self.set_mode(action[len("mode_"):])

    def _on_controller_connected(self, event):
        self._clear_failsafe("input_lost")

    def _on_controller_disconnected(self, event):
        self._add_failsafe("input_lost", f"controller lost: {event.name}")

    # ---------- failsafe ----------

    def _allow_arming(self):
        with self._lock:
            reasons = sorted(self._failsafe)
        if reasons:
            detail = f"failsafe active ({', '.join(reasons)})"
            self._bus.publish(CommandResult("arm", False, detail))
            log.warning("arm refused, failsafe active: %s", reasons)
            return False
        return True

    def _add_failsafe(self, reason, message):
        with self._lock:
            is_new = reason not in self._failsafe
            self._failsafe.add(reason)
            self._motion = NEUTRAL   # so the vehicle does not jump back to old input later
        if is_new:
            log.error("FAILSAFE: %s", message)
            self._bus.publish(FailsafeAlert(reason, message))

    def _clear_failsafe(self, reason):
        with self._lock:
            if reason not in self._failsafe:
                return
            self._failsafe.discard(reason)
        log.warning("failsafe cleared: %s", reason)
        self._bus.publish(FailsafeCleared(reason))

    def _current_motion(self):
        with self._lock:
            return NEUTRAL if self._failsafe else self._motion

    # ---------- the link thread ----------

    def _run(self):
        while not self._stop.is_set():
            try:
                self._step(self._clock())
            except Exception:
                log.exception("vehicle link step failed")
            self._stop.wait(LOOP_SECONDS)

    def _step(self, now):
        """One pass of the loop. Public enough for tests: call it with a fake clock."""
        if self._conn is None:
            self._try_connect(now)
            if self._conn is None:
                return
        self._read_messages(now)
        self._update_link(now)
        self._send_heartbeat(now)
        self._service_command(now)
        self._send_motion(now)
        self._publish_telemetry(now)

    def _try_connect(self, now):
        if now < self._next_connect:
            return
        self._next_connect = now + RECONNECT_SECONDS
        try:
            self._conn = self._connect_fn(self._connection, source_system=255, source_component=190)
            log.info("listening for the vehicle on %s", self._connection)
        except Exception:
            log.exception("could not open %s", self._connection)
            self._conn = None

    def _drop_connection(self):
        self._shutdown_connection()
        self._next_connect = 0.0

    def _shutdown_connection(self):
        conn, self._conn = self._conn, None
        if conn is None:
            return
        if self._target_system is not None:
            for _ in range(3):   # leave the vehicle with neutral commands
                self._send_motion_now(conn, NEUTRAL)
        try:
            conn.close()
        except Exception:
            log.debug("closing the MAVLink connection failed", exc_info=True)

    # ---------- receiving ----------

    def _read_messages(self, now):
        for _ in range(MAX_MESSAGES_PER_STEP):
            try:
                msg = self._conn.recv_match(blocking=False)
            except Exception:
                log.exception("reading MAVLink failed, will reconnect")
                self._drop_connection()
                return
            if msg is None:
                return
            kind = msg.get_type()
            if kind == "HEARTBEAT":
                self._on_heartbeat(msg, now)
            elif kind == "COMMAND_ACK":
                self._on_ack(msg, now)
            elif kind == "VFR_HUD":
                self._alt = msg.alt
            elif kind == "SYS_STATUS":
                if msg.voltage_battery not in (0xFFFF, 65535):
                    self._battery = msg.voltage_battery / 1000.0
            elif kind == "STATUSTEXT":
                self._on_status_text(msg)

    def _on_heartbeat(self, msg, now):
        # Ignore other ground stations and non-autopilot parts (camera, gimbal, ...).
        if msg.type == mavlink.MAV_TYPE_GCS or msg.autopilot == mavlink.MAV_AUTOPILOT_INVALID:
            return
        system, component = msg.get_srcSystem(), msg.get_srcComponent()
        if self._target_system is None:
            self._target_system, self._target_component = system, component
            self._vehicle_type = msg.type
            log.info("vehicle found: system %s, component %s", system, component)
        elif system != self._target_system:
            return
        self._last_heartbeat = now
        self._armed = bool(msg.base_mode & mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
        self._mode = self._mode_names().get(msg.custom_mode, f"MODE_{msg.custom_mode}")

    def _on_ack(self, msg, now):
        cmd = self._active
        if cmd is None or msg.command != cmd.mav_cmd:
            return
        result = msg.result
        if result == mavlink.MAV_RESULT_ACCEPTED:
            cmd.acked = True
            cmd.confirm_deadline = now + self._confirm_timeout
        elif result == mavlink.MAV_RESULT_IN_PROGRESS:
            cmd.ack_deadline = now + self._ack_timeout
        else:
            name = mavlink.enums["MAV_RESULT"].get(result)
            text = name.name.replace("MAV_RESULT_", "") if name else str(result)
            detail = f"vehicle replied {text}"
            if self._last_text:
                detail += f" ({self._last_text})"
            self._finish(cmd, False, detail)

    def _on_status_text(self, msg):
        text = msg.text if isinstance(msg.text, str) else msg.text.decode("utf-8", "replace")
        text = text.rstrip("\x00").strip()
        self._last_text = text
        if msg.severity <= mavlink.MAV_SEVERITY_WARNING:
            log.warning("vehicle: %s", text)
        else:
            log.info("vehicle: %s", text)

    def _mode_names(self):
        try:
            return mavutil.mode_mapping_bynumber(self._vehicle_type) or {}
        except Exception:
            return {}

    # ---------- link health ----------

    def _update_link(self, now):
        alive = (
            self._last_heartbeat is not None
            and now - self._last_heartbeat <= self._heartbeat_timeout
        )
        if alive and not self._connected:
            self._connected = True
            self._ever_connected = True
            log.info("vehicle link UP (system %s, component %s)",
                     self._target_system, self._target_component)
            self._bus.publish(LinkStatus(
                True, self._target_system, self._target_component, "heartbeat"))
            self._clear_failsafe("link_lost")
            self._request_streams()
        elif not alive and self._connected:
            self._connected = False
            self._streams_requested = False
            reason = f"no heartbeat for {self._heartbeat_timeout:g} s"
            log.error("vehicle link DOWN: %s", reason)
            self._bus.publish(LinkStatus(
                False, self._target_system, self._target_component, reason))
            self._add_failsafe("link_lost", reason)

    def _request_streams(self):
        if self._streams_requested:
            return
        self._streams_requested = True
        self._safe_send(
            "request data streams",
            lambda: self._conn.mav.request_data_stream_send(
                self._target_system, self._target_component,
                mavlink.MAV_DATA_STREAM_ALL, 4, 1))

    # ---------- sending ----------

    def _safe_send(self, what, send):
        try:
            send()
            return True
        except Exception:
            log.debug("sending %s failed", what, exc_info=True)
            return False

    def _send_heartbeat(self, now):
        if now < self._next_heartbeat:
            return
        self._next_heartbeat = now + HEARTBEAT_SECONDS
        self._safe_send("heartbeat", lambda: self._conn.mav.heartbeat_send(
            mavlink.MAV_TYPE_GCS, mavlink.MAV_AUTOPILOT_INVALID, 0, 0, mavlink.MAV_STATE_ACTIVE))

    def _send_motion(self, now):
        if now < self._next_motion or self._target_system is None:
            return
        self._next_motion += self._control_period
        if self._next_motion < now:   # we fell behind: do not try to catch up with a burst
            self._next_motion = now + self._control_period
        self._send_motion_now(self._conn, self._current_motion())

    def _send_motion_now(self, conn, motion):
        if self._control_mode == "rc_override":
            channels = motion_to_rc_override(motion, self._gain, self._invert)
            self._safe_send("rc override", lambda: conn.mav.rc_channels_override_send(
                self._target_system, self._target_component, *channels))
        else:
            x, y, z, r = motion_to_manual_control(motion, self._gain, self._invert)
            self._safe_send("manual control", lambda: conn.mav.manual_control_send(
                self._target_system, x, y, z, r, 0))

    # ---------- arm / disarm / mode ----------

    def _service_command(self, now):
        cmd = self._active
        if cmd is None:
            try:
                cmd = self._pending.get_nowait()
            except queue.Empty:
                return
            self._active = cmd
            if not self._connected:
                self._finish(cmd, False, "no vehicle link")
                return
            if cmd.mode_name is not None and not self._resolve_mode(cmd):
                return
            if cmd.confirm(self):
                self._finish(cmd, True, cmd.already_text)
                return
            self._send_command(cmd, now)
            return

        if cmd.confirm(self):                      # the heartbeat shows the change
            self._finish(cmd, True, cmd.done_text)
        elif not self._connected:
            self._finish(cmd, False, "link lost while waiting for the vehicle")
        elif not cmd.acked:
            if now >= cmd.ack_deadline:
                if cmd.attempts < self._retries:
                    self._send_command(cmd, now)
                else:
                    self._finish(cmd, False, f"no COMMAND_ACK after {cmd.attempts} tries")
        elif now >= cmd.confirm_deadline:
            self._finish(
                cmd, False, "vehicle accepted the command but its heartbeat did not change")

    def _resolve_mode(self, cmd):
        ids = {name: number for number, name in self._mode_names().items()}
        if cmd.mode_name not in ids:
            known = ", ".join(sorted(ids))
            self._finish(cmd, False, f"unknown mode {cmd.mode_name} (known: {known})")
            return False
        cmd.params = [mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, ids[cmd.mode_name], 0, 0, 0, 0, 0]
        return True

    def _send_command(self, cmd, now):
        cmd.attempts += 1
        cmd.ack_deadline = now + self._ack_timeout
        self._safe_send(cmd.name, lambda: self._conn.mav.command_long_send(
            self._target_system, self._target_component, cmd.mav_cmd,
            cmd.attempts - 1, *cmd.params))

    def _finish(self, cmd, ok, detail):
        self._active = None
        (log.info if ok else log.warning)("%s: %s", cmd.name, detail)
        self._bus.publish(CommandResult(cmd.name, ok, detail))

    # ---------- telemetry ----------

    def _publish_telemetry(self, now):
        if not self._connected or now < self._next_telemetry:
            return
        self._next_telemetry = now + self._telemetry_period
        alt = self._alt
        self._bus.publish(Telemetry(
            armed=self._armed,
            mode=self._mode,
            depth_m=None if alt is None else -alt,
            alt_m=alt,
            battery_v=self._battery,
            heartbeat_age=now - self._last_heartbeat,
        ))