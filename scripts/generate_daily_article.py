import datetime as dt
import json
import os
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
OUT_DIR = "data/beyond-banking"
RSS_QUERIES = [
    "RBI banking India",
    "Indian economy markets payments",
]


def fetch_rss_leads(limit: int = 8) -> list[dict]:
    leads = []
    for q in RSS_QUERIES:
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=en-IN&gl=IN&ceid=IN:en"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            xml_data = resp.read()
        root = ET.fromstring(xml_data)
        for item in root.findall(".//item")[:limit]:
            leads.append({
                "title": (item.findtext("title") or "").strip(),
                "link": (item.findtext("link") or "").strip(),
                "pubDate": (item.findtext("pubDate") or "").strip(),
            })
    return leads


def generate_article(leads: list[dict]) -> dict:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set")

    prompt = (
        "Write an original 350-500 word article for 'Beyond Banking: Understanding the Business "
        "Behind the Numbers'. Audience: Indian banking professionals, students, and informed readers. "
        "Use simple language, 3-5 short sections, business implications, a practical takeaway, and "
        "reference only the provided RSS leads without inventing statistics or RBI decisions.\n"
        "Return strict JSON with keys: headline, intro, sections (list of {heading, body}), "
        "takeaway, sources (list of {title, url}).\n"
        f"Leads: {json.dumps(leads[:10])}"
    )

    payload = {
        "model": os.environ.get("OPENAI_MODEL", "gpt-5-mini"),
        "input": prompt,
    }
    req = urllib.request.Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    text_parts = []
    for item in data.get("output", []):
        for content in item.get("content", []):
            if content.get("type") in ("output_text", "text") and content.get("text"):
                text_parts.append(content["text"])
    return json.loads("\n".join(text_parts).strip())


def main() -> None:
    today = dt.datetime.now(IST).strftime("%Y-%m-%d")
    os.makedirs(OUT_DIR, exist_ok=True)
    archive_path = os.path.join(OUT_DIR, "archive.json")

    archive = []
    if os.path.exists(archive_path):
        with open(archive_path, "r", encoding="utf-8") as f:
            archive = json.load(f)

    if any(entry.get("date") == today for entry in archive):
        print(f"Article for {today} already exists; skipping.")
        return

    leads = fetch_rss_leads()
    article = generate_article(leads)
    article["date"] = today

    archive = [e for e in archive if e.get("date") != today]
    archive.insert(0, article)

    with open(archive_path, "w", encoding="utf-8") as f:
        json.dump(archive, f, indent=2, ensure_ascii=False)

    with open(os.path.join(OUT_DIR, "latest.json"), "w", encoding="utf-8") as f:
        json.dump(article, f, indent=2, ensure_ascii=False)

    html_out = (
        f"<!doctype html><meta charset='utf-8'><title>{article.get('headline', today)}</title>"
        f"<article><h1>{article.get('headline', '')}</h1><p>{article.get('intro', '')}</p></article>"
    )
    with open(os.path.join(OUT_DIR, f"{today}.html"), "w", encoding="utf-8") as f:
        f.write(html_out)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Beyond Banking generation failed (non-blocking): {exc}")
