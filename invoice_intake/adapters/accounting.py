"""Client for the existing accounting system API (spec is fixed; we adapt to it)."""

from __future__ import annotations

import httpx


class AccountingClient:
    def __init__(self, base_url: str, api_key: str):
        self.client = httpx.Client(base_url=base_url, headers={"X-API-Key": api_key}, timeout=20)

    def _data(self, resp: httpx.Response):
        body = resp.json()
        if not body.get("success"):
            raise RuntimeError(f"{resp.status_code} {body.get('error')}")
        return body["data"]

    def health(self) -> dict:
        return self._data(self.client.get("/health"))

    def partners(self) -> list[dict]:
        return self._data(self.client.get("/partners"))["partners"]

    def tax_codes(self) -> list[dict]:
        return self._data(self.client.get("/tax-codes"))["tax_codes"]

    def invoices(self) -> list[dict]:
        return self._data(self.client.get("/invoices"))["invoices"]

    def register(self, payload: dict) -> tuple[int, dict]:
        """Returns (http_status, envelope). Never raises on business errors: the caller routes them."""
        resp = self.client.post("/invoices", json=payload)
        return resp.status_code, resp.json()

    def reset(self) -> dict:
        return self._data(self.client.delete("/invoices"))
