# This file serves as the application for the Azure Function.
# It is triggered by Azure IoT Hub (built-in Event Hub compatible "events"
# endpoint) and records the received telemetry to the Azure SQL Database
# table "SensorData" (schema defined in azure_sql/schema.sql).
# It also serves the front end application with data from Azure SQL Database
# over HTTP. The frontend endpoints require Microsoft Entra ID authentication,
# enforced with App Service Authentication (Easy Auth): the App Service
# validates the Entra ID token and injects the X-MS-CLIENT-PRINCIPAL header,
# which this app requires on every data request (HTTP 401 otherwise).
#
# Programming model: Azure Functions Python model v2 (decorators).
# Dependencies: azure_functions/requirements.txt
# Suggested configuration: azure_functions/azure_backend.json
#
# Required application settings (see azure_backend.json):
#   IOTHUB_EVENTHUB_CONNECTION_STRING  IoT Hub "service" policy connection
#                                      string for the built-in events
#                                      endpoint (EntityPath=events).
#   SQL_CONNECTION_STRING              Full pyodbc/ADO connection string.
#                                      If not set, it is built from
#                                      SQL_SERVER, SQL_DATABASE, SQL_USER,
#                                      SQL_PASSWORD and SQL_AUTHENTICATION.
#   REQUIRE_ENTRA_AUTH                 "true" (default) to require an
#                                      authenticated Entra ID principal on
#                                      the HTTP endpoints.
#   ALLOWED_ORIGINS                    Comma separated frontend origins for
#                                      CORS (e.g. https://app.example.com).

import base64
import json
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional

import azure.functions as func
import pyodbc

app = func.FunctionApp()

DEFAULT_HISTORY_LIMIT = 100
MAX_HISTORY_LIMIT = 1000

INSERT_SQL = """
    INSERT INTO dbo.SensorData
        (device_id, temperature_c, humidity_percent, pressure_hpa,
         source, sensor_model, measured_at)
    VALUES (?, ?, ?, ?, ?, ?, ?)
"""


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def _odbc_driver() -> str:
    """Return the preferred installed ODBC driver name."""
    drivers = pyodbc.drivers()
    for preferred in ("ODBC Driver 18 for SQL Server",
                      "ODBC Driver 17 for SQL Server"):
        if preferred in drivers:
            return preferred
    if drivers:
        return drivers[-1]
    raise RuntimeError(
        "No ODBC driver found. Install 'ODBC Driver 18 for SQL Server'."
    )


def _build_connection_string() -> str:
    """Build the Azure SQL connection string from application settings."""
    conn_str = os.environ.get("SQL_CONNECTION_STRING", "").strip()
    if conn_str:
        return conn_str

    server = os.environ.get("SQL_SERVER", "").strip()
    database = os.environ.get("SQL_DATABASE", "HomeSensors").strip()
    user = os.environ.get("SQL_USER", "").strip()
    password = os.environ.get("SQL_PASSWORD", "")
    authentication = os.environ.get(
        "SQL_AUTHENTICATION", "ActiveDirectoryDefault"
    ).strip()

    if not server:
        raise RuntimeError(
            "Set SQL_CONNECTION_STRING, or SQL_SERVER/SQL_DATABASE "
            "(plus SQL_USER/SQL_PASSWORD or an Entra ID managed identity) "
            "before running the function app."
        )

    parts = [
        f"Driver={{{_odbc_driver()}}}",
        f"SERVER=tcp:{server},1433",
        f"DATABASE={database}",
        f"Authentication={authentication}",
        "Encrypt=True",
        "TrustServerCertificate=False",
    ]
    if user:
        parts.append(f"UID={user}")
        parts.append(f"PWD={password}")

    return ";".join(parts)


def open_db() -> "pyodbc.Connection":
    """Open a connection to the Azure SQL backend database."""
    return pyodbc.connect(_build_connection_string(), timeout=30)


# ---------------------------------------------------------------------------
# Payload parsing helpers
# ---------------------------------------------------------------------------

def _to_float(value: Any) -> Optional[float]:
    """Coerce a JSON value to float, or return None."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_measured_at(raw: Any) -> datetime:
    """Parse the device ISO 8601 timestamp to naive UTC for DATETIME2."""
    if raw:
        try:
            value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            logging.warning("Unparseable measured_at '%s'; using now.", raw)
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _clean_text(value: Any, max_length: int) -> Optional[str]:
    """Trim and clamp an optional text field, or return None."""
    if value is None:
        return None
    text = str(value).strip()
    return text[:max_length] if text else None


def _row_to_dict(cursor: "pyodbc.Cursor", row: "pyodbc.Row") -> dict:
    """Convert a pyodbc row to a JSON-serializable dict."""
    result = {}
    for column in cursor.description:
        name = column[0]
        value = row[name]
        if isinstance(value, Decimal):
            value = float(value)
        elif isinstance(value, datetime):
            value = value.isoformat() + "Z"
        result[name] = value
    return result


# ---------------------------------------------------------------------------
# Frontend authentication (Microsoft Entra ID via App Service Easy Auth)
# ---------------------------------------------------------------------------

def _authenticated_user(req: func.HttpRequest) -> Optional[str]:
    """Return the signed-in Entra ID user, or None if unauthenticated.

    With App Service Authentication (Easy Auth) enabled and unauthenticated
    requests redirected to Microsoft login, the gateway validates the Entra
    ID token and injects the base64-encoded X-MS-CLIENT-PRINCIPAL header.
    """
    principal = req.headers.get("X-MS-CLIENT-PRINCIPAL")
    if principal:
        try:
            info = json.loads(base64.b64decode(principal).decode("utf-8"))
            return (
                info.get("preferred_username")
                or info.get("upn")
                or info.get("name")
                or "authenticated"
            )
        except Exception:
            return "authenticated"

    # Allow anonymous access only when explicitly disabled (local dev).
    if os.environ.get("REQUIRE_ENTRA_AUTH", "true").strip().lower() in (
        "false", "0", "no", "off",
    ):
        return "anonymous"

    return None


def _cors_headers() -> dict:
    origins = os.environ.get("ALLOWED_ORIGINS", "*").strip() or "*"
    return {
        "Content-Type": "application/json",
        "Access-Control-Allow-Origin": origins,
        "Access-Control-Allow-Methods": "GET, OPTIONS",
        "Access-Control-Allow-Headers": (
            "Authorization, Content-Type, X-ZUMO-AUTH, X-MS-CLIENT-PRINCIPAL"
        ),
        "Access-Control-Allow-Credentials": "true",
    }


def _json_response(payload: Any, status_code: int = 200) -> func.HttpResponse:
    return func.HttpResponse(
        json.dumps(payload, default=str),
        status_code=status_code,
        headers=_cors_headers(),
    )


def _unauthorized() -> func.HttpResponse:
    return _json_response(
        {
            "error": "unauthorized",
            "message": (
                "Microsoft Entra ID authentication required. Sign in through "
                "the frontend (App Service Easy Auth) before requesting data."
            ),
        },
        status_code=401,
    )


def _parse_time_param(req: func.HttpRequest, name: str) -> Optional[datetime]:
    raw = req.params.get(name)
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# IoT Hub trigger: store telemetry in Azure SQL Database
# ---------------------------------------------------------------------------

@app.function_name(name="SensorDataIngestor")
@app.event_hub_message_trigger(
    arg_name="event",
    event_hub_name="events",
    connection="IOTHUB_EVENTHUB_CONNECTION_STRING",
)
def sensor_data_ingestor(event: func.EventHubEvent) -> None:
    """Record one telemetry message from an IoT Hub device into SensorData.

    Messages come from device/send_telemetry.py. Malformed or out-of-range
    messages are logged and skipped; database errors raise so the Functions
    host retries delivery.
    """
    try:
        body = event.get_body()
        data = json.loads(body.decode("utf-8"))
    except Exception:
        logging.warning("Ignoring non-JSON telemetry message.", exc_info=True)
        return

    if not isinstance(data, dict):
        logging.warning("Ignoring telemetry payload of type %s.", type(data))
        return

    properties = dict(event.properties or {})
    device_id = (
        _clean_text(data.get("device_id"), 100)
        or _clean_text(properties.get("iothub-device-id"), 100)
        or _clean_text(properties.get("iothub-deviceid"), 100)
        or "unknown"
    )

    temperature = _to_float(data.get("temperature_c"))
    humidity = _to_float(data.get("humidity_percent"))
    pressure = _to_float(data.get("pressure_hpa"))

    if temperature is None or humidity is None:
        logging.warning(
            "Message from device %s is missing temperature_c or "
            "humidity_percent; skipping. Payload keys: %s",
            device_id, sorted(data.keys()),
        )
        return

    if not (-50.0 <= temperature <= 100.0):
        logging.warning(
            "Device %s temperature %.2f C out of range; skipping.",
            device_id, temperature,
        )
        return
    if not (0.0 <= humidity <= 100.0):
        logging.warning(
            "Device %s humidity %.2f %% out of range; skipping.",
            device_id, humidity,
        )
        return
    if pressure is not None and not (300.0 <= pressure <= 1100.0):
        logging.warning(
            "Device %s pressure %.2f hPa out of range; storing as NULL.",
            device_id, pressure,
        )
        pressure = None

    source = (data.get("source") or "sensor").strip().lower()
    if source not in ("sensor", "manual"):
        logging.warning(
            "Device %s sent unknown source %r; storing as 'sensor'.",
            device_id, source,
        )
        source = "sensor"

    sensor_model = _clean_text(data.get("sensor_model"), 50)
    measured_at = _parse_measured_at(data.get("measured_at"))

    with open_db() as connection:
        connection.cursor().execute(
            INSERT_SQL,
            (
                device_id,
                temperature,
                humidity,
                pressure,
                source,
                sensor_model,
                measured_at,
            ),
        )
        connection.commit()

    logging.info(
        "Stored measurement: device=%s temperature=%.2f C humidity=%.2f %% "
        "pressure=%s hPa measured_at=%s source=%s model=%s",
        device_id, temperature, humidity,
        pressure if pressure is not None else "-",
        measured_at.isoformat(), source, sensor_model or "-",
    )

# ---------------------------------------------------------------------------
# HTTP endpoints: serve stored data to the Entra ID authenticated frontend
# ---------------------------------------------------------------------------

@app.function_name(name="SensorsLatest")
@app.route(route="sensors/latest", methods=["GET", "OPTIONS"])
def sensors_latest(req: func.HttpRequest) -> func.HttpResponse:
    """Latest measurement per device (optionally filtered by device_id)."""
    if req.method == "OPTIONS":
        return func.HttpResponse("", status_code=204, headers=_cors_headers())

    if _authenticated_user(req) is None:
        return _unauthorized()

    device_id = _clean_text(req.params.get("device_id"), 100)
    query = """
        SELECT device_id, temperature_c, humidity_percent, pressure_hpa,
               source, sensor_model, measured_at, received_at
        FROM (
            SELECT s.*,
                   ROW_NUMBER() OVER (
                       PARTITION BY device_id ORDER BY measured_at DESC
                   ) AS rn
            FROM dbo.SensorData s
            WHERE (? IS NULL OR device_id = ?)
        ) ranked
        WHERE rn = 1
        ORDER BY device_id
    """

    try:
        with open_db() as connection:
            cursor = connection.cursor()
            cursor.execute(query, (device_id, device_id))
            rows = [_row_to_dict(cursor, row) for row in cursor.fetchall()]
    except Exception:
        logging.exception("Failed to query latest sensor data.")
        return _json_response({"error": "database_error"}, status_code=500)

    return _json_response({"count": len(rows), "items": rows})


@app.function_name(name="SensorsHistory")
@app.route(route="sensors/history", methods=["GET", "OPTIONS"])
def sensors_history(req: func.HttpRequest) -> func.HttpResponse:
    """History query: ?device_id=&start=&end=&limit= (newest first)."""
    if req.method == "OPTIONS":
        return func.HttpResponse("", status_code=204, headers=_cors_headers())

    if _authenticated_user(req) is None:
        return _unauthorized()

    device_id = _clean_text(req.params.get("device_id"), 100)
    start = _parse_time_param(req, "start")
    end = _parse_time_param(req, "end")

    try:
        limit = int(req.params.get("limit", str(DEFAULT_HISTORY_LIMIT)))
    except ValueError:
        limit = DEFAULT_HISTORY_LIMIT
    limit = max(1, min(limit, MAX_HISTORY_LIMIT))

    query = """
        SELECT TOP (?)
               device_id, temperature_c, humidity_percent, pressure_hpa,
               source, sensor_model, measured_at, received_at
        FROM dbo.SensorData
        WHERE (? IS NULL OR device_id = ?)
          AND (? IS NULL OR measured_at >= ?)
          AND (? IS NULL OR measured_at <= ?)
        ORDER BY measured_at DESC
    """
    params = (
        limit,
        device_id, device_id,
        start, start,
        end, end,
    )

    try:
        with open_db() as connection:
            cursor = connection.cursor()
            cursor.execute(query, params)
            rows = [_row_to_dict(cursor, row) for row in cursor.fetchall()]
    except Exception:
        logging.exception("Failed to query sensor history.")
        return _json_response({"error": "database_error"}, status_code=500)

    return _json_response(
        {"count": len(rows), "limit": limit, "items": rows}
    )


@app.function_name(name="SensorsDevices")
@app.route(route="sensors/devices", methods=["GET", "OPTIONS"])
def sensors_devices(req: func.HttpRequest) -> func.HttpResponse:
    """Distinct device ids that have stored measurements."""
    if req.method == "OPTIONS":
        return func.HttpResponse("", status_code=204, headers=_cors_headers())

    if _authenticated_user(req) is None:
        return _unauthorized()

    query = "SELECT DISTINCT device_id FROM dbo.SensorData ORDER BY device_id"

    try:
        with open_db() as connection:
            cursor = connection.cursor()
            cursor.execute(query)
            devices = [row[0] for row in cursor.fetchall()]
    except Exception:
        logging.exception("Failed to query device list.")
        return _json_response({"error": "database_error"}, status_code=500)

    return _json_response({"count": len(devices), "items": devices})


@app.function_name(name="Health")
@app.route(route="health", methods=["GET", "OPTIONS"])
def health(req: func.HttpRequest) -> func.HttpResponse:
    """Unauthenticated liveness probe for the function app."""
    if req.method == "OPTIONS":
        return func.HttpResponse("", status_code=204, headers=_cors_headers())
    return _json_response({"status": "ok"})

