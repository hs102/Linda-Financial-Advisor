"""
News & web search service.
Fetches recent headlines via Google News RSS, then scrapes a short
summary from each article body so the agent can analyse the content
rather than just listing titles.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import quote_plus, urlparse, parse_qs, unquote

import requests

log = logging.getLogger(__name__)

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )
    }
)

# Tight timeouts — fail fast rather than blocking for 10-12s
_SCRAPE_TIMEOUT = 4   # per article scrape
_RSS_TIMEOUT = 6      # RSS feed fetch


# ── URL cleaner ──────────────────────────────────────────────

def _extract_real_url(url: str) -> str:
    """
    Bing News wraps real URLs in a long redirect.
    Extract the actual article URL so sources are short and readable.
    """
    if "bing.com/news/apiclick" in url:
        try:
            params = parse_qs(urlparse(url).query)
            real = params.get("url", [""])[0]
            if real:
                return unquote(real)
        except Exception:
            pass
    return url


def _short_domain(url: str) -> str:
    """Return just the domain name for display e.g. 'coingape.com'."""
    try:
        return urlparse(url).netloc.replace("www.", "")
    except Exception:
        return url


# ── Article body scraper ──────────────────────────────────────

def _scrape_article_text(url: str, max_chars: int = 600) -> str:
    """
    Lightweight scraper: follows Google News redirects to the real article,
    then extracts visible paragraph text.
    Returns up to max_chars of plain text, or "" on failure.
    """
    if not url:
        return ""
    try:
        resp = SESSION.get(url, timeout=_SCRAPE_TIMEOUT, allow_redirects=True)
        if resp.status_code != 200:
            return ""
        if "google.com" in resp.url and "news.google.com" in resp.url:
            return ""
        html = resp.text
        html = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.DOTALL | re.IGNORECASE)
        paragraphs = re.findall(r"<p[^>]*>(.*?)</p>", html, re.DOTALL | re.IGNORECASE)
        text_parts = []
        for p in paragraphs:
            clean = re.sub(r"<[^>]+>", "", p).strip()
            clean = re.sub(r"\s+", " ", clean)
            if len(clean) > 40:
                text_parts.append(clean)
        combined = " ".join(text_parts)
        return combined[:max_chars].strip()
    except Exception as exc:
        log.debug(f"Article scrape failed for {url}: {exc}")
        return ""


def _scrape_articles_parallel(articles: list[dict], max_workers: int = 4) -> list[dict]:
    """Scrape article bodies in parallel — all at once instead of one-by-one."""
    if not articles:
        return articles

    def enrich(article: dict) -> dict:
        if not article.get("snippet") and article.get("link"):
            article["snippet"] = _scrape_article_text(article["link"])
        return article

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(enrich, a): a for a in articles}
        results = []
        for future in as_completed(futures, timeout=_SCRAPE_TIMEOUT + 1):
            try:
                results.append(future.result())
            except Exception:
                results.append(futures[future])  # return original without snippet
    return results


# ── RSS fetch + enrich ────────────────────────────────────────

def search_news(query: str, max_results: int = 5) -> list[dict[str, str]]:
    """
    Search news for a query. Uses Bing News RSS (real summaries) with
    Google News RSS as fallback. Article bodies scraped in parallel.
    Returns title, link, published, snippet.
    """
    articles = _fetch_bing_news(query, max_results)
    if not articles:
        log.warning("Bing News returned nothing, falling back to Google News RSS")
        articles = _fetch_google_news(query, max_results)
    # Scrape article bodies in parallel instead of sequentially
    return _scrape_articles_parallel(articles)


def _fetch_bing_news(query: str, max_results: int) -> list[dict[str, str]]:
    """Bing News RSS — includes real article summary snippets."""
    try:
        url = f"https://www.bing.com/news/search?q={quote_plus(query)}&format=RSS"
        resp = SESSION.get(url, timeout=_RSS_TIMEOUT)
        resp.raise_for_status()
        return _parse_rss(resp.text, max_results)
    except Exception as exc:
        log.error("Bing News RSS error: %s", exc)
        return []


def _fetch_google_news(query: str, max_results: int) -> list[dict[str, str]]:
    """Google News RSS fallback (descriptions are link-only, no snippets)."""
    try:
        url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
        resp = SESSION.get(url, timeout=_RSS_TIMEOUT)
        resp.raise_for_status()
        return _parse_rss(resp.text, max_results)
    except Exception as exc:
        log.error("Google News RSS error: %s", exc)
        return []


def get_crypto_news(symbol: str) -> list[dict[str, str]]:
    """Convenience wrapper: search news for a crypto symbol."""
    return search_news(f"{symbol} cryptocurrency price")


def get_stock_news(symbol: str) -> list[dict[str, str]]:
    """Convenience wrapper: search news for a stock ticker."""
    return search_news(f"{symbol} stock market")


def get_market_overview() -> list[dict[str, str]]:
    """Fetch general financial-market headlines."""
    return search_news("financial markets today", max_results=6)


def format_news(articles: list[dict[str, str]], header: str = "📰 *Latest News*") -> str:
    """Turn a list of article dicts into a WhatsApp-friendly string."""
    if not articles:
        return f"{header}\nNo recent articles found."
    lines = [header, ""]
    for i, a in enumerate(articles, 1):
        lines.append(f"{i}. {a['title']}")
        if a.get("published"):
            lines.append(f"   🕐 {a['published']}")
        lines.append("")
    return "\n".join(lines)


# ── RSS parser (lightweight, no lxml dependency) ─────────────

def _parse_rss(xml_text: str, max_items: int) -> list[dict[str, str]]:
    """
    Minimal RSS 2.0 parser: title, link, pubDate, description (snippet).
    Works for both Bing and Google News RSS formats.
    """
    import html
    items: list[dict[str, str]] = []
    item_blocks = re.findall(r"<item>(.*?)</item>", xml_text, re.DOTALL)
    for block in item_blocks[:max_items]:
        title = html.unescape(_tag_text(block, "title"))
        link  = _extract_real_url(html.unescape(_tag_text(block, "link")))
        pub   = _tag_text(block, "pubDate")
        desc  = _tag_text(block, "description")
        # Strip HTML tags from description to get plain text snippet
        if desc:
            desc = html.unescape(desc)
            desc = re.sub(r"<[^>]+>", " ", desc)
            desc = re.sub(r"\s+", " ", desc).strip()
            desc = desc[:600]
        if title:
            items.append({
                "title": title,
                "link": link,
                "published": pub,
                "snippet": desc or "",
            })
    return items


def _tag_text(xml: str, tag: str) -> str:
    """Extract text between <tag>...</tag>."""
    m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", xml, re.DOTALL)
    if m:
        text = m.group(1).strip()
        text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", text, flags=re.DOTALL)
        return text
    return ""
