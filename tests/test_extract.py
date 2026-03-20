#!/usr/bin/env python
"""
Test script for web extraction — Jina with Tavily fallback.

Usage:
  python scripts/test_extract.py

  Then interactively enter URLs to extract.
"""

import sys
from pathlib import Path

# Add parent dir to path so we can import services
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.smart_search import extract_url


def main():
    print("=" * 70)
    print("Web Extraction Tester — Jina + Tavily Fallback")
    print("=" * 70)
    print()

    while True:
        url = input("Enter URL (or 'quit' to exit): ").strip()
        if url.lower() in ("quit", "q", "exit"):
            print("Goodbye!")
            break

        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        print(f"\n[EXTRACT] {url}")
        print("-" * 70)

        result = extract_url(url)

        # Display results
        source = result.get("source", "unknown")
        mode = result.get("mode", "unknown")
        content = result.get("content", "")
        error = result.get("error", "")

        if error:
            print(f"[ERROR] {error}")
        else:
            print(f"[OK] Success!")
            print(f"   Source: {source} (mode: {mode})")
            print(f"   Content length: {len(content)} chars")
            print()
            print("Content preview:")
            print("-" * 70)
            print(content[:600])
            if len(content) > 600:
                print(f"\n... ({len(content) - 600} more characters)")
            print("-" * 70)

        print()


if __name__ == "__main__":
    main()
