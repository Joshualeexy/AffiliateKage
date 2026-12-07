import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from generators.classifier import ArticleType
from services.ollama_client import OllamaClient, extract_json


@dataclass
class ValidationIssue:
    check: str
    message: str
    severity: str = "error"  # "error" or "warning"


@dataclass
class ValidationReport:
    issues: List[ValidationIssue] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    def to_feedback(self) -> str:
        """Format error issues as actionable revision instructions for retry."""
        errors = [i for i in self.issues if i.severity == "error"]
        if not errors:
            return ""
        return "\n".join(f"- [{i.check}] {i.message}" for i in errors)


class ArticleValidator:
    def __init__(self, config: dict = None, enable_llm_fact_check: bool = True, client: Any = None):
        self.config = config or {}
        self.min_words = 500
        self.enable_llm_fact_check = enable_llm_fact_check
        self._client = client
        self.banned_phrases = [
            "in today's fast-paced world",
            "whether you're a beginner or expert",
            "when it comes to",
            "dive deep",
            "delve into",
        ]
        # Fabricated hands-on / lab testing claims forbidden by our editorial policy
        self.fabricated_testing_patterns = [
            r"\bwe\s+(?:have\s+)?tested\b",
            r"\bin\s+our\s+(?:lab|laboratory|testing|hands-on\s+tests?)\b",
            r"\bour\s+(?:lab|laboratory)\s+(?:tests?|benchmarks?|testing)\b",
            r"\bduring\s+our\s+hands-on\b",
            r"\bwe\s+measured\s+(?:the\s+)?(?:actual|real-world)\b",
        ]
        # Instructional prompt or pipeline data leaks that must never reach production
        self.prompt_leak_patterns = [
            r"\bmention\s+the\s+exclusion\s+of\b",
            r"\bsummarize\s+the\s+primary\s+differentiator\b",
            r"\bappears\s+twice\s+in\s+our\s+data\b",
            r"\bwe\s+detail\s+the\s+focus\s+on\b",
            r"\bsharing\s+one\s+[\d,]+\s+review\s+pool\b",
            r"\bidentify\s+ideal\s+buyers\s+as\b",
            r"\badvise\s+against\s+these\s+for\b",
            r"\bwe\s+(?:state|reiterate)\s+that\b",
            r"\bin\s+(?:the\s+)?(?:feature\s+)?bullets\b",
            r"\b(?:live\s+)?amazon\s+catalog\s+data\b",
            r"\bverified\s+(?:product\s+)?fact\s+sheets?\b",
            r"\bwithout\s+quoting\s+exact\s+cents\b",
            r"\bwithout\s+keyword\s+stuffing\b",
            r"\bsafety\s+and\s+marketing\s+skepticism\b",
            r"\bnot\s+applicable\s+to\s+bins\b",
        ]

    def validate(
        self,
        content: str,
        article_type: ArticleType,
        verified_products: Optional[List[Dict[str, Any]]] = None,
        topic: Optional[Dict[str, Any]] = None,
        excerpt: str = "",
    ) -> ValidationReport:
        report = ValidationReport()
        if not content:
            report.issues.append(ValidationIssue("content_present", "Content is empty."))
            return report

        combined_text = f"{excerpt}\n{content}" if excerpt else content

        # 1. Word count check
        word_count = len(content.split())
        if word_count < self.min_words:
            report.issues.append(
                ValidationIssue("word_count", f"Article only has {word_count} words (min {self.min_words}).")
            )

        # 2. Banned phrases check (warning)
        content_lower = content.lower()
        for phrase in self.banned_phrases:
            if phrase in content_lower:
                report.issues.append(
                    ValidationIssue("banned_phrase", f"Found banned phrase: '{phrase}'", severity="warning")
                )

        # 3. Outline structure check
        if "##" not in content:
            report.issues.append(ValidationIssue("markdown_structure", "Missing Markdown headings (H2)."))

        # 4. Fabricated hands-on testing check (error — checks BOTH excerpt and body)
        for pat in self.fabricated_testing_patterns:
            m = re.search(pat, combined_text, flags=re.IGNORECASE)
            if m:
                report.issues.append(
                    ValidationIssue(
                        "fabricated_testing",
                        f"Remove fabricated hands-on/lab testing claim ('{m.group(0)}') from excerpt and body. "
                        "Frame evaluation strictly around verified specs and buyer consensus.",
                    )
                )
                break

        # 5. Prompt / pipeline leak check (error — checks BOTH excerpt and body)
        for pat in self.prompt_leak_patterns:
            m = re.search(pat, combined_text, flags=re.IGNORECASE)
            if m:
                report.issues.append(
                    ValidationIssue(
                        "prompt_leak",
                        f"Remove leaked instructional/pipeline meta-text ('{m.group(0)}').",
                    )
                )

        # 6. Product grounding check (error when verified_products were supplied)
        if verified_products and article_type in {
            ArticleType.BUYING_GUIDE,
            ArticleType.COMPARISON,
            ArticleType.LISTICLE,
            ArticleType.REVIEW,
        }:
            matched = 0
            expected_names = []
            for p in verified_products:
                name = (p.get("name") or "").strip()
                if not name:
                    continue
                expected_names.append(name)
                # Match either the full display name or its first 2-3 identifying tokens
                tokens = [t for t in re.split(r"[^a-z0-9]+", name.lower()) if len(t) >= 2]
                if name.lower() in content_lower:
                    matched += 1
                elif len(tokens) >= 2 and all(t in content_lower for t in tokens[:3]):
                    matched += 1

            min_required = 1 if len(expected_names) <= 2 else max(2, len(expected_names) // 2)
            if expected_names and matched < min_required:
                report.issues.append(
                    ValidationIssue(
                        "product_grounding",
                        f"Article only referenced {matched}/{len(expected_names)} verified products. "
                        f"You MUST review the exact verified products provided: {', '.join(expected_names)}.",
                    )
                )

        # 7. Semantic LLM Fact-Check & Credibility Audit (runs only after deterministic checks pass)
        if report.passed and self.enable_llm_fact_check:
            self._run_llm_fact_check(
                report=report,
                content=content,
                excerpt=excerpt,
                article_type=article_type,
                verified_products=verified_products,
                topic=topic,
            )

        return report

    def _get_client(self):
        if self._client is None:
            self._client = OllamaClient()
        return self._client

    def _run_llm_fact_check(
        self,
        report: ValidationReport,
        content: str,
        excerpt: str,
        article_type: ArticleType,
        verified_products: Optional[List[Dict[str, Any]]] = None,
        topic: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Use a strict low-temperature LLM critic to catch factual errors, off-category picks,
        cross-category nonsense, and internal contradictions before publishing."""
        title = (topic or {}).get("title", "")
        category = (topic or {}).get("category", "")

        # Compact ground-truth JSON so the critic has every real spec without blowing context
        compact_products = []
        for p in (verified_products or []):
            compact_products.append({
                "name": p.get("name", ""),
                "brand": p.get("brand", ""),
                "price_usd": p.get("price_usd"),
                "specifications": p.get("specifications") or {},
                "features": (p.get("features") or [])[:5],
            })

        ground_truth = json.dumps(compact_products, indent=2) if compact_products else "None provided"

        prompt = (
            "You are a ruthless editorial fact-checker for Ejiro Inspire. "
            "Your ONLY job is to stop factually wrong, off-category, or credibility-damaging drafts from publishing.\n\n"
            f"Article Title: {title}\n"
            f"Category: {category}\n"
            f"Article Type: {article_type.value}\n"
            f"Excerpt: {excerpt}\n\n"
            f"GROUND-TRUTH VERIFIED PRODUCTS (JSON):\n{ground_truth}\n\n"
            f"ARTICLE DRAFT TO AUDIT:\n{content[:11000]}\n\n"
            "Check strictly for SERIOUS credibility failures ONLY (do not nitpick writing style):\n"
            "1. SPEC HALLUCINATION / CONTRADICTION: Does the draft claim any concrete spec (battery, ports, wattage, GPU, resolution, refresh rate, size, weight, warranty, certification) that contradicts GROUND-TRUTH VERIFIED PRODUCTS or is clearly invented?\n"
            "2. TITLE / CATEGORY MISMATCH: Do the products actually satisfy the title's core promise (e.g., gaming laptops must have gaming capability, 'without subscription' cameras must not require a paid plan for core local recording, '60% keyboard' must be 60%, 'under $X' must fit budget)?\n"
            "3. CROSS-CATEGORY NONSENSE / META-LEAKS: Any irrelevant domain bleed (like electrical UL/wattage talk in a storage bin article) or leaked prompt/catalog instructions?\n"
            "4. INTERNAL CONTRADICTIONS: Do the excerpt, Quick Picks, comparison table, and Final Verdict contradict each other on winners or specs?\n\n"
            'Return ONLY valid JSON: {"passed": true/false, "issues": ["specific factual error 1 with exact fix", ...]}\n'
            "Set passed=true with empty issues if there are no serious factual or credibility errors."
        )

        try:
            client = self._get_client()
            response = client.generate(
                prompt=prompt,
                format="json",
                options={"temperature": 0.1},
            )
            result = extract_json(response.get("response", ""))
            if not isinstance(result, dict):
                return
            passed = result.get("passed", True)
            issues = result.get("issues") or []
            if passed is False and isinstance(issues, list) and issues:
                for msg in issues[:5]:
                    msg_str = str(msg).strip()
                    if msg_str:
                        report.issues.append(
                            ValidationIssue("llm_fact_check", msg_str, severity="error")
                        )
        except Exception as e:
            print(f"[ArticleValidator] Warning: LLM fact-check skipped due to error: {e}")

    def repair(
        self,
        article: Dict[str, Any],
        report: ValidationReport,
        verified_products: Optional[List[Dict[str, Any]]] = None,
        topic: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Perform a SINGLE surgical in-place repair pass on an existing draft to fix only
        the flagged factual/credibility issues — avoids full-article regeneration loops."""
        feedback = report.to_feedback()
        if not feedback:
            return article

        title = (topic or {}).get("title", article.get("title", ""))
        compact_products = [
            {
                "name": p.get("name", ""),
                "brand": p.get("brand", ""),
                "price_usd": p.get("price_usd"),
                "specifications": p.get("specifications") or {},
                "features": (p.get("features") or [])[:5],
            }
            for p in (verified_products or [])
        ]
        ground_truth = json.dumps(compact_products, indent=2) if compact_products else "None provided"

        prompt = (
            "You are a senior copy editor making SURGICAL factual corrections to an existing article.\n"
            "Keep the structure, tone, and all accurate paragraphs intact. Fix ONLY the listed issues.\n\n"
            f"Article Title: {title}\n"
            f"GROUND-TRUTH VERIFIED PRODUCTS (JSON):\n{ground_truth}\n\n"
            f"ISSUES TO FIX:\n{feedback}\n\n"
            f"CURRENT EXCERPT:\n{article.get('excerpt', '')}\n\n"
            f"CURRENT MARKDOWN CONTENT:\n{article.get('content', '')}\n\n"
            "Return ONLY valid JSON with keys \"excerpt\" and \"content\" containing the corrected version. "
            "Do not add any meta-commentary."
        )

        try:
            client = self._get_client()
            response = client.generate(
                prompt=prompt,
                format="json",
                options={"temperature": 0.2},
            )
            patched = extract_json(response.get("response", ""))
            if isinstance(patched, dict):
                new_content = (patched.get("content") or "").strip()
                new_excerpt = (patched.get("excerpt") or "").strip()
                # Only accept the surgical patch if it kept a full article (>= min_words and has H2s)
                if new_content and len(new_content.split()) >= self.min_words and "##" in new_content:
                    article["content"] = new_content
                if new_excerpt:
                    article["excerpt"] = new_excerpt[:497].rstrip() + "..." if len(new_excerpt) > 500 else new_excerpt
                print("[ArticleValidator] Applied single-pass surgical repair to draft.")
        except Exception as e:
            print(f"[ArticleValidator] Warning: Surgical repair skipped due to error: {e}")

        return article
