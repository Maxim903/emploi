"""Cherche le logiciel de recrutement (ATS) public des entreprises surveillées.

Pour chaque entreprise active sans ATS, on teste des identifiants probables (dérivés du nom
et des alias) sur les API publiques Greenhouse, Lever (US et EU) et SmartRecruiters.
Workable n'est pas sondé : il bloque les requêtes vers des comptes inexistants.
Un tableau n'est retenu que s'il est confirmé et contient des offres :
  - nom renvoyé par l'ATS identique (normalisé) au nom ou à un alias, ou
  - nom proche ET au moins une offre située en France ;
  - Lever ne renvoie pas de nom : identifiant identique à la marque ET offre en France.

Usage : python scripts/discover_ats.py [--limit N] [--dry-run]
Résultats : data/ats_discovery.jsonl ; la table est mise à jour sauf avec --dry-run.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from collector import normalize as nz  # noqa: E402

TABLE = "dev-ledeman.company_watch.watched_companies"
GENERIC = {"france", "groupe", "group", "societe", "services", "service", "holding", "sas", "sa",
           "industrie", "international", "solutions", "operations", "management", "compagnie",
           "generale", "general", "de", "du", "des", "la", "le", "les", "et", "banque", "credit"}


class Paced:
    """Une session par fournisseur, avec un intervalle minimal entre deux appels."""
    def __init__(self, interval: float):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": "job-offers-collector/1.0", "Accept": "application/json"})
        self.interval, self.last, self.lock = interval, 0.0, threading.Lock()

    def get(self, url, **kw):
        for attempt in range(5):
            with self.lock:
                wait = self.interval - (time.monotonic() - self.last)
                if wait > 0:
                    time.sleep(wait)
                self.last = time.monotonic()
            try:
                r = self.s.get(url, timeout=20, **kw)
            except requests.RequestException:
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(60, 3 * 2 ** attempt))
                continue
            return r
        return None


HTTP = {"greenhouse": Paced(0.2), "lever": Paced(0.2), "smartrecruiters": Paced(0.25), "workable": Paced(1.5)}


def slugs_for(name: str, aliases: list[str]) -> list[str]:
    out = []
    for n in [*aliases[::-1], name]:  # l'alias de marque (dernier) d'abord
        norm = nz.normalize_company(n)
        if not norm:
            continue
        toks = norm.split()
        cands = ["".join(toks), "-".join(toks)]
        core = [t for t in toks if t not in GENERIC]
        if core and core != toks:
            cands += ["".join(core), "-".join(core)]
        for c in cands:
            if len(c) >= 3 and c not in out:
                out.append(c)
    return out[:5]


def norms_for(name, aliases):
    return {x for x in (nz.normalize_company(n) for n in [name, *aliases]) if x}


def name_match(found: str | None, norms: set[str]) -> str | None:
    nf = nz.normalize_company(found or "")
    if not nf:
        return None
    if nf in norms:
        return "exact"
    ft = {t for t in nf.split() if len(t) >= 4 and t not in GENERIC}
    for n in norms:
        if ft & {t for t in n.split() if len(t) >= 4 and t not in GENERIC}:
            return "partial"
    return None


def in_france(locations: list[str]) -> bool:
    for loc in locations:
        if not loc:
            continue
        _, country, _ = nz.parse_location(loc)
        if country == "FR" or re.search(r"\bfrance\b|\bparis\b|\blyon\b|\btoulouse\b|\bmarseille\b|\blille\b|"
                                        r"\bbordeaux\b|\bnantes\b|\bnice\b|\bstrasbourg\b|\brennes\b|"
                                        r"\bmontpellier\b|ile-de-france|idf\b", nz.strip_accents(loc).lower()):
            return True
    return False


# --------------------------------------------------------------------------- #
def try_greenhouse(slug, norms):
    r = HTTP["greenhouse"].get(f"https://boards-api.greenhouse.io/v1/boards/{slug}")
    if not r or r.status_code != 200:
        return None
    board_name = r.json().get("name")
    j = HTTP["greenhouse"].get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    jobs = j.json().get("jobs", []) if j and j.status_code == 200 else []
    m = name_match(board_name, norms)
    fr = in_france([(x.get("location") or {}).get("name") for x in jobs])
    if jobs and (m == "exact" or (m and fr)):
        return {"provider": "greenhouse", "id": slug, "region": None, "ats_name": board_name,
                "jobs": len(jobs), "jobs_in_france": fr, "match": m}
    return None


def try_lever(slug, norms, brand_slugs):
    for region, host in ((None, "api.lever.co"), ("eu", "api.eu.lever.co")):
        r = HTTP["lever"].get(f"https://{host}/v0/postings/{slug}", params={"mode": "json"})
        if not r or r.status_code != 200:
            continue
        jobs = r.json() if isinstance(r.json(), list) else []
        fr = in_france([(x.get("categories") or {}).get("location") for x in jobs]
                       + [x.get("country") for x in jobs])
        if slug in brand_slugs and fr:
            return {"provider": "lever", "id": slug, "region": region, "ats_name": None,
                    "jobs": len(jobs), "jobs_in_france": fr, "match": "slug"}
    return None


def try_smartrecruiters(slug, norms):
    r = HTTP["smartrecruiters"].get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings",
                                    params={"limit": 100})
    if not r or r.status_code != 200:
        return None
    d = r.json()
    content = d.get("content", [])
    if not content:
        return None
    sr_name = (content[0].get("company") or {}).get("name")
    m = name_match(sr_name, norms)
    fr = any((x.get("location") or {}).get("country", "").lower() == "fr" for x in content)
    if m == "exact" or (m and fr):  # content non vide garanti plus haut
        return {"provider": "smartrecruiters", "id": slug, "region": None, "ats_name": sr_name,
                "jobs": int(d.get("totalFound", len(content))), "jobs_in_france": fr, "match": m}
    return None


def try_workable(slug, norms):
    r = HTTP["workable"].get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
    if not r or r.status_code != 200:
        return None
    d = r.json()
    jobs = d.get("jobs", [])
    m = name_match(d.get("name"), norms)
    fr = in_france([", ".join(filter(None, (x.get("city"), x.get("country")))) for x in jobs])
    if m == "exact" or (m and fr):
        return {"provider": "workable", "id": slug, "region": None, "ats_name": d.get("name"),
                "jobs": len(jobs), "jobs_in_france": fr, "match": m}
    return None


def discover(company: dict) -> dict | None:
    name, aliases = company["name"], company["aliases"] or []
    norms = norms_for(name, aliases)
    slugs = slugs_for(name, aliases)
    brand_slugs = set(slugs[:2])
    found = []
    for slug in slugs:
        for res in (try_greenhouse(slug, norms), try_smartrecruiters(slug, norms),
                    try_lever(slug, norms, brand_slugs)):
            if res:
                found.append(res)
        if any(f["match"] == "exact" for f in found):
            break
    if not found:
        return None
    rank = {"exact": 0, "slug": 1, "partial": 2}
    best = sorted(found, key=lambda f: (rank[f["match"]], not f["jobs_in_france"], -f["jobs"]))[0]
    return {"company_id": company["company_id"], "name": name, "slugs_tested": slugs, **best}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--workers", type=int, default=6)
    args = p.parse_args()

    from google.cloud import bigquery
    client = bigquery.Client(project=TABLE.split(".")[0], location="EU")
    companies = [dict(r) for r in client.query(f"""
        SELECT company_id, name, aliases FROM `{TABLE}`
        WHERE is_active AND ats_provider IS NULL ORDER BY priority, name""").result()]
    if args.limit:
        companies = companies[: args.limit]
    print(f"{len(companies)} entreprises à examiner", file=sys.stderr, flush=True)

    results, done = [], 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for res in pool.map(discover, companies):
            done += 1
            if res:
                results.append(res)
                print(f"  [{done}] {res['name']} -> {res['provider']}:{res['id']} "
                      f"({res['match']}, {res['jobs']} offres, France={res['jobs_in_france']})",
                      file=sys.stderr, flush=True)
            elif done % 25 == 0:
                print(f"  ... {done}/{len(companies)}", file=sys.stderr, flush=True)

    out = Path(__file__).resolve().parent.parent / "data" / "ats_discovery.jsonl"
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results), encoding="utf-8")
    print(f"{len(results)} ATS trouvés sur {len(companies)} -> {out}", file=sys.stderr)
    if args.dry_run or not results:
        return

    stg = f"{TABLE}_ats_stg"
    client.load_table_from_json(
        [{k: r[k] for k in ("company_id", "provider", "id", "region")} for r in results], stg,
        job_config=bigquery.LoadJobConfig(write_disposition="WRITE_TRUNCATE", schema=[
            bigquery.SchemaField("company_id", "STRING"), bigquery.SchemaField("provider", "STRING"),
            bigquery.SchemaField("id", "STRING"), bigquery.SchemaField("region", "STRING")])).result()
    try:
        job = client.query(f"""
            UPDATE `{TABLE}` w
            SET ats_provider = s.provider, ats_board_id = s.id, ats_region = s.region,
                tags = ARRAY_CONCAT(IFNULL(w.tags, []), ['ats_auto']), updated_at = CURRENT_TIMESTAMP()
            FROM `{stg}` s WHERE w.company_id = s.company_id AND w.ats_provider IS NULL""")
        job.result()
        print(f"{job.num_dml_affected_rows} entreprises mises à jour", file=sys.stderr)
    finally:
        client.delete_table(stg, not_found_ok=True)


if __name__ == "__main__":
    main()
