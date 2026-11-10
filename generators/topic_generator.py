import json
import os
import random
import re
import time
from datetime import datetime
from typing import Any, Dict, List

from services.ollama_client import OllamaClient, extract_json
from research.duckduckgo import DuckDuckGoProvider


class TopicGenerator:
    # Python owns diversity. Category -> list of concrete product families.
    # The LLM never sees this whole structure — only the one category/product
    # we already picked for it.
    CATEGORIES: Dict[str, List[str]] = {
        # ── Pillar 1: Modern Tech & Audio ───────────────────────────────────
        "Laptops": ["Ultrabooks", "Gaming Laptops", "2-in-1 Convertibles", "Budget Laptops"],
        "Monitors": ["Ultrawide Monitors", "4K Monitors", "Portable Monitors", "Curved Gaming Monitors"],
        "Mechanical Keyboards": ["Hot-Swappable Keyboards", "Compact 60% Keyboards", "Wireless Mechanical Keyboards"],
        "Gaming Mice": ["Wireless Gaming Mice", "Lightweight Gaming Mice", "Ergonomic Vertical Mice"],
        "Webcams": ["4K Webcams", "Streaming Webcams", "Budget Webcams with Microphone"],
        "Microphones": ["USB Streaming Mics", "Podcast Mics", "Wireless Lavalier Mics"],
        "Headphones": ["Noise Cancelling Headphones", "Wireless Over-Ear Headphones", "Gaming Headsets"],
        "Earbuds": ["True Wireless Earbuds", "Active Noise Cancelling Earbuds", "Budget Wireless Earbuds"],
        "Bluetooth Speakers": ["Portable Bluetooth Speakers", "Waterproof Bluetooth Speakers", "Desktop Computer Speakers"],
        "Power & Charging": ["GaN Fast Chargers", "High-Capacity Power Banks", "Wireless 3-in-1 Charging Stations"],

        # ── Pillar 2: Workspace & Desk Setup ────────────────────────────────
        "Office Furniture": ["Ergonomic Office Chairs", "Electric Standing Desks", "Dual Monitor Arms", "Ergonomic Footrests"],
        "Desk Accessories": ["Desk Mats & Pads", "Under-Desk Cable Management", "Laptop Stands", "Desk Drawer Organizers"],
        "Desk Lighting": ["Monitor Light Bars", "LED Desk Lamps", "ScreenBar Work Lights"],

        # ── Pillar 3: Smart Home & Modern Living ────────────────────────────
        "Smart Home": ["Smart Plugs", "Smart Thermostats", "Smart Lighting Kits", "Smart Locks"],
        "Home Security": ["Wireless Security Cameras", "Video Doorbells", "Indoor Security Cameras"],
        "Home Cleaning": ["Robot Vacuums", "Cordless Stick Vacuums", "Steam Mops"],
        "Kitchen Appliances": ["Air Fryers", "High-Speed Blenders", "Electric Kettles", "Compact Food Processors"],
        "Coffee": ["Espresso Machines", "Conical Burr Coffee Grinders", "Drip Coffee Makers", "Cold Brew Makers"],
        "Home Organization": ["Decluttering Tools", "Modular Storage Bins", "Vacuum Storage Bags", "Closet Organizers"],
    }

    FORMATS = [
        "Review",
        "Comparison",
        "Buying Guide",
        "Best Product List",
        "Best Product Under Budget",
        "Alternatives",
        "Pros and Cons",
        "Is It Worth It",
    ]

    VALID_TYPES = {f.lower() for f in FORMATS}

    # Number of least-recently-used categories to sample from for each post.
    # Scaled to 8 for cohesive rotation across focused categories.
    LRU_CATEGORY_POOL_SIZE = 8

    def __init__(
        self,
        model_name: str | None = None,
        max_retries: int = 10,
        history_file: str = "generated_topics.json",
        history_limit: int = 1000,
        trending_file: str = "trending_keywords.json",
        cooldown_file: str = "category_cooldowns.json",
    ):
        self.model_name = model_name or os.getenv("OLLAMA_MODEL", "qwen3:8b")
        self.max_retries = max_retries
        self.history_file = history_file
        self.history_limit = history_limit
        self.trending_file = trending_file
        self.cooldown_file = cooldown_file
        self.client = OllamaClient(self.model_name)

    # -- history / dedup -------------------------------------------------

    def _load_history(self) -> List[Dict[str, str]]:
        """Each entry: {"title": ..., "category": ...}. Tolerates the older
        plain-string format from before category tracking was added."""
        if not os.path.exists(self.history_file):
            return []
        try:
            with open(self.history_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            return []

        if not isinstance(data, list):
            return []

        normalized = []
        for entry in data:
            if isinstance(entry, dict) and "title" in entry:
                normalized.append({
                    "title": entry["title"],
                    "category": entry.get("category", ""),
                    "product": entry.get("product", ""),
                })
            elif isinstance(entry, str):
                normalized.append({"title": entry, "category": "", "product": ""})
        return normalized

    def _save_history(self, history: List[Dict[str, str]]) -> None:
        trimmed = history[-self.history_limit:]
        with open(self.history_file, "w", encoding="utf-8") as f:
            json.dump(trimmed, f, indent=2)

    def _load_cooldowns(self) -> Dict[str, float]:
        """Loads items on cooldown and purges expired entries."""
        if not os.path.exists(self.cooldown_file):
            return {}
        try:
            with open(self.cooldown_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            now = time.time()
            return {k: v for k, v in data.items() if isinstance(v, (int, float)) and v > now}
        except Exception:
            return {}

    def _record_cooldown(self, item: str, duration: int = 1800) -> None:
        """Sets a temporary cooldown on saturated or colliding items."""
        cooldowns = self._load_cooldowns()
        cooldowns[item] = time.time() + duration
        try:
            with open(self.cooldown_file, "w", encoding="utf-8") as f:
                json.dump(cooldowns, f, indent=2)
        except Exception as e:
            print(f"Failed to record cooldown: {e}")

    def _load_trending_keywords(self) -> Dict[str, List[str]]:
        if not os.path.exists(self.trending_file):
            return {}
        try:
            with open(self.trending_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"Failed to load trending keywords: {e}")
            return {}

    def _get_google_search_suggestions(self, product: str) -> List[str]:
        import requests
        from urllib.parse import quote_plus
        
        prefixes = [f"best {product}", f"{product} vs", f"{product} review"]
        suggestions = []
        
        for prefix in prefixes:
            query = prefix.strip()
            url = f"https://suggestqueries.google.com/complete/search?client=chrome&q={quote_plus(query)}"
            try:
                headers = {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                }
                response = requests.get(url, headers=headers, timeout=5)
                if response.status_code == 200:
                    data = response.json()
                    if len(data) > 1 and isinstance(data[1], list):
                        suggestions.extend(data[1])
            except Exception as e:
                print(f"Topic Generator: Failed to get Google suggestions for '{query}': {e}")
            time.sleep(0.5)
            
        seen = set()
        deduped = []
        for s in suggestions:
            s_clean = s.strip().lower()
            if s_clean not in seen and len(s_clean) > 3:
                seen.add(s_clean)
                deduped.append(s)
                
        return deduped[:8]

    def _get_trending_keywords_for_category(self, category: str, product: str) -> List[str]:
        # 1. Primary: Fetch dynamic, live, trending search queries from Google Autocomplete
        google_suggestions = self._get_google_search_suggestions(product)
        if google_suggestions:
            return google_suggestions

        # 2. Fallback: Try Google Autocomplete for the broader category
        cat_suggestions = self._get_google_search_suggestions(category)
        if cat_suggestions:
            return cat_suggestions

        # 3. Fallback: Use local curated trending_keywords.json if online search fails
        print(f"Online autocomplete unavailable for '{category}'. Falling back to local trending_keywords.json...")
        trending_data = self._load_trending_keywords()
        for cat_name, keywords in trending_data.items():
            if cat_name.lower().strip() == category.lower().strip():
                if isinstance(keywords, list) and keywords:
                    return keywords

        return []

    @staticmethod
    def _slugify(title: str, evergreen: bool = True) -> str:
        s = title.lower().strip()
        if evergreen:
            s = re.sub(r'\b20\d{2}\b', '', s)
        s = re.sub(r'[^\w\s-]', '', s)
        s = re.sub(r'[\s_]+', '-', s)
        s = re.sub(r'-+', '-', s)
        return s.strip('-')

    @staticmethod
    def _stem(word: str) -> str:
        w = word.lower()
        if w.endswith("ies") and len(w) > 4:
            return w[:-3] + "y"
        if w.endswith("es") and len(w) > 3:
            return w[:-2]
        if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
            return w[:-1]
        return w

    def _is_duplicate(self, title: str, history: List[Dict[str, str]], product: str = None) -> bool:
        norm_title = title.strip().lower()
        new_slug = self._slugify(title)
        new_words = set(self._stem(w) for w in re.findall(r'\w+', norm_title) if len(w) > 2)

        prod_stems = set()
        if product:
            prod_stems = set(self._stem(w) for w in re.findall(r'\w+', product.lower()) if len(w) > 2)

        stop_intent = {
            "best", "top", "review", "reviews", "guide", "reviewed", "tested",
            "choice", "option", "pick", "picks", "good", "great", "year",
            "2026", "2025", "2024", "under", "deal", "deals", "for", "and", "the", "with"
        }

        for entry in history:
            entry_title = entry.get("title", "").strip().lower()
            if not entry_title:
                continue
            if norm_title == entry_title:
                return True
            entry_slug = self._slugify(entry_title)
            if new_slug and entry_slug and new_slug == entry_slug:
                return True

            entry_words = set(self._stem(w) for w in re.findall(r'\w+', entry_title) if len(w) > 2)
            if new_words and entry_words:
                overlap = new_words & entry_words
                union = new_words | entry_words
                # General high word overlap (>= 70%)
                if len(overlap) >= 3 and len(overlap) / len(union) >= 0.7:
                    return True

                # Search-intent collision check:
                # If both articles target the exact same product family, check if they
                # share primary qualifier/intent words (e.g. both targeting "family" or "budget")
                if prod_stems and prod_stems.issubset(new_words) and prod_stems.issubset(entry_words):
                    intent_new = {w for w in (new_words - prod_stems) if w not in stop_intent and not w.isdigit()}
                    intent_old = {w for w in (entry_words - prod_stems) if w not in stop_intent and not w.isdigit()}
                    shared_intent = intent_new & intent_old
                    # Require at least 2 shared qualifiers or complete intent subset to trigger collision
                    if len(shared_intent) >= 2 or (intent_new and intent_new.issubset(intent_old)):
                        return True
        return False

    DISALLOWED_CURRENCY_PATTERNS = [
        re.compile(r'[₹₦£€]'),
        re.compile(r'\b(?:naira|rupees?|inr|ngn|gbp|eur|lakh|crore|in\s+india|in\s+nigeria)\b', re.IGNORECASE),
        re.compile(r'\b(?:rs|inr|ngn)\.?\s*\d+', re.IGNORECASE),
    ]

    def _currency_violation(self, title: str) -> bool:
        return any(pattern.search(title) for pattern in self.DISALLOWED_CURRENCY_PATTERNS)

    # Matches a standalone 4-digit year like 2024, 2026, 2031 -- not part of
    # a price/budget like "$2000", "Under 2000", "Below 2000".
    YEAR_PATTERN = re.compile(r"(?<![\$\d])(?<!under\s)(?<!below\s)(?<!sub\s)\b(202[4-9]|203[0-9])\b", re.IGNORECASE)

    def _year_violation(self, title: str, article_type: str) -> str | None:
        """Prompt instructions alone don't reliably stop the model from
        appending stale SEO-pattern years like 'for 2024' -- this is common
        training-data noise the model reaches for regardless of what the
        prompt says. Enforce the year rule in code instead of trusting it."""
        match = self.YEAR_PATTERN.search(title)
        if not match:
            return None

        found_year = match.group(1)
        current_year = str(datetime.now().year)

        if article_type.lower() == "best product list":
            if found_year != current_year:
                return f"Stale year '{found_year}' in title (current year is {current_year})"
            return None

        return f"Year '{found_year}' not allowed in a {article_type} title"

    # Common ways a year shows up as removable filler, vs. being genuinely
    # part of the title (e.g. a named model year comparison, which we leave
    # alone -- see _strip_disallowed_year).
    YEAR_STRIP_PATTERNS = [
        re.compile(r"\s*[\(\[]\s*(?:202[4-9]|203[0-9])\s*[\)\]]"),
        re.compile(r"\s*[-:–]\s*(?:202[4-9]|203[0-9])\s*$"),
        re.compile(r"\s+for\s+(?:202[4-9]|203[0-9])\b", re.IGNORECASE),
        re.compile(r"\s+in\s+(?:202[4-9]|203[0-9])\b", re.IGNORECASE),
        re.compile(r"\s+(?:202[4-9]|203[0-9])\s+(edition|guide|update)\b", re.IGNORECASE),
    ]

    def _strip_disallowed_year(self, title: str) -> str | None:
        """Best-effort auto-fix for a title that failed the year check.
        Returns the cleaned title, or None if the year couldn't be safely
        removed (e.g. it's woven into the title in a way that isn't a known
        filler pattern) -- caller falls back to rejecting/retrying in that
        case rather than mangling the title."""
        cleaned = title
        for pattern in self.YEAR_STRIP_PATTERNS:
            cleaned = pattern.sub("", cleaned)
        cleaned = self.YEAR_PATTERN.sub("", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -:–")

        if not cleaned or self.YEAR_PATTERN.search(cleaned):
            return None
        return cleaned

    def _pick_category(self, history: List[Dict[str, str]], exclude: set = None, cooldowns: Dict[str, float] = None) -> str:
        """Fair Least-Recently-Used (LRU) category selection across all categories.
        Tracks when each category was last seen in history and prioritizes the
        categories that have not appeared in the longest time. Samples randomly
        among the top least-recently-used tier to maintain organic variety
        while filtering out categories currently on cooldown or in exclude set."""
        last_seen = {}
        for idx, entry in enumerate(history):
            cat = entry.get("category")
            if cat and cat in self.CATEGORIES:
                last_seen[cat] = idx

        exclude = exclude or set()
        cooldowns = cooldowns if cooldowns is not None else self._load_cooldowns()

        available_cats = [
            c for c in self.CATEGORIES.keys()
            if c not in exclude and c not in cooldowns
        ]

        if not available_cats:
            available_cats = [c for c in self.CATEGORIES.keys() if c not in exclude]
        if not available_cats:
            available_cats = list(self.CATEGORIES.keys())

        # Sort available categories by when they were last seen (unseen or oldest first)
        sorted_cats = sorted(available_cats, key=lambda c: last_seen.get(c, -1))
        pool_size = min(self.LRU_CATEGORY_POOL_SIZE, len(sorted_cats))
        candidates = sorted_cats[:pool_size]
        return random.choice(candidates)

    def _pick_product(self, category: str, history: List[Dict[str, str]], exclude: set = None) -> str:
        """Within the chosen category, select the product family that has been
        used least recently across history. If multiple products share the lowest
        score, pick randomly among them rather than always returning index 0."""
        products = self.CATEGORIES.get(category, [])
        if not products:
            return ""
        if len(products) == 1:
            return products[0]

        exclude = exclude or set()
        available = [p for p in products if p not in exclude]
        if not available:
            available = products

        prod_last_seen = {p: -1 for p in available}
        for idx, entry in enumerate(history):
            entry_cat = entry.get("category", "")
            if entry_cat and entry_cat.lower().strip() != category.lower().strip():
                continue

            entry_prod = entry.get("product", "")
            entry_title = entry.get("title", "").lower()

            for p in available:
                if entry_prod and entry_prod.lower() == p.lower():
                    prod_last_seen[p] = idx
                elif any(kw.lower() in entry_title for kw in re.findall(r'\w+', p.lower()) if len(kw) > 3):
                    prod_last_seen[p] = idx

        min_val = min(prod_last_seen.values())
        best_prods = [p for p in available if prod_last_seen[p] == min_val]
        return random.choice(best_prods)

    # -- prompt -----------------------------------------------------------

    def _build_prompt(
        self,
        category: str,
        product: str,
        article_type: str,
        trending_keywords: List[str] = None,
        history: List[Dict[str, str]] = None
    ) -> str:
        current_year = datetime.now().year

        if article_type.lower() == "best product list":
            year_instructions = f"""
The current year is {current_year}. You may include {current_year} in the
title only if it is genuinely necessary -- never an earlier year."""
        else:
            year_instructions = """
Do not include any year anywhere in the title, in any form (not "for", "in",
parentheses, or as a suffix), unless comparing specific named model years
(e.g. "iPhone 15 vs iPhone 16")."""

        trends_context = ""
        if trending_keywords:
            trends_str = "\n".join(f"- {k}" for k in trending_keywords)
            trends_context = f"\nTARGET TRENDING TOPICS / POPULAR SEARCH QUERIES:\n{trends_str}\n\nMake sure the generated article topic and primary keyword align with or target one of these popular search trends to drive traffic.\n"

        history_context = ""
        if history:
            prod_lower = product.lower()
            prod_words = [kw.lower() for kw in re.findall(r'\w+', prod_lower) if len(kw) > 3]
            covered = [
                e.get("title", "") for e in history[-350:]
                if e.get("title") and (
                    e.get("product", "").lower() == prod_lower
                    or any(w in e.get("title", "").lower() for w in prod_words)
                )
            ]
            if covered:
                unique_covered = list(dict.fromkeys(covered))[-5:]
                covered_str = "\n".join(f"- {t}" for t in unique_covered)
                history_context = f"\nALREADY PUBLISHED ON OUR SITE (DO NOT REPEAT OR CLOSELY DUPLICATE THESE ANGLES/TITLES):\n{covered_str}\nFocus on a unique, fresh angle, specific target user scenario, or distinct sub-use.\n"

        return f"""You are an SEO strategist for Ejiro Inspire.
{trends_context}{history_context}
Today's category: {category}
Focus on: {product}
Article format: {article_type}

Generate ONE original affiliate article idea for this category, product family,
and format. Prefer lesser-known brands over Apple, Dell, HP, Samsung. Mix
premium, mid-range, and budget options where relevant. Avoid crypto, gambling,
politics, celebrities, entertainment, medical, and legal topics.

CRITICAL TITLE RULES:
- Keep the title extremely short, punchy, and under 65 characters total. 
- Maximum of 8 words. 
- Do NOT use colons (:) or long subtitles.
- Standardize all currency/prices to USD ($) or generic budget terms (e.g. "Under $100", "Budget"). Never use regional currencies (Naira, Rupees, etc.) or regional country suffixes.
{year_instructions}

KEYWORD RULES:
- secondary_keywords must be 3-5 specific, natural search phrases directly related to the product/topic.
- Do NOT include generic, unrelated site-wide buzzwords (e.g. do not add 'eco-friendly' or 'smart devices' unless the article is specifically about them).

Return ONLY valid JSON in this exact shape:

{{
    "type": "{article_type}",
    "title": "",
    "category": "{category}",
    "primary_keyword": "",
    "secondary_keywords": ["", "", ""]
}}"""

    # -- generation ---------------------------------------------------------

    def generate(self, api_client: Any = None) -> Dict[str, Any]:
        history = self._load_history()
        cooldowns = self._load_cooldowns()

        failed_categories_this_run = set()
        failed_products_this_run = set()

        for attempt in range(self.max_retries):
            category = self._pick_category(history, exclude=failed_categories_this_run, cooldowns=cooldowns)
            product = self._pick_product(category, history, exclude=failed_products_this_run)
            article_type = random.choice(self.FORMATS)
            trending_keywords = self._get_trending_keywords_for_category(category, product)
            if trending_keywords:
                print(f"Topic Generator: Targeting trending keywords for '{product}': {trending_keywords}")
            prompt = self._build_prompt(category, product, article_type, trending_keywords, history=history)

            try:
                response = self.client.generate(
                    prompt=prompt,
                    format="json",
                    options={
                        "temperature": 0.4,
                        "top_p": 0.9,
                    },
                )

                topic = extract_json(response["response"])

                # Auto-fill pre-selected Python fields if model omitted them
                if not topic.get("type") or str(topic.get("type", "")).strip().lower() not in self.VALID_TYPES:
                    topic["type"] = article_type
                if not topic.get("category"):
                    topic["category"] = category
                if not topic.get("primary_keyword") and trending_keywords:
                    topic["primary_keyword"] = trending_keywords[0]

                required = ["type", "title", "category", "primary_keyword", "secondary_keywords"]
                for field in required:
                    if field not in topic:
                        raise ValueError(f"Missing field: {field}")

                for field in ["type", "title", "category", "primary_keyword"]:
                    if not isinstance(topic[field], str) or not topic[field].strip():
                        raise ValueError(f"Invalid {field}")

                if not isinstance(topic["secondary_keywords"], list):
                    raise ValueError("secondary_keywords must be a list")

                if len(topic["secondary_keywords"]) < 3:
                    raise ValueError("Need at least 3 secondary keywords")

                if not all(isinstance(x, str) and x.strip() for x in topic["secondary_keywords"]):
                    raise ValueError("Invalid secondary keywords")

                returned_type = topic["type"].strip().lower()
                if returned_type not in self.VALID_TYPES:
                    raise ValueError(f"Invalid article type: {returned_type}")

                if returned_type != article_type.lower():
                    raise ValueError(
                        f"Type mismatch: expected {article_type}, got {topic['type']}"
                    )

                if self._currency_violation(topic["title"]):
                    raise ValueError(f"Disallowed regional currency in title: {topic['title']}")

                year_issue = self._year_violation(topic["title"], article_type)
                if year_issue:
                    if article_type.lower() == "best product list":
                        raise ValueError(year_issue)

                    fixed_title = self._strip_disallowed_year(topic["title"])
                    if fixed_title:
                        print(f"Auto-fixed title year: '{topic['title']}' -> '{fixed_title}'")
                        topic["title"] = fixed_title
                    else:
                        raise ValueError(year_issue)

                if self._is_duplicate(topic["title"], history, product=product):
                    raise ValueError(f"Duplicate or intent-colliding title in local history: {topic['title']}")

                if api_client:
                    if api_client.topic_exists(topic["title"]):
                        raise ValueError(f"Duplicate or too similar topic exists on API: {topic['title']}")

                history.append({
                    "title": topic["title"].strip(),
                    "category": category,
                    "product": product,
                })
                self._save_history(history)

                return topic

            except Exception as e:
                err_msg = str(e)
                failed_products_this_run.add(product)
                all_prods = set(self.CATEGORIES.get(category, []))
                if all_prods.issubset(failed_products_this_run):
                    failed_categories_this_run.add(category)

                if "exists on API" in err_msg or "Duplicate or intent-colliding" in err_msg:
                    self._record_cooldown(f"{category}::{product}", 1800)
                    if all_prods.issubset(failed_products_this_run):
                        self._record_cooldown(category, 1800)

                if attempt == self.max_retries - 1:
                    for cat in failed_categories_this_run:
                        self._record_cooldown(cat, 1800)
                    raise
                print(f"Retry {attempt + 1}: {e}")
                time.sleep(1)
