"""Ajoute à company_watch.watched_companies les N plus gros employeurs français.

Source : API officielle Recherche d'entreprises (https://recherche-entreprises.api.gouv.fr),
alimentée par l'INSEE (SIRENE) et le RNE. Aucune clé nécessaire.

Sélection :
  - entreprise active, siège en France ;
  - sociétés, coopératives et entreprises publiques (nature juridique 4xxx, 5xxx, 6xxx) :
    administrations (7xxx), organismes de sécurité sociale (8xxx), associations (9xxx) exclues ;
  - tri par tranche d'effectif (10 000+, puis 5 000-9 999, puis 2 000-4 999, puis 1 000-1 999),
    puis par chiffre d'affaires le plus récent (l'effectif exact n'est pas publié).

Usage : python scripts/import_top_employers.py [--limit 500] [--dry-run]
Les entreprises déjà présentes (même company_id) ne sont pas réinsérées.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from collector import normalize as nz  # noqa: E402

API = "https://recherche-entreprises.api.gouv.fr/search"
TABLE = "dev-ledeman.company_watch.watched_companies"
BANDS = [("53", "10000+", 1), ("52", "5000-9999", 2), ("51", "2000-4999", 3), ("42", "1000-1999", 3)]
NAF_SECTIONS = {
    "A": "Agriculture, sylviculture et pêche", "B": "Industries extractives",
    "C": "Industrie manufacturière", "D": "Énergie (électricité, gaz)",
    "E": "Eau, déchets, dépollution", "F": "Construction",
    "G": "Commerce, réparation automobile", "H": "Transports et entreposage",
    "I": "Hébergement et restauration", "J": "Information et communication",
    "K": "Finance et assurance", "L": "Immobilier",
    "M": "Activités spécialisées, scientifiques et techniques",
    "N": "Services administratifs et de soutien", "O": "Administration publique",
    "P": "Enseignement", "Q": "Santé humaine et action sociale",
    "R": "Arts, spectacles et loisirs", "S": "Autres activités de services",
    "T": "Ménages employeurs", "U": "Activités extra-territoriales",
}

session = requests.Session()
session.headers["User-Agent"] = "job-offers-collector/1.0"


def get(params: dict) -> dict:
    for attempt in range(10):
        try:
            resp = session.get(API, params=params, timeout=30)
            if resp.status_code == 200:
                return resp.json()
            wait = 2 ** min(attempt, 6)
            print(f"  HTTP {resp.status_code}, nouvel essai dans {wait}s", file=sys.stderr)
        except (requests.RequestException, ValueError) as exc:
            wait = 2 ** min(attempt, 4)
            print(f"  {type(exc).__name__}, nouvel essai dans {wait}s", file=sys.stderr)
        time.sleep(wait)
    raise RuntimeError(f"API indisponible pour {params}")


def latest_revenue(r: dict) -> float:
    fin = r.get("finances") or {}
    for year in sorted(fin, reverse=True):
        ca = (fin[year] or {}).get("ca")
        if ca:
            return float(ca)
    return 0.0


def keep(r: dict) -> bool:
    s = r.get("siege") or {}
    return (
        r.get("etat_administratif") == "A"
        and str(r.get("nature_juridique") or "")[:1] in ("4", "5", "6")
        and not s.get("code_pays_etranger")
        and bool(s.get("departement"))
    )


CACHE_DIR = Path(os.environ.get("REGISTRY_CACHE", "/tmp/registry_cache"))


def fetch_band(code: str) -> list[dict]:
    """Toutes les entités actives d'une tranche (cache local de 24 h pour ménager l'API)."""
    cache = CACHE_DIR / f"band_{code}.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < 86400:
        return json.loads(cache.read_text(encoding="utf-8"))
    rows = _fetch_band(code)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return rows


def _fetch_band(code: str) -> list[dict]:
    rows, page = [], 1
    while True:
        d = get({"tranche_effectif_salarie": code, "etat_administratif": "A",
                 "per_page": 25, "page": page})
        rows.extend(d.get("results", []))
        if page >= int(d.get("total_pages") or 1):
            return rows
        page += 1
        time.sleep(0.35)  # l'API limite à 7 appels/seconde


def to_row(r: dict, size: str, priority: int) -> dict:
    s = r["siege"]
    name = r.get("nom_raison_sociale") or r.get("nom_complet")
    naf = r.get("activite_principale") or ""
    section = r.get("section_activite_principale") or ""
    notes = [f"SIREN {r['siren']}", f"NAF {naf}"]
    if r.get("sigle"):
        notes.append(f"Sigle : {r['sigle']}")
    if r.get("nom_complet") and r["nom_complet"] != name:
        notes.append(f"Nom complet : {r['nom_complet']}")
    if r.get("annee_tranche_effectif_salarie"):
        notes.append(f"Effectif INSEE {r['annee_tranche_effectif_salarie']} : {size}")
    ca = latest_revenue(r)
    if ca:
        notes.append(f"CA : {ca / 1e6:,.0f} M€".replace(",", " "))
    return {
        "company_id": nz.company_id_for(name),
        "name": name,
        "country": "FR",
        "city": s.get("libelle_commune"),
        "address": s.get("adresse"),
        "registration_id": r["siren"],
        "industry": NAF_SECTIONS.get(section, section) or None,
        "size_range": size,
        "is_recruitment_agency": naf.startswith("78."),  # placement, intérim
        "priority": priority,
        "tags": ["top_employeurs_fr", f"naf_{naf}", f"section_{section}"],
        "notes": " | ".join(notes),
        "is_active": True,
        "added_at": datetime.now(timezone.utc).isoformat(),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--limit", type=int, default=500)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    selected: dict[str, dict] = {}
    for code, size, priority in BANDS:
        if len(selected) >= args.limit:
            break
        raw = fetch_band(code)
        kept = sorted((r for r in raw if keep(r)), key=latest_revenue, reverse=True)
        print(f"Tranche {size} : {len(raw)} entités actives, {len(kept)} entreprises retenues", file=sys.stderr)
        for r in kept:
            row = to_row(r, size, priority)
            if row["company_id"] and row["company_id"] not in selected:
                selected[row["company_id"]] = row
            if len(selected) >= args.limit:
                break

    rows = list(selected.values())
    print(f"{len(rows)} entreprises sélectionnées", file=sys.stderr)
    out = Path(__file__).resolve().parent.parent / "data" / "top_employers_fr.jsonl"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    print(f"Écrit dans {out}", file=sys.stderr)
    if args.dry_run:
        return

    from google.cloud import bigquery
    client = bigquery.Client(project=TABLE.split(".")[0], location="EU")
    existing = {r.company_id for r in client.query(f"SELECT company_id FROM `{TABLE}`").result()}
    new_rows = [r for r in rows if r["company_id"] not in existing]
    if not new_rows:
        print("Rien à ajouter : toutes ces entreprises sont déjà surveillées.", file=sys.stderr)
        return
    job = client.load_table_from_json(
        new_rows, TABLE,
        job_config=bigquery.LoadJobConfig(write_disposition="WRITE_APPEND",
                                          schema=client.get_table(TABLE).schema),
    )
    job.result()
    print(f"{len(new_rows)} entreprises ajoutées à {TABLE}", file=sys.stderr)


if __name__ == "__main__":
    main()
