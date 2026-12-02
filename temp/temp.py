"""Run this FIRST. It shows what pyglet's Controller API sees on your machine.

    python experiments/check_controller_api.py

Look at: the controller name (goes into controller_map in profiles.json),
which buttons light up when you press cross/circle/L1/R1, and whether the
pad is detected again after you unplug and replug it.
"""
import time
import warnings

import pyglet

warnings.simplefilter("always")  # pyglet warns here when a pad has no mapping

loop = pyglet.app.platform_event_loop
loop.start()
manager = pyglet.input.ControllerManager()
print("pyglet", pyglet.version)

BUTTONS = ("a", "b", "x", "y", "back", "start", "guide", "leftshoulder",
           "rightshoulder", "leftstick", "rightstick")
AXES = ("leftx", "lefty", "rightx", "righty", "lefttrigger", "righttrigger", "dpadx", "dpady")

opened = None
known = []
end = time.time() + 40
print("press buttons, move sticks, unplug and replug the pad (40 seconds)\n")
while time.time() < end:
    pyglet.clock.tick()
    loop.step(0.001)
    controllers = manager.get_controllers()
    names = [c.name for c in controllers]
    if names != known:
        known = names
        print("\nattached controllers:", names)
        for c in controllers:
            print("  name:", c.name, "| guid:", c.guid, "| device name:", c.device.name)
    if opened is not None and opened not in controllers:
        print("\ncontroller gone")
        opened = None
    if opened is None and controllers:
        opened = controllers[0]
        opened.open()
    if opened is not None:
        down = [b for b in BUTTONS if getattr(opened, b)]
        axes = {a: round(getattr(opened, a, 0.0), 2) for a in AXES if abs(getattr(opened, a, 0.0)) > 0.05}
        print(f"buttons={down} axes={axes}".ljust(110), end="\r")
    time.sleep(0.05)
print()
