import logging
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus
import requests

logger = logging.getLogger(__name__)

SCRAPER_API_URL = os.getenv("CUSTOM_SCRAPER_API_URL", "http://127.0.0.1:4000")

NON_PHYSICAL_CATEGORIES = {
    "software", "apps", "saas", "vpn", "hosting", "ai tools", "cloud storage",
    "productivity apps", "finance", "career", "personal finance", "travel guides",
    "digital tools", "antivirus", "streaming services",
}

NON_PHYSICAL_TITLE_KEYWORDS = (
    "software", "app ", " apps ", "vpn", "antivirus", "web hosting", "hosting plan",
    "saas", "ai writing", "transcription app", "note-taking app", "cloud backup",
    "subscription audit", "resume.io", "resumeio", "trello", "notion",
)

QUERY_NOISE_PATTERNS = [
    r"\b20\d{2}\b",
    r"\b(?:best|top|ultimate|complete|honest|comprehensive|budget-friendly|affordable)\b",
    r"\b(?:buying guide|buyers guide|buyer's guide|guide|review|reviews|compared|comparison|showdown|picks|options|edition|deep dive)\b",
    r"\b(?:is|are|worth it|worth buying|for the money|really work|does the|should you buy|versus|vs\.?)\b",
    r"\b(?:under|below|less than)\s*\$?\s*\d+(?:\.\d+)?\s*(?:usd|dollars)?\b",
    r"\b(?:for|in|on|with|without|to|of|the|a|an)\s*$",
]

NON_CURRENCY_UNITS = {
    "db", "dba", "lb", "lbs", "kg", "g", "oz", "mm", "cm", "in", "inch", "inches",
    "ft", "feet", "min", "mins", "minute", "minutes", "hr", "hrs", "hour", "hours",
    "sec", "secs", "ms", "hz", "khz", "w", "watt", "watts", "wh", "mah", "v", "gb", "tb",
}

QUERY_STOPWORDS = {
    "the", "and", "for", "with", "without", "from", "that", "this", "your",
    "home", "work", "office", "small", "large", "quiet", "compact", "travel",
    "daily", "setup", "setups", "productivity", "gamers", "gaming", "students",
    "professionals", "beginners", "budget", "cheap", "lightweight", "heavy",
}


class ProductResearcher:
    """Discovers and grounds real Amazon products BEFORE outlining and article generation.

    Calls the local customamazonscraper microservice:
      1. GET /api/search?q=...&limit=10  (organic, non-sponsored results)
      2. Filters by price ceiling (e.g. 'Under $50') and quality signals
      3. GET /api/product/:asin          (full bullets, tech specs, price, rating, CDN image, direct URL)
    """

    def __init__(self, scraper_url: Optional[str] = None, timeout: int = 20, paapi_client=None):
        self.scraper_url = (scraper_url or SCRAPER_API_URL).rstrip("/")
        self.timeout = timeout
        if paapi_client is not None:
            self.paapi = paapi_client
        else:
            from services.amazon_paapi import AmazonPAAPIClient
            self.paapi = AmazonPAAPIClient(timeout=timeout)

    @staticmethod
    def extract_price_ceiling(text: str) -> Optional[float]:
        """Extract an explicit budget ceiling like 'Under $50' or 'under 100 usd' (ignoring units like '30 dB' or '20 minutes')."""
        if not text:
            return None
        for match in re.finditer(
            r"(?:under|below|less\s+than)\s*(\$)?\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]+)?\b",
            text,
            flags=re.IGNORECASE,
        ):
            has_dollar = bool(match.group(1))
            num_str = match.group(2)
            trailing_word = (match.group(3) or "").lower()
            if not has_dollar and trailing_word in NON_CURRENCY_UNITS:
                continue
            try:
                val = float(num_str)
                if val >= 5:
                    return val
            except ValueError:
                continue
        return None

    @staticmethod
    def _looks_like_alphabet_soup_brand(title: str, brand: str = "") -> bool:
        """Detect obvious Amazon drop-ship gibberish brands (e.g. YFXCVSL, SNSLXH, UKCSIS, rumlawn)."""
        candidate = (brand or (title.split()[0] if title else "")).strip(" -|,:®™")
        if not candidate or len(candidate) < 5:
            return False
        letters = re.sub(r"[^a-zA-Z]", "", candidate)
        if len(letters) < 5:
            return False
        vowels = sum(1 for c in letters.lower() if c in "aeiouy")
        # 5+ letters with 0-1 vowels and all-caps (e.g. SNSLXH, YFXCVSL, UKCSIS, QZLPX)
        if candidate.isupper() and len(letters) >= 6 and vowels <= 1:
            return True
        # 4+ consecutive consonants inside a single brand token (e.g. SNSLXH, YFXCVSL)
        if re.search(r"[bcdfghjklmnpqrstvwxz]{4,}", letters.lower()):
            return True
        return False

    @staticmethod
    def _is_power_or_charger_topic(text: str) -> bool:
        t = (text or "").lower()
        return any(k in t for k in ("charger", "power bank", "powerbank", "gan ", "ups", "power supply", "psu", "surge protector"))

    @staticmethod
    def is_physical_topic(topic: Dict[str, Any]) -> bool:
        """Return False for purely digital/software topics that shouldn't be grounded on Amazon."""
        category = (topic.get("category") or "").strip().lower()
        title = f" {(topic.get('title') or '').lower()} "
        if category in NON_PHYSICAL_CATEGORIES:
            return False
        if any(kw in title for kw in NON_PHYSICAL_TITLE_KEYWORDS):
            return False
        return True

    @staticmethod
    def build_search_query(topic: Dict[str, Any]) -> str:
        """Build a focused Amazon product search query from topic metadata."""
        raw = (topic.get("primary_keyword") or topic.get("title") or "").strip()
        q = raw
        for pat in QUERY_NOISE_PATTERNS:
            q = re.sub(pat, " ", q, flags=re.IGNORECASE)
        q = re.sub(r"[:|—–\-/]+", " ", q)
        q = re.sub(r"\s+", " ", q).strip()
        if len(q) < 4:
            q = (topic.get("title") or raw).strip()
        # Keep query concise so Amazon returns relevant organic matches
        words = q.split()
        return " ".join(words[:7])

    @staticmethod
    def make_display_name(amazon_title: str, brand: str = "") -> str:
        """Derive a clean, concise (<= 6 words) editorial product name from a long Amazon SEO title."""
        if not amazon_title:
            return ""
        # Strip marketing taglines like "Brand - Inventor of ... - Model"
        cleaned = re.sub(r"\s*-\s*Inventor\s+of\s+[^-]+\s*-\s*", " ", amazon_title, flags=re.IGNORECASE)
        # Cut at common SEO-stuffing delimiters
        short = re.split(r"\s*[,|(\[–—]\s*|\s+-\s+|\s+with\s+|\s+for\s+", cleaned, maxsplit=1)[0].strip()
        words = short.split()
        if len(words) > 6:
            short = " ".join(words[:6])
        if len(short) < 4:
            short = " ".join(cleaned.split()[:5])
        if brand:
            clean_brand = re.sub(r"^(?:Visit the\s+|Brand:\s*)", "", brand, flags=re.IGNORECASE)
            clean_brand = re.sub(r"\s+Store$", "", clean_brand, flags=re.IGNORECASE).strip()
            if clean_brand and clean_brand.lower() not in short.lower() and len(clean_brand) <= 25:
                short = f"{clean_brand} {short}"
        # Final hard cap at 7 words so long SEO titles never leak into headings
        final_words = short.strip(" -|,:").split()
        return " ".join(final_words[:7])

    def _ensure_scraper_running(self) -> bool:
        if "127.0.0.1:4000" in self.scraper_url or "localhost:4000" in self.scraper_url:
            try:
                from services.scraper_service import scraper_service
                if not scraper_service.is_running():
                    return scraper_service.start()
                return True
            except Exception as e:
                logger.debug("Scraper auto-start check failed: %s", e)
        try:
            r = requests.get(f"{self.scraper_url}/health", timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    def _search_amazon(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        try:
            resp = requests.get(
                f"{self.scraper_url}/api/search?q={quote_plus(query)}&limit={limit}",
                timeout=self.timeout,
            )
            if resp.status_code == 200:
                payload = resp.json()
                return payload.get("data", []) or []
        except Exception as e:
            logger.warning("ProductResearcher search failed for '%s': %s", query, e)
        return []

    def _fetch_product_details(self, asin: str) -> Optional[Dict[str, Any]]:
        try:
            resp = requests.get(
                f"{self.scraper_url}/api/product/{asin}",
                timeout=max(self.timeout, 30),
            )
            if resp.status_code == 200:
                payload = resp.json()
                if payload.get("success") and payload.get("data"):
                    return payload["data"]
        except Exception as e:
            logger.warning("ProductResearcher detail fetch failed for ASIN %s: %s", asin, e)
        return None

    def _discover_via_paapi(
        self,
        query: str,
        article_type: str,
        max_products: int,
        price_ceiling: Optional[float],
    ) -> List[Dict[str, Any]]:
        """Primary path: discover & verify products via official Amazon PA-API 5.0 (fast, TOS-compliant)."""
        raw_items = self.paapi.search_items(
            keywords=query,
            max_price_usd=price_ceiling,
            item_count=10,
        )
        if not raw_items:
            return []

        query_tokens = [
            t for t in re.split(r"[^a-z0-9]+", query.lower())
            if len(t) >= 3 and t not in QUERY_STOPWORDS
        ]

        scored: List[Dict[str, Any]] = []
        seen_asins: set[str] = set()
        seen_brand_prefix: set[str] = set()

        for rank_idx, item in enumerate(raw_items):
            asin = item.get("asin", "").strip()
            title = item.get("amazon_title", "").strip()
            if not asin or not title or asin in seen_asins:
                continue

            price_usd = item.get("price_usd")
            if price_ceiling is not None and price_usd is not None and price_usd > price_ceiling:
                continue

            title_lower = title.lower()
            token_hits = 0
            for tok in query_tokens:
                stem = tok[:-1] if tok.endswith("s") and len(tok) > 4 else tok
                if tok in title_lower or stem in title_lower:
                    token_hits += 1
            if query_tokens and token_hits == 0:
                continue

            brand_key = " ".join(title_lower.split()[:3])
            if article_type != "review" and brand_key in seen_brand_prefix:
                continue

            seen_asins.add(asin)
            seen_brand_prefix.add(brand_key)

            # Rank using search relevance + query overlap + official Amazon SalesRank (lower rank = top seller)
            rank_bonus = max(0, 12 - rank_idx) * 2.5
            overlap_bonus = (token_hits / max(len(query_tokens), 1)) * 22.0
            sr = item.get("sales_rank")
            if sr is not None and sr > 0:
                if sr <= 500:
                    bestseller_bonus = 24.0
                elif sr <= 3000:
                    bestseller_bonus = 16.0
                elif sr <= 15000:
                    bestseller_bonus = 8.0
                else:
                    bestseller_bonus = 0.0
            else:
                bestseller_bonus = -5.0

            score = rank_bonus + overlap_bonus + bestseller_bonus + (2.0 if price_usd is not None else 0.0)
            if article_type == "review" and rank_idx == 0:
                score += 40.0

            item["name"] = self.make_display_name(title, brand=item.get("brand", ""))
            scored.append({"item": item, "score": score})

        scored.sort(key=lambda x: x["score"], reverse=True)
        verified = [s["item"] for s in scored[:max_products]]
        print(f"[ProductResearcher] Grounded {len(verified)} official Amazon PA-API 5.0 products for '{query}'")
        return verified

    def discover_products(
        self,
        topic: Dict[str, Any],
        article_type: str = "buying_guide",
        max_products: int = 4,
    ) -> List[Dict[str, Any]]:
        """Discover and verify real Amazon products with full specs before article writing.

        Priority:
          1. Official Amazon PA-API 5.0 (when AMAZON_PAAPI_ACCESS_KEY & SECRET_KEY are configured)
          2. Fallback to local customamazonscraper microservice
        """
        if not self.is_physical_topic(topic):
            print("[ProductResearcher] Digital/non-physical topic detected; skipping Amazon grounding.")
            return []

        title_text = f"{topic.get('title', '')} {topic.get('primary_keyword', '')}"
        price_ceiling = self.extract_price_ceiling(title_text)
        query = self.build_search_query(topic)

        if article_type == "review":
            max_products = min(max_products, 2)  # Main product + 1 real alternative

        # Strategy 1 (Primary): Official Amazon PA-API 5.0
        if getattr(self, "paapi", None) and self.paapi.is_configured:
            paapi_results = self._discover_via_paapi(query, article_type, max_products, price_ceiling)
            if paapi_results:
                return paapi_results
            print("[ProductResearcher] PA-API returned no matches; falling back to local scraper if available.")

        # Strategy 2 (Fallback): Local Stealth Amazon Scraper microservice
        if not self._ensure_scraper_running():
            print("[ProductResearcher] Scraper microservice unavailable; skipping pre-write product grounding.")
            return []

        candidates = self._search_amazon(query, limit=15)
        if price_ceiling and sum(
            1 for c in candidates
            if (c.get("price") or {}).get("amount") and c["price"]["amount"] <= price_ceiling
        ) < max_products:
            # Retry with explicit price modifier in query to ensure 3-4 under-budget options
            budget_query = f"{query} under ${int(price_ceiling)}"
            budget_candidates = self._search_amazon(budget_query, limit=15)
            if budget_candidates:
                candidates = budget_candidates + candidates

        if not candidates:
            return []

        # Build meaningful query tokens to guard against off-category accessories sneaking in
        query_tokens = [
            t for t in re.split(r"[^a-z0-9]+", query.lower())
            if len(t) >= 3 and t not in QUERY_STOPWORDS
        ]

        # Filter & rank candidates (preserving Amazon search relevance + query overlap)
        filtered: List[Dict[str, Any]] = []
        seen_asins: set[str] = set()
        seen_brand_prefix: set[str] = set()

        for rank_idx, item in enumerate(candidates):
            asin = item.get("asin", "").strip()
            title = item.get("title", "").strip()
            if not asin or not title or asin in seen_asins:
                continue

            price_amount = (item.get("price") or {}).get("amount")
            if price_ceiling is not None:
                # Strict price discipline: skip products with known price above ceiling
                if price_amount is not None and price_amount > price_ceiling:
                    continue

            # Require at least one core query keyword (or singular stem) to appear in the listing title
            title_lower = title.lower()
            token_hits = 0
            for tok in query_tokens:
                stem = tok[:-1] if tok.endswith("s") and len(tok) > 4 else tok
                if tok in title_lower or stem in title_lower:
                    token_hits += 1
            if query_tokens and token_hits == 0:
                continue

            rating = item.get("rating") or 0.0
            reviews = item.get("reviewCount") or 0

            # Avoid picking multiple color/size clones of the same listing
            brand_key = " ".join(title_lower.split()[:3])
            if article_type != "review" and brand_key in seen_brand_prefix:
                continue

            seen_asins.add(asin)
            seen_brand_prefix.add(brand_key)

            # Weight search rank + query match + proven review volume heavily so
            # established, well-reviewed brands beat obscure brand-new alphabet-soup listings
            rank_bonus = max(0, 15 - rank_idx) * 2.5
            overlap_bonus = (token_hits / max(len(query_tokens), 1)) * 22.0
            if reviews >= 2000:
                trust_bonus = 24.0
            elif reviews >= 500:
                trust_bonus = 16.0
            elif reviews >= 100:
                trust_bonus = 8.0
            elif reviews >= 20:
                trust_bonus = 0.0
            else:
                # Penalize brand-new / zero-review listings so unproven drop-ship brands don't dominate
                trust_bonus = -15.0
            quality_bonus = (rating * 4.0) + trust_bonus + (2.0 if price_amount else 0.0)
            if self._looks_like_alphabet_soup_brand(title):
                quality_bonus -= 22.0
            score = rank_bonus + overlap_bonus + quality_bonus
            # For single-product reviews, strongly anchor the #1 matching listing
            if article_type == "review" and rank_idx == 0:
                score += 40.0

            filtered.append({"search_item": item, "score": score})

        filtered.sort(key=lambda x: x["score"], reverse=True)

        verified: List[Dict[str, Any]] = []
        max_detail_fetches = max_products * 3
        for entry in filtered[:max_detail_fetches]:
            if len(verified) >= max_products:
                break
            item = entry["search_item"]
            asin = item["asin"]
            details = self._fetch_product_details(asin)
            if not details or not details.get("title"):
                # Fall back to search card metadata if detail page failed
                display_name = self.make_display_name(item.get("title", ""))
                verified.append({
                    "asin": asin,
                    "name": display_name,
                    "amazon_title": item.get("title", ""),
                    "brand": "",
                    "price_usd": (item.get("price") or {}).get("amount"),
                    "rating": item.get("rating"),
                    "review_count": item.get("reviewCount"),
                    "availability": "In Stock",
                    "primary_image": item.get("primaryImage", ""),
                    "detail_url": item.get("detailPageUrl", ""),
                    "features": [],
                    "specifications": {},
                    "breadcrumbs": [],
                })
                continue

            detail_price = ((details.get("pricing") or {}).get("currentPrice") or {}).get("amount")
            final_price = detail_price if detail_price is not None else (item.get("price") or {}).get("amount")

            # Re-check price ceiling using the authoritative product-page price
            if price_ceiling is not None and final_price is not None and final_price > price_ceiling:
                continue

            brand = details.get("brand", "")
            amazon_title = details.get("title", "") or item.get("title", "")
            display_name = self.make_display_name(amazon_title, brand=brand)

            # Trim specs/features to high-signal entries so prompts stay focused
            features = [f[:240] for f in (details.get("features") or [])[:6]]
            raw_specs = details.get("specifications") or {}
            specs = dict(list(raw_specs.items())[:16])

            verified.append({
                "asin": asin,
                "name": display_name,
                "amazon_title": amazon_title,
                "brand": brand,
                "price_usd": final_price,
                "rating": details.get("rating") or item.get("rating"),
                "review_count": details.get("reviewCount") or item.get("reviewCount"),
                "availability": details.get("availability", ""),
                "primary_image": details.get("primaryImage") or item.get("primaryImage", ""),
                "detail_url": details.get("detailPageUrl") or item.get("detailPageUrl", ""),
                "features": features,
                "specifications": specs,
                "breadcrumbs": (details.get("breadcrumbs") or [])[:5],
            })

        print(f"[ProductResearcher] Grounded {len(verified)} verified Amazon products for '{query}'")
        return verified

    @classmethod
    def format_for_prompt(
        cls,
        verified_products: List[Dict[str, Any]],
        price_ceiling: Optional[float] = None,
    ) -> str:
        """Render verified products as a clean editorial brief for LLM prompts (no meta-echo triggers)."""
        if not verified_products:
            return ""

        combined_names = " ".join((p.get("name") or "") + " " + " ".join(p.get("breadcrumbs") or []) for p in verified_products)
        is_power_cat = cls._is_power_or_charger_topic(combined_names)

        lines = [
            "GROUNDED PRODUCTS TO REVIEW:",
            "EDITORIAL RULES:",
            "- Only recommend and review products from the list below, using each product's exact short Name.",
            "- Give EACH product its own dedicated ### heading (never combine two products under one ### heading).",
            "- Only cite specs explicitly listed below or in the research notes. If a spec is missing, omit it rather than guessing.",
            "- Use natural price ranges (e.g., under $40, around $100) and broad owner feedback instead of exact cents or exact review counts.",
            "- Write naturally for human shoppers — never mention internal prompts, data sources, or evaluation rules in your prose or excerpt.",
            "- Only mention safety certifications that actually apply to this product type and appear in the specs below.",
        ]
        if is_power_cat:
            lines.append("- For multi-port chargers/power banks, distinguish total combined wattage from single-port max output.")
        if price_ceiling is not None:
            lines.append(
                f"- Budget target: under ${price_ceiling:g}. All listed products fit this budget."
            )
        lines.append("")

        for idx, p in enumerate(verified_products, 1):
            if p.get("price_usd") is not None:
                rounded = int(round(p["price_usd"] / 5.0) * 5) or int(round(p["price_usd"]))
                price_str = f"around ${rounded}"
            else:
                price_str = "varies on Amazon"
            if p.get("rating"):
                rc = p.get("review_count") or 0
                vol = "thousands of" if rc >= 2000 else ("hundreds of" if rc >= 200 else "verified")
                rating_str = f"~{p['rating']}/5 ({vol} buyer reviews)"
            else:
                rating_str = "Not listed"
            lines.append(f"### Product {idx}: {p['name']}")
            if p.get("brand"):
                lines.append(f"- Brand: {p['brand']}")
            lines.append(f"- ASIN: {p['asin']}")
            lines.append(f"- Price Tier: {price_str}")
            lines.append(f"- Buyer Consensus: {rating_str}")
            if p.get("breadcrumbs"):
                lines.append(f"- Category Path: {' > '.join(p['breadcrumbs'])}")
            if p.get("specifications"):
                lines.append("- Verified Technical Specifications:")
                for k, v in p["specifications"].items():
                    lines.append(f"  * {k}: {v}")
            if p.get("features"):
                lines.append("- Verified Manufacturer Feature Bullets:")
                for feat in p["features"]:
                    lines.append(f"  * {feat}")
            lines.append("")

        return "\n".join(lines).strip()
