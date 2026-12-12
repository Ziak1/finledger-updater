import json
import os
import re
from datetime import datetime, timezone
import feedparser
import httpx
from google import genai
from google.genai import types

SUPABASE_URL = os.environ["SUPABASE_URL"].rstrip("/")
SUPABASE_SERVICE_KEY = os.environ["SUPABASE_SERVICE_KEY"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

FEEDS = [
    {
        "source_type": "GOVT",
        "regulator_or_outlet": "PIB Finance",
        "url": "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3",
    },
]

SYSTEM_PROMPT = """You are an Indian banking, regulatory, and exam-prep analyst.
Given a news/circular title, link, and summary snippet, return ONLY valid JSON with keys:
- "ai_summary": array of 2 to 3 short, neutral bullet strings
- "key_figures": short string of key numbers, rates, dates, or limits (or "None mentioned")
- "exam_takeaway": 1 concise sentence on why it matters for banking exams/interviews or compliance
- "tags": array of up to 3 short tags (e.g. ["RBI", "Credit", "Policy"])
"""


def already_exists(client: httpx.Client, source_url: str) -> bool:
    resp = client.get(
        f"{SUPABASE_URL}/rest/v1/circulars",
        params={"select": "id", "source_url": f"eq.{source_url}", "limit": "1"},
    )
    resp.raise_for_status()
    return len(resp.json()) > 0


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


def insert_circular(client: httpx.Client, row: dict) -> None:
    resp = client.post(
        f"{SUPABASE_URL}/rest/v1/circulars",
        headers={"Prefer": "resolution=ignore-duplicates,return=minimal"},
        json=row,
    )
    resp.raise_for_status()


def main() -> None:
    ai_client = genai.Client(api_key=GEMINI_API_KEY)
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
    }

    inserted_count = 0
    with httpx.Client(headers=headers, timeout=30.0) as db:
        for feed in FEEDS:
            parsed = feedparser.parse(feed["url"])
            for entry in parsed.entries[:5]:
                link = (entry.get("link") or "").strip()
                title = (entry.get("title") or "").strip()
                if not link or not title:
                    continue
                if already_exists(db, link):
                    continue

                snippet = re.sub(r"<[^>]+>", " ", entry.get("summary") or "")
                snippet = re.sub(r"\s+", " ", snippet).strip()

                ai_data = summarize_with_gemini(ai_client, title, link, snippet)

                row = {
                    "source_type": feed["source_type"],
                    "regulator_or_outlet": feed["regulator_or_outlet"],
                    "title": title,
                    "source_url": link,
                    "published_at": datetime.now(timezone.utc).isoformat(),
                    "ai_summary": ai_data["ai_summary"],
                    "key_figures": ai_data["key_figures"],
                    "exam_takeaway": ai_data["exam_takeaway"],
                    "tags": ai_data["tags"],
                    "is_published": False,
                }
                insert_circular(db, row)
                inserted_count += 1

    print(f"Done. Inserted {inserted_count} new draft circular(s).")


if __name__ == "__main__":
    main()
