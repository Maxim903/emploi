"""Collecteur France Travail — API officielle « Offres d'emploi v2 ».

Inscription gratuite sur https://francetravail.io : créer une application,
y ajouter l'API « Offres d'emploi v2 », puis récupérer client_id / client_secret.
Variables d'environnement : FT_CLIENT_ID, FT_CLIENT_SECRET.
Ou FT_AUTH_MODE=proxy quand un proxy ajoute lui-même l'en-tête
« Authorization: Basic » (client_id:client_secret) sur entreprise.francetravail.fr.
"""
from __future__ import annotations

import logging
import os
import re
import time
from datetime import datetime, timezone

from .. import normalize as nz
from ..http import Http
from ..models import CollectResult, Offer

log = logging.getLogger(__name__)

TOKEN_URL = "https://entreprise.francetravail.fr/connexion/oauth2/access_token"
SEARCH_URL = "https://api.francetravail.io/partenaire/offresdemploi/v2/offres/search"
SCOPE = "api_offresdemploiv2 o2dsoffre"
PAGE_SIZE = 150          # maximum autorisé par l'API
MAX_INDEX = 3149         # l'API refuse les plages au-delà de 3149

CONTRACT_MAP = {
    "CDI": "CDI", "DIN": "CDI",
    "CDD": "CDD", "SAI": "CDD", "DDI": "CDD",
    "MIS": "interim", "TTI": "interim",
    "LIB": "freelance", "CCE": "freelance",
    "FRA": "other", "REP": "other",
}


class FranceTravailCollector:
    source_id = "france_travail"

    def __init__(self, config: dict, http: Http | None = None):
        self.config = config or {}
        self.http = http or Http(min_interval=0.12)  # limite API : 10 appels/s
        self.client_id = (os.environ.get("FT_CLIENT_ID") or "").strip() or None
        self.client_secret = (os.environ.get("FT_CLIENT_SECRET") or "").strip() or None
        self.proxy_auth = os.environ.get("FT_AUTH_MODE") == "proxy"
        self._token = None
        self._token_exp = 0.0

    # ------------------------------------------------------------------ #
    def _auth_headers(self) -> dict:
        if not self._token or time.time() > self._token_exp - 60:
            data = {"grant_type": "client_credentials", "scope": SCOPE}
            if not self.proxy_auth:
                data.update(client_id=self.client_id, client_secret=self.client_secret)
            resp = self.http.post(
                TOKEN_URL,
                params={"realm": "/partenaire"},
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Authentification France Travail refusée ({resp.status_code}) : {resp.text[:200]}")
            payload = resp.json()
            self._token = payload["access_token"]
            self._token_exp = time.time() + int(payload.get("expires_in", 1499))
        return {"Authorization": f"Bearer {self._token}"}

    def search(self, params: dict) -> tuple[list[dict], int, bool]:
        """Parcourt toutes les pages d'une recherche. Retourne (offres, total, tronqué)."""
        results, start, total = [], 0, None
        while start <= MAX_INDEX:
            end = min(start + PAGE_SIZE - 1, MAX_INDEX)
            resp = self.http.get(
                SEARCH_URL,
                params={**params, "range": f"{start}-{end}"},
                headers=self._auth_headers(),
            )
            if resp.status_code == 204:
                return results, 0, False
            if resp.status_code not in (200, 206):
                raise RuntimeError(f"Recherche {params} : HTTP {resp.status_code} {resp.text[:200]}")
            page = resp.json().get("resultats", [])
            results.extend(page)
            m = re.search(r"/(\d+)", resp.headers.get("Content-Range", ""))
            total = int(m.group(1)) if m else len(results)
            start = end + 1
            if start >= total or not page:
                break
        truncated = total is not None and total > MAX_INDEX + 1
        if truncated:
            log.warning("Recherche %s : %s offres, seules %s sont accessibles. "
                        "Affinez par département ou par date.", params, total, MAX_INDEX + 1)
        return results, total or 0, truncated

    # ------------------------------------------------------------------ #
    def collect(self) -> CollectResult:
        result = CollectResult(source_id=self.source_id)
        if not (self.client_id and self.client_secret) and not self.proxy_auth:
            result.skipped = "FT_CLIENT_ID / FT_CLIENT_SECRET non définis"
            return result

        searches = self.config.get("searches") or [{}]
        defaults = self.config.get("default_params", {})
        result.query_params = {"searches": searches, "default_params": defaults}
        seen: dict[str, dict] = {}
        all_complete = True
        for search in searches:
            params = {**defaults, **search}
            result.queries.append(" ".join(f"{k}={v}" for k, v in params.items()) or "toutes offres")
            try:
                rows, total, truncated = self.search(params)
            except Exception as exc:  # une recherche en échec n'arrête pas les autres
                log.exception("Recherche France Travail en échec")
                result.errors.append(str(exc))
                all_complete = False
                continue
            log.info("France Travail %s : %s offres", params, total)
            all_complete &= not truncated
            for row in rows:
                seen[row["id"]] = row

        result.offers = [self.parse(row) for row in seen.values()]
        # Sans filtre de date, une recherche non tronquée couvre tout ce qui est en ligne :
        # une offre absente a donc été retirée.
        date_filtered = any(k in {**defaults, **s} for s in searches
                            for k in ("publieeDepuis", "minCreationDate"))
        result.complete_all = all_complete and not date_filtered and not result.errors
        result.finished_at = datetime.now(timezone.utc)
        return result

    # ------------------------------------------------------------------ #
    @staticmethod
    def parse(row: dict) -> Offer:
        lieu = row.get("lieuTravail") or {}
        entreprise = row.get("entreprise") or {}
        salaire = row.get("salaire") or {}
        origine = row.get("origineOffre") or {}
        contact = row.get("contact") or {}

        dept, city = None, None
        m = re.match(r"^\s*(\d[\dAB]|97\d)\s*-\s*(.+)$", lieu.get("libelle") or "")
        if m:
            dept, city = m.group(1), m.group(2).strip()
        postal = lieu.get("codePostal")

        contract = CONTRACT_MAP.get(row.get("typeContrat"))
        nature = nz.strip_accents(row.get("natureContrat") or "").lower()
        if row.get("alternance") or "apprentissage" in nature or "professionnalisation" in nature:
            contract = "alternance"

        years = nz.parse_years(row.get("experienceLibelle"))
        if row.get("experienceExige") == "D" and years is None:
            years = 0

        duree = row.get("dureeTravailLibelleConverti") or ""
        work_time = {"Temps plein": "full_time", "Temps partiel": "part_time"}.get(duree)

        formations = row.get("formations") or []
        url = origine.get("urlOrigine") or f"https://candidat.francetravail.fr/offres/recherche/detail/{row['id']}"

        return Offer(
            source_id=FranceTravailCollector.source_id,
            external_id=row["id"],
            url=url,
            apply_url=contact.get("urlPostulation"),
            title=row.get("intitule") or row.get("appellationlibelle") or "",
            description=row.get("description"),
            rome_code=row.get("romeCode"),
            experience_years_min=years,
            education_level=(formations[0].get("niveauLibelle") if formations else None),
            skills=[c.get("libelle") for c in row.get("competences") or []],
            languages=[lang.get("libelle") for lang in row.get("langues") or []],
            company_name=entreprise.get("nom"),
            company_website=entreprise.get("url"),
            company_is_agency=True if row.get("typeContrat") in ("MIS", "TTI") else None,
            contract_type=contract,
            work_time=work_time,
            location_raw=lieu.get("libelle"),
            city=city,
            postal_code=postal,
            region=nz.region_from(postal or dept),
            country="FR",
            latitude=lieu.get("latitude"),
            longitude=lieu.get("longitude"),
            salary_raw=salaire.get("libelle") or salaire.get("commentaire"),
            published_at=nz.parse_datetime(row.get("dateCreation")),
            raw=row,
        ).finalize()
