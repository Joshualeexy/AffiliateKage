import datetime
import hashlib
import hmac
import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional
import requests

logger = logging.getLogger(__name__)


class AmazonPAAPIClient:
    """Official Amazon Product API client supporting BOTH:
      - Amazon Creators API v3.1 (OAuth 2.0 Client Credentials, `amzn1.application-oa2-client...`)
      - Legacy Amazon PA-API 5.0 (AWS SigV4, `AKIA...`)

    Zero third-party SDK dependencies — uses Python stdlib + requests.
    Auto-detects mode from AMAZON_PAAPI_ACCESS_KEY (or AMAZON_CREATORS_CREDENTIAL_ID).
    """

    DEFAULT_HOST = "webservices.amazon.com"
    DEFAULT_REGION = "us-east-1"
    DEFAULT_MARKETPLACE = "www.amazon.com"
    SERVICE = "ProductAdvertisingAPI"

    # Creators API v3.1 (North America)
    CREATORS_TOKEN_URL = "https://api.amazon.com/auth/o2/token"
    CREATORS_BASE_URL = "https://creatorsapi.amazon/catalog/v1"
    CREATORS_SCOPE = "creatorsapi::default"

    CREATORS_RESOURCES = [
        "images.primary.large",
        "itemInfo.title",
        "itemInfo.byLineInfo",
        "itemInfo.features",
        "itemInfo.productInfo",
        "itemInfo.technicalInfo",
        "itemInfo.manufactureInfo",
        "offersV2.listings.price",
        "offersV2.listings.availability",
        "browseNodeInfo.browseNodes.salesRank",
        "browseNodeInfo.websiteSalesRank",
    ]

    PAAPI5_RESOURCES = [
        "Images.Primary.Large",
        "ItemInfo.Title",
        "ItemInfo.ByLineInfo",
        "ItemInfo.Features",
        "ItemInfo.ProductInfo",
        "ItemInfo.TechnicalInfo",
        "ItemInfo.ManufactureInfo",
        "Offers.Listings.Price",
        "Offers.Listings.Availability.Message",
        "Offers.Listings.DeliveryInfo.IsPrimeEligible",
        "BrowseNodeInfo.BrowseNodes.SalesRank",
        "BrowseNodeInfo.WebsiteSalesRank",
    ]

    def __init__(
        self,
        access_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        partner_tag: Optional[str] = None,
        host: Optional[str] = None,
        region: Optional[str] = None,
        marketplace: Optional[str] = None,
        timeout: int = 15,
    ):
        self.access_key = (
            access_key
            or os.getenv("AMAZON_PAAPI_ACCESS_KEY", "")
            or os.getenv("AMAZON_CREATORS_CREDENTIAL_ID", "")
        ).strip()
        self.secret_key = (
            secret_key
            or os.getenv("AMAZON_PAAPI_SECRET_KEY", "")
            or os.getenv("AMAZON_CREATORS_CREDENTIAL_SECRET", "")
        ).strip()
        self.partner_tag = (partner_tag or os.getenv("AMAZON_AFFILIATE_TAG", "")).strip()
        self.host = (host or os.getenv("AMAZON_PAAPI_HOST", self.DEFAULT_HOST)).strip()
        self.region = (region or os.getenv("AMAZON_PAAPI_REGION", self.DEFAULT_REGION)).strip()
        self.marketplace = (marketplace or os.getenv("AMAZON_PAAPI_MARKETPLACE", self.DEFAULT_MARKETPLACE)).strip()
        self.timeout = timeout
        self._last_call_ts = 0.0
        self._oauth_token: Optional[str] = None
        self._oauth_expires_at: float = 0.0

    @property
    def is_configured(self) -> bool:
        return bool(self.access_key and self.secret_key and self.partner_tag)

    @property
    def is_creators_api(self) -> bool:
        """Auto-detect Amazon Creators API v3.x OAuth2 credentials."""
        return self.access_key.startswith("amzn1.")

    def _rate_limit_wait(self) -> None:
        """Respect baseline 1 req/sec rate limit."""
        elapsed = time.time() - self._last_call_ts
        if elapsed < 1.15:
            time.sleep(1.15 - elapsed)
        self._last_call_ts = time.time()

    # ── Creators API v3.1 (OAuth 2.0 Client Credentials) ─────────────────────

    def _get_oauth_token(self) -> Optional[str]:
        """Fetch and cache an LwA OAuth2 Bearer token (machine-to-machine, no login)."""
        now = time.time()
        if self._oauth_token and now < self._oauth_expires_at - 60:
            return self._oauth_token

        try:
            resp = requests.post(
                self.CREATORS_TOKEN_URL,
                json={
                    "grant_type": "client_credentials",
                    "client_id": self.access_key,
                    "client_secret": self.secret_key,
                    "scope": self.CREATORS_SCOPE,
                },
                headers={"Content-Type": "application/json"},
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                data = resp.json()
                token = data.get("access_token")
                expires_in = int(data.get("expires_in") or 3600)
                if token:
                    self._oauth_token = token
                    self._oauth_expires_at = now + expires_in
                    return token
            logger.warning("Creators API OAuth token failed HTTP %d: %s", resp.status_code, resp.text[:250])
            return None
        except Exception as e:
            logger.warning("Creators API OAuth token request error: %s", e)
            return None

    def _post_creators(self, endpoint: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        token = self._get_oauth_token()
        if not token:
            return None

        self._rate_limit_wait()
        url = f"{self.CREATORS_BASE_URL}/{endpoint}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "x-marketplace": self.marketplace,
        }
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=self.timeout)
            if resp.status_code == 200:
                return resp.json()
            logger.warning("Creators API %s returned HTTP %d: %s", endpoint, resp.status_code, resp.text[:300])
            return None
        except Exception as e:
            logger.warning("Creators API %s request failed: %s", endpoint, e)
            return None

    # ── Legacy PA-API 5.0 (AWS SigV4) ────────────────────────────────────────

    @staticmethod
    def _sign(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    def _get_signature_key(self, date_stamp: str) -> bytes:
        k_date = self._sign(("AWS4" + self.secret_key).encode("utf-8"), date_stamp)
        k_region = self._sign(k_date, self.region)
        k_service = self._sign(k_region, self.SERVICE)
        return self._sign(k_service, "aws4_request")

    def _build_signed_headers(self, target: str, path: str, payload_str: str) -> Dict[str, str]:
        now = datetime.datetime.now(datetime.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")

        content_type = "application/json; charset=utf-8"
        content_encoding = "amz-1.0"

        canonical_headers = (
            f"content-encoding:{content_encoding}\n"
            f"content-type:{content_type}\n"
            f"host:{self.host}\n"
            f"x-amz-date:{amz_date}\n"
            f"x-amz-target:{target}\n"
        )
        signed_headers = "content-encoding;content-type;host;x-amz-date;x-amz-target"
        payload_hash = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()

        canonical_request = "\n".join([
            "POST",
            path,
            "",
            canonical_headers,
            signed_headers,
            payload_hash,
        ])

        credential_scope = f"{date_stamp}/{self.region}/{self.SERVICE}/aws4_request"
        string_to_sign = "\n".join([
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ])

        signing_key = self._get_signature_key(date_stamp)
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        authorization_header = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

        return {
            "Content-Encoding": content_encoding,
            "Content-Type": content_type,
            "Host": self.host,
            "X-Amz-Date": amz_date,
            "X-Amz-Target": target,
            "Authorization": authorization_header,
        }

    def _post_paapi5(self, operation: str, path: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        self._rate_limit_wait()
        target = f"com.amazon.paapi5.v1.ProductAdvertisingAPIv1.{operation}"
        payload_str = json.dumps(payload, separators=(",", ":"))
        headers = self._build_signed_headers(target, path, payload_str)
        url = f"https://{self.host}{path}"

        try:
            resp = requests.post(url, data=payload_str.encode("utf-8"), headers=headers, timeout=self.timeout)
            if resp.status_code == 200:
                return resp.json()
            logger.warning("PA-API %s returned HTTP %d: %s", operation, resp.status_code, resp.text[:250])
            return None
        except Exception as e:
            logger.warning("PA-API %s request failed: %s", operation, e)
            return None

    # ── Shared Item Parser (handles BOTH camelCase Creators API & PascalCase PA-API 5) ──

    @staticmethod
    def _g(d: Any, *keys: str, default: Any = None) -> Any:
        """Case-tolerant dict lookup for camelCase vs PascalCase Amazon responses."""
        if not isinstance(d, dict):
            return default
        for k in keys:
            if k in d and d[k] is not None:
                return d[k]
        return default

    @classmethod
    def _parse_item(cls, item: Dict[str, Any], partner_tag: str = "", source: str = "creators_api") -> Dict[str, Any]:
        """Normalize a Creators API v3.1 or PA-API 5.0 Item into AffiliateKage's verified_product schema."""
        g = cls._g
        asin = (g(item, "asin", "ASIN", default="") or "").strip()
        detail_url = (g(item, "detailPageURL", "DetailPageURL", default="") or "").strip()
        if asin and partner_tag:
            detail_url = f"https://www.amazon.com/dp/{asin}/?tag={partner_tag}"
        elif not detail_url and asin:
            detail_url = f"https://www.amazon.com/dp/{asin}/"

        item_info = g(item, "itemInfo", "ItemInfo", default={}) or {}
        amazon_title = (g(g(item_info, "title", "Title", default={}), "displayValue", "DisplayValue", default="") or "").strip()
        byline = g(item_info, "byLineInfo", "ByLineInfo", default={}) or {}
        brand = (
            g(g(byline, "brand", "Brand", default={}), "displayValue", "DisplayValue", default="")
            or g(g(byline, "manufacturer", "Manufacturer", default={}), "displayValue", "DisplayValue", default="")
            or ""
        ).strip()

        raw_feats = g(g(item_info, "features", "Features", default={}), "displayValues", "DisplayValues", default=[]) or []
        features = [f[:240] for f in raw_feats[:6] if isinstance(f, str) and f.strip()]

        specs: Dict[str, str] = {}
        prod_info = g(item_info, "productInfo", "ProductInfo", default={}) or {}
        color_val = g(g(prod_info, "color", "Color", default={}), "displayValue", "DisplayValue")
        if color_val:
            specs["Color"] = str(color_val)
        size_val = g(g(prod_info, "size", "Size", default={}), "displayValue", "DisplayValue")
        if size_val:
            specs["Size"] = str(size_val)

        dims = g(prod_info, "itemDimensions", "ItemDimensions", default={}) or {}
        dim_parts = []
        for axis_pair in (("length", "Length"), ("width", "Width"), ("height", "Height")):
            ax_obj = g(dims, *axis_pair)
            if isinstance(ax_obj, dict) and g(ax_obj, "displayValue", "DisplayValue") is not None:
                val = g(ax_obj, "displayValue", "DisplayValue")
                unit = g(ax_obj, "unit", "Unit", default="")
                dim_parts.append(f"{val} {unit}".strip())
        if dim_parts:
            specs["Dimensions"] = " x ".join(dim_parts)
        wt_obj = g(dims, "weight", "Weight")
        if isinstance(wt_obj, dict) and g(wt_obj, "displayValue", "DisplayValue") is not None:
            specs["Weight"] = f"{g(wt_obj, 'displayValue', 'DisplayValue')} {g(wt_obj, 'unit', 'Unit', default='')}".strip()

        mfg_info = g(item_info, "manufactureInfo", "ManufactureInfo", default={}) or {}
        model_val = g(g(mfg_info, "model", "Model", default={}), "displayValue", "DisplayValue")
        if model_val:
            specs["Model"] = str(model_val)
        warranty_val = g(g(mfg_info, "warranty", "Warranty", default={}), "displayValue", "DisplayValue")
        if warranty_val:
            specs["Warranty"] = str(warranty_val)

        tech_info = g(item_info, "technicalInfo", "TechnicalInfo", default={}) or {}
        for k, v in tech_info.items():
            if isinstance(v, dict) and g(v, "displayValue", "DisplayValue") is not None:
                label = re.sub(r"(?<!^)([A-Z])", r" \1", k).strip().title()
                specs[label] = str(g(v, "displayValue", "DisplayValue"))

        # Price & availability (supports both offersV2 and legacy Offers)
        price_usd = None
        availability = "In Stock"
        is_prime = False
        offers = g(item, "offersV2", "OffersV2", "offers", "Offers", default={}) or {}
        listings = g(offers, "listings", "Listings", default=[]) or []
        if listings:
            first_offer = listings[0]
            price_obj = g(first_offer, "price", "Price", default={}) or {}
            # offersV2 uses price.money.amount; legacy uses price.Amount
            money_obj = g(price_obj, "money", "Money") or price_obj
            amt = g(money_obj, "amount", "Amount")
            if amt is not None:
                try:
                    price_usd = float(amt)
                except (ValueError, TypeError):
                    price_usd = None
            avail_obj = g(first_offer, "availability", "Availability", default={}) or {}
            avail_msg = g(avail_obj, "message", "Message", "type", "Type")
            if avail_msg:
                availability = str(avail_msg)
            deliv_obj = g(first_offer, "deliveryInfo", "DeliveryInfo", default={}) or {}
            is_prime = bool(g(deliv_obj, "isPrimeEligible", "IsPrimeEligible", default=False))

        # Image
        imgs = g(item, "images", "Images", default={}) or {}
        prim = g(imgs, "primary", "Primary", default={}) or {}
        large = g(prim, "large", "Large", "medium", "Medium", default={}) or {}
        primary_image = (g(large, "url", "URL", default="") or "").strip()

        # SalesRank & Breadcrumbs
        browse_info = g(item, "browseNodeInfo", "BrowseNodeInfo", default={}) or {}
        sales_rank = None
        wsr = g(browse_info, "websiteSalesRank", "WebsiteSalesRank", default={}) or {}
        if g(wsr, "salesRank", "SalesRank"):
            sales_rank = int(g(wsr, "salesRank", "SalesRank"))
        breadcrumbs: List[str] = []
        for node in (g(browse_info, "browseNodes", "BrowseNodes", default=[]) or [])[:5]:
            dname = g(node, "displayName", "DisplayName")
            if dname:
                breadcrumbs.append(str(dname))
            if sales_rank is None and g(node, "salesRank", "SalesRank"):
                sales_rank = int(g(node, "salesRank", "SalesRank"))

        return {
            "asin": asin,
            "amazon_title": amazon_title,
            "brand": brand,
            "price_usd": price_usd,
            "rating": None,
            "review_count": None,
            "sales_rank": sales_rank,
            "is_prime": is_prime,
            "availability": availability,
            "primary_image": primary_image,
            "detail_url": detail_url,
            "features": features,
            "specifications": specs,
            "breadcrumbs": breadcrumbs,
            "source": source,
        }

    # ── Public API ───────────────────────────────────────────────────────────

    def search_items(
        self,
        keywords: str,
        max_price_usd: Optional[float] = None,
        item_count: int = 10,
        search_index: str = "All",
    ) -> List[Dict[str, Any]]:
        """Search Amazon catalog via Creators API v3.1 (preferred) or legacy PA-API 5.0."""
        if not self.is_configured or not keywords.strip():
            return []

        count = min(max(int(item_count), 1), 10)

        if self.is_creators_api:
            payload: Dict[str, Any] = {
                "keywords": keywords.strip(),
                "partnerTag": self.partner_tag,
                "partnerType": "Associates",
                "marketplace": self.marketplace,
                "searchIndex": search_index,
                "itemCount": count,
                "resources": self.CREATORS_RESOURCES,
            }
            if max_price_usd is not None and max_price_usd >= 5:
                payload["maxPrice"] = int(round(max_price_usd * 100))

            data = self._post_creators("searchItems", payload)
            if not data:
                return []
            sr = self._g(data, "searchResult", "SearchResult", default={}) or {}
            items = self._g(sr, "items", "Items", default=[]) or []
            return [
                self._parse_item(it, partner_tag=self.partner_tag, source="creators_api")
                for it in items
                if self._g(it, "asin", "ASIN")
            ]

        # Legacy PA-API 5.0
        payload = {
            "Keywords": keywords.strip(),
            "PartnerTag": self.partner_tag,
            "PartnerType": "Associates",
            "Marketplace": self.marketplace,
            "SearchIndex": search_index,
            "ItemCount": count,
            "Resources": self.PAAPI5_RESOURCES,
        }
        if max_price_usd is not None and max_price_usd >= 5:
            payload["MaxPrice"] = int(round(max_price_usd * 100))

        data = self._post_paapi5("SearchItems", "/paapi5/searchitems", payload)
        if not data:
            return []
        items = (data.get("SearchResult") or {}).get("Items") or []
        return [self._parse_item(it, partner_tag=self.partner_tag, source="paapi5") for it in items if it.get("ASIN")]

    def get_items(self, asins: List[str]) -> List[Dict[str, Any]]:
        """Fetch up to 10 ASINs via Creators API v3.1 or legacy PA-API 5.0."""
        clean_asins = [a.strip().upper() for a in asins if a and len(a.strip()) == 10][:10]
        if not self.is_configured or not clean_asins:
            return []

        if self.is_creators_api:
            payload = {
                "itemIds": clean_asins,
                "itemIdType": "ASIN",
                "partnerTag": self.partner_tag,
                "partnerType": "Associates",
                "marketplace": self.marketplace,
                "resources": self.CREATORS_RESOURCES,
            }
            data = self._post_creators("getItems", payload)
            if not data:
                return []
            ir = self._g(data, "itemsResult", "ItemsResult", default={}) or {}
            items = self._g(ir, "items", "Items", default=[]) or []
            return [
                self._parse_item(it, partner_tag=self.partner_tag, source="creators_api")
                for it in items
                if self._g(it, "asin", "ASIN")
            ]

        payload = {
            "ItemIds": clean_asins,
            "ItemIdType": "ASIN",
            "PartnerTag": self.partner_tag,
            "PartnerType": "Associates",
            "Marketplace": self.marketplace,
            "Resources": self.PAAPI5_RESOURCES,
        }
        data = self._post_paapi5("GetItems", "/paapi5/getitems", payload)
        if not data:
            return []
        items = (data.get("ItemsResult") or {}).get("Items") or []
        return [self._parse_item(it, partner_tag=self.partner_tag, source="paapi5") for it in items if it.get("ASIN")]
