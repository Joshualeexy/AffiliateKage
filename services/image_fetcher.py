import logging
import os
import random
import re
import time
from typing import Dict, List, Any, Optional
from urllib.parse import quote_plus
import requests

logger = logging.getLogger(__name__)

SCRAPER_API_URL = os.getenv("CUSTOM_SCRAPER_API_URL", "http://127.0.0.1:4000")


class ImageFetcher:
    """Fetches high-quality, authentic product photos.
    
    Priority:
      1. Local Stealth Amazon Scraper API (http://127.0.0.1:4000)
         - Direct Amazon CDN images
         - Official product matches
      2. Fallback to DDGS image search if API is unreachable.
    """

    BAD_URL_KEYWORDS = [
        "youtube", "tiktok", "facebook", "instagram", "pinterest", "twitter", "x.com",
        "logo", "icon", "favicon", "avatar", "badge", "banner", "spinner",
        "placeholder", "pixel", "transparent", ".svg", "data:image",
    ]

    @staticmethod
    def _title_matches_entity(entity_name: str, amazon_title: str) -> bool:
        """Verify that a scraped Amazon listing title plausibly matches the requested product name."""
        if not entity_name or not amazon_title:
            return False
        stopwords = {"the", "and", "for", "with", "new", "edition"}
        e_tokens = [
            t for t in re.split(r"[^a-z0-9]+", entity_name.lower())
            if len(t) >= 2 and t not in stopwords
        ]
        if not e_tokens:
            return True
        t_lower = amazon_title.lower()
        # Any model-number token containing digits (e.g. '540', 'z1fc', 'k617') must match verbatim
        model_tokens = [tok for tok in e_tokens if any(c.isdigit() for c in tok)]
        if model_tokens and not all(tok in t_lower for tok in model_tokens):
            return False
        hits = sum(1 for tok in e_tokens if tok in t_lower)
        first_matches = e_tokens[0] in t_lower
        if len(e_tokens) >= 2:
            return first_matches and hits >= 2 and (hits / len(e_tokens)) >= 0.65
        return first_matches

    @classmethod
    def fetch_product_data(
        cls, 
        entities: List[Dict[str, Any]], 
        max_items: int = 10,
        category: str = "",
        topic_context: str = "",
        verified_products: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Dict[str, str]]:
        """Fetch clean product photo URLs and direct Amazon detail URLs for physical product entities.

        Reuses already-verified product metadata from ProductResearcher first so links/images
        match the exact grounded ASINs, then falls back to title-verified Amazon search.

        Returns:
            Dict mapping product_name -> {"image": image_url, "url": detail_page_url}
        """
        product_data: Dict[str, Dict[str, str]] = {}
        used_urls: set[str] = set()

        # Pre-seed from grounded verified_products (exact ASINs, images, direct URLs)
        verified_by_lower: Dict[str, Dict[str, Any]] = {}
        for vp in (verified_products or []):
            vname = (vp.get("name") or "").strip()
            if not vname:
                continue
            verified_by_lower[vname.lower()] = vp
            vimg = vp.get("primary_image", "")
            vurl = vp.get("detail_url", "")
            if vimg or vurl:
                product_data[vname] = {"image": vimg, "url": vurl}
                if vimg:
                    used_urls.add(vimg)

        if not entities:
            return product_data

        product_entities = [
            e for e in entities
            if isinstance(e, dict)
            and e.get("is_physical") is not False
            and e.get("type", "").lower() in {"product", "physical_product"}
            and len(e.get("name", "").strip()) >= 3
        ]

        if not product_entities:
            return product_data

        target_entities = product_entities[:max_items]

        # Clean category context for keyword augmentation (avoid searching bare non-unique names)
        context_keywords = ""
        if category:
            clean_cat = category.replace("Reviews", "").replace("Review", "").replace("Guides", "").strip()
            if len(clean_cat) >= 3:
                context_keywords = clean_cat
        elif topic_context:
            context_keywords = " ".join([w for w in topic_context.split() if len(w) > 3][:3])

        # Check if official Amazon PA-API 5.0 is configured
        paapi = None
        try:
            from services.amazon_paapi import AmazonPAAPIClient
            _pa = AmazonPAAPIClient()
            if _pa.is_configured:
                paapi = _pa
        except Exception:
            paapi = None

        # Only auto-start local scraper microservice if PA-API is NOT configured
        if paapi is None and ("127.0.0.1:4000" in SCRAPER_API_URL or "localhost:4000" in SCRAPER_API_URL):
            try:
                from services.scraper_service import scraper_service
                if not scraper_service.is_running():
                    scraper_service.start()
            except Exception as e:
                logger.debug("Failed to auto-start scraper service: %s", e)

        for entity in target_entities:
            name = entity["name"].strip()

            # Fast path: reuse verified_products if this entity matches a grounded product
            matched_vp = verified_by_lower.get(name.lower())
            if not matched_vp:
                for vp in (verified_products or []):
                    if cls._title_matches_entity(name, vp.get("amazon_title", "") or vp.get("name", "")):
                        matched_vp = vp
                        break
            if matched_vp:
                product_data[name] = {
                    "image": matched_vp.get("primary_image", ""),
                    "url": matched_vp.get("detail_url", ""),
                }
                continue

            img_url = None
            direct_url = None

            # Build grounded query so searches never drift to unrelated categories (e.g. dish soap for cable trays)
            search_query = name
            if context_keywords and context_keywords.lower() not in name.lower():
                search_query = f"{name} {context_keywords}".strip()

            # Strategy 0 (Primary): Official Amazon PA-API 5.0
            if paapi is not None:
                try:
                    pa_items = paapi.search_items(keywords=search_query, item_count=5)
                    for item in pa_items:
                        if not cls._title_matches_entity(name, item.get("amazon_title", "")):
                            continue
                        candidate = item.get("primary_image")
                        if candidate and cls._is_valid_image_url(candidate, used_urls):
                            img_url = candidate
                            print(f"Image Fetcher [Official PA-API 5.0]: Verified match for '{name}' -> {item.get('amazon_title', '')[:60]}...")
                        if item.get("detail_url"):
                            direct_url = item["detail_url"]
                        if img_url or direct_url:
                            break
                except Exception as e:
                    logger.debug("PA-API search failed for '%s': %s", name, e)

            # Strategy 1 (Fallback): Call Local Stealth Amazon Scraper API (limit=5, require title match)
            if not img_url and not direct_url:
                try:
                    api_resp = requests.get(
                        f"{SCRAPER_API_URL}/api/search?q={quote_plus(search_query)}&limit=5",
                        timeout=12
                    )
                    if api_resp.status_code == 200:
                        data = api_resp.json()
                        products = data.get("data", [])
                        for item in products:
                            if not cls._title_matches_entity(name, item.get("title", "")):
                                continue
                            candidate = item.get("primaryImage")
                            if candidate and cls._is_valid_image_url(candidate, used_urls):
                                img_url = candidate
                                print(f"Image Fetcher [Custom Scraper API]: Verified match for '{name}' -> {item.get('title', '')[:60]}...")
                            if item.get("detailPageUrl"):
                                direct_url = item["detailPageUrl"]
                            if img_url or direct_url:
                                break
                except Exception as e:
                    logger.debug("Local custom scraper API unavailable for '%s': %s", name, e)

            # Strategy 2: Fallback to DDGS for image if API returned no image
            if not img_url:
                try:
                    try:
                        from ddgs import DDGS
                    except ImportError:
                        from duckduckgo_search import DDGS

                    search_fallback_query = f"{search_query} official product photo"
                    with DDGS() as ddgs:
                        results = list(ddgs.images(
                            search_fallback_query,
                            max_results=5,
                            type_image="photo",
                        ))
                    for item in results:
                        candidate = item.get("image")
                        if candidate and cls._is_valid_image_url(candidate, used_urls):
                            img_url = candidate
                            print(f"Image Fetcher [DDGS Fallback]: Found image for '{name}' -> {img_url[:70]}...")
                            break
                except Exception as e:
                    logger.debug("DDGS image search failed for '%s': %s", name, e)

            if img_url:
                used_urls.add(img_url)

            product_data[name] = {
                "image": img_url or "",
                "url": direct_url or ""
            }

        return product_data

    @classmethod
    def fetch_product_images(cls, entities: List[Dict[str, Any]], max_items: int = 10) -> Dict[str, str]:
        """Fetch clean, unique product photo URLs for physical product entities.

        Returns:
            Dict mapping product_name -> image_url
        """
        data = cls.fetch_product_data(entities, max_items=max_items)
        return {name: info["image"] for name, info in data.items() if info.get("image")}

    @classmethod
    def _is_valid_image_url(cls, url: str, used_urls: set[str]) -> bool:
        """Validate that an image URL is clean, unique, and not a logo or tracking badge."""
        if not url or not isinstance(url, str):
            return False
        url_lower = url.lower()
        if not (url_lower.startswith("http://") or url_lower.startswith("https://")):
            return False
        if url in used_urls:
            return False
        if any(bad in url_lower for bad in cls.BAD_URL_KEYWORDS):
            return False
        return True
