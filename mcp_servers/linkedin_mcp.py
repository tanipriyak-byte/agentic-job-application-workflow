"""LinkedIn Job Search MCP Server (stdio via FastMCP).

Exposes tools to search LinkedIn jobs, filter out LinkedIn Easy Apply postings,
and resolve direct external company career portal application URLs.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup, Comment

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # pragma: no cover - compatibility with mcp<2
    from mcp.server.fastmcp import FastMCP as _MCPServer

mcp = _MCPServer("linkedin-job-search")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

GUEST_SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
GUEST_DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"


def unwrap_linkedin_redirect(raw_url: str) -> str:
    """Extract the underlying career portal URL if LinkedIn wraps it in a redirect URL."""
    if not raw_url:
        return ""
    cleaned = raw_url.strip().strip('"').strip("'")
    parsed = urlparse(cleaned)
    if "linkedin.com" in parsed.netloc:
        qs = parse_qs(parsed.query)
        for param in ("url", "redirect", "dest", "target"):
            if param in qs and qs[param]:
                return unquote(qs[param][0])
    return cleaned


def _extract_job_id(card: BeautifulSoup, link: str) -> str:
    urn = card.get("data-entity-urn") or ""
    m = re.search(r"jobPosting:(\d+)", str(urn))
    if m:
        return m.group(1)
    m2 = re.search(r"-(\d+)(?:\?|$)", link)
    if m2:
        return m2.group(1)
    m3 = re.search(r"/jobs/view/(\d+)", link)
    return m3.group(1) if m3 else ""


def _parse_job_posting_html(html: str, linkedin_url: str = "") -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")

    # 1. Check for LinkedIn's hidden <code id="applyUrl"><!--"https://..."--></code>
    apply_url = ""
    apply_code = soup.find("code", id="applyUrl")
    if apply_code:
        for comment in apply_code.find_all(string=lambda t: isinstance(t, Comment)):
            candidate = unwrap_linkedin_redirect(str(comment))
            if candidate.startswith("http"):
                apply_url = candidate
                break
        if not apply_url and apply_code.text:
            candidate = unwrap_linkedin_redirect(apply_code.text)
            if candidate.startswith("http"):
                apply_url = candidate

    # 2. Fallback: look for externalApply links in anchor tags
    if not apply_url:
        for a in soup.find_all("a", href=True):
            href = str(a["href"])
            if "externalApply" in href or "applyUrl" in href:
                candidate = unwrap_linkedin_redirect(href)
                if candidate.startswith("http"):
                    apply_url = candidate
                    break

    # 3. Detect Easy Apply vs Offsite External Portal
    # LinkedIn 2026 guest HTML uses tracking tags like 'apply-link-offsite' vs 'apply-link-onsite'
    # even when the raw external URL is gated behind the Apply click/sign-in modal.
    html_lower = html.lower()
    has_easy_apply_btn = bool(
        soup.select_one(
            ".easy-apply-button, [data-is-easy-apply='true'], [data-tracking-control-name*='apply-link-onsite']"
        )
    )
    # Check CTA button/link text specifically (never match job description prose!)
    cta_texts = [
        el.get_text(" ", strip=True).lower()
        for el in soup.select(".top-card-layout__cta, button.apply-button, a.apply-button")
    ]
    cta_says_easy_apply = any(t.startswith("easy apply") for t in cta_texts)

    has_offsite_marker = "apply-link-offsite" in html_lower or "externalapply" in html_lower
    has_onsite_marker = "apply-link-onsite" in html_lower or has_easy_apply_btn or cta_says_easy_apply

    is_easy_apply = False
    if not apply_url:
        if has_onsite_marker and not has_offsite_marker:
            is_easy_apply = True

    # Even if apply_url points back to linkedin.com/jobs/view (without externalApply), treat as easy apply
    if apply_url and "linkedin.com" in urlparse(apply_url).netloc and "externalApply" not in apply_url:
        is_easy_apply = True
        apply_url = ""

    # Description text
    desc_el = soup.select_one("div.show-more-less-html__markup, div.description__text")
    description = desc_el.get_text("\n", strip=True) if desc_el else ""

    # Criteria (seniority, employment type)
    criteria: dict[str, str] = {}
    for item in soup.select("li.description__job-criteria-item"):
        h = item.select_one("h3")
        s = item.select_one("span")
        if h and s:
            criteria[h.get_text(strip=True)] = s.get_text(strip=True)

    return {
        "apply_url": apply_url,
        "is_easy_apply": is_easy_apply,
        "has_external_portal": bool((apply_url or has_offsite_marker) and not is_easy_apply),
        "description": description[:4000],
        "criteria": criteria,
        "linkedin_url": linkedin_url,
    }


async def _fetch_with_retry(client: httpx.AsyncClient, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
    delay = 1.5
    resp: httpx.Response | None = None
    for attempt in range(3):
        resp = await client.get(url, params=params, headers=DEFAULT_HEADERS, follow_redirects=True)
        if resp.status_code == 429 and attempt < 2:
            await asyncio.sleep(delay)
            delay *= 2
            continue
        return resp
    assert resp is not None
    return resp


async def _resolve_redirect_if_needed(client: httpx.AsyncClient, url: str) -> str:
    if not url:
        return ""
    unwrapped = unwrap_linkedin_redirect(url)
    if "linkedin.com" not in urlparse(unwrapped).netloc:
        return unwrapped
    try:
        resp = await client.get(unwrapped, headers=DEFAULT_HEADERS, follow_redirects=False, timeout=10.0)
        loc = resp.headers.get("location", "")
        if loc:
            return unwrap_linkedin_redirect(loc)
    except Exception:
        pass
    return unwrapped


@mcp.tool()
async def search_linkedin_jobs(
    keywords: str,
    location: str = "Remote",
    limit: int = 15,
    remote_only: bool = False,
    hours_old: int = 168,
    exclude_easy_apply: bool = True,
    resolve_external_urls: bool = True,
) -> str:
    """Search LinkedIn public job postings and optionally resolve external career portal apply URLs.

    Args:
        keywords: Job search keywords (e.g. "Python Backend Engineer FastAPI").
        location: Geographic location or "Remote".
        limit: Maximum number of jobs to return (1-50).
        remote_only: Filter for remote roles only.
        hours_old: Filter postings within the last N hours (e.g. 24, 168 for 7 days, 720 for 30 days).
        exclude_easy_apply: When True, excludes LinkedIn Easy Apply jobs so only external career portals remain.
        resolve_external_urls: When True, fetches each job posting to extract its direct external apply URL.
    """
    limit = max(1, min(limit, 50))
    raw_cards: list[dict[str, Any]] = []
    # Fetch slightly more cards when excluding Easy Apply without flooding LinkedIn
    fetch_target = min(limit + 8 if exclude_easy_apply else limit, 40)

    async with httpx.AsyncClient(timeout=20.0) as client:
        start = 0
        while len(raw_cards) < fetch_target and start < 50:
            params: dict[str, Any] = {
                "keywords": keywords,
                "location": location,
                "start": start,
            }
            if remote_only:
                params["f_WT"] = "2"
            if hours_old and hours_old > 0:
                params["f_TPR"] = f"r{int(hours_old) * 3600}"

            resp = await _fetch_with_retry(client, GUEST_SEARCH_URL, params=params)
            if resp.status_code != 200:
                if not raw_cards:
                    return json.dumps(
                        {
                            "error": f"LinkedIn guest search returned HTTP {resp.status_code} (rate limited; wait ~30s and retry)",
                            "jobs": [],
                        }
                    )
                break

            soup = BeautifulSoup(resp.text, "html.parser")
            cards = soup.select("li")
            if not cards:
                break

            batch_count = 0
            for li in cards:
                base_card = li.select_one("div.base-card, div.job-search-card") or li
                title_el = li.select_one("h3.base-search-card__title")
                company_el = li.select_one("h4.base-search-card__subtitle")
                loc_el = li.select_one("span.job-search-card__location")
                link_el = li.select_one("a.base-card__full-link")
                time_el = li.select_one("time")

                if not title_el or not link_el:
                    continue

                linkedin_url = str(link_el.get("href", "")).split("?")[0]
                job_id = _extract_job_id(base_card, linkedin_url)
                if not job_id:
                    continue

                raw_cards.append(
                    {
                        "job_id": job_id,
                        "title": title_el.get_text(strip=True),
                        "company": company_el.get_text(strip=True) if company_el else "Unknown Company",
                        "location": loc_el.get_text(strip=True) if loc_el else location,
                        "posted_at": time_el.get_text(strip=True) if time_el else "",
                        "posted_datetime": str(time_el.get("datetime", "")) if time_el else "",
                        "linkedin_url": linkedin_url,
                    }
                )
                batch_count += 1

            if batch_count == 0:
                break
            start += 25
            await asyncio.sleep(0.4)

        # Deduplicate by job_id
        seen: set[str] = set()
        unique_cards: list[dict[str, Any]] = []
        for c in raw_cards:
            if c["job_id"] not in seen:
                seen.add(c["job_id"])
                unique_cards.append(c)

        if not resolve_external_urls:
            for c in unique_cards:
                c.setdefault("apply_url", "")
                c.setdefault("is_easy_apply", False)
                c.setdefault("has_external_portal", True)
            return json.dumps({"jobs": unique_cards[:limit], "total": len(unique_cards[:limit])})

        # Resolve external career portal URLs gently (avoid triggering LinkedIn HTTP 429)
        sem = asyncio.Semaphore(2)
        rate_limited_count = 0

        async def enrich(card: dict[str, Any], idx: int) -> dict[str, Any]:
            nonlocal rate_limited_count
            async with sem:
                # Stagger requests slightly to keep guest API happy
                if idx > 0:
                    await asyncio.sleep(0.35)
                detail_resp = await _fetch_with_retry(
                    client, GUEST_DETAIL_URL.format(job_id=card["job_id"])
                )
                if detail_resp.status_code == 200:
                    parsed = _parse_job_posting_html(detail_resp.text, card["linkedin_url"])
                    if parsed["apply_url"]:
                        parsed["apply_url"] = await _resolve_redirect_if_needed(client, parsed["apply_url"])
                        if "linkedin.com" in urlparse(parsed["apply_url"]).netloc:
                            parsed["is_easy_apply"] = True
                            parsed["has_external_portal"] = False
                    card.update(parsed)
                else:
                    if detail_resp.status_code == 429:
                        rate_limited_count += 1
                    # Keep card instead of dropping all results when LinkedIn throttles detail endpoint
                    card.update(
                        {
                            "apply_url": "",
                            "is_easy_apply": False,
                            "has_external_portal": True,
                            "description": "",
                            "criteria": {},
                            "detail_status": detail_resp.status_code,
                        }
                    )
                return card

        # Cap detail fetches so we stay well below rate limits
        cards_to_scan = unique_cards[:fetch_target]
        enriched = await asyncio.gather(*(enrich(c, i) for i, c in enumerate(cards_to_scan)))

        if exclude_easy_apply:
            filtered = [j for j in enriched if not j.get("is_easy_apply", False)]
        else:
            filtered = enriched

        final_jobs = filtered[:limit]
        result: dict[str, Any] = {
            "jobs": final_jobs,
            "total": len(final_jobs),
            "scanned": len(enriched),
            "excluded_easy_apply": exclude_easy_apply,
        }
        if rate_limited_count:
            result["warning"] = (
                f"LinkedIn throttled {rate_limited_count} detail request(s) (HTTP 429); "
                "external URLs for those listings will be resolved on Apply via Playwright."
            )
        return json.dumps(result, ensure_ascii=False)


@mcp.tool()
async def get_linkedin_job_details(job_id: str) -> str:
    """Fetch full details and resolved external career portal URL for a LinkedIn job ID."""
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await _fetch_with_retry(client, GUEST_DETAIL_URL.format(job_id=job_id))
        if resp.status_code != 200:
            return json.dumps({"error": f"HTTP {resp.status_code}", "job_id": job_id})
        parsed = _parse_job_posting_html(resp.text, f"https://www.linkedin.com/jobs/view/{job_id}")
        if parsed["apply_url"]:
            parsed["apply_url"] = await _resolve_redirect_if_needed(client, parsed["apply_url"])
        parsed["job_id"] = job_id
        return json.dumps(parsed, ensure_ascii=False)


@mcp.tool()
async def resolve_external_apply_url(linkedin_job_url: str) -> str:
    """Resolve a LinkedIn job URL to its underlying external company career portal URL."""
    m = re.search(r"(?:/jobs/view/|-)(\d+)", linkedin_job_url)
    if not m:
        return json.dumps({"error": "Could not extract job ID from URL", "url": linkedin_job_url})
    return await get_linkedin_job_details(m.group(1))


def run_stdio() -> None:
    """Run the LinkedIn MCP server over stdio."""
    import io
    import sys

    if hasattr(mcp, "_lowlevel_server"):
        import anyio
        from mcp.server.stdio import stdio_server

        async def _run_stdio_explicit() -> None:
            # Explicit streams bypass mcp 2.x _claim_fd/rebind_std_handle_to_fd Windows hang
            stdin_stream = anyio.wrap_file(
                io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
            )
            stdout_stream = anyio.wrap_file(
                io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", write_through=True)
            )
            async with stdio_server(stdin=stdin_stream, stdout=stdout_stream) as (
                read_stream,
                write_stream,
            ):
                await mcp._lowlevel_server.run(
                    read_stream,
                    write_stream,
                    mcp._lowlevel_server.create_initialization_options(),
                )

        anyio.run(_run_stdio_explicit)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    run_stdio()
