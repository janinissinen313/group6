import logging
import os
import time

import RPi.GPIO as GPIO

LOG = logging.getLogger("button")


# Physical header pin number -> Broadcom GPIO number
PHYSICAL_TO_BCM = {
    3: 2,
    5: 3,
    7: 4,
    8: 14,
    10: 15,
    11: 17,
    12: 18,
    13: 27,
    15: 22,
    16: 23,
    18: 24,
    19: 10,
    21: 9,
    22: 25,
    23: 11,
    24: 8,
    26: 7,
    29: 5,
    31: 6,
    32: 12,
    33: 13,
    35: 19,
    36: 16,
    37: 26,
    38: 20,
    40: 21,
}


def _resolve_pin(raw):
    """
    Resolve Raspberry Pi pin notation.

    Accepts:
    - BCM number: 4, 7, 17...
    - physical header pin: P7, P26...
    """
    raw = str(raw).strip()

    if not raw:
        return 4

    raw_upper = raw.upper()

    if raw_upper.startswith("P"):
        try:
            physical_number = int(raw_upper[1:])
        except ValueError as exc:
            raise ValueError(f"Invalid physical pin: {raw}") from exc

        if physical_number not in PHYSICAL_TO_BCM:
            raise ValueError(f"Unknown physical pin: P{physical_number}")

        return PHYSICAL_TO_BCM[physical_number]

    try:
        return int(raw, 0)
    except ValueError as exc:
        raise ValueError(f"Invalid pin: {raw}") from exc


class DebouncedButton:
    """
    Simple button helper for Raspberry Pi.

    Default is button wired between GPIO and GND.
    Uses internal pull-up and falling edge detection.
    """

    def __init__(self, pin, callback, debounce_ms=180, active_low=True):
        self.callback = callback
        self.pin = _resolve_pin(pin)
        self.active_low = active_low
        self.debounce_s = float(debounce_ms) / 1000.0
        self._last_press = 0.0

        GPIO.setmode(GPIO.BCM)

        if self.active_low:
            GPIO.setup(
                self.pin,
                GPIO.IN,
                pull_up_down=GPIO.PUD_UP,
            )
            edge = GPIO.FALLING
        else:
            GPIO.setup(
                self.pin,
                GPIO.IN,
                pull_up_down=GPIO.PUD_DOWN,
            )
            edge = GPIO.RISING

        GPIO.add_event_detect(
            self.pin,
            edge,
            callback=self._on_edge,
            bouncetime=int(debounce_ms),
        )

        LOG.info(
            "Button ready: BCM GPIO=%s, active_low=%s, debounce_ms=%s",
            self.pin,
            self.active_low,
            debounce_ms,
        )

    def _on_edge(self, channel):
        now = time.monotonic()

        # Extra software debounce in case bouncetime is not enough.
        if now - self._last_press < self.debounce_s:
            return

        self._last_press = now

        try:
            self.callback()
        except Exception:
            LOG.exception("Button callback failed")

    def cleanup(self):
        try:
            GPIO.remove_event_detect(self.pin)
        except Exception:
            pass

        try:
            GPIO.cleanup(self.pin)
        except Exception:
            pass