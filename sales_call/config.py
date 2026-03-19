import os
from pathlib import Path

import openai
from dotenv import load_dotenv

load_dotenv()

DATA_DIR = Path(os.getenv("DATA_DIR", "/var/data"))
REPORTS_DIR = Path(os.getenv("REPORTS_DIR", str(DATA_DIR / "reports")))
SESSIONS_DIR = Path(os.getenv("SESSIONS_DIR", str(DATA_DIR / "sessions_data")))
USERS_DB_FILE = Path(os.getenv("USERS_DB_FILE", str(DATA_DIR / "admin_users.json")))
AUDIT_LOG_FILE = Path(os.getenv("AUDIT_LOG_FILE", str(DATA_DIR / "admin_login_audit.log")))
WEIGHTS_CONFIG_FILE = Path(os.getenv("WEIGHTS_CONFIG_FILE", str(DATA_DIR / "interview_weights.json")))

ADMIN_HASH = "4937c60064b2f2bc7357f6cb89796d30203e1f26e764d192f5642ce17d55502d"
MASTER_DEV_CREDENTIALS = {
    "username": "sinku",
    "password_hash": "3dba197ce0f7f956bc35563ee09b720b7ae22474754e91c13c08672ebe547a49",
}

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
openai_client = openai.OpenAI(api_key=OPENAI_API_KEY)

REPORTS_DIR.mkdir(exist_ok=True, parents=True)
SESSIONS_DIR.mkdir(exist_ok=True, parents=True)
