"""Container entrypoint helper: create the schema and seed demo history on first boot only."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db  # noqa: E402

if __name__ == "__main__":
    db.init_db()
    if not db.scalar("SELECT COUNT(*) FROM leads"):
        print("Empty database - seeding synthetic demo history...")
        subprocess.run([sys.executable, "-m", "scripts.seed_demo"], check=True)
    else:
        print("Database already has data - skipping seed.")
