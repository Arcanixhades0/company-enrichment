import argparse
import asyncio
import json
import os
from pathlib import Path

from dotenv import load_dotenv
from playwright.async_api import async_playwright
from rich.console import Console
from rich.table import Table

from crawl import crawl
from enrich import extract, verify

console = Console()


async def run(domains: list[str], output: Path) -> None:
    results = []
    slots = asyncio.Semaphore(3)
    inference = asyncio.Lock()

    async def process(domain: str) -> dict:
        record = {"domain": domain, "pages": [], "errors": []}
        analysis = None
        try:
            async with slots:
                console.print("Browsing", domain, markup=False)
                record = await crawl(browser, domain)
            if record["pages"]:
                async with inference:
                    console.print("Extracting", domain, markup=False)
                    analysis, record["usage"] = await extract(domain, record["pages"])
            elif not record["errors"]:
                record["errors"].append("No readable pages")
        except Exception as exc:  # noqa: BLE001 - isolate failures by domain
            record["errors"].append(f"{type(exc).__name__}: {str(exc)[:200]}")
        pages = record.pop("pages")
        record.update(verify(domain, pages, analysis))
        record["sources"] = [p["url"] for p in pages]
        record["status"] = (
            "failed" if not pages else "partial" if record["errors"] else "ok"
        )
        return record

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            channel=os.getenv("BROWSER_CHANNEL") or None
        )
        try:
            tasks = [process(d) for d in domains]
            for task in asyncio.as_completed(tasks):
                result = await task
                results.append(result)
                results.sort(key=lambda r: domains.index(r["domain"]))
                tmp = output.with_suffix(output.suffix + ".tmp")
                tmp.write_text(
                    json.dumps(results, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf8",
                )
                tmp.replace(output)
                console.print(
                    result["domain"], result["status"], *result["errors"], markup=False
                )
        finally:
            await browser.close()

    table = Table("Domain", "Status", "Pages", "Emails", "People", "Score", "Tokens")
    for r in results:
        usage = r.get("usage", {})
        table.add_row(
            r["domain"],
            r["status"],
            str(len(r["sources"])),
            str(len(r["contacts"])),
            str(len(r["leadership"])),
            str(r["confidence_score"]),
            str(usage.get("input_tokens", 0) + usage.get("output_tokens", 0)),
        )
    console.print(table)
    console.print("Saved", str(output), markup=False)


if __name__ == "__main__":
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Enrich company domains from public pages"
    )
    parser.add_argument("domains", nargs="+")
    parser.add_argument("-o", type=Path, default=Path("output.json"))
    args = parser.parse_args()
    asyncio.run(
        run(
            list(dict.fromkeys(d.lower().removeprefix("www.") for d in args.domains)),
            args.o,
        )
    )
