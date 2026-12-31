"""Data collectors for the REL Group 5-step hybrid intelligence pipeline.

Order of preference:
1. Official APIs (e.g., eBay Browse API)
2. Plain HTTP request (httpx + BeautifulSoup) with robots.txt check
3. Playwright (only for script-heavy pages; never bypasses blocks/CAPTCHAs)
"""
