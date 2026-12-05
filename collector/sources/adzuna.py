"""Collecteur Adzuna — API officielle et gratuite (https://developer.adzuna.com).

Adzuna agrège des milliers de job boards, cabinets et sites carrières.
Variables d'environnement : ADZUNA_APP_ID, ADZUNA_APP_KEY.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

from .. import normalize as nz
from ..http import Http
from ..models import CollectResult, Offer

log = logging.getLogger(__name__)

API_URL = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"
CONTRACT_MAP = {"permanent": "CDI", "contract": "CDD"}
TIME_MAP = {"full_time": "full_time", "part_time": "part_time"}


class AdzunaCollector:
    source_id = "adzuna"

    def __init__(self, config: dict, http: Http | None = None):
        self.config = config or {}
        self.http = http or Http(min_interval=1.0)
        self.app_id = (os.environ.get("ADZUNA_APP_ID") or "").strip() or None
        self.app_key = (os.environ.get("ADZUNA_APP_KEY") or "").strip() or None

    def collect(self) -> CollectResult:
        result = CollectResult(source_id=self.source_id)
        if not (self.app_id and self.app_key):
            result.skipped = "ADZUNA_APP_ID / ADZUNA_APP_KEY non définis"
            return result

        country = self.config.get("country", "fr").lower()
        max_pages = int(self.config.get("max_pages", 5))
        per_page = int(self.config.get("results_per_page", 50))
        defaults = self.config.get("default_params", {})
        searches = self.config.get("searches") or []
        result.query_params = {"searches": searches, "max_pages": max_pages, "country": country}
        seen: dict[str, Offer] = {}

        for search in searches:
            result.queries.append(f"{search.get('what', '')} @ {search.get('where', '')}".strip(" @"))
            for page in range(1, max_pages + 1):
                params = {
                    "app_id": self.app_id, "app_key": self.app_key,
                    "results_per_page": per_page, "content-type": "application/json",
                    **defaults, **search,
                }
                try:
                    resp = self.http.get(API_URL.format(country=country, page=page), params=params)
                    if resp.status_code != 200:
                        raise RuntimeError(f"HTTP {resp.status_code} {resp.text[:200]}")
                    data = resp.json()
                except Exception as exc:
                    result.errors.append(f"{search}: {exc}")
                    break
                jobs = data.get("results", [])
                for job in jobs:
                    offer = self.parse(job, country.upper())
                    seen[offer.external_id] = offer
                if len(jobs) < per_page or page * per_page >= int(data.get("count", 0)):
                    break

        result.offers = list(seen.values())
        result.finished_at = datetime.now(timezone.utc)
        return result

    @staticmethod
    def parse(job: dict, country: str = "FR") -> Offer:
        loc = job.get("location") or {}
        area = loc.get("area") or []
        predicted = str(job.get("salary_is_predicted", "0")) == "1"
        salary_min = None if predicted else job.get("salary_min")
        salary_max = None if predicted else job.get("salary_max")
        category = (job.get("category") or {}).get("label")

        return Offer(
            source_id=AdzunaCollector.source_id,
            external_id=str(job.get("id")),
            url=job.get("redirect_url") or "",
            title=nz.strip_html(job.get("title")) or "",
            description=nz.strip_html(job.get("description")),
            company_name=(job.get("company") or {}).get("display_name"),
            contract_type=CONTRACT_MAP.get(job.get("contract_type")),
            work_time=TIME_MAP.get(job.get("contract_time")),
            location_raw=loc.get("display_name"),
            city=area[-1] if len(area) >= 3 else None,
            region=area[1] if len(area) >= 2 else None,
            country=nz.country_code(area[0]) if area else country,
            latitude=job.get("latitude"),
            longitude=job.get("longitude"),
            salary_min=salary_min,
            salary_max=salary_max,
            salary_currency="EUR" if salary_min else None,
            salary_period="year" if salary_min else None,  # Adzuna normalise en annuel
            published_at=nz.parse_datetime(job.get("created")),
            raw={**job, "_category": category},
        ).finalize()
