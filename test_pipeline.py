import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from crawl import rank
from enrich import Analysis, Person, verify
from main import run


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.page = {
            "url": "https://example.org/team",
            "rows": [
                "Sam Lee",
                "CEO",
                "Contact hello@example.org or support@other.org.",
            ],
            "links": ["mailto:hello@example.org", "https://linkedin.com/in/sam-lee"],
        }
        self.analysis = Analysis(
            sentences=["A.", "B."],
            target_audience="Developers",
            leadership=[Person(name="Sam Lee", role="CEO")],
        )

    def test_identifiers_come_from_sources(self):
        data = verify("example.org", [self.page], self.analysis)
        self.assertEqual([c["email"] for c in data["contacts"]], ["hello@example.org"])
        self.assertEqual(data["leadership"][0]["linkedin"], self.page["links"][1])

    def test_unrelated_profile_is_ignored(self):
        self.page["links"] = ["https://linkedin.com/in/sam-jones"]
        self.assertIsNone(
            verify("example.org", [self.page], self.analysis)["leadership"][0][
                "linkedin"
            ]
        )

    def test_unverified_person_is_dropped(self):
        self.analysis.leadership[0].name = "Unknown Person"
        self.page["rows"] = ["Leadership information unavailable"]
        self.assertFalse(
            verify("example.org", [self.page], self.analysis)["leadership"]
        )

    def test_directory_card_retains_specific_role(self):
        self.page.update(
            url="https://www.ycombinator.com/companies/example",
            rows=["Sam Lee", "Founder", "CTO @ Example"],
        )
        data = verify("example.org", [self.page], None)
        self.assertEqual(data["leadership"][0]["role"], "CTO")

    def test_homepage_testimonial_is_not_a_team_card(self):
        self.page["url"] = "https://example.org/"
        self.assertFalse(
            verify("example.org", [self.page], self.analysis)["leadership"]
        )

    def test_missing_model_preserves_contacts(self):
        data = verify("example.org", [self.page], None)
        self.assertIsNone(data["overview"])
        self.assertTrue(data["contacts"])

    def test_executive_bio_cannot_be_the_audience(self):
        with self.assertRaises(ValidationError):
            Analysis(
                sentences=["A.", "B."],
                target_audience="Sam Lee, CEO of Example",
                leadership=[],
            )

    def test_schema_rejects_short_summary(self):
        with self.assertRaises(ValidationError):
            Analysis(sentences=["A."], target_audience="Developers", leadership=[])

    def test_discovery_boundary(self):
        self.assertLess(
            rank("https://www.example.org/company/about-us", "example.org"), 99
        )
        for url in (
            "https://example.org.evil.com/team",
            "mailto:a@example.org",
            "https://example.org/blog",
        ):
            self.assertEqual(rank(url, "example.org"), 99)


class BatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_domain_does_not_discard_neighbor(self):
        async def fake_crawl(browser, domain):
            if domain == "slow.org":
                raise TimeoutError("timeout")
            return {
                "domain": domain,
                "pages": [
                    {"url": "https://ok.org", "rows": ["help@ok.org"], "links": []}
                ],
                "errors": [],
            }

        with (
            TemporaryDirectory() as root,
            patch("main.async_playwright") as engine,
            patch("main.crawl", fake_crawl),
            patch("main.extract", side_effect=ConnectionError("offline")),
        ):
            engine.return_value.__aenter__.return_value.chromium.launch = AsyncMock()
            path = Path(root) / "result.json"
            await run(["slow.org", "ok.org"], path)
            failed, partial = json.loads(path.read_text())
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(partial["contacts"][0]["email"], "help@ok.org")
            self.assertEqual(partial["status"], "partial")
