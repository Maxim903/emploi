"""Point d'entrée : python -m collector [run|expire] [--source ...] [--dry-run]."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import yaml

from .models import CollectResult
from .sources.adzuna import AdzunaCollector
from .sources.ats import ATSCollector
from .sources.france_travail import FranceTravailCollector
from .sources.google_jobs import GoogleJobsCollector

COLLECTORS = {
    "france_travail": FranceTravailCollector,
    "google_jobs": GoogleJobsCollector,
    "adzuna": AdzunaCollector,
    "ats": ATSCollector,
}
# Sources dont le périmètre n'est pas lu en entier : expiration par ancienneté
DEFAULT_EXPIRE_DAYS = {"france_travail": 45, "google_jobs": 21, "adzuna": 30,
                       "career_sites": 60, "agencies": 60}

log = logging.getLogger("collector")


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def run(args, cfg) -> int:
    names = args.source or [n for n in COLLECTORS if cfg.get(n, {}).get("enabled", True) and n in cfg]
    writer = None
    if not args.dry_run:
        from .bq import BigQueryWriter
        writer = BigQueryWriter(cfg["bigquery"]["project"], cfg["bigquery"].get("dataset", "job_offers"),
                                cfg["bigquery"].get("location", "EU"))
    exit_code = 0
    for name in names:
        log.info("=== Collecte %s ===", name)
        res = COLLECTORS[name](cfg.get(name, {})).collect()
        results: list[CollectResult] = res if isinstance(res, list) else [res]
        for r in results:
            if r.skipped:
                log.warning("[%s] ignoré : %s", r.source_id, r.skipped)
                continue
            for err in r.errors:
                log.error("[%s] %s", r.source_id, err)
            if r.status == "failed":
                exit_code = 1
            log.info("[%s] %s offres collectées (%s)", r.source_id, len(r.offers), r.status)
            if args.dry_run:
                for o in r.offers[: args.preview]:
                    log.info("  - %s | %s | %s | %s | %s", o.title, o.company_name, o.city,
                             o.contract_type, o.salary_raw or "")
                continue
            stats = writer.write(r)
            log.info("[%s] BigQuery : %s", r.source_id, stats)
    return exit_code


def expire(args, cfg) -> int:
    from .bq import BigQueryWriter
    writer = BigQueryWriter(cfg["bigquery"]["project"], cfg["bigquery"].get("dataset", "job_offers"),
                            cfg["bigquery"].get("location", "EU"))
    days_cfg = {**DEFAULT_EXPIRE_DAYS, **(cfg.get("expire_after_days") or {})}
    for source_id, days in days_cfg.items():
        if args.source and source_id not in args.source:
            continue
        n = writer.expire(source_id, int(days))
        log.info("[%s] %s offres expirées (non revues depuis %s jours)", source_id, n, days)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="collector", description="Collecte d'offres d'emploi vers BigQuery")
    parser.add_argument("command", choices=["run", "expire", "daily"], nargs="?", default="run",
                        help="daily = run puis expire (exécution planifiée)")
    parser.add_argument("--config", default=str(Path(__file__).resolve().parent.parent / "config.yaml"))
    parser.add_argument("--source", action="append",
                        help="Collecteur à lancer (france_travail, google_jobs, adzuna, ats). Répétable.")
    parser.add_argument("--dry-run", action="store_true", help="Collecte sans écrire dans BigQuery")
    parser.add_argument("--preview", type=int, default=10, help="Nombre d'offres affichées en dry-run")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    if args.command == "run":
        return run(args, cfg)
    if args.command == "expire":
        return expire(args, cfg)
    code = run(args, cfg)
    if not args.dry_run:
        expire(args, cfg)
    return code


if __name__ == "__main__":
    sys.exit(main())
