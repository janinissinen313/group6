import logging
import os
import threading
import time
from collections import deque
from datetime import datetime, timezone
from shared import get_i2c, I2C_LOCK, env_int, env_address

LOG = logging.getLogger("display")

def _env_float(name, default):
    """Read environment variable and return its value as float. If the variable is not set, return the default value."""
    raw = os.getenv(name, str(default))
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(default)

class TelemetryDisplay:
    """Class that manages the OLED display and shows telemetry data."""

    def __init__(self, width=128, height=64, address=0x3C):
        self.width = env_int("OLED_WIDTH", width)
        self.height = env_int("OLED_HEIGHT", height)
        self.address = env_address("OLED_ADDRESS", address)

        self._line_height = env_int("OLED_LINE_HEIGHT", 8)
        if self._line_height <= 0:
            self._line_height = 8

        self._frame_delay = _env_float("OLED_FRAME_DELAY", 0.035)
        self._idle_refresh = _env_float("OLED_IDLE_REFRESH_SECONDS", 5.0)

        self._display = None

        self._data = {}
        self._connected = False
        self._interval = 60
        self._queue_size = 0
        self._page = 0

        self._pending = deque()
        self._changed = True

        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread = None

    def start(self):
        """Start the display management process."""
        if self._thread is None or not self._thread.is_alive():
            self._stop_event.clear()
            self._wake_event.set()
            self._thread = threading.Thread(
                target=self._run, 
                daemon=True,
                name="oled_display",
                )
            self._thread.start()

    def stop(self):
        """Stop the display management process."""

        self._stop_event.set()
        self._wake_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5.0)

        self._thread = None

        try:
            if self._display is not None:
                self._display.fill(0)
                self._display.text("Stopping...", 0, 0, 1)
                self._display.show()
        except Exception:
            LOG.debug("Failed to clear display on stop.", exc_info=True)

        self._display = None

    def update(self, data=None, connected=None, queue_size=None, interval=None):
        """Update the display state and wake the display management process."""
        with self._state_lock:
            if data:
                self._data.update(data)
            if connected is not None:
                self._connected = bool(connected)
            if queue_size is not None:
                self._queue_size = int(queue_size)
            if interval is not None:
                self._interval = int(interval)

            self._changed = True

        self._wake_event.set()

    def cycle_page(self, direction=1):
        """Cycle through the display pages using the up or down button. >= 0 next page, < 0 previous page."""
        with self._state_lock:
            self._pending.append(1 if direction >= 0 else -1)

            if len(self._pending) > 3:
                self._pending.clear()
                self._pending.append(1 if direction >= 0 else -1)

        self._wake_event.set()

    def _run(self):
        """Main loop for managing the OLED display."""
        try:
            self._init_display()
            self._draw_current()
        except Exception as exc:
            LOG.warning("OLED init failed; display disabled: %s", exc)
            self._display = None

        while not self._stop_event.is_set():
            if self._display is None:
                self._stop_event.wait(1.0)
                continue

            woke = self._wake_event.wait(timeout=self._idle_refresh)

            if self._stop_event.is_set():
                break

            if woke:
                self._wake_event.clear()

            directions = []

            with self._state_lock:
                if self._pending:
                    directions = list(self._pending)
                    self._pending.clear()

            for direction in directions:
                if self._stop_event.is_set():
                    break
                self._transition(direction)

            with self._state_lock:
                changed = self._changed

            if changed and not self._stop_event.is_set():
                self._draw_current()

    def _init_display(self):
        """Initialize the display in a shared bus."""
        import board
        import displayio

        displayio.release_displays()

        from adafruit_ssd1306 import SSD1306_I2C

        with I2C_LOCK:
            i2c = get_i2c()

        self._display = SSD1306_I2C(
            self.width,
            self.height,
            i2c,
            addr=self.address
        )

        self._display.fill(0)
        self._display.text("READY",0,0,1)
        self._display.show()

    def _fmt(self, value, precision=1, suffix="", default="--"):
        """Format a float value with the specified precision and suffix."""
        try:
            return f"{float(value):.{precision}f}{suffix}"
        except (TypeError, ValueError):
            return default
        
    def _page_lines(self, page):
        """Return the text lines for the specified page."""
        with self._state_lock:
            data = dict(self._data)
            connected = self._connected
            interval = self._interval
            queue_size = self._queue_size
            page = int(page)

        temp = data.get("temperature_c", data.get("temperature"))
        hum = data.get("humidity_percent", data.get("humidity"))
        pressure = data.get("pressure_hpa", data.get("pressure"))
        measured = str(data.get("measured_at", ""))
        device = str(data.get("device_id", "pi"))
        source = str(data.get("source", ""))

        status = "ONLINE" if connected else "OFFLINE"

        tstr = self._fmt(temp, 1, "C")
        hstr = self._fmt(hum, 1, "%")
        pstr = self._fmt(pressure, 0, "hPa")

        short_time = ""
        if measured:
            if "T" in measured:
                short_time = measured.split("T", 1)[1].replace("Z", "")[:8]
            else:
                short_time = measured[:8]
        page_type = page % 3

        if page_type == 0:
            base = [
                status,
                f"T {tstr}",
                f"H {hstr}",
                f"P {pstr}",
                source,
                short_time,
            ]
        elif page_type == 1:
            base = [
                status,
                device,
                f"INT {interval}s",
                f"QUEUE {queue_size}",
                source,
                measured[:16],
            ]
        else:
            base = [
                status,
                f"TEMP {tstr}",
                f"HUM {hstr}",
                f"PRES {pstr}",
                short_time,
                device,
            ]

        visible = max(1, self.height // self._line_height)

        """SSD1306 sisäänrakennetun fontin koko yleensä 6px per kirjain"""

        max_chars = max(6, self.width // 6)
        base = [(line or "")[:max_chars] for line in base]

        if len(base) > visible:
            base = base[:visible]

        while len(base) < visible:
            base.append("")

        return base

    def _draw_current(self):
        """Draw the current page on the display."""
        if self._display is None:
            return

        with self._state_lock:
            page = self._page

        self._draw_frame([], self.height, self._page_lines(page), 0)

        with self._state_lock:
            self._changed = False

    def _transition(self, direction=1):
        """Transition to the next or previous page with a sliding animation."""
        if self._display is None:
            return

        with self._state_lock:
            old_page = self._page
            new_page = old_page + (1 if direction >= 0 else -1)
            self._page = new_page

        old_lines = self._page_lines(old_page)
        new_lines = self._page_lines(new_page)

        step = self._line_height
        height = self.height

        # Vertical slide:
        # forward: old page moves up out, new page enters from bottom
        # reverse: old page moves down out, new page enters from top
        for offset in range(0, height, step):
            if self._stop_event.is_set():
                return

            if direction >= 0:
                old_y = -offset
                new_y = height - offset
            else:
                old_y = offset
                new_y = -height + offset

            self._draw_frame(old_lines, old_y, new_lines, new_y)
            time.sleep(self._frame_delay)

        # Final clean frame.
        self._draw_frame([], height, new_lines, 0)

    def _draw_frame(self, old_lines, old_y, new_lines, new_y):
        """Draw a frame with the old and new lines at the specified vertical offsets."""
        disp = self._display

        if disp is None:
            return

        try:
            with I2C_LOCK:
                disp.fill(0)
                self._draw_lines(disp, old_lines, old_y)
                self._draw_lines(disp, new_lines, new_y)
                disp.show()

        except Exception as exc:
            LOG.warning("OLED draw failed: %s", exc)
            self._display = None

    def _draw_lines(self, disp, lines, y_offset):
        """Draw the specified lines of text on the display at the given vertical offset."""
        y = int(y_offset)
        lh = self._line_height

        for line in lines:
            if line and 0 <= y < self.height:
                try:
                    disp.text(line, 0, y, 1)
                except Exception:
                    # Ignore individual line draw failures.
                    pass

            y += lh