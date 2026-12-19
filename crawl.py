"""Bounded best-first discovery on the company's own public pages."""

import asyncio
import re
from typing import TypedDict
from urllib.parse import urlsplit

from langgraph.graph import END, START, StateGraph
from playwright.async_api import Browser, Error, Page

PRIORITY = (
    "about",
    "company",
    "team",
    "founders",
    "leadership",
    "contact",
    "press",
    "careers",
    "pricing",
    "privacy",
)
DOM = """() => {
 const links = [...document.links].map(a => [a.href, a.innerText.trim().slice(0,90)]);
 const copy = document.body.cloneNode(true);
 copy.querySelectorAll('nav,script,style,noscript,svg,iframe,form,footer,[role=navigation]').forEach(n=>n.remove());
 const rows = [...copy.querySelectorAll('h1,h2,h3,h4,p,li,blockquote,div,span')]
 .filter(n=>!n.querySelector('h1,h2,h3,h4,p,li,blockquote,div'))
 .map(n=>n.textContent.trim().replace(/\\s+/g,' ')).filter(t=>t.length>2);
 return {links, rows:[...new Set(rows)]};
}"""


def rank(url: str, domain: str) -> int:
    u = urlsplit(url)
    if u.scheme != "https" or u.netloc not in (domain, "www." + domain):
        return 99
    path = u.path.strip("/").lower()
    for i, key in enumerate(PRIORITY):
        if len(path.split("/")) <= 2 and path.split("/")[-1].split("-")[0] == key:
            return i
    return 99


class CrawlState(TypedDict):
    domain: str
    page: Page
    queue: dict[str, int]
    seen: list[str]
    pages: list[dict]
    errors: list[str]


async def visit(state: CrawlState) -> dict:
    page, domain = state["page"], state["domain"]
    queue, seen = state["queue"].copy(), state["seen"].copy()
    result = {"pages": state["pages"].copy(), "errors": state["errors"].copy()}
    url = min(queue, key=queue.get)
    queue.pop(url)
    seen.append(url)
    try:
        for attempt in range(2):
            response = await page.goto(
                url, wait_until="domcontentloaded", timeout=25000
            )
            if response and response.status in (429, 502, 503) and not attempt:
                await asyncio.sleep(3)
                continue
            break
        if not response or not response.ok:
            raise ValueError(f"HTTP {response.status if response else 'unknown'}")
        if urlsplit(page.url).hostname not in (domain, "www." + domain):
            raise ValueError("Off-site redirect")
        await page.wait_for_function(
            "document.body.innerText.length > 180", timeout=6500
        )
        await page.wait_for_timeout(900)
        data = await page.evaluate(DOM)
        if re.search(
            "just a moment|access denied|verify you are human",
            await page.title(),
            re.IGNORECASE,
        ):
            raise ValueError("Blocked")
        if not data["rows"]:
            raise ValueError("Empty content")
        contacts = []
        for link, label in data["links"]:
            if link.startswith("mailto:") or "linkedin.com/in/" in link:
                contacts.append(label + " " + link.split("?")[0])
            target = link.split("#")[0].split("?")[0].rstrip("/")
            score = rank(target, domain)
            if score < 99 and target not in seen:
                queue[target] = score
        result["pages"].append(
            {
                "url": page.url,
                "rows": data["rows"][:600],
                "links": sorted(set(contacts)),
            }
        )
        await asyncio.sleep(0.6)
    except (Error, ValueError, IndexError) as exc:
        result["errors"].append(url + " " + str(exc).partition("\n")[0][:160])

    return {**result, "queue": queue, "seen": seen}


def route(state: CrawlState) -> str:
    if state["queue"] and len(state["seen"]) < 7:
        return "visit"
    if state["pages"] and not any("press" in p["url"] for p in state["pages"]):
        return "directory"
    return END


async def directory_lookup(state: CrawlState) -> dict:
    page, domain = state["page"], state["domain"]
    result = {"pages": state["pages"].copy(), "errors": state["errors"].copy()}
    directory = "https://www.ycombinator.com/companies/" + domain.split(".")[0]
    try:
        response = await page.goto(
            directory, wait_until="domcontentloaded", timeout=15000
        )
        if response and response.ok:
            await page.get_by_text("Active Founders", exact=True).first.wait_for(
                timeout=4500
            )
            links = await page.evaluate("[...document.links].map(a => a.href)")
            if any(
                urlsplit(link).hostname in (domain, "www." + domain) for link in links
            ):
                body = await page.locator("body").inner_text()
                rows = body.split("Active Founders", 1)[1].splitlines()
                founders = []
                for row in rows:
                    if row in (
                        "Videos",
                        "Latest News",
                        "Jobs",
                        "Company Launches",
                    ):
                        break
                    founders.append(row)
                result["pages"].append(
                    {
                        "url": directory,
                        "rows": founders[:20],
                        "links": [l for l in links if "linkedin.com/in/" in l],
                    }
                )
    except (Error, ValueError, IndexError) as exc:
        result["errors"].append(f"Directory lookup: {type(exc).__name__}")

    return result


def navigation_graph():
    graph = StateGraph(CrawlState)
    graph.add_node("visit", visit)
    graph.add_node("directory", directory_lookup)
    graph.add_edge(START, "visit")
    graph.add_conditional_edges("visit", route, ["visit", "directory", END])
    graph.add_edge("directory", END)
    return graph.compile()


navigation = navigation_graph()


async def crawl(browser: Browser, domain: str) -> dict:
    result = {"domain": domain, "pages": [], "errors": []}
    if not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", domain):
        result["errors"].append("Invalid domain")
        return result
    queue = {f"https://{domain}/": -1}
    context = await browser.new_context()
    try:
        page = await context.new_page()
        await page.route(
            "**/*",
            lambda r: (
                r.abort()
                if r.request.resource_type in ("font", "image", "media")
                else r.continue_()
            ),
        )

        state = await navigation.ainvoke(
            {**result, "page": page, "queue": queue, "seen": []}
        )
        result.update(
            pages=state["pages"], errors=state["errors"], visited=state["seen"]
        )
    finally:
        await context.close()
    return result
