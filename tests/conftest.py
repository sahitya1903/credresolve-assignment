"""Make every test hermetic: ignore the developer's .env provider and keys, so tests never call a real API.

app.config only fills variables that are not already set (setdefault), so blanking them here - before any test
module imports the app - wins over whatever .env contains. Tests that exercise a provider patch settings directly.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["LLM_PROVIDER"] = "anthropic"
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["GROQ_API_KEY"] = ""
os.environ["DB_PATH"] = "tests/test.db"
os.environ["SCHEDULER_ENABLED"] = "0"
