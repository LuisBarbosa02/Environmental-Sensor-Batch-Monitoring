"""Runtime settings and assumptions for the municipal pilot."""
import os
from datetime import date, timedelta
from pathlib import Path

MONGO_URI = os.getenv('MONGO_URI', 'mongodb://localhost:27017')
DATABASE = os.getenv('MONGO_DATABASE', 'temperature_monitoring')
CSV_PATH = Path(os.getenv('CSV_PATH', 'data/iot_telemetry_data.csv'))
REPORT_DIR = Path(os.getenv('REPORT_DIR', 'reports'))
BATCH_SIZE = int(os.getenv('BATCH_SIZE', '1000'))

STATIONS = ('00:0f:00:70:91:0a', '1c:bf:ce:15:ec:4d', 'b8:27:eb:bf:9d:51')

# Edit these two dates for the study. Both endpoints are included.
# The test runner supplies the original sample dates inside its own containers.
REFERENCE_START = date.fromisoformat(os.getenv('REFERENCE_START', '2020-07-13'))
REFERENCE_END = date.fromisoformat(os.getenv('REFERENCE_END', '2020-07-15'))
COUNT_TOLERANCE = 0.10
REVIEW_DAYS = 3

# Simulated DHT22 limits in °C. Verify the instrument range before deployment.
TEMP_MIN_C = -40.0
TEMP_MAX_C = 80.0


def reference_dates(start, end):
    if end < start:
        raise ValueError('REFERENCE_END must be on or after REFERENCE_START')
    return tuple(start + timedelta(days=i) for i in range((end - start).days + 1))


REFERENCE = reference_dates(REFERENCE_START, REFERENCE_END)
