"""Écriture des résultats de collecte dans BigQuery.

Pour chaque source collectée :
  1. chargement des offres dans une table de staging temporaire (load job, pas de streaming) ;
  2. script SQL : historique (offer_snapshots) des offres nouvelles ou modifiées,
     MERGE des entreprises, MERGE des offres, marquage des offres retirées,
     journal dans scrape_runs ;
  3. suppression de la table de staging.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

from google.cloud import bigquery

from .models import CollectResult

log = logging.getLogger(__name__)

F = bigquery.SchemaField
STAGING_SCHEMA = [
    F("offer_id", "STRING"), F("source_id", "STRING"), F("external_id", "STRING"),
    F("url", "STRING"), F("apply_url", "STRING"), F("title", "STRING"),
    F("normalized_title", "STRING"), F("job_family", "STRING"), F("rome_code", "STRING"),
    F("description", "STRING"), F("seniority", "STRING"),
    F("experience_years_min", "INT64"), F("experience_years_max", "INT64"),
    F("education_level", "STRING"),
    F("skills", "STRING", mode="REPEATED"), F("languages", "STRING", mode="REPEATED"),
    F("company_id", "STRING"), F("company_name_raw", "STRING"), F("company_normalized", "STRING"),
    F("company_website", "STRING"), F("company_is_agency", "BOOL"),
    F("contract_type", "STRING"), F("work_time", "STRING"), F("remote_policy", "STRING"),
    F("location_raw", "STRING"), F("city", "STRING"), F("postal_code", "STRING"),
    F("region", "STRING"), F("country", "STRING"),
    F("latitude", "FLOAT64"), F("longitude", "FLOAT64"),
    F("salary_min", "FLOAT64"), F("salary_max", "FLOAT64"), F("salary_currency", "STRING"),
    F("salary_period", "STRING"), F("salary_raw", "STRING"),
    F("published_at", "TIMESTAMP"), F("expires_at", "TIMESTAMP"),
    F("applicants_count", "INT64"), F("content_hash", "STRING"),
    F("duplicate_group_id", "STRING"), F("raw_payload", "STRING"),
]

# Colonnes recopiées telles quelles depuis le staging
_SIMPLE = [
    "external_id", "url", "apply_url", "title", "normalized_title", "job_family", "rome_code",
    "description", "seniority", "experience_years_min", "experience_years_max", "education_level",
    "skills", "languages", "company_id", "company_name_raw", "contract_type", "work_time",
    "remote_policy", "location_raw", "city", "postal_code", "region", "country",
    "salary_currency", "salary_period", "salary_raw", "expires_at", "applicants_count",
    "content_hash", "duplicate_group_id",
]
_COMPUTED = {
    "geo": "IF(S.latitude IS NULL OR S.longitude IS NULL, NULL, SAFE.ST_GEOGPOINT(S.longitude, S.latitude))",
    "salary_min": "CAST(ROUND(S.salary_min, 2) AS NUMERIC)",
    "salary_max": "CAST(ROUND(S.salary_max, 2) AS NUMERIC)",
    "raw_payload": "SAFE.PARSE_JSON(S.raw_payload)",
}

_REMOVAL_FILTER = """
  source_id = @source_id AND status = 'active' AND last_seen_at < @run_ts
  AND (@complete_all OR company_id IN UNNEST(@company_ids))
"""


def _merge_sql(ds: str) -> str:
    update_set = ",\n      ".join(
        [f"{c} = S.{c}" for c in _SIMPLE]
        + [f"{c} = {expr}" for c, expr in _COMPUTED.items()]
        + ["published_at = COALESCE(T.published_at, S.published_at)",
           "last_seen_at = @run_ts", "status = 'active'", "updated_at = CURRENT_TIMESTAMP()"]
    )
    insert_cols = ["offer_id", "source_id"] + _SIMPLE + list(_COMPUTED) + [
        "published_at", "first_seen_at", "last_seen_at", "status", "ingested_at"]
    insert_vals = ["S.offer_id", "S.source_id"] + [f"S.{c}" for c in _SIMPLE] + list(_COMPUTED.values()) + [
        "S.published_at", "@run_ts", "@run_ts", "'active'", "CURRENT_TIMESTAMP()"]
    return f"""
MERGE `{ds}.offers` T
USING S
ON T.offer_id = S.offer_id
WHEN MATCHED THEN UPDATE SET
      {update_set}
WHEN NOT MATCHED THEN INSERT ({", ".join(insert_cols)})
VALUES ({", ".join(insert_vals)});
"""


def _script(ds: str, stg: str) -> str:
    return f"""
DECLARE n_found, n_new, n_updated, n_removed INT64;

CREATE TEMP TABLE S AS
SELECT * EXCEPT (rn) FROM (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY offer_id ORDER BY published_at DESC) AS rn
  FROM `{stg}`
) WHERE rn = 1;

SET n_found = (SELECT COUNT(*) FROM S);
SET (n_new, n_updated) = (
  SELECT AS STRUCT COUNTIF(T.offer_id IS NULL),
         COUNTIF(T.offer_id IS NOT NULL AND (T.content_hash != S.content_hash OR T.status != 'active'))
  FROM S LEFT JOIN `{ds}.offers` T USING (offer_id)
);

-- Historique : nouvelles offres, offres modifiées ou revenues en ligne
INSERT INTO `{ds}.offer_snapshots`
  (offer_id, snapshot_at, run_id, status, title, salary_min, salary_max, salary_currency,
   applicants_count, content_hash, raw_payload)
SELECT S.offer_id, @run_ts, @run_id, 'active', S.title,
       CAST(ROUND(S.salary_min, 2) AS NUMERIC), CAST(ROUND(S.salary_max, 2) AS NUMERIC),
       S.salary_currency, S.applicants_count, S.content_hash, SAFE.PARSE_JSON(S.raw_payload)
FROM S LEFT JOIN `{ds}.offers` T USING (offer_id)
WHERE T.offer_id IS NULL
   OR T.content_hash != S.content_hash
   OR T.status != 'active'
   OR IFNULL(T.applicants_count, -1) != IFNULL(S.applicants_count, -1);

-- Entreprises
MERGE `{ds}.companies` T
USING (
  SELECT company_id,
         ANY_VALUE(company_name_raw) AS name,
         ANY_VALUE(company_normalized) AS normalized_name,
         ANY_VALUE(company_website) AS website,
         LOGICAL_OR(company_is_agency) AS is_agency
  FROM S WHERE company_id IS NOT NULL
  GROUP BY company_id
) C
ON T.company_id = C.company_id
WHEN MATCHED THEN UPDATE SET
  website = COALESCE(T.website, C.website),
  is_recruitment_agency = COALESCE(T.is_recruitment_agency, C.is_agency),
  updated_at = CURRENT_TIMESTAMP()
WHEN NOT MATCHED THEN INSERT
  (company_id, name, normalized_name, website, is_recruitment_agency, created_at)
  VALUES (C.company_id, C.name, C.normalized_name, C.website, C.is_agency, CURRENT_TIMESTAMP());

-- Offres
{_merge_sql(ds)}

-- Offres disparues d'un périmètre lu en entier
SET n_removed = (SELECT COUNT(*) FROM `{ds}.offers` WHERE {_REMOVAL_FILTER});

INSERT INTO `{ds}.offer_snapshots`
  (offer_id, snapshot_at, run_id, status, title, salary_min, salary_max, salary_currency,
   applicants_count, content_hash)
SELECT offer_id, @run_ts, @run_id, 'removed', title, salary_min, salary_max, salary_currency,
       applicants_count, content_hash
FROM `{ds}.offers` WHERE {_REMOVAL_FILTER};

UPDATE `{ds}.offers` SET status = 'removed', updated_at = CURRENT_TIMESTAMP()
WHERE {_REMOVAL_FILTER};

-- Journal
INSERT INTO `{ds}.scrape_runs`
  (run_id, source_id, search_query, search_location, query_params, started_at, finished_at,
   status, offers_found, offers_new, offers_updated, offers_removed, error_message)
VALUES (@run_id, @source_id, @search_query, NULL, SAFE.PARSE_JSON(@query_params), @run_ts,
        @finished_at, @status, n_found, n_new, n_updated, n_removed, @error_message);

SELECT n_found AS found, n_new AS created, n_updated AS updated, n_removed AS removed;
"""


class BigQueryWriter:
    def __init__(self, project: str, dataset: str = "job_offers", location: str = "EU"):
        self.client = bigquery.Client(project=project, location=location)
        self.project = project
        self.dataset = f"{project}.{dataset}"
        self.location = location

    def write(self, result: CollectResult) -> dict:
        run_id = f"{result.source_id}-{result.started_at:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
        stg = f"{self.dataset}._stg_{run_id.replace('-', '_')}"

        table = bigquery.Table(stg, schema=STAGING_SCHEMA)
        table.expires = datetime.now(timezone.utc) + timedelta(hours=6)
        self.client.create_table(table)
        try:
            rows = [o.to_row() for o in result.offers]
            if rows:
                job = self.client.load_table_from_json(
                    rows, stg,
                    job_config=bigquery.LoadJobConfig(
                        schema=STAGING_SCHEMA,
                        write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
                    ),
                )
                job.result()

            params = [
                bigquery.ScalarQueryParameter("run_id", "STRING", run_id),
                bigquery.ScalarQueryParameter("run_ts", "TIMESTAMP", result.started_at),
                bigquery.ScalarQueryParameter("finished_at", "TIMESTAMP",
                                              result.finished_at or datetime.now(timezone.utc)),
                bigquery.ScalarQueryParameter("source_id", "STRING", result.source_id),
                bigquery.ScalarQueryParameter("complete_all", "BOOL", result.complete_all),
                bigquery.ArrayQueryParameter("company_ids", "STRING", result.complete_company_ids),
                bigquery.ScalarQueryParameter("search_query", "STRING", " | ".join(result.queries)[:10000]),
                bigquery.ScalarQueryParameter("query_params", "STRING",
                                              json.dumps(result.query_params, ensure_ascii=False, default=str)),
                bigquery.ScalarQueryParameter("status", "STRING", result.status),
                bigquery.ScalarQueryParameter("error_message", "STRING",
                                              "\n".join(result.errors)[:10000] or None),
            ]
            job = self.client.query(_script(self.dataset, stg),
                                    job_config=bigquery.QueryJobConfig(query_parameters=params))
            stats = dict(next(iter(job.result())).items())
        finally:
            self.client.delete_table(stg, not_found_ok=True)
        stats["run_id"] = run_id
        return stats

    def expire(self, source_id: str, days: int) -> int:
        """Marque 'expired' les offres non revues depuis `days` jours ou dont la date limite est passée."""
        where = f"""
          source_id = @source_id AND status = 'active'
          AND (expires_at < CURRENT_TIMESTAMP()
               OR last_seen_at < TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @days DAY))
        """
        sql = f"""
        DECLARE n INT64 DEFAULT (SELECT COUNT(*) FROM `{self.dataset}.offers` WHERE {where});
        INSERT INTO `{self.dataset}.offer_snapshots`
          (offer_id, snapshot_at, status, title, salary_min, salary_max, salary_currency, content_hash)
        SELECT offer_id, CURRENT_TIMESTAMP(), 'expired', title, salary_min, salary_max,
               salary_currency, content_hash
        FROM `{self.dataset}.offers` WHERE {where};
        UPDATE `{self.dataset}.offers` SET status = 'expired', updated_at = CURRENT_TIMESTAMP() WHERE {where};
        SELECT n;
        """
        job = self.client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=[
            bigquery.ScalarQueryParameter("source_id", "STRING", source_id),
            bigquery.ScalarQueryParameter("days", "INT64", days),
        ]))
        return next(iter(job.result()))[0]
