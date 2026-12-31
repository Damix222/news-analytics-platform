"""Local ingestion harness. Runtime persistence and HTTP wiring belong to backend."""

import sys
from pathlib import Path

from .collector import main

local_data = Path(__file__).resolve().parents[4] / 'prototypes/news_ingestion/data'
raise SystemExit(main(['--db', str(local_data / 'news.sqlite3'),
                      '--output-dir', str(local_data),
                      *sys.argv[1:], '--contract-export']))
