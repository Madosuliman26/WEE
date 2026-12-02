"""Turns a motion request into the numbers MAVLink wants. No I/O here, so it is easy to test."""

AXES = ("surge", "sway", "heave", "yaw")
NEUTRAL = (0.0, 0.0, 0.0, 0.0)

# MANUAL_CONTROL: x, y and r run -1000..1000. On ArduSub z (heave) runs 0..1000 with 500 = neutral.
HEAVE_NEUTRAL = 500

# RC_CHANNELS_OVERRIDE on ArduSub: 1100..1900 microseconds, 1500 = neutral.
PWM_NEUTRAL = 1500
PWM_HALF_RANGE = 400
IGNORE = 65535  # "leave this channel alone"


def clamp(value, low=-1.0, high=1.0):
    return max(low, min(high, value))


def prepare(motion, gain=1.0, invert=()):
    """Apply invert and gain to (surge, sway, heave, yaw). Returns four values in -1..1."""
    result = []
    for name, value in zip(AXES, motion):
        if name in invert:
            value = -value
        result.append(clamp(value * gain))
    return result


def motion_to_manual_control(motion, gain=1.0, invert=()):
    """Returns (x, y, z, r) for MANUAL_CONTROL."""
    surge, sway, heave, yaw = prepare(motion, gain, invert)
    return (
        round(surge * 1000),
        round(sway * 1000),
        HEAVE_NEUTRAL + round(heave * 500),
        round(yaw * 1000),
    )


def _pwm(value):
    return PWM_NEUTRAL + round(value * PWM_HALF_RANGE)


def motion_to_rc_override(motion, gain=1.0, invert=()):
    """Returns the 8 channel values for RC_CHANNELS_OVERRIDE (ArduSub channel layout)."""
    surge, sway, heave, yaw = prepare(motion, gain, invert)
    channels = [IGNORE] * 8
    channels[2] = _pwm(heave)   # RC3 throttle (up / down)
    channels[3] = _pwm(yaw)     # RC4 yaw
    channels[4] = _pwm(surge)   # RC5 forward
    channels[5] = _pwm(sway)    # RC6 lateral
    return channels