"""Modèle commun d'une offre et d'un résultat de collecte."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from . import normalize as nz


@dataclass
class Offer:
    source_id: str
    external_id: str
    url: str
    title: str
    apply_url: Optional[str] = None
    description: Optional[str] = None
    rome_code: Optional[str] = None
    job_family: Optional[str] = None
    seniority: Optional[str] = None
    experience_years_min: Optional[float] = None
    experience_years_max: Optional[float] = None
    education_level: Optional[str] = None
    skills: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)

    company_name: Optional[str] = None
    company_website: Optional[str] = None
    company_is_agency: Optional[bool] = None

    contract_type: Optional[str] = None
    work_time: Optional[str] = None
    remote_policy: Optional[str] = None

    location_raw: Optional[str] = None
    city: Optional[str] = None
    postal_code: Optional[str] = None
    region: Optional[str] = None
    country: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None

    salary_min: Optional[float] = None
    salary_max: Optional[float] = None
    salary_currency: Optional[str] = None
    salary_period: Optional[str] = None
    salary_raw: Optional[str] = None

    published_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    applicants_count: Optional[int] = None
    raw: Any = None

    # ------------------------------------------------------------------ #
    def finalize(self) -> "Offer":
        """Complète les champs dérivables quand la source ne les fournit pas."""
        self.title = nz.clean_spaces(self.title or "")
        text_blob = " ".join(x for x in (self.title, self.description or "") if x)

        if self.salary_raw and self.salary_min is None:
            lo, hi, cur, per = nz.parse_salary(self.salary_raw)
            self.salary_min, self.salary_max = lo, hi
            self.salary_currency = self.salary_currency or cur
            self.salary_period = self.salary_period or per
        if self.salary_min is not None and not self.salary_currency:
            self.salary_currency = "EUR"

        self.contract_type = self.contract_type or nz.classify_contract(self.title) or nz.classify_contract(self.description, strict=True)
        self.work_time = self.work_time or nz.classify_work_time(text_blob)
        self.remote_policy = self.remote_policy or nz.classify_remote(text_blob)
        self.seniority = self.seniority or nz.classify_seniority(self.title, self.experience_years_min)
        self.job_family = self.job_family or nz.classify_job_family(self.title, self.rome_code)

        if self.postal_code and not self.region and (self.country in (None, "FR")):
            self.region = nz.region_from(self.postal_code)
        if self.company_is_agency is None:
            self.company_is_agency = nz.looks_like_agency(self.company_name)

        self.skills = sorted({s.strip() for s in self.skills if s and s.strip()})
        self.languages = sorted({s.strip() for s in self.languages if s and s.strip()})
        return self

    @property
    def offer_id(self) -> str:
        return nz.sha(self.source_id, self.external_id)

    @property
    def company_id(self) -> Optional[str]:
        return nz.company_id_for(self.company_name)

    @property
    def normalized_title(self) -> Optional[str]:
        return nz.normalize_title(self.title)

    @property
    def content_hash(self) -> str:
        # Contenu publié uniquement : un meilleur classement n'est pas une modification de l'offre
        return nz.sha(
            self.title, self.description, self.salary_raw, self.salary_min, self.salary_max,
            self.location_raw,
        )

    @property
    def duplicate_group_id(self) -> str:
        """Même entreprise + même intitulé + même ville = même offre sur plusieurs sites."""
        return nz.sha(
            nz.normalize_company(self.company_name) or "",
            self.normalized_title or "",
            nz.strip_accents((self.city or "").lower()),
            length=20,
        )

    def to_row(self) -> dict:
        """Ligne pour la table de staging BigQuery."""
        def _int(v):
            return int(v) if v is not None else None

        return {
            "offer_id": self.offer_id,
            "source_id": self.source_id,
            "external_id": str(self.external_id),
            "url": self.url,
            "apply_url": self.apply_url,
            "title": self.title,
            "normalized_title": self.normalized_title,
            "job_family": self.job_family,
            "rome_code": self.rome_code,
            "description": self.description,
            "seniority": self.seniority,
            "experience_years_min": _int(self.experience_years_min),
            "experience_years_max": _int(self.experience_years_max),
            "education_level": self.education_level,
            "skills": self.skills,
            "languages": self.languages,
            "company_id": self.company_id,
            "company_name_raw": self.company_name,
            "company_normalized": nz.normalize_company(self.company_name),
            "company_website": self.company_website,
            "company_is_agency": bool(self.company_is_agency),
            "contract_type": self.contract_type,
            "work_time": self.work_time,
            "remote_policy": self.remote_policy,
            "location_raw": self.location_raw,
            "city": self.city,
            "postal_code": self.postal_code,
            "region": self.region,
            "country": self.country,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "salary_min": self.salary_min,
            "salary_max": self.salary_max,
            "salary_currency": self.salary_currency,
            "salary_period": self.salary_period,
            "salary_raw": self.salary_raw,
            "published_at": nz.iso(self.published_at),
            "expires_at": nz.iso(self.expires_at),
            "applicants_count": self.applicants_count,
            "content_hash": self.content_hash,
            "duplicate_group_id": self.duplicate_group_id,
            "raw_payload": json.dumps(self.raw, ensure_ascii=False, default=str) if self.raw is not None else None,
        }


@dataclass
class CollectResult:
    """Ce que renvoie un collecteur pour une source donnée."""
    source_id: str
    offers: list[Offer] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    query_params: dict = field(default_factory=dict)
    # Périmètre exhaustivement parcouru : les offres actives de ce périmètre
    # non revues pendant ce run seront marquées 'removed'.
    complete_all: bool = False
    complete_company_ids: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    skipped: Optional[str] = None  # raison : source non configurée (clés absentes)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    finished_at: Optional[datetime] = None

    @property
    def status(self) -> str:
        if not self.errors:
            return "success"
        return "partial" if self.offers else "failed"
