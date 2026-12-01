import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from generators.classifier import ArticleType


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
    def __init__(self, config: dict = None):
        self.config = config or {}
        self.min_words = 500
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
        ]

    def validate(
        self,
        content: str,
        article_type: ArticleType,
        verified_products: Optional[List[Dict[str, Any]]] = None,
        topic: Optional[Dict[str, Any]] = None,
    ) -> ValidationReport:
        report = ValidationReport()
        if not content:
            report.issues.append(ValidationIssue("content_present", "Content is empty."))
            return report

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

        # 4. Fabricated hands-on testing check (error)
        for pat in self.fabricated_testing_patterns:
            m = re.search(pat, content, flags=re.IGNORECASE)
            if m:
                report.issues.append(
                    ValidationIssue(
                        "fabricated_testing",
                        f"Remove fabricated hands-on/lab testing claim ('{m.group(0)}'). "
                        "Frame evaluation strictly around verified specs and buyer consensus.",
                    )
                )
                break

        # 5. Prompt / pipeline leak check (error)
        for pat in self.prompt_leak_patterns:
            m = re.search(pat, content, flags=re.IGNORECASE)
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

        return report
