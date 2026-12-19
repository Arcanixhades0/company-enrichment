import base64
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from langgraph.graph import END
from playwright.async_api import Error

from crawl import navigation, route
from profiles import fill_profiles, match_profile, profile_url, tavily
from usage import account


class CostTests(unittest.TestCase):
    @patch.dict(os.environ, clear=True)
    def test_free_local_run(self):
        usage = account(
            {"input_tokens": 800, "output_tokens": 100}, [{"provider": "bing"}]
        )
        self.assertEqual(usage["total_tokens"], 900)
        self.assertEqual(usage["total_cost_usd"], 0)

    @patch.dict(
        os.environ,
        INPUT_USD_PER_MILLION="1",
        OUTPUT_USD_PER_MILLION="3",
        TAVILY_USD_PER_SEARCH="0.01",
    )
    def test_paid_estimate(self):
        usage = account(
            {"input_tokens": 1000, "output_tokens": 500}, [{"provider": "tavily"}] * 2
        )
        self.assertEqual(usage["api_cost_usd"], 0.0025)
        self.assertEqual(usage["total_cost_usd"], 0.0225)

    @patch.dict(os.environ, clear=True)
    def test_missing_search_rate_is_unknown(self):
        self.assertIsNone(account({}, [{"provider": "tavily"}])["total_cost_usd"])

    @patch.dict(os.environ, INPUT_USD_PER_MILLION="-1")
    def test_invalid_rates(self):
        with self.assertRaises(ValueError):
            account({}, [])


PROFILE = "https://www.linkedin.com/in/sam-lee"
HIT = {"url": PROFILE, "text": "Sam Lee - CEO at Example"}


class ProfileTests(unittest.TestCase):
    def test_bing_tracking_link(self):
        token = base64.urlsafe_b64encode((PROFILE + "?ref=test").encode()).decode()
        self.assertEqual(profile_url("https://www.bing.com/ck/a?u=a1" + token), PROFILE)

    def test_rejects_lookalikes(self):
        for url in [
            "https://linkedin.com.fake.org/in/sam",
            "https://linkedin.com/company/sam",
            "https://fake.org/?next=" + PROFILE,
            "javascript:alert(1)",
        ]:
            self.assertIsNone(profile_url(url))

    def test_name_and_company_must_match(self):
        self.assertEqual(match_profile("Sam Lee", "example", [HIT, HIT]), PROFILE)
        for text in ["Sam Leeman at Example", "Sam Lee at Examples", "Sam Lee"]:
            self.assertIsNone(
                match_profile("Sam Lee", "example", [dict(HIT, text=text)])
            )

    def test_ambiguous_names(self):
        self.assertIsNone(
            match_profile("Sam Lee", "example", [HIT, dict(HIT, url=PROFILE + "2")])
        )


class SearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.record = {
            "domain": "example.org",
            "leadership": [
                {"name": "A Lee", "linkedin": PROFILE + "1"},
                {"name": "Sam Lee", "linkedin": None},
            ],
        }

    @patch.dict(os.environ, SEARCH_PROVIDER="bing")
    @patch("profiles.bing", return_value=[HIT])
    async def test_only_missing_profiles_trigger_search(self, search):
        await fill_profiles(None, self.record)
        search.assert_awaited_once()
        self.assertEqual(self.record["leadership"][1]["linkedin"], PROFILE)
        self.assertEqual(self.record["profile_search"][0]["status"], "matched")

    @patch.dict(os.environ, SEARCH_PROVIDER="bing")
    @patch("profiles.bing", side_effect=Error("challenge"))
    async def test_search_failure_does_not_lose_person(self, search):
        await fill_profiles(None, self.record)
        self.assertIsNone(self.record["leadership"][1]["linkedin"])
        self.assertEqual(self.record["profile_search"][0]["status"], "unavailable")

    @patch.dict(os.environ, TAVILY_API_KEY="fixture")
    async def test_tavily_response(self):
        response = httpx.Response(
            200,
            request=httpx.Request("POST", "https://api.tavily.com/search"),
            json={
                "results": [
                    {"title": "Sam Lee", "content": "CEO at Example", "url": PROFILE}
                ]
            },
        )
        with patch("httpx.AsyncClient.post", return_value=response) as post:
            hits = await tavily("Sam Lee")
            self.assertEqual(
                post.call_args.kwargs["headers"]["Authorization"], "Bearer fixture"
            )
            self.assertEqual(match_profile("Sam Lee", "Example", hits), PROFILE)


class NavigationTests(unittest.IsolatedAsyncioTestCase):
    def test_routes(self):
        state = {"pages": [{"url": "https://example.org/"}], "queue": {}, "seen": []}
        self.assertEqual(route(state), "directory")
        state["queue"]["https://example.org/team"] = 1
        self.assertEqual(route(state), "visit")
        state["seen"] = ["url"] * 7
        state["pages"].append({"url": "https://example.org/press"})
        self.assertEqual(route(state), END)

    @patch("crawl.asyncio.sleep", new_callable=AsyncMock)
    async def test_graph_retries_then_follows_discovered_link(self, sleep):
        page = AsyncMock()
        home = "https://example.org/"
        page.url = home
        page.title.return_value = "Company"
        page.goto.side_effect = [
            Mock(status=429, ok=False),
            Mock(status=200, ok=True),
            Mock(status=404, ok=False),
            Mock(status=404, ok=False),
        ]
        page.evaluate.return_value = {
            "rows": ["Example"],
            "links": [
                [home + "team", "Team"],
                [home + "team", "Team"],
                ["https://other.org/team", "External"],
            ],
        }
        result = await navigation.ainvoke(
            {
                "domain": "example.org",
                "page": page,
                "pages": [],
                "queue": {home: -1},
                "errors": [],
                "seen": [],
            }
        )
        self.assertEqual(result["seen"], [home, home + "team"])
        self.assertEqual(page.goto.await_count, 4)
        self.assertIn("HTTP 404", result["errors"][0])
        self.assertEqual(len(result["pages"]), 1)
