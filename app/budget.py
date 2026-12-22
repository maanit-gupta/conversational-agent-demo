"""Sarvam credit ledger and the ₹900 hard stop (SPEC section 7).

Every Sarvam call is estimated in ₹ from its size and recorded before the reply
goes out. The total persists: in data/credits.json locally, and in a Vercel Blob
when BLOB_READ_WRITE_TOKEN is set (serverless functions have no lasting disk).
"""

import json
import logging
import threading
import time
from collections import defaultdict

import httpx

from app import config

log = logging.getLogger(__name__)

# ₹ prices from docs.sarvam.ai pricing, checked 2026-12-21 (credits ≈ ₹1).
STT_INR_PER_MIN = 0.49
CHAT_INR_PER_M_IN = 10.0
CHAT_INR_PER_M_OUT = 25.0
TTS_INR_PER_1K_CHARS = 2.0


class BudgetStop(Exception):
    """Sarvam spend reached the hard stop; no more Sarvam calls."""


def stt_cost(seconds: float) -> float:
    return max(seconds, 0) / 60 * STT_INR_PER_MIN


def chat_cost(tokens_in: int, tokens_out: int) -> float:
    return tokens_in / 1e6 * CHAT_INR_PER_M_IN + tokens_out / 1e6 * CHAT_INR_PER_M_OUT


def tts_cost(chars: int) -> float:
    return chars / 1000 * TTS_INR_PER_1K_CHARS


class FileStore:
    def __init__(self, path):
        self.path = path

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self.path)


class BlobStore:
    """One private JSON blob in a Vercel Blob store, over the REST API @vercel/blob uses."""

    API = "https://vercel.com/api/blob"
    PATH = "ledger/credits.json"

    def __init__(self, token: str):
        self.token = token
        # Tokens look like vercel_blob_rw_<storeId>_<secret>.
        store_id = token.split("_")[3] if token.count("_") >= 4 else ""
        self.url = f"https://{store_id}.private.blob.vercel-storage.com/{self.PATH}"
        self.headers = {"authorization": f"Bearer {token}", "x-api-version": "12"}

    def load(self) -> dict:
        with httpx.Client(timeout=10) as c:
            r = c.get(self.url, params={"t": int(time.time() * 1000)}, headers=self.headers)
        if r.status_code == 404:
            return {}
        r.raise_for_status()
        return r.json()

    def save(self, data: dict) -> None:
        with httpx.Client(timeout=10) as c:
            r = c.put(self.API, params={"pathname": self.PATH}, content=json.dumps(data).encode(),
                      headers={**self.headers, "x-vercel-blob-access": "private",
                               "x-allow-overwrite": "true", "x-add-random-suffix": "false",
                               "x-content-type": "application/json", "x-cache-control-max-age": "60"})
        r.raise_for_status()


class Ledger:
    """Total spend (persisted) and per-session spend (this process only)."""

    def __init__(self, store, limit_inr: float = config.BUDGET_LIMIT_INR):
        self.store, self.limit = store, limit_inr
        self.lock = threading.Lock()
        self.sessions: defaultdict[str, float] = defaultdict(float)
        self._data: dict | None = None

    def _state(self) -> dict:
        if self._data is None:
            try:
                data = self.store.load()
            except Exception as e:  # a store we can't read must not hide earlier spend
                log.error("Credit ledger unreadable (%s); refusing Sarvam calls", type(e).__name__)
                data = {"total_inr": self.limit, "unreadable": True}
            # A new store starts from what was spent before it existed (e.g. in local testing).
            self._data = {"total_inr": config.SPENT_BEFORE_INR, "calls": 0, "by_kind": {}, **data}
        return self._data

    @property
    def total(self) -> float:
        with self.lock:
            return float(self._state()["total_inr"])

    def session(self, session_id: str) -> float:
        return self.sessions[session_id]

    def check(self, upcoming_inr: float = 0.0, session_id: str | None = None) -> None:
        """Raise BudgetStop if this call would take spend to the limit, overall or for one session."""
        if self.total + upcoming_inr >= self.limit:
            raise BudgetStop(f"Sarvam spend ₹{self.total:.2f} has reached the ₹{self.limit:.0f} stop")
        if session_id and self.sessions[session_id] + upcoming_inr >= config.SESSION_LIMIT_INR:
            raise BudgetStop(f"This session has used its ₹{config.SESSION_LIMIT_INR:.0f} of Sarvam credits")

    def record(self, session_id: str, kind: str, inr: float) -> None:
        with self.lock:
            data = self._state()
            if data.get("unreadable"):
                return
            data["total_inr"] = round(data["total_inr"] + inr, 6)
            data["calls"] += 1
            data["by_kind"][kind] = round(data["by_kind"].get(kind, 0) + inr, 6)
            data["updated"] = time.time()
            self.sessions[session_id] += inr
            try:
                self.store.save(data)
            except Exception as e:
                log.error("Could not save the credit ledger: %s", type(e).__name__)


def _default_store():
    if config.BLOB_TOKEN:
        return BlobStore(config.BLOB_TOKEN)
    return FileStore(config.DATA_DIR / "credits.json")


ledger = Ledger(_default_store())
