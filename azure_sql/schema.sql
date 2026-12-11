-- =============================================================================
-- Azure SQL Database schema for Azure-IoT-home-sensors
--
-- Target: Azure SQL Database (single database), run once against the backend
-- database (e.g. "HomeSensors") using SSMS, sqlcmd or the Azure portal query
-- editor.
--
-- The table "dbo.SensorData" stores the telemetry messages relayed from the
-- Raspberry Pi devices through Azure IoT Hub to the Azure Function
-- (azure_functions/azure_backend.py). Column names match the JSON payload
-- produced by device/send_telemetry.py:
--
--   {
--     "device_id":       "raspberrypi-01",
--     "temperature_c":   22.5,
--     "humidity_percent": 45.0,
--     "pressure_hpa":    1013.25,            -- optional
--     "measured_at":     "2026-01-01T12:00:00+00:00",  -- ISO 8601 UTC
--     "source":          "sensor",           -- 'sensor' or 'manual'
--     "sensor_model":    "aht20+bmp280"      -- optional metadata
--   }
-- =============================================================================

IF NOT EXISTS (
    SELECT 1 FROM sys.tables
    WHERE schema_id = SCHEMA_ID('dbo') AND name = 'SensorData'
)
BEGIN
    CREATE TABLE dbo.SensorData
    (
        id               INT IDENTITY(1,1)  NOT NULL,
        device_id        NVARCHAR(100)      NOT NULL,
        temperature_c    DECIMAL(6,2)       NOT NULL,
        humidity_percent DECIMAL(5,2)       NOT NULL,
        pressure_hpa     DECIMAL(7,2)       NULL,
        source           NVARCHAR(20)       NOT NULL
            CONSTRAINT DF_SensorData_source DEFAULT ('sensor'),
        sensor_model     NVARCHAR(50)       NULL,
        measured_at      DATETIME2(3)       NOT NULL,
        received_at      DATETIME2(3)       NOT NULL
            CONSTRAINT DF_SensorData_received_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT PK_SensorData PRIMARY KEY CLUSTERED (id),

        -- Source column must be 'sensor' or 'manual' (see device code).
        CONSTRAINT CK_SensorData_source
            CHECK (source IN ('sensor', 'manual')),

        -- Range checks mirror the validation in device/sensor.py.
        CONSTRAINT CK_SensorData_temperature_c
            CHECK (temperature_c BETWEEN -50.0 AND 100.0),
        CONSTRAINT CK_SensorData_humidity_percent
            CHECK (humidity_percent BETWEEN 0.0 AND 100.0),
        CONSTRAINT CK_SensorData_pressure_hpa
            CHECK (pressure_hpa IS NULL
                   OR pressure_hpa BETWEEN 300.0 AND 1100.0)
    );
END
GO

-- Supporting index for the frontend queries: latest reading per device and
-- time-range history queries (device_id + measured_at).
IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = 'IX_SensorData_device_measured'
      AND object_id = OBJECT_ID('dbo.SensorData')
)
BEGIN
    CREATE NONCLUSTERED INDEX IX_SensorData_device_measured
        ON dbo.SensorData (device_id, measured_at DESC);
END
GO

