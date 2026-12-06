"""Lightweight section-aware resume chunking and retrieval for Smart Fill mode.

Designed for 8GB RAM / 2GB VRAM: avoids loading a second embedding model into VRAM
by using zero-overhead pure-Python BM25-style lexical + heading retrieval on resume chunks.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from app.llm_client import LLMClient

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "was", "were",
    "what", "which", "who", "will", "with", "you", "your", "do", "did", "does", "all",
    "apply", "select", "please", "tell", "us", "about", "describe", "if", "any",
}


def chunk_resume_text(text: str, max_chunk_chars: int = 550) -> list[dict[str, str]]:
    """Split resume text into compact section-tagged chunks for fast retrieval."""
    lines = [ln.strip() for ln in text.splitlines()]
    chunks: list[dict[str, str]] = []
    current_section = "General"
    buffer: list[str] = []

    def flush() -> None:
        joined = "\n".join(buffer).strip()
        if not joined:
            return
        # Split oversized sections into ~550 char windows
        if len(joined) <= max_chunk_chars:
            chunks.append({"section": current_section, "text": joined})
        else:
            words = joined.split()
            part: list[str] = []
            cur_len = 0
            for w in words:
                if cur_len + len(w) + 1 > max_chunk_chars and part:
                    chunks.append({"section": current_section, "text": " ".join(part)})
                    part = [w]
                    cur_len = len(w)
                else:
                    part.append(w)
                    cur_len += len(w) + 1
            if part:
                chunks.append({"section": current_section, "text": " ".join(part)})

    heading_re = re.compile(
        r"^(?:summary|profile|objective|experience|work\s+experience|employment|"
        r"projects|skills|technical\s+skills|education|certifications|publications|awards)\b[:\s]*$",
        re.I,
    )

    for ln in lines:
        if not ln:
            if sum(len(x) for x in buffer) > 220:
                flush()
                buffer = []
            continue
        if heading_re.match(ln) or (ln.isupper() and 3 <= len(ln) <= 40):
            flush()
            buffer = []
            current_section = ln.rstrip(":")
            continue
        buffer.append(ln)

    flush()
    return chunks


_QUERY_SYNONYMS: dict[str, list[str]] = {
    "education": ["bachelor", "bachelors", "master", "masters", "btech", "mtech", "degree", "university", "college", "phd", "bs", "ms", "ba"],
    "degree": ["bachelor", "master", "btech", "mtech", "university", "college", "bsc", "msc"],
    "location": ["city", "country", "state", "address", "remote", "india", "usa", "portugal", "poland"],
    "company": ["employer", "organization", "work", "experience", "intern", "engineer"],
    "linkedin": ["linkedin", "profile", "url", "github", "portfolio"],
    "llm": ["llm", "ai", "rag", "agent", "langchain", "openai", "gpt", "model", "prompt", "transformer"],
    "production": ["docker", "kubernetes", "ci", "cd", "monitoring", "observability", "grafana", "langfuse", "eval", "evaluation", "deployment", "deployed", "latency", "cost"],
    "salary": ["compensation", "ctc", "pay"],
}


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9+#.]{2,}", text.lower())
    return [t for t in tokens if t not in _STOPWORDS]


def _expand_query_tokens(tokens: list[str]) -> list[str]:
    expanded = list(tokens)
    for t in tokens:
        for key, syns in _QUERY_SYNONYMS.items():
            if key in t or t in syns:
                expanded.extend(syns)
    return expanded


def retrieve_relevant_chunks(
    query: str,
    chunks: list[dict[str, str]],
    top_k: int = 4,
    always_include_first: bool = True,
) -> list[dict[str, str]]:
    """Rank resume chunks by BM25-like token relevance with synonym expansion."""
    if not chunks:
        return []
    q_tokens = _expand_query_tokens(_tokenize(query))
    if not q_tokens:
        return chunks[:top_k]

    doc_tokens = [_tokenize(f"{c.get('section', '')} {c.get('text', '')}") for c in chunks]
    num_docs = len(chunks)
    df: Counter[str] = Counter()
    for dtoks in doc_tokens:
        for t in set(dtoks):
            df[t] += 1

    avg_len = max(1.0, sum(len(d) for d in doc_tokens) / num_docs)
    scored: list[tuple[float, int]] = []
    for idx, dtoks in enumerate(doc_tokens):
        tf = Counter(dtoks)
        doc_len = max(1, len(dtoks))
        score = 0.0
        for qt in q_tokens:
            if tf[qt] == 0:
                continue
            idf = math.log(1.0 + (num_docs - df[qt] + 0.5) / (df[qt] + 0.5))
            k1, b = 1.5, 0.75
            denom = tf[qt] + k1 * (1.0 - b + b * (doc_len / avg_len))
            score += idf * ((tf[qt] * (k1 + 1.0)) / denom)
        sec_low = chunks[idx].get("section", "").lower()
        if "experience" in sec_low or "project" in sec_low:
            score += 0.05
        scored.append((score, idx))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    selected_indices: list[int] = []
    if always_include_first:
        selected_indices.append(0)
    for _s, idx in scored:
        if idx not in selected_indices:
            selected_indices.append(idx)
        if len(selected_indices) >= top_k:
            break
    return [chunks[i] for i in selected_indices]


def save_smart_resume(
    store_path: Path,
    *,
    filename: str,
    file_path: str,
    raw_text: str,
) -> dict[str, Any]:
    chunks = chunk_resume_text(raw_text)
    payload = {
        "filename": filename,
        "file_path": file_path,
        "char_count": len(raw_text),
        "chunk_count": len(chunks),
        "chunks": chunks,
    }
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return payload


def load_smart_resume(store_path: Path) -> dict[str, Any]:
    if not store_path.exists():
        return {}
    try:
        return json.loads(store_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


SMART_RESUME_SYSTEM_PROMPT = """You are an intelligent job application agent answering form fields strictly from the candidate's resume excerpts.
Rules:
1. Extract and reason carefully from the resume excerpts:
   - Contact/identity: full name, first name, last name, email, phone, location/city, LinkedIn/GitHub URL, current company.
   - Education: map degree synonyms accurately (e.g., B.Tech / B.E. / B.S. -> "Bachelors"; M.Tech / M.S. -> "Masters").
   - Experience duration radio/dropdowns: infer from work/internship/project dates & descriptions in the resume, and pick the single best exact string from "options".
   - "checkbox_group" ("select all that apply"): return a JSON array of ALL exact strings from "options" clearly supported by the candidate's skills, tools, or project bullets (e.g., Docker/Kubernetes, Langfuse/Grafana, CI/CD, evaluations). If none apply, pick ["None of these yet"] if present, else [].
   - Open-ended "textbox" questions (e.g., "Tell us about an AI or LLM feature you built..."): synthesize a clear, truthful first-person answer (matching any requested word count) grounded in the candidate's real projects/experience in the resume.
2. Only return "found": false, "value": null, "confidence": 0.0 for information NOT in a resume (e.g., visa sponsorship, legal work authorization, desired salary, notice period, cover letter file upload, privacy consent).
3. Return ONLY valid JSON:
{
  "answers": [
    {"ref": "e14", "found": true, "value": "Bachelors", "confidence": 0.92}
  ]
}"""


async def match_fields_from_resume(
    fields: list[Any],
    smart_resume_data: dict[str, Any],
    llm_client: LLMClient,
    confidence_threshold: float = 0.65,
    on_error: Any = None,
    on_progress: Any = None,
) -> tuple[list[dict[str, Any]], list[Any]]:
    """Try answering form fields from retrieved smart-resume chunks before JSON/HITL fallback."""
    chunks = smart_resume_data.get("chunks") or []
    if not chunks or not fields:
        return [], list(fields)

    matched: list[dict[str, Any]] = []
    unmatched: list[Any] = []
    resume_file_path = str(smart_resume_data.get("file_path") or "").strip()

    # Handle Resume/CV file_upload directly from the uploaded smart resume path
    remaining: list[Any] = []
    for ff in fields:
        if ff.role == "file_upload":
            low = ff.label.lower()
            if ("resume" in low or "cv" in low) and resume_file_path and Path(resume_file_path).exists():
                matched.append(
                    {
                        "field": ff,
                        "matched_key": f"smart_resume_file ({smart_resume_data.get('filename', 'resume')})",
                        "value": resume_file_path,
                        "confidence": 0.99,
                    }
                )
                continue
            # Cover letter / other file uploads shouldn't be answered with resume text
            unmatched.append(ff)
            continue
        remaining.append(ff)

    # Process in tight batches of 2 fields with top 6 retrieved chunks so each question gets high-precision context
    total_batches = max(1, (len(remaining) + 1) // 2)
    for batch_idx, i in enumerate(range(0, len(remaining), 2), start=1):
        batch = remaining[i : i + 2]
        if on_progress:
            labels_preview = ", ".join(f.label[:32] for f in batch)
            on_progress(f"Smart Resume matching ({batch_idx}/{total_batches}): {labels_preview}...")
        combined_query = " ".join(
            f"{f.label} {' '.join(f.options[:12])} {' '.join(c['label'] for c in (f.radio_choices or f.checkbox_choices))}"
            for f in batch
        )
        top_chunks = retrieve_relevant_chunks(combined_query, chunks, top_k=6, always_include_first=True)
        resume_context = "\n\n".join(
            f"[{c['section']}]\n{c['text']}" for c in top_chunks
        )
        user_prompt = (
            f"Candidate Resume Excerpts:\n{resume_context}\n\n"
            f"Form Fields:\n{json.dumps([f.to_prompt_dict() for f in batch], indent=2)}"
        )

        ans_by_ref: dict[str, dict[str, Any]] = {}
        try:
            resp = await llm_client.chat_json(SMART_RESUME_SYSTEM_PROMPT, user_prompt)
            for a in resp.get("answers", []) or []:
                if isinstance(a, dict) and a.get("ref"):
                    ans_by_ref[str(a["ref"])] = a
        except Exception as exc:
            if on_error:
                on_error(f"Smart Resume LLM call failed ({exc})")
            ans_by_ref = {}

        for ff in batch:
            item = ans_by_ref.get(ff.ref)
            if not item or item.get("found") is False:
                unmatched.append(ff)
                continue
            val = item.get("value")
            conf = float(item.get("confidence") if item.get("confidence") is not None else (0.85 if val is not None else 0.0))
            if val is None or conf < confidence_threshold:
                unmatched.append(ff)
                continue
            if isinstance(val, list):
                cleaned_list = [str(x).strip() for x in val if str(x).strip()]
                if not cleaned_list:
                    unmatched.append(ff)
                    continue
                val_out: Any = cleaned_list
            else:
                s = str(val).strip()
                if not s:
                    unmatched.append(ff)
                    continue
                val_out = s
            matched.append(
                {
                    "field": ff,
                    "matched_key": f"smart_resume ({smart_resume_data.get('filename', 'resume')})",
                    "value": val_out,
                    "confidence": conf,
                }
            )

    return matched, unmatched
