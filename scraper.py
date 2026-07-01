"""
DeepScrape crawler engine.

A breadth-first web crawler that walks a site to an arbitrary depth,
respects robots.txt, and extracts structured data from every page it visits:
titles, meta tags, headings, body text, links, images, tables,
emails/phone numbers, and JSON-LD structured data.
"""

import re
import json
import time
import queue
import threading
from collections import deque
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; DeepScrapeBot/1.0; "
        "+https://example.com/bot) DeepScrape/1.0"
    )
}

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"(?:(?:\+?\d{1,3}[\s.\-]?)?(?:\(?\d{2,4}\)?[\s.\-]?){2,4}\d{2,4})")


class RobotsCache:
    """Caches robots.txt parsers per domain so we don't refetch constantly."""

    def __init__(self, user_agent):
        self.user_agent = user_agent
        self._cache = {}
        self._lock = threading.Lock()

    def allowed(self, url):
        parsed = urlparse(url)
        root = f"{parsed.scheme}://{parsed.netloc}"
        with self._lock:
            rp = self._cache.get(root)
            if rp is None:
                rp = RobotFileParser()
                rp.set_url(urljoin(root, "/robots.txt"))
                try:
                    rp.read()
                except Exception:
                    rp = None  # if robots.txt can't be fetched, don't block
                self._cache[root] = rp
        if rp is None:
            return True
        try:
            return rp.can_fetch(self.user_agent, url)
        except Exception:
            return True


class DeepScraper:
    """
    Breadth-first crawler.

    Params
    ------
    start_url        : seed URL
    max_depth         : how many link-hops deep to go (0 = just the start page)
    max_pages         : hard cap on total pages fetched
    same_domain_only  : restrict crawl to the seed's registered domain
    respect_robots    : honor robots.txt disallow rules
    delay             : seconds to wait between requests (politeness)
    timeout           : per-request timeout in seconds
    max_workers       : number of concurrent fetch threads
    extract_options   : dict of booleans toggling which data types to pull
    progress_cb       : optional callable(event: dict) called on every page
                        processed / skipped / errored, for live progress feed
    """

    def __init__(
        self,
        start_url,
        max_depth=2,
        max_pages=50,
        same_domain_only=True,
        respect_robots=True,
        delay=0.3,
        timeout=10,
        max_workers=6,
        extract_options=None,
        progress_cb=None,
    ):
        self.start_url = start_url
        self.max_depth = max_depth
        self.max_pages = max_pages
        self.same_domain_only = same_domain_only
        self.respect_robots = respect_robots
        self.delay = delay
        self.timeout = timeout
        self.max_workers = max(1, max_workers)
        self.extract_options = extract_options or {
            "text": True,
            "links": True,
            "images": True,
            "tables": True,
            "contacts": True,
            "structured_data": True,
        }
        self.progress_cb = progress_cb

        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)
        self.robots = RobotsCache(DEFAULT_HEADERS["User-Agent"])

        self.seed_domain = urlparse(start_url).netloc
        self.visited = set()
        self.results = []
        self.errors = []
        self._lock = threading.Lock()

    # ---------- helpers ----------

    def _normalize(self, url):
        url, _ = urldefrag(url)  # strip #fragments
        return url.rstrip("/") if url.count("/") > 2 else url

    def _in_scope(self, url):
        if not self.same_domain_only:
            return True
        return urlparse(url).netloc == self.seed_domain

    def _emit(self, event):
        if self.progress_cb:
            try:
                self.progress_cb(event)
            except Exception:
                pass

    # ---------- extraction ----------

    def _extract(self, url, html, status_code, elapsed):
        soup = BeautifulSoup(html, "html.parser")
        opts = self.extract_options
        page = {
            "url": url,
            "status_code": status_code,
            "elapsed_ms": round(elapsed * 1000),
        }

        title_tag = soup.find("title")
        page["title"] = title_tag.get_text(strip=True) if title_tag else None

        meta_desc = soup.find("meta", attrs={"name": "description"})
        page["meta_description"] = (
            meta_desc.get("content", "").strip() if meta_desc else None
        )

        if opts.get("text"):
            page["headings"] = {
                f"h{i}": [h.get_text(strip=True) for h in soup.find_all(f"h{i}")]
                for i in range(1, 4)
                if soup.find_all(f"h{i}")
            }
            paragraphs = [
                p.get_text(strip=True)
                for p in soup.find_all("p")
                if p.get_text(strip=True)
            ]
            page["paragraphs"] = paragraphs
            page["word_count"] = sum(len(p.split()) for p in paragraphs)

        links_found = []
        if opts.get("links") or True:  # always needed for crawl traversal
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if not href or href.startswith(("javascript:", "mailto:", "tel:")):
                    continue
                absolute = urljoin(url, href)
                links_found.append(
                    {
                        "url": self._normalize(absolute),
                        "text": a.get_text(strip=True)[:200],
                        "internal": urlparse(absolute).netloc == self.seed_domain,
                    }
                )
            if opts.get("links"):
                page["links"] = links_found

        if opts.get("images"):
            images = []
            for img in soup.find_all("img"):
                src = img.get("src") or img.get("data-src")
                if not src:
                    continue
                images.append(
                    {
                        "src": urljoin(url, src),
                        "alt": img.get("alt", "").strip(),
                    }
                )
            page["images"] = images

        if opts.get("tables"):
            tables = []
            for table in soup.find_all("table"):
                rows = []
                for tr in table.find_all("tr"):
                    cells = [
                        c.get_text(strip=True) for c in tr.find_all(["td", "th"])
                    ]
                    if cells:
                        rows.append(cells)
                if rows:
                    tables.append(rows)
            page["tables"] = tables

        if opts.get("contacts"):
            text_blob = soup.get_text(" ")
            emails = sorted(set(EMAIL_RE.findall(text_blob)))
            # phone regex is noisy; filter to plausible lengths
            raw_phones = PHONE_RE.findall(text_blob)
            phones = sorted(
                {
                    p.strip()
                    for p in raw_phones
                    if 7 <= len(re.sub(r"\D", "", p)) <= 15
                }
            )
            page["emails"] = emails
            page["phones"] = phones

        if opts.get("structured_data"):
            ld_json = []
            for script in soup.find_all("script", type="application/ld+json"):
                try:
                    ld_json.append(json.loads(script.string))
                except Exception:
                    continue
            page["structured_data"] = ld_json

        return page, links_found

    # ---------- crawl ----------

    def _fetch(self, url):
        start = time.time()
        resp = self.session.get(url, timeout=self.timeout, allow_redirects=True)
        elapsed = time.time() - start
        return resp, elapsed

    def crawl(self):
        """Run the BFS crawl synchronously. Returns (results, errors, stats)."""
        start_url = self._normalize(self.start_url)
        frontier = deque([(start_url, 0)])
        queued = {start_url}
        pages_done = 0

        while frontier and pages_done < self.max_pages:
            # pop a batch up to max_workers wide, all sharing the same depth tier
            batch = []
            while frontier and len(batch) < self.max_workers and pages_done + len(batch) < self.max_pages:
                batch.append(frontier.popleft())

            threads = []
            batch_links = [None] * len(batch)

            def worker(i, url, depth):
                self._process_one(url, depth, batch_links, i)

            for i, (url, depth) in enumerate(batch):
                t = threading.Thread(target=worker, args=(i, url, depth))
                threads.append(t)
                t.start()
                time.sleep(self.delay / max(1, self.max_workers))

            for t in threads:
                t.join()

            pages_done += len(batch)

            # enqueue newly discovered links for the next depth tier
            for idx, (url, depth) in enumerate(batch):
                if depth >= self.max_depth:
                    continue
                links = batch_links[idx] or []
                for link in links:
                    nurl = link["url"]
                    if (
                        nurl not in queued
                        and nurl not in self.visited
                        and self._in_scope(nurl)
                        and self._looks_like_page(nurl)
                    ):
                        queued.add(nurl)
                        frontier.append((nurl, depth + 1))

        stats = {
            "pages_crawled": len(self.results),
            "pages_failed": len(self.errors),
            "max_depth_reached": max((r.get("_depth", 0) for r in self.results), default=0),
        }
        return self.results, self.errors, stats

    def _looks_like_page(self, url):
        skip_ext = (
            ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".svg", ".css", ".js",
            ".zip", ".mp4", ".mp3", ".ico", ".woff", ".woff2", ".webp", ".xml",
        )
        path = urlparse(url).path.lower()
        return not path.endswith(skip_ext)

    def _process_one(self, url, depth, batch_links, idx):
        with self._lock:
            if url in self.visited:
                return
            self.visited.add(url)

        if self.respect_robots and not self.robots.allowed(url):
            self._emit({"type": "skipped", "url": url, "reason": "robots.txt"})
            return

        try:
            resp, elapsed = self._fetch(url)
            content_type = resp.headers.get("Content-Type", "")
            if "text/html" not in content_type:
                self._emit({"type": "skipped", "url": url, "reason": "non-html"})
                return

            page, links = self._extract(url, resp.text, resp.status_code, elapsed)
            page["_depth"] = depth
            with self._lock:
                self.results.append(page)
            batch_links[idx] = links
            self._emit(
                {
                    "type": "page",
                    "url": url,
                    "depth": depth,
                    "status_code": resp.status_code,
                    "title": page.get("title"),
                }
            )
        except Exception as e:
            with self._lock:
                self.errors.append({"url": url, "error": str(e)})
            self._emit({"type": "error", "url": url, "error": str(e)})
