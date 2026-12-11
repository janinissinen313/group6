import logging
import os
import random
import time
from datetime import datetime, timezone
from shared import get_i2c, I2C_LOCK, env_bool, env_int, env_address

LOG = logging.getLogger("sensor")

def _env_float(name, default):
    """Read an environment variable and return its value as a float. 
    If the variable is not set or cannot be converted, return the default value."""
    raw = os.getenv(name, str(default))
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(default)

#def env_bool(name: str, default: bool = False) -> bool:
#    """Luetaan ympäristömuuttuja ja palautetaan sen arvo booleanina. Jos muuttujaa ei ole asetettu, palautetaan oletusarvo."""
#    value = os.getenv(name)
#    if value is None:
#        return default
#    return value.lower() in ("1", "true", "yes", "on")

"""Set environment variables to determine whether to use AHT20 and BMP280 sensors. 
Default is True for both."""
USE_AHT20 = env_bool("USE_AHT20", True)
USE_BMP280 = env_bool("USE_BMP280", True)

"""Read the I2C addresses for the AHT20 and BMP280 sensors from environment variables. 
Default addresses are 0x38 for AHT20 and 0x77 for BMP280."""
AHT20_ADDRESS = int(os.getenv("AHT20_ADDRESS", "0x38"), 16)
BMP280_ADDRESS = int(os.getenv("BMP280_ADDRESS", "0x77"), 16)

"""Set the environment variable to determine 
whether to use simulation. Default is False."""
USE_SIMULATION = env_bool("USE_SIMULATION", False)
FALLBACK_TO_SIMULATION = env_bool("FALLBACK_TO_SIMULATION", False)

_sensors = None



def _get_sensors():
    """Initialize and return the AHT20 and BMP280 sensor objects. 
    If both sensors are disabled, return None for both. 
    If a sensor fails to initialize, log an error and return None for that sensor."""

    global _sensors

    if not USE_AHT20 and not USE_BMP280:
        LOG.warning("Both AHT20 and BMP280 sensors are disabled. Using simulation.")
        return None, None

    with I2C_LOCK:
        if _sensors is not None:
            return _sensors

        import board
        import busio
        from adafruit_ahtx0 import AHTx0
        from adafruit_bmp280 import Adafruit_BMP280_I2C

        i2c = get_i2c()

        aht = None
        bmp = None

        if USE_AHT20:
            try:
                aht = AHTx0(i2c, address=AHT20_ADDRESS)
                LOG.info(f"AHT20 sensor initialized at address {AHT20_ADDRESS:#04x}")
            except Exception as e:
                LOG.error(f"Failed to initialize AHT20 sensor: {e}")

        if USE_BMP280:
            try:
                bmp = Adafruit_BMP280_I2C(i2c, address=BMP280_ADDRESS)
                LOG.info(f"BMP280 sensor initialized at address {BMP280_ADDRESS:#04x}")
            except Exception as e:
                LOG.error(f"Failed to initialize BMP280 sensor: {e}")

        _sensors = (aht, bmp)

        """Aht20 and BMP280 sensors may require 
        a short delay after initialization before 
        they can provide valid readings. 
        Sleep for 0.5 seconds to allow the sensors to stabilize."""
        time.sleep(0.5)

        return aht, bmp

def _simulated_measurement():
    """Return a simulated sensor reading."""
    temperature = random.uniform(20.0, 25.0)
    humidity = random.uniform(30.0, 50.0)
    pressure = random.uniform(1000.0, 1020.0)

    return {
        "device_id": os.getenv("DEVICE_ID", "raspberrypi-01"),
        "temperature_c": round(temperature, 2),
        "humidity_percent": round(humidity, 2),
        "pressure_hpa": round(pressure, 2),
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "source": "simulation"
    }

def read_measurement():
    """Read measurements from the AHT20 and BMP280 sensors.
    If USE_SIMULATION is set, return simulated values.
    If USE_SIMULATION_FALLBACK is set, return simulated values if sensors are not found."""

    try:
        aht, bmp = _get_sensors()
        
        temperature = None
        humidity = None
        pressure = None

        with I2C_LOCK:
            if aht is not None:
                temperature = aht.temperature
                humidity = aht.relative_humidity

            if bmp is not None:
                """"If the AHT20 sensor is not available, 
                use the temperature reading from the BMP280 sensor."""
                if temperature is None:
                    temperature = bmp.temperature
                pressure = bmp.pressure

        if temperature is None or humidity is None:
            raise ValueError("No valid sensor readings available.")

        temperature = float(temperature)
        humidity = float(humidity)
        pressure = float(pressure) if pressure is not None else None

        if temperature < -50.0 or temperature > 100.0:
            raise ValueError(f"Temperature reading out of range: {temperature}")
        if humidity < 0.0 or humidity > 100.0:
            raise ValueError(f"Humidity reading out of range: {humidity}")
        if pressure is not None and (pressure < 300.0 or pressure > 1100.0):
            raise ValueError(f"Pressure reading out of range: {pressure}")

        if USE_AHT20 and USE_BMP280:
            source = "aht20+bmp280"
        elif USE_AHT20:
            source = "aht20"
        elif USE_BMP280:
            source = "bmp280"
        else:
            source = "unknown"

        return {
            "device_id": os.getenv("DEVICE_ID", "raspberrypi-01"),
            "temperature_c": round(temperature, 2),
            "humidity_percent": round(humidity, 2),
            "pressure_hpa": round(pressure, 2) if pressure is not None else None,
            "measured_at": datetime.now(timezone.utc).isoformat(),
            "source": source
        }

    except Exception as exc:
        LOG.warning("Failed to read sensors: %s", exc, exc_info=True)

        if FALLBACK_TO_SIMULATION:
            return _simulated_measurement()

        raise

def read_sensor():
    """Backward-compatible function to read sensor measurements. 
    Returns only temperature and humidity."""
    measurement = read_measurement()
    return {
        "temperature_c": measurement["temperature_c"],
        "humidity_percent": measurement["humidity_percent"]
    }