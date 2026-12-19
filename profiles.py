"""Search for missing profiles without opening LinkedIn or guessing handles."""

import asyncio
import base64
import os
import re
from urllib.parse import parse_qs, quote_plus, urlsplit

import httpx
from playwright.async_api import Browser, Error


def profile_url(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        if parts.hostname == "www.bing.com" and parts.path == "/ck/a":
            encoded = parse_qs(parts.query).get("u", [""])[0]
            if encoded.startswith("a1"):
                parts = urlsplit(base64.urlsafe_b64decode(encoded[2:] + "===").decode())
        if (
            parts.scheme == "https"
            and re.fullmatch(r"(?:[a-z]+\.)?linkedin\.com", parts.netloc)
            and re.fullmatch(r"/in/[\w-]+/?", parts.path)
        ):
            return "https://www.linkedin.com" + parts.path.rstrip("/")
    except ValueError:
        return None
    return None


def match_profile(name: str, company: str, hits: list[dict]) -> str | None:
    matches = set()
    for hit in hits:
        url = profile_url(hit["url"])
        text = " ".join(hit["text"].lower().split())
        if url and all(
            re.search(r"\b" + re.escape(term.lower()) + r"\b", text)
            for term in (name, company)
        ):
            matches.add(url)
    return next(iter(matches)) if len(matches) == 1 else None


async def bing(browser: Browser, query: str) -> list[dict]:
    page = await browser.new_page()
    try:
        response = await page.goto(
            "https://www.bing.com/search?q=" + quote_plus(query),
            wait_until="domcontentloaded",
            timeout=15000,
        )
        if not response or not response.ok:
            raise ValueError("Search unavailable")
        await page.wait_for_timeout(1000)
        if re.search(
            "captcha|verify you are human|one last step",
            await page.locator("body").inner_text(),
            re.IGNORECASE,
        ):
            raise ValueError("Search challenge")
        return await page.locator("li.b_algo").evaluate_all("""items => items.slice(0,10).map(el => ({
            url: el.querySelector('h2 a')?.href || '', text: el.innerText
        }))""")
    finally:
        await page.close()


async def tavily(query: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            "https://api.tavily.com/search",
            headers={"Authorization": "Bearer " + os.environ["TAVILY_API_KEY"]},
            json={
                "query": query,
                "include_domains": ["linkedin.com"],
                "max_results": 5,
                "search_depth": "basic",
            },
        )
        response.raise_for_status()
        return [
            {"url": r["url"], "text": r["title"] + " " + r["content"]}
            for r in response.json()["results"]
        ]


async def fill_profiles(browser: Browser, record: dict) -> None:
    provider = os.getenv("SEARCH_PROVIDER", "bing").lower()
    logs = record["profile_search"] = []
    if provider == "off":
        return
    company = record["domain"].split(".")[0]
    missing = [p for p in record["leadership"] if not p["linkedin"]]
    for person in missing[:5]:
        query = f'"{person["name"]}" "{company}" site:linkedin.com/in/'
        entry = {"provider": provider, "query": query}
        logs.append(entry)
        try:
            if provider == "tavily":
                hits = await tavily(query)
            elif provider == "bing":
                hits = await bing(browser, query)
            else:
                raise ValueError("Unknown provider")
            url = match_profile(person["name"], company, hits)
            entry.update(results=len(hits), status="matched" if url else "unconfirmed")
            if url:
                person.update(linkedin=url, linkedin_source=provider)
        except (
            Error,
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            entry.update(status="unavailable", error=type(exc).__name__)
            break
        await asyncio.sleep(0.5)
