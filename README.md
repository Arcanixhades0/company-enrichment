# Company enrichment

Give the CLI a list of company domains. It opens their public pages in Chromium and writes one JSON record per company. Each email and leadership entry links to the page where it appeared.

[View the sample run](output.json) for Postman, Supabase and Vapi.

## Run locally

Use Python 3.12 or newer and a running [Ollama](https://ollama.com/) installation. The sample uses Gemma 3 4B. The first run can take several minutes while the model loads.

```sh
python -m venv .venv
# Windows PowerShell
.venv\Scripts\Activate.ps1
# macOS or Linux: source .venv/bin/activate

python -m pip install -r requirements.txt
python -m playwright install chromium
ollama pull gemma3:4b
python main.py postman.com supabase.com vapi.ai -o results.json
```

If Ollama is offline, start it with `ollama serve` in a separate terminal. No API key is required. To change settings, copy `.env.example` to `.env`. Set `BROWSER_CHANNEL=chrome` to use installed Chrome, `MODEL` to select another local model with JSON schema support, or `OLLAMA_URL` to change the Ollama base URL.

Pass bare domains without paths. Omitting `-o` overwrites `output.json`. Use a different output path for each concurrent run.

## How the pipeline works

1. **[Discovery](crawl.py)**. Playwright renders the homepage and ranks links as each page loads. About, company and team pages take priority over pricing. Each domain gets seven page attempts and a separate browser context. If no press page was collected, the crawler also tries a Y Combinator company listing. It checks the listing for a link to the target domain before reading the active founders section.
2. **[Extraction](enrich.py)**. The browser collects links before stripping navigation, scripts, forms and other boilerplate. The model receives at most 6,000 characters of selected text with page URLs. Pydantic supplies the JSON schema and validates the response. The prompt treats website text as untrusted data.
3. **Verification**. A customer testimonial can contain a real CEO's name and still be the wrong lead. Leadership matches therefore require a company, team, press or directory page with the name and title near each other. Explicit name and title pairs also work without the model. Email matches must use the target domain. A personal LinkedIn URL must appear on the page and contain all parts of the name in its slug.
4. **[Batch execution](main.py)**. Up to three companies browse concurrently. Local inference runs one request at a time to limit memory use. The CLI replaces the output file after each company finishes and keeps records in input order.

## Navigation and missing profiles

The LangGraph state in [crawl.py](crawl.py) holds the queue, attempted URLs, evidence and errors for one domain. After each visit the graph can follow a newly discovered link, consult the founder directory or finish. The seven-attempt limit and visited URL list bound cycles. Routing uses explicit rules, so navigation itself consumes no model tokens.

[Profile search](profiles.py) runs only for people without a LinkedIn link, up to five per company. By default it sends the person's name and company name to Bing through Playwright. Set `SEARCH_PROVIDER=off` to disable these queries. To use Tavily instead, set `SEARCH_PROVIDER=tavily` and put your own `TAVILY_API_KEY` in the untracked `.env` file.

The search must return a unique LinkedIn personal profile with both the full name and company in the result text. The program reads search snippets without signing in to LinkedIn. Review `profile_search` for matched, unconfirmed or unavailable lookups. A missing link stays null. A search error stops additional queries for that company and leaves the core extraction status unchanged. Search results are evidence for review, not proof of identity.

## Usage and cost

[usage.py](usage.py) reports Ollama's prompt and completion counts, their sum and estimated USD costs per domain. The default rates assume local inference and Bing browser queries. Set `INPUT_USD_PER_MILLION` and `OUTPUT_USD_PER_MILLION` for a metered endpoint. Each count is multiplied by its rate and divided by one million. Set `TAVILY_USD_PER_SEARCH` to your effective price per basic query. Without it, a Tavily lookup leaves search and total costs null. The estimate counts attempted searches, including failed requests. It excludes hardware and electricity.

## Reading the output

An `ok` record completed without a reported error. A `partial` record retains available fields after a page or model failure. A `failed` record has no usable pages. Check `errors` for details. The crawler retries HTTP 429, 502 and 503 once. It skips blocked pages and does not try to bypass challenges.

The confidence score measures **field coverage**. A validated summary and audience add 0.4, multiple pages add 0.1, any email adds 0.2, any leader adds 0.2 and any matched LinkedIn profile adds 0.1. A score of 1.0 does not guarantee accuracy. Token counts come from Ollama. Local inference has no per-token API fee. Hardware costs are excluded.

## Limits and tests

The discovery rules favour English page names. Directory slugs can differ from domain names, and some people use unrelated profile handles. Missing links stay null. Public inboxes include legal and support addresses, so review their purpose before outreach. Summaries and audience descriptions are model interpretations. Use trusted public domains only. The CLI is designed for local use and does not isolate untrusted network destinations.

Run `python -m unittest -v` for offline tests of schema validation, source matching, domain boundaries and failure isolation. To check a live run, open the linked sources and compare the names and titles. Page content and model wording can change between runs.
