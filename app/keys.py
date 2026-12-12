# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Stephen Paul
"""The uConsole keypad, for Starfix (the same listener as Orbiter's)."""

import threading


class XKeys:
    """The uConsole keypad's A, B and Y send XF86Open, Cancel and SunProps. SDL drops the first and
    last, so watch all three on the app's own window through the X server: they only arrive while
    the app is the focused window, and nothing is remapped for other programs."""

    # keysym values (XF86Open and SunProps are outside python-xlib's default tables), with the
    # kit's own key codes as a fallback: A=142, B=136, Y=138 (QMK KC_EXEC, KC_STOP, KC_MENU)
    KEYS = ((0x1008FF6B, 142, "a"), (0xFF69, 136, "b"), (0x1005FF70, 138, "y"))

    def __init__(self, window_id, post):
        from Xlib import X, display

        self.X = X
        self.d = display.Display()
        self.map = {}
        for keysym, fallback, act in self.KEYS:
            kc = self.d.keysym_to_keycode(keysym) or fallback
            self.map[kc] = act
        win = self.d.create_resource_object("window", window_id)
        win.change_attributes(event_mask=X.KeyPressMask | X.KeyReleaseMask)
        self.d.sync()
        self.post = post
        self.down = set()
        self.pending = None  # (keycode, time) of a release that may be half of an auto-repeat pair
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        """One action per press. X auto-repeat, while a key is held, sends release+press pairs with
        the same server time: those presses are dropped. A release of a key that is not held (xdotool
        sends one before each press) is ignored, so it can never hide a real press."""
        X = self.X
        while True:
            try:
                e = self.d.next_event()
            except Exception:
                break
            kc = getattr(e, "detail", None)
            if e.type not in (X.KeyPress, X.KeyRelease) or kc not in self.map:
                continue
            t = getattr(e, "time", None)
            if e.type == X.KeyRelease:
                if self.pending:
                    self.down.discard(self.pending[0])  # a release not followed by its press was a real one
                self.pending = (kc, t) if kc in self.down else None
                continue
            if self.pending == (kc, t):
                self.pending = None  # auto-repeat: the key is still held
                continue
            if self.pending:
                self.down.discard(self.pending[0])  # that earlier release was a real one
                self.pending = None
            if kc in self.down:
                continue
            self.down.add(kc)
            self.post(("key", self.map[kc]))
