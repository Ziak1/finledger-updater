import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
import feedparser
from google import genai
from google.genai import types

SUPABASE_URL = "https://flbzoycmfrmzeuhiucje.supabase.co"


def clean_secret(name: str) -> str:
    return re.sub(r"\s+", "", os.environ.get(name, ""))


svc_key = clean_secret("SUPABASE_SERVICE_KEY")
sec_key = clean_secret("SUPABASE_SECRET_KEY")
gem_key = clean_secret("GEMINI_API_KEY")

print(
    f"Key lengths -> SUPABASE_SERVICE_KEY: {len(svc_key)}, "
    f"SUPABASE_SECRET_KEY: {len(sec_key)}, GEMINI_API_KEY: {len(gem_key)}"
)

SUPABASE_API_KEY = sec_key or svc_key
GEMINI_API_KEY = gem_key

if not SUPABASE_API_KEY:
    raise RuntimeError(
        "Both SUPABASE_SECRET_KEY and SUPABASE_SERVICE_KEY arrived with length 0."
    )
if not GEMINI_API_KEY:
    raise RuntimeError("GEMINI_API_KEY arrived with length 0.")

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

SYSTEM_PROMPT = """You are a senior Indian banking, regulatory, and financial editorial analyst writing in the clear, crisp, factual style of Mint.
Do NOT skip Hindi or non-English items; translate all Hindi or non-English source text into clear, standard English while keeping every number, rupee amount, percentage, basis point, date, and policy name exact.

Given a news/circular title, link, and summary snippet, return ONLY valid JSON with keys:
- "title": headline in clear English (translated into English if the input title is in Hindi or another language)
- "ai_summary": array of 2 to 3 short, neutral, Mint-style English bullet strings
- "key_figures": short string in English of key numbers, rates, dates, or limits (or "None mentioned")
- "exam_takeaway": 1 concise sentence in English on why it matters for banking/finance, compliance, or exams
- "tags": array of up to 3 short English tags (e.g. ["RBI", "Credit", "Policy"])
"""


def supabase_request(method: str, path: str, payload: dict | None = None):
    url = f"{SUPABASE_URL}{path}"
    headers = {
        "apikey": SUPABASE_API_KEY,
        "Content-Type": "application/json",
        "User-Agent": "FinLedger-Updater/1.0",
    }
    if SUPABASE_API_KEY.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {SUPABASE_API_KEY}"
    if method == "POST":
        headers["Prefer"] = "resolution=ignore-duplicates,return=minimal"

    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else None
    except HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(f"Supabase HTTP {exc.code} on {method} {path}: {body}") from exc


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
    clean_title = " ".join(str(data.get("title") or title).split()).strip()
    return {
        "title": clean_title or title,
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
            raw_title = " ".join((entry.get("title") or "").split())
            if not link or not raw_title:
                continue

            if already_exists(link):
                print(f"Already exists, skipping: {raw_title[:60]}")
                continue

            snippet = re.sub(r"<[^>]+>", " ", entry.get("summary") or "")
            snippet = " ".join(snippet.split())

            try:
                ai_data = summarize_with_gemini(ai_client, raw_title, link, snippet)
            except Exception as exc:
                print(f"Gemini error on '{raw_title[:50]}': {exc}")
                continue

            final_title = ai_data["title"]
            row = {
                "source_type": feed["source_type"],
                "regulator_or_outlet": name,
                "title": final_title,
                "source_url": link,
                "published_at": datetime.now(timezone.utc).isoformat(),
                "ai_summary": ai_data["ai_summary"],
                "key_figures": ai_data["key_figures"],
                "exam_takeaway": ai_data["exam_takeaway"],
                "tags": ai_data["tags"],
                "is_published": True,
            }
            supabase_request("POST", "/rest/v1/circulars", row)
            inserted_count += 1
            print(f"Inserted & published: {final_title[:60]}")
            time.sleep(1)

    print(f"Done. Inserted & published {inserted_count} new circular(s).")


if __name__ == "__main__":
    main()
