import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen
import feedparser
from google import genai
from google.genai import types

DEFAULT_SUPABASE_URL = "https://flbzoycmfrmzeuhiucje.supabase.co"


def clean_secret(name: str) -> str:
    return re.sub(r"\s+", "", os.environ.get(name, ""))


def clean_supabase_url() -> str:
    value = clean_secret("SUPABASE_URL")
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.netloc
            and not parsed.query
            and not parsed.fragment
        ):
            return value.rstrip("/")
    except (TypeError, ValueError):
        pass
    return DEFAULT_SUPABASE_URL


SUPABASE_URL = clean_supabase_url()
SUPABASE_SERVICE_KEY = clean_secret("SUPABASE_SERVICE_KEY")
SUPABASE_KEY_NAME = "SUPABASE_SERVICE_KEY"
if not SUPABASE_SERVICE_KEY:
    SUPABASE_SERVICE_KEY = clean_secret("SUPABASE_SECRET_KEY")
    SUPABASE_KEY_NAME = "SUPABASE_SECRET_KEY"
GEMINI_API_KEY = clean_secret("GEMINI_API_KEY")

if not SUPABASE_SERVICE_KEY:
    raise RuntimeError("Missing SUPABASE_SERVICE_KEY or SUPABASE_SECRET_KEY secret.")
if not GEMINI_API_KEY:
    raise RuntimeError("Missing GEMINI_API_KEY secret.")

print(f"Supabase URL: {SUPABASE_URL}")
print(f"{SUPABASE_KEY_NAME} length: {len(SUPABASE_SERVICE_KEY)}")
print(f"GEMINI_API_KEY length: {len(GEMINI_API_KEY)}")

FEEDS = [
    {
        "source_type": "REGULATOR",
        "regulator_or_outlet": "RBI Press Releases",
        "url": "https://www.rbi.org.in/pressreleases_rss.xml",
    },
    {
        "source_type": "REGULATOR",
        "regulator_or_outlet": "RBI Notifications",
        "url": "https://www.rbi.org.in/notifications_rss.xml",
    },
    {
        "source_type": "REGULATOR",
        "regulator_or_outlet": "SEBI",
        "url": "https://www.sebi.gov.in/sebirss.xml",
    },
    {
        "source_type": "GOVT",
        "regulator_or_outlet": "PIB Finance",
        "url": "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3",
    },
    {
        "source_type": "NEWS",
        "regulator_or_outlet": "ET Banking & Finance",
        "url": "https://economictimes.indiatimes.com/industry/banking/finance/rssfeeds/13358259.cms",
    },
]

MAX_ITEMS_PER_FEED = 3

SYSTEM_PROMPT = """You are an Indian banking, regulatory, and exam-prep analyst.
Given a news/circular title, link, and summary snippet, return ONLY valid JSON with keys:
- "ai_summary": array of 2 to 3 short, neutral bullet strings
- "key_figures": short string of key numbers, rates, dates, or limits (or "None mentioned")
- "exam_takeaway": 1 concise sentence on why it matters for banking exams/interviews or compliance
- "tags": array of up to 3 short tags (e.g. ["RBI", "Credit", "Policy"])
"""


def supabase_request(method: str, path: str, payload: dict | None = None):
    url = f"{SUPABASE_URL}{path}"
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
    }
    if method == "POST":
        headers["Prefer"] = "resolution=ignore-duplicates,return=minimal"

    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else None


def already_exists(source_url: str) -> bool:
    clean_link = re.sub(r"\s+", "", source_url)
    encoded_url = quote(clean_link, safe="")
    rows = supabase_request(
        "GET",
        f"/rest/v1/circulars?select=id&source_url=eq.{encoded_url}&limit=1",
    )
    return bool(rows)


def fetch_feed(url: str):
    clean_url = re.sub(r"\s+", "", url)
    req = Request(
        clean_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        },
    )
    with urlopen(req, timeout=25) as resp:
        xml_bytes = resp.read()
    return feedparser.parse(xml_bytes)


def summarize_with_gemini(ai_client: genai.Client, title: str, link: str, summary_text: str) -> dict:
    prompt = f"Title: {title}\nURL: {link}\nSnippet: {summary_text[:1500]}"
    response = ai_client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            temperature=0.2,
        ),
    )
    raw = (response.text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
    data = json.loads(raw)
    return {
        "ai_summary": [str(x) for x in data.get("ai_summary", [])][:4],
        "key_figures": str(data.get("key_figures", "None mentioned")),
        "exam_takeaway": str(data.get("exam_takeaway", "")),
        "tags": [str(t) for t in data.get("tags", [])][:3],
    }


def main() -> None:
    ai_client = genai.Client(api_key=GEMINI_API_KEY)
    inserted_count = 0

    for feed in FEEDS:
        name = feed["regulator_or_outlet"]
        print(f"Fetching feed: {name}")
        try:
            parsed = fetch_feed(feed["url"])
        except Exception as exc:
            print(f"Skipping {name} due to fetch error: {exc}")
            continue

        entries = getattr(parsed, "entries", []) or []
        print(f"Found {len(entries)} entries in {name}")

        for entry in entries[:MAX_ITEMS_PER_FEED]:
            link = re.sub(r"\s+", "", entry.get("link") or "")
            title = " ".join((entry.get("title") or "").split())
            if not link or not title:
                continue

            if already_exists(link):
                print(f"Already exists, skipping: {title[:60]}")
                continue

            snippet = re.sub(r"<[^>]+>", " ", entry.get("summary") or "")
            snippet = " ".join(snippet.split())

            try:
                ai_data = summarize_with_gemini(ai_client, title, link, snippet)
            except Exception as exc:
                print(f"Gemini error on '{title[:50]}': {exc}")
                continue

            row = {
                "source_type": feed["source_type"],
                "regulator_or_outlet": name,
                "title": title,
                "source_url": link,
                "published_at": datetime.now(timezone.utc).isoformat(),
                "ai_summary": ai_data["ai_summary"],
                "key_figures": ai_data["key_figures"],
                "exam_takeaway": ai_data["exam_takeaway"],
                "tags": ai_data["tags"],
                "is_published": False,
            }
            supabase_request("POST", "/rest/v1/circulars", row)
            inserted_count += 1
            print(f"Inserted draft: {title[:60]}")
            time.sleep(1)

    print(f"Done. Inserted {inserted_count} new draft circular(s).")


if __name__ == "__main__":
    main()
