"""Resume file text extraction and Ollama-powered skill/keyword filtering."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from app.llm_client import LLMClient


def extract_text_from_bytes(filename: str, content: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        reader = PdfReader(io.BytesIO(content))
        pages = [(page.extract_text() or "") for page in reader.pages]
        return "\n".join(pages).strip()
    if ext == ".docx":
        import docx  # lazy import

        doc = docx.Document(io.BytesIO(content))
        return "\n".join(p.text for p in doc.paragraphs if p.text).strip()
    # .txt, .md, .json, etc.
    return content.decode("utf-8", errors="replace").strip()


RESUME_SYSTEM_PROMPT = """You are a precise technical recruiter assistant.
Extract concise LinkedIn job search keywords from the resume text.
Return ONLY valid JSON with these exact keys:
{
  "target_roles": ["1 to 3 concise job titles"],
  "skills": ["up to 10 key technical or domain skills"],
  "experience_level": "entry | mid | senior | lead",
  "search_query": "single best 3-6 word LinkedIn search query combining role + top skills"
}
Keep strings short and clean. Do not invent skills not present in the resume."""


async def extract_keywords_from_resume(
    resume_text: str,
    ollama: LLMClient,
    max_chars: int = 4500,
    manual_keywords: str = "",
) -> dict[str, Any]:
    snippet = resume_text[:max_chars]
    user_prompt = f"Resume:\n{snippet}"
    if manual_keywords.strip():
        user_prompt += f"\n\nUser also added preference keywords: {manual_keywords.strip()}"

    llm_used = True
    extracted: dict[str, Any] = {}
    try:
        extracted = await ollama.chat_json(RESUME_SYSTEM_PROMPT, user_prompt)
    except Exception:
        llm_used = False

    if not extracted or not extracted.get("skills"):
        llm_used = False
        extracted = _heuristic_resume_extract(snippet)

    target_roles = [str(r).strip() for r in (extracted.get("target_roles") or []) if str(r).strip()]
    skills = [str(s).strip() for s in (extracted.get("skills") or []) if str(s).strip()]
    base_query = str(extracted.get("search_query") or "").strip()

    if not base_query:
        parts = target_roles[:1] + skills[:3]
        base_query = " ".join(parts).strip() or "Software Engineer"

    combined_query = combine_search_keywords(manual_keywords, base_query, skills)

    return {
        "llm_used": llm_used,
        "target_roles": target_roles[:4],
        "skills": skills[:12],
        "experience_level": str(extracted.get("experience_level") or "mid"),
        "resume_search_query": base_query,
        "combined_search_query": combined_query,
        "char_count": len(resume_text),
    }


def combine_search_keywords(manual_keywords: str, resume_query: str, skills: list[str]) -> str:
    manual = manual_keywords.strip()
    if manual and resume_query:
        # Merge without duplicating words
        seen = {w.lower() for w in re.findall(r"[A-Za-z0-9+#.]+", manual)}
        extra = [
            w for w in re.findall(r"[A-Za-z0-9+#.]+", resume_query) if w.lower() not in seen
        ]
        # Keep query concise so LinkedIn search stays high-recall
        merged = manual + (" " + " ".join(extra[:3]) if extra else "")
        return merged.strip()
    if manual:
        return manual
    if resume_query:
        return resume_query
    return " ".join(skills[:4]).strip()


_COMMON_SKILLS = [
    "Python", "JavaScript", "TypeScript", "React", "Node.js", "FastAPI", "Django", "Flask",
    "Java", "Spring", "Go", "Rust", "C++", "C#", ".NET", "SQL", "PostgreSQL", "MySQL",
    "MongoDB", "Redis", "Docker", "Kubernetes", "AWS", "GCP", "Azure", "Terraform",
    "PyTorch", "TensorFlow", "LLM", "LangChain", "Machine Learning", "Data Science",
    "Playwright", "GraphQL", "REST", "Git", "Linux", "CI/CD",
]


def _heuristic_resume_extract(text: str) -> dict[str, Any]:
    lower = text.lower()
    found_skills = [s for s in _COMMON_SKILLS if re.search(rf"\b{re.escape(s.lower())}\b", lower)]
    role_candidates = [
        "Software Engineer", "Backend Engineer", "Frontend Engineer", "Full Stack Engineer",
        "AI Engineer", "Machine Learning Engineer", "Data Scientist", "Data Engineer",
        "DevOps Engineer", "Product Manager", "QA Engineer",
    ]
    found_roles = [r for r in role_candidates if r.lower() in lower]
    if not found_roles:
        found_roles = ["Software Engineer"]
    query = " ".join(found_roles[:1] + found_skills[:3])
    return {
        "target_roles": found_roles[:2],
        "skills": found_skills[:10],
        "experience_level": "mid",
        "search_query": query,
    }
