"""
DeepScrape — a small, powerful deep-crawling web scraper with a browser UI.

Run:
    pip install flask requests beautifulsoup4 --break-system-packages
    python app.py
Then open http://localhost:5000
"""

import json
import queue
import threading

from flask import Flask, Response, render_template, request, jsonify

from scraper import DeepScraper

app = Flask(__name__)

# in-memory job store: {job_id: {"events": Queue, "result": dict|None, "done": bool}}
JOBS = {}
_job_counter = 0
_job_lock = threading.Lock()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/scrape", methods=["POST"])
def start_scrape():
    global _job_counter
    payload = request.get_json(force=True)

    url = (payload.get("url") or "").strip()
    if not url:
        return jsonify({"error": "A URL is required."}), 400
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    max_depth = int(payload.get("max_depth", 2))
    max_pages = int(payload.get("max_pages", 50))
    same_domain_only = bool(payload.get("same_domain_only", True))
    respect_robots = bool(payload.get("respect_robots", True))
    delay = float(payload.get("delay", 0.3))
    max_workers = int(payload.get("max_workers", 6))
    extract_options = payload.get(
        "extract_options",
        {
            "text": True,
            "links": True,
            "images": True,
            "tables": True,
            "contacts": True,
            "structured_data": True,
        },
    )

    # sane hard caps so nobody accidentally crawls the entire internet
    max_depth = max(0, min(max_depth, 6))
    max_pages = max(1, min(max_pages, 500))
    max_workers = max(1, min(max_workers, 12))

    with _job_lock:
        _job_counter += 1
        job_id = str(_job_counter)

    event_q = queue.Queue()
    JOBS[job_id] = {"events": event_q, "result": None, "done": False}

    def on_progress(event):
        event_q.put(event)

    def run():
        scraper = DeepScraper(
            start_url=url,
            max_depth=max_depth,
            max_pages=max_pages,
            same_domain_only=same_domain_only,
            respect_robots=respect_robots,
            delay=delay,
            max_workers=max_workers,
            extract_options=extract_options,
            progress_cb=on_progress,
        )
        try:
            results, errors, stats = scraper.crawl()
            JOBS[job_id]["result"] = {
                "pages": results,
                "errors": errors,
                "stats": stats,
            }
        except Exception as e:
            JOBS[job_id]["result"] = {"pages": [], "errors": [{"error": str(e)}], "stats": {}}
        finally:
            JOBS[job_id]["done"] = True
            event_q.put({"type": "__done__"})

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"job_id": job_id})


@app.route("/api/stream/<job_id>")
def stream(job_id):
    job = JOBS.get(job_id)
    if job is None:
        return Response("job not found", status=404)

    def gen():
        q = job["events"]
        while True:
            event = q.get()
            if event.get("type") == "__done__":
                yield f"event: done\ndata: {json.dumps(job['result'])}\n\n"
                break
            yield f"data: {json.dumps(event)}\n\n"

    return Response(gen(), mimetype="text/event-stream")


if __name__ == "__main__":
    app.run(debug=True, port=5000, threaded=True)
