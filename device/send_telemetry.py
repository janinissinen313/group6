import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

"""
Send telemetry to Azure IoT Hub with:
- AHT20 + BMP280 sensor input
- persistent local SQLite queue
- Azure IoT Hub device twin sampleIntervalSeconds
- SSD1306 OLED display
- GPIO button page cycling
"""

from azure.iot.device import IoTHubDeviceClient, Message

from sensor import read_measurement
from shared import env_bool, env_int

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("iot-device")


# Optional display module.
try:
    from display import TelemetryDisplay
except Exception as exc:
    TelemetryDisplay = None
    log.warning("Display module unavailable: %s", exc)


# Optional button module.
try:
    from button import DebouncedButton
except Exception as exc:
    DebouncedButton = None
    log.warning("Button module unavailable: %s", exc)


DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "telemetry.db"

RETRY_BASE_SECONDS = 2
RETRY_MAX_SECONDS = 60
SEND_BATCH_SIZE = 20

# How often to poll device twin desired properties while sleeping.
TWIN_POLL_SECONDS = max(1, env_int("TWIN_POLL_SECONDS", 60))


def open_queue(db_path=None):
    """Open and initialize the persistent local measurement queue."""
    path = Path(
        db_path or os.getenv("TELEMETRY_DB_PATH", str(DEFAULT_DB_PATH))
    )
    path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(str(path), timeout=10)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=FULL")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS telemetry_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    connection.commit()
    return connection


def enqueue_measurement(connection, payload):
    """Save a measurement locally before attempting transmission."""
    connection.execute(
        """
        INSERT INTO telemetry_queue (payload, created_at)
        VALUES (?, ?)
        """,
        (
            json.dumps(payload, separators=(",", ":")),
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    connection.commit()


def queued_count(connection):
    """Return the number of measurements waiting to be sent."""
    return connection.execute(
        "SELECT COUNT(*) FROM telemetry_queue"
    ).fetchone()[0]


def send_pending(client, connection, batch_size=SEND_BATCH_SIZE):
    """Send queued measurements oldest-first.

    Returns (number_sent, connection_failed).
    Failed messages remain in the local queue.
    """
    rows = connection.execute(
        """
        SELECT id, payload
        FROM telemetry_queue
        ORDER BY id
        LIMIT ?
        """,
        (batch_size,),
    ).fetchall()

    sent = 0

    for row_id, raw_payload in rows:
        try:
            message = Message(raw_payload)
            message.content_type = "application/json"
            message.content_encoding = "utf-8"
            client.send_message(message)

        except Exception:
            log.warning(
                "Could not send queued measurement id=%s; keeping it.",
                row_id,
                exc_info=True,
            )
            return sent, True

        connection.execute(
            "DELETE FROM telemetry_queue WHERE id = ?",
            (row_id,),
        )
        connection.commit()
        sent += 1

    return sent, False


def close_client(client):
    """Close the IoT Hub client safely."""
    if client is not None:
        try:
            client.shutdown()
        except Exception:
            log.warning(
                "Error shutting down IoT Hub client.",
                exc_info=True,
            )


def _extract_desired_properties(props):
    """
    Try to normalize different twin response shapes.

    Desired property example:
    {
        "sampleIntervalSeconds": 120
    }
    """
    try:
        if props is None:
            return {}

        # Some SDK versions return an object with .properties
        if hasattr(props, "properties"):
            props = props.properties

        if isinstance(props, dict):
            if "desired" in props and isinstance(props["desired"], dict):
                return props["desired"]
            return props

    except Exception:
        pass

    return {}


def get_desired_sample_interval(client, fallback_interval: int) -> int:
    """
    Read desired property sampleIntervalSeconds from IoT Hub device twin.
    """
    if client is None:
        return fallback_interval

    try:
        result = client.get_twin()
        desired = _extract_desired_properties(result)

        value = desired.get("sampleIntervalSeconds")
        if value is None:
            return fallback_interval

        value = int(float(value))

        if 5 <= value <= 86400:
            return value

        log.warning(
            "Ignoring desired sampleIntervalSeconds outside valid range: %s",
            value,
        )

    except Exception as exc:
        log.debug("Could not read desired sample interval: %s", exc)

    return fallback_interval


def report_active_properties(client, interval: int, sensor_source: str):
    """
    Best-effort reported properties update.
    """
    if client is None:
        return

    try:
        client.patch_reported_properties(
            {
                "sampleIntervalSeconds": interval,
                "reportedAt": datetime.now(timezone.utc).isoformat(),
                "sensorSource": sensor_source,
            }
        )
    except Exception as exc:
        log.debug("Could not update reported device twin properties: %s", exc)


def main():
    """Main loop: read sensors, queue, and send to Azure IoT Hub."""
    
    connection_string = os.getenv("IOTHUB_DEVICE_CONNECTION_STRING")

    if not connection_string:
        raise SystemExit(
            "Set IOTHUB_DEVICE_CONNECTION_STRING before running."
        )

    device_id = os.getenv("DEVICE_ID", "raspberrypi-01")
    interval = max(5, env_int("SAMPLE_INTERVAL_SECONDS", 60))

    retry_delay = RETRY_BASE_SECONDS
    client = None

    # Open the durable queue even if Azure is initially unavailable.
    queue = open_queue()

    next_sample_at = 0.0

    display = None
    button = None

    if env_bool("ENABLE_DISPLAY", True) and TelemetryDisplay is not None:
        try:
            display = TelemetryDisplay()
            display.update(
                connected=False,
                queue_size=queued_count(queue),
                interval=interval,
            )
            display.start()
        except Exception as exc:
            log.warning("Display init failed; display disabled: %s", exc)
            display = None

    def update_display(**kwargs):
        if display is None:
            return
        try:
            display.update(**kwargs)
        except Exception as exc:
            log.debug("Display update failed: %s", exc)

    if (
        env_bool("ENABLE_BUTTON", True)
        and DebouncedButton is not None
        and display is not None
    ):
        try:
            button = DebouncedButton(
                pin=os.getenv("BUTTON_PIN", "P7"),
                callback=display.cycle_page,
                debounce_ms=env_int("BUTTON_DEBOUNCE_MS", 180),
                active_low=env_bool("BUTTON_ACTIVE_LOW", True),
            )
        except Exception as exc:
            log.warning("Button init failed; button disabled: %s", exc)
            button = None

    try:
        while True:
            now = time.monotonic()

            # Apply desired property changes while running.
            if client is not None:
                desired_interval = get_desired_sample_interval(
                    client,
                    interval,
                )

                if desired_interval != interval:
                    log.info(
                        "Desired sample interval changed from %s to %s seconds.",
                        interval,
                        desired_interval,
                    )
                    interval = desired_interval
                    report_active_properties(client, interval, "device")
                    update_display(interval=interval)

            # Read and queue a new measurement if it is due.
            if now >= next_sample_at:
                measurement = read_measurement()

                payload = {
                    "device_id": measurement.get("device_id", device_id),
                    "temperature_c": measurement["temperature_c"],
                    "humidity_percent": measurement["humidity_percent"],
                    "measured_at": measurement["measured_at"],

                    # DB Source column must be 'sensor' or 'manual'.
                    # Sensor model is optional metadata.
                    "source": "sensor",
                    "sensor_model": measurement.get("source"),
                }

                if measurement.get("pressure_hpa") is not None:
                    payload["pressure_hpa"] = measurement["pressure_hpa"]

                enqueue_measurement(queue, payload)

                log.info(
                    "Measurement queued: temperature=%s C, humidity=%s %%, "
                    "pressure=%s hPa, queue_size=%s, sensor=%s",
                    measurement["temperature_c"],
                    measurement["humidity_percent"],
                    measurement.get("pressure_hpa"),
                    queued_count(queue),
                    measurement.get("source"),
                )

                next_sample_at = now + interval
                retry_delay = RETRY_BASE_SECONDS

                update_display(
                    data=payload,
                    connected=client is not None,
                    queue_size=queued_count(queue),
                    interval=interval,
                )

            # Connect or reconnect to Azure IoT Hub.
            if client is None:
                try:
                    client = IoTHubDeviceClient.create_from_connection_string(
                        connection_string
                    )
                    client.connect()

                    log.info(
                        "Connected as %s; sampling every %s seconds.",
                        device_id,
                        interval,
                    )

                    retry_delay = RETRY_BASE_SECONDS

                    # After connecting, read initial desired properties.
                    interval = get_desired_sample_interval(client, interval)

                    # Report the active interval back to the cloud.
                    report_active_properties(client, interval, "device")

                    update_display(
                        connected=True,
                        interval=interval,
                    )

                except Exception:
                    log.warning(
                        "IoT Hub connection failed; data remains queued.",
                        exc_info=True,
                    )

                    update_display(
                        connected=False,
                        queue_size=queued_count(queue),
                    )

                    close_client(client)
                    client = None

                    time.sleep(min(retry_delay, TWIN_POLL_SECONDS))

                    retry_delay = min(
                        retry_delay * 2,
                        RETRY_MAX_SECONDS,
                    )

                    continue

            # Send stored measurements.
            sent, connection_failed = send_pending(client, queue)

            if connection_failed:
                log.warning("IoT Hub connection lost. Will reconnect.")

                update_display(
                    connected=False,
                    queue_size=queued_count(queue),
                )

                close_client(client)
                client = None

                retry_delay = min(
                    retry_delay * 2,
                    RETRY_MAX_SECONDS,
                )

                continue

            if sent:
                log.info(
                    "Sent %s measurement(s); remaining=%s",
                    sent,
                    queued_count(queue),
                )
                retry_delay = RETRY_BASE_SECONDS

                update_display(queue_size=queued_count(queue))

            # If there are queued measurements, retry sooner.
            if queued_count(queue) > 0:
                time.sleep(retry_delay)
            else:
                # Sleep in small chunks so desired property changes are noticed.
                sleep_seconds = min(
                    TWIN_POLL_SECONDS,
                    max(1.0, float(interval)),
                )
                time.sleep(sleep_seconds)

    except KeyboardInterrupt:
        log.info("Stopped by user.")

    finally:
        if button is not None:
            try:
                button.cleanup()
            except Exception:
                log.warning("Button cleanup failed", exc_info=True)

        if display is not None:
            try:
                display.stop()
            except Exception:
                log.warning("Display cleanup failed", exc_info=True)

        close_client(client)
        queue.close()


if __name__ == "__main__":
    main()