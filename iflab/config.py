"""Runtime configuration (override with environment variables)."""
import os
from pathlib import Path

# Where cases (backups, decrypted copies, results) are stored.
# Kept OUTSIDE the repository so personal data is never committed by accident.
DATA_DIR = Path(os.environ.get("IFLAB_DATA", Path.home() / "iFLab-cases")).expanduser()

# The web GUI only listens on the loopback interface.
HOST = os.environ.get("IFLAB_HOST", "127.0.0.1")
PORT = int(os.environ.get("IFLAB_PORT", "8765"))

# Rows per page in table views.
PAGE_SIZE = 100
