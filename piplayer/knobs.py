"""The two knobs. On the player they are rotary encoders with push switches on GPIO (gpiozero); anywhere else the
keyboard stands in, with the mockup's keys. Both turn into the same pygame events, so the UI can't tell them apart.

Keyboard: Up/Down turn the right knob, Enter pushes it, Backspace or Escape holds it (back);
+/- turn the left knob, Space pushes it.

The left knob says when it goes down and comes up ("down", "up"), and the UI takes the release as the push unless the
right knob turned while it was held: that chord jumps by letter in a long list. Space does the same.
"""

from __future__ import annotations

import pygame

KNOB = pygame.event.custom_type()
HOLD_TIME = 0.55  # seconds the right knob is held for "back", as in the mockup

KEYS = {
    pygame.K_DOWN: ("R", "turn", 1),
    pygame.K_UP: ("R", "turn", -1),
    pygame.K_RETURN: ("R", "push", 0),
    pygame.K_KP_ENTER: ("R", "push", 0),
    pygame.K_BACKSPACE: ("R", "hold", 0),
    pygame.K_ESCAPE: ("R", "hold", 0),
    pygame.K_EQUALS: ("L", "turn", 1),
    pygame.K_PLUS: ("L", "turn", 1),
    pygame.K_KP_PLUS: ("L", "turn", 1),
    pygame.K_MINUS: ("L", "turn", -1),
    pygame.K_KP_MINUS: ("L", "turn", -1),
    pygame.K_SPACE: ("L", "down", 0),
}
KEYS_UP = {pygame.K_SPACE: ("L", "up", 0)}


def post(knob: str, action: str, d: int = 0):
    pygame.event.post(pygame.event.Event(KNOB, knob=knob, action=action, d=d))


def from_key(ev) -> pygame.event.Event | None:
    if ev.type == pygame.KEYUP:
        hit = KEYS_UP.get(ev.key)
    else:
        hit = None if getattr(ev, "repeat", False) and ev.key in KEYS_UP else KEYS.get(ev.key)
    return pygame.event.Event(KNOB, knob=hit[0], action=hit[1], d=hit[2]) if hit else None


class GpioKnobs:
    """Two KY-040/EC11-style encoders. Pins are BCM numbers, from the config file. gpiozero calls back on its own
    thread; pygame.event.post is safe to call from there."""

    def __init__(self, left: dict, right: dict, flip: bool = False):
        from gpiozero import Button, RotaryEncoder

        s = -1 if flip else 1
        self.parts = []
        for name, pins in (("L", left), ("R", right)):
            enc = RotaryEncoder(pins["a"], pins["b"], max_steps=0)
            enc.when_rotated_clockwise = lambda n=name: post(n, "turn", s)
            enc.when_rotated_counter_clockwise = lambda n=name: post(n, "turn", -s)
            btn = Button(pins["sw"], pull_up=True, bounce_time=0.02, hold_time=HOLD_TIME)
            self.parts += [enc, btn]
            if name == "L":
                btn.when_pressed = lambda: post("L", "down")
                btn.when_released = lambda: post("L", "up")
            else:
                state = {"held": False}

                def held(state=state):
                    state["held"] = True
                    post("R", "hold")

                def released(state=state):
                    if not state["held"]:
                        post("R", "push")
                    state["held"] = False

                btn.when_held = held
                btn.when_released = released

    def close(self):
        for p in self.parts:
            p.close()
