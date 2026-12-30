import logging
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

def _env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "t", "yes", "y", "on")

# ================= 트레이딩 설정 =================
MARKETS = ["KRW-ETH", "KRW-SOL","KRW-BTC"]
UNIT = 1                     # 1 = 1분봉, 60 = 1시간봉 (1, 3, 5, 15, 60, 240 가능)
SIGMA_THRESHOLD = 3.0        # 현재 고정 기준 (±3.0σ) - 추후 Agent 판단값으로 대체 예정
ORDER_AMOUNT_KRW = 40000.0   # 매수 기본 단위 (10,000원 -> 20,000(26.12.07) -> 40,000(26.12.20))
FEE_RATE = float(os.getenv("FEE_RATE", "0.0005"))  # 업비트 원화 마켓 기본 수수료율 (0.05%)
COOLDOWN_SEC = 300           # 동일 방향 재알림/재주문 최소 대기 시간(초)

# ================= 경로 설정 =================
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))

LOG_FILE = os.getenv("LOG_PATH", str(DATA_DIR / "bb_sigma_tracker.log"))
DB_FILE = os.getenv("DB_PATH", str(DATA_DIR / "bb_tasks.db"))
HISTORY_JSON_FILE = os.getenv("HISTORY_JSON_PATH", str(DATA_DIR / "bb_tasks_history.json"))

Path(LOG_FILE).parent.mkdir(parents=True, exist_ok=True)
Path(DB_FILE).parent.mkdir(parents=True, exist_ok=True)
Path(HISTORY_JSON_FILE).parent.mkdir(parents=True, exist_ok=True)

# ================= API 키 및 URL =================
TELEGRAM_TOKEN = os.getenv("TELEBOT_TKN")
CHAT_ID = os.getenv("TELEBOT_CID")
UPBIT_ACCESS_KEY = os.getenv("UAK")
UPBIT_SECRET_KEY = os.getenv("USK")

UPBIT_REST_URL = "https://api.upbit.com"
UPBIT_WS_URL = "wss://api.upbit.com/websocket/v1"

TELEGRAM_NOTIFY_ORDER = _env_bool("TELEGRAM_NOTIFY_ORDER", False)
TELEGRAM_NOTIFY_FILL = _env_bool("TELEGRAM_NOTIFY_FILL", True)

# ================= 로거 설정 =================
logger = logging.getLogger("SigmaTrader")
logger.setLevel(logging.INFO)

if not logger.handlers:
    formatter = logging.Formatter("%(asctime)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    file_handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)