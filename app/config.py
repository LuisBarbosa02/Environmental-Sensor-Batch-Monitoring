"""Runtime settings and assumptions for the municipal pilot."""
import os
from datetime import date, timedelta
from pathlib import Path

MONGO_URI = os.getenv('MONGO_URI', 'mongodb://localhost:27017')
DATABASE = os.getenv('MONGO_DATABASE', 'temperature_monitoring')
CSV_PATH = Path(os.getenv('CSV_PATH', 'data/iot_telemetry_data.csv'))
REPORT_DIR = Path(os.getenv('REPORT_DIR', 'reports'))
BATCH_SIZE = int(os.getenv('BATCH_SIZE', '1000'))

# Input names can change independently of the stored measurement names.
# Example for a renamed temperature column: {'temp': 'air_temperature'}
SOURCE_COLUMNS = {}
BOUNDS = {'temp': (-273.15, None), 'humidity': (0, 100), 'co': (0, None),
          'lpg': (0, None), 'smoke': (0, None)}
BOOLEAN_FIELDS = ('light', 'motion')


def selected_metrics(extra=''):
    requested = {s.strip() for s in extra.split(',') if s.strip()} | {'temp'}
    supported = (*BOUNDS, *BOOLEAN_FIELDS)
    unknown = requested.difference(supported)
    if unknown:
        raise ValueError(f'Unknown measurements: {sorted(unknown)}')
    return tuple(name for name in supported if name in requested)


METRICS = selected_metrics(os.getenv('EXTRA_METRICS', ''))
START = date.fromisoformat(os.getenv('SOURCE_START_DATE', '2020-07-12'))
END = date.fromisoformat(os.getenv('SOURCE_END_DATE', '2020-07-21'))  # exclusive
STATIONS = ('00:0f:00:70:91:0a', '1c:bf:ce:15:ec:4d', 'b8:27:eb:bf:9d:51')
REFERENCE_START = date.fromisoformat(os.getenv('REFERENCE_START', '2020-07-13'))
REFERENCE = tuple(REFERENCE_START + timedelta(days=i) for i in range(3))
COUNT_TOLERANCE = 0.10
REVIEW_DAYS = 3
