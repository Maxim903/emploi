-- Dataset de suivi des offres d'emploi publiées sur le web
-- Projet : dev-ledeman | Région : EU

CREATE SCHEMA IF NOT EXISTS `dev-ledeman.job_offers`
OPTIONS (
  location = 'EU',
  description = "Suivi des offres d'emploi publiées sur le web (job boards, LinkedIn, Google Jobs, sites carrières, cabinets de recrutement)"
);

-- 1. Référentiel des sources collectées
CREATE TABLE IF NOT EXISTS `dev-ledeman.job_offers.sources` (
  source_id      STRING    NOT NULL OPTIONS (description = "Identifiant court de la source, ex. 'linkedin', 'indeed_fr', 'wttj'"),
  name           STRING    NOT NULL OPTIONS (description = "Nom affiché de la source"),
  source_type    STRING    NOT NULL OPTIONS (description = "job_board | social_network | aggregator | career_site | recruitment_agency | public_service | other"),
  base_url       STRING             OPTIONS (description = "URL racine de la source"),
  country        STRING             OPTIONS (description = "Pays principal couvert (ISO 3166-1 alpha-2)"),
  collection_method STRING          OPTIONS (description = "api | scraping | rss | manual | partner_feed"),
  is_active      BOOL      NOT NULL OPTIONS (description = "Source actuellement collectée"),
  notes          STRING,
  created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP() NOT NULL,
  updated_at     TIMESTAMP
)
OPTIONS (description = "Référentiel des sites et canaux où les offres sont collectées");

-- 2. Référentiel des entreprises qui recrutent
CREATE TABLE IF NOT EXISTS `dev-ledeman.job_offers.companies` (
  company_id       STRING    NOT NULL OPTIONS (description = "Identifiant interne (hash du nom normalisé ou SIREN)"),
  name             STRING    NOT NULL OPTIONS (description = "Raison sociale / nom d'usage"),
  normalized_name  STRING             OPTIONS (description = "Nom normalisé pour le dédoublonnage (minuscules, sans accents ni forme juridique)"),
  siren            STRING             OPTIONS (description = "Numéro SIREN si entreprise française"),
  website          STRING,
  linkedin_url     STRING,
  industry         STRING             OPTIONS (description = "Secteur d'activité"),
  size_range       STRING             OPTIONS (description = "Tranche d'effectif, ex. '11-50', '201-500'"),
  hq_city          STRING,
  hq_country       STRING             OPTIONS (description = "ISO 3166-1 alpha-2"),
  is_recruitment_agency BOOL          OPTIONS (description = "Vrai si cabinet de recrutement / ESN qui publie pour un client"),
  created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP() NOT NULL,
  updated_at       TIMESTAMP
)
CLUSTER BY normalized_name
OPTIONS (description = "Entreprises et cabinets publiant des offres");

-- 3. Offres d'emploi (une ligne par offre et par source, état le plus récent)
CREATE TABLE IF NOT EXISTS `dev-ledeman.job_offers.offers` (
  offer_id             STRING    NOT NULL OPTIONS (description = "Identifiant interne : hash(source_id, external_id)"),
  source_id            STRING    NOT NULL OPTIONS (description = "FK -> sources.source_id"),
  external_id          STRING             OPTIONS (description = "Identifiant de l'offre sur la source"),
  url                  STRING    NOT NULL OPTIONS (description = "URL de l'offre"),
  apply_url            STRING             OPTIONS (description = "URL de candidature si différente"),

  -- Poste
  title                STRING    NOT NULL OPTIONS (description = "Intitulé brut"),
  normalized_title     STRING             OPTIONS (description = "Intitulé normalisé"),
  job_family           STRING             OPTIONS (description = "Famille de métier, ex. juridique, data, commercial"),
  rome_code            STRING             OPTIONS (description = "Code ROME France Travail si disponible"),
  description          STRING             OPTIONS (description = "Texte complet de l'annonce"),
  seniority            STRING             OPTIONS (description = "intern | junior | mid | senior | lead | executive"),
  experience_years_min INT64,
  experience_years_max INT64,
  education_level      STRING             OPTIONS (description = "Niveau d'études demandé, ex. Bac+5"),
  skills               ARRAY<STRING>      OPTIONS (description = "Compétences extraites"),
  languages            ARRAY<STRING>      OPTIONS (description = "Langues demandées"),

  -- Employeur
  company_id           STRING             OPTIONS (description = "FK -> companies.company_id"),
  company_name_raw     STRING             OPTIONS (description = "Nom de l'employeur tel qu'affiché"),

  -- Contrat
  contract_type        STRING             OPTIONS (description = "CDI | CDD | interim | freelance | alternance | stage | other"),
  work_time            STRING             OPTIONS (description = "full_time | part_time"),
  remote_policy        STRING             OPTIONS (description = "on_site | hybrid | full_remote"),

  -- Localisation
  location_raw         STRING             OPTIONS (description = "Lieu tel qu'affiché"),
  city                 STRING,
  postal_code          STRING,
  region               STRING,
  country              STRING             OPTIONS (description = "ISO 3166-1 alpha-2"),
  geo                  GEOGRAPHY          OPTIONS (description = "Point géographique du lieu de travail"),

  -- Rémunération
  salary_min           NUMERIC,
  salary_max           NUMERIC,
  salary_currency      STRING             OPTIONS (description = "ISO 4217, ex. EUR"),
  salary_period        STRING             OPTIONS (description = "hour | day | month | year"),
  salary_raw           STRING             OPTIONS (description = "Texte brut de la rémunération"),

  -- Cycle de vie
  published_at         TIMESTAMP          OPTIONS (description = "Date de publication annoncée par la source"),
  expires_at           TIMESTAMP,
  first_seen_at        TIMESTAMP NOT NULL OPTIONS (description = "Première collecte"),
  last_seen_at         TIMESTAMP NOT NULL OPTIONS (description = "Dernière collecte où l'offre était en ligne"),
  status               STRING    NOT NULL OPTIONS (description = "active | expired | removed | filled"),
  applicants_count     INT64              OPTIONS (description = "Nombre de candidats affiché (LinkedIn, etc.)"),

  -- Dédoublonnage et traçabilité
  content_hash         STRING             OPTIONS (description = "Hash du contenu pour détecter les modifications"),
  duplicate_group_id   STRING             OPTIONS (description = "Regroupe la même offre publiée sur plusieurs sources"),
  raw_payload          JSON               OPTIONS (description = "Données brutes collectées"),
  ingested_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP() NOT NULL,
  updated_at           TIMESTAMP
)
PARTITION BY DATE(first_seen_at)
CLUSTER BY source_id, country, contract_type, job_family
OPTIONS (description = "Offres d'emploi collectées, état courant");

-- 4. Historique des changements d'une offre (salaire, statut, candidats...)
CREATE TABLE IF NOT EXISTS `dev-ledeman.job_offers.offer_snapshots` (
  offer_id          STRING    NOT NULL OPTIONS (description = "FK -> offers.offer_id"),
  snapshot_at       TIMESTAMP NOT NULL,
  run_id            STRING             OPTIONS (description = "FK -> scrape_runs.run_id"),
  status            STRING,
  title             STRING,
  salary_min        NUMERIC,
  salary_max        NUMERIC,
  salary_currency   STRING,
  applicants_count  INT64,
  content_hash      STRING,
  raw_payload       JSON
)
PARTITION BY DATE(snapshot_at)
CLUSTER BY offer_id
OPTIONS (description = "Historique des états successifs de chaque offre");

-- 5. Journal des collectes
CREATE TABLE IF NOT EXISTS `dev-ledeman.job_offers.scrape_runs` (
  run_id          STRING    NOT NULL,
  source_id       STRING    NOT NULL OPTIONS (description = "FK -> sources.source_id"),
  search_query    STRING             OPTIONS (description = "Mots-clés recherchés"),
  search_location STRING             OPTIONS (description = "Lieu recherché"),
  query_params    JSON               OPTIONS (description = "Paramètres complets de la recherche"),
  started_at      TIMESTAMP NOT NULL,
  finished_at     TIMESTAMP,
  status          STRING    NOT NULL OPTIONS (description = "running | success | partial | failed"),
  offers_found    INT64,
  offers_new      INT64,
  offers_updated  INT64,
  offers_removed  INT64,
  error_message   STRING
)
PARTITION BY DATE(started_at)
CLUSTER BY source_id
OPTIONS (description = "Journal d'exécution des collectes");

-- 6. Vue : offres actuellement en ligne
CREATE OR REPLACE VIEW `dev-ledeman.job_offers.v_active_offers`
OPTIONS (description = "Offres actives avec source et entreprise")
AS
SELECT
  o.offer_id, o.title, o.normalized_title, o.job_family,
  COALESCE(c.name, o.company_name_raw) AS company,
  o.contract_type, o.remote_policy, o.seniority,
  o.city, o.region, o.country,
  o.salary_min, o.salary_max, o.salary_currency, o.salary_period,
  s.name AS source, s.source_type, o.url,
  o.published_at, o.first_seen_at, o.last_seen_at,
  DATE_DIFF(CURRENT_DATE(), DATE(COALESCE(o.published_at, o.first_seen_at)), DAY) AS age_days
FROM `dev-ledeman.job_offers.offers` o
LEFT JOIN `dev-ledeman.job_offers.sources` s USING (source_id)
LEFT JOIN `dev-ledeman.job_offers.companies` c USING (company_id)
WHERE o.status = 'active';

-- Sources de départ
INSERT INTO `dev-ledeman.job_offers.sources` (source_id, name, source_type, base_url, country, collection_method, is_active)
SELECT * FROM UNNEST([
  STRUCT('linkedin' AS source_id, 'LinkedIn Jobs' AS name, 'social_network' AS source_type, 'https://www.linkedin.com/jobs' AS base_url, 'FR' AS country, 'scraping' AS collection_method, TRUE AS is_active),
  ('google_jobs',   'Google Jobs (via SerpApi)','aggregator',         'https://www.google.com/search?q=jobs', 'FR', 'api',      TRUE),
  ('indeed_fr',     'Indeed France',            'job_board',          'https://fr.indeed.com',                'FR', 'scraping', TRUE),
  ('welcome_jungle','Welcome to the Jungle',    'job_board',          'https://www.welcometothejungle.com',   'FR', 'scraping', TRUE),
  ('apec',          'APEC',                     'job_board',          'https://www.apec.fr',                  'FR', 'scraping', TRUE),
  ('france_travail','France Travail',           'public_service',     'https://www.francetravail.fr',         'FR', 'api',      TRUE),
  ('hellowork',     'HelloWork',                'job_board',          'https://www.hellowork.com',            'FR', 'scraping', TRUE),
  ('career_sites',  'Sites carrières entreprises','career_site',      NULL,                                   'FR', 'api',      TRUE),
  ('agencies',      'Cabinets de recrutement',  'recruitment_agency', NULL,                                   'FR', 'api',      TRUE),
  ('adzuna',        'Adzuna',                   'aggregator',         'https://www.adzuna.fr',                'FR', 'api',      TRUE)
]) AS s
WHERE s.source_id NOT IN (SELECT source_id FROM `dev-ledeman.job_offers.sources`);
