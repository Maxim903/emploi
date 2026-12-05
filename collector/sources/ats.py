"""Collecteur des sites carrières d'entreprises et de cabinets.

La plupart des pages « Carrières » reposent sur un ATS (logiciel de recrutement)
qui expose un flux JSON public, conçu pour être intégré ailleurs :

  greenhouse      https://boards-api.greenhouse.io/v1/boards/{id}/jobs?content=true
  lever           https://api.lever.co/v0/postings/{id}?mode=json   (region: eu -> api.eu.lever.co)
  smartrecruiters https://api.smartrecruiters.com/v1/companies/{id}/postings
  recruitee       https://{id}.recruitee.com/api/offers/
  workable        https://apply.workable.com/api/v1/widget/accounts/{id}?details=true
  workday         https://{tenant}.{region}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
                  id = "{tenant}/{site}", region = "wd3", "wd5", "wd103"...
                  (URL de la page carrières : https://{tenant}.{region}.myworkdayjobs.com/{site})

Pour trouver l'{id} : ouvrir la page carrières de l'entreprise et regarder l'URL
des offres (ex. jobs.lever.co/<id>/..., boards.greenhouse.io/<id>/...).

Chaque tableau d'offres est lu en entier : une offre qui disparaît est marquée 'removed'.
"""
from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlparse

from .. import normalize as nz
from ..http import Http
from ..models import CollectResult, Offer

log = logging.getLogger(__name__)


def _loc_parts(text: str | None):
    city, country, _ = nz.parse_location(text)
    return city, country


class ATSCollector:
    def __init__(self, config: dict, http: Http | None = None):
        self.config = config or {}
        self.http = http  # imposé (tests) ; sinon un client par hôte, avec sa propre cadence
        self._hosts: dict[str, Http] = {}
        self._hosts_lock = threading.Lock()

    def _client(self, url: str) -> Http:
        if self.http:
            return self.http
        host = urlparse(url).netloc
        with self._hosts_lock:
            if host not in self._hosts:
                self._hosts[host] = Http(min_interval=float(self.config.get("min_interval", 0.3)))
            return self._hosts[host]

    # ------------------------------------------------------------------ #
    def load_boards(self) -> list[dict]:
        """Tableaux à lire : config.yaml + table BigQuery des entreprises surveillées."""
        boards = list(self.config.get("boards") or [])
        table = self.config.get("boards_table")
        if table:
            from google.cloud import bigquery
            client = bigquery.Client(project=table.split(".")[0], location=self.config.get("location", "EU"))
            sql = f"""
                SELECT name, country, website, is_recruitment_agency, ats_provider, ats_board_id, ats_region
                FROM `{table}`
                WHERE is_active AND ats_provider IS NOT NULL AND ats_board_id IS NOT NULL
                ORDER BY IFNULL(priority, 9), name"""
            for r in client.query(sql).result():
                boards.append({
                    "provider": r.ats_provider, "id": r.ats_board_id, "company": r.name,
                    "country": (r.country or "").upper() or None, "website": r.website,
                    "region": r.ats_region, "is_agency": r.is_recruitment_agency,
                    "source": "agencies" if r.is_recruitment_agency else "career_sites",
                })
            log.info("%s tableaux lus depuis %s", len(boards), table)
        return boards

    def _run_board(self, board: dict):
        label = f"{board['provider']}:{board['id']}"
        try:
            offers = list(self.fetch_board(board))
        except Exception as exc:
            log.exception("Tableau %s en échec", label)
            return board, label, None, str(exc)
        log.info("%s (%s) : %s offres", board.get("company"), label, len(offers))
        return board, label, offers, None

    def collect(self) -> list[CollectResult]:
        boards = self.load_boards()
        by_source: dict[str, CollectResult] = {}
        workers = int(self.config.get("workers", 6))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            outcomes = list(pool.map(self._run_board, boards))
        for board, label, offers, error in outcomes:
            source_id = board.get("source", "career_sites")
            res = by_source.setdefault(source_id, CollectResult(source_id=source_id))
            res.queries.append(label)
            res.query_params.setdefault("boards", []).append(board)
            if error is not None:
                res.errors.append(f"{label}: {error}")
                continue
            res.offers.extend(offers)
            cid = nz.company_id_for(board.get("company"))
            if cid:
                res.complete_company_ids.append(cid)
        now = datetime.now(timezone.utc)
        for res in by_source.values():
            res.finished_at = now
        return list(by_source.values())

    def fetch_board(self, board: dict):
        provider = board["provider"].lower()
        fetch = getattr(self, f"_fetch_{provider}", None)
        if not fetch:
            raise ValueError(f"ATS inconnu : {provider}")
        for offer in fetch(board):
            yield offer.finalize()

    def _json(self, url: str, **kwargs):
        resp = self._client(url).get(url, **kwargs)
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code} sur {url}")
        return resp.json()

    def _base(self, board: dict, **fields) -> Offer:
        return Offer(
            source_id=board.get("source", "career_sites"),
            company_name=board.get("company"),
            company_website=board.get("website"),
            company_is_agency=board.get("is_agency", board.get("source") == "agencies"),
            **fields,
        )

    # ------------------------------------------------------------------ #
    def _fetch_greenhouse(self, board):
        data = self._json(f"https://boards-api.greenhouse.io/v1/boards/{board['id']}/jobs", params={"content": "true"})
        for job in data.get("jobs", []):
            yield self.parse_greenhouse(board, job)

    def parse_greenhouse(self, board, job) -> Offer:
        loc = (job.get("location") or {}).get("name")
        city, country, remote = nz.parse_location(loc)
        if not country:  # repli sur l'adresse du bureau
            office = next((o.get("location") for o in job.get("offices") or [] if o.get("location")), None)
            o_city, country, _ = nz.parse_location(office)
            city = city or o_city
        meta = " ".join(str(m.get("value")) for m in job.get("metadata") or [] if m.get("value"))
        return self._base(
            board,
            external_id=f"gh-{board['id']}-{job['id']}",
            url=job.get("absolute_url") or "",
            title=job.get("title") or "",
            description=nz.strip_html(job.get("content")),
            contract_type=nz.classify_contract(meta, strict=True),
            remote_policy="full_remote" if remote else None,
            location_raw=loc, city=city, country=country or board.get("country"),
            published_at=nz.parse_datetime(job.get("first_published") or job.get("updated_at")),
            raw=job,
        )

    def _fetch_lever(self, board):
        host = "api.eu.lever.co" if board.get("region") == "eu" else "api.lever.co"
        data = self._json(f"https://{host}/v0/postings/{board['id']}", params={"mode": "json"})
        for job in data:
            yield self.parse_lever(board, job)

    def parse_lever(self, board, job) -> Offer:
        cat = job.get("categories") or {}
        loc = cat.get("location")
        city, country = _loc_parts(loc)
        lists = "\n\n".join(
            f"{x.get('text', '')}\n{nz.strip_html(x.get('content')) or ''}" for x in job.get("lists") or [])
        desc = "\n\n".join(x for x in (job.get("descriptionPlain"), lists, job.get("additionalPlain")) if x)
        sal = job.get("salaryRange") or {}
        period = {"per-year-salary": "year", "per-month-salary": "month",
                  "per-hour-wage": "hour", "per-day-wage": "day"}.get(sal.get("interval"))
        remote = {"remote": "full_remote", "hybrid": "hybrid", "onsite": "on_site",
                  "on-site": "on_site"}.get((job.get("workplaceType") or "").lower())
        return self._base(
            board,
            external_id=f"lv-{board['id']}-{job['id']}",
            url=job.get("hostedUrl") or "",
            apply_url=job.get("applyUrl"),
            title=job.get("text") or "",
            description=desc or None,
            contract_type=nz.classify_contract(cat.get("commitment")),
            work_time=nz.classify_work_time(cat.get("commitment")),
            remote_policy=remote,
            location_raw=loc, city=city,
            country=(job.get("country") or country or board.get("country")),
            salary_min=sal.get("min"), salary_max=sal.get("max"),
            salary_currency=sal.get("currency"), salary_period=period,
            published_at=nz.parse_datetime(job.get("createdAt")),
            raw=job,
        )

    def _fetch_smartrecruiters(self, board):
        offset = 0
        while True:
            data = self._json(f"https://api.smartrecruiters.com/v1/companies/{board['id']}/postings",
                              params={"limit": 100, "offset": offset})
            content = data.get("content", [])
            for job in content:
                yield self.parse_smartrecruiters(board, job)
            offset += len(content)
            if not content or offset >= int(data.get("totalFound", 0)):
                break

    def parse_smartrecruiters(self, board, job) -> Offer:
        loc = job.get("location") or {}
        remote = "full_remote" if loc.get("remote") else "hybrid" if loc.get("hybrid") else None
        emp = (job.get("typeOfEmployment") or {}).get("label")
        contract_field = next(
            (f.get("valueLabel") for f in job.get("customField") or []
             if re.search(r"contrat|contract", f.get("fieldLabel") or "", re.I)), None)
        title = job.get("name") or ""
        family = nz.classify_job_family(title) or SR_FUNCTIONS.get((job.get("function") or {}).get("label"))
        seniority = nz.classify_seniority(title) or SR_LEVELS.get((job.get("experienceLevel") or {}).get("label"))
        return self._base(
            board,
            external_id=f"sr-{board['id']}-{job['id']}",
            url=f"https://jobs.smartrecruiters.com/{board['id']}/{job['id']}",
            title=title,
            contract_type=nz.classify_contract(contract_field) or nz.classify_contract(title),
            job_family=family,
            seniority=seniority,
            work_time=nz.classify_work_time(emp),
            remote_policy=remote,
            location_raw=loc.get("fullLocation") or ", ".join(
                x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x),
            city=loc.get("city"), postal_code=loc.get("postalCode"),
            country=(loc.get("country") or "").upper() or board.get("country"),
            published_at=nz.parse_datetime(job.get("releasedDate")),
            raw=job,
        )

    def _fetch_recruitee(self, board):
        data = self._json(f"https://{board['id']}.recruitee.com/api/offers/")
        for job in data.get("offers", []):
            yield self.parse_recruitee(board, job)

    def parse_recruitee(self, board, job) -> Offer:
        code = (job.get("employment_type_code") or "").lower()
        contract = None
        for key, label in (("intern", "stage"), ("apprentic", "alternance"), ("trainee", "alternance"),
                           ("freelance", "freelance"), ("contract", "freelance"),
                           ("fixed_term", "CDD"), ("temporary", "CDD"), ("permanent", "CDI")):
            if key in code:
                contract = label
                break
        remote = ("full_remote" if job.get("remote") and not job.get("on_site")
                  else "hybrid" if job.get("hybrid") else "on_site" if job.get("on_site") else None)
        sal = job.get("salary") or {}
        desc = "\n\n".join(x for x in (nz.strip_html(job.get("description")),
                                       nz.strip_html(job.get("requirements"))) if x)
        return self._base(
            board,
            external_id=f"rc-{board['id']}-{job['id']}",
            url=job.get("careers_url") or "",
            apply_url=job.get("careers_apply_url"),
            title=job.get("title") or "",
            description=desc or None,
            contract_type=contract,
            work_time="part_time" if code.startswith("parttime") else "full_time" if code.startswith("fulltime") else None,
            remote_policy=remote,
            location_raw=job.get("location"), city=job.get("city"),
            postal_code=job.get("postal_code"), region=job.get("state_name"),
            country=(job.get("country_code") or board.get("country")),
            salary_min=_num(sal.get("min")), salary_max=_num(sal.get("max")),
            salary_currency=sal.get("currency"), salary_period=sal.get("period"),
            published_at=nz.parse_datetime(job.get("published_at") or job.get("created_at")),
            raw=job,
        )

    def _fetch_workable(self, board):
        data = self._json(f"https://apply.workable.com/api/v1/widget/accounts/{board['id']}",
                          params={"details": "true"})
        for job in data.get("jobs", []):
            yield self.parse_workable(board, job)

    def parse_workable(self, board, job) -> Offer:
        locs = job.get("locations") or [{}]
        loc = locs[0]
        return self._base(
            board,
            external_id=f"wk-{board['id']}-{job.get('shortcode')}",
            url=job.get("url") or job.get("shortlink") or "",
            apply_url=job.get("application_url"),
            title=job.get("title") or "",
            description=nz.strip_html(job.get("description")),
            contract_type=nz.classify_contract(job.get("employment_type")),
            work_time=nz.classify_work_time(job.get("employment_type")),
            remote_policy="full_remote" if job.get("telecommuting") else None,
            location_raw=", ".join(x for x in (job.get("city"), job.get("state"), job.get("country")) if x) or None,
            city=job.get("city") or loc.get("city"),
            region=job.get("state") or loc.get("region"),
            country=loc.get("countryCode") or nz.country_code(job.get("country")) or board.get("country"),
            education_level=job.get("education") or None,
            published_at=nz.parse_datetime(job.get("published_on") or job.get("created_at")),
            raw=job,
        )

    def _fetch_workday(self, board):
        tenant, site = board["id"].split("/", 1)
        region = board.get("region") or "wd3"
        base = f"https://{tenant}.{region}.myworkdayjobs.com"
        api = f"{base}/wday/cxs/{tenant}/{site}"
        client = self._client(base)
        headers = {"Accept": "application/json", "Content-Type": "application/json", "Accept-Language": "fr-FR"}

        def post(payload):
            resp = client.post(f"{api}/jobs", json=payload, headers=headers)
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code} sur {api}/jobs")
            return resp.json()

        payload = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}
        first = post(payload)
        country = board.get("country")
        if country and board.get("country_filter", True):
            found = _find_country_facet(first.get("facets"), COUNTRY_LABELS.get(country, {country.lower()}))
            if found:
                payload["appliedFacets"] = {found[0]: [found[1]]}
                first = post(payload)
            else:
                log.warning("%s : pas de filtre pays %s, toutes les offres sont lues", board["id"], country)

        total = int(first.get("total") or 0)
        postings = list(first.get("jobPostings") or [])
        max_jobs = int(board.get("max_jobs") or self.config.get("workday_max_jobs", 5000))
        while len(postings) < min(total, max_jobs):
            payload["offset"] = len(postings)
            page = post(payload).get("jobPostings") or []
            if not page:
                break
            postings.extend(page)

        details = board.get("details", self.config.get("workday_details", True))
        for p in postings[:max_jobs]:
            info = {}
            if details and p.get("externalPath"):
                try:
                    info = self._json(f"{api}{p['externalPath']}", headers=headers).get("jobPostingInfo") or {}
                except Exception as exc:  # une fiche en échec n'arrête pas le tableau
                    log.warning("Fiche Workday %s : %s", p.get("externalPath"), exc)
            yield self.parse_workday(board, p, info, base, site)


    def parse_workday(self, board, posting, info, base, site) -> Offer:
        path = posting.get("externalPath") or ""
        loc_text = info.get("location") or posting.get("locationsText")
        city, country, remote = nz.parse_location(loc_text)
        if re.match(r"^\d+\s+(locations|sites|emplacements)", (loc_text or "").lower()):
            city = None
        info_country = nz.country_code((info.get("country") or {}).get("descriptor"))
        remote_type = (info.get("remoteType") or posting.get("remoteType") or "").lower()
        remote_policy = ("full_remote" if "remote" in remote_type and "hybrid" not in remote_type
                         else "hybrid" if "hybrid" in remote_type or "hybride" in remote_type
                         else "on_site" if remote_type in ("on site", "on-site", "sur site") else None)
        req_id = info.get("jobReqId") or next(iter(posting.get("bulletFields") or []), None)
        title = info.get("title") or posting.get("title") or ""
        time_type = info.get("timeType") or posting.get("timeType")
        posted = nz.parse_datetime(info.get("startDate")) or nz.parse_relative_date(
            re.sub(r"(?i)posted|publi[ée]e?", "", posting.get("postedOn") or ""))
        return self._base(
            board,
            external_id=f"wd-{board['id']}-{req_id or path}",
            url=info.get("externalUrl") or f"{base}/{site}{path}",
            title=title,
            description=nz.strip_html(info.get("jobDescription")),
            contract_type=nz.classify_contract(title) or nz.classify_contract(time_type),
            work_time=nz.classify_work_time(time_type),
            remote_policy=remote_policy or ("full_remote" if remote else None),
            location_raw=loc_text, city=city,
            country=info_country or country or board.get("country"),
            published_at=posted,
            raw={"posting": posting, "info": info} if info else posting,
        )


SR_FUNCTIONS = {
    "Engineering": "ingenierie", "Health Care Provider": "sante", "Sales": "commercial",
    "Business Development": "commercial", "Consulting": "conseil_strategie",
    "Information Technology": "informatique", "Human Resources": "rh", "Production": "industrie",
    "Manufacturing": "industrie", "Supply Chain": "transport_logistique",
    "Distribution": "transport_logistique", "Customer Service": "service_client",
    "Marketing": "marketing", "Finance": "finance_comptabilite", "Accounting/Auditing": "finance_comptabilite",
    "Legal": "juridique", "Project Management": "gestion_projet", "Administrative": "administratif",
    "Research": "recherche", "Quality Assurance": "qualite", "Design": "design", "Art/Creative": "design",
    "Education": "enseignement_formation", "Training": "enseignement_formation", "Purchasing": "achats",
}
SR_LEVELS = {
    "Internship": "intern", "Entry Level": "junior", "Associate": "junior",
    "Mid-Senior Level": "mid", "Director": "executive", "Executive": "executive",
}


# --------------------------------------------------------------------------- #
# Workday
# --------------------------------------------------------------------------- #
COUNTRY_LABELS = {"FR": {"france"}, "BE": {"belgium", "belgique"}, "CH": {"switzerland", "suisse"},
                  "LU": {"luxembourg"}, "DE": {"germany", "allemagne"}, "ES": {"spain", "espagne"},
                  "GB": {"united kingdom", "royaume-uni"}, "US": {"united states", "united states of america"}}


def _find_country_facet(facets, wanted: set[str]):
    """Cherche (paramètre, id) du filtre pays, y compris dans les facettes imbriquées."""
    for facet in facets or []:
        param = facet.get("facetParameter") or ""
        for value in facet.get("values") or []:
            if "country" in param.lower() and (value.get("descriptor") or "").strip().lower() in wanted:
                return param, value.get("id")
            nested = _find_country_facet([value], wanted) if value.get("values") else None
            if nested:
                return nested
    return None


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None
