# -*- coding: utf-8 -*-
"""
Parliamentary Group & Deputy CV Extractor for ParlaMint-AL:
Extracts person biographical attributes (forename, surname, patronymic_raw, birth_date,
birth_place, education) and executive/local-government career affiliations (role,
organization, start_date, end_date) from:
1. The 5 Parliamentary Group structure pages on https://www.parlament.al/struktura/<id>:
   - Grupi Parlamentar i Partisë Socialiste (d6bd0f24-a665-46be-abf0-f8bffb5671ab)
   - Grupi Parlamentar i Partisë Demokratike (cb2beaf3-32ee-4f51-85a7-b8645b89617e)
   - Grupi parlamentar "Partia e Lirisë" (804b2b68-244e-443e-b6b8-ca2f13f30329)
   - Grupi parlamentar "Aleanca për Ndryshim" (9e7de8aa-3660-4bb0-a0b4-3c20d19ee4d0)
   - Deputetë jashtë grupeve parlamentare (66f2e99c-7ce4-402f-8f3c-1389a20460c4)
2. Each deputy's profile page https://www.parlament.al/deputet/<id>
   (backed by https://kuvendiapi.azurewebsites.net/api/anetaret/<id>)
3. Each deputy's CV PDF on https://kuvendiwebfiles.blob.core.windows.net/webfiles/
   (including both uploaded Jetëshkrimi/CV PDFs and the fallback pattern
   https://kuvendiwebfiles.blob.core.windows.net/webfiles/<namesurname>_file_cv1.pdf).
"""
from __future__ import annotations
import json
import re
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Tuple

MONTHS_SQ: Dict[str, str] = {
    "janar": "01", "janari": "01", "janarit": "01",
    "shkurt": "02", "shkurti": "02", "shkurtit": "02",
    "mars": "03", "marsi": "03", "marsit": "03",
    "prill": "04", "prilli": "04", "prillit": "04",
    "maj": "05", "maji": "05", "majit": "05",
    "qershor": "06", "qershori": "06", "qershorit": "06",
    "korrik": "07", "korriku": "07", "korrikut": "07",
    "gusht": "08", "gushti": "08", "gushtit": "08",
    "shtator": "09", "shtatori": "09", "shtatorit": "09",
    "tetor": "10", "tetori": "10", "tetorit": "10",
    "nëntor": "11", "nëntori": "11", "nëntorit": "11",
    "nentor": "11", "nentori": "11", "nentorit": "11",
    "dhjetor": "12", "dhjetori": "12", "dhjetorit": "12",
}
MONTH_PAT = "|".join(sorted(MONTHS_SQ.keys(), key=len, reverse=True))

PARLIAMENTARY_GROUP_SOURCES: List[Dict[str, str]] = [
    {
        "source_id": "SRC_KUV_GP_PS",
        "org_id": "AL_ORG_PARL_GP_PS",
        "structure_id": "d6bd0f24-a665-46be-abf0-f8bffb5671ab",
        "url": "https://www.parlament.al/struktura/d6bd0f24-a665-46be-abf0-f8bffb5671ab",
        "name": "Grupi Parlamentar i Partisë Socialiste",
    },
    {
        "source_id": "SRC_KUV_GP_PD",
        "org_id": "AL_ORG_PARL_GP_PD",
        "structure_id": "cb2beaf3-32ee-4f51-85a7-b8645b89617e",
        "url": "https://www.parlament.al/struktura/cb2beaf3-32ee-4f51-85a7-b8645b89617e",
        "name": "Grupi Parlamentar i Partisë Demokratike",
    },
    {
        "source_id": "SRC_KUV_GP_PL",
        "org_id": "AL_ORG_PARL_GP_PL",
        "structure_id": "804b2b68-244e-443e-b6b8-ca2f13f30329",
        "url": "https://www.parlament.al/struktura/804b2b68-244e-443e-b6b8-ca2f13f30329",
        "name": 'Grupi parlamentar "Partia e Lirisë"',
    },
    {
        "source_id": "SRC_KUV_GP_AN",
        "org_id": "AL_ORG_PARL_GP_AN",
        "structure_id": "9e7de8aa-3660-4bb0-a0b4-3c20d19ee4d0",
        "url": "https://www.parlament.al/struktura/9e7de8aa-3660-4bb0-a0b4-3c20d19ee4d0",
        "name": 'Grupi parlamentar "Aleanca për Ndryshim"',
    },
    {
        "source_id": "SRC_KUV_GP_NONE",
        "org_id": "AL_ORG_PARL",
        "structure_id": "66f2e99c-7ce4-402f-8f3c-1389a20460c4",
        "url": "https://www.parlament.al/struktura/66f2e99c-7ce4-402f-8f3c-1389a20460c4",
        "name": "Deputetë jashtë grupeve parlamentare",
    },
]

MINISTRY_PATTERNS: List[Tuple[str, str, str, str]] = [
    (
        r"Administrat[ëe]n\s+Publike\s+dhe\s+Antikorrupsionin",
        "AL_ORG_GOV_MSHAA",
        "Ministër i Shtetit për Administratën Publike dhe Antikorrupsionin",
        "Minister of State for Public Administration and Anticorruption",
    ),
    (
        r"Marr[ëe]dh[ëe]niet\s+me\s+Parlamentin",
        "AL_ORG_GOV_MSHMP",
        "Ministër i Shtetit për Marrëdhëniet me Parlamentin",
        "Minister of State for Relations with Parliament",
    ),
    (
        r"(?:Pushtetin\s+Vendor|Çështjet\s+Vendore|Pushtetit\s+Lokal)",
        "AL_ORG_GOV_MSHPV",
        "Ministër i Shtetit për Pushtetin Vendor",
        "Minister of State for Local Government",
    ),
    (
        r"Sip[ëe]rmarrjen\s+dhe\s+Klim[ëe]n\s+e\s+Biznesit|Mbrojtjen\s+e\s+Sip[ëe]rmarrjes",
        "AL_ORG_GOV_MSHSKB",
        "Ministër i Shtetit për Sipërmarrjen dhe Klimën e Biznesit",
        "Minister of State for Entrepreneurship and Business Climate",
    ),
    (
        r"Rinin[ëe]\s+dhe\s+F[ëe]mij[ëe]t",
        "AL_ORG_GOV_MSHRF",
        "Ministër i Shtetit për Rininë dhe Fëmijët",
        "Minister of State for Youth and Children",
    ),
    (
        r"Drejt[ëe]sis[ëe]",
        "AL_ORG_GOV_MJ",
        "Ministër i Drejtësisë",
        "Minister of Justice",
    ),
    (
        r"Pun[ëe]ve\s+t[ëe]\s+Brendshme|t[ëe]\s+Brendsh[ëe]m",
        "AL_ORG_GOV_MPB",
        "Ministër i Punëve të Brendshme",
        "Minister of Internal Affairs",
    ),
    (
        r"Mbrojtjes(?!\s+Sociale|\s+së\s+Sipërmarrjes)",
        "AL_ORG_GOV_MM",
        "Ministër i Mbrojtjes",
        "Minister of Defence",
    ),
    (
        r"Evrop[ëe]n\s+dhe\s+Pun[ëe]t\s+e\s+Jashtme|Pun[ëe]ve\s+t[ëe]\s+Jashtme|i\s+Jasht[ëe]m",
        "AL_ORG_GOV_MEPJ",
        "Ministër për Evropën dhe Punët e Jashtme",
        "Minister for Europe and Foreign Affairs",
    ),
    (
        r"Ekonomis[ëe],?\s+Kultur[ëe]s\s+dhe\s+Inovacionit|Ekonomis[ëe]\s+dhe\s+Inovacionit|Zhvillimit\s+Ekonomik[^.,;()]*",
        "AL_ORG_GOV_MEKI",
        "Ministër i Ekonomisë, Kulturës dhe Inovacionit",
        "Minister of Economy, Culture and Innovation",
    ),
    (
        r"Financave(?:\s+dhe\s+Ekonomis[ëe])?",
        "AL_ORG_GOV_MF",
        "Ministër i Financave",
        "Minister of Finance",
    ),
    (
        r"Infrastruktur[ëe]s\s+dhe\s+Energjis[ëe]",
        "AL_ORG_GOV_MIE",
        "Ministër i Infrastrukturës dhe Energjisë",
        "Minister of Infrastructure and Energy",
    ),
    (
        r"Bujq[ëe]sis[ëe]\s+dhe\s+Zhvillimit\s+Rural",
        "AL_ORG_GOV_MBZHR",
        "Ministër i Bujqësisë dhe Zhvillimit Rural",
        "Minister of Agriculture and Rural Development",
    ),
    (
        r"Sh[ëe]ndet[ëe]sis[ëe](?:\s+dhe\s+(?:Mbrojtjes|Mir[ëe]qenies)\s+Sociale)?",
        "AL_ORG_GOV_MSHMS",
        "Ministër i Shëndetësisë dhe Mirëqenies Sociale",
        "Minister of Health and Social Welfare",
    ),
    (
        r"Arsimit(?:\s+dhe\s+Sportit|,\s*Sportit\s+dhe\s+Rinis[ëe])?",
        "AL_ORG_GOV_MAS",
        "Ministër i Arsimit dhe Sportit",
        "Minister of Education and Sports",
    ),
    (
        r"Turizmit,?\s+Kultur[ëe]s\s+dhe\s+Sportit|Turizmit\s+dhe\s+Mjedisit|Mjedisit,\s*Pyjeve[^.,;()]*",
        "AL_ORG_GOV_MTM",
        "Ministër i Turizmit dhe Mjedisit",
        "Minister of Tourism and Environment",
    ),
]

MAYOR_CITY_TO_LOCGOV: Dict[str, Tuple[str, str]] = {
    "tiranë": ("AL_ORG_LOCGOV_TIR", "Tirana"),
    "tirane": ("AL_ORG_LOCGOV_TIR", "Tirana"),
    "tiranës": ("AL_ORG_LOCGOV_TIR", "Tirana"),
    "kamëz": ("AL_ORG_LOCGOV_TIR", "Kamëz"),
    "kamzës": ("AL_ORG_LOCGOV_TIR", "Kamëz"),
    "berat": ("AL_ORG_LOCGOV_BER", "Berat"),
    "beratit": ("AL_ORG_LOCGOV_BER", "Berat"),
    "peqin": ("AL_ORG_LOCGOV_ELB", "Peqin"),
    "peqinit": ("AL_ORG_LOCGOV_ELB", "Peqin"),
    "elbasan": ("AL_ORG_LOCGOV_ELB", "Elbasan"),
    "elbasanit": ("AL_ORG_LOCGOV_ELB", "Elbasan"),
    "koplik": ("AL_ORG_LOCGOV_SHK", "Koplik"),
    "koplikut": ("AL_ORG_LOCGOV_SHK", "Koplik"),
    "shkodër": ("AL_ORG_LOCGOV_SHK", "Shkodër"),
    "shkodrës": ("AL_ORG_LOCGOV_SHK", "Shkodër"),
    "korçë": ("AL_ORG_LOCGOV_KOR", "Korçë"),
    "korçës": ("AL_ORG_LOCGOV_KOR", "Korçë"),
    "devoll": ("AL_ORG_LOCGOV_KOR", "Devoll"),
    "devollit": ("AL_ORG_LOCGOV_KOR", "Devoll"),
    "durrës": ("AL_ORG_LOCGOV_DUR", "Durrës"),
    "durrësit": ("AL_ORG_LOCGOV_DUR", "Durrës"),
    "vlorë": ("AL_ORG_LOCGOV_VLO", "Vlorë"),
    "vlorës": ("AL_ORG_LOCGOV_VLO", "Vlorë"),
    "fier": ("AL_ORG_LOCGOV_FIE", "Fier"),
    "fierit": ("AL_ORG_LOCGOV_FIE", "Fier"),
    "kukës": ("AL_ORG_LOCGOV_KUK", "Kukës"),
    "kukësit": ("AL_ORG_LOCGOV_KUK", "Kukës"),
    "lezhë": ("AL_ORG_LOCGOV_LEZ", "Lezhë"),
    "lezhës": ("AL_ORG_LOCGOV_LEZ", "Lezhë"),
    "dibër": ("AL_ORG_LOCGOV_DIB", "Dibër"),
    "dibrës": ("AL_ORG_LOCGOV_DIB", "Dibër"),
    "gjirokastër": ("AL_ORG_LOCGOV_GJI", "Gjirokastër"),
    "gjirokastrës": ("AL_ORG_LOCGOV_GJI", "Gjirokastër"),
}


def build_cv_fallback_url(forename: str, surname: str) -> str:
    """
    Build the fallback CV PDF URL pattern:
    https://kuvendiwebfiles.blob.core.windows.net/webfiles/<namesurname>_file_cv1.pdf
    """
    s = f"{forename}{surname}"
    s = s.replace("ë", "e").replace("Ë", "e").replace("ç", "c").replace("Ç", "c")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]", "", s.lower())
    return f"https://kuvendiwebfiles.blob.core.windows.net/webfiles/{slug}_file_cv1.pdf"


def extract_name_from_cv_text(text: str) -> Tuple[str, str]:
    """
    Recognize structured Emri / Mbiemri fields from CV text (e.g. Jorida Tabaku's CV:
    '1. Mbiemri: Tabaku 2. Emri: Jorida').
    Returns (forename, surname) if present, else ('', '').
    """
    if not text:
        return "", ""
    t = re.sub(r"\s+", " ", text[:1200])
    m_sn = re.search(r"\bMbiem[ëe]?ri\s*:\s*([A-ZÇË][a-zçëA-ZÇË\-]+)", t)
    m_fn = re.search(r"\bEm[ëe]?ri\s*:\s*([A-ZÇË][a-zçëA-ZÇË\-]+)", t)
    if m_fn and m_sn:
        return m_fn.group(1).strip(), m_sn.group(1).strip()
    return "", ""


def extract_birth_date_from_cv(text: str) -> str:
    """
    Extract ISO birth_date (YYYY-MM-DD or YYYY) from CV text:
    - Structured fields: 'Datëlindja: 01/07/1979' or 'Datëlindja: 26.06.1985'
    - Narrative prose: 'ka lindur në Tiranë më 1 tetor 1983', 'është lindur ... më 10 Korrik 1977'
    - Year-only prose: 'i lindur në Berat, në vitin 1982'
    """
    if not text:
        return ""
    t = re.sub(r"\s+", " ", text)

    # 1. Datëlindja / Data e lindjes / Lindur më: DD.MM.YYYY or DD/MM/YYYY or DD-MM-YYYY
    m = re.search(
        r"(?:Dat[ëe]lindja|Data\s+e\s+lindjes|Lindur\s+m[ëe]|ka\s+lindur\s+(?:n[ëe]\s+[A-ZÇËa-zçë\-]+,?\s*)?m[ëe])"
        r"[\s:]*(\d{1,2})\s*[./\-]\s*(\d{1,2})\s*[./\-]\s*(19\d{2}|200\d)",
        t,
        flags=re.I,
    )
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"

    # 2. ka lindur / është lindur / Datëlindja ... më DD <MonthName> YYYY
    m2 = re.search(
        rf"(?:Dat[ëe]lindja|Data\s+e\s+lindjes|lindur(?:\s+n[ëe]\s+[^,.0-9]+)?,?\s+m[ëe]|m[ëe])\s*:?\s*(\d{{1,2}})\s+({MONTH_PAT})\s+(19\d{{2}}|200\d)",
        t,
        flags=re.I,
    )
    if m2:
        d = int(m2.group(1))
        mo = MONTHS_SQ[m2.group(2).lower()]
        y = int(m2.group(3))
        if 1 <= d <= 31:
            return f"{y:04d}-{mo}-{d:02d}"

    # 3. Datëlindja: DD <MonthName> YYYY (without 'më')
    m3 = re.search(
        rf"(?:Dat[ëe]lindja|Data\s+e\s+lindjes|Lindur)[\s:]+(\d{{1,2}})\s+({MONTH_PAT})\s*,?\s*(19\d{{2}}|200\d)",
        t,
        flags=re.I,
    )
    if m3:
        d = int(m3.group(1))
        mo = MONTHS_SQ[m3.group(2).lower()]
        y = int(m3.group(3))
        if 1 <= d <= 31:
            return f"{y:04d}-{mo}-{d:02d}"

    # 4. Top-header DD.MM.YYYY or DD/MM/YYYY
    m4 = re.search(r"\b(\d{2})[./](\d{2})[./](19\d{2}|200\d)\b", t[:600])
    if m4:
        d, mo, y = int(m4.group(1)), int(m4.group(2)), int(m4.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"

    # 5. Year-only narrative: 'i/e/ka lindur në <City>, në vitin 19XX'
    m5 = re.search(r"lindur\s+n[ëe]\s+[A-ZÇËa-zçë\-]+,?\s+n[ëe]\s+vitin\s+(19\d{2}|200\d)", t, flags=re.I)
    if m5:
        return m5.group(1)

    return ""


def extract_birth_place_from_cv(text: str) -> str:
    """
    Extract birth_place from CV text:
    - 'Vendlindja: Tiranë'
    - 'ka lindur në Tiranë' / 'është lindur në Tiranë' / 'i lindur në Berat'
    - 'ka lindur më 25.12.1977 në Maminas, Shijak'
    """
    if not text:
        return ""
    t = re.sub(r"\s+", " ", text)

    # 1. Vendlindja: <City>
    m = re.search(
        r"Vendlindja\s*:\s*([A-ZÇË][A-Za-zÇËçë\s\-]{1,25}?)(?=\s+(?:Dat[ëe]lindja|Data|E-?mail|Adresa|Tel|Gjendja|Jet[ëe]shkrimi|Arsimi|\d)|[.,;\n]|$)",
        t,
    )
    if m:
        place = m.group(1).strip(" ,.;:-")
        place = re.split(r"\s+(?:Shqip[ëe]ri|Albania)\b", place, flags=re.I)[0].strip(" ,")
        if place:
            return place.title() if place.isupper() else place

    # 2. ka lindur / është lindur / i lindur / e lindur / Lindur (më <date>) në <City>
    m2 = re.search(
        r"(?:ka\s+lindur|është\s+lindur|[ie]\s+lindur|Lindur)\s+"
        r"(?:m[ëe]\s+(?:\d{1,2}\s+[A-Za-zçëÇË.]+\s+\d{4}|\d{1,2}[./\-]\d{1,2}[./\-]\d{4})\s*,?\s*)?"
        r"n[ëe]\s+([A-ZÇË][a-zçë]+(?:,\s*[A-ZÇË][a-zçë]+|\s+[A-ZÇË][a-zçë]+)?)",
        t,
    )
    if m2:
        cand = m2.group(1).strip(" ,.;")
        if cand.lower() not in ("vitin", "datën", "muajin"):
            return cand

    # 3. Datëlindja / Vendlindja: DD.MM.YYYY, <City>
    m3 = re.search(r"(?:Dat[ëe]lindja\s*/\s*Vendlindja|Lindur)\s*:\s*[^,]+,\s*([A-ZÇË][a-zçë]+)", t)
    if m3:
        return m3.group(1).strip()

    return ""


def parse_alb_date_tokens(text_fragment: str) -> List[Tuple[str, str, int]]:
    """
    Extract date tokens from an Albanian sentence/clause (excluding birth clauses),
    returning a list of (iso_date, precision, start_pos) sorted by position.
    """
    # Mask out birth clauses so birth dates/years are never mistaken for office start dates
    cleaned = re.sub(
        r"(?:ka\s+lindur|është\s+lindur|[ie]\s+lindur|Lindur)\s+[^.;]*?(?:19\d{2}|200\d)",
        lambda m: " " * len(m.group(0)),
        text_fragment,
        flags=re.I,
    )

    found: List[Tuple[str, str, int]] = []
    used_spans: List[Tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= us or s >= ue) for us, ue in used_spans)

    # 1. DD <month> YYYY
    for m in re.finditer(
        rf"\b(\d{{1,2}})\s+({MONTH_PAT})(?:-t[ëe])?\s+(?:t[ëe]\s+vitit\s+)?(19\d{{2}}|20\d{{2}})\b",
        cleaned,
        flags=re.I,
    ):
        d = int(m.group(1))
        mo = MONTHS_SQ[m.group(2).lower()]
        y = int(m.group(3))
        if 1 <= d <= 31:
            found.append((f"{y:04d}-{mo}-{d:02d}", "day", m.start()))
            used_spans.append(m.span())

    # 2. <month1> - <month2> YYYY (e.g. 'maj-shtator 2017')
    for m in re.finditer(
        rf"\b({MONTH_PAT})\s*[-–]\s*({MONTH_PAT})\s+(19\d{{2}}|20\d{{2}})\b",
        cleaned,
        flags=re.I,
    ):
        if _overlaps(*m.span()):
            continue
        mo1 = MONTHS_SQ[m.group(1).lower()]
        mo2 = MONTHS_SQ[m.group(2).lower()]
        y = int(m.group(3))
        found.append((f"{y:04d}-{mo1}", "month", m.start()))
        found.append((f"{y:04d}-{mo2}", "month", m.start() + 1))
        used_spans.append(m.span())

    # 3. <month> (të vitit) YYYY
    for m in re.finditer(
        rf"\b({MONTH_PAT})(?:-t[ëe])?\s+(?:t[ëe]\s+vitit\s+|i\s+vitit\s+)?(19\d{{2}}|20\d{{2}})(?:-t[ëe])?\b",
        cleaned,
        flags=re.I,
    ):
        if _overlaps(*m.span()):
            continue
        mo = MONTHS_SQ[m.group(1).lower()]
        y = int(m.group(2))
        found.append((f"{y:04d}-{mo}", "month", m.start()))
        used_spans.append(m.span())

    # 4. MM/YYYY
    for m in re.finditer(r"\b(0[1-9]|1[0-2])/(20\d{2}|19\d{2})\b", cleaned):
        if _overlaps(*m.span()):
            continue
        found.append((f"{m.group(2)}-{m.group(1)}", "month", m.start()))
        used_spans.append(m.span())

    # 5. Year range (YYYY-YYYY or YYYY–YYYY)
    for m in re.finditer(r"\b(19\d{2}|20\d{2})\s*[-–]\s*(19\d{2}|20\d{2})\b", cleaned):
        if _overlaps(*m.span()):
            continue
        found.append((m.group(1), "year", m.start()))
        found.append((m.group(2), "year", m.start() + 1))
        used_spans.append(m.span())

    # 6. Single year (vitin/vitit/viti YYYY)
    for m in re.finditer(r"\b(?:vitin|vitit|viti)\s+(19\d{2}|20\d{2})(?:-t[ëe])?\b", cleaned, flags=re.I):
        if _overlaps(*m.span()):
            continue
        found.append((m.group(1), "year", m.start()))
        used_spans.append(m.span())

    found.sort(key=lambda x: x[2])
    return found


def _format_gendered_title_sq(base_sq: str, is_deputy: bool, is_female: bool) -> str:
    if is_deputy:
        prefix = "Zëvendësministre e" if is_female else "Zëvendësministër i"
    else:
        prefix = "Ministre e" if is_female else "Ministër i"
    if base_sq.startswith("Ministër i "):
        return prefix + " " + base_sq[len("Ministër i "):]
    if base_sq.startswith("Ministër për "):
        p2 = ("Zëvendësministre" if is_female else "Zëvendësministër") if is_deputy else ("Ministre" if is_female else "Ministër")
        return p2 + " për " + base_sq[len("Ministër për "):]
    return base_sq


def extract_affiliations_from_cv_text(cv_text: str, is_female: bool = False) -> List[Dict[str, str]]:
    """
    Extract ministerial, deputy-ministerial, and mayoral affiliations from a deputy's CV text.
    Returns a list of dicts with:
      org_id, role, description, description_sq, roster_class,
      from_date, from_precision, to_date, to_precision, raw_excerpt
    """
    if not cv_text or not cv_text.strip():
        return []
    norm = re.sub(r"\s+", " ", cv_text)
    clauses = re.split(r"(?<=[.!?])\s+|\s*•\s*|\s*§\s*|;\s+|,\s+si\s+dhe\s+", norm)
    extracted: List[Dict[str, str]] = []
    seen = set()

    for sent in clauses:
        s_low = sent.lower().strip()
        if any(
            skip in s_low
            for skip in (
                "këshilltar i minist",
                "këshilltare e minist",
                "shef i kabinetit",
                "drejtor i kabinetit",
                "eksperte e jashtme",
                "para emërimit në detyrë si minist",
            )
        ):
            continue

        # 1. Ministerial & Deputy Ministerial portfolios
        for pat, min_org_id, title_sq_base, title_en_base in MINISTRY_PATTERNS:
            for m in re.finditer(
                rf"\b(z[ëe]vend[ëe]sminist(?:[ëe]r|re|ër)|zv\.?\s*minist(?:[ëe]r|re)|(?<!zëvendës)(?<!zëvendës\s)(?<!zv\.)(?<!zv\.\s)minist(?:[ëe]r|re|rit))\s+(?:i|e|t[ëe])?\s*(?:shtetit\s+p[ëe]r\s+|p[ëe]r\s+)?({pat})",
                sent,
                flags=re.I,
            ):
                before_match = sent[: m.start()].lower()
                after_match = sent[m.end() :]
                if "pas ushtrimit të funksionit të" in before_match[-45:]:
                    continue

                role_word = m.group(1).lower()
                is_deputy = role_word.startswith("z")
                fem = is_female or "ministre" in role_word or "znj." in s_low or "ajo " in s_low
                title_sq = _format_gendered_title_sq(title_sq_base, is_deputy=is_deputy, is_female=fem)
                title_en = title_en_base.replace("Minister", "Deputy Minister") if is_deputy else title_en_base

                m_paren = re.match(r"^\s*\(([^)]+)\)", after_match)
                if m_paren:
                    dates = parse_alb_date_tokens(m_paren.group(1))
                else:
                    dates = parse_alb_date_tokens(sent)

                if not dates:
                    continue

                if (
                    "rikonfirm" in s_low
                    and len(dates) >= 2
                    and ("nisur" in s_low or "që nga" in s_low or "që prej" in s_low or "ushtron prej" in s_low)
                ):
                    for dt_val, dt_prec, _ in dates[:2]:
                        key = (min_org_id, "minister", title_en, dt_val)
                        if key not in seen:
                            seen.add(key)
                            extracted.append(
                                {
                                    "org_id": min_org_id,
                                    "role": "minister",
                                    "description": title_en,
                                    "description_sq": title_sq,
                                    "roster_class": "cabinet",
                                    "from_date": dt_val,
                                    "from_precision": dt_prec,
                                    "to_date": "",
                                    "to_precision": "",
                                    "raw_excerpt": sent.strip()[:220],
                                }
                            )
                else:
                    from_dt, from_prec, _ = dates[0]
                    to_dt, to_prec = ("", "")
                    if len(dates) >= 2 and ("deri" in s_low or "–" in sent or "-" in sent or "periudh" in s_low):
                        if dates[1][0] >= from_dt:
                            to_dt, to_prec = dates[1][0], dates[1][1]
                    key = (min_org_id, "minister", title_en, from_dt)
                    if key not in seen:
                        seen.add(key)
                        extracted.append(
                            {
                                "org_id": min_org_id,
                                "role": "minister",
                                "description": title_en,
                                "description_sq": title_sq,
                                "roster_class": "cabinet",
                                "from_date": from_dt,
                                "from_precision": from_prec,
                                "to_date": to_dt,
                                "to_precision": to_prec,
                                "raw_excerpt": sent.strip()[:220],
                            }
                        )

        # 2. Mayoral roles ('Kryetar i Bashkisë <City>')
        for m_may in re.finditer(
            r"\b(Kryetar|Kryetare)\s+(?:i|e)\s+Bashkis[ëe]\s+(?:s[ëe]\s+)?([A-ZÇË][a-zçë]+)",
            sent,
        ):
            city_raw = m_may.group(2).strip()
            loc_info = MAYOR_CITY_TO_LOCGOV.get(city_raw.lower())
            if not loc_info:
                continue
            loc_org_id, city_en = loc_info
            after_may = sent[m_may.end() :]
            m_paren = re.match(r"^\s*\(([^)]+)\)", after_may)
            dates = parse_alb_date_tokens(m_paren.group(1)) if m_paren else parse_alb_date_tokens(sent)
            if not dates:
                continue
            from_dt, from_prec, _ = dates[0]
            to_dt, to_prec = ("", "")
            if len(dates) >= 2 and dates[1][0] >= from_dt:
                to_dt, to_prec = dates[1][0], dates[1][1]
            fem = is_female or m_may.group(1).lower().endswith("e")
            desc_sq = f"{'Kryetare e' if fem else 'Kryetar i'} Bashkisë {city_en}"
            desc_en = f"Mayor of {city_en} Municipality"
            key = (loc_org_id, "mayor", desc_en, from_dt)
            if key not in seen:
                seen.add(key)
                extracted.append(
                    {
                        "org_id": loc_org_id,
                        "role": "mayor",
                        "description": desc_en,
                        "description_sq": desc_sq,
                        "roster_class": "leadership",
                        "from_date": from_dt,
                        "from_precision": from_prec,
                        "to_date": to_dt,
                        "to_precision": to_prec,
                        "raw_excerpt": sent.strip()[:220],
                    }
                )

    return extracted


def load_deputies_cv_cache(metadata_dir: Path) -> Dict:
    """Load the cached parliamentary group rosters and deputy CV data from metadata/kuvendi_deputies_cvs.json."""
    cache_path = Path(metadata_dir) / "kuvendi_deputies_cvs.json"
    if cache_path.exists():
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}
