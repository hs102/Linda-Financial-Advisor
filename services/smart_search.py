"""
Smart Tavily Search — tiered web search for Linda Financial Advisor.

Provides three agent tools:
  1. smart_search   — intent-classified search (basic, advanced, news, finance)
  2. extract_url    — read full content of a specific URL (auto-detects JS/dynamic pages)
  3. crawl_website  — recursively crawl multi-page sites for comprehensive research

Extraction improvements:
  - Auto-detects JS-heavy domains (LinkedIn, Twitter, Bloomberg, etc.) → advanced depth
  - Passes query= for relevance-ranked chunks on extract
  - Falls back to advanced extraction if basic returns empty content
  - crawl_website aggregates content from multiple pages in one call

Usage rules (enforced in system prompt AND tool descriptions):
  Tier 1 → internal tools first (CoinGecko, yfinance, Binance, T212)
  Tier 2 → news RSS tools  (search_financial_news, get_market_news_overview)
  Tier 3 → Tavily (LAST RESORT for deep research, scam checks, fatwa lookups, etc.)
"""

from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger(__name__)

# ── Lazy init to avoid import-time cost ─────────────────────

_client = None


def _get_client():
    global _client
    if _client is None:
        try:
            from tavily import TavilyClient
            from config import TAVILY_API_KEY
            if not TAVILY_API_KEY:
                raise ValueError("TAVILY_API_KEY is not set")
            _client = TavilyClient(api_key=TAVILY_API_KEY)
        except ImportError:
            raise RuntimeError("tavily-python is not installed. Run: pip install tavily-python")
    return _client


# ── JS-heavy / dynamic domains that need advanced extraction ─

_JS_HEAVY_DOMAINS = {
    "linkedin.com", "twitter.com", "x.com", "instagram.com",
    "facebook.com", "reddit.com", "bloomberg.com", "wsj.com",
    "ft.com", "nytimes.com", "theatlantic.com", "medium.com",
    "substack.com", "seekingalpha.com", "barrons.com",
}


def _is_js_heavy(url: str) -> bool:
    """Return True if the URL is from a domain known to require advanced extraction."""
    try:
        from urllib.parse import urlparse
        host = urlparse(url).netloc.lower().lstrip("www.")
        return any(host == d or host.endswith("." + d) for d in _JS_HEAVY_DOMAINS)
    except Exception:
        return False


# ═══════════════════════════════════════════════════════════════
#  Intent classification
# ═══════════════════════════════════════════════════════════════

_URL_RE = re.compile(r'https?://\S+')

_FINANCE_KEYWORDS = {
    "stock", "crypto", "bitcoin", "ethereum", "btc", "eth", "market",
    "portfolio", "dividend", "earnings", "ipo", "sec", "fed", "interest rate",
    "inflation", "gdp", "forex", "currency", "bond", "treasury", "halal",
    "haram", "invest", "trading", "price target", "analyst", "etf",
    "mutual fund", "index", "s&p", "nasdaq", "dow", "commodity", "gold",
    "oil", "silver", "futures", "options", "derivatives",
}

_NEWS_KEYWORDS = {
    "news", "latest", "today", "yesterday", "this week", "breaking",
    "announced", "report", "update", "headline", "recent",
}

_REGULATORY_KEYWORDS = {
    "regulation", "regulatory", "sec", "cftc", "ban", "law", "legal",
    "lawsuit", "ruling", "court", "compliance", "license", "fatwa",
    "shariah", "sharia", "scholar",
}

_SCAM_KEYWORDS = {
    "scam", "legit", "legitimate", "rug pull", "fraud", "ponzi",
    "safe", "trustworthy", "review", "complaint",
}

_PERSON_KEYWORDS = {
    "who is", "who are", "ceo", "founder", "chairman", "director",
    "profile", "biography", "linkedin",
}


def _classify_intent(query: str) -> dict[str, Any]:
    """
    Classify a search query into a mode with appropriate Tavily parameters.

    Returns dict with: mode, topic, search_depth, include_answer, include_raw_content,
                       time_range, domain_filter, exact_match, reasoning
    """
    q_lower = query.lower()

    # 1. URL detected → hand off to extract_url
    if _URL_RE.search(query):
        return {"mode": "extract", "url": _URL_RE.search(query).group()}

    # 2. Scam / legitimacy check → deep research + AI answer
    if any(kw in q_lower for kw in _SCAM_KEYWORDS):
        return {
            "mode": "advanced",
            "topic": "general",
            "search_depth": "advanced",
            "include_answer": "advanced",
            "include_raw_content": "markdown",
            "time_range": None,
            "domain_filter": None,
            "exact_match": False,
            "reasoning": "Scam/legitimacy check — deep research",
        }

    # 3. Regulatory / fatwa → trusted sources, deep research
    if any(kw in q_lower for kw in _REGULATORY_KEYWORDS):
        return {
            "mode": "advanced",
            "topic": "general",
            "search_depth": "advanced",
            "include_answer": "advanced",
            "include_raw_content": "markdown",
            "time_range": None,
            "domain_filter": [
                "reuters.com", "sec.gov", "cftc.gov", "law.cornell.edu",
                "islamicfinance.com", "aaoifi.com",
            ],
            "exact_match": False,
            "reasoning": "Regulatory/Shariah lookup — trusted sources",
        }

    # 4. Person / profile lookup → exact match for precision
    if any(kw in q_lower for kw in _PERSON_KEYWORDS):
        return {
            "mode": "advanced",
            "topic": "general",
            "search_depth": "advanced",
            "include_answer": "basic",
            "include_raw_content": False,
            "time_range": None,
            "domain_filter": None,
            "exact_match": True,
            "reasoning": "Person/profile lookup — exact match for precision",
        }

    # 5. News keywords → news/finance topic + recent time filter
    if any(kw in q_lower for kw in _NEWS_KEYWORDS):
        is_finance = any(kw in q_lower for kw in _FINANCE_KEYWORDS)
        return {
            "mode": "news",
            "topic": "finance" if is_finance else "news",
            "search_depth": "basic",
            "include_answer": False,
            "include_raw_content": False,
            "time_range": "week",
            "domain_filter": None,
            "exact_match": False,
            "reasoning": "News request — recent results prioritised",
        }

    # 6. Finance keywords → finance topic + advanced depth + raw content
    if any(kw in q_lower for kw in _FINANCE_KEYWORDS):
        return {
            "mode": "finance",
            "topic": "finance",
            "search_depth": "advanced",
            "include_answer": "advanced",
            "include_raw_content": "markdown",
            "time_range": None,
            "domain_filter": None,
            "exact_match": False,
            "reasoning": "Financial research query",
        }

    # 7. Default → basic general search
    return {
        "mode": "basic",
        "topic": "general",
        "search_depth": "basic",
        "include_answer": "basic",
        "include_raw_content": False,
        "time_range": None,
        "domain_filter": None,
        "exact_match": False,
        "reasoning": "General lookup",
    }


# ═══════════════════════════════════════════════════════════════
#  Search
# ═══════════════════════════════════════════════════════════════

def smart_search(query: str, max_results: int = 5) -> dict[str, Any]:
    """
    Run an intent-classified Tavily search and return clean, scored results.

    Returns: { mode, reasoning, answer, results: [{title, url, snippet, score}] }
    """
    intent = _classify_intent(query)

    # URL → hand off to extract_url
    if intent["mode"] == "extract":
        return extract_url(intent["url"], query=query)

    client = _get_client()

    try:
        kwargs: dict[str, Any] = {
            "query": query,
            "max_results": max_results,
            "search_depth": intent.get("search_depth", "basic"),
        }

        # include_answer
        if intent.get("include_answer"):
            kwargs["include_answer"] = intent["include_answer"]

        # include_raw_content for advanced research modes
        if intent.get("include_raw_content"):
            kwargs["include_raw_content"] = intent["include_raw_content"]

        # Topic — Tavily supports "general", "news", "finance"
        topic = intent.get("topic", "general")
        if topic in ("news", "finance"):
            kwargs["topic"] = topic

        # Time range — correct param name is time_range= (not days=)
        if intent.get("time_range"):
            kwargs["time_range"] = intent["time_range"]

        # Exact match for person/company name searches
        if intent.get("exact_match"):
            kwargs["exact_match"] = True

        # Domain allowlist for trusted-source queries
        if intent.get("domain_filter"):
            kwargs["include_domains"] = intent["domain_filter"]

        response = client.search(**kwargs)

        # Filter by score ≥ 0.3 for quality; always keep top 3 as fallback
        raw_results = response.get("results", [])
        results = []
        for r in raw_results[:max_results]:
            score = r.get("score", 0)
            if score >= 0.3:
                results.append({
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "snippet": r.get("content", "")[:600],
                    "score": round(score, 3),
                })

        if not results:
            results = [
                {
                    "title": r.get("title", ""),
                    "url": r.get("url", ""),
                    "snippet": r.get("content", "")[:600],
                    "score": round(r.get("score", 0), 3),
                }
                for r in raw_results[:3]
            ]

        return {
            "mode": intent["mode"],
            "reasoning": intent.get("reasoning", ""),
            "answer": response.get("answer", ""),
            "results": results,
            "query": query,
        }

    except Exception as exc:
        log.error("Tavily search failed: %s", exc)
        return {
            "mode": "error",
            "error": str(exc),
            "query": query,
            "results": [],
        }


# ── Auth-wall / login-page detection ────────────────────────

# Phrases that appear on login/signup pages but never on real profile/article content
_AUTH_WALL_MARKERS = [
    "join linkedin",
    "sign in to linkedin",
    "sign in",
    "authwall",
    "create your free account",
    "join now",
]


def _is_auth_wall(content: str, result_url: str) -> bool:
    """
    Return True if the extracted content looks like a login / auth-wall page
    rather than real content.  Checks both the returned URL and the body text.
    """
    if "authwall" in result_url.lower():
        return True
    sample = content.lower()[:3000]  # only scan the top — login pages declare themselves early
    hits = sum(1 for m in _AUTH_WALL_MARKERS if m in sample)
    return hits >= 2  # need at least 2 markers to avoid false positives


def _clean_url(url: str) -> str:
    """
    Strip tracking / session query parameters from URLs before extraction.

    LinkedIn's ``lipi`` parameter (and similar) encodes a logged-in page context.
    When Tavily's crawler follows the URL with that parameter, LinkedIn may
    redirect to the auth wall instead of serving the public profile.  Removing
    the parameter gives Tavily a clean, canonical URL.
    """
    try:
        from urllib.parse import urlparse, urlunparse
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        # For LinkedIn profile / company pages, query params are never needed
        if "linkedin.com" in host and any(
            seg in parsed.path for seg in ("/in/", "/company/", "/school/", "/pub/")
        ):
            return urlunparse(parsed._replace(query="", fragment=""))
    except Exception:
        pass
    return url


# ═══════════════════════════════════════════════════════════════
#  URL Extraction
# ═══════════════════════════════════════════════════════════════

_JINA_FAIL_MARKERS = ("403 Forbidden", "401 Unauthorized", "Access Denied", "blocked", "captcha")

def _extract_url_jina(url: str) -> dict[str, Any]:
    """
    Extract URL content via Jina Reader (r.jina.ai).
    Free, no API key, handles JS-heavy pages. Returns clean markdown.
    Returns {"error": ...} on failure so caller can fallback to Tavily.
    """
    import requests as _req
    jina_url = f"https://r.jina.ai/{url}"
    try:
        r = _req.get(jina_url, timeout=30, headers={"Accept": "text/plain"})
        r.raise_for_status()
        content = r.text.strip()
        if not content:
            return {"error": "Jina returned empty content"}
        # Jina returns 200 even when the target site blocks it — detect via content
        first_500 = content[:500].lower()
        if any(m.lower() in first_500 for m in _JINA_FAIL_MARKERS):
            return {"error": f"Jina: target site blocked scraping ({content[:80].strip()})"}
        if len(content) > 6000:
            content = content[:6000] + "\n\n[Content truncated]"
        log.info("[JINA] Extracted %d chars from %s", len(content), url)
        return {
            "mode":    "jina",
            "url":     url,
            "title":   "",
            "content": content,
            "source":  "jina",
        }
    except Exception as exc:
        log.warning("[JINA] extract failed for %s: %s", url, exc)
        return {"error": str(exc)}


def extract_urls_parallel(urls: list[str], max_workers: int = 5) -> list[dict[str, Any]]:
    """
    Extract multiple URLs simultaneously using Jina (with Tavily fallback per URL).
    Much faster than calling extract_url() in a loop — all requests fire at once.

    Args:
        urls: list of URLs to extract
        max_workers: max parallel threads (default 5, Jina is free so no credit concern)

    Returns:
        list of result dicts in the same order as input urls
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    results: list[dict | None] = [None] * len(urls)

    def _fetch(idx: int, url: str) -> tuple[int, dict]:
        return idx, extract_url(url)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch, i, url): i for i, url in enumerate(urls)}
        for future in as_completed(futures):
            idx, result = future.result()
            results[idx] = result

    return results


def extract_url(url: str, query: str = "", advanced: bool = False) -> dict[str, Any]:
    """
    Extract the full content of a specific URL.

    Routes through Jina Reader (r.jina.ai) when USE_JINA_EXTRACT=True (default).
    Falls back to Tavily extract if Jina fails or USE_JINA_EXTRACT=False.

    Tavily retry chain (when used):
      1. extract_depth="basic"    — normal sites
      2. extract_depth="advanced" — JS-heavy or auth-wall sites
    """
    from config import USE_JINA_EXTRACT

    # Strip tracking params before any API call
    url = _clean_url(url)
    log.debug("extract_url: cleaned url = %s (jina=%s)", url, USE_JINA_EXTRACT)

    if USE_JINA_EXTRACT:
        result = _extract_url_jina(url)
        if "error" not in result:
            return result
        log.info("[JINA] Failed — falling back to Tavily for %s", url)
    try:
        from tavily import TavilyClient
        from config import TAVILY_API_KEY
        if not TAVILY_API_KEY:
            raise ValueError("TAVILY_API_KEY is not set")
        # Fresh client every time — avoids stale session/cookie contamination
        client = TavilyClient(api_key=TAVILY_API_KEY)
    except ImportError:
        raise RuntimeError("tavily-python is not installed. Run: pip install tavily-python")

    # Auto-upgrade to advanced for known JS-heavy sites
    use_advanced = advanced or _is_js_heavy(url)
    extract_depth = "advanced" if use_advanced else "basic"

    def _do_extract(depth: str) -> dict:
        """Call client.extract() with only the params the extract API supports."""
        return client.extract(
            urls=[url],
            extract_depth=depth,
        )

    def _package_result(extracted: list, depth: str) -> dict[str, Any] | None:
        """Return a success dict if real content was found, else None."""
        if not extracted or not extracted[0].get("raw_content", "").strip():
            return None
        result = extracted[0]
        content = result.get("raw_content", "")
        result_url = result.get("url", "")
        # Treat auth-wall / login pages as empty so the retry path fires
        if _is_auth_wall(content, result_url):
            log.info(
                "Auth wall detected for %s (result_url=%s) — retrying with advanced",
                url, result_url,
            )
            return None
        if len(content) > 6000:
            content = content[:6000] + "\n\n[Content truncated — full page was extracted]"
        return {
            "mode": "extract",
            "url": url,
            "title": result.get("title", ""),
            "content": content,
            "extract_depth": depth,
        }

    def _empty_error(failed: list, depth: str) -> dict[str, Any]:
        """Return a clean error dict when extraction returned no content."""
        fail_reason = failed[0].get("error", "") if failed else ""
        return {
            "mode": "extract",
            "url": url,
            "error": (
                fail_reason
                or "Could not extract content from this URL. "
                   "The site may require login or block automated access."
            ),
            "content": "",
            "title": "",
            "extract_depth": depth,
        }

    # ── Attempt 1 ─────────────────────────────────────────────
    try:
        response = _do_extract(extract_depth)
        extracted = response.get("results", [])
        failed = response.get("failed_results", [])

        packaged = _package_result(extracted, extract_depth)
        if packaged:
            return packaged

        # Retry with advanced if basic returned nothing
        if extract_depth == "basic":
            log.info("Basic extraction empty for %s — retrying with extract_depth=advanced", url)
            response = _do_extract("advanced")
            extracted = response.get("results", [])
            failed = response.get("failed_results", [])
            packaged = _package_result(extracted, "advanced")
            if packaged:
                return packaged

        log.warning("All extract attempts failed for %s", url)
        return _empty_error(failed, "advanced" if extract_depth == "basic" else extract_depth)

    except Exception as exc:
        # Basic attempt threw — retry with advanced before giving up
        if extract_depth == "basic":
            log.warning(
                "Basic extraction raised %s for %s — retrying with extract_depth=advanced",
                type(exc).__name__, url,
            )
            try:
                response = _do_extract("advanced")
                extracted = response.get("results", [])
                failed = response.get("failed_results", [])
                packaged = _package_result(extracted, "advanced")
                if packaged:
                    return packaged
                return _empty_error(failed, "advanced")
            except Exception as exc2:
                log.error("Advanced extraction also failed for %s: %s", url, exc2)
                return {
                    "mode": "extract",
                    "url": url,
                    "error": str(exc2),
                    "content": "",
                    "title": "",
                    "extract_depth": "advanced",
                }

        # Advanced attempt threw — nothing left to try
        log.error("Tavily URL extraction failed for %s: %s", url, exc)
        return {
            "mode": "extract",
            "url": url,
            "error": str(exc),
            "content": "",
            "title": "",
            "extract_depth": extract_depth,
        }



# ═══════════════════════════════════════════════════════════════
#  Website Crawl
# ═══════════════════════════════════════════════════════════════

def crawl_website(
    url: str,
    instructions: str = "",
    max_depth: int = 2,
    max_breadth: int = 10,
    limit: int = 20,
) -> dict[str, Any]:
    """
    Recursively crawl a website to collect comprehensive multi-page content.

    Best used for: company websites, whitepapers, documentation portals,
    project deep-dives where a single page isn't enough.

    Cost: 1 credit per 10 pages (basic), 2 credits per 10 pages with instructions.

    Args:
        url:          Root URL to start crawling from.
        instructions: Natural-language guidance for the crawler
                      (e.g. "Focus on team bios, products, and financials").
        max_depth:    How many link-levels deep to follow (1-5). Default 2.
        max_breadth:  Max links to explore at each depth level. Default 10.
        limit:        Total max pages to process. Default 20.
    """
    client = _get_client()

    try:
        kwargs: dict[str, Any] = {
            "url": url,
            "max_depth": max_depth,
            "max_breadth": max_breadth,
            "limit": limit,
            "extract_depth": "advanced",
            "format": "markdown",
        }
        if instructions:
            kwargs["instructions"] = instructions

        response = client.crawl(**kwargs)
        pages = response.get("results", [])

        if not pages:
            return {
                "mode": "crawl",
                "url": url,
                "error": "No pages returned from crawl.",
                "pages": [],
                "total_pages": 0,
            }

        # Cap per-page and total content to control token usage
        PAGE_CAP = 2000
        TOTAL_CAP = 20000

        formatted_pages = []
        total_chars = 0
        for page in pages:
            if total_chars >= TOTAL_CAP:
                break
            content = page.get("raw_content", "").strip()
            if not content:
                continue
            snippet = content[:PAGE_CAP]
            total_chars += len(snippet)
            formatted_pages.append({
                "url": page.get("url", ""),
                "title": page.get("title", ""),
                "content": snippet,
            })

        return {
            "mode": "crawl",
            "root_url": url,
            "total_pages": len(pages),
            "returned_pages": len(formatted_pages),
            "pages": formatted_pages,
        }

    except Exception as exc:
        log.error("Tavily crawl failed for %s: %s", url, exc)
        return {
            "mode": "crawl",
            "url": url,
            "error": str(exc),
            "pages": [],
            "total_pages": 0,
        }
