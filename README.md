# DeepScrape

A small web app with a big crawler behind it. Point it at a URL, set how deep
you want it to go, and it recursively follows links across the site — pulling
titles, headings, body text, links, images, tables, emails/phone numbers, and
JSON-LD structured data from every page along the way. Progress streams live
into the browser as a sonar-style depth gauge while the crawl runs.

## Setup

```bash
pip install -r requirements.txt --break-system-packages
python app.py
```

Then open **http://localhost:5000**.

## How it works

- **`scraper.py`** — `DeepScraper` class. Does a breadth-first crawl starting
  from your URL, one "depth tier" of pages at a time, fetching several pages
  concurrently per tier. Each page is parsed with BeautifulSoup and mined for:
  - `title`, `meta description`
  - `h1`–`h3` headings and all paragraph text (+ word count)
  - every link, marked internal/external
  - every image with its `alt` text
  - every `<table>`, converted into row arrays
  - emails and phone numbers found in the page's text
  - any `<script type="application/ld+json">` structured data
- **`app.py`** — Flask server. Kicks off a crawl in a background thread and
  streams progress events to the browser over Server-Sent Events, so you see
  pages arrive in real time instead of waiting on one big blocking request.
- **`templates/index.html`** — the UI. Set your crawl depth, page cap,
  concurrency, and which data types to extract; watch it run; expand any page
  to inspect what was pulled; export everything as JSON or CSV.

## Controls that matter

| Setting | What it does |
|---|---|
| Crawl depth | How many link-hops from the start page to follow (0 = just that one page) |
| Max pages | Hard cap so a crawl can't run away on you |
| Concurrency | How many pages are fetched in parallel per depth tier |
| Stay on same domain | Keeps the crawl from wandering off-site |
| Respect robots.txt | Honors the site's crawl rules (on by default — leave it on) |

## Being a good citizen while scraping

- Leave **respect robots.txt** on unless you have a specific reason not to.
- Keep concurrency and depth reasonable for the site you're targeting —
  hammering a small site with dozens of parallel requests is a good way to
  get your IP blocked, or worse, to knock something over.
- Only scrape data you have the right to collect, and check a site's terms of
  service before crawling it at scale.
- This tool fetches whatever HTML a normal browser would load; it does not
  execute JavaScript, so heavily JS-rendered sites (SPAs that fetch content
  client-side) may return thinner results.

## Extending it

- Swap in `httpx`/`asyncio` in `scraper.py` if you want higher concurrency
  than threads comfortably give you.
- Add a Playwright-based fetch path for JS-rendered pages.
- Add a `Referer`-aware delay-per-domain instead of a global delay, if you
  crawl multiple domains at once.
