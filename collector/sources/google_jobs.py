"""Collecteur Google Jobs via SerpApi (https://serpapi.com/google-jobs-api).

Google ne propose pas d'API publique pour Google Jobs ; SerpApi l'expose
légalement en tant que service payant (100 recherches/mois gratuites).
Google Jobs agrège LinkedIn, Indeed, Welcome to the Jungle, sites carrières...
le site d'origine est conservé dans raw_payload.via et apply_options.
Variable d'environnement : SERPAPI_KEY.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from datetime import datetime, timezone

from .. import normalize as nz
from ..http import Http
from ..models import CollectResult, Offer

log = logging.getLogger(__name__)

API_URL = "https://serpapi.com/search.json"


def _decode_job_id(job_id: str | None) -> str | None:
    """Le job_id SerpApi est un JSON base64 ; htidocid est l'identifiant stable Google."""
    if not job_id:
        return None
    try:
        padded = job_id + "=" * (-len(job_id) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        return data.get("htidocid")
    except Exception:
        return None


class GoogleJobsCollector:
    source_id = "google_jobs"

    def __init__(self, config: dict, http: Http | None = None):
        self.config = config or {}
        self.http = http or Http(min_interval=1.0)
        self.api_key = (os.environ.get("SERPAPI_KEY") or "").strip() or None

    def collect(self) -> CollectResult:
        result = CollectResult(source_id=self.source_id)
        if not self.api_key:
            result.skipped = "SERPAPI_KEY non défini"
            return result

        max_pages = int(self.config.get("max_pages", 3))
        defaults = {"hl": "fr", "gl": "fr", "google_domain": "google.fr", **self.config.get("default_params", {})}
        searches = self.config.get("searches") or []
        result.query_params = {"searches": searches, "max_pages": max_pages}
        seen: dict[str, Offer] = {}

        for search in searches:
            params = {"engine": "google_jobs", **defaults, **search, "api_key": self.api_key}
            result.queries.append(f"{search.get('q')} @ {search.get('location', '')}".strip(" @"))
            for page in range(max_pages):
                try:
                    resp = self.http.get(API_URL, params=params)
                    data = resp.json()
                except Exception as exc:
                    result.errors.append(f"{search}: {exc}")
                    break
                if resp.status_code != 200 or data.get("error"):
                    err = data.get("error", f"HTTP {resp.status_code}")
                    if "hasn't returned any results" not in err:
                        result.errors.append(f"{search.get('q')}: {err}")
                    break
                for job in data.get("jobs_results", []):
                    offer = self.parse(job, default_country=self.config.get("country", "FR"))
                    seen[offer.external_id] = offer
                token = (data.get("serpapi_pagination") or {}).get("next_page_token")
                if not token:
                    break
                params["next_page_token"] = token
            params.pop("next_page_token", None)

        result.offers = list(seen.values())
        result.finished_at = datetime.now(timezone.utc)
        return result

    @staticmethod
    def parse(job: dict, default_country: str = "FR") -> Offer:
        ext = job.get("detected_extensions") or {}
        apply_options = job.get("apply_options") or []
        location = job.get("location") or ""
        parts = [p.strip() for p in location.split(",") if p.strip()]
        country = nz.country_code(parts[-1]) if parts else None

        external_id = _decode_job_id(job.get("job_id")) or nz.sha(
            job.get("title"), job.get("company_name"), location, length=24)

        highlights = "\n\n".join(
            f"{h.get('title', '')}\n" + "\n".join(f"- {i}" for i in h.get("items", []))
            for h in job.get("job_highlights") or []
        )
        description = job.get("description") or highlights or None
        extensions = " ".join(job.get("extensions") or [])

        return Offer(
            source_id=GoogleJobsCollector.source_id,
            external_id=external_id,
            url=(apply_options[0].get("link") if apply_options else None) or job.get("share_link") or "",
            apply_url=job.get("share_link"),
            title=job.get("title") or "",
            description=description,
            company_name=job.get("company_name"),
            contract_type=nz.classify_contract(ext.get("schedule_type"), extensions),
            work_time=nz.classify_work_time(ext.get("schedule_type"), extensions),
            remote_policy="full_remote" if ext.get("work_from_home") else None,
            location_raw=location or None,
            city=parts[0] if parts else None,
            region=parts[1] if len(parts) > 2 else None,
            country=country or default_country,
            salary_raw=ext.get("salary"),
            published_at=nz.parse_relative_date(ext.get("posted_at")),
            raw=job,
        ).finalize()
