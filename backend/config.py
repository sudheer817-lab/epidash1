"""Central configuration. Override any value with an environment variable."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("EPIDASH_DATA_DIR", BASE_DIR / "data"))
DB_PATH = Path(os.getenv("EPIDASH_DB", DATA_DIR / "epidash.db"))
GEO_DIR = DATA_DIR / "geo"            # optional: put districts.geojson here for choropleth polygons

TENANT_ID = "demo-org"
DATASET_ID = "surveillance-weekly"

# Privacy: counts between 1 and (threshold-1) are hidden from roles without "small_cells.view"
SMALL_CELL_THRESHOLD = int(os.getenv("EPIDASH_SMALL_CELL_THRESHOLD", "3"))
# A week is "provisional" when statewide facility reporting completeness is below this (%)
PROVISIONAL_COMPLETENESS_PCT = float(os.getenv("EPIDASH_PROVISIONAL_PCT", "90"))

# Forecast gates (PRD section 5: pilot defaults, to be validated with the epidemiologist)
FORECAST_ENABLED = os.getenv("EPIDASH_FORECAST_ENABLED", "true").lower() == "true"
FORECAST_MIN_WEEKS = 104
FORECAST_MIN_COMPLETENESS = 0.90
FORECAST_MIN_EVAL_CASES = 24
FORECAST_COVERAGE_RANGE = (0.70, 0.90)

SESSION_HOURS = 8
MAX_UPLOAD_MB = 50
MAX_UPLOAD_ROWS = 250_000
AI_RATE_LIMIT_PER_MIN = 30

# Optional LLM (used ONLY to interpret hard-to-parse questions into an allow-listed plan).
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
LLM_MODEL = os.getenv("EPIDASH_LLM_MODEL", "claude-sonnet-5-5")

DEMO_PASSWORD = os.getenv("EPIDASH_DEMO_PASSWORD", "EpiDash@2026")
