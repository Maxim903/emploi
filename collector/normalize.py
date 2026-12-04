"""Fonctions de normalisation partagées par tous les collecteurs."""
from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Optional


# --------------------------------------------------------------------------- #
# Texte
# --------------------------------------------------------------------------- #
def strip_accents(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)
    )


def clean_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace(" ", " ").replace(" ", " ")).strip()


def strip_html(text: Optional[str]) -> Optional[str]:
    """Convertit un fragment HTML en texte brut lisible."""
    if not text:
        return text
    text = html.unescape(text)  # Greenhouse renvoie du HTML échappé
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</div>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [clean_spaces(line) for line in text.split("\n")]
    return "\n".join(line for line in lines if line).strip() or None


def sha(*parts: Optional[str], length: int = 32) -> str:
    raw = "\x1f".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


_TITLE_NOISE = re.compile(
    r"\(?\b[hfx]\s*/\s*[hfx](\s*/\s*[hfx])?\b\)?"  # H/F, F/H, H/F/X
    r"|\(?\bf\s*-\s*h\b\)?|\(?\bh\s*-\s*f\b\)?"
    r"|\(?\bm\s*/\s*w\s*/\s*d\b\)?"
    r"|[-–|]\s*(cdi|cdd|stage|alternance|freelance)\b.*$",
    re.IGNORECASE,
)


def normalize_title(title: Optional[str]) -> Optional[str]:
    if not title:
        return None
    t = _TITLE_NOISE.sub(" ", title)
    t = strip_accents(t).lower()
    t = re.sub(r"[^\w+#./ -]", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" -./")
    return t or None


_LEGAL_FORMS = re.compile(
    r"\b(sas|sasu|sarl|eurl|sa|sca|snc|sci|selarl|selas|scp|gie|inc|ltd|llc|gmbh|plc|corp|co)\b\.?",
    re.IGNORECASE,
)


def normalize_company(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    n = strip_accents(name).lower()
    n = _LEGAL_FORMS.sub(" ", n)
    n = re.sub(r"[^a-z0-9]+", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    return n or None


def company_id_for(name: Optional[str]) -> Optional[str]:
    norm = normalize_company(name)
    return sha("company", norm, length=16) if norm else None


_AGENCY_HINTS = re.compile(
    r"interim|intérim|recrutement|recruitment|staffing|talent|adecco|randstad|manpower|"
    r"hays|michael page|page personnel|page group|robert half|expectra|synergie|"
    r"start people|proman|crit\b|samsic emploi|partnaire|lhh|spring|fed (legal|finance|it)|"
    r"walters people|robert walters|morgan philips|approach people|side\b",
    re.IGNORECASE,
)


def looks_like_agency(name: Optional[str]) -> bool:
    return bool(name and _AGENCY_HINTS.search(name))


# --------------------------------------------------------------------------- #
# Dates
# --------------------------------------------------------------------------- #
def parse_datetime(value) -> Optional[datetime]:
    """Accepte ISO 8601, timestamp en secondes ou millisecondes, date seule."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        ts = value / 1000 if value > 1e11 else value
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    s = str(value).strip()
    if s.isdigit():
        return parse_datetime(int(s))
    s = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


_REL_UNITS = {
    "minute": 1 / 1440, "min": 1 / 1440,
    "heure": 1 / 24, "hour": 1 / 24, "h": 1 / 24,
    "jour": 1, "day": 1, "j": 1,
    "semaine": 7, "week": 7,
    "mois": 30, "month": 30,
    "an": 365, "year": 365,
}


def parse_relative_date(text: Optional[str], now: Optional[datetime] = None) -> Optional[datetime]:
    """'il y a 3 jours', '5 hours ago', '30+ days ago', 'aujourd'hui'..."""
    if not text:
        return None
    now = now or datetime.now(timezone.utc)
    t = strip_accents(text).lower()
    if any(w in t for w in ("aujourd", "today", "just posted", "a l'instant", "maintenant")):
        return now
    if "hier" in t or "yesterday" in t:
        return now - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*(minutes?|min|heures?|hours?|jours?|days?|semaines?|weeks?|mois|months?|ans?|years?)\b", t)
    if not m:
        return None
    qty = int(m.group(1))
    unit = m.group(2)
    for key, days in _REL_UNITS.items():
        if unit.startswith(key):
            return now - timedelta(days=qty * days)
    return None


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


# --------------------------------------------------------------------------- #
# Salaire
# --------------------------------------------------------------------------- #
_NUM = re.compile(r"\d[\d\s.,]*\d|\d")


def _to_number(token: str) -> Optional[float]:
    tok = token.replace(" ", "").replace(" ", "").replace(" ", "")
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", tok):  # 35.000 / 35,000 -> milliers
        tok = re.sub(r"[.,]", "", tok)
    elif "," in tok and "." in tok:  # 35,000.50 ou 35.000,50
        if tok.rfind(",") > tok.rfind("."):
            tok = tok.replace(".", "").replace(",", ".")
        else:
            tok = tok.replace(",", "")
    else:
        tok = tok.replace(",", ".")
    try:
        return float(tok)
    except ValueError:
        return None


def parse_salary(text: Optional[str]):
    """Retourne (min, max, devise, période) à partir d'un libellé libre.

    Exemples : 'Annuel de 35000.00 Euros à 45000.00 Euros sur 12 mois',
    '45-55 k€ brut annuel', '500 € / jour', '11,88 €/h'.
    """
    if not text:
        return None, None, None, None
    t = clean_spaces(strip_accents(text).lower())
    t = re.sub(r"sur\s+\d+(?:[.,]\d+)?\s*mois", " ", t)  # « sur 12 mois »
    t = re.sub(r"\b\d+(?:[.,]\d+)?\s*h(?:eures)?\s*(?:/|par)\s*semaine", " ", t)

    values, has_k = [], False
    for m in _NUM.finditer(t):
        n = _to_number(m.group(0))
        if n is None:
            continue
        after = t[m.end(): m.end() + 3]
        if re.match(r"\s*k", after):
            n *= 1000
            has_k = True
        values.append(n)
    if has_k:  # « 45-55 k€ » : le k vaut pour toute la fourchette
        values = [v * 1000 if v < 1000 else v for v in values]
    values = [v for v in values if v >= 1]
    if not values:
        return None, None, None, None

    currency = "EUR"
    if "$" in t or "usd" in t or "dollar" in t:
        currency = "USD"
    elif "£" in t or "gbp" in t:
        currency = "GBP"
    elif "chf" in t:
        currency = "CHF"

    lo = values[0]
    hi = values[1] if len(values) > 1 else values[0]
    if hi < lo:
        lo, hi = hi, lo

    if re.search(r"horaire|heure|/\s*h\b|\bhour|hourly|par h\b", t):
        period = "hour"
    elif re.search(r"journ|/\s*j(our)?\b|par jour|\bday\b|daily|\btjm\b", t):
        period = "day"
    elif re.search(r"mensuel|/\s*mois|par mois|\bmois\b|month", t):
        period = "month"
    elif re.search(r"annuel|/\s*an\b|par an\b|\ban\b|year|annual|k\s*€|\bk\b", t):
        period = "year"
    elif lo >= 10000:
        period = "year"
    elif lo >= 1000:
        period = "month"
    elif lo >= 100:
        period = "day"
    else:
        period = "hour"
    return round(lo, 2), round(hi, 2), currency, period


# --------------------------------------------------------------------------- #
# Classification
# --------------------------------------------------------------------------- #
_STRICT_CONTRACT_RULES = [  # descriptions : seulement des mentions explicites
    ("alternance", r"\balternance\b|apprentissage|contrat de professionnalisation|\bapprenti(e)?\b"),
    ("stage", r"convention de stage|\bstage (de|d'une duree|conventionne|de fin d'etudes)|\bstagiaire\b|\binternship\b"),
    ("interim", r"\binterim\b|\binterimaire\b|travail temporaire"),
    ("CDD", r"\bcdd\b|duree determinee"),
    ("CDI", r"\bcdi\b|duree indeterminee"),
]


def classify_contract(*texts: Optional[str], strict: bool = False) -> Optional[str]:
    """strict=True pour les longues descriptions (évite « at this stage », « contractor »...)."""
    t = strip_accents(" ".join(x for x in texts if x)).lower()
    if not t:
        return None
    if strict:
        for label, pattern in _STRICT_CONTRACT_RULES:
            if re.search(pattern, t):
                return label
        return None
    rules = [
        ("alternance", r"alternan|apprenti|professionnalisation|work[- ]study|apprenticeship"),
        ("stage", r"\bstages?\b|stagiaire|internship|\bintern\b"),
        ("interim", r"interim|travail temporaire|\bmis\b|temporary agency"),
        ("freelance", r"freelance|independant|contractor|portage|\bliberal"),
        ("CDD", r"\bcdd\b|duree determinee|fixed[- ]term|temporary|saisonnier|seasonal"),
        ("CDI", r"\bcdi\b|duree indeterminee|permanent|full[- ]time employee"),
    ]
    for label, pattern in rules:
        if re.search(pattern, t):
            return label
    return None


def classify_work_time(*texts: Optional[str]) -> Optional[str]:
    t = strip_accents(" ".join(x for x in texts if x)).lower()
    if re.search(r"temps partiel|part[- ]time|mi-temps", t):
        return "part_time"
    if re.search(r"temps plein|full[- ]time|temps complet", t):
        return "full_time"
    return None


def classify_remote(*texts: Optional[str]) -> Optional[str]:
    t = strip_accents(" ".join(x for x in texts if x)).lower()
    if re.search(r"full[- ]?remote|100\s*% (en )?teletravail|teletravail (total|complet|integral)|fully remote|remote[- ]first|entierement a distance", t):
        return "full_remote"
    if re.search(r"hybrid|teletravail|remote|a distance|home office", t):
        return "hybrid"
    if re.search(r"sur site|on[- ]site|onsite|presentiel", t):
        return "on_site"
    return None


def classify_seniority(title: Optional[str], years_min: Optional[float] = None) -> Optional[str]:
    t = strip_accents(title or "").lower()
    if re.search(r"stagiaire|\bstage\b|intern\b|internship|alternan|apprenti", t):
        return "intern"
    if re.search(r"directeur|directrice|director|head of|chief|\bvp\b|\bdg\b|\bcxo\b|\bc[a-z]o\b", t):
        return "executive"
    if re.search(r"\blead\b|\bprincipal\b|\bstaff\b|\bresponsable\b|engineering manager|team manager|chef d.equipe", t):
        return "lead"
    if re.search(r"senior|\bsr\b|confirme|experimente", t):
        return "senior"
    if re.search(r"junior|\bjr\b|debutant|graduate|jeune diplome", t):
        return "junior"
    if years_min is not None:
        if years_min < 2:
            return "junior"
        if years_min < 5:
            return "mid"
        return "senior"
    return None


_ROME_FAMILIES = [  # préfixe ROME -> famille (le plus long gagne)
    ("K19", "juridique"), ("M18", "informatique"), ("M15", "rh"),
    ("M12", "finance_comptabilite"), ("M17", "marketing"), ("M16", "administratif"),
    ("M14", "conseil_strategie"), ("C1", "banque_assurance"), ("C15", "immobilier"),
    ("D", "commercial"), ("E", "communication_medias"), ("F", "btp"),
    ("G", "hotellerie_restauration"), ("H", "industrie"), ("I", "maintenance"),
    ("J", "sante"), ("K", "social_services"), ("L", "spectacle"), ("N", "transport_logistique"),
    ("A", "agriculture"), ("B", "artisanat_art"), ("M", "support_entreprise"),
]

_KEYWORD_FAMILIES = [
    ("juridique", r"\b(juriste|avocat|legal|paralegal|notaire|clerc|droit|compliance|conformite|counsel|lawyer|greffier|propriete intellectuelle|dpo|privacy|contract manager)"),
    ("data", r"\b(data|donnees|machine learning|ml|ia|ai|analytics|scientist|bi|business intelligence)\b"),
    ("informatique", r"\b(developpeur|developer|devops|software|ingenieur logiciel|cloud|cyber|securite informatique|sre|fullstack|full stack|backend|frontend|it|systemes? et reseaux|engineer)\b"),
    ("rh", r"\b(rh|ressources humaines|human resources|recruteur|recruiter|talent acquisition|paie|payroll|people partner|compensation)\b"),
    ("finance_comptabilite", r"\b(comptab\w*|finance|financier|controleur de gestion|controller|audit\w*|tresor\w*|fiscal\w*|tax|accountant|accounting)\b"),
    ("marketing", r"\b(marketing|growth|seo|brand|communication|content)\b"),
    ("commercial", r"\b(commercial|sales|business developer|account (manager|executive)|vente|vendeur|customer success)\b"),
]


def classify_job_family(title: Optional[str], rome_code: Optional[str] = None) -> Optional[str]:
    t = strip_accents(title or "").lower()
    for family, pattern in _KEYWORD_FAMILIES:
        if re.search(pattern, t):
            return family
    if rome_code:
        best = None
        for prefix, family in _ROME_FAMILIES:
            if rome_code.upper().startswith(prefix) and (best is None or len(prefix) > len(best[0])):
                best = (prefix, family)
        if best:
            return best[1]
    return None


def parse_years(text: Optional[str]) -> Optional[float]:
    """'3 An(s)', '6 Mois', '2 ans minimum', '5+ years'."""
    if not text:
        return None
    t = strip_accents(text).lower()
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*\+?\s*(ans?|years?|annees?)", t)
    if m:
        return float(m.group(1).replace(",", "."))
    m = re.search(r"(\d+)\s*mois", t)
    if m:
        return round(int(m.group(1)) / 12, 2)
    return None


# --------------------------------------------------------------------------- #
# Géographie France
# --------------------------------------------------------------------------- #
_REGIONS = {
    "Auvergne-Rhône-Alpes": "01 03 07 15 26 38 42 43 63 69 73 74",
    "Bourgogne-Franche-Comté": "21 25 39 58 70 71 89 90",
    "Bretagne": "22 29 35 56",
    "Centre-Val de Loire": "18 28 36 37 41 45",
    "Corse": "20 2A 2B",
    "Grand Est": "08 10 51 52 54 55 57 67 68 88",
    "Hauts-de-France": "02 59 60 62 80",
    "Île-de-France": "75 77 78 91 92 93 94 95",
    "Normandie": "14 27 50 61 76",
    "Nouvelle-Aquitaine": "16 17 19 23 24 33 40 47 64 79 86 87",
    "Occitanie": "09 11 12 30 31 32 34 46 48 65 66 81 82",
    "Pays de la Loire": "44 49 53 72 85",
    "Provence-Alpes-Côte d'Azur": "04 05 06 13 83 84",
    "Guadeloupe": "971", "Martinique": "972", "Guyane": "973",
    "La Réunion": "974", "Mayotte": "976",
}
DEPT_TO_REGION = {d: r for r, ds in _REGIONS.items() for d in ds.split()}


def department_from(postal_or_dept: Optional[str]) -> Optional[str]:
    if not postal_or_dept:
        return None
    s = postal_or_dept.strip().upper()
    if s.startswith("97") and len(s) >= 3:
        return s[:3]
    if s[:2] in ("2A", "2B"):
        return s[:2]
    return s[:2] if s[:2].isdigit() else None


def region_from(postal_or_dept: Optional[str]) -> Optional[str]:
    dept = department_from(postal_or_dept)
    return DEPT_TO_REGION.get(dept) if dept else None


COUNTRY_NAMES = {
    "france": "FR", "belgique": "BE", "belgium": "BE", "suisse": "CH", "switzerland": "CH",
    "luxembourg": "LU", "canada": "CA", "germany": "DE", "allemagne": "DE", "spain": "ES",
    "espagne": "ES", "united kingdom": "GB", "royaume-uni": "GB", "uk": "GB",
    "united states": "US", "usa": "US", "etats-unis": "US", "netherlands": "NL",
    "pays-bas": "NL", "the netherlands": "NL", "italy": "IT", "italie": "IT", "portugal": "PT",
    "ireland": "IE", "irlande": "IE", "austria": "AT", "autriche": "AT", "poland": "PL",
    "pologne": "PL", "sweden": "SE", "suede": "SE", "denmark": "DK", "danemark": "DK",
    "norway": "NO", "norvege": "NO", "finland": "FI", "finlande": "FI", "india": "IN",
    "inde": "IN", "japan": "JP", "japon": "JP", "singapore": "SG", "singapour": "SG",
    "australia": "AU", "australie": "AU", "brazil": "BR", "bresil": "BR", "mexico": "MX",
    "mexique": "MX", "israel": "IL", "south korea": "KR", "coree du sud": "KR", "china": "CN",
    "chine": "CN", "united arab emirates": "AE", "uae": "AE", "emirats arabes unis": "AE",
    "maroc": "MA", "morocco": "MA", "tunisie": "TN", "tunisia": "TN", "romania": "RO",
    "roumanie": "RO", "czech republic": "CZ", "czechia": "CZ", "hungary": "HU", "greece": "GR",
    "turkey": "TR", "south africa": "ZA", "argentina": "AR", "chile": "CL", "colombia": "CO",
    "new zealand": "NZ", "hong kong": "HK", "taiwan": "TW", "philippines": "PH", "vietnam": "VN",
    "great britain": "GB", "england": "GB", "scotland": "GB", "saudi arabia": "SA",
    "arabie saoudite": "SA", "qatar": "QA", "egypt": "EG", "nigeria": "NG", "kenya": "KE",
}
_LOC_NOISE = {"remote", "hybrid", "teletravail", "on-site", "onsite", "anywhere", "worldwide"}


def parse_location(text: Optional[str]):
    """'Paris, France' / 'California, USA, Remote; Texas, USA, Remote' -> (ville, pays, remote?)."""
    if not text:
        return None, None, False
    first = re.split(r"[;|/]| or ", text)[0]
    parts = [p.strip() for p in first.split(",") if p.strip()]
    remote = any(strip_accents(p).lower() in _LOC_NOISE for p in parts) or "remote" in text.lower()
    parts = [p for p in parts if strip_accents(p).lower() not in _LOC_NOISE]
    country = None
    for p in reversed(parts):
        country = country_code(p)
        if country:
            break
    city = parts[0] if parts and country_code(parts[0]) is None else None
    return city, country, remote


def country_code(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    v = strip_accents(value).strip().lower()
    if len(v) == 2 and v.isalpha():
        return v.upper()
    return COUNTRY_NAMES.get(v)
