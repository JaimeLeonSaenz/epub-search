import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

HOME = Path.home() / ".epub-search"
HOME.mkdir(exist_ok=True)
DB_PATH = HOME / "library.db"
CACHE_DIR = HOME / "cache"
CACHE_DIR.mkdir(exist_ok=True)

ZLIBRARY_EMAIL = os.getenv("ZLIBRARY_EMAIL", "")
ZLIBRARY_PASSWORD = os.getenv("ZLIBRARY_PASSWORD", "")
