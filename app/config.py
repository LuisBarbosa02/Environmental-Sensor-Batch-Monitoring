"""Runtime settings and assumptions for the municipal pilot."""
import os
from datetime import date, timedelta
from pathlib import Path

MONGO_URI = os.getenv('MONGO_URI', 'mongodb://localhost:27017')
DATABASE = os.getenv('MONGO_DATABASE', 'temperature_monitoring')
CSV_PATH = Path(os.getenv('CSV_PATH', 'data/iot_telemetry_data.csv'))
REPORT_DIR = Path(os.getenv('REPORT_DIR', 'reports'))
BATCH_SIZE = int(os.getenv('BATCH_SIZE', '1000'))

START = date.fromisoformat(os.getenv('SOURCE_START_DATE', '2020-07-12'))
END = date.fromisoformat(os.getenv('SOURCE_END_DATE', '2020-07-21'))  # exclusive
STATIONS = ('00:0f:00:70:91:0a', '1c:bf:ce:15:ec:4d', 'b8:27:eb:bf:9d:51')
REFERENCE_START = date.fromisoformat(os.getenv('REFERENCE_START', '2020-07-13'))
REFERENCE = tuple(REFERENCE_START + timedelta(days=i) for i in range(3))
COUNT_TOLERANCE = 0.10
REVIEW_DAYS = 3
