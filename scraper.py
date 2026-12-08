import asyncio
import random
import re
import time
from typing import Any
from urllib.parse import urlencode

from bs4 import BeautifulSoup
from curl_cffi import requests

LINKEDIN_GUEST_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"

JOB_TYPE_MAP = {
    "fulltime": "F",
    "full-time": "F",
    "parttime": "P",
    "part-time": "P",
    "contract": "C",
    "temporary": "T",
    "intern": "I",
    "internship": "I",
}


class LinkedInScraper:
    """Rate-limited LinkedIn guest jobs scraper using Chrome TLS impersonation."""

    def __init__(self, min_delay_sec: float = 3.5, max_delay_sec: float = 6.0) -> None:
        self._lock = asyncio.Lock()
        self._last_request_at = 0.0
        self.min_delay_sec = min_delay_sec
        self.max_delay_sec = max_delay_sec

    def _fetch_sync(self, query: str, location: str, start: int = 0, job_type: str = "") -> str:
        query_params: dict[str, Any] = {"keywords": query, "location": location, "start": start}
        jt_code = JOB_TYPE_MAP.get(job_type.lower())
        if jt_code:
            query_params["f_JT"] = jt_code
        params = urlencode(query_params)
        url = f"{LINKEDIN_GUEST_URL}?{params}"
        resp = requests.get(
            url,
            impersonate="chrome",
            timeout=20,
            headers={"Accept-Language": "en-US,en;q=0.9"},
        )
        if resp.status_code == 429:
            raise RuntimeError("LinkedIn rate-limited (HTTP 429). Try again in a few minutes.")
        resp.raise_for_status()
        return resp.text

    def _parse_html(self, html: str, limit: int = 10) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        jobs: list[dict[str, Any]] = []

        for card in soup.select("li")[:limit]:
            title_el = card.select_one(".base-search-card__title")
            company_el = card.select_one(".base-search-card__subtitle a, .base-search-card__subtitle")
            loc_el = card.select_one(".job-search-card__location")
            time_el = card.select_one("time")
            link_el = card.select_one("a.base-card__full-link")

            if not title_el or not link_el:
                continue

            raw_link = link_el.get("href", "").split("?")[0]
            id_match = re.search(r"-(\d+)/?$", raw_link)
            job_id = id_match.group(1) if id_match else raw_link

            jobs.append(
                {
                    "id": job_id,
                    "title": title_el.get_text(strip=True),
                    "company": company_el.get_text(strip=True) if company_el else "Unknown",
                    "location": loc_el.get_text(strip=True) if loc_el else "Unknown",
                    "posted": time_el.get_text(strip=True) if time_el else "",
                    "link": raw_link,
                }
            )
        return jobs

    async def search(self, query: str, location: str, limit: int = 10, job_type: str = "") -> list[dict[str, Any]]:
        """Serialize requests with a jittered delay to protect the VPS IP."""
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_request_at
            target_delay = random.uniform(self.min_delay_sec, self.max_delay_sec)
            if self._last_request_at > 0 and elapsed < target_delay:
                await asyncio.sleep(target_delay - elapsed)

            html = await asyncio.to_thread(self._fetch_sync, query, location, 0, job_type)
            self._last_request_at = time.monotonic()
            return self._parse_html(html, limit=limit)

