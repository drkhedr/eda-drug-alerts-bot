"""Read the details inside a circular's PDF.

Since 2024 the notices are one-page tables: dark label cells on the right, values on the left.
The filled label cells give the exact row boundaries. Older layouts have no such table; for
those only `text` is returned, and scanned ones return no text at all.

read_notice(path_or_bytes) returns a dict with every key in DETAIL_FIELDS, all strings
except `reliable`. When a PDF's labels do not line up with its values (the EDA has issued such
files), the table fields are left empty and `reliable` is False: a batch number shown against
the wrong product is worse than none.
"""
import io
import re
import unicodedata

import pdfplumber

MONTHS = {m: i for i, names in enumerate([
    ("يناير",), ("فبراير",), ("مارس",), ("ابريل", "أبريل", "إبريل"), ("مايو",), ("يونيو", "يونيه"),
    ("يوليو", "يوليه"), ("اغسطس", "أغسطس"), ("سبتمبر",), ("اكتوبر", "أكتوبر"), ("نوفمبر",),
    ("ديسمبر",)], 1) for m in names}
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
# First match wins, so the narrower labels come first.
LABELS = [("other", r"[اإ]نتاج.*[اإ]نتهاء"),  # both dates in one cell: their order is unclear
          ("manufacture_date", r"تاريخ (ال)?[اإ]نتاج"), ("expiry_date", r"[اإ]نتهاء|الصلاحي"),
          ("batch_numbers", r"تشغيل|\bLOT\b"), ("reason", r"سبب"), ("actions", r"ال[اإ]جراء"),
          ("consumer_advice", r"نصائح"), ("recall_class", r"class|درجة|تصنيف"),
          ("registration_number", r"رقم (ال)?(تسجيل|[اإ]خطار)"),
          ("company", r"شرك|^تصنيع|^استيراد|المصنع|المنتج[ةه]|المستورد|الموزع"),
          ("product", r"اسم|المستحضر|الصنف|المستلزم")]
# Two of these in one label cell means the labels have slipped against the rows.
ROW_LABELS = [r"اسم (المستحضر|الصنف|المستلزم)", r"تشغيل", r"سبب", r"ال[اإ]جراء", r"نصائح"]
TABLE_FIELDS = [k for k, _ in LABELS]
DETAIL_FIELDS = ["reliable", "notice_month", "product", "company", "batch_numbers", "manufacture_date", "expiry_date",
                 "registration_number", "recall_class", "reason", "actions", "consumer_advice", "other", "photo_url", "text"]


def is_arabic(t):
    return any("\u0600" <= c <= "\u06ff" or "\ufb50" <= c <= "\ufeff" for c in t)


def line_text(chars):
    """Characters of one visual line -> text in reading order."""
    chars = sorted(chars, key=lambda c: (c["x0"] + c["x1"]) / 2)
    items, prev = [], None
    for c in chars:
        # A ligature such as لا is one glyph holding two letters, so it stays whole here.
        t = unicodedata.normalize("NFKC", c["text"]) if c["text"].strip() else " "
        if prev is not None and c["x0"] - prev["x1"] > 0.15 * c["size"]:
            items.append(" ")
        items.append(t)
        prev = c
    if not any(is_arabic(t) for t in items):
        return re.sub(r"\s+", " ", "".join(items)).strip()
    # Right to left, with runs of Latin letters and digits put back left to right.
    items.reverse()
    out, i = [], 0
    strong = lambda t: t.strip() and not is_arabic(t) and t[0].isalnum()
    while i < len(items):
        if strong(items[i]):
            j = end = i
            while j < len(items) and not is_arabic(items[j]):
                if strong(items[j]):
                    end = j
                j += 1
            out += reversed(items[i:end + 1])
            i = end + 1
        else:
            out.append(items[i])
            i += 1
    return re.sub(r"\s+", " ", "".join(out)).strip()


def block_text(chars):
    """Group characters into lines by vertical centre, then join top to bottom."""
    lines = []
    for c in sorted(chars, key=lambda c: (c["top"] + c["bottom"]) / 2):
        mid = (c["top"] + c["bottom"]) / 2
        if lines and mid - lines[-1][0] < 0.45 * c["size"]:
            lines[-1][1].append(c)
        else:
            lines.append((mid, [c]))
    return [t for t in (line_text(l) for _, l in lines) if t]


def inside(chars, x0, x1, top, bottom):
    return [c for c in chars if x0 <= (c["x0"] + c["x1"]) / 2 <= x1
            and top <= (c["top"] + c["bottom"]) / 2 < bottom]


def cell_values(page, chars, right, top, bottom):
    """The value side of a row; a notice covering several products splits it into columns."""
    mid = (top + bottom) / 2
    xs = sorted({round(e["x0"]) for e in page.edges if e["orientation"] == "v" and e["x0"] < right - 5
                 and e["top"] <= mid <= e["bottom"]})
    bounds = [0] + xs + [right]
    parts = [" ".join(block_text(inside(chars, a, b, top, bottom))) for a, b in zip(bounds, bounds[1:])]
    return [t for t in reversed(parts) if t]


def dark(color):
    if color is None:
        return False
    color = color if isinstance(color, (list, tuple)) else [color]
    return len(color) in (1, 3) and all(isinstance(v, (int, float)) for v in color) and sum(color) / len(color) < 0.45


def read_notice(source):
    out = dict.fromkeys(DETAIL_FIELDS, "")
    found, slipped = {}, False
    with pdfplumber.open(io.BytesIO(source) if isinstance(source, bytes) else source) as pdf:
        texts = []
        for n, page in enumerate(pdf.pages):
            page = page.dedupe_chars()
            chars = page.chars
            texts += block_text(chars)
            if n:
                continue
            w, h = page.width, page.height
            cells = sorted({(round(r["x0"]), round(r["top"]), round(r["x1"]), round(r["bottom"]))
                            for r in page.rects if r.get("fill") and dark(r.get("non_stroking_color"))
                            and r["x0"] > w * 0.4 and 0.12 * w < r["x1"] - r["x0"] < 0.55 * w
                            and 8 < r["bottom"] - r["top"] < h * 0.5}, key=lambda c: c[1])
            for x0, top, x1, bottom in cells:
                label = " ".join(block_text(inside(chars, x0, x1, top, bottom)))
                value = " | ".join(cell_values(page, chars, x0, top, bottom))
                if not value and not label:
                    continue
                if (not label or sum(bool(re.search(p, label)) for p in ROW_LABELS) > 1
                        or any(re.fullmatch(p, value) for p in ROW_LABELS)):
                    slipped = True
                key = next((k for k, p in LABELS if re.search(p, label, re.I)), None)
                if not value:
                    continue
                if key in (None, "other"):
                    key, value = "other", f"{label}: {value}"
                old = found.get(key, "")
                found[key] = f"{old}; {value}" if old and value not in old else value
            links = [a.get("uri") or "" for a in page.annots if a.get("uri")]
            out["photo_url"] = next((u for u in links if "/media/" in u), "")
        text = "\n".join(texts)
        names = "|".join(r"\s?".join(m) for m in MONTHS)
        m = re.search(r"(%s)\s*،?\s*(20\d\d)" % names, text.translate(DIGITS))
        if m:
            out["notice_month"] = f"{m[2]}-{MONTHS[re.sub(r"\s", "", m[1])]:02d}"
        out["text"] = text
    out["reliable"] = bool(found.get("product") and found.get("reason")) and not slipped
    if out["reliable"]:
        out.update(found)
    return out


if __name__ == "__main__":
    import json
    import sys
    for p in sys.argv[1:]:
        print(json.dumps(read_notice(p), ensure_ascii=False, indent=1))
