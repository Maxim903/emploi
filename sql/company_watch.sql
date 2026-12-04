-- Dataset des entreprises surveillées
-- Projet : dev-ledeman | Région : EU (même région que job_offers, pour les jointures)
-- Ce script peut être relancé sans risque.

CREATE SCHEMA IF NOT EXISTS `dev-ledeman.company_watch`
OPTIONS (
  location = 'EU',
  description = "Entreprises et cabinets surveillés : identité, pays, page carrières, priorité"
);

-- Normalisation du nom : identique à collector/normalize.py::normalize_company
CREATE OR REPLACE FUNCTION `dev-ledeman.company_watch.normalize_company`(name STRING)
RETURNS STRING
OPTIONS (description = "Nom normalisé (minuscules, sans accents ni forme juridique) — même règle que le collecteur")
AS (
  NULLIF(TRIM(REGEXP_REPLACE(
    REGEXP_REPLACE(
      REGEXP_REPLACE(
        LOWER(REGEXP_REPLACE(NORMALIZE(name, NFKD), r'\p{M}', '')),
        r'\b(sas|sasu|sarl|eurl|sa|sca|snc|sci|selarl|selas|scp|gie|inc|ltd|llc|gmbh|plc|corp|co)\b\.?', ' '),
      r'[^a-z0-9]+', ' '),
    r'\s+', ' ')), '')
);

-- Identifiant : identique à collector/normalize.py::company_id_for (même clé que job_offers.companies)
CREATE OR REPLACE FUNCTION `dev-ledeman.company_watch.company_id`(name STRING)
RETURNS STRING
OPTIONS (description = "Identifiant d'entreprise partagé avec job_offers.companies.company_id")
AS (
  IF(`dev-ledeman.company_watch.normalize_company`(name) IS NULL, NULL,
     SUBSTR(TO_HEX(SHA256(CONCAT('company', '\x1f', `dev-ledeman.company_watch.normalize_company`(name)))), 1, 16))
);

-- Référentiel des pays (ISO 3166-1 alpha-2)
CREATE TABLE IF NOT EXISTS `dev-ledeman.company_watch.countries` (
  country_code  STRING NOT NULL OPTIONS (description = "Code ISO 3166-1 alpha-2, ex. FR"),
  name_fr       STRING NOT NULL,
  name_en       STRING NOT NULL,
  continent     STRING NOT NULL OPTIONS (description = "Europe | Amérique du Nord | Amérique du Sud | Afrique | Asie | Océanie | Moyen-Orient"),
  is_eu         BOOL   NOT NULL OPTIONS (description = "Membre de l'Union européenne")
)
OPTIONS (description = "Référentiel des pays utilisé pour contrôler watched_companies.country");

-- Entreprises surveillées
CREATE TABLE IF NOT EXISTS `dev-ledeman.company_watch.watched_companies` (
  company_id            STRING    NOT NULL OPTIONS (description = "company_watch.company_id(name) : même clé que job_offers.companies"),
  name                  STRING    NOT NULL OPTIONS (description = "Nom de l'entreprise ou du cabinet"),
  aliases               ARRAY<STRING>      OPTIONS (description = "Autres noms : sigle, nom commercial, enseignes"),
  country               STRING    NOT NULL OPTIONS (description = "Pays où se trouve l'entreprise (siège), code ISO alpha-2 -> countries.country_code"),
  city                  STRING             OPTIONS (description = "Ville du siège"),
  address               STRING             OPTIONS (description = "Adresse du siège"),
  website               STRING,
  careers_url           STRING             OPTIONS (description = "Page carrières / recrutement"),
  linkedin_url          STRING,
  registration_id       STRING             OPTIONS (description = "Identifiant légal : SIREN en France, numéro d'entreprise ailleurs"),
  industry              STRING             OPTIONS (description = "Secteur d'activité"),
  size_range            STRING             OPTIONS (description = "Tranche d'effectif, ex. '51-200'"),
  is_recruitment_agency BOOL      NOT NULL OPTIONS (description = "Vrai pour un cabinet de recrutement"),
  ats_provider          STRING             OPTIONS (description = "Logiciel de recrutement : greenhouse | lever | smartrecruiters | recruitee | workable (vide = non collecté automatiquement)"),
  ats_board_id          STRING             OPTIONS (description = "Identifiant de l'entreprise dans l'ATS (visible dans l'URL des offres)"),
  ats_region            STRING             OPTIONS (description = "'eu' pour Lever Europe"),
  priority              INT64              OPTIONS (description = "1 = haute, 2 = moyenne, 3 = basse"),
  tags                  ARRAY<STRING>      OPTIONS (description = "Étiquettes libres : concurrent, client, prospect..."),
  notes                 STRING,
  is_active             BOOL      NOT NULL OPTIONS (description = "Surveillance active"),
  added_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP() NOT NULL,
  updated_at            TIMESTAMP
)
CLUSTER BY country, company_id
OPTIONS (description = "Entreprises et cabinets que l'on surveille ; le collecteur ATS lit cette table");

ALTER TABLE `dev-ledeman.company_watch.watched_companies`
  ADD COLUMN IF NOT EXISTS aliases ARRAY<STRING> OPTIONS (description = "Autres noms : sigle, nom commercial, enseignes");

-- Correspondance identifiant d'offre -> entreprise surveillée (nom officiel + alias)
CREATE OR REPLACE VIEW `dev-ledeman.company_watch.v_company_id_map`
OPTIONS (description = "Tous les company_id (nom officiel et alias) rattachés à une entreprise surveillée")
AS
SELECT company_id AS watched_company_id, company_id AS match_company_id, name AS matched_name, FALSE AS is_alias
FROM `dev-ledeman.company_watch.watched_companies`
UNION DISTINCT
SELECT w.company_id, `dev-ledeman.company_watch.company_id`(a), a, TRUE
FROM `dev-ledeman.company_watch.watched_companies` w, UNNEST(w.aliases) a
WHERE `dev-ledeman.company_watch.company_id`(a) IS NOT NULL;

-- Vue : entreprises surveillées, nom du pays, contrôle du code pays et offres collectées
CREATE OR REPLACE VIEW `dev-ledeman.company_watch.v_watched_companies`
OPTIONS (description = "Entreprises surveillées avec pays, contrôle de saisie et statistiques d'offres")
AS
WITH offer_stats AS (
  SELECT
    m.watched_company_id                                              AS company_id,
    COUNT(DISTINCT IF(o.status = 'active', o.offer_id, NULL))         AS active_offers,
    COUNT(DISTINCT IF(o.first_seen_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY), o.offer_id, NULL)) AS new_offers_30d,
    COUNT(DISTINCT o.offer_id)                                        AS total_offers,
    MAX(o.first_seen_at)                                              AS last_new_offer_at
  FROM `dev-ledeman.job_offers.offers` o
  JOIN `dev-ledeman.company_watch.v_company_id_map` m ON m.match_company_id = o.company_id
  GROUP BY 1
)
SELECT
  w.company_id, w.name, w.aliases, w.country,
  c.name_fr                         AS country_name,
  c.continent,
  c.is_eu,
  c.country_code IS NOT NULL        AS country_is_valid,
  w.city, w.website, w.careers_url, w.industry, w.size_range,
  w.is_recruitment_agency, w.ats_provider, w.ats_board_id, w.priority, w.tags, w.is_active,
  IFNULL(s.active_offers, 0)        AS active_offers,
  IFNULL(s.new_offers_30d, 0)       AS new_offers_30d,
  IFNULL(s.total_offers, 0)         AS total_offers,
  s.last_new_offer_at,
  w.added_at, w.updated_at
FROM `dev-ledeman.company_watch.watched_companies` w
LEFT JOIN `dev-ledeman.company_watch.countries` c ON c.country_code = UPPER(w.country)
LEFT JOIN offer_stats s USING (company_id);

-- Vue : offres des entreprises surveillées (toutes sources : France Travail, Google Jobs, Adzuna, sites carrières)
CREATE OR REPLACE VIEW `dev-ledeman.company_watch.v_watched_offers`
OPTIONS (description = "Offres d'emploi publiées par les entreprises surveillées, toutes sources confondues")
AS
SELECT
  w.name                AS company,
  w.country             AS company_country,
  c.name_fr             AS company_country_name,
  w.priority,
  o.offer_id, o.source_id, o.title, o.job_family, o.contract_type, o.remote_policy, o.seniority,
  o.city                AS offer_city,
  o.country             AS offer_country,
  o.salary_min, o.salary_max, o.salary_currency, o.salary_period,
  o.status, o.url, o.published_at, o.first_seen_at, o.last_seen_at,
  o.company_name_raw    AS offer_company_name,
  m.is_alias            AS matched_by_alias
FROM `dev-ledeman.company_watch.watched_companies` w
JOIN `dev-ledeman.company_watch.v_company_id_map` m ON m.watched_company_id = w.company_id
JOIN `dev-ledeman.job_offers.offers` o ON o.company_id = m.match_company_id
LEFT JOIN `dev-ledeman.company_watch.countries` c ON c.country_code = UPPER(w.country)
WHERE w.is_active;

-- Pays
INSERT INTO `dev-ledeman.company_watch.countries` (country_code, name_fr, name_en, continent, is_eu)
SELECT * FROM UNNEST([
  STRUCT('FR' AS country_code, 'France' AS name_fr, 'France' AS name_en, 'Europe' AS continent, TRUE AS is_eu),
  ('BE','Belgique','Belgium','Europe',TRUE), ('LU','Luxembourg','Luxembourg','Europe',TRUE),
  ('DE','Allemagne','Germany','Europe',TRUE), ('NL','Pays-Bas','Netherlands','Europe',TRUE),
  ('ES','Espagne','Spain','Europe',TRUE), ('IT','Italie','Italy','Europe',TRUE),
  ('PT','Portugal','Portugal','Europe',TRUE), ('IE','Irlande','Ireland','Europe',TRUE),
  ('AT','Autriche','Austria','Europe',TRUE), ('PL','Pologne','Poland','Europe',TRUE),
  ('SE','Suède','Sweden','Europe',TRUE), ('DK','Danemark','Denmark','Europe',TRUE),
  ('FI','Finlande','Finland','Europe',TRUE), ('GR','Grèce','Greece','Europe',TRUE),
  ('CZ','Tchéquie','Czechia','Europe',TRUE), ('RO','Roumanie','Romania','Europe',TRUE),
  ('HU','Hongrie','Hungary','Europe',TRUE), ('BG','Bulgarie','Bulgaria','Europe',TRUE),
  ('HR','Croatie','Croatia','Europe',TRUE), ('SK','Slovaquie','Slovakia','Europe',TRUE),
  ('SI','Slovénie','Slovenia','Europe',TRUE), ('EE','Estonie','Estonia','Europe',TRUE),
  ('LV','Lettonie','Latvia','Europe',TRUE), ('LT','Lituanie','Lithuania','Europe',TRUE),
  ('CY','Chypre','Cyprus','Europe',TRUE), ('MT','Malte','Malta','Europe',TRUE),
  ('CH','Suisse','Switzerland','Europe',FALSE), ('GB','Royaume-Uni','United Kingdom','Europe',FALSE),
  ('NO','Norvège','Norway','Europe',FALSE), ('MC','Monaco','Monaco','Europe',FALSE),
  ('US','États-Unis','United States','Amérique du Nord',FALSE), ('CA','Canada','Canada','Amérique du Nord',FALSE),
  ('MX','Mexique','Mexico','Amérique du Nord',FALSE), ('BR','Brésil','Brazil','Amérique du Sud',FALSE),
  ('AR','Argentine','Argentina','Amérique du Sud',FALSE), ('CL','Chili','Chile','Amérique du Sud',FALSE),
  ('CO','Colombie','Colombia','Amérique du Sud',FALSE),
  ('MA','Maroc','Morocco','Afrique',FALSE), ('TN','Tunisie','Tunisia','Afrique',FALSE),
  ('DZ','Algérie','Algeria','Afrique',FALSE), ('SN','Sénégal','Senegal','Afrique',FALSE),
  ('CI',"Côte d'Ivoire",'Ivory Coast','Afrique',FALSE), ('CM','Cameroun','Cameroon','Afrique',FALSE),
  ('BJ','Bénin','Benin','Afrique',FALSE), ('TG','Togo','Togo','Afrique',FALSE),
  ('GA','Gabon','Gabon','Afrique',FALSE), ('CD','RD Congo','DR Congo','Afrique',FALSE),
  ('MG','Madagascar','Madagascar','Afrique',FALSE), ('MU','Maurice','Mauritius','Afrique',FALSE),
  ('EG','Égypte','Egypt','Afrique',FALSE), ('NG','Nigeria','Nigeria','Afrique',FALSE),
  ('KE','Kenya','Kenya','Afrique',FALSE), ('ZA','Afrique du Sud','South Africa','Afrique',FALSE),
  ('AE','Émirats arabes unis','United Arab Emirates','Moyen-Orient',FALSE),
  ('SA','Arabie saoudite','Saudi Arabia','Moyen-Orient',FALSE), ('QA','Qatar','Qatar','Moyen-Orient',FALSE),
  ('IL','Israël','Israel','Moyen-Orient',FALSE), ('TR','Turquie','Turkey','Moyen-Orient',FALSE),
  ('IN','Inde','India','Asie',FALSE), ('CN','Chine','China','Asie',FALSE),
  ('JP','Japon','Japan','Asie',FALSE), ('KR','Corée du Sud','South Korea','Asie',FALSE),
  ('SG','Singapour','Singapore','Asie',FALSE), ('HK','Hong Kong','Hong Kong','Asie',FALSE),
  ('TW','Taïwan','Taiwan','Asie',FALSE), ('VN','Viêt Nam','Vietnam','Asie',FALSE),
  ('PH','Philippines','Philippines','Asie',FALSE),
  ('AU','Australie','Australia','Océanie',FALSE), ('NZ','Nouvelle-Zélande','New Zealand','Océanie',FALSE)
]) AS s
WHERE s.country_code NOT IN (SELECT country_code FROM `dev-ledeman.company_watch.countries`);
