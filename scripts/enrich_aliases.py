"""Renseigne company_watch.watched_companies.aliases depuis le registre officiel.

Alias retenus (API Recherche d'entreprises) : sigle, nom commercial et enseignes du siège,
noms entre parenthèses du nom complet (ex. « ELIOR RESTAURATION FRANCE (ELIOR RESTAURATION
ENSEIGNEMENT - ELIOR RESTAURATION SANTE) »).
Les alias servent à relier une offre signée « EDF » à « ELECTRICITE DE FRANCE ».

Usage : python scripts/enrich_aliases.py [--dry-run]
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from collector import normalize as nz  # noqa: E402
import import_top_employers as reg  # noqa: E402

TABLE = reg.TABLE


GENERIC_WORDS = {
    "facility", "management", "services", "service", "direction", "generale", "general", "france",
    "groupe", "group", "siege", "holding", "solutions", "societe", "compagnie", "ste", "sa", "sas",
    "magasin", "magasins", "agence", "agences", "centre", "etablissement", "etablissements",
    "de", "du", "des", "la", "le", "les", "et", "d", "l",
}
TRAILING_GENERIC = {
    "france", "sas", "sa", "hypermarche", "hypermarches", "supermarche", "supermarches",
    "operations", "services", "service", "industrie", "industries", "group", "groupe", "holding",
    "auto", "automobiles", "logistique", "distribution", "international", "europe", "management",
    "solutions", "associes", "exploitation",
}
LEADING_BLOCK = {"societe", "ste", "compagnie", "cie", "caisse", "banque", "credit", "union", "centre",
                 "regie", "commissariat", "mutuelle", "institut", "etablissements", "manufacture"}


def brand_alias(official_name: str) -> str | None:
    """« STELLANTIS AUTO SAS » -> « STELLANTIS » ; « LEROY MERLIN FRANCE » -> « LEROY MERLIN »."""
    words = official_name.split()
    norm = (nz.normalize_company(official_name) or "").split()
    changed = False
    while len(norm) > 1 and norm[-1] in TRAILING_GENERIC:
        norm.pop()
        changed = True
    if not changed or not norm or norm[0] in LEADING_BLOCK or norm[-1] in GENERIC_WORDS:
        return None
    if len("".join(norm)) < 4:
        return None
    return " ".join(words[: len(norm)]) if len(words) >= len(norm) else " ".join(norm).upper()


def acceptable(alias: str) -> bool:
    norm = nz.normalize_company(alias) or ""
    tokens = norm.split()
    if len(norm.replace(" ", "")) < 3:        # « SG », « B B G »...
        return False
    if all(t in GENERIC_WORDS for t in tokens):  # « FACILITY MANAGEMENT »
        return False
    if len(alias) >= 50:                       # enseigne tronquée par le registre
        return False
    return True


def aliases_for(r: dict, official_name: str) -> list[str]:
    s = r.get("siege") or {}
    cands = [r.get("sigle"), s.get("nom_commercial"), *(s.get("liste_enseignes") or [])]
    m = re.search(r"\((.+)\)\s*$", r.get("nom_complet") or "")
    if m:
        cands.append(m.group(1))
    parts = []
    for c in cands:
        parts += re.split(r"\s+-\s+|,", c or "")
    parts.append(brand_alias(official_name))
    base = nz.normalize_company(official_name)
    out, seen = [], {base}
    for c in parts:
        c = nz.clean_spaces(c or "")
        norm = nz.normalize_company(c)
        if not norm or norm in seen or not acceptable(c):
            continue
        seen.add(norm)
        out.append(c)
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    from google.cloud import bigquery
    client = bigquery.Client(project=TABLE.split(".")[0], location="EU")
    watched = {r.registration_id: r.name for r in client.query(
        f"SELECT registration_id, name FROM `{TABLE}` WHERE registration_id IS NOT NULL").result()}
    print(f"{len(watched)} entreprises avec SIREN", file=sys.stderr)

    found: dict[str, dict] = {}
    for code, _, _ in reg.BANDS:  # relit les tranches d'effectif : ~50 appels au lieu de 500
        for r in reg.fetch_band(code):
            if r["siren"] in watched:
                found[r["siren"]] = r
        if len(found) == len(watched):
            break
    for siren in [s for s in watched if s not in found]:  # au cas où la tranche a changé
        d = reg.get({"q": siren, "per_page": 1})
        if d.get("results"):
            found[siren] = d["results"][0]
        time.sleep(0.35)

    rows = [{"registration_id": siren, "aliases": aliases_for(r, watched[siren])}
            for siren, r in found.items()]
    with_alias = [r for r in rows if r["aliases"]]
    print(f"{len(found)} retrouvées dans le registre, {len(with_alias)} avec au moins un alias", file=sys.stderr)
    for r in with_alias[:15]:
        print(f"  {watched[r['registration_id']]} -> {r['aliases']}", file=sys.stderr)
    if args.dry_run:
        return

    client.query(f"ALTER TABLE `{TABLE}` ADD COLUMN IF NOT EXISTS aliases ARRAY<STRING> "
                 "OPTIONS (description = 'Autres noms : sigle, nom commercial, enseignes')").result()
    stg = f"{TABLE}_aliases_stg"
    client.load_table_from_json(rows, stg, job_config=bigquery.LoadJobConfig(
        write_disposition="WRITE_TRUNCATE",
        schema=[bigquery.SchemaField("registration_id", "STRING"),
                bigquery.SchemaField("aliases", "STRING", mode="REPEATED")])).result()
    try:
        job = client.query(f"""
            UPDATE `{TABLE}` w SET aliases = s.aliases, updated_at = CURRENT_TIMESTAMP()
            FROM `{stg}` s WHERE w.registration_id = s.registration_id""")
        job.result()
        print(f"{job.num_dml_affected_rows} lignes mises à jour", file=sys.stderr)
    finally:
        client.delete_table(stg, not_found_ok=True)


if __name__ == "__main__":
    main()
