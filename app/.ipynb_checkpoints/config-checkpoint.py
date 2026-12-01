"""
Configurations and variables.
"""
import os
from pathlib import Path

MONGO_URI = os.getenv('MONGO_URI', 'mongodb://localhost:27017')
DATABASE = os.getenv('MONGO_DATABASE', 'environmental_monitoring')
CSV_PATH = Path(os.getenv('CSV_PATH', 'data/iot_telemetry_data.csv'))
REPORT_DIR = Path(os.getenv('REPORT_DIR', 'reports'))
BATCH_SIZE = int(os.getenv('BATCH_SIZE', '1000'))