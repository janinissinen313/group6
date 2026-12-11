import os
import threading

I2C_LOCK = threading.RLock()

_i2c = None

def env_bool(name, default=False):
    """Returns True if the environment variable is set to a truthy value, otherwise returns False."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")

def env_int(name, default):
    """Returns the integer value of the environment variable, or the default value if not set or invalid."""
    raw = os.getenv(name, str(default))
    try:
        return int(raw)
    except (TypeError,ValueError):
        return int(default)

def env_address(name, default=0x3C):
    """Returns the display address specified in the environment variable, or the default value if not set or invalid."""
    raw = os.getenv(name, f"{default:#x}")
    try:
        return int(raw, 0)
    except (TypeError,ValueError):
        try:
            return int(raw)
        except (TypeError,ValueError):
            return default

def get_i2c():
    """Returns a single shared busio.I2C object for the AHT20 and BMP280 sensors as well as the display."""

    global _i2c

    with I2C_LOCK:
        if _i2c is None:
            import board
            import busio

            _i2c = busio.I2C(board.SCL, board.SDA)

        return _i2c