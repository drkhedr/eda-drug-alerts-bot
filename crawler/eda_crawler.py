#!/usr/bin/env python3
"""Get the latest drug recall and fraud notices from the Egyptian Drug Authority.

  python eda_crawler.py                 # the 20 latest, with PDFs and details, newest first
  python eda_crawler.py --latest 50
  python eda_crawler.py --all           # every year
  python eda_crawler.py --new           # only notices not seen by an earlier --new run

From Python: fetch_listing() -> current notices; add_details(fetcher, record, out) -> one
notice's PDF and contents; NoticeTracker -> what is new since the last check.
"""
import argparse, csv, hashlib, json, logging, re, sys, time
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font

from notice_details import DETAIL_FIELDS, read_notice

START_URL = ("https://edaegypt.gov.eg/ar/التوعية/منشورات-السحب-والغش-الدوائي-خطابات-التوعية/"
             "منشورات-دورية-للسحب-والغش-التجاري/")
SECTION = "منشورات-دورية-للسحب-والغش-التجاري"
USER_AGENT = "eda-circulars-crawler/1.0"
FILE_EXT = re.compile(r"\.(pdf|docx?|xlsx?|jpe?g|png|zip)$", re.I)
LIST_FIELDS = ["id", "year", "number", "type", "type_en", "title", "recall_class", "file_url", "page_url"]
FIELDS = LIST_FIELDS + ["local_file", "sha256", "status"] + [f for f in DETAIL_FIELDS if f != "recall_class"]
DEFAULT_LATEST = 20
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
log = logging.getLogger("eda")


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


class Fetcher:
    """Sequential requests, a pause between each, robots.txt respected."""

    def __init__(self, delay):
        self.delay, self.last = delay, 0.0
        self.s = requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT
        self.robots = {}

    def _get(self, url):
        for attempt in range(4):
            time.sleep(max(0, self.last + self.delay - time.monotonic()))
            try:
                r = self.s.get(url, timeout=60)
                self.last = time.monotonic()
                if r.status_code not in (429, 500, 502, 503, 504):
                    return r
                problem = f"HTTP {r.status_code}"
                wait = r.headers.get("Retry-After", "")
                wait = int(wait) if wait.isdigit() else 5 * 2 ** attempt
            except (requests.ConnectionError, requests.Timeout) as e:
                self.last = time.monotonic()
                problem, wait = type(e).__name__, 5 * 2 ** attempt
            if attempt < 3:
                log.warning("%s on %s, retrying in %ss", problem, unquote(url), wait)
                time.sleep(min(wait, 120))
        raise RuntimeError(f"{problem} after 4 attempts")

    def get(self, url):
        p = urlsplit(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self.robots:
            rp = RobotFileParser()
            r = self._get(origin + "/robots.txt")
            # No robots.txt (4xx) means no restrictions.
            rp.parse(r.text.splitlines() if r.ok else [])
            self.robots[origin] = rp
        if not self.robots[origin].can_fetch(USER_AGENT, url):
            raise RuntimeError("disallowed by robots.txt")
        r = self._get(url)
        r.raise_for_status()
        return r


def year_pages(html, base):
    """{year: url} for this section only (the sidebar also lists other sections).

    Links are recognised by their text, because the site files newer years under a
    different path that redirects back to this section.
    """
    out = {}
    for a in BeautifulSoup(html, "lxml").select("a[href]"):
        m = re.fullmatch(r"المنشورات الدورية لسنة (20\d\d)", clean(a.get_text(" ")).translate(DIGITS))
        url = urljoin(base, a["href"].strip())
        parts = [s for s in unquote(urlsplit(url).path).split("/") if s]
        if not m and len(parts) > 1 and parts[-2] == SECTION:
            m = re.fullmatch(r"(20\d\d)", parts[-1])
        if m and urlsplit(url).netloc == urlsplit(base).netloc:
            out.setdefault(int(m[1]), url)
    return out


NUMBER = re.compile(r"رقم\s*\(?\s*(\d+)")
TYPE = re.compile(r"سحب|غش")
CLASS = re.compile(r"(I{1,3}|[123]|[-–—])?", re.I)


def find_columns(body):
    """Locate columns by content: header wording changes by year, and 2023's are swapped."""
    width = len(body[0])
    share = lambda i, test: sum(bool(test(r[i])) for r in body) / len(body)
    left, cols = set(range(width)), {}
    for name, test in (("number", NUMBER.search), ("type", lambda t: len(t) < 30 and TYPE.search(t)),
                       ("recall_class", lambda t: CLASS.fullmatch(t))):
        best = max(left, key=lambda i: share(i, test), default=None)
        if best is not None and share(best, test) >= 0.6:
            cols[name] = best
            left.discard(best)
    if "number" in cols and "type" in cols and len(left) == 1:
        cols["title"] = left.pop()
        return cols
    return None


def parse_listing(html, page_url, year):
    """One record per circular, plus a list of anything that could not be read."""
    rows, problems = [], []
    for table in BeautifulSoup(html, "lxml").find_all("table"):
        body = []
        for tr in table.find_all("tr"):
            texts = [clean(c.get_text(" ")).translate(DIGITS) for c in tr.find_all(["td", "th"])]
            links = [urljoin(page_url, a["href"].strip()) for a in tr.select("a[href]")]
            links = list(dict.fromkeys(u for u in links if FILE_EXT.search(urlsplit(u).path)))
            if links or any(NUMBER.search(t) for t in texts):
                body.append((texts, links))
        if not body:
            continue
        width = max(set(map(len, (t for t, _ in body))), key=[len(t) for t, _ in body].count)
        good = [(t, l) for t, l in body if len(t) == width]
        problems += [f"{year}: row with {len(t)} cells skipped: {t}" for t, _ in body if len(t) != width]
        cols = find_columns([t for t, _ in good])
        if cols is None:
            problems.append(f"{year}: a table of {len(good)} rows has unfamiliar columns: {good[0][0]}")
            continue
        for texts, links in good:
            m = NUMBER.search(texts[cols["number"]])
            if not m:
                problems.append(f"{year}: no circular number in {texts}")
            recall_class = texts[cols["recall_class"]] if "recall_class" in cols else ""
            for url in links or [""]:
                kind = texts[cols["type"]]
                rows.append({"id": f"{year}-{m[1]}" if m else url, "year": year,
                             "number": int(m[1]) if m else None, "type": kind,
                             "type_en": "Recall" if "سحب" in kind else "Commercial fraud", "title": texts[cols["title"]],
                             "recall_class": "" if recall_class in "-–—" else recall_class,
                             "file_url": url, "page_url": page_url})
    return rows, problems


def local_path(url, year):
    parts = [p for p in unquote(urlsplit(url).path).split("/") if p]
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", parts[-1])
    stem, dot, ext = name.rpartition(".")
    # Arabic is 2 bytes per letter and file systems cap names at 255 bytes.
    stem = stem.encode()[:160].decode(errors="ignore")
    media_id = re.sub(r"\W", "_", parts[-2]) if len(parts) > 1 else "file"
    return f"files/{year}/{media_id}_{stem}{dot}{ext}"


def fetch_listing(fetcher=None, min_count=None, save_html=None):
    """Current notices, newest first -> (records, problems).

    With min_count, stops after enough years, but always reads the two newest, because a
    late notice can still be added to last year's page in January.
    """
    fetcher = fetcher or Fetcher(2.0)
    records, problems = [], []

    def page(url, name):
        r = fetcher.get(url)
        if save_html:
            save_html.mkdir(parents=True, exist_ok=True)
            (save_html / f"{name}.html").write_bytes(r.content)
        return r

    years = year_pages(page(START_URL, "index").content, START_URL)
    if not years:
        raise RuntimeError("No year pages found: the site layout has probably changed.")
    for i, year in enumerate(sorted(years, reverse=True)):
        if min_count is not None and i >= 2 and len(records) >= min_count:
            break
        try:
            r = page(years[year], year)
            rows, bad = parse_listing(r.content, r.url, year)
        except Exception as e:
            problems.append(f"{year} listing: {e}")
            continue
        problems += bad
        if not rows:
            problems.append(f"{year}: page loaded but no circulars were recognised")
        log.info("%s: %d circulars", year, len(rows))
        records += rows
    records.sort(key=lambda r: (r["year"], r["number"] or 0), reverse=True)
    return records, problems


def add_details(fetcher, rec, out):
    """Download the notice's PDF (once) and add its contents to the record."""
    rec["local_file"] = local_path(rec["file_url"], rec["year"])
    path = Path(out) / rec["local_file"]
    if not (path.exists() and path.stat().st_size):
        body = fetcher.get(rec["file_url"]).content
        if path.suffix.lower() == ".pdf" and b"%PDF" not in body[:1024]:
            raise RuntimeError("response is not a PDF")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(body)
        tmp.replace(path)
    data = path.read_bytes()
    rec.update(sha256=hashlib.sha256(data).hexdigest(), status="downloaded")
    if path.suffix.lower() == ".pdf":
        details = read_notice(data)
        details["recall_class"] = rec["recall_class"] or details["recall_class"]
        rec.update(details)
        rec["status"] = "details read" if details["reliable"] else "text only" if details["text"] else "no readable text"
    return rec


class NoticeTracker:
    """Remembers which notices were already handled, in OUT/seen.json.

    The first check records everything on the site as seen, so nobody is flooded with old
    notices. Call mark() only after a notice was dealt with: one that fails is offered again.
    A notice whose PDF link changes on the site is offered again with "updated": True.
    """

    def __init__(self, out):
        self.path = Path(out) / "seen.json"
        self.seen = json.loads(self.path.read_text("utf-8")) if self.path.exists() else None

    def unseen(self, records):
        if self.seen is None:
            self.seen = {}
            self.mark(records)
            return []
        return [dict(r, updated=r["id"] in self.seen) for r in reversed(records)
                if self.seen.get(r["id"]) != r["file_url"]]

    def mark(self, records):
        self.seen.update({r["id"]: r["file_url"] for r in records})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".part")
        tmp.write_text(json.dumps(self.seen, ensure_ascii=False, indent=0), "utf-8")
        tmp.replace(self.path)


def save(records, out, name):
    (out / f"{name}.json").write_text(json.dumps(records, ensure_ascii=False, indent=1), "utf-8")
    # utf-8-sig so Excel opens the Arabic correctly
    with open(out / f"{name}.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(records)
    wb = Workbook()
    ws = wb.active
    ws.title = "Notices"
    ws.append(FIELDS)
    wide = {"title", "product", "company", "batch_numbers", "reason", "actions", "consumer_advice", "text"}
    for r in records:
        ws.append([ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v
                   for v in (r.get(k, "") for k in FIELDS)])
        for k in ("file_url", "photo_url"):
            if r.get(k):
                c = ws.cell(ws.max_row, FIELDS.index(k) + 1)
                c.hyperlink, c.style = r[k], "Hyperlink"
    for i, k in enumerate(FIELDS, 1):
        ws.cell(1, i).font = Font(bold=True)
        ws.column_dimensions[ws.cell(1, i).column_letter].width = 40 if k in wide else 16
        for row in range(1, ws.max_row + 1):
            ws.cell(row, i).alignment = Alignment(vertical="top", wrap_text=k in wide and k != "text")
    ws.freeze_panes, ws.auto_filter.ref = "A2", ws.dimensions
    wb.save(out / f"{name}.xlsx")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=Path("output"))
    which = ap.add_mutually_exclusive_group()
    which.add_argument("--latest", type=int, default=DEFAULT_LATEST, metavar="N")
    which.add_argument("--all", action="store_true")
    which.add_argument("--new", action="store_true")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between requests (default 2)")
    ap.add_argument("--no-files", action="store_true", help="listing only")
    ap.add_argument("--save-html", action="store_true", help="keep the raw pages in OUT/html")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    a.out.mkdir(parents=True, exist_ok=True)
    f = Fetcher(a.delay)
    tracker = NoticeTracker(a.out) if a.new else None
    # The very first --new run reads every year, to know all that is already published.
    everything = a.all or (a.new and tracker.seen is None)
    records, failures = fetch_listing(f, None if everything else a.latest, a.out / "html" if a.save_html else None)
    if a.new:
        if tracker.seen is None and failures:
            sys.exit("First check incomplete, nothing recorded: " + "; ".join(failures))
        first = tracker.seen is None
        records = tracker.unseen(records)
        if first:
            log.info("First check: %d existing notices recorded as already seen", len(tracker.seen))
    elif not a.all:
        records = records[:a.latest]
    done = []
    for i, r in enumerate(records, 1):
        r["status"] = "listed" if r["file_url"] else "no file on site"
        if r["file_url"] and not a.no_files:
            try:
                add_details(f, r, a.out)
            except Exception as e:
                r["status"] = "failed"
                failures.append(f"{r['id']} {r['title']}: {e} ({r['file_url']})")
                continue
            if i % 25 == 0:
                log.info("files %d/%d", i, len(records))
        done.append(r)
    save(records, a.out, "new" if a.new else "all" if a.all else "latest")
    if a.new:
        tracker.mark(done)
    log.info("Done: %d notices, %d problems", len(records), len(failures))
    for x in failures:
        log.error(x)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
