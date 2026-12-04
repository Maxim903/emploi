"""Test d'intégration BigQuery : crée un dataset jetable, simule 2 collectes, vérifie, supprime.

Usage : python tests/integration_bq.py [--project dev-ledeman] [--keep]
"""
from __future__ import annotations

import argparse
import copy
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google.cloud import bigquery

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from collector.bq import BigQueryWriter  # noqa: E402
from collector.models import CollectResult  # noqa: E402
from collector.sources.ats import ATSCollector  # noqa: E402
from collector.sources.france_travail import FranceTravailCollector  # noqa: E402
from tests.test_sources import BOARD, FT_OFFER  # noqa: E402

SCHEMA_SQL = Path(__file__).resolve().parent.parent / "sql" / "schema.sql"


def ft(i, salary="Annuel de 40000 Euros à 45000 Euros sur 12 mois"):
    return FranceTravailCollector.parse({**copy.deepcopy(FT_OFFER), "id": f"T{i}", "salaire": {"libelle": salary}})


def acme(i):
    return ATSCollector({}).parse_greenhouse(BOARD, {
        "id": i, "title": f"Juriste {i}", "absolute_url": f"https://x/{i}",
        "location": {"name": "Paris, France"}, "content": "CDI"}).finalize()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--project", default="dev-ledeman")
    p.add_argument("--keep", action="store_true")
    args = p.parse_args()

    ds = "job_offers_it"
    client = bigquery.Client(project=args.project, location="EU")
    sql = SCHEMA_SQL.read_text(encoding="utf-8").replace("`dev-ledeman.job_offers", f"`{args.project}.{ds}")
    client.query(sql).result()
    print(f"Dataset {ds} créé")

    w = BigQueryWriter(args.project, ds)
    q = lambda s: [dict(r) for r in client.query(s.replace("DS", f"`{args.project}.{ds}`")).result()]  # noqa: E731
    try:
        t0 = datetime.now(timezone.utc) - timedelta(minutes=5)
        # --- Run 1
        r1 = CollectResult("france_travail", offers=[ft(1), ft(2), ft(3), ft(3)], complete_all=True,
                           queries=["motsCles=juriste"], started_at=t0, finished_at=t0)
        a1 = CollectResult("career_sites", offers=[acme(1), acme(2)],
                           complete_company_ids=[acme(1).company_id], started_at=t0, finished_at=t0)
        s1, s1b = w.write(r1), w.write(a1)
        print("run 1 :", s1, s1b)
        assert (s1["found"], s1["created"], s1["removed"]) == (3, 3, 0), s1
        assert (s1b["found"], s1b["created"]) == (2, 2), s1b

        # --- Run 2 : T1 change de salaire, T3 disparaît ; chez Acme l'offre 2 disparaît
        t1 = t0 + timedelta(minutes=2)
        r2 = CollectResult("france_travail", offers=[ft(1, "Annuel de 46000 Euros sur 12 mois"), ft(2)],
                           complete_all=True, started_at=t1, finished_at=t1)
        a2 = CollectResult("career_sites", offers=[acme(1)],
                           complete_company_ids=[acme(1).company_id], started_at=t1, finished_at=t1)
        s2, s2b = w.write(r2), w.write(a2)
        print("run 2 :", s2, s2b)
        assert (s2["found"], s2["created"], s2["updated"], s2["removed"]) == (2, 0, 1, 1), s2
        assert (s2b["found"], s2b["created"], s2b["removed"]) == (1, 0, 1), s2b

        # --- Run 3 : France Travail incomplet (tronqué) -> rien n'est retiré
        t2 = t1 + timedelta(minutes=2)
        s3 = w.write(CollectResult("france_travail", offers=[ft(1, "Annuel de 46000 Euros sur 12 mois")],
                                   complete_all=False, started_at=t2, finished_at=t2))
        assert (s3["created"], s3["updated"], s3["removed"]) == (0, 0, 0), s3

        offers = {r["external_id"]: r for r in q(
            "SELECT external_id, status, salary_min, region, ST_ASTEXT(geo) geo, first_seen_at, last_seen_at, "
            "ARRAY_LENGTH(skills) n_skills, JSON_VALUE(raw_payload, '$.id') raw_id FROM DS.offers")}
        print("offres :", {k: (v["status"], v["salary_min"]) for k, v in offers.items()})
        assert offers["T1"]["status"] == "active" and float(offers["T1"]["salary_min"]) == 46000
        assert offers["T2"]["status"] == "active" and offers["T3"]["status"] == "removed"
        assert offers["T1"]["region"] == "Auvergne-Rhône-Alpes" and offers["T1"]["geo"].startswith("POINT(4.85")
        assert offers["T1"]["n_skills"] == 2 and offers["T1"]["raw_id"] == "T1"
        assert offers["T1"]["first_seen_at"] < offers["T1"]["last_seen_at"]
        assert offers["gh-acme-2"]["status"] == "removed" and offers["gh-acme-1"]["status"] == "active"

        snaps = q("SELECT status, COUNT(*) n FROM DS.offer_snapshots GROUP BY status ORDER BY status")
        print("historique :", snaps)
        # 5 créations + 1 changement de salaire actifs ; 2 retraits
        assert {r["status"]: r["n"] for r in snaps} == {"active": 6, "removed": 2}, snaps

        comps = q("SELECT name, is_recruitment_agency FROM DS.companies ORDER BY name")
        print("entreprises :", comps)
        assert [c["name"] for c in comps] == ["Acme", "CABINET MARTIN SAS"]

        runs = q("SELECT source_id, status, offers_found, offers_new, offers_updated, offers_removed "
                 "FROM DS.scrape_runs ORDER BY started_at, source_id")
        print("journal :", runs)
        assert len(runs) == 5

        active = q("SELECT COUNT(*) n FROM DS.v_active_offers")[0]["n"]
        assert active == 3, active

        # --- Expiration : une offre non revue depuis longtemps
        client.query(f"UPDATE `{args.project}.{ds}.offers` SET last_seen_at = TIMESTAMP_SUB(CURRENT_TIMESTAMP(), "
                     f"INTERVAL 50 DAY) WHERE external_id = 'T2'").result()
        n = w.expire("france_travail", 45)
        assert n == 1, n
        assert q("SELECT status FROM DS.offers WHERE external_id='T2'")[0]["status"] == "expired"
        print("\nTOUS LES TESTS D'INTÉGRATION PASSENT")
    finally:
        if not args.keep:
            client.delete_dataset(f"{args.project}.{ds}", delete_contents=True, not_found_ok=True)
            print(f"Dataset {ds} supprimé")


if __name__ == "__main__":
    main()
