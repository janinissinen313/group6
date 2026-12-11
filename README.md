# Azure IoT Home Sensors

Collects temperature, humidity and (optionally) pressure from Raspberry Pi sensor devices and stores the readings in Azure SQL Database. Devices publish telemetry to an Azure IoT Hub, an Azure Function ingests it into SQL and serves it to a web frontend over an Entra ID–protected API.

```
Raspberry Pi device  ->  IoT Hub (events endpoint)  ->  Azure Function  ->  Azure SQL
                                                                          |
                                                             Entra ID protected HTTP API
                                                                          |
                                                                       Frontend
```

## Components

| Path | Purpose |
| --- | --- |
| `device/` | Raspberry Pi collector. Reads the sensor, publishes JSON telemetry to IoT Hub. See `device/raspi.md`. |
| `azure_functions/` | Azure Functions app (Python v2 model, Extension Bundle v4): telemetry ingestor and data API. |
| `azure_sql/schema.sql` | Idempotent script creating the `dbo.SensorData` table, range checks and indexes. |

## Azure Functions backend

**`SensorDataIngestor`** — Event Hub trigger on the IoT Hub built-in `events` endpoint. Reads the device payload (`device_id`, `temperature_c`, `humidity_percent`, optional `pressure_hpa`, `measured_at`, `source`, `sensor_model`), falls back to IoT Hub system properties for the device id, clamps the `source` to `sensor`/`manual`, skips malformed or out-of-range messages and inserts the rest into `dbo.SensorData`. Database errors are raised so the Functions host retries.

**Data API** — JSON responses, CORS controlled by `ALLOWED_ORIGINS`. All endpoints except health require an authenticated Microsoft Entra ID principal injected by App Service Authentication (`X-MS-CLIENT-PRINCIPAL`); unauthenticated requests get HTTP 401.

| Endpoint | Description |
| --- | --- |
| `GET /api/sensors/latest[?device_id=]` | Latest reading per device. |
| `GET /api/sensors/history[?device_id=&start=&end=&limit=]` | Readings in a time range, newest first (`limit` default 100, max 1000). |
| `GET /api/sensors/devices` | Distinct device ids with stored data. |
| `GET /api/health` | Unauthenticated liveness probe. |

## Application settings

| Setting | Description |
| --- | --- |
| `IOTHUB_EVENTHUB_CONNECTION_STRING` | IoT Hub policy connection string with `EntityPath=events`. |
| `SQL_CONNECTION_STRING` | Full connection string, or omitted so it is built from the values below. |
| `SQL_SERVER` / `SQL_DATABASE` | Azure SQL server and database. |
| `SQL_USER` / `SQL_PASSWORD` / `SQL_AUTHENTICATION` | Login details; `Authentication=ActiveDirectoryDefault` plus a managed identity is the intended configuration. |
This is not implemented for now -> | `REQUIRE_ENTRA_AUTH` | `true` by default. Set to `false` only for local development. |
| `ALLOWED_ORIGINS` | Comma-separated frontend origins allowed by CORS. |

## Local development

Run the schema once against your Azure SQL database, then:

```bash
cd azure_functions
pip install -r requirements.txt
func start
```

Create `local.settings.json` from the settings documented in `azure_functions/azure_backend.json`, using a SQL-authentication connection string and `REQUIRE_ENTRA_AUTH=false`. See `azure_backend.json` for the deployment configuration, the Entra ID app registration and a sample telemetry payload.

## Secrets

Connection strings and keys live in application settings or Key Vault. Never commit `.env` files or `local.settings.json`.