from __future__ import annotations

from decimal import Decimal
import logging
import re
import threading
import time
from typing import Any
import urllib.parse
import httpx

logger = logging.getLogger(__name__)


class XGateAdapter:
    def __init__(
        self,
        api_key: str = "",
        api_url: str = "https://api.xgate.vn/api/v1/transactions",
        receiver_bank: str = "mb",
        receiver_account: str = "9394441571",
        receiver_name: str = "LE VAN NHAT",
        http_client: Any = None,
        cache_ttl_seconds: float = 15.0,
    ) -> None:
        self.api_key = api_key
        self.api_url = api_url
        self.receiver_bank = receiver_bank
        self.receiver_account = receiver_account
        self.receiver_name = receiver_name
        self._http_client = http_client
        self._cache_ttl_seconds = cache_ttl_seconds
        self._cache_lock = threading.Lock()
        self._cached_txns: list[dict[str, Any]] = []
        self._cache_expires_at: float = 0.0
        self._rate_limited_until: float = 0.0

    def generate_payment_info(
        self,
        *,
        transaction_ref: str,
        amount: Decimal,
        order_info: str = "",
    ) -> dict[str, Any]:
        transfer_content = transaction_ref.strip()
        int_amount = int(amount)
        encoded_account_name = urllib.parse.quote_plus(self.receiver_name)
        encoded_content = urllib.parse.quote_plus(transfer_content)

        # Standard VietQR link
        qr_code_url = (
            f"https://img.vietqr.io/image/{self.receiver_bank}-{self.receiver_account}-compact2.png"
            f"?amount={int_amount}&addInfo={encoded_content}&accountName={encoded_account_name}"
        )

        return {
            "transaction_ref": transaction_ref,
            "transfer_content": transfer_content,
            "amount": amount,
            "currency": "VND",
            "bank_name": self.receiver_bank,
            "account_number": self.receiver_account,
            "account_name": self.receiver_name,
            "qr_code_url": qr_code_url,
            "payment_url": qr_code_url,
        }

    def fetch_transactions(
        self,
        *,
        content: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        now = time.monotonic()
        use_cache = content is None and self._http_client is None
        if use_cache:
            with self._cache_lock:
                if now < self._cache_expires_at:
                    return list(self._cached_txns)
                if now < self._rate_limited_until:
                    return list(self._cached_txns)

        headers = {"X-API-Key": self.api_key}
        params: dict[str, Any] = {"limit": limit, "type": "in"}
        if content:
            params["content"] = content

        try:
            if self._http_client is not None:
                resp = self._http_client.get(self.api_url, headers=headers, params=params, timeout=10.0)
            else:
                with httpx.Client(timeout=10.0) as client:
                    resp = client.get(self.api_url, headers=headers, params=params)

            if resp.status_code == 200:
                payload = resp.json()
                if payload.get("success") and "data" in payload:
                    txns = payload["data"].get("transactions", [])
                    if use_cache:
                        with self._cache_lock:
                            self._cached_txns = list(txns)
                            self._cache_expires_at = time.monotonic() + self._cache_ttl_seconds
                    return txns
                logger.warning("[xGate] Unexpected 200 payload: %s", str(payload)[:300])
            elif resp.status_code == 429:
                retry_after = 60.0
                try:
                    retry_after = float(resp.json().get("error", {}).get("retry_after", 60))
                except Exception:
                    pass
                with self._cache_lock:
                    self._rate_limited_until = time.monotonic() + retry_after
                logger.warning("[xGate] Rate limited (429), backing off for %.0fs", retry_after)
                return list(self._cached_txns)
            else:
                logger.warning("[xGate] Non-200 HTTP %s: %s", resp.status_code, resp.text[:300])
        except Exception as exc:
            logger.warning("[xGate] fetch_transactions failed: %s", exc)
            return list(self._cached_txns) if use_cache else []
        return []

    def verify_transaction(
        self,
        *,
        transaction_ref: str,
        expected_amount: Decimal,
    ) -> tuple[bool, str | None, Decimal | None]:
        target_ref = transaction_ref.strip().lower()
        target_compact = re.sub(r"[^a-z0-9]", "", target_ref)

        # Single cached unfiltered request (max 4 req/min, safely under xGate's 5 req/min limit)
        recent = self.fetch_transactions(content=None, limit=50)
        for tx in recent:
            tx_type = str(tx.get("type", "")).lower()
            if tx_type and tx_type != "in":
                continue
            raw_content = str(tx.get("content") or tx.get("description") or "").lower()
            compact_content = re.sub(r"[^a-z0-9]", "", raw_content)
            if target_ref in raw_content or (target_compact and target_compact in compact_content):
                try:
                    amount = Decimal(str(tx.get("amount", "0")))
                except Exception:
                    amount = Decimal("0")
                if amount >= expected_amount:
                    tx_id = str(tx.get("id", ""))
                    return True, tx_id, amount
        return False, None, None
