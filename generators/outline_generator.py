import json
import string
from datetime import datetime
from services.ollama_client import OllamaClient, extract_json
from services.prompt_loader import load_prompt
from services.product_researcher import ProductResearcher
from generators.classifier import ArticleType

class OutlineGenerator:
    def __init__(self):
        self.client = OllamaClient()

    def generate(
        self,
        topic: dict,
        article_type: ArticleType,
        research_report=None,
        verified_products: list = None,
        price_ceiling: float = None,
    ) -> dict:
        """Generate a structured outline grounded in verified products and cleaned research."""
        try:
            prompt_template = string.Template(load_prompt("outline"))
            context_blocks = []

            if verified_products:
                context_blocks.append(
                    ProductResearcher.format_for_prompt(verified_products, price_ceiling=price_ceiling)
                )

            if research_report and research_report.results:
                source_parts = []
                per_source_cap = 1800
                for idx, r in enumerate(research_report.results[:3]):
                    body = (r.content or r.snippet or "").strip()
                    if len(body) > per_source_cap:
                        body = body[:per_source_cap] + "\n[Truncated...]"
                    source_parts.append(f"--- Source {idx+1}: {r.title} ({r.url}) ---\n{body}")
                if source_parts:
                    context_blocks.append("RESEARCH CONTEXT:\n" + "\n\n".join(source_parts))

            research_context = "\n\n".join(context_blocks)
                
            prompt = prompt_template.safe_substitute(
                title=topic.get("title", ""),
                article_type=article_type.value,
                category=topic.get("category", ""),
                primary_keyword=topic.get("primary_keyword", ""),
                secondary_keywords=", ".join(topic.get("secondary_keywords", [])),
                year=str(datetime.now().year),
                research_context=research_context
            )
        except Exception:
            # Fallback if outline.txt is missing
            prompt = (
                f"Create a detailed article outline for: '{topic.get('title')}'\n"
                f"Type: {article_type.value}\n"
                f"Return ONLY valid JSON with a 'sections' list."
            )

        try:
            response = self.client.generate(prompt=prompt, format="json", options={"temperature": 0.3})
            return extract_json(response["response"])
        except Exception as e:
            print(f"Outline generation failed: {e}")
            return {"sections": []}
