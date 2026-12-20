import os
import sys
from typing import List, Optional, Any, Dict
import yaml

class Config:
    TOKEN: str = ""
    GUILD_ID: int = 0
    LOG_CHANNEL_ID: int = 0
    MEMBER_COUNT_CHANNEL_ID: int = 0
    COUNTING_CHANNEL_ID: int = 0
    STAFF_ROLE_ID: int = 0
    MEMBER_ROLE_ID: int = 0

    TICKET_NORMAL: int = 0
    TICKET_ORDER: int = 0
    TICKET_STAFF_APP: int = 0
    TICKET_CHANNEL_ID: int = 0
    SUPPORT_CATEGORY_ID: int = 0

    BUYER_ROLE_ID: int = 0
    REQUESTS_CHANNEL_ID: int = 0
    SALES_CHANNEL_ID: int = 0
    REVIEWS_CHANNEL_ID: int = 1112770875859673138
    INVITE_REWARDS_CHANNEL_ID: int = 1582427012600037406
    INVITE_MIN_ACCOUNT_AGE_DAYS: int = 14
    INVITE_MIN_STAY_HOURS: int = 24
    INVITE_CLAIM_COOLDOWN_HOURS: int = 24
    INVITES_DB_PATH: str = "data/invites.db"
    INTERNAL_API_SECRET: str = ""
    INTERNAL_HTTP_PORT: int = 8080
    STORE_API_URL: str = "https://store.csky.dev"
    BACKEND_API_URL: str = "http://csky-backend:4000"
    PAYMENT_GATEWAY_URL: str = "https://payment.csky.dev"

    @classmethod
    def load(cls, config_path: Optional[str] = None):
        data: Optional[Dict[str, Any]] = None

        search_paths = [
            config_path,
            "config.yml",
            "/app/config.yml",
        ]

        for path in search_paths:
            if path and os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = yaml.safe_load(f) or {}
                    break
                except Exception:
                    pass

        cls.TOKEN = cls._get_str(data, "Token", "DISCORD_TOKEN")
        cls.GUILD_ID = cls._get_int(data, "Guild-ID", "GUILD_ID")
        cls.LOG_CHANNEL_ID = cls._get_int(data, "Log-Channel-ID", "LOG_CHANNEL_ID")
        cls.MEMBER_COUNT_CHANNEL_ID = cls._get_int(data, "Member-Count-Channel-ID", "MEMBER_COUNT_CHANNEL_ID")
        cls.COUNTING_CHANNEL_ID = cls._get_int(data, "Counting-Channel-ID", "COUNTING_CHANNEL_ID")
        cls.STAFF_ROLE_ID = cls._get_int(data, "Staff-Role-ID", "STAFF_ROLE_ID")
        cls.MEMBER_ROLE_ID = cls._get_int(data, "Member-Role-ID", "MEMBER_ROLE_ID")
        cls.SUPPORT_CATEGORY_ID = cls._get_int(data, "Support-Category-ID", "SUPPORT_CATEGORY_ID", required=False)
        cls.TICKET_CHANNEL_ID = cls._get_int(data, "Ticket-Channel-ID", "TICKET_CHANNEL_ID", required=False)
        cls.TICKET_NORMAL = cls._get_int(data, "Ticket-Normal-Category", "TICKET_NORMAL_CATEGORY")
        cls.TICKET_ORDER = cls._get_int(data, "Ticket-Order-Category", "TICKET_ORDER_CATEGORY")
        cls.TICKET_STAFF_APP = cls._get_int(data, "Ticket-Staff-App-Category", "TICKET_STAFF_APP_CATEGORY")
        cls.BUYER_ROLE_ID = cls._get_int(data, "Buyer-Role-ID", "BUYER_ROLE_ID", required=False)
        cls.REQUESTS_CHANNEL_ID = cls._get_int(data, "Requests-Channel-ID", "REQUESTS_CHANNEL_ID", required=False)
        cls.SALES_CHANNEL_ID = cls._get_int(data, "Sales-Channel-ID", "SALES_CHANNEL_ID", required=False)
        cls.REVIEWS_CHANNEL_ID = cls._get_int(data, "Reviews-Channel-ID", "REVIEWS_CHANNEL_ID", required=False) or 1112770875859673138
        cls.INVITE_REWARDS_CHANNEL_ID = cls._get_int(data, "Invite-Rewards-Channel-ID", "INVITE_REWARDS_CHANNEL_ID", required=False) or 1582427012600037406
        cls.INVITE_MIN_ACCOUNT_AGE_DAYS = cls._get_int(data, "Invite-Min-Account-Age-Days", "INVITE_MIN_ACCOUNT_AGE_DAYS", required=False) or 14
        stay_str = cls._get_str(data, "Invite-Min-Stay-Hours", "INVITE_MIN_STAY_HOURS", required=False)
        if stay_str:
            try:
                cls.INVITE_MIN_STAY_HOURS = max(0, int(stay_str))
            except ValueError:
                print(f"[ERROR] Config value for 'INVITE_MIN_STAY_HOURS'/'Invite-Min-Stay-Hours' must be an integer, got '{stay_str}'", file=sys.stderr)
                sys.exit(1)
        else:
            cls.INVITE_MIN_STAY_HOURS = 24

        cd_str = cls._get_str(data, "Invite-Claim-Cooldown-Hours", "INVITE_CLAIM_COOLDOWN_HOURS", required=False)
        if cd_str:
            try:
                cls.INVITE_CLAIM_COOLDOWN_HOURS = max(0, int(cd_str))
            except ValueError:
                print(f"[ERROR] Config value for 'INVITE_CLAIM_COOLDOWN_HOURS'/'Invite-Claim-Cooldown-Hours' must be an integer, got '{cd_str}'", file=sys.stderr)
                sys.exit(1)
        else:
            cls.INVITE_CLAIM_COOLDOWN_HOURS = 24
        cls.INVITES_DB_PATH = cls._get_str(data, "Invites-DB-Path", "INVITES_DB_PATH", required=False) or "data/invites.db"
        cls.INTERNAL_API_SECRET = cls._get_str(data, "Internal-API-Secret", "INTERNAL_API_SECRET", required=False)
        cls.INTERNAL_HTTP_PORT = cls._get_int(data, "Internal-HTTP-Port", "INTERNAL_HTTP_PORT", required=False) or 8080
        cls.STORE_API_URL = cls._get_str(data, "Store-API-URL", "STORE_API_URL", required=False) or "https://store.csky.dev"
        cls.BACKEND_API_URL = cls._get_str(data, "Backend-API-URL", "BACKEND_API_URL", required=False) or "http://csky-backend:4000"
        cls.PAYMENT_GATEWAY_URL = cls._get_str(data, "Payment-Gateway-URL", "PAYMENT_GATEWAY_URL", required=False) or "https://payment.csky.dev"

    @classmethod
    def _get_str(cls, data: Optional[Dict[str, Any]], yaml_key: str, env_key: str, required: bool = True) -> str:
        env_val = os.getenv(env_key)
        if env_val and env_val.strip():
            return env_val.strip()

        if data and yaml_key in data and data[yaml_key] is not None:
            return str(data[yaml_key]).strip()

        if required:
            print(f"[ERROR] Missing required config value. Please set ENV: '{env_key}' (or '{yaml_key}' in config.yml)", file=sys.stderr)
            sys.exit(1)
        return ""

    @classmethod
    def _get_int(cls, data: Optional[Dict[str, Any]], yaml_key: str, env_key: str, required: bool = True) -> int:
        val_str = cls._get_str(data, yaml_key, env_key, required=required)
        if not val_str:
            return 0
        try:
            return int(val_str)
        except ValueError:
            print(f"[ERROR] Config value for '{env_key}'/'{yaml_key}' must be an integer, got '{val_str}'", file=sys.stderr)
            if required:
                sys.exit(1)
            return 0

    @classmethod
    def _get_list(cls, data: Optional[Dict[str, Any]], yaml_key: str, env_key: str, required: bool = False) -> List[str]:
        env_val = os.getenv(env_key)
        if env_val and env_val.strip():
            return [x.strip() for x in env_val.split(",") if x.strip()]

        if data and yaml_key in data and data[yaml_key] is not None:
            val = data[yaml_key]
            if isinstance(val, list):
                return [str(x).strip() for x in val if x]
            elif isinstance(val, str):
                return [x.strip() for x in val.split(",") if x.strip()]

        if required:
            print(f"[ERROR] Missing required list value. Please set ENV: '{env_key}' (or '{yaml_key}' in config.yml)", file=sys.stderr)
            sys.exit(1)
        return []
