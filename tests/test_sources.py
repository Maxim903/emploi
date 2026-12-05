"""Tests des collecteurs sur des réponses d'exemple au format des API réelles."""
import base64
import json

from collector.sources.adzuna import AdzunaCollector
from collector.sources.ats import ATSCollector
from collector.sources.france_travail import FranceTravailCollector
from collector.sources.google_jobs import GoogleJobsCollector

FT_OFFER = {
    "id": "190XKZP",
    "intitule": "Juriste droit des affaires (H/F)",
    "description": "Au sein de la direction juridique... Télétravail 2 jours par semaine.",
    "dateCreation": "2026-11-28T10:12:45.000Z",
    "dateActualisation": "2026-12-01T08:00:00.000Z",
    "lieuTravail": {"libelle": "69 - LYON 03", "latitude": 45.76, "longitude": 4.85,
                    "codePostal": "69003", "commune": "69383"},
    "romeCode": "K1903", "romeLibelle": "Défense et conseil juridique",
    "entreprise": {"nom": "CABINET MARTIN SAS", "url": "https://cabinet-martin.fr"},
    "typeContrat": "CDI", "typeContratLibelle": "Contrat à durée indéterminée",
    "natureContrat": "Contrat travail",
    "experienceExige": "E", "experienceLibelle": "Expérience exigée de 3 An(s)",
    "formations": [{"niveauLibelle": "Bac+5 et plus ou équivalents"}],
    "langues": [{"libelle": "Anglais", "exigence": "E"}],
    "competences": [{"code": "1", "libelle": "Rédiger des contrats"},
                    {"code": "2", "libelle": "Droit des sociétés"}],
    "salaire": {"libelle": "Annuel de 42000.00 Euros à 50000.00 Euros sur 12 mois"},
    "dureeTravailLibelleConverti": "Temps plein",
    "alternance": False,
    "contact": {"urlPostulation": "https://cabinet-martin.fr/postuler"},
    "origineOffre": {"origine": "1", "urlOrigine": "https://candidat.francetravail.fr/offres/recherche/detail/190XKZP"},
}


def test_france_travail_parse():
    o = FranceTravailCollector.parse(FT_OFFER)
    assert o.source_id == "france_travail" and o.external_id == "190XKZP"
    assert o.city == "LYON 03" and o.postal_code == "69003" and o.region == "Auvergne-Rhône-Alpes"
    assert o.contract_type == "CDI" and o.work_time == "full_time" and o.remote_policy == "hybrid"
    assert (o.salary_min, o.salary_max, o.salary_period) == (42000, 50000, "year")
    assert o.experience_years_min == 3 and o.seniority == "mid"
    assert o.job_family == "juridique" and o.rome_code == "K1903"
    assert o.skills == ["Droit des sociétés", "Rédiger des contrats"] and o.languages == ["Anglais"]
    assert o.company_name == "CABINET MARTIN SAS" and o.company_is_agency is False
    row = o.to_row()
    assert row["normalized_title"] == "juriste droit des affaires"
    assert row["published_at"].startswith("2026-11-28T10:12:45")
    assert json.loads(row["raw_payload"])["id"] == "190XKZP"


def test_france_travail_alternance_and_interim():
    o = FranceTravailCollector.parse({**FT_OFFER, "alternance": True})
    assert o.contract_type == "alternance"
    o = FranceTravailCollector.parse({**FT_OFFER, "typeContrat": "MIS", "entreprise": {}})
    assert o.contract_type == "interim" and o.company_name is None


class FakeResponse:
    def __init__(self, status, payload, headers=None):
        self.status_code, self._payload, self.headers = status, payload, headers or {}
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class FakeHttp:
    """Simule l'API France Travail : 320 offres, pagination par 150."""
    def __init__(self, total=320):
        self.total, self.calls = total, []

    def post(self, url, **kw):
        return FakeResponse(200, {"access_token": "tok", "expires_in": 1499})

    def get(self, url, params=None, headers=None, **kw):
        self.calls.append(params)
        start, end = map(int, params["range"].split("-"))
        end = min(end, self.total - 1)
        rows = [{**FT_OFFER, "id": f"ID{i}"} for i in range(start, end + 1)]
        status = 200 if end == self.total - 1 and start == 0 else 206
        return FakeResponse(status, {"resultats": rows},
                            {"Content-Range": f"offres {start}-{end}/{self.total}"})


def test_france_travail_pagination(monkeypatch):
    monkeypatch.setenv("FT_CLIENT_ID", "x")
    monkeypatch.setenv("FT_CLIENT_SECRET", "y")
    http = FakeHttp(320)
    res = FranceTravailCollector({"searches": [{"motsCles": "juriste"}]}, http=http).collect()
    assert len(res.offers) == 320
    assert [c["range"] for c in http.calls] == ["0-149", "150-299", "300-449"]
    assert res.complete_all and res.status == "success"


def test_france_travail_truncated_and_date_filter(monkeypatch):
    monkeypatch.setenv("FT_CLIENT_ID", "x")
    monkeypatch.setenv("FT_CLIENT_SECRET", "y")
    res = FranceTravailCollector({"searches": [{"motsCles": "a"}]}, http=FakeHttp(5000)).collect()
    assert len(res.offers) == 3150 and not res.complete_all
    res = FranceTravailCollector({"searches": [{"motsCles": "a", "publieeDepuis": 7}]}, http=FakeHttp(10)).collect()
    assert not res.complete_all


def test_france_travail_missing_credentials(monkeypatch):
    monkeypatch.delenv("FT_CLIENT_ID", raising=False)
    res = FranceTravailCollector({}).collect()
    assert res.skipped and "FT_CLIENT_ID" in res.skipped and not res.offers


def test_google_jobs_parse():
    job_id = base64.urlsafe_b64encode(json.dumps(
        {"job_title": "Juriste", "htidocid": "abc123XYZ==", "hl": "fr"}).encode()).decode().rstrip("=")
    job = {
        "title": "Juriste contrats IT H/F", "company_name": "Capgemini",
        "location": "Paris, France", "via": "LinkedIn",
        "description": "Vous rédigerez... Poste en CDI.",
        "detected_extensions": {"posted_at": "il y a 2 jours", "schedule_type": "Temps plein",
                                "salary": "50 k € à 60 k € par an"},
        "apply_options": [{"title": "LinkedIn", "link": "https://www.linkedin.com/jobs/view/123"}],
        "share_link": "https://www.google.com/search?ibp=htl;jobs#htidocid=abc",
        "job_id": job_id,
    }
    o = GoogleJobsCollector.parse(job)
    assert o.external_id == "abc123XYZ=="
    assert o.url == "https://www.linkedin.com/jobs/view/123"
    assert o.city == "Paris" and o.country == "FR" and o.contract_type == "CDI"
    assert (o.salary_min, o.salary_max, o.salary_period) == (50000, 60000, "year")
    assert o.published_at is not None and o.job_family == "juridique"


def test_adzuna_parse():
    job = {
        "id": "4567", "title": "<strong>Juriste</strong> Corporate", "created": "2026-12-01T09:00:00Z",
        "description": "Cabinet international recherche un juriste...",
        "redirect_url": "https://www.adzuna.fr/land/ad/4567",
        "company": {"display_name": "Hays"},
        "location": {"display_name": "Paris 8e, Paris", "area": ["France", "Ile-de-France", "Paris", "Paris 8e"]},
        "latitude": 48.87, "longitude": 2.31, "salary_min": 55000, "salary_max": 65000,
        "salary_is_predicted": "0", "contract_type": "permanent", "contract_time": "full_time",
        "category": {"label": "Emplois Juridique", "tag": "legal-jobs"},
    }
    o = AdzunaCollector.parse(job)
    assert o.title == "Juriste Corporate" and o.country == "FR"
    assert o.region == "Ile-de-France" and o.city == "Paris 8e"
    assert o.contract_type == "CDI" and o.salary_min == 55000 and o.salary_period == "year"
    assert o.company_is_agency is True  # Hays = cabinet
    predicted = AdzunaCollector.parse({**job, "salary_is_predicted": "1"})
    assert predicted.salary_min is None


BOARD = {"provider": "x", "id": "acme", "company": "Acme", "source": "career_sites"}


def test_ats_greenhouse():
    job = {"id": 42, "title": "Legal Counsel (F/H)", "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
           "location": {"name": "Paris, France"}, "updated_at": "2026-11-30T10:00:00-05:00",
           "content": "&lt;p&gt;Hybrid role, CDI&lt;/p&gt;", "metadata": []}
    o = ATSCollector({}).parse_greenhouse(BOARD, job).finalize()
    assert o.external_id == "gh-acme-42" and o.city == "Paris" and o.country == "FR"
    assert o.description == "Hybrid role, CDI" and o.remote_policy == "hybrid"
    assert o.contract_type == "CDI" and o.job_family == "juridique"


def test_ats_lever():
    job = {"id": "u-1", "text": "Senior Paralegal", "hostedUrl": "https://jobs.lever.co/acme/u-1",
           "applyUrl": "https://jobs.lever.co/acme/u-1/apply", "createdAt": 1764500000000,
           "categories": {"location": "Lyon", "commitment": "Permanent - Full-time"},
           "country": "FR", "workplaceType": "hybrid", "descriptionPlain": "Rejoignez-nous",
           "lists": [{"text": "Missions", "content": "<li>Contrats</li>"}],
           "salaryRange": {"min": 45000, "max": 52000, "currency": "EUR", "interval": "per-year-salary"}}
    o = ATSCollector({}).parse_lever(BOARD, job).finalize()
    assert o.contract_type == "CDI" and o.work_time == "full_time" and o.remote_policy == "hybrid"
    assert o.salary_min == 45000 and o.salary_period == "year" and o.seniority == "senior"
    assert "Contrats" in o.description and o.published_at.year == 2025


def test_ats_smartrecruiters_recruitee_workable():
    ats = ATSCollector({})
    sr = ats.parse_smartrecruiters(BOARD, {
        "id": "7", "name": "Juriste stagiaire", "releasedDate": "2026-12-01T00:00:00.000Z",
        "location": {"city": "Bordeaux", "country": "fr", "remote": False, "hybrid": True},
        "typeOfEmployment": {"label": "Stage"}}).finalize()
    assert sr.country == "FR" and sr.contract_type == "stage" and sr.remote_policy == "hybrid"
    assert sr.url == "https://jobs.smartrecruiters.com/acme/7"

    rc = ats.parse_recruitee({**BOARD, "source": "agencies", "is_agency": True}, {
        "id": 9, "title": "Juriste social", "careers_url": "https://acme.recruitee.com/o/juriste",
        "city": "Nantes", "country_code": "FR", "postal_code": "44000", "remote": False,
        "hybrid": False, "on_site": True, "employment_type_code": "fulltime_fixed_term",
        "description": "<p>Mission de 6 mois</p>", "published_at": "2026-12-02 09:00:00 UTC",
        "salary": {"min": "38000", "max": "42000", "currency": "EUR", "period": "year"}}).finalize()
    assert rc.source_id == "agencies" and rc.company_is_agency is True
    assert rc.contract_type == "CDD" and rc.work_time == "full_time" and rc.remote_policy == "on_site"
    assert rc.region == "Pays de la Loire" and rc.salary_min == 38000

    wk = ats.parse_workable(BOARD, {
        "title": "Contract Manager", "shortcode": "AB12", "employment_type": "Full-time",
        "telecommuting": True, "url": "https://apply.workable.com/j/AB12", "city": "Lille",
        "country": "France", "published_on": "2026-11-20", "description": "<p>CDI</p>",
        "locations": [{"countryCode": "FR", "city": "Lille"}]}).finalize()
    assert wk.external_id == "wk-acme-AB12" and wk.remote_policy == "full_remote"
    assert wk.country == "FR" and wk.contract_type == "CDI"


def test_ats_board_country_is_fallback():
    board = {**BOARD, "country": "BE"}
    o = ATSCollector({}).parse_greenhouse(board, {"id": 1, "title": "Juriste", "absolute_url": "u",
                                                  "location": {"name": "Bruxelles"}}).finalize()
    assert o.country == "BE" and o.city == "Bruxelles"


def test_smartrecruiters_custom_fields():
    o = ATSCollector({}).parse_smartrecruiters(BOARD, {
        "id": "8", "name": "Ingénieur systèmes embarqués", "releasedDate": "2026-12-01T00:00:00.000Z",
        "location": {"city": "Toulouse", "country": "fr"}, "typeOfEmployment": {"label": "Full-time"},
        "function": {"label": "Engineering"}, "experienceLevel": {"label": "Entry Level"},
        "customField": [{"fieldLabel": "Type de contrat", "valueLabel": "CDI"}]}).finalize()
    assert o.contract_type == "CDI" and o.job_family == "ingenierie" and o.seniority == "junior"
    assert o.work_time == "full_time"


WD_FACETS = [{"facetParameter": "locationMainGroup", "values": [
    {"facetParameter": "locationCountry", "values": [
        {"descriptor": "Allemagne", "id": "de1", "count": 5},
        {"descriptor": "France", "id": "fr1", "count": 3}]}]}]


class FakeWorkdayHttp:
    """Simule l'API CXS de Workday : 3 offres en France sur 25 au total, fiches détaillées."""
    def __init__(self):
        self.payloads = []

    def post(self, url, json=None, **kw):
        self.payloads.append(dict(json))
        fr = json["appliedFacets"] == {"locationCountry": ["fr1"]}
        total = 3 if fr else 25
        n = min(20, total - json["offset"])
        posts = [{"title": f"Ingénieur {i} (H/F) - CDI", "externalPath": f"/job/Toulouse/Ingenieur_{i}",
                  "locationsText": "Toulouse", "postedOn": "Posted 3 Days Ago", "bulletFields": [f"JR{i}"]}
                 for i in range(json["offset"], json["offset"] + n)]
        return FakeResponse(200, {"total": total, "jobPostings": posts, "facets": WD_FACETS})

    def get(self, url, **kw):
        return FakeResponse(200, {"jobPostingInfo": {
            "title": "Ingénieur systèmes (H/F) - CDI", "jobDescription": "<p>Poste hybride à Toulouse</p>",
            "location": "Toulouse", "country": {"descriptor": "France"}, "timeType": "Full time",
            "remoteType": "Hybrid", "jobReqId": url.rsplit("_", 1)[-1], "startDate": "2026-12-01",
            "externalUrl": "https://acme.wd3.myworkdayjobs.com/Careers" + url.split("/Careers", 1)[-1]}})


def test_workday_country_filter_and_details():
    http = FakeWorkdayHttp()
    board = {"provider": "workday", "id": "acme/Careers", "region": "wd3", "company": "Acme",
             "country": "FR", "source": "career_sites"}
    offers = list(ATSCollector({}, http=http).fetch_board(board))
    assert http.payloads[0]["appliedFacets"] == {}
    assert http.payloads[1]["appliedFacets"] == {"locationCountry": ["fr1"]}
    assert len(offers) == 3
    o = offers[0]
    assert o.external_id == "wd-acme/Careers-JR0" or o.external_id.startswith("wd-acme/Careers-")
    assert o.country == "FR" and o.city == "Toulouse" and o.remote_policy == "hybrid"
    assert o.contract_type == "CDI" and o.work_time == "full_time"
    assert o.description == "Poste hybride à Toulouse" and o.published_at.day == 1


def test_workday_without_country_facet_reads_everything():
    http = FakeWorkdayHttp()
    board = {"provider": "workday", "id": "acme/Careers", "region": "wd3", "company": "Acme",
             "country": "JP", "details": False}
    offers = list(ATSCollector({}, http=http).fetch_board(board))
    assert len(offers) == 25 and [p["offset"] for p in http.payloads] == [0, 20]
    assert offers[0].published_at is not None and offers[0].description is None
