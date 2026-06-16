# scrapers/probe.py
"""
Endpoint probe tool — test a single bookmaker scraper right now.

Usage (run from inside the container):
  python -m scrapers.probe sportybet
  python -m scrapers.probe betway
  python -m scrapers.probe 22bet
  python -m scrapers.probe --all        # test all bookmakers sequentially
  python -m scrapers.probe --list       # show all configured endpoints

This bypasses Celery entirely and runs the scraper directly,
printing what it found (or exactly why it failed).
"""
from __future__ import annotations

import asyncio
import sys
from decimal import Decimal


async def probe(slug: str) -> None:
    import redis.asyncio as aioredis
    from core.config import get_settings

    settings = get_settings()
    redis_client = aioredis.from_url(settings.redis_url, decode_responses=True)

    print(f"\n{'='*60}")
    print(f"  Probing: {slug}")
    print(f"{'='*60}")

    try:
        # Determine which scraper class to use
        from workers.tasks import SCRAPER_REGISTRY
        class_path = SCRAPER_REGISTRY.get(slug)
        if not class_path:
            print(f"  ✗ No scraper registered for '{slug}'")
            return

        module_path, class_name = class_path.rsplit(".", 1)
        import importlib
        module = importlib.import_module(module_path)
        ScraperClass = getattr(module, class_name)

        # GenericScraper needs bookmaker_slug arg; others don't
        import inspect
        sig = inspect.signature(ScraperClass.__init__)
        if "bookmaker_slug" in sig.parameters:
            scraper = ScraperClass(redis_client, bookmaker_slug=slug)
        else:
            scraper = ScraperClass(redis_client)

        # Show configured URL
        if hasattr(scraper, "_prematch_url"):
            print(f"  URL: {scraper._prematch_url}")
        print(f"  Engine: {scraper.engine_primary}")
        print()

        payloads = await scraper.scrape()

        if not payloads:
            print("  ✗ 0 payloads returned — URL may be wrong or response format unrecognised")
            print("  → Open DevTools on the bookmaker site and find the real API URL")
            print("  → Update BOOKMAKER_ENDPOINTS in scrapers/generic_scraper.py")
        else:
            print(f"  ✓ {len(payloads)} odds payloads scraped successfully")
            print()
            # Show first 3 samples
            for p in payloads[:3]:
                print(f"    {p.home_team} vs {p.away_team}")
                print(f"    Market: {p.market_slug}  Outcome: {p.outcome}  Odd: {p.decimal_odd}")
                print()

    except Exception as exc:
        print(f"  ✗ ERROR: {exc}")
        import traceback
        traceback.print_exc()
    finally:
        await redis_client.aclose()


def list_endpoints() -> None:
    from scrapers.generic_scraper import BOOKMAKER_ENDPOINTS
    print(f"\n{'Bookmaker':<20} {'Status':<10} {'Engine':<12} URL")
    print("-" * 90)
    for slug, cfg in BOOKMAKER_ENDPOINTS.items():
        url = cfg.get("prematch_url", "NOT SET")[:55]
        print(f"  {slug:<18} {cfg.get('status','?'):<10} {cfg.get('engine','?'):<12} {url}")

    # Also show Playwright-primary ones
    from workers.tasks import SCRAPER_REGISTRY
    playwright_slugs = {"bet9ja", "1xbet", "sportybet"}
    print(f"\n  {'bet9ja':<18} {'playwright':<10} {'playwright':<12} see bet9ja_scraper.py")
    print(f"  {'1xbet':<18} {'playwright':<10} {'playwright':<12} see bet9ja_scraper.py (shared)")
    print(f"  {'sportybet':<18} {'curl_cffi':<10} {'curl_cffi':<12} see sportybet_scraper.py")
    print()


async def probe_all() -> None:
    from workers.tasks import SCRAPER_REGISTRY
    slugs = list(SCRAPER_REGISTRY.keys())
    print(f"\nProbing all {len(slugs)} bookmakers...\n")
    results = {}
    for slug in slugs:
        try:
            import redis.asyncio as aioredis
            from core.config import get_settings
            settings = get_settings()
            redis_client = aioredis.from_url(settings.redis_url, decode_responses=True)

            class_path = SCRAPER_REGISTRY.get(slug, "")
            module_path, class_name = class_path.rsplit(".", 1)
            import importlib, inspect
            module = importlib.import_module(module_path)
            ScraperClass = getattr(module, class_name)
            sig = inspect.signature(ScraperClass.__init__)
            if "bookmaker_slug" in sig.parameters:
                scraper = ScraperClass(redis_client, bookmaker_slug=slug)
            else:
                scraper = ScraperClass(redis_client)

            payloads = await scraper.scrape()
            status = f"✓ {len(payloads)} payloads"
            results[slug] = len(payloads)
            await redis_client.aclose()
        except Exception as exc:
            status = f"✗ {str(exc)[:60]}"
            results[slug] = 0

        icon = "✓" if results[slug] > 0 else "✗"
        print(f"  {icon} {slug:<20} {status}")

    print(f"\nSummary: {sum(1 for v in results.values() if v > 0)}/{len(results)} bookmakers returning data")
    failing = [k for k, v in results.items() if v == 0]
    if failing:
        print(f"\nNeeds endpoint verification:")
        for slug in failing:
            print(f"  - {slug}")
        print("\nFor each failing bookmaker:")
        print("  1. Open the site in Chrome → F12 → Network → XHR")
        print("  2. Navigate to Football → Pre-match")
        print("  3. Find the large JSON response (sort by Size)")
        print("  4. Copy the URL into BOOKMAKER_ENDPOINTS in scrapers/generic_scraper.py")
        print("  5. Re-run: python -m scrapers.probe <bookmaker>")


if __name__ == "__main__":
    args = sys.argv[1:]

    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0)

    if args[0] == "--list":
        list_endpoints()
        sys.exit(0)

    if args[0] == "--all":
        asyncio.run(probe_all())
        sys.exit(0)

    slug = args[0]
    asyncio.run(probe(slug))
