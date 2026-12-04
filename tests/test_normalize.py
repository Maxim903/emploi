from datetime import datetime, timezone

import pytest

from collector import normalize as nz


@pytest.mark.parametrize("text,expected", [
    ("Annuel de 35000.00 Euros à 45000.00 Euros sur 12 mois", (35000, 45000, "EUR", "year")),
    ("Mensuel de 1801.80 Euros sur 12 mois", (1801.8, 1801.8, "EUR", "month")),
    ("Horaire de 11.88 Euros sur 12 mois", (11.88, 11.88, "EUR", "hour")),
    ("45-55 k€ brut annuel", (45000, 55000, "EUR", "year")),
    ("45 000 € – 55 000 € par an", (45000, 55000, "EUR", "year")),
    ("500 € / jour", (500, 500, "EUR", "day")),
    ("De 2 500,00 à 3 000,00 € par mois", (2500, 3000, "EUR", "month")),
    ("60K–80K $ a year", (60000, 80000, "USD", "year")),
    ("selon profil", (None, None, None, None)),
])
def test_parse_salary(text, expected):
    assert nz.parse_salary(text) == expected


@pytest.mark.parametrize("title,expected", [
    ("Juriste droit social (H/F)", "juriste droit social"),
    ("Avocat collaborateur F/H - CDI Paris", "avocat collaborateur"),
    ("Paralegal H/F/X", "paralegal"),
])
def test_normalize_title(title, expected):
    assert nz.normalize_title(title) == expected


def test_company_normalization_and_agency():
    assert nz.normalize_company("Cabinet Dupont & Associés SAS") == "cabinet dupont associes"
    assert nz.company_id_for("ACME SAS") == nz.company_id_for("Acme")
    assert nz.looks_like_agency("Adecco Médical")
    assert not nz.looks_like_agency("Société Générale")


@pytest.mark.parametrize("texts,expected", [
    (("Contrat en alternance - Juriste",), "alternance"),
    (("Stage juriste 6 mois",), "stage"),
    (("CDD de 6 mois",), "CDD"),
    (("Permanent contract",), "CDI"),
    (("Mission freelance",), "freelance"),
    (("Juriste",), None),
])
def test_classify_contract(texts, expected):
    assert nz.classify_contract(*texts) == expected


def test_classify_remote_and_seniority():
    assert nz.classify_remote("Poste 100% télétravail") == "full_remote"
    assert nz.classify_remote("2 jours de télétravail par semaine") == "hybrid"
    assert nz.classify_seniority("Juriste senior") == "senior"
    assert nz.classify_seniority("Directeur juridique") == "executive"
    assert nz.classify_seniority("Juriste", 1) == "junior"
    assert nz.classify_seniority("Juriste", 3) == "mid"


def test_job_family():
    assert nz.classify_job_family("Juriste en droit des affaires") == "juridique"
    assert nz.classify_job_family("Chef d'équipe", "K1903") == "juridique"
    assert nz.classify_job_family("Opérateur", "H2903") == "industrie"
    assert nz.classify_job_family("Data engineer") == "data"


def test_relative_dates():
    now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    assert nz.parse_relative_date("il y a 3 jours", now) == datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    assert nz.parse_relative_date("5 hours ago", now) == datetime(2026, 12, 4, 7, tzinfo=timezone.utc)
    assert nz.parse_relative_date("30+ days ago", now).day == 4
    assert nz.parse_relative_date("il y a 1 mois", now).month == 11


def test_regions_and_years():
    assert nz.region_from("75015") == "Île-de-France"
    assert nz.region_from("69") == "Auvergne-Rhône-Alpes"
    assert nz.region_from("97400") == "La Réunion"
    assert nz.region_from("20090") == "Corse"
    assert nz.parse_years("Expérience exigée de 3 An(s)") == 3
    assert nz.parse_years("6 Mois") == 0.5


def test_strip_html():
    assert nz.strip_html("&lt;p&gt;Bonjour&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Droit&lt;/li&gt;&lt;/ul&gt;") == "Bonjour\n- Droit"


def test_strict_contract_ignores_english_noise():
    desc = "Engage prospects at every stage of the journey. Work with contractors and early-stage startups."
    assert nz.classify_contract(desc, strict=True) is None
    assert nz.classify_contract("Poste en CDI basé à Lyon", strict=True) == "CDI"
    assert nz.classify_contract("Stage de 6 mois à partir de janvier", strict=True) == "stage"


def test_seniority_manager_is_not_lead():
    assert nz.classify_seniority("Customer Success Manager") is None
    assert nz.classify_seniority("Engineering Manager") == "lead"
    assert nz.classify_seniority("Responsable juridique") == "lead"


def test_job_family_word_boundaries():
    assert nz.classify_job_family("Game Designer - Adventure") is None
    assert nz.classify_job_family("Internal Auditor") == "finance_comptabilite"


@pytest.mark.parametrize("text,expected", [
    ("Paris, France", ("Paris", "FR", False)),
    ("Amsterdam, The Netherlands; Germany, Remote", ("Amsterdam", "NL", True)),
    ("California, USA, Remote; Texas, USA, Remote", ("California", "US", True)),
    ("Austria, Remote ; Germany, Remote", (None, "AT", True)),
    ("Bangalore, India", ("Bangalore", "IN", False)),
    ("New York", ("New York", None, False)),
])
def test_parse_location(text, expected):
    assert nz.parse_location(text) == expected
