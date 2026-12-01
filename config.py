import os

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def _int(name, default):
    try:
        return int(os.getenv(name, str(default)).strip())
    except ValueError:
        return default


VK_TOKEN = os.getenv("VK_TOKEN", "").strip()
VK_GROUP_ID = _int("VK_GROUP_ID", 0)

ADMIN_IDS = set()
for _x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(","):
    if _x.isdigit():
        ADMIN_IDS.add(int(_x))

AUCTION_MINUTES = _int("AUCTION_MINUTES", 15)
MIN_PRICE = _int("MIN_PRICE", 50)
MAX_PRICE = _int("MAX_PRICE", 100000)

DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "taxi.db"))
