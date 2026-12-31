"""eBay Browse API collector (Step 2: Official API first).

Note: eBay API returns live asking listings only (5,000 calls/day default).
Review eBay's API licence terms before any price modelling or AI training.
"""

from __future__ import annotations

import base64
import os
import time
from typing import Optional

import httpx
from pydantic import BaseModel, Field

from rel_engine.models import utc_now_iso

EBAY_TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
EBAY_BROWSE_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
EBAY_SCOPE = "https://api.ebay.com/oauth/api_scope"


class OfficialOffer(BaseModel):
    part_number: str
    seller: str
    country: str = "Not published"
    price: Optional[float] = None
    currency: str = "USD"
    tax_note: str = "Not published"
    condition: str = "Not published"
    stock: str = "Not published"
    title: str = ""
    url: str
    source_type: str = "ebay_api"
    date_checked: str = Field(default_factory=utc_now_iso)


class EbayBrowseClient:
    """Official eBay Browse API client using OAuth client credentials."""

    def __init__(
        self,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
    ) -> None:
        self.client_id = client_id or os.getenv("EBAY_CLIENT_ID", "")
        self.client_secret = client_secret or os.getenv("EBAY_CLIENT_SECRET", "")
        self._token: Optional[str] = None
        self._token_expiry: float = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def _get_token(self) -> str:
        if self._token and time.monotonic() < self._token_expiry:
            return self._token
        creds = f"{self.client_id}:{self.client_secret}".encode("utf-8")
        b64 = base64.b64encode(creds).decode("ascii")
        resp = httpx.post(
            EBAY_TOKEN_URL,
            headers={
                "Authorization": f"Basic {b64}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"grant_type": "client_credentials", "scope": EBAY_SCOPE},
            timeout=15.0,
        )
        resp.raise_for_status()
        data = resp.json()
        self._token = str(data["access_token"])
        self._token_expiry = time.monotonic() + max(60, int(data.get("expires_in", 7200)) - 120)
        return self._token

    def search_offers(self, part_number: str, limit: int = 10) -> list[OfficialOffer]:
        if not self.configured:
            return []
        try:
            token = self._get_token()
            resp = httpx.get(
                EBAY_BROWSE_URL,
                params={"q": part_number, "limit": min(limit, 50)},
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=15.0,
            )
            resp.raise_for_status()
            payload = resp.json()
        except httpx.HTTPError:
            return []

        offers: list[OfficialOffer] = []
        for item in payload.get("itemSummaries", []):
            price_obj = item.get("price") or {}
            try:
                price_val = float(price_obj["value"]) if "value" in price_obj else None
            except (TypeError, ValueError):
                price_val = None
            seller_obj = item.get("seller") or {}
            loc_obj = item.get("itemLocation") or {}
            qty = item.get("estimatedAvailabilities") or []
            stock_text = "Not published"
            if qty and isinstance(qty, list):
                avail = qty[0].get("estimatedAvailableQuantity")
                if avail is not None:
                    stock_text = str(avail)
                elif qty[0].get("availabilityThreshold"):
                    stock_text = f"In stock (>{qty[0]['availabilityThreshold']})"

            offers.append(
                OfficialOffer(
                    part_number=part_number,
                    seller=str(seller_obj.get("username", "eBay seller")),
                    country=str(loc_obj.get("country", "Not published")),
                    price=price_val,
                    currency=str(price_obj.get("currency", "USD")),
                    condition=str(item.get("condition", "Not published")),
                    stock=stock_text,
                    title=str(item.get("title", "")),
                    url=str(item.get("itemWebUrl", "")),
                    source_type="ebay_api",
                )
            )
        return offers
