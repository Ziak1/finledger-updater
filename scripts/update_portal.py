import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote
from urllib.request import Request, urlopen
import feedparser
from google import genai
from google.genai import types

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_KEY = (
    os.environ.get("SUPABASE_SERVICE_KEY")
    or os.environ.get("SUPABASE_SECRET_KEY")
    or ""
).strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

if not SUPABASE_URL.startswith("http"):
    raise RuntimeError("Missing or invalid SUPABASE_URL environment variable.")
if not SUPABASE_SERVICE_KEY:
    raise RuntimeError("Missing SUPABASE_SERVICE_KEY or SUPABASE_SECRET_KEY environment variable.")
if not GEMINI_API_KEY:
    raise RuntimeError("Missing GEMINI_API_KEY environment variable.")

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
