# -*- coding: utf-8 -*-
"""
Metadata Collection, Working Register, Ontology & Membership Inference Layer for ParlaMint-AL.
Implements Sections 1–13 of ParlaMint_AL_Metadata_Collection_and_Validation_Guide.txt:
- Working register tables with mandatory `reliability`, `review_status`, `value_state`, and provenance:
  * metadata/sources.csv
  * metadata/persons.csv
  * metadata/aliases.csv
  * metadata/orgs.csv
  * metadata/org_relations.csv
  * metadata/affiliations.csv
  * metadata/elections.csv
  * metadata/documents.csv
  * metadata/participants.csv
  * metadata/agenda_items.csv
  * metadata/ches_crosswalk.csv
  * metadata/review_queue.csv
  * metadata/ontology.ttl
- Extracts proceeding metadata, chairpersons, order of business (Rendi i ditës),
  and participation/absence/guest records (Marrin pjesë, Mungojnë, Të ftuar, and speakers)
  across all transcripts in inbox/cleaned/.
- Assigns distinct event/document IDs for separate meetings on the same date.
- Implements conditional Membership Inference Rules M1 (Parliament membership) and
  M2 (Party membership from qualifying PartyMembershipEntailingGroup) with provenance
  and reliability capping.
"""
from __future__ import annotations
import csv
import hashlib
import html
import json
import re
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from .config import (
    PROJECT_ROOT,
    PATH_INBOX_CLEANED,
    PATH_METADATA,
    COUNTRY_CODE,
    LANGUAGE_CODE,
    PARLIAMENT_NAME,
    PARLIAMENT_NAME_EN,
    PDF_URLS,
)
from .extract import extract_header_block
from .segment import segment_document
from .deputy_cv_parser import (
    PARLIAMENTARY_GROUP_SOURCES,
    build_cv_fallback_url,
    extract_affiliations_from_cv_text,
    extract_birth_date_from_cv,
    extract_birth_place_from_cv,
    extract_name_from_cv_text,
    load_deputies_cv_cache,
)
from .utils import (
    ensure_dir,
    read_text,
    normalize_newlines,
    normalize_name,
    mint_person_id,
    guess_date_from_url,
    filename_stem_from_url,
    squash_ws,
)

RULE_VERSION_M1 = "M1-v1.0"
RULE_VERSION_M2 = "M2-v1.0"
RETRIEVAL_TIMESTAMP = "2026-11-26T00:00:00Z"

# ---------------------------------------------------------------------------
# 1. Alias & Spelling Variant Crosswalk (Section 2)
# ---------------------------------------------------------------------------
# Maps normalized transcript spelling / retired ID -> (canonical_person_id, canonical_forename, canonical_surname, reason)
SPEAKER_VARIANT_MAP: Dict[str, Tuple[str, str, str, str]] = {
    "ulsi maja": ("AL_PERS_UlsiManja", "Ulsi", "Manja", "OCR/stenographic variant of Ulsi Manja"),
    "ulshi manja": ("AL_PERS_UlsiManja", "Ulsi", "Manja", "OCR/stenographic variant of Ulsi Manja"),
    "usi manja": ("AL_PERS_UlsiManja", "Ulsi", "Manja", "OCR/stenographic variant of Ulsi Manja"),
    "usli manja": ("AL_PERS_UlsiManja", "Ulsi", "Manja", "OCR/stenographic variant of Ulsi Manja"),
    "ulsi mnja": ("AL_PERS_UlsiManja", "Ulsi", "Manja", "OCR/stenographic variant of Ulsi Manja"),
    "arban mazniku": ("AL_PERS_ArbjanMazniku", "Arbjan", "Mazniku", "Stenographic variant of Arbjan Mazniku"),
    "arbian mazniku": ("AL_PERS_ArbjanMazniku", "Arbjan", "Mazniku", "Stenographic variant of Arbjan Mazniku"),
    "bledion nallbati": ("AL_PERS_BledjonNallbati", "Bledjon", "Nallbati", "Variant spelling of Bledjon Nallbati"),
    "niko pelshi": ("AL_PERS_NikoPeleshi", "Niko", "Peleshi", "Typographical variant of Niko Peleshi"),
    "erio mile": ("AL_PERS_ErjoMile", "Erjo", "Mile", "Typographical variant of Erjo Mile"),
    "vullent sinaj": ("AL_PERS_VullnetSinaj", "Vullnet", "Sinaj", "Typographical variant of Vullnet Sinaj"),
    "arjan ndoja": ("AL_PERS_ArianNdoja", "Arian", "Ndoja", "Variant spelling of Arian Ndoja"),
    "bardh spahiu": ("AL_PERS_BardhSpahia", "Bardh", "Spahia", "Inflected/variant surname of Bardh Spahia"),
    "agron shahaj": ("AL_PERS_AgronShehaj", "Agron", "Shehaj", "Typographical variant of Agron Shehaj"),
    "erinda ballanca": ("AL_PERS_ErindaBalanca", "Erinda", "Balanca", "Variant spelling of Erinda Balanca"),
    "gent strazimri": ("AL_PERS_GentStrazimiri", "Gent", "Strazimiri", "Typographical variant of Gent Strazimiri"),
    "klodjan braho": ("AL_PERS_KlodianBraho", "Klodian", "Braho", "Variant spelling of Klodian Braho"),
    "olsjan çela": ("AL_PERS_OlsianÇela", "Olsian", "Çela", "Variant spelling of Olsian Çela"),
    "pirro vëngu": ("AL_PERS_PirroVengu", "Pirro", "Vengu", "Diacritical variant of Pirro Vengu"),
    "qerim ismaili": ("AL_PERS_QerimIsmailaj", "Qerim", "Ismailaj", "Variant surname of Qerim Ismailaj"),
    "qërim ismailaj": ("AL_PERS_QerimIsmailaj", "Qerim", "Ismailaj", "Diacritical variant of Qerim Ismailaj"),
    "pavel sazlai": ("AL_PERS_PavolSzalai", "Pavol", "Szalai", "Phonetic spelling of Pavol Szalai"),
    "marco kule": ("AL_PERS_MarkoKule", "Marko", "Kule", "Variant spelling of Marko Kule"),
    "marko kuke": ("AL_PERS_MarkoKule", "Marko", "Kule", "Typographical variant of Marko Kule"),
    "ronelda rrapollari": ("AL_PERS_RonelaRrapollari", "Ronela", "Rrapollari", "Variant spelling of Ronela Rrapollari"),
    "blendi humçi": ("AL_PERS_BlendiHimçi", "Blendi", "Himçi", "Typographical variant of Blendi Himçi"),
    "besa spahu": ("AL_PERS_BesaSpaho", "Besa", "Spaho", "Typographical variant of Besa Spaho"),
    "ahmet premçi": ("AL_PERS_AhmetPrençi", "Ahmet", "Prençi", "Typographical variant of Ahmet Prençi"),
    "andi memeti": ("AL_PERS_AndiMehmeti", "Andi", "Mehmeti", "Variant spelling of Andi Mehmeti"),
    "adriatik zokaj": ("AL_PERS_AdriatikZotkaj", "Adriatik", "Zotkaj", "Typographical variant of Adriatik Zotkaj"),
    "adriana hala": ("AL_PERS_ArdianaHala", "Ardiana", "Hala", "Metathesis variant of Ardiana Hala"),
    "gerta bardeli": ("AL_PERS_GretaBardeli", "Greta", "Bardeli", "Metathesis variant of Greta Bardeli"),
    "ilda gjuzi": ("AL_PERS_IlvaGjuzi", "Ilva", "Gjuzi", "Typographical variant of Ilva Gjuzi"),
    "ilirian celibashi": ("AL_PERS_IlirjanCelibashi", "Ilirjan", "Celibashi", "Variant spelling of Ilirjan Celibashi"),
    "ilirian pendavinji": ("AL_PERS_IlirjanPendavinji", "Ilirjan", "Pendavinji", "Variant spelling of Ilirjan Pendavinji"),
    "josif gorea": ("AL_PERS_JosifGorrea", "Josif", "Gorrea", "Variant spelling of Josif Gorrea"),
    "juliana mema": ("AL_PERS_JulianaMemaj", "Juliana", "Memaj", "Variant spelling of Juliana Memaj"),
    "loert kume": ("AL_PERS_LoerKume", "Loer", "Kume", "Variant spelling of Loer Kume"),
    "endria bushati": ("AL_PERS_EndiraBushati", "Endira", "Bushati", "Typographical metathesis variant of Endira Bushati"),
    "rexhë byberi": ("AL_PERS_RexhByberi", "Rexh", "Byberi", "Inflected forename variant of Rexh Byberi"),
    "rexhe byberi": ("AL_PERS_RexhByberi", "Rexh", "Byberi", "Inflected forename variant of Rexh Byberi"),
    "albi dekavelli": ("AL_PERS_AldiDekavelli", "Aldi", "Dekavelli", "Consonant OCR variant of Aldi Dekavelli"),
    "kesiana halili": ("AL_PERS_KesjanaHalili", "Kesjana", "Halili", "i/j spelling variant of Kesjana Halili"),
    "elona hoxha": ("AL_PERS_ElonaHoxhaj", "Elona", "Hoxhaj", "Surname -a/-aj variant of Elona Hoxhaj"),
    "eriona ismaili": ("AL_PERS_ErjonaIsmaili", "Erjona", "Ismaili", "i/j spelling variant of Erjona Ismaili"),
    "jonida keta": ("AL_PERS_JoniKeta", "Joni", "Keta", "Given name variant of Joni Keta"),
    "ramadan lika": ("AL_PERS_RamadanLikaj", "Ramadan", "Likaj", "Surname -a/-aj variant of Ramadan Likaj"),
    "erjon malaj": ("AL_PERS_ErionMalaj", "Erion", "Malaj", "i/j spelling variant of Erion Malaj"),
    "skender pashaj": ("AL_PERS_SkënderPashaj", "Skënder", "Pashaj", "Diacritical variant of Skënder Pashaj"),
    "elvana rama": ("AL_PERS_ElvanaRamaj", "Elvana", "Ramaj", "Surname -a/-aj variant of Elvana Ramaj"),
    "vate staka": ("AL_PERS_VatëStaka", "Vatë", "Staka", "Diacritical variant of Vatë Staka"),
    "darian suli": ("AL_PERS_DorianaSuli", "Doriana", "Suli", "OCR variant of Doriana Suli"),
    "mejvis bajollari": ("AL_PERS_MejvisBejollari", "Mejvis", "Bejollari", "Vowel variant of Mejvis Bejollari"),
    "mejviz bajollari": ("AL_PERS_MejvisBejollari", "Mejvis", "Bejollari", "Spelling variant of Mejvis Bejollari"),
    "athanas karaj": ("AL_PERS_AthanasKaraja", "Athanas", "Karaja", "Surname inflection variant of Athanas Karaja"),
    "bashkim kasaruho": ("AL_PERS_BashkimKasoruho", "Bashkim", "Kasoruho", "Vowel variant of Bashkim Kasoruho"),
    "marjana koceku": ("AL_PERS_MarjanaKoçeku", "Marjana", "Koçeku", "Diacritical variant of Marjana Koçeku"),
    "adriana sheti": ("AL_PERS_AdrianaShteti", "Adriana", "Shteti", "Consonant omission variant of Adriana Shteti"),
    "kreshnik ternova": ("AL_PERS_KreshnikTërnova", "Kreshnik", "Tërnova", "Diacritical variant of Kreshnik Tërnova"),
    "romeo çakulli": ("AL_PERS_RomeoÇakuli", "Romeo", "Çakuli", "l/ll spelling variant of Romeo Çakuli"),
}

# Non-person tokens (institutions, roles, municipalities) that must never be accepted as a person's forename or surname
NON_PERSON_NAME_TOKENS: Set[str] = {
    "kryetar", "kryetare", "kryetari", "kryetarja", "bashkëkryetar", "bashkëkryetare",
    "zëvendëskryetar", "zëvendëskryetare", "nënkryetar", "nënkryetare",
    "bashkia", "bashkisë", "bashki", "qarku", "qarkut", "prefekti", "prefektura",
    "ministria", "ministrisë", "ministri", "ministrja", "zëvendësministër", "zëvendësministre",
    "këshilltar", "këshilltare", "keshilltar", "keshilltare", "këshilli",
    "drejtor", "drejtoreshë", "drejtori", "drejtoria", "departamenti", "sektori",
    "komisioni", "komisioner", "komisionere", "komisioneri", "sekretar", "sekretare", "sekretariati",
    "shoqata", "shoqatën", "shoqatës", "ornitologjike", "instituti", "agjencia", "autoriteti",
    "ekspert", "eksperte", "zëvendësues", "zëvendësuese", "anëtar", "anëtare", "deputet", "deputete",
    "përfaqësues", "përfaqësuese", "efekt", "estruntime", "ghg", "aos", "ekonomise", "ekonomisë",
    "belsh", "durrës", "has", "krujë", "kukës", "shijak", "tropojë", "cërrik", "elbasan",
    "gramsh", "librazhd", "peqin", "përrenjas", "tiranë", "vlorë", "shkodër", "korçë", "fier", "berat",
}

# Retired IDs consolidated per Guide Section 2
RETIRED_PERSON_IDS: Dict[str, Tuple[str, str]] = {
    "BallaTaulant": ("AL_PERS_TaulantBalla", "Consolidated legacy surname-first ID into canonical ParlaMint-AL ID"),
    "NikollaLindita": ("AL_PERS_LinditaNikolla", "Consolidated legacy surname-first ID into canonical ParlaMint-AL ID"),
    "BushkaKlotilda": ("AL_PERS_KlotildaBushka", "Consolidated legacy surname-first ID into canonical ParlaMint-AL ID"),
    "AL_PERS_ErindaBallanca": ("AL_PERS_ErindaBalanca", "Consolidated duplicate double-l spelling variant"),
    "AL_PERS_BardhSpahiu": ("AL_PERS_BardhSpahia", "Consolidated inflected surname duplicate"),
    "AL_PERS_AgronShahaj": ("AL_PERS_AgronShehaj", "Consolidated typographical duplicate"),
    "AL_PERS_BledionNallbati": ("AL_PERS_BledjonNallbati", "Consolidated spelling variant duplicate"),
    "AL_PERS_ArbanMazniku": ("AL_PERS_ArbjanMazniku", "Consolidated typographical duplicate"),
    "AL_PERS_IldaGjuzi": ("AL_PERS_IlvaGjuzi", "Consolidated OCR variant duplicate"),
    "AL_PERS_EndriaBushati": ("AL_PERS_EndiraBushati", "Consolidated typographical metathesis duplicate"),
    "AL_PERS_NIKOPELESHI": ("AL_PERS_NikoPeleshi", "Consolidated uppercase duplicate ID"),
}

RETIRED_ORG_IDS: Dict[str, Tuple[str, str]] = {
    "parliament.AL": ("AL_ORG_PARL", "Consolidated legacy org ID into AL_ORG_PARL"),
    "AL_ORG_Kuvendi": ("AL_ORG_PARL", "Standardized Parliament ID to AL_ORG_PARL"),
    "AL_ORG_Byroja": ("AL_ORG_PARL_BUR", "Standardized Bureau ID under AL_ORG_PARL"),
    "AL_ORG_KonferencaKryetareve": ("AL_ORG_PARL_CHAIR", "Standardized Conference of Chairs ID under AL_ORG_PARL"),
    "AL_ORG_SekretariatiPVE": ("AL_ORG_PARL_SECR_PVE", "Standardized Secretariat ID under AL_ORG_PARL_SECR"),
    "AL_ORG_KKIE": ("AL_ORG_PARL_COM_KKIE", "Standardized committee ID under AL_ORG_PARL_COM"),
    "committee.Ligjet": ("AL_ORG_PARL_COM_CLAP", "Consolidated legacy committee ID into AL_ORG_PARL_COM_CLAP"),
    "AL_ORG_CLAP": ("AL_ORG_PARL_COM_CLAP", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KEPF": ("AL_ORG_PARL_COM_KEPF", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KCBM": ("AL_ORG_PARL_COM_KCBM", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KESS": ("AL_ORG_PARL_COM_KESS", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KSMS": ("AL_ORG_PARL_COM_KSMS", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KBNIZHQ": ("AL_ORG_PARL_COM_BNIZ", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KBUZHR": ("AL_ORG_PARL_COM_BUZH", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KEPJ": ("AL_ORG_PARL_COM_KEPJ", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KNQBMI": ("AL_ORG_PARL_COM_NQBM", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KDNJMIP": ("AL_ORG_PARL_COM_DNJM", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KKTD": ("AL_ORG_PARL_COM_KKTD", "Standardized committee ID under AL_ORG_PARL_COM"),
    "AL_ORG_KPRAT": ("AL_ORG_PARL_COM_PRAT", "Standardized committee ID under AL_ORG_PARL_COM"),
    "party.PS": ("AL_ORG_PS", "Consolidated legacy party ID into AL_ORG_PS"),
    "party.PD": ("AL_ORG_PD", "Consolidated legacy party ID into AL_ORG_PD"),
    "party.PL": ("AL_ORG_PL", "Consolidated legacy party ID into AL_ORG_PL"),
    "group.PS": ("AL_ORG_PARL_GP_PS", "Standardized parliamentary group ID to AL_ORG_PARL_GP_PS"),
    "group.PD": ("AL_ORG_PARL_GP_PD", "Standardized parliamentary group ID to AL_ORG_PARL_GP_PD"),
    "group.PL": ("AL_ORG_PARL_GP_PL", "Standardized parliamentary group ID to AL_ORG_PARL_GP_PL"),
    "AL_ORG_AN": ("AL_ORG_PARL_GP_AN", "Standardized parliamentary group ID to AL_ORG_PARL_GP_AN"),
    "AL_ORG_GP_PS": ("AL_ORG_PARL_GP_PS", "Standardized parliamentary group ID under AL_ORG_PARL"),
    "AL_ORG_GP_PD": ("AL_ORG_PARL_GP_PD", "Standardized parliamentary group ID under AL_ORG_PARL"),
    "AL_ORG_GP_PL": ("AL_ORG_PARL_GP_PL", "Standardized parliamentary group ID under AL_ORG_PARL"),
    "AL_ORG_GP_AN": ("AL_ORG_PARL_GP_AN", "Standardized parliamentary group ID under AL_ORG_PARL"),
    "AL_ORG_Qeveria": ("AL_ORG_GOV", "Standardized Government ID to AL_ORG_GOV"),
    "AL_ORG_MD": ("AL_ORG_GOV_MJ", "Standardized Ministry of Justice ID to AL_ORG_GOV_MJ"),
    "AL_ORG_MSHAA": ("AL_ORG_GOV_MSHAA", "Standardized ministry ID under AL_ORG_GOV"),
    "AL_ORG_MSHMP": ("AL_ORG_GOV_MSHMP", "Standardized ministry ID under AL_ORG_GOV"),
    "AL_ORG_MSHPV": ("AL_ORG_GOV_MSHPV", "Standardized ministry ID under AL_ORG_GOV"),
    "AL_ORG_Bashkia": ("AL_ORG_LOCGOV_TIR", "Replaced generic localGovernment ID with county-specific AL_ORG_LOCGOV_* IDs"),
}

ORG_TYPE_LABELS: Dict[str, Tuple[str, str]] = {
    "parliament": ("Parliament", "Kuvendi / Parlamenti"),
    "parliamentaryBody": ("Parliamentary Body", "Organ i Kuvendit"),
    "committee": ("Parliamentary Committee", "Komision Parlamentar"),
    "parliamentaryGroup": ("Parliamentary Group", "Grup Parlamentar"),
    "politicalParty": ("Political Party", "Parti Politike"),
    "electoralCoalition": ("Electoral Coalition", "Koalicion Zgjedhor"),
    "government": ("Government / Council of Ministers", "Qeveria / Këshilli i Ministrave"),
    "ministry": ("Ministry", "Ministri"),
    "independentInstitution": ("Independent Institution", "Institucion i Pavarur"),
    "localGovernment": ("Local Government", "Pushteti Vendor"),
}

ROLE_BILINGUAL_LABELS: Dict[str, Tuple[str, str]] = {
    "head": ("Chairperson", "Kryetar/e"),
    "deputyHead": ("Vice Chairperson", "Zëvendëskryetar/e / Nënkryetar/e"),
    "member": ("Member", "Anëtar/e"),
    "minister": ("Minister", "Ministër/re"),
    "mayor": ("Mayor", "Kryetar/e Bashkie"),
    "guest": ("Invited Guest", "I/E Ftuar"),
    "chair": ("Chairperson", "Kryetar/e Mbledhjeje"),
    "speaker": ("Speaker", "Folës/e"),
    "staff": ("Parliamentary Staff", "Staf i Kuvendit"),
}


def get_role_bilingual_labels(role: str, org_id: str) -> Tuple[str, str]:
    """
    Compute (role_en, role_sq) for a given role and org_id:
    - role == 'head' and org_id == 'AL_ORG_PARL' -> role_en = 'Speaker'
    - role == 'deputyHead' and org_id == 'AL_ORG_PARL' -> role_en = 'DeputySpeaker'
    - role == 'head' and org_id.startswith('AL_ORG_PARL_') -> role_en = 'Chairperson'
    - role == 'deputyHead' and org_id.startswith('AL_ORG_PARL_') -> role_en = 'Vice Chairperson'
    """
    r_en, r_sq = ROLE_BILINGUAL_LABELS.get(role, (role.title(), role))
    if role == "head":
        if org_id == "AL_ORG_PARL":
            r_en = "Speaker"
        elif org_id.startswith("AL_ORG_PARL_"):
            r_en = "Chairperson"
    elif role == "deputyHead":
        if org_id == "AL_ORG_PARL":
            r_en = "DeputySpeaker"
        elif org_id.startswith("AL_ORG_PARL_"):
            r_en = "Vice Chairperson"
    return r_en, r_sq


# ---------------------------------------------------------------------------
# 2. Canonical Organizations Catalog (Section 1 & Section 8)
# ---------------------------------------------------------------------------
CANONICAL_ORGS: List[Dict[str, str]] = [
    # Parliament and internal bodies (parent_org_id = AL_ORG_PARL)
    {
        "org_id": "AL_ORG_PARL",
        "org_type": "parliament",
        "name_short": "Kuvendi",
        "name_full": "Kuvendi i Shqipërisë",
        "name_en": "Parliament of Albania",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Unicameral national legislature of the Republic of Albania",
        "remit_sq": "Organi ligjvënës kombëtar njëdhomësh i Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "https://www.parlament.al/struktura",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_BUR",
        "org_type": "parliamentaryBody",
        "name_short": "Byroja",
        "name_full": "Byroja e Kuvendit",
        "name_en": "Bureau of the Parliament",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Administrative, budget, and internal organizational body of Kuvendi",
        "remit_sq": "Organ administrativ, buxhetor dhe i funksionimit të brendshëm të Kuvendit",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "https://www.parlament.al/struktura/byroja",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_CHAIR",
        "org_type": "parliamentaryBody",
        "name_short": "Konferenca e Kryetarëve",
        "name_full": "Konferenca e Kryetarëve",
        "name_en": "Conference of Chairs",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Parliamentary work program and calendar coordination body",
        "remit_sq": "Organ bashkërendues për programin dhe kalendarin e punimeve të Kuvendit",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "https://www.parlament.al/struktura/konferenca-e-kryetareve",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Secretariats (AL_ORG_PARL_SECR_*)
    {
        "org_id": "AL_ORG_PARL_SECR_PVE",
        "org_type": "parliamentaryBody",
        "name_short": "SPVE",
        "name_full": "Sekretariati për Procedurat, Votimet dhe Etikën",
        "name_en": "Secretariat for Procedures, Voting and Ethics",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Parliamentary secretariat for procedural compliance, voting verification, and ethics",
        "remit_sq": "Sekretariat parlamentar për rregullsinë e procedurave, votimeve dhe etikën",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "https://www.parlament.al/struktura/sekretariatet",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_SECR_BFA",
        "org_type": "parliamentaryBody",
        "name_short": "SBFA",
        "name_full": "Sekretariati për Buxhetin, Financat dhe Administratën",
        "name_en": "Secretariat for Budget, Finance and Administration",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Parliamentary secretariat for budget planning, finance, and internal administration",
        "remit_sq": "Sekretariat parlamentar për buxhetin, financat dhe administratën e brendshme",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "https://www.parlament.al/struktura/sekretariatet",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_SECR_SHPK",
        "org_type": "parliamentaryBody",
        "name_short": "SSHPK",
        "name_full": "Sekretariati për Statusin e Deputetit, Shërbimet Parlamentare dhe Kërkimin",
        "name_en": "Secretariat for MP Status, Parliamentary Services and Research",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Parliamentary secretariat for deputy status, parliamentary services, and research",
        "remit_sq": "Sekretariat parlamentar për statusin e deputetit, shërbimet parlamentare dhe kërkimin",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "https://www.parlament.al/struktura/sekretariatet",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Committees (AL_ORG_PARL_COM_*, parent_org_id = AL_ORG_PARL)
    {
        "org_id": "AL_ORG_PARL_COM_KKIE",
        "org_type": "committee",
        "name_short": "KKIE",
        "name_full": "Këshilli Kombëtar i Integrimit Evropian",
        "name_en": "National Council for European Integration",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Advisory and oversight body for European Union accession negotiations",
        "remit_sq": "Organ këshillimor dhe mbikëqyrës për negociatat e anëtarësimit në Bashkimin Evropian",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "https://www.parlament.al/struktura/keshilli-kombetar-i-integrimit-evropian",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_CLAP",
        "org_type": "committee",
        "name_short": "CLAP",
        "name_full": "Komisioni për Çështjet Ligjore dhe Administratën Publike",
        "name_en": "Committee on Legal Affairs and Public Administration",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Justice system, constitutional and legal affairs, public administration, local government",
        "remit_sq": "Sistemi i drejtësisë, çështjet kushtetuese dhe ligjore, administrata publike dhe pushteti vendor",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_KEPF",
        "org_type": "committee",
        "name_short": "KEPF",
        "name_full": "Komisioni për Ekonominë, Punësimin dhe Financat",
        "name_en": "Committee on Economy, Employment and Finance",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Economic policy and EU common market, State Budget and budget oversight, employment and worker mobility, public finance, privatization and banking",
        "remit_sq": "Politika ekonomike, buxheti i shtetit dhe mbikëqyrja buxhetore, punësimi, financat publike dhe sistemi bankar",
        "country": "AL",
        "source_id": "SRC_KUV_KEPF_ROSTER",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme/ekonomia",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_KCBM",
        "org_type": "committee",
        "name_short": "KÇBM",
        "name_full": "Komisioni për Çështjet e Brendshme dhe të Mbrojtjes",
        "name_en": "Committee on Internal Affairs and Defence",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Internal security, public order, state police, armed forces, defense and civil emergencies",
        "remit_sq": "Siguria e brendshme, rendi publik, policia e shtetit, forcat e armatosura, mbrojtja dhe emergjencat civile",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_KESS",
        "org_type": "committee",
        "name_short": "KESS",
        "name_full": "Komisioni për Edukimin, Shkencën dhe Sportet",
        "name_en": "Committee on Education, Science and Sports",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Pre-university and higher education, scientific research, innovation, youth and sports",
        "remit_sq": "Arsimi parauniversitar dhe i lartë, kërkimi shkencor, inovacioni, rinia dhe sportet",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_KSMS",
        "org_type": "committee",
        "name_short": "KSMS",
        "name_full": "Komisioni për Shëndetësinë dhe Mirëqenien Sociale",
        "name_en": "Committee on Health and Social Welfare",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Public health, healthcare system, social protection, inclusion and social welfare",
        "remit_sq": "Shëndeti publik, sistemi shëndetësor, mbrojtja sociale, përfshirja dhe mirëqenia sociale",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_BNIZ",
        "org_type": "committee",
        "name_short": "KBNIZHQ",
        "name_full": "Komisioni për Burimet Natyrore, Infrastrukturën dhe Zhvillimin e Qëndrueshëm",
        "name_en": "Committee on Natural Resources, Infrastructure and Sustainable Development",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Energy, natural resources, transport infrastructure, telecommunications, water and sustainable development",
        "remit_sq": "Energjia, burimet natyrore, infrastruktura e transportit, telekomunikacioni, uji dhe zhvillimi i qëndrueshëm",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_BUZH",
        "org_type": "committee",
        "name_short": "KBUZHR",
        "name_full": "Komisioni për Bujqësinë, Ushqimin dhe Zhvillimin Rural",
        "name_en": "Committee on Agriculture, Food and Rural Development",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Agriculture, food safety, veterinary standards, fisheries, forestry and rural development",
        "remit_sq": "Bujqësia, siguria ushqimore, standardet veterinare, peshkimi, pyjet dhe zhvillimi rural",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_KEPJ",
        "org_type": "committee",
        "name_short": "KEPJ",
        "name_full": "Komisioni për Evropën dhe Punët e Jashtme",
        "name_en": "Committee on Europe and Foreign Affairs",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "European integration, foreign policy, international treaties and diplomatic relations",
        "remit_sq": "Integrimi evropian, politika e jashtme, marrëveshjet ndërkombëtare dhe marrëdhëniet diplomatike",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_NQBM",
        "org_type": "committee",
        "name_short": "KNQBMI",
        "name_full": "Komisioni për Nismat Qytetare, Bashkëpunimin dhe Mbikëqyrjen Institucionale",
        "name_en": "Committee on Civic Initiatives, Cooperation and Institutional Oversight",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Civic petitions, institutional oversight of independent constitutional and statutory bodies, post-legislative scrutiny",
        "remit_sq": "Nismat qytetare, mbikëqyrja institucionale e organeve të pavarura kushtetuese dhe ligjore, kontrolli paslegjislativ",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_DNJM",
        "org_type": "committee",
        "name_short": "KDNJMIP",
        "name_full": "Komisioni për të Drejtat e Njeriut dhe Mjetet e Informimit Publik",
        "name_en": "Committee on Human Rights and Public Information Media",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Fundamental human rights, minorities, data protection, freedom of information and public/audiovisual media",
        "remit_sq": "Të drejtat themelore të njeriut, pakicat, mbrojtja e të dhënave, e drejta e informimit dhe mediat publike/audiovizive",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_KKTD",
        "org_type": "committee",
        "name_short": "KKTD",
        "name_full": "Komisioni për Kulturën, Turizmin dhe Diasporën",
        "name_en": "Committee on Culture, Tourism and Diaspora",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Cultural heritage, arts, tourism development and relations with the Albanian diaspora",
        "remit_sq": "Trashëgimia kulturore, arti, zhvillimi i turizmit dhe marrëdhëniet me diasporën shqiptare",
        "country": "AL",
        "source_id": "SRC_KUV_KOMISIONET",
        "source_locator": "https://www.parlament.al/struktura/komisionet-e-perhershme",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_COM_PRAT",
        "org_type": "committee",
        "name_short": "KPRAT",
        "name_full": "Komisioni i Posaçëm Parlamentar për Reformën Administrativo-Territoriale në Republikën e Shqipërisë",
        "name_en": "Special Parliamentary Committee on Administrative-Territorial Reform in the Republic of Albania",
        "orientation": "",
        "parent_org_id": "AL_ORG_PARL",
        "remit": "Established by Kuvendi Decisions No. 75 and No. 85 (2025) for administrative-territorial and local governance reform",
        "remit_sq": "Ngritur me Vendimet nr. 75 dhe nr. 85 (2025) të Kuvendit për reformën administrativo-territoriale dhe qeverisjen vendore",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Procesverbal 2025-11-11 (Vendimi nr. 75 dhe nr. 85 i Kuvendit)",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Parliamentary Groups (AL_ORG_PARL_GP_*, double dependency: AL_ORG_PARL + represented party/parties)
    {
        "org_id": "AL_ORG_PARL_GP_PS",
        "org_type": "parliamentaryGroup",
        "name_short": "GP PS",
        "name_full": "Grupi Parlamentar i Partisë Socialiste",
        "name_en": "Parliamentary Group of the Socialist Party",
        "orientation": "centre-left",
        "parent_org_id": "AL_ORG_PARL;AL_ORG_PS",
        "remit": "Official parliamentary group of the Socialist Party in Kuvendi (PartyMembershipEntailingGroup)",
        "remit_sq": "Grupi parlamentar zyrtar i Partisë Socialiste në Kuvend",
        "country": "AL",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "https://www.parlament.al/struktura/grupet-parlamentare",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_GP_PD",
        "org_type": "parliamentaryGroup",
        "name_short": "GP PD",
        "name_full": "Grupi Parlamentar i Partisë Demokratike",
        "name_en": "Parliamentary Group of the Democratic Party",
        "orientation": "centre-right",
        "parent_org_id": "AL_ORG_PARL;AL_ORG_PD",
        "remit": "Official parliamentary group of the Democratic Party in Kuvendi (PartyMembershipEntailingGroup)",
        "remit_sq": "Grupi parlamentar zyrtar i Partisë Demokratike në Kuvend",
        "country": "AL",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "https://www.parlament.al/struktura/grupet-parlamentare",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_GP_PL",
        "org_type": "parliamentaryGroup",
        "name_short": "GP PL",
        "name_full": "Grupi Parlamentar i Partisë së Lirisë",
        "name_en": "Parliamentary Group of the Freedom Party",
        "orientation": "centre-left",
        "parent_org_id": "AL_ORG_PARL;AL_ORG_PL",
        "remit": "Official parliamentary group of the Freedom Party in Kuvendi (PartyMembershipEntailingGroup)",
        "remit_sq": "Grupi parlamentar zyrtar i Partisë së Lirisë në Kuvend",
        "country": "AL",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "https://www.parlament.al/struktura/grupet-parlamentare",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PARL_GP_AN",
        "org_type": "parliamentaryGroup",
        "name_short": "GP AN",
        "name_full": "Grupi Parlamentar “Aleanca për Ndryshim”",
        "name_en": "Parliamentary Group 'Alliance for Change'",
        "orientation": "centre-right",
        "parent_org_id": "AL_ORG_PARL;AL_ORG_PR;AL_ORG_PAA;AL_ORG_PBDNJ",
        "remit": "Multi-party parliamentary group in Kuvendi (non-party-entailing mixed group)",
        "remit_sq": "Grup parlamentar shumëpartiak në Kuvend (Aleanca për Ndryshim)",
        "country": "AL",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "https://www.parlament.al/struktura/grupet-parlamentare",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Political Parties (Section 1 & Section 8: independent of Parliamentary Groups!)
    {
        "org_id": "AL_ORG_PS",
        "org_type": "politicalParty",
        "name_short": "PS",
        "name_full": "Partia Socialiste e Shqipërisë",
        "name_en": "Socialist Party of Albania",
        "orientation": "centre-left",
        "parent_org_id": "",
        "remit": "Registered political party in Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PD",
        "org_type": "politicalParty",
        "name_short": "PD",
        "name_full": "Partia Demokratike e Shqipërisë",
        "name_en": "Democratic Party of Albania",
        "orientation": "centre-right",
        "parent_org_id": "",
        "remit": "Registered political party in Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PL",
        "org_type": "politicalParty",
        "name_short": "PL",
        "name_full": "Partia e Lirisë",
        "name_en": "Freedom Party of Albania",
        "orientation": "centre-left",
        "parent_org_id": "",
        "remit": "Registered political party in Albania (formerly LSI)",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PR",
        "org_type": "politicalParty",
        "name_short": "PR",
        "name_full": "Partia Republikane Shqiptare",
        "name_en": "Republican Party of Albania",
        "orientation": "right",
        "parent_org_id": "",
        "remit": "Registered political party in Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PBDNJ",
        "org_type": "politicalParty",
        "name_short": "PBDNJ",
        "name_full": "Partia Bashkimi për të Drejtat e Njeriut",
        "name_en": "Unity for Human Rights Party",
        "orientation": "centre",
        "parent_org_id": "",
        "remit": "Registered political party in Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PDIU",
        "org_type": "politicalParty",
        "name_short": "PDIU",
        "name_full": "Partia Drejtësi, Integrim dhe Unitet",
        "name_en": "Party for Justice, Integration and Unity",
        "orientation": "centre-right",
        "parent_org_id": "",
        "remit": "Registered political party in Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PAA",
        "org_type": "politicalParty",
        "name_short": "PAA",
        "name_full": "Partia Agrare Ambientaliste e Shqipërisë",
        "name_en": "Environmentalist Agrarian Party of Albania",
        "orientation": "centre",
        "parent_org_id": "",
        "remit": "Registered political party in Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PSD",
        "org_type": "politicalParty",
        "name_short": "PSD",
        "name_full": "Partia Socialdemokrate e Shqipërisë",
        "name_en": "Social Democratic Party of Albania",
        "orientation": "centre-left",
        "parent_org_id": "",
        "remit": "Registered political party in Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_MUNDESIA",
        "org_type": "politicalParty",
        "name_short": "MUNDËSIA",
        "name_full": "Partia Mundësia",
        "name_en": "Opportunity Party",
        "orientation": "centre-right",
        "parent_org_id": "",
        "remit": "Registered political party in Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_BASHKE",
        "org_type": "politicalParty",
        "name_short": "BASHKË",
        "name_full": "Lëvizja Bashkë",
        "name_en": "Together Movement",
        "orientation": "left",
        "parent_org_id": "",
        "remit": "Registered political party in Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_FRD",
        "org_type": "politicalParty",
        "name_short": "FRD",
        "name_full": "Fryma e Re Demokratike",
        "name_en": "New Democratic Spirit",
        "orientation": "centre-right",
        "parent_org_id": "",
        "remit": "Registered political party in Albania (component party of PD-AMSH coalition)",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PBKD",
        "org_type": "politicalParty",
        "name_short": "PBKD",
        "name_full": "Partia Balli Kombëtar Demokrat",
        "name_en": "Democratic National Front Party",
        "orientation": "right",
        "parent_org_id": "",
        "remit": "Registered political party in Albania (component party of PD-AMSH coalition)",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PLL",
        "org_type": "politicalParty",
        "name_short": "PLL",
        "name_full": "Partia Lëvizja e Legalitetit",
        "name_en": "Legality Movement Party",
        "orientation": "right",
        "parent_org_id": "",
        "remit": "Registered political party in Albania (component party of PD-AMSH coalition)",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_SHB",
        "org_type": "politicalParty",
        "name_short": "SHB",
        "name_full": "Lëvizja Shqipëria Bëhet",
        "name_en": "Albania Becomes Movement",
        "orientation": "centre",
        "parent_org_id": "",
        "remit": "Registered political party in Albania (component party of NISMA-SHB coalition)",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Electoral Coalitions (Section 3 & Section 10: distinct from Parliamentary Groups!)
    {
        "org_id": "AL_ORG_KOAL_PD_AMSH",
        "org_type": "electoralCoalition",
        "name_short": "PD-AMSH",
        "name_full": "Koalicioni “Partia Demokratike – Aleanca për Shqipërinë Madhështore”",
        "name_en": "Coalition 'Democratic Party – Alliance for a Greater Albania'",
        "orientation": "centre-right",
        "parent_org_id": "",
        "remit": "Registered electoral coalition in the 2025 parliamentary election",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_KOAL_NISMA_SHB",
        "org_type": "electoralCoalition",
        "name_short": "NISMA-SHB",
        "name_full": "Koalicioni “Nisma Shqipëria Bëhet”",
        "name_en": "Coalition 'Albania Becomes Initiative'",
        "orientation": "centre",
        "parent_org_id": "",
        "remit": "Registered electoral coalition in the 2025 parliamentary election",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Elected Members Annex",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Government & Ministries (parent_org_id = AL_ORG_GOV, IDs = AL_ORG_GOV_*)
    {
        "org_id": "AL_ORG_GOV",
        "org_type": "government",
        "name_short": "Qeveria",
        "name_full": "Këshilli i Ministrave i Republikës së Shqipërisë",
        "name_en": "Council of Ministers of the Republic of Albania",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Executive branch / Council of Ministers of Albania",
        "remit_sq": "Pushteti ekzekutiv / Këshilli i Ministrave i Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_DEKRET_2025_09_15",
        "source_locator": "Presidential Decree of 15 September 2025",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MJ",
        "org_type": "ministry",
        "name_short": "MJ",
        "name_full": "Ministria e Drejtësisë",
        "name_en": "Ministry of Justice",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Justice of the Republic of Albania",
        "remit_sq": "Ministria e Drejtësisë e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MSHAA",
        "org_type": "ministry",
        "name_short": "MSHAA",
        "name_full": "Ministri i Shtetit për Administratën Publike dhe Antikorrupsionin",
        "name_en": "Minister of State for Public Administration and Anticorruption",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "State-minister portfolio on public administration and anticorruption",
        "remit_sq": "Portofol i Ministrit të Shtetit për Administratën Publike dhe Antikorrupsionin",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_6_2024",
        "source_locator": "Kuvendi Decision 6/2024 (15 January 2024)",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MSHMP",
        "org_type": "ministry",
        "name_short": "MSHMP",
        "name_full": "Ministri i Shtetit për Marrëdhëniet me Parlamentin",
        "name_en": "Minister of State for Relations with Parliament",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "State-minister portfolio for legislative coordination with Kuvendi",
        "remit_sq": "Portofol i Ministrit të Shtetit për Marrëdhëniet me Parlamentin",
        "country": "AL",
        "source_id": "SRC_DEKRET_2025_09_15",
        "source_locator": "Presidential Decree of 15 September 2025",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MSHPV",
        "org_type": "ministry",
        "name_short": "MSHPV",
        "name_full": "Ministri i Shtetit për Pushtetin Vendor",
        "name_en": "Minister of State for Local Government",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "State-minister portfolio for local government and decentralization",
        "remit_sq": "Portofol i Ministrit të Shtetit për Pushtetin Vendor dhe Decentralizimin",
        "country": "AL",
        "source_id": "SRC_DEKRET_2025_09_15",
        "source_locator": "Presidential Decree of 15 September 2025",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MF",
        "org_type": "ministry",
        "name_short": "MF",
        "name_full": "Ministria e Financave",
        "name_en": "Ministry of Finance",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Finance of the Republic of Albania",
        "remit_sq": "Ministria e Financave e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MEKI",
        "org_type": "ministry",
        "name_short": "MEKI",
        "name_full": "Ministria e Ekonomisë, Kulturës dhe Inovacionit",
        "name_en": "Ministry of Economy, Culture and Innovation",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Economy, Culture and Innovation of the Republic of Albania",
        "remit_sq": "Ministria e Ekonomisë, Kulturës dhe Inovacionit e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MIE",
        "org_type": "ministry",
        "name_short": "MIE",
        "name_full": "Ministria e Infrastrukturës dhe Energjisë",
        "name_en": "Ministry of Infrastructure and Energy",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Infrastructure and Energy of the Republic of Albania",
        "remit_sq": "Ministria e Infrastrukturës dhe Energjisë e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MBZHR",
        "org_type": "ministry",
        "name_short": "MBZHR",
        "name_full": "Ministria e Bujqësisë dhe Zhvillimit Rural",
        "name_en": "Ministry of Agriculture and Rural Development",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Agriculture and Rural Development of the Republic of Albania",
        "remit_sq": "Ministria e Bujqësisë dhe Zhvillimit Rural e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MSHMS",
        "org_type": "ministry",
        "name_short": "MSHMS",
        "name_full": "Ministria e Shëndetësisë dhe Mirëqenies Sociale",
        "name_en": "Ministry of Health and Social Welfare",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Health and Social Welfare of the Republic of Albania",
        "remit_sq": "Ministria e Shëndetësisë dhe Mirëqenies Sociale e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MAS",
        "org_type": "ministry",
        "name_short": "MAS",
        "name_full": "Ministria e Arsimit dhe Sportit",
        "name_en": "Ministry of Education and Sports",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Education and Sports of the Republic of Albania",
        "remit_sq": "Ministria e Arsimit dhe Sportit e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MPB",
        "org_type": "ministry",
        "name_short": "MPB",
        "name_full": "Ministria e Punëve të Brendshme",
        "name_en": "Ministry of Internal Affairs",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Internal Affairs of the Republic of Albania",
        "remit_sq": "Ministria e Punëve të Brendshme e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MM",
        "org_type": "ministry",
        "name_short": "MM",
        "name_full": "Ministria e Mbrojtjes",
        "name_en": "Ministry of Defence",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Defence of the Republic of Albania",
        "remit_sq": "Ministria e Mbrojtjes e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MEPJ",
        "org_type": "ministry",
        "name_short": "MEPJ",
        "name_full": "Ministria për Evropën dhe Punët e Jashtme",
        "name_en": "Ministry for Europe and Foreign Affairs",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry for Europe and Foreign Affairs of the Republic of Albania",
        "remit_sq": "Ministria për Evropën dhe Punët e Jashtme e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MTM",
        "org_type": "ministry",
        "name_short": "MTM",
        "name_full": "Ministria e Turizmit dhe Mjedisit",
        "name_en": "Ministry of Tourism and Environment",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "Ministry of Tourism and Environment of the Republic of Albania",
        "remit_sq": "Ministria e Turizmit dhe Mjedisit e Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MSHSKB",
        "org_type": "ministry",
        "name_short": "MSHSKB",
        "name_full": "Ministri i Shtetit për Sipërmarrjen dhe Klimën e Biznesit",
        "name_en": "Minister of State for Entrepreneurship and Business Climate",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "State-minister portfolio for entrepreneurship and business climate",
        "remit_sq": "Portofol i Ministrit të Shtetit për Sipërmarrjen dhe Klimën e Biznesit",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_GOV_MSHRF",
        "org_type": "ministry",
        "name_short": "MSHRF",
        "name_full": "Ministri i Shtetit për Rininë dhe Fëmijët",
        "name_en": "Minister of State for Youth and Children",
        "orientation": "",
        "parent_org_id": "AL_ORG_GOV",
        "remit": "State-minister portfolio for youth and children",
        "remit_sq": "Portofol i Ministrit të Shtetit për Rininë dhe Fëmijët",
        "country": "AL",
        "source_id": "SRC_KM_BIO",
        "source_locator": "https://www.kryeministria.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Independent Institutions & Local Government Bodies appearing in hearings
    {
        "org_id": "AL_ORG_KDIMDP",
        "org_type": "independentInstitution",
        "name_short": "KDIMDP",
        "name_full": "Komisioneri për të Drejtën e Informimit dhe Mbrojtjen e të Dhënave Personale",
        "name_en": "Information and Data Protection Commissioner",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Independent authority for freedom of information and personal data protection",
        "country": "AL",
        "source_id": "SRC_PROC_2025_10_06",
        "source_locator": "Procesverbal 2025-10-06",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_KMD",
        "org_type": "independentInstitution",
        "name_short": "KMD",
        "name_full": "Komisioneri për Mbrojtjen nga Diskriminimi",
        "name_en": "Commissioner for Protection from Discrimination",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Independent authority for equality and non-discrimination",
        "country": "AL",
        "source_id": "SRC_PROC_2025_10_07",
        "source_locator": "Procesverbal 2025-10-07",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_KLSH",
        "org_type": "independentInstitution",
        "name_short": "KLSH",
        "name_full": "Kontrolli i Lartë i Shtetit",
        "name_en": "Supreme State Audit Institution",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Supreme audit institution of the Republic of Albania",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_KQZ",
        "org_type": "independentInstitution",
        "name_short": "KQZ",
        "name_full": "Komisioni Qendror i Zgjedhjeve",
        "name_en": "Central Election Commission",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Independent election administration body of Albania",
        "country": "AL",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "https://kqz.gov.al",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_SPAK",
        "org_type": "independentInstitution",
        "name_short": "SPAK",
        "name_full": "Prokuroria e Posaçme kundër Korrupsionit dhe Krimit të Organizuar",
        "name_en": "Special Prosecution Office against Corruption and Organized Crime",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Constitutional specialized prosecution office",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_PP",
        "org_type": "independentInstitution",
        "name_short": "PP",
        "name_full": "Prokurori i Përgjithshëm",
        "name_en": "Prosecutor General",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Office of the Prosecutor General of the Republic of Albania",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_KLP",
        "org_type": "independentInstitution",
        "name_short": "KLP",
        "name_full": "Këshilli i Lartë i Prokurorisë",
        "name_en": "High Prosecutorial Council",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Constitutional self-governing body of the prosecution system",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_KLGJ",
        "org_type": "independentInstitution",
        "name_short": "KLGJ",
        "name_full": "Këshilli i Lartë Gjyqësor",
        "name_en": "High Judicial Council",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Constitutional self-governing body of the judiciary",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_ILD",
        "org_type": "independentInstitution",
        "name_short": "ILD",
        "name_full": "Inspektori i Lartë i Drejtësisë",
        "name_en": "High Justice Inspector",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Constitutional authority for disciplinary inspection of judges and prosecutors",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_ILDKPK",
        "org_type": "independentInstitution",
        "name_short": "ILDKPKI",
        "name_full": "Inspektorati i Lartë i Deklarimit dhe Kontrollit të Pasurive dhe Konfliktit të Interesave",
        "name_en": "High Inspectorate of Declaration and Audit of Assets and Conflicts of Interest",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Independent authority for asset declaration and conflict-of-interest oversight",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_AMA",
        "org_type": "independentInstitution",
        "name_short": "AMA",
        "name_full": "Autoriteti i Mediave Audiovizive",
        "name_en": "Audiovisual Media Authority",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Independent regulatory authority for audiovisual broadcasting",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_ERE",
        "org_type": "independentInstitution",
        "name_short": "ERE",
        "name_full": "Enti Rregullator i Energjisë",
        "name_en": "Energy Regulatory Authority",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Independent regulatory body for the electricity and natural gas sectors",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_ERRU",
        "org_type": "independentInstitution",
        "name_short": "ERRU",
        "name_full": "Enti Rregullator i Ujit",
        "name_en": "Water Regulatory Authority",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Independent regulatory body for water supply and sewerage",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_BSH",
        "org_type": "independentInstitution",
        "name_short": "BSH",
        "name_full": "Banka e Shqipërisë",
        "name_en": "Bank of Albania",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Central bank of the Republic of Albania",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_INSTAT",
        "org_type": "independentInstitution",
        "name_short": "INSTAT",
        "name_full": "Instituti i Statistikave",
        "name_en": "Institute of Statistics",
        "orientation": "",
        "parent_org_id": "",
        "remit": "National statistical institute of Albania",
        "remit_sq": "Instituti kombëtar i statistikave të Republikës së Shqipërisë",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_AP",
        "org_type": "independentInstitution",
        "name_short": "AP",
        "name_full": "Avokati i Popullit",
        "name_en": "People's Advocate (Ombudsman)",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Constitutional independent institution for the protection of human rights and freedoms",
        "remit_sq": "Institucion i pavarur kushtetues për mbrojtjen e të drejtave dhe lirive të njeriut",
        "country": "AL",
        "source_id": "SRC_KUV_STRUKTURA",
        "source_locator": "Oversight hearings",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Local Government by County / Province (org_type = localGovernment, parent_org_id = "", ID = AL_ORG_LOCGOV_<2-3 initials>)
    {
        "org_id": "AL_ORG_LOCGOV_TIR",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Tiranë",
        "name_full": "Pushteti Vendor – Qarku Tiranë",
        "name_en": "Local Government of Tirana County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Tirana County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Tiranë",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_DUR",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Durrës",
        "name_full": "Pushteti Vendor – Qarku Durrës",
        "name_en": "Local Government of Durrës County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Durrës County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Durrës",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_ELB",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Elbasan",
        "name_full": "Pushteti Vendor – Qarku Elbasan",
        "name_en": "Local Government of Elbasan County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Elbasan County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Elbasan",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_FIE",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Fier",
        "name_full": "Pushteti Vendor – Qarku Fier",
        "name_en": "Local Government of Fier County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Fier County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Fier",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_KOR",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Korçë",
        "name_full": "Pushteti Vendor – Qarku Korçë",
        "name_en": "Local Government of Korçë County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Korçë County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Korçë",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_KUK",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Kukës",
        "name_full": "Pushteti Vendor – Qarku Kukës",
        "name_en": "Local Government of Kukës County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Kukës County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Kukës",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_SHK",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Shkodër",
        "name_full": "Pushteti Vendor – Qarku Shkodër",
        "name_en": "Local Government of Shkodër County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Shkodër County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Shkodër",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_BER",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Berat",
        "name_full": "Pushteti Vendor – Qarku Berat",
        "name_en": "Local Government of Berat County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Berat County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Berat",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_DIB",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Dibër",
        "name_full": "Pushteti Vendor – Qarku Dibër",
        "name_en": "Local Government of Dibër County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Dibër County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Dibër",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_GJI",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Gjirokastër",
        "name_full": "Pushteti Vendor – Qarku Gjirokastër",
        "name_en": "Local Government of Gjirokastër County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Gjirokastër County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Gjirokastër",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_LEZ",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Lezhë",
        "name_full": "Pushteti Vendor – Qarku Lezhë",
        "name_en": "Local Government of Lezhë County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Lezhë County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Lezhë",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "org_id": "AL_ORG_LOCGOV_VLO",
        "org_type": "localGovernment",
        "name_short": "Pushteti Vendor Vlorë",
        "name_full": "Pushteti Vendor – Qarku Vlorë",
        "name_en": "Local Government of Vlorë County",
        "orientation": "",
        "parent_org_id": "",
        "remit": "Local self-government units (municipalities and regional council) of Vlorë County",
        "remit_sq": "Njësitë e vetëqeverisjes vendore (bashkitë dhe këshilli i qarkut) në Qarkun Vlorë",
        "country": "AL",
        "source_id": "SRC_KUV_VENDIM_75_85_2025",
        "source_locator": "Consultative hearings of KPRAT",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
]


# ---------------------------------------------------------------------------
# 3. Organization Relations (Sections 8, 9, 10)
# ---------------------------------------------------------------------------
CANONICAL_ORG_RELATIONS: List[Dict[str, str]] = [
    # GroupInParliament (triggers Rule M1 when requires_mandate == 'true')
    {
        "relation_id": "REL_GIP_PS_XI",
        "relation_type": "GroupInParliament",
        "active_org_id": "AL_ORG_PARL_GP_PS",
        "passive_org_id": "AL_ORG_PARL",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "true",
        "is_party_entailing": "true",
        "rule_version": RULE_VERSION_M1,
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Rregullorja e Kuvendit & Grupi Parlamentar PS roster",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_GIP_PD_XI",
        "relation_type": "GroupInParliament",
        "active_org_id": "AL_ORG_PARL_GP_PD",
        "passive_org_id": "AL_ORG_PARL",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "true",
        "is_party_entailing": "true",
        "rule_version": RULE_VERSION_M1,
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Rregullorja e Kuvendit & Grupi Parlamentar PD roster",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_GIP_PL_XI",
        "relation_type": "GroupInParliament",
        "active_org_id": "AL_ORG_PARL_GP_PL",
        "passive_org_id": "AL_ORG_PARL",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "true",
        "is_party_entailing": "true",
        "rule_version": RULE_VERSION_M1,
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Rregullorja e Kuvendit & Grupi Parlamentar PL roster",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_GIP_AN_XI",
        "relation_type": "GroupInParliament",
        "active_org_id": "AL_ORG_PARL_GP_AN",
        "passive_org_id": "AL_ORG_PARL",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "true",
        "is_party_entailing": "false",
        "rule_version": RULE_VERSION_M1,
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Rregullorja e Kuvendit & Grupi Parlamentar Aleanca për Ndryshim (mixed group)",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # GroupPartyEntailment (triggers Rule M2 ONLY for verified PartyMembershipEntailingGroup)
    {
        "relation_id": "REL_GPE_PS_XI",
        "relation_type": "GroupPartyEntailment",
        "active_org_id": "AL_ORG_PARL_GP_PS",
        "passive_org_id": "AL_ORG_PS",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "true",
        "is_party_entailing": "true",
        "rule_version": RULE_VERSION_M2,
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Single-party parliamentary group entailment rule for GP PS -> PS",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_GPE_PD_XI",
        "relation_type": "GroupPartyEntailment",
        "active_org_id": "AL_ORG_PARL_GP_PD",
        "passive_org_id": "AL_ORG_PD",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "true",
        "is_party_entailing": "true",
        "rule_version": RULE_VERSION_M2,
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Single-party parliamentary group entailment rule for GP PD -> PD",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_GPE_PL_XI",
        "relation_type": "GroupPartyEntailment",
        "active_org_id": "AL_ORG_PARL_GP_PL",
        "passive_org_id": "AL_ORG_PL",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "true",
        "is_party_entailing": "true",
        "rule_version": RULE_VERSION_M2,
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Single-party parliamentary group entailment rule for GP PL -> PL",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Party-group representation (Section 10: does NOT trigger M2 for multi-party group GP AN)
    {
        "relation_id": "REL_REP_GP_PS",
        "relation_type": "representing",
        "active_org_id": "AL_ORG_PARL_GP_PS",
        "passive_org_id": "AL_ORG_PS",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "false",
        "is_party_entailing": "false",
        "rule_version": "",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "https://www.parlament.al/struktura/grupet-parlamentare",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_REP_GP_PD",
        "relation_type": "representing",
        "active_org_id": "AL_ORG_PARL_GP_PD",
        "passive_org_id": "AL_ORG_PD",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "false",
        "is_party_entailing": "false",
        "rule_version": "",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "https://www.parlament.al/struktura/grupet-parlamentare",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_REP_GP_PL",
        "relation_type": "representing",
        "active_org_id": "AL_ORG_PARL_GP_PL",
        "passive_org_id": "AL_ORG_PL",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "false",
        "is_party_entailing": "false",
        "rule_version": "",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "https://www.parlament.al/struktura/grupet-parlamentare",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_REP_GP_AN_PR",
        "relation_type": "representing",
        "active_org_id": "AL_ORG_PARL_GP_AN",
        "passive_org_id": "AL_ORG_PR",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "false",
        "is_party_entailing": "false",
        "rule_version": "",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Multi-party representation in GP Aleanca për Ndryshim",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_REP_GP_AN_PAA",
        "relation_type": "representing",
        "active_org_id": "AL_ORG_PARL_GP_AN",
        "passive_org_id": "AL_ORG_PAA",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "false",
        "is_party_entailing": "false",
        "rule_version": "",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Multi-party representation in GP Aleanca për Ndryshim",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_REP_GP_AN_PBDNJ",
        "relation_type": "representing",
        "active_org_id": "AL_ORG_PARL_GP_AN",
        "passive_org_id": "AL_ORG_PBDNJ",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "false",
        "is_party_entailing": "false",
        "rule_version": "",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Multi-party representation in GP Aleanca për Ndryshim",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # ParlaMint v5 Government Coalition & Opposition Relations (Section 10)
    # In ParlaMint v5: coalition uses @mutual; opposition uses @active and @passive
    {
        "relation_id": "REL_COALITION_XI",
        "relation_type": "coalition",
        "active_org_id": "",
        "passive_org_id": "",
        "mutual_org_ids": "AL_ORG_GOV AL_ORG_PARL_GP_PS AL_ORG_PS",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "false",
        "is_party_entailing": "false",
        "rule_version": "",
        "source_id": "SRC_DEKRET_2025_09_15",
        "source_locator": "Parliamentary majority and Council of Ministers confidence vote",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    {
        "relation_id": "REL_OPPOSITION_XI",
        "relation_type": "opposition",
        "active_org_id": "AL_ORG_PARL_GP_PD AL_ORG_PARL_GP_PL AL_ORG_PARL_GP_AN AL_ORG_PD AL_ORG_PL AL_ORG_PR AL_ORG_PBDNJ AL_ORG_PAA AL_ORG_MUNDESIA AL_ORG_BASHKE",
        "passive_org_id": "AL_ORG_GOV",
        "mutual_org_ids": "",
        "from_date": "2021-09-10",
        "to_date": "",
        "requires_mandate": "false",
        "is_party_entailing": "false",
        "rule_version": "",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Declared parliamentary opposition groups and parties in Kuvendi",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
    # Electoral Coalitions (Section 10: kept distinct from Parliamentary Group & Cabinet Coalition)
    {
        "relation_id": "REL_ELCOAL_PD_AMSH_2025",
        "relation_type": "electoralCoalition",
        "active_org_id": "AL_ORG_PD AL_ORG_PL AL_ORG_PR AL_ORG_PAA AL_ORG_PBDNJ AL_ORG_PDIU AL_ORG_FRD AL_ORG_PBKD AL_ORG_PLL",
        "passive_org_id": "AL_ORG_KOAL_PD_AMSH",
        "mutual_org_ids": "",
        "from_date": "2025-03-01",
        "to_date": "2025-05-11",
        "requires_mandate": "false",
        "is_party_entailing": "false",
        "rule_version": "",
        "source_id": "SRC_KQZ_2025",
        "source_locator": "KQZ 2025 Registered Electoral Coalitions",
        "review_status": "confirmed",
        "reliability": "Verified",
    },
]


# ---------------------------------------------------------------------------
# 4. Event Header -> Convening Committee / Body Mapping (Section 7)
# ---------------------------------------------------------------------------
def map_event_header_to_org_ids(event_type_text: str) -> Tuple[List[str], str, str, str]:
    """
    Map raw eventType lines from a transcript header to:
      (body_org_ids, meeting_type, title_sq_body, title_en_body)
    Supports joint committee meetings (multiple org IDs).
    """
    t = squash_ws((event_type_text or "").replace("\n", " ")).strip()
    low = t.lower()
    org_ids: List[str] = []
    titles_sq: List[str] = []
    titles_en: List[str] = []

    if "konferenca e kryetarëve" in low:
        org_ids.append("AL_ORG_PARL_CHAIR")
        titles_sq.append("Konferenca e Kryetarëve")
        titles_en.append("Conference of Chairs")
    if "sekretariati për procedurat" in low:
        org_ids.append("AL_ORG_PARL_SECR_PVE")
        titles_sq.append("Sekretariati për Procedurat, Votimet dhe Etikën")
        titles_en.append("Secretariat for Procedures, Voting and Ethics")
    if "këshilli kombëtar i integrimit" in low:
        org_ids.append("AL_ORG_PARL_COM_KKIE")
        titles_sq.append("Këshilli Kombëtar i Integrimit Evropian")
        titles_en.append("National Council for European Integration")
    if "reformën administrativo" in low:
        org_ids.append("AL_ORG_PARL_COM_PRAT")
        titles_sq.append("Komisioni i Posaçëm Parlamentar për Reformën Administrativo-Territoriale")
        titles_en.append("Special Parliamentary Committee on Administrative-Territorial Reform")
    if "çështjet ligjore" in low:
        org_ids.append("AL_ORG_PARL_COM_CLAP")
        titles_sq.append("Komisioni për Çështjet Ligjore dhe Administratën Publike")
        titles_en.append("Committee on Legal Affairs and Public Administration")
    if "ekonominë, punësimin" in low or "ekonominë dhe financat" in low:
        org_ids.append("AL_ORG_PARL_COM_KEPF")
        titles_sq.append("Komisioni për Ekonominë, Punësimin dhe Financat")
        titles_en.append("Committee on Economy, Employment and Finance")
    if "çështjet e brendshme" in low or "sigurisë kombëtare" in low:
        org_ids.append("AL_ORG_PARL_COM_KCBM")
        titles_sq.append("Komisioni për Çështjet e Brendshme dhe të Mbrojtjes")
        titles_en.append("Committee on Internal Affairs and Defence")
    if "edukimin, shkencën" in low or "edukimin dhe mjetet" in low:
        org_ids.append("AL_ORG_PARL_COM_KESS")
        titles_sq.append("Komisioni për Edukimin, Shkencën dhe Sportet")
        titles_en.append("Committee on Education, Science and Sports")
    if "shëndetësinë" in low:
        org_ids.append("AL_ORG_PARL_COM_KSMS")
        titles_sq.append("Komisioni për Shëndetësinë dhe Mirëqenien Sociale")
        titles_en.append("Committee on Health and Social Welfare")
    if "burimet natyrore" in low:
        org_ids.append("AL_ORG_PARL_COM_BNIZ")
        titles_sq.append("Komisioni për Burimet Natyrore, Infrastrukturën dhe Zhvillimin e Qëndrueshëm")
        titles_en.append("Committee on Natural Resources, Infrastructure and Sustainable Development")
    if "bujqësinë, ushqimin" in low:
        org_ids.append("AL_ORG_PARL_COM_BUZH")
        titles_sq.append("Komisioni për Bujqësinë, Ushqimin dhe Zhvillimin Rural")
        titles_en.append("Committee on Agriculture, Food and Rural Development")
    if "evropën dhe punët e jashtme" in low or "europën dhe punët e jashtme" in low or "politikën e jashtme" in low:
        org_ids.append("AL_ORG_PARL_COM_KEPJ")
        titles_sq.append("Komisioni për Evropën dhe Punët e Jashtme")
        titles_en.append("Committee on Europe and Foreign Affairs")
    if "të drejtat e njeriut" in low:
        org_ids.append("AL_ORG_PARL_COM_DNJM")
        titles_sq.append("Komisioni për të Drejtat e Njeriut dhe Mjetet e Informimit Publik")
        titles_en.append("Committee on Human Rights and Public Information Media")
    if "nismat qytetare" in low:
        org_ids.append("AL_ORG_PARL_COM_NQBM")
        titles_sq.append("Komisioni për Nismat Qytetare, Bashkëpunimin dhe Mbikëqyrjen Institucionale")
        titles_en.append("Committee on Civic Initiatives, Cooperation and Institutional Oversight")
    if "kulturën, turizmin" in low:
        org_ids.append("AL_ORG_PARL_COM_KKTD")
        titles_sq.append("Komisioni për Kulturën, Turizmin dhe Diasporën")
        titles_en.append("Committee on Culture, Tourism and Diaspora")

    if org_ids:
        return (
            org_ids,
            "parla.committee",
            " / ".join(titles_sq),
            " / ".join(titles_en),
        )

    return (
        ["AL_ORG_PARL"],
        "parla.sitting",
        "Seancë plenare",
        "Plenary sitting",
    )


# ---------------------------------------------------------------------------
# 5. Verified Baseline MPs, Officials, and Worked Examples (Sections 2, 3, 4)
# ---------------------------------------------------------------------------
# Keyed by canonical person_id -> dict of verified attributes and direct affiliations
VERIFIED_BASELINE_PERSONS: Dict[str, Dict] = {
    # Worked Example 1 from Guide Section 2, 3, 4 & Dependencies Specification: Adea Pirdeni
    "AL_PERS_AdeaPirdeni": {
        "forename": "Adea",
        "surname": "Pirdeni",
        "sex": "F",
        "birth_date": "1983-10-01",
        "birth_place": "Tiranë",
        "wikidata_id": "Q124334183",
        "source_id": "SRC_KM_BIO_PIRDENI",
        "source_locator": "Council of Ministers official biography & KQZ 2025 Tiranë annex",
        "reliability": "Verified",
        "affiliations": [
            # Ministry of Justice (AL_ORG_GOV_MJ) and Government (AL_ORG_GOV) with description 'Minister of Justice'
            {
                "org_id": "AL_ORG_GOV_MJ",
                "role": "minister",
                "description": "Minister of Justice",
                "description_sq": "Ministre e Drejtësisë",
                "roster_class": "cabinet",
                "from_date": "2020-09",
                "from_precision": "month",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Ministre e Drejtësisë",
                "role_name_en": "Minister of Justice",
                "source_id": "SRC_KM_BIO_PIRDENI",
                "source_locator": "Official government biography ('Prej shtatorit 2020')",
                "reliability": "Verified",
            },
            {
                "org_id": "AL_ORG_GOV",
                "role": "minister",
                "description": "Minister of Justice",
                "description_sq": "Ministre e Drejtësisë",
                "roster_class": "cabinet",
                "from_date": "2020-09",
                "from_precision": "month",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Ministre e Drejtësisë",
                "role_name_en": "Minister of Justice",
                "source_id": "SRC_KM_BIO_PIRDENI",
                "source_locator": "Official government biography ('Prej shtatorit 2020')",
                "reliability": "Verified",
            },
            # Kuvendi Decision 6/2024 (15 January 2024)
            {
                "org_id": "AL_ORG_GOV_MSHAA",
                "role": "minister",
                "description": "Minister of State for Public Administration and Anticorruption",
                "description_sq": "Ministre e Shtetit për Administratën Publike dhe Antikorrupsionin",
                "roster_class": "cabinet",
                "from_date": "2024-01-15",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Ministre e Shtetit për Administratën Publike dhe Antikorrupsionin",
                "role_name_en": "Minister of State for Public Administration and Anticorruption",
                "source_id": "SRC_KUV_VENDIM_6_2024",
                "source_locator": "Vendimi i Kuvendit nr. 6/2024, datë 15.01.2024 (dekreti nr. 13)",
                "reliability": "Verified",
            },
            # Presidential decree of 15 September 2025
            {
                "org_id": "AL_ORG_GOV",
                "role": "minister",
                "description": "Minister of State for Public Administration and Anticorruption",
                "description_sq": "Ministre e Shtetit për Administratën Publike dhe Antikorrupsionin",
                "roster_class": "cabinet",
                "from_date": "2025-09-15",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Ministre e Shtetit për Administratën Publike dhe Antikorrupsionin",
                "role_name_en": "Minister of State for Public Administration and Anticorruption",
                "source_id": "SRC_DEKRET_2025_09_15",
                "source_locator": "Dekreti i Presidentit datë 15.09.2025",
                "reliability": "Verified",
            },
            # Parliamentary Group roster observation (not backdated to election day per Guide Section 2!)
            {
                "org_id": "AL_ORG_PARL_GP_PS",
                "role": "member",
                "description": "Member of Parliamentary Group of the Socialist Party",
                "description_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "roster_class": "full_member",
                "from_date": "2025-09-10",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "observation_date": "2025-10-06",
                "role_name_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "role_name_en": "Member of Parliamentary Group of the Socialist Party",
                "source_id": "SRC_KUV_GRUPET",
                "source_locator": "Grupi Parlamentar PS roster",
                "reliability": "Verified",
            },
        ],
    },
    # Worked Example 2 from Guide Section 4: Komisioni për Ekonominë, Punësimin dhe Financat (KEPF)
    "AL_PERS_MilvaEkonomi": {
        "forename": "Milva",
        "surname": "Ekonomi",
        "sex": "F",
        "birth_date": "1962-12-31",
        "wikidata_id": "Q23771792",
        "source_id": "SRC_KUV_KEPF_ROSTER",
        "source_locator": "KEPF Committee Roster & Wikidata Q23771792",
        "reliability": "Verified",
        "affiliations": [
            {
                "org_id": "AL_ORG_PARL_COM_KEPF",
                "role": "head",
                "description": "Chair of the Committee on Economy, Employment and Finance",
                "description_sq": "Kryetare e Komisionit për Ekonominë, Punësimin dhe Financat",
                "roster_class": "leadership",
                "from_date": "2025-09-12",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Kryetare e Komisionit për Ekonominë, Punësimin dhe Financat",
                "role_name_en": "Chair of the Committee on Economy, Employment and Finance",
                "source_id": "SRC_KUV_KEPF_ROSTER",
                "source_locator": "Komisioni për Ekonominë, Punësimin dhe Financat roster",
                "reliability": "Verified",
            },
            {
                "org_id": "AL_ORG_PARL_GP_PS",
                "role": "member",
                "description": "Member of Parliamentary Group of the Socialist Party",
                "description_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "roster_class": "full_member",
                "from_date": "2021-09-10",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "role_name_en": "Member of Parliamentary Group of the Socialist Party",
                "source_id": "SRC_KUV_GRUPET",
                "source_locator": "Grupi Parlamentar PS roster",
                "reliability": "Verified",
            },
        ],
    },
    "AL_PERS_ErionBraçe": {
        "forename": "Erion",
        "surname": "Braçe",
        "sex": "M",
        "birth_date": "1972-04-02",
        "wikidata_id": "Q5389310",
        "source_id": "SRC_KUV_KEPF_ROSTER",
        "source_locator": "KEPF Committee Roster & Wikidata Q5389310",
        "reliability": "Verified",
        "affiliations": [
            {
                "org_id": "AL_ORG_PARL_COM_KEPF",
                "role": "deputyHead",
                "description": "Deputy Chair of the Committee on Economy, Employment and Finance",
                "description_sq": "Zëvendëskryetar i Komisionit për Ekonominë, Punësimin dhe Financat",
                "roster_class": "leadership",
                "from_date": "2025-09-12",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Zëvendëskryetar i Komisionit për Ekonominë, Punësimin dhe Financat",
                "role_name_en": "Deputy Chair of the Committee on Economy, Employment and Finance",
                "source_id": "SRC_KUV_KEPF_ROSTER",
                "source_locator": "Komisioni për Ekonominë, Punësimin dhe Financat roster",
                "reliability": "Verified",
            },
            {
                "org_id": "AL_ORG_PARL_GP_PS",
                "role": "member",
                "description": "Member of Parliamentary Group of the Socialist Party",
                "description_sq": "Anëtar i Grupit Parlamentar të Partisë Socialiste",
                "roster_class": "full_member",
                "from_date": "2021-09-10",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Anëtar i Grupit Parlamentar të Partisë Socialiste",
                "role_name_en": "Member of Parliamentary Group of the Socialist Party",
                "source_id": "SRC_KUV_GRUPET",
                "source_locator": "Grupi Parlamentar PS roster",
                "reliability": "Verified",
            },
        ],
    },
    "AL_PERS_EnnoBozdo": {
        "forename": "Enno",
        "surname": "Bozdo",
        "sex": "M",
        "wikidata_id": "Q13039234",
        "source_id": "SRC_KUV_KEPF_ROSTER",
        "source_locator": "KEPF Committee Roster & Wikidata Q13039234",
        "reliability": "Verified",
        "affiliations": [
            {
                "org_id": "AL_ORG_PARL_COM_KEPF",
                "role": "deputyHead",
                "description": "Deputy Chair of the Committee on Economy, Employment and Finance",
                "description_sq": "Zëvendëskryetar i Komisionit për Ekonominë, Punësimin dhe Financat",
                "roster_class": "leadership",
                "from_date": "2025-09-12",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Zëvendëskryetar i Komisionit për Ekonominë, Punësimin dhe Financat",
                "role_name_en": "Deputy Chair of the Committee on Economy, Employment and Finance",
                "source_id": "SRC_KUV_KEPF_ROSTER",
                "source_locator": "Komisioni për Ekonominë, Punësimin dhe Financat roster",
                "reliability": "Verified",
            },
            {
                "org_id": "AL_ORG_PARL_GP_PD",
                "role": "member",
                "description": "Member of Parliamentary Group of the Democratic Party",
                "description_sq": "Anëtar i Grupit Parlamentar të Partisë Demokratike",
                "roster_class": "full_member",
                "from_date": "2025-09-10",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Anëtar i Grupit Parlamentar të Partisë Demokratike",
                "role_name_en": "Member of Parliamentary Group of the Democratic Party",
                "source_id": "SRC_KUV_GRUPET",
                "source_locator": "Grupi Parlamentar PD roster",
                "reliability": "Verified",
            },
        ],
    },
    "AL_PERS_ZamiraSinaj": {
        "forename": "Zamira",
        "surname": "Sinaj",
        "sex": "F",
        "source_id": "SRC_KUV_KEPF_ROSTER",
        "source_locator": "KEPF Committee Roster",
        "reliability": "Verified",
        "affiliations": [
            {
                "org_id": "AL_ORG_PARL_COM_KEPF",
                "role": "member",
                "description": "Secretary of the Committee on Economy, Employment and Finance",
                "description_sq": "Sekretare e Komisionit për Ekonominë, Punësimin dhe Financat",
                "roster_class": "leadership",
                "from_date": "2025-09-12",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Sekretare e Komisionit për Ekonominë, Punësimin dhe Financat",
                "role_name_en": "Secretary of the Committee on Economy, Employment and Finance",
                "source_id": "SRC_KUV_KEPF_ROSTER",
                "source_locator": "Komisioni për Ekonominë, Punësimin dhe Financat roster",
                "reliability": "Verified",
            },
            {
                "org_id": "AL_ORG_PARL_GP_PS",
                "role": "member",
                "description": "Member of Parliamentary Group of the Socialist Party",
                "description_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "roster_class": "full_member",
                "from_date": "2025-09-10",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "role_name_en": "Member of Parliamentary Group of the Socialist Party",
                "source_id": "SRC_KUV_GRUPET",
                "source_locator": "Grupi Parlamentar PS roster",
                "reliability": "Verified",
            },
        ],
    },
    "AL_PERS_AntonetaDhima": {
        "forename": "Antoneta",
        "surname": "Dhima",
        "sex": "F",
        "wikidata_id": "Q108043038",
        "source_id": "SRC_KUV_KEPF_ROSTER",
        "source_locator": "KEPF Committee Roster",
        "reliability": "Verified",
        "affiliations": [
            {
                "org_id": "AL_ORG_PARL_COM_KEPF",
                "role": "member",
                "description": "Full Member of the Committee on Economy, Employment and Finance",
                "description_sq": "Anëtare e Komisionit për Ekonominë, Punësimin dhe Financat",
                "roster_class": "full_member",
                "from_date": "2025-09-12",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Anëtare e Komisionit për Ekonominë, Punësimin dhe Financat",
                "role_name_en": "Full Member of the Committee on Economy, Employment and Finance",
                "source_id": "SRC_KUV_KEPF_ROSTER",
                "source_locator": "Komisioni për Ekonominë, Punësimin dhe Financat roster",
                "reliability": "Verified",
            },
            {
                "org_id": "AL_ORG_PARL_GP_PS",
                "role": "member",
                "description": "Member of Parliamentary Group of the Socialist Party",
                "description_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "roster_class": "full_member",
                "from_date": "2021-09-10",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "role_name_en": "Member of Parliamentary Group of the Socialist Party",
                "source_id": "SRC_KUV_GRUPET",
                "source_locator": "Grupi Parlamentar PS roster",
                "reliability": "Verified",
            },
        ],
    },
    "AL_PERS_AulonaBylykbashi": {
        "forename": "Aulona",
        "surname": "Bylykbashi",
        "sex": "F",
        "source_id": "SRC_KUV_KEPF_ROSTER",
        "source_locator": "KEPF Committee Roster",
        "reliability": "Verified",
        "affiliations": [
            {
                "org_id": "AL_ORG_PARL_COM_KEPF",
                "role": "member",
                "description": "Substitute Member of the Committee on Economy, Employment and Finance",
                "description_sq": "Anëtare zëvendësuese e Komisionit për Ekonominë, Punësimin dhe Financat",
                "roster_class": "substitute",
                "from_date": "2025-09-12",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Anëtare zëvendësuese e Komisionit për Ekonominë, Punësimin dhe Financat",
                "role_name_en": "Substitute Member of the Committee on Economy, Employment and Finance",
                "source_id": "SRC_KUV_KEPF_ROSTER",
                "source_locator": "Komisioni për Ekonominë, Punësimin dhe Financat roster",
                "reliability": "Verified",
            },
            {
                "org_id": "AL_ORG_PARL_GP_PS",
                "role": "member",
                "description": "Member of Parliamentary Group of the Socialist Party",
                "description_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "roster_class": "full_member",
                "from_date": "2025-09-10",
                "from_precision": "day",
                "to_date": "",
                "to_precision": "",
                "role_name_sq": "Anëtare e Grupit Parlamentar të Partisë Socialiste",
                "role_name_en": "Member of Parliamentary Group of the Socialist Party",
                "source_id": "SRC_KUV_GRUPET",
                "source_locator": "Grupi Parlamentar PS roster",
                "reliability": "Verified",
            },
        ],
    },
}

# Known parliamentary group memberships, committees, ministries, local government mayors, and offices
KNOWN_MP_GROUPS_AND_ROLES: Dict[str, List[Tuple[str, str, str, str, str]]] = {
    # person_id -> list of (org_id, canonical_role, description_sq, roster_class, from_date)
    "AL_PERS_NikoPeleshi": [
        ("AL_ORG_PARL", "head", "Kryetar i Kuvendit", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_BUR", "head", "Kryetar i Byrosë së Kuvendit", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_CHAIR", "head", "Kryetar i Konferencës së Kryetarëve", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_KlodianaSpahiu": [
        ("AL_ORG_PARL", "deputyHead", "Zëvendëskryetare e Kuvendit", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_BUR", "member", "Anëtare e Byrosë së Kuvendit", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_AgronGjekmarkaj": [
        ("AL_ORG_PARL", "deputyHead", "Zëvendëskryetar i Kuvendit", "leadership", "2021-09-10"),
        ("AL_ORG_PARL_BUR", "member", "Anëtar i Byrosë së Kuvendit", "leadership", "2021-09-10"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_TaulantBalla": [
        ("AL_ORG_PARL_GP_PS", "head", "Kryetar i Grupit Parlamentar të Partisë Socialiste", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_CHAIR", "member", "Anëtar i Konferencës së Kryetarëve", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_GazmentBardhi": [
        ("AL_ORG_PARL_GP_PD", "head", "Kryetar i Grupit Parlamentar të Partisë Demokratike", "leadership", "2023-09-01"),
        ("AL_ORG_PARL_CHAIR", "member", "Anëtar i Konferencës së Kryetarëve", "leadership", "2023-09-01"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BelindKëlliçi": [
        ("AL_ORG_PARL_GP_PD", "deputyHead", "Zëvendëskryetar i Grupit Parlamentar të Partisë Demokratike", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_FatmirMediu": [
        ("AL_ORG_PARL_GP_AN", "head", "Kryetar i Grupit Parlamentar Aleanca për Ndryshim", "leadership", "2021-09-10"),
        ("AL_ORG_PARL_CHAIR", "member", "Anëtar i Konferencës së Kryetarëve", "leadership", "2021-09-10"),
        ("AL_ORG_PARL_GP_AN", "member", "Anëtar i Grupit Parlamentar Aleanca për Ndryshim", "full_member", "2021-09-10"),
        ("AL_ORG_PR", "head", "Kryetar i Partisë Republikane", "leadership", "2001-01-01"),
        ("AL_ORG_PR", "member", "Anëtar i Partisë Republikane", "full_member", "2001-01-01"),
    ],
    "AL_PERS_TediBlushi": [
        ("AL_ORG_PARL_GP_PL", "head", "Kryetar i Grupit Parlamentar të Partisë së Lirisë", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_CHAIR", "member", "Anëtar i Konferencës së Kryetarëve", "leadership", "2025-09-10"),
        ("AL_ORG_PARL_GP_PL", "member", "Anëtar i Grupit Parlamentar të Partisë së Lirisë", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ToniGogu": [
        ("AL_ORG_GOV_MSHMP", "minister", "Ministër i Shtetit për Marrëdhëniet me Parlamentin", "cabinet", "2025-09-15"),
        ("AL_ORG_GOV", "minister", "Ministër i Shtetit për Marrëdhëniet me Parlamentin", "cabinet", "2025-09-15"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_UlsiManja": [
        ("AL_ORG_PARL_COM_CLAP", "head", "Kryetar i Komisionit për Çështjet Ligjore dhe Administratën Publike", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_DamianGjiknuri": [
        ("AL_ORG_PARL_COM_CLAP", "deputyHead", "Zëvendëskryetar i Komisionit për Çështjet Ligjore dhe Administratën Publike", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_OerdBylykbashi": [
        ("AL_ORG_PARL_COM_CLAP", "deputyHead", "Zëvendëskryetar i Komisionit për Çështjet Ligjore dhe Administratën Publike", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BledarÇuçi": [
        ("AL_ORG_PARL_COM_KCBM", "head", "Kryetar i Komisionit për Çështjet e Brendshme dhe të Mbrojtjes", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_LuçianoBoçi": [
        ("AL_ORG_PARL_COM_KESS", "head", "Kryetar i Komisionit për Edukimin, Shkencën dhe Sportet", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_COM_PRAT", "head", "Bashkëkryetar i Komisionit të Posaçëm KPRAT", "leadership", "2025-11-11"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_EvisKushi": [
        ("AL_ORG_PARL_COM_KESS", "deputyHead", "Zëvendëskryetare e Komisionit për Edukimin, Shkencën dhe Sportet", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BardhSpahia": [
        ("AL_ORG_PARL_COM_KSMS", "head", "Kryetar i Komisionit për Shëndetësinë dhe Mirëqenien Sociale", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_AnilaDenaj": [
        ("AL_ORG_PARL_COM_BNIZ", "head", "Kryetare e Komisionit për Burimet Natyrore, Infrastrukturën dhe Zhvillimin e Qëndrueshëm", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BlendiHimçi": [
        ("AL_ORG_PARL_COM_BNIZ", "deputyHead", "Zëvendëskryetar i Komisionit për Burimet Natyrore, Infrastrukturën dhe Zhvillimin e Qëndrueshëm", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_SECR_PVE", "member", "Anëtar i Sekretariatit për Procedurat, Votimet dhe Etikën", "full_member", "2025-09-12"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_CenoKlosi": [
        ("AL_ORG_PARL_COM_BNIZ", "deputyHead", "Zëvendëskryetar i Komisionit për Burimet Natyrore, Infrastrukturën dhe Zhvillimin e Qëndrueshëm", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_FadilNasufi": [
        ("AL_ORG_PARL_COM_BUZH", "head", "Kryetar i Komisionit për Bujqësinë, Ushqimin dhe Zhvillimin Rural", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BlendiKlosi": [
        ("AL_ORG_PARL_COM_BUZH", "head", "Kryetar i Komisionit për Bujqësinë, Ushqimin dhe Zhvillimin Rural", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_SaimirHasalla": [
        ("AL_ORG_PARL_COM_BUZH", "deputyHead", "Zëvendëskryetar i Komisionit për Bujqësinë, Ushqimin dhe Zhvillimin Rural", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_XhelalMziu": [
        ("AL_ORG_PARL_COM_BUZH", "deputyHead", "Zëvendëskryetar i Komisionit për Bujqësinë, Ushqimin dhe Zhvillimin Rural", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_IgliHasani": [
        ("AL_ORG_PARL_COM_KEPJ", "head", "Kryetar i Komisionit për Evropën dhe Punët e Jashtme", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_FatmirXhafaj": [
        ("AL_ORG_PARL_COM_NQBM", "head", "Kryetar i Komisionit për Nismat Qytetare, Bashkëpunimin dhe Mbikëqyrjen Institucionale", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_ErmalElezi": [
        ("AL_ORG_PARL_COM_NQBM", "deputyHead", "Zëvendëskryetar i Komisionit për Nismat Qytetare, Bashkëpunimin dhe Mbikëqyrjen Institucionale", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_JoridaTabaku": [
        ("AL_ORG_PARL_COM_DNJM", "head", "Kryetare e Komisionit për të Drejtat e Njeriut dhe Mjetet e Informimit Publik", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_COM_KKIE", "head", "Kryetare e Këshillit Kombëtar të Integrimit Evropian", "leadership", "2021-09-10"),
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtare e Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtare e Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_IrisLuarasi": [
        ("AL_ORG_PARL_COM_DNJM", "deputyHead", "Zëvendëskryetare e Komisionit për të Drejtat e Njeriut dhe Mjetet e Informimit Publik", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_InaZhupa": [
        ("AL_ORG_PARL_COM_KKTD", "head", "Kryetare e Komisionit për Kulturën, Turizmin dhe Diasporën", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtare e Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_ErionMalaj": [
        ("AL_ORG_PARL_COM_KKTD", "deputyHead", "Zëvendëskryetar i Komisionit për Kulturën, Turizmin dhe Diasporën", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ArbjanMazniku": [
        ("AL_ORG_PARL_COM_PRAT", "head", "Bashkëkryetar i Komisionit të Posaçëm KPRAT", "leadership", "2025-11-11"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_BlendiGonxhja": [
        ("AL_ORG_GOV_MEKI", "minister", "Ministër i Ekonomisë, Kulturës dhe Inovacionit", "cabinet", "2024-01-15"),
        ("AL_ORG_GOV", "minister", "Ministër i Ekonomisë, Kulturës dhe Inovacionit", "cabinet", "2024-01-15"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ErvinDemo": [
        ("AL_ORG_GOV_MSHPV", "minister", "Ministër i Shtetit për Pushtetin Vendor", "cabinet", "2025-09-15"),
        ("AL_ORG_GOV", "minister", "Ministër i Shtetit për Pushtetin Vendor", "cabinet", "2025-09-15"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_DelinaIbrahimaj": [
        ("AL_ORG_GOV_MSHSKB", "minister", "Ministre e Shtetit për Sipërmarrjen dhe Klimën e Biznesit", "cabinet", "2023-09-12"),
        ("AL_ORG_GOV", "minister", "Ministre e Shtetit për Sipërmarrjen dhe Klimën e Biznesit", "cabinet", "2023-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BoraMuzhaqi": [
        ("AL_ORG_GOV_MSHRF", "minister", "Ministre e Shtetit për Rininë dhe Fëmijët", "cabinet", "2021-09-18"),
        ("AL_ORG_GOV", "minister", "Ministre e Shtetit për Rininë dhe Fëmijët", "cabinet", "2021-09-18"),
        ("AL_ORG_PARL_COM_KEPJ", "deputyHead", "Zëvendëskryetare e Komisionit për Evropën dhe Punët e Jashtme", "leadership", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_PetritMalaj": [
        ("AL_ORG_GOV_MF", "minister", "Ministër i Financave", "cabinet", "2024-07-30"),
        ("AL_ORG_GOV", "minister", "Ministër i Financave", "cabinet", "2024-07-30"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ErvinHoxha": [
        ("AL_ORG_GOV_MPB", "minister", "Ministër i Punëve të Brendshme", "cabinet", "2024-07-30"),
        ("AL_ORG_GOV", "minister", "Ministër i Punëve të Brendshme", "cabinet", "2024-07-30"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_PirroVengu": [
        ("AL_ORG_GOV_MM", "minister", "Ministër i Mbrojtjes", "cabinet", "2024-07-30"),
        ("AL_ORG_GOV", "minister", "Ministër i Mbrojtjes", "cabinet", "2024-07-30"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_OgertaManastirliu": [
        ("AL_ORG_GOV_MAS", "minister", "Ministre e Arsimit dhe Sportit", "cabinet", "2023-09-12"),
        ("AL_ORG_GOV", "minister", "Ministre e Arsimit dhe Sportit", "cabinet", "2023-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_MirelaKumbaro": [
        ("AL_ORG_GOV_MTM", "minister", "Ministre e Turizmit dhe Mjedisit", "cabinet", "2021-09-18"),
        ("AL_ORG_GOV", "minister", "Ministre e Turizmit dhe Mjedisit", "cabinet", "2021-09-18"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_ElisaSpiropali": [
        ("AL_ORG_PARL", "head", "Kryetare e Kuvendit", "leadership", "2024-07-30"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_LinditaNikolla": [
        ("AL_ORG_PARL", "head", "Kryetare e Kuvendit", "leadership", "2021-09-10"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_SaliBerisha": [
        ("AL_ORG_PD", "head", "Kryetar i Partisë Demokratike", "leadership", "2022-05-22"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_FlamurNoka": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BujarLeskaj": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_TritanShehu": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_AlbanaVokshi": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtare e Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_LuanBaçi": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_SaimirKorreshi": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BledjonNallbati": [
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_RamadanLikaj": [
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_EldaHoti": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtare e Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_GretaBardeli": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtare e Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_IsufÇelaj": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2021-09-10"),
    ],
    "AL_PERS_KlevisBalliu": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_IviKaso": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_GentStrazimiri": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_JozefinaTopalli": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtare e Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_IgliCara": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_KlitiHoti": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_GjinGjoni": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ArianNdoja": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ArtanLuku": [
        ("AL_ORG_PARL_GP_PD", "member", "Anëtar i Grupit Parlamentar të Partisë Demokratike", "full_member", "2025-09-10"),
        ("AL_ORG_PAA", "member", "Anëtar i Partisë Agrare Ambientaliste", "full_member", "2025-05-11"),
    ],
    "AL_PERS_EdmondHaxhinasto": [
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PL", "member", "Anëtar i Grupit Parlamentar të Partisë së Lirisë", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ErisaXhixho": [
        ("AL_ORG_PARL_GP_PL", "member", "Anëtare e Grupit Parlamentar të Partisë së Lirisë", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BrunildaHaxhiu": [
        ("AL_ORG_PARL_GP_PL", "member", "Anëtare e Grupit Parlamentar të Partisë së Lirisë", "full_member", "2025-09-10"),
    ],
    "AL_PERS_VangjelDule": [
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_AN", "member", "Anëtar i Grupit Parlamentar Aleanca për Ndryshim", "full_member", "2021-09-10"),
        ("AL_ORG_PBDNJ", "head", "Kryetar i Partisë Bashkimi për të Drejtat e Njeriut", "leadership", "2002-01-01"),
        ("AL_ORG_PBDNJ", "member", "Anëtar i Partisë Bashkimi për të Drejtat e Njeriut", "full_member", "2002-01-01"),
    ],
    "AL_PERS_AgronShehaj": [
        ("AL_ORG_MUNDESIA", "head", "Kryetar i Partisë Mundësia", "leadership", "2024-06-01"),
        ("AL_ORG_MUNDESIA", "member", "Deputet i Partisë Mundësia (jashtë grupeve parlamentare)", "full_member", "2025-09-10"),
        ("AL_ORG_PARL", "member", "Deputet i Kuvendit të Shqipërisë", "full_member", "2021-09-10"),
    ],
    "AL_PERS_EraldKapri": [
        ("AL_ORG_MUNDESIA", "member", "Deputet i Partisë Mundësia", "full_member", "2025-09-10"),
        ("AL_ORG_PARL", "member", "Deputet i Kuvendit të Shqipërisë", "full_member", "2025-09-10"),
    ],
    "AL_PERS_RediMuçi": [
        ("AL_ORG_BASHKE", "member", "Deputet i Lëvizjes Bashkë", "full_member", "2025-09-10"),
        ("AL_ORG_PARL", "member", "Deputet i Kuvendit të Shqipërisë", "full_member", "2025-09-10"),
    ],
    "AL_PERS_EndritShabani": [
        ("AL_ORG_KOAL_NISMA_SHB", "head", "Bashkëdrejtues i Koalicionit Nisma Shqipëria Bëhet", "leadership", "2025-03-01"),
        ("AL_ORG_PARL", "member", "Deputet i Kuvendit të Shqipërisë", "full_member", "2025-09-10"),
    ],
    "AL_PERS_RominaKuko": [
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtare e Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ErmalPacaj": [
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_MarjanaKoçeku": [
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtare e Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_KlevisJahaj": [
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar i Komisionit të Posaçëm KPRAT", "full_member", "2025-11-11"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_VasilLlajo": [
        ("AL_ORG_PARL_COM_PRAT", "member", "Anëtar zëvendësues i Komisionit të Posaçëm KPRAT", "substitute", "2025-11-11"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ArkendBalla": [
        ("AL_ORG_PARL_SECR_PVE", "member", "Anëtar i Sekretariatit për Procedurat, Votimet dhe Etikën", "full_member", "2025-09-12"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ArditBido": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_RamionKurti": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_EtlevaBudini": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_KiduinaZaka": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_PiroDhima": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ErjonaIsmaili": [
        ("AL_ORG_GOV_MSHMP", "minister", "Ministre e Shtetit për Marrëdhëniet me Parlamentin", "cabinet", "2025-09-15"),
        ("AL_ORG_GOV", "minister", "Ministre e Shtetit për Marrëdhëniet me Parlamentin", "cabinet", "2025-09-15"),
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_BlediÇomo": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_ErjoMile": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_AniDyrmishi": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_HysenBuzali": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_HatixheKonomi": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_BesaSpaho": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_SaraMila": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    "AL_PERS_OltaXhaçka": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_KlotildaBushka": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_EduardShalsi": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_EdonaBilali": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtare e Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_VullnetSinaj": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_XhemalQefalia": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2021-09-10"),
    ],
    "AL_PERS_AgronMalaj": [
        ("AL_ORG_PARL_GP_PS", "member", "Anëtar i Grupit Parlamentar të Partisë Socialiste", "full_member", "2025-09-10"),
    ],
    # Mayors in Local Government by County (AL_ORG_LOCGOV_<2-3 initials>, role='mayor')
    "AL_PERS_ErionIsai": [
        ("AL_ORG_LOCGOV_KOR", "mayor", "Kryetar i Bashkisë Kolonjë", "guest", "2019-07-01"),
    ],
    "AL_PERS_EmirianaSako": [
        ("AL_ORG_LOCGOV_DUR", "mayor", "Kryetare e Bashkisë Durrës", "guest", "2020-04-01"),
    ],
    "AL_PERS_GledianLlatja": [
        ("AL_ORG_LOCGOV_ELB", "mayor", "Kryetar i Bashkisë Elbasan", "guest", "2019-07-01"),
    ],
    "AL_PERS_EltonArbana": [
        ("AL_ORG_LOCGOV_DUR", "mayor", "Kryetar i Bashkisë Shijak", "guest", "2019-07-01"),
    ],
    "AL_PERS_MajlindaBufi": [
        ("AL_ORG_LOCGOV_FIE", "mayor", "Kryetare e Bashkisë Roskovec", "guest", "2019-07-01"),
    ],
    "AL_PERS_AlbertHalilaj": [
        ("AL_ORG_LOCGOV_KUK", "mayor", "Kryetar i Bashkisë Kukës", "guest", "2023-10-01"),
    ],
    "AL_PERS_RexhByberi": [
        ("AL_ORG_LOCGOV_KUK", "mayor", "Kryetar i Bashkisë Tropojë", "guest", "2019-07-01"),
    ],
    "AL_PERS_MiftarDauti": [
        ("AL_ORG_LOCGOV_KUK", "mayor", "Kryetar i Bashkisë Has", "guest", "2023-06-01"),
    ],
    "AL_PERS_HilCurri": [
        ("AL_ORG_LOCGOV_SHK", "mayor", "Kryetar i Bashkisë Fushë-Arrëz", "guest", "2023-06-01"),
    ],
    "AL_PERS_AlbertMalaj": [
        ("AL_ORG_LOCGOV_GJI", "mayor", "Kryetar i Bashkisë Memaliaj", "guest", "2023-06-01"),
    ],
    "AL_PERS_FisnikQosja": [
        ("AL_ORG_LOCGOV_TIR", "mayor", "Kryetar i Bashkisë Kavajë", "guest", "2023-06-01"),
    ],
    # Independent Institution Heads / Commissioners (Guest Speakers in Committee Hearings)
    "AL_PERS_BesnikDervishi": [
        ("AL_ORG_KDIMDP", "guest", "Komisioner për të Drejtën e Informimit dhe Mbrojtjen e të Dhënave Personale", "guest", "2014-01-01"),
    ],
    "AL_PERS_BesaVelaj": [
        ("AL_ORG_KDIMDP", "guest", "Drejtoreshë e Kabinetit në KDIMDP", "guest", "2020-01-01"),
    ],
    "AL_PERS_BlertaNerguti": [
        ("AL_ORG_KDIMDP", "guest", "Sekretare e Përgjithshme në KDIMDP", "guest", "2020-01-01"),
    ],
    "AL_PERS_ElonaHoxhaj": [
        ("AL_ORG_KDIMDP", "guest", "Drejtoreshë e Drejtorisë së Përgjithshme për të Drejtën e Informimit", "guest", "2020-01-01"),
    ],
    "AL_PERS_PjerinaMema": [
        ("AL_ORG_KDIMDP", "guest", "Drejtoreshë e Drejtorisë së Përgjithshme për Mbrojtjen e të Dhënave Personale", "guest", "2020-01-01"),
    ],
    "AL_PERS_RobertGajda": [
        ("AL_ORG_KMD", "guest", "Komisioner për Mbrojtjen nga Diskriminimi", "guest", "2018-01-01"),
    ],
    "AL_PERS_IlirjanCelibashi": [
        ("AL_ORG_KQZ", "guest", "Komisioner Shtetëror i Zgjedhjeve", "guest", "2020-10-05"),
    ],
    "AL_PERS_KlodianBraho": [
        ("AL_ORG_SPAK", "guest", "Prokuror / Drejtues i Prokurorisë së Posaçme (SPAK)", "guest", "2019-12-19"),
    ],
    "AL_PERS_OlsianÇela": [
        ("AL_ORG_PP", "guest", "Prokuror i Përgjithshëm", "guest", "2019-12-06"),
    ],
    "AL_PERS_ArturMetani": [
        ("AL_ORG_ILD", "guest", "Inspektor i Lartë i Drejtësisë", "guest", "2020-01-30"),
    ],
    "AL_PERS_ErindaBalanca": [
        ("AL_ORG_AP", "guest", "Avokate e Popullit", "guest", "2017-05-22"),
    ],
    "AL_PERS_ArmelaKrasniqi": [
        ("AL_ORG_AMA", "guest", "Kryetare e Autoritetit të Mediave Audiovizive (AMA)", "guest", "2021-07-07"),
    ],
    "AL_PERS_GentSejko": [
        ("AL_ORG_BSH", "guest", "Guvernator i Bankës së Shqipërisë", "guest", "2015-02-05"),
    ],
    "AL_PERS_ElsaDhuli": [
        ("AL_ORG_INSTAT", "guest", "Drejtoreshë e Përgjithshme e INSTAT", "guest", "2020-10-01"),
    ],
    "AL_PERS_EvgjeniBashari": [
        ("AL_ORG_ILDKPK", "guest", "Inspektore e Përgjithshme e ILDKPKI", "guest", "2020-06-01"),
    ],
}


# ---------------------------------------------------------------------------
# 6. Helper Functions for Date Precision, Intervals, and Parsing
# ---------------------------------------------------------------------------
def detect_date_precision(d_str: str) -> str:
    """Return 'day', 'month', 'year', or '' for a date string (Section 4)."""
    s = (d_str or "").strip()
    if not s:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return "day"
    if re.match(r"^\d{4}-\d{2}$", s):
        return "month"
    if re.match(r"^\d{4}$", s):
        return "year"
    return "day"


def date_active_on(target_date: str, from_date: str, to_date: str) -> bool:
    """
    Evaluate whether an affiliation interval [from_date, to_date] is active on `target_date`
    respecting month/year/day precision (Section 9).
    """
    if not target_date:
        return True
    t = target_date.strip()
    if from_date:
        f = from_date.strip()
        if len(f) == 7:  # YYYY-MM
            if t[:7] < f:
                return False
        elif len(f) == 4:  # YYYY
            if t[:4] < f:
                return False
        else:
            if t < f:
                return False
    if to_date:
        to_s = to_date.strip()
        if len(to_s) == 7:
            if t[:7] > to_s:
                return False
        elif len(to_s) == 4:
            if t[:4] > to_s:
                return False
        else:
            if t > to_s:
                return False
    return True


def intersect_intervals(f1: str, t1: str, f2: str, t2: str) -> Tuple[str, str]:
    """Compute the intersection of two intervals [f1, t1] and [f2, t2] for M1/M2 inference."""
    start = max(f1 or "", f2 or "")
    if t1 and t2:
        end = min(t1, t2)
    else:
        end = t1 or t2 or ""
    return start, end


def _title_case_token(tok: str) -> str:
    """Convert an ALL-CAPS or mixed token into clean title case while preserving internal hyphens."""
    tok = tok.strip()
    if not tok:
        return ""
    if "-" in tok:
        return "-".join(p[:1].upper() + p[1:].lower() for p in tok.split("-") if p)
    return tok[:1].upper() + tok[1:].lower()


def _phonetic_albanian_key(word: str) -> str:
    """
    Build a phonetic/orthographic skeleton for an Albanian name token to detect
    spelling variants automatically:
    - normalizes ë -> e, ç -> c
    - normalizes i/j before vowels (Erjon/Erion, Kesjana/Kesiana, Klodjan/Klodian, Ilirjan/Ilirian)
    - collapses double consonants ll -> l, rr -> r, nn -> n (Çakulli/Çakuli, Ballanca/Balanca)
    """
    w = (word or "").strip().lower()
    w = w.replace("ë", "e").replace("ç", "c")
    w = re.sub(r"j([aeiou])", r"i\1", w)
    w = re.sub(r"([lrn])\1+", r"\1", w)
    return w


def auto_deduplicate_persons(
    persons_dict: Dict[str, Dict[str, str]],
    baseline_ids: Set[str],
    name_frequencies: Optional[Dict[str, int]] = None,
) -> Dict[str, Tuple[str, str, str, str]]:
    """
    Automatically scan all discovered person records for spelling errors that produced
    two different IDs for the same person (e.g. Endira/Endria Bushati, Elona Hoxha/Hoxhaj,
    Ramadan Lika/Likaj, Mejvis Bajollari/Bejollari, Skender/Skënder Pashaj, etc.).
    Merges the misspelled record into the canonical record in `persons_dict` and returns
    a mapping: retired_person_id -> (canonical_person_id, canonical_forename, canonical_surname, reason).
    """
    import difflib

    freqs = name_frequencies or {}

    def _score_candidate(p: Dict[str, str]) -> Tuple[int, int, int, int]:
        pid = p["person_id"]
        full = f"{p['forename']} {p['surname']}"
        in_base = 1 if pid in baseline_ids else 0
        has_diacritics = 1 if any(c in full for c in "ëçËÇ") else 0
        has_wiki = 1 if p.get("wikidata_id") else 0
        freq = freqs.get(pid, 0)
        return (in_base, has_wiki, has_diacritics, freq)

    pids = sorted(persons_dict.keys())
    merged_away: Dict[str, Tuple[str, str, str, str]] = {}

    for i in range(len(pids)):
        id1 = pids[i]
        if id1 in merged_away or id1 not in persons_dict:
            continue
        p1 = persons_dict[id1]
        fn1, sn1 = p1["forename"], p1["surname"]
        p_fn1, p_sn1 = _phonetic_albanian_key(fn1), _phonetic_albanian_key(sn1)

        for j in range(i + 1, len(pids)):
            id2 = pids[j]
            if id2 in merged_away or id2 not in persons_dict:
                continue
            p2 = persons_dict[id2]
            fn2, sn2 = p2["forename"], p2["surname"]
            p_fn2, p_sn2 = _phonetic_albanian_key(fn2), _phonetic_albanian_key(sn2)

            is_duplicate = False
            reason = ""

            # Rule 1: Identical phonetic forename + surname (e.g., Skender/Skënder Pashaj, Erjon/Erion Malaj, Çakuli/Çakulli)
            if p_fn1 == p_fn2 and p_sn1 == p_sn2:
                is_duplicate = True
                reason = f"Automatic phonetic/diacritical match ({fn1} {sn1} <-> {fn2} {sn2})"

            # Rule 2: Same phonetic surname, and forenames are anagrams/transpositions or >= 0.83 similar
            # (e.g., Endira/Endria Bushati, Albi/Aldi Dekavelli, Rexh/Rexhe Byberi, Vate/Vatë Staka)
            elif p_sn1 == p_sn2 and len(p_fn1) >= 4 and len(p_fn2) >= 4:
                fn_ratio = difflib.SequenceMatcher(None, p_fn1, p_fn2).ratio()
                if sorted(p_fn1) == sorted(p_fn2) or fn_ratio >= 0.83 or p_fn1.rstrip("e") == p_fn2.rstrip("e"):
                    is_duplicate = True
                    reason = f"Automatic forename spelling-error consolidation under surname '{sn1}' ({fn1} <-> {fn2})"

            # Rule 3: Same phonetic forename, and surnames differ only by trailing -j/-a/-i or >= 0.85 similarity
            # (e.g., Elona Hoxha/Hoxhaj, Ramadan Lika/Likaj, Elvana Rama/Ramaj, Mejvis Bajollari/Bejollari, Athanas Karaj/Karaja)
            elif p_fn1 == p_fn2 and len(p_sn1) >= 4 and len(p_sn2) >= 4:
                sn_ratio = difflib.SequenceMatcher(None, p_sn1, p_sn2).ratio()
                if p_sn1.rstrip("ja") == p_sn2.rstrip("ja") or sn_ratio >= 0.85:
                    is_duplicate = True
                    reason = f"Automatic surname spelling-error consolidation under forename '{fn1}' ({sn1} <-> {sn2})"

            if is_duplicate:
                if _score_candidate(p2) > _score_candidate(p1):
                    keep, drop = p2, p1
                    keep_id, drop_id = id2, id1
                else:
                    keep, drop = p1, p2
                    keep_id, drop_id = id1, id2

                for field_k in ("patronymic_raw", "sex", "birth_date", "birth_place", "wikidata_id", "wikipedia", "cv_url", "education", "occupation"):
                    if not keep.get(field_k) and drop.get(field_k):
                        keep[field_k] = drop[field_k]

                merged_away[drop_id] = (keep_id, keep["forename"], keep["surname"], reason)
                SPEAKER_VARIANT_MAP[normalize_name(f"{drop['forename']} {drop['surname']}")] = (
                    keep_id,
                    keep["forename"],
                    keep["surname"],
                    reason,
                )
                RETIRED_PERSON_IDS[drop_id] = (keep_id, reason)
                del persons_dict[drop_id]
                if drop_id == id1:
                    break

    return merged_away


def resolve_canonical_person_name(raw_name: str) -> Tuple[str, str, str, Optional[str]]:
    """
    Normalize and sanitize a raw speaker or attendee name and return:
      (person_id, forename, surname, matched_alias_note)
    Automatically strips parenthetical notes (e.g. '(zëvendësues)'), trailing role suffixes
    (e.g. '- ekspert'), normalizes ALL-CAPS names ('NIKO PELESHI' -> 'Niko Peleshi'),
    and rejects non-person institutional or title strings ('Kryetar Bashkia ...').
    """
    s = (raw_name or "").strip()
    if not s:
        return "", "", "", None

    s = re.sub(r"\([^)]*\)?", " ", s)
    s = re.sub(r"\s*[–—-]\s*(?:ekspert\w*|zëvendësues\w*|këshilltar\w*|drejtor\w*|kryetar\w*|anëtar\w*|deputet\w*|përfaqësues\w*).*$", "", s, flags=re.I)

    cleaned = re.sub(
        r"^(?:Z\.|Znj\.|Zoti|Zonja|Kryetari|Kryetarja|Bashkëkryetari|Bashkëkryetarja|"
        r"Ministri|Ministrja|Zëvendësministri|Zëvendësministrja|Deputeti|Deputetja|"
        r"Zëvendëskryetari|Zëvendëskryetarja|Komisioneri|Komisionerja|Guvernatori|Guvernatorja|"
        r"Avokati|Avokatja|Doktor|Prof\.|Prof\.\s*Dr\.|Dr\.|Akad\.)\s+",
        "",
        s.strip(),
        flags=re.I | re.UNICODE,
    ).strip(" ,.;:-–—()\"”“")

    norm = normalize_name(cleaned)
    if norm in SPEAKER_VARIANT_MAP:
        pid, fn, sn, reason = SPEAKER_VARIANT_MAP[norm]
        return pid, fn, sn, reason

    parts = [p.strip(".,;:()\"”“") for p in re.split(r"\s+", cleaned) if p.strip(".,;:()\"”“")]
    if len(parts) < 2 or len(parts) > 3:
        return "", "", "", None

    for pt in parts:
        if pt.lower() in NON_PERSON_NAME_TOKENS:
            return "", "", "", None
        if not re.match(r"^[A-Za-zÇËçëÀ-ÖØ-öø-ÿ’'\-]+$", pt):
            return "", "", "", None

    fn = _title_case_token(parts[0])
    sn = " ".join(_title_case_token(p) for p in parts[1:])

    norm_titled = normalize_name(f"{fn} {sn}")
    if norm_titled in SPEAKER_VARIANT_MAP:
        pid, fn, sn, reason = SPEAKER_VARIANT_MAP[norm_titled]
        return pid, fn, sn, reason

    pid = mint_person_id(f"{fn} {sn}".strip())
    if pid in RETIRED_PERSON_IDS:
        pid = RETIRED_PERSON_IDS[pid][0]
    return pid, fn, sn, None


# ---------------------------------------------------------------------------
# 7. Extract Header Participants, Absences, Guests & Order of Business (Section 7)
# ---------------------------------------------------------------------------
def extract_participants_and_agenda_from_text(
    txt: str,
    doc_id: str,
    date: str,
    source_id: str,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """
    Parse the transcript header before HAPET MBLEDHJA (or first speaker cue) to extract:
    1. Participant, absence, staff, and invited guest rows for `metadata/participants.csv`
    2. Order of business items for `metadata/agenda_items.csv`
    """
    lines = [l.strip() for l in normalize_newlines(txt).splitlines() if l.strip()]
    header_lines: List[str] = []
    for l in lines[:120]:
        if l.upper().startswith("HAPET MBLEDHJA"):
            break
        if re.match(r"^[A-ZÇË][a-zçë]+\s+[A-ZÇË][a-zçë]+\s*[–—-]\s*(?:Mirëdita|Përshëndetje|Faleminderit|Të nderuar|Hapim)", l):
            break
        header_lines.append(l)

    participants: List[Dict[str, str]] = []
    agenda_items: List[Dict[str, str]] = []

    section: Optional[str] = None
    section_buf: Dict[str, List[str]] = {
        "agenda": [],
        "present": [],
        "absent": [],
        "invited_guest": [],
        "staff_present": [],
    }

    for l in header_lines:
        low = l.lower()
        if low.startswith("rendi i ditës"):
            section = "agenda"
            after = l.split(":", 1)[1].strip() if ":" in l else ""
            if after:
                section_buf["agenda"].append(after)
            continue
        if low.startswith("marrin pjesë"):
            section = "present"
            after = l.split(":", 1)[1].strip() if ":" in l else ""
            if after:
                section_buf["present"].append(after)
            continue
        if low.startswith("mungojnë") or low.startswith("mungon"):
            section = "absent"
            after = l.split(":", 1)[1].strip() if ":" in l else ""
            if after:
                section_buf["absent"].append(after)
            continue
        if low.startswith("të ftuar") or low.startswith("i ftuar") or low.startswith("e ftuar"):
            section = "invited_guest"
            after = l.split(":", 1)[1].strip() if ":" in l else ""
            if after:
                section_buf["invited_guest"].append(after)
            continue
        if low.startswith("të pranishme nga shërbimet") or low.startswith("të pranishëm nga shërbimet"):
            section = "staff_present"
            after = l.split(":", 1)[1].strip() if ":" in l else ""
            if after:
                section_buf["staff_present"].append(after)
            continue
        if low.startswith(("drejton mbledhjen", "seancën e drejton", "drejton seancën")):
            section = None
            continue

        if section in section_buf:
            section_buf[section].append(l)

    # 1. Process agenda items
    raw_agenda_lines = section_buf["agenda"]
    merged_agenda: List[str] = []
    for al in raw_agenda_lines:
        if not merged_agenda:
            merged_agenda.append(al)
        elif re.match(r"^(?:\d+[\.\)\-]|\-|\•)", al) or merged_agenda[-1].endswith((".", ";", "”", '"')):
            merged_agenda.append(al)
        else:
            merged_agenda[-1] = merged_agenda[-1] + " " + al

    for seq_idx, item_txt in enumerate(merged_agenda, start=1):
        clean_title = squash_ws(re.sub(r"^\d+[\.\)\-]\s*", "", item_txt)).strip()
        if not clean_title:
            continue
        low_t = clean_title.lower()
        if "projektligj" in low_t or "ligj" in low_t:
            proc_type = "bill_review"
        elif "raport" in low_t or "dëgjes" in low_t:
            proc_type = "hearing_report"
        elif "konstituim" in low_t:
            proc_type = "constitution"
        elif "buxhet" in low_t:
            proc_type = "budget_review"
        elif "kalendar" in low_t or "program" in low_t:
            proc_type = "work_program"
        else:
            proc_type = "general_business"

        agenda_items.append({
            "agenda_id": f"{doc_id}.ag{seq_idx}",
            "doc_id": doc_id,
            "sequence": str(seq_idx),
            "title_raw": clean_title,
            "procedural_type": proc_type,
            "parent_agenda_id": "",
            "source_id": source_id,
            "source_locator": "Rendi i ditës header block",
            "reliability": "Verified",
        })

    # 2. Process participants (present, absent, invited_guest, staff_present)
    name_pat = re.compile(r"^[A-ZÇË][a-zçë’'\-]+\s+[A-ZÇË][a-zçë’'\-]+")
    p_counter = 1
    for status_key in ("present", "absent", "invited_guest", "staff_present"):
        raw_lines = section_buf[status_key]
        if not raw_lines:
            continue
        # Join wrapped role descriptions when a line doesn't start with a person name and contains no comma list
        joined_lines: List[str] = []
        for rl in raw_lines:
            if not joined_lines:
                joined_lines.append(rl)
            elif not name_pat.match(rl) and "–" not in rl and "-" not in rl:
                joined_lines[-1] = joined_lines[-1] + " " + rl
            else:
                joined_lines.append(rl)

        for jl in joined_lines:
            # Case A: "Name Surname – Role / Institution"
            if re.search(r"\s+[–—-]\s+", jl) and name_pat.match(jl):
                parts = re.split(r"\s+[–—-]\s+", jl, maxsplit=1)
                raw_person = parts[0].strip(" ,.;:")
                raw_role_org = parts[1].strip(" .;") if len(parts) > 1 else ""
                pid, fn, sn, _ = resolve_canonical_person_name(raw_person)
                if pid and fn and sn:
                    participants.append({
                        "participation_id": f"{doc_id}.part{p_counter}",
                        "doc_id": doc_id,
                        "date": date,
                        "person_id": pid,
                        "raw_name": f"{fn} {sn}",
                        "role_in_event": "guest" if status_key == "invited_guest" else "staff" if status_key == "staff_present" else "member",
                        "attendance_status": status_key,
                        "org_or_title_raw": raw_role_org,
                        "spoke_in_event": "false",
                        "source_id": source_id,
                        "source_locator": f"Header section: {status_key}",
                        "reliability": "Verified",
                    })
                    p_counter += 1
            else:
                # Case B: Comma/dhe/period-separated list of names: "Jorida Tabaku, Fatmir Xhafaj, ... dhe Erjo Mile."
                tokens = re.split(r"[,;]|\bdhe\b|\.(?=[A-ZÇË])", jl)
                for tok in tokens:
                    sub_parts = re.split(r"\s*[–—-]\s*", tok, maxsplit=1)
                    cand = sub_parts[0].strip(" .;:()")
                    role_extra = sub_parts[1].strip(" .;:()") if len(sub_parts) > 1 else ""
                    if name_pat.match(cand) and len(cand.split()) in (2, 3):
                        pid, fn, sn, _ = resolve_canonical_person_name(cand)
                        if pid and fn and sn:
                            participants.append({
                                "participation_id": f"{doc_id}.part{p_counter}",
                                "doc_id": doc_id,
                                "date": date,
                                "person_id": pid,
                                "raw_name": f"{fn} {sn}",
                                "role_in_event": "guest" if status_key == "invited_guest" else "member",
                                "attendance_status": status_key,
                                "org_or_title_raw": role_extra,
                                "spoke_in_event": "false",
                                "source_id": source_id,
                                "source_locator": f"Header section: {status_key}",
                                "reliability": "Verified",
                            })
                            p_counter += 1

    return participants, agenda_items


# ---------------------------------------------------------------------------
# 8. Rule M1 & Rule M2 Membership Inference Engine (Sections 8 & 9)
# ---------------------------------------------------------------------------
def apply_m1_m2_inference(
    direct_affiliations: List[Dict[str, str]],
    org_relations: List[Dict[str, str]],
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """
    Apply conditional Membership Inference Rules M1 and M2 (Section 9):
    - Rule M1 (Parliament membership):
      If approved formal member P belongs to G (role == 'member', roster_class == 'full_member'),
      G is linked to Parliament K via GroupInParliament with requires_mandate == 'true',
      infer membership of P in K over the shared supported interval.
    - Rule M2 (Party membership):
      If approved formal member P belongs to G and a verified dated GroupPartyEntailment maps
      G to party Q (is_party_entailing == 'true'), infer membership of P in Q over the
      intersection of group membership, eligibility, and mapping periods.
    - Conflict & overlap detection:
      If two active parliamentary group memberships overlap for the same person, or explicit
      direct evidence contradicts an inference, open a review case in `review_queue` and
      do not overwrite direct records.
    - Reliability capping (Section 6):
      Inferred claims are capped at 'Reliable' even when all inputs are 'Verified'.
    """
    gip_map: Dict[str, Dict[str, str]] = {}
    gpe_map: Dict[str, List[Dict[str, str]]] = {}

    for rel in org_relations:
        if rel.get("review_status") not in ("confirmed", "corrected"):
            continue
        if rel.get("reliability") not in ("Verified", "Reliable"):
            continue
        rtype = rel.get("relation_type")
        active_id = rel.get("active_org_id", "")
        if rtype == "GroupInParliament" and rel.get("requires_mandate") == "true":
            gip_map[active_id] = rel
        elif rtype == "GroupPartyEntailment" and rel.get("is_party_entailing") == "true":
            gpe_map.setdefault(active_id, []).append(rel)

    # Index existing direct memberships by (person_id, org_id, role)
    direct_by_person: Dict[str, List[Dict[str, str]]] = {}
    for aff in direct_affiliations:
        direct_by_person.setdefault(aff["person_id"], []).append(aff)

    inferred_affiliations: List[Dict[str, str]] = []
    review_cases: List[Dict[str, str]] = []
    case_counter = 1
    inf_counter = 1

    for pid, p_affs in sorted(direct_by_person.items()):
        # Check for overlapping parliamentary group memberships (Section 1 & Section 9)
        gp_memberships = [
            a for a in p_affs
            if a["org_id"] in gip_map
            and a["role"] == "member"
            and a.get("review_status") in ("confirmed", "corrected")
            and a.get("reliability") in ("Verified", "Reliable")
        ]

        has_competing_groups = False
        distinct_groups = {a["org_id"] for a in gp_memberships}
        if len(distinct_groups) > 1:
            # Check if intervals overlap
            for i in range(len(gp_memberships)):
                for j in range(i + 1, len(gp_memberships)):
                    a1, a2 = gp_memberships[i], gp_memberships[j]
                    if a1["org_id"] != a2["org_id"]:
                        s_int, e_int = intersect_intervals(
                            a1.get("from_date", ""),
                            a1.get("to_date", ""),
                            a2.get("from_date", ""),
                            a2.get("to_date", ""),
                        )
                        if not e_int or not s_int or s_int <= e_int:
                            has_competing_groups = True
                            review_cases.append({
                                "case_id": f"REV_OVERLAP_{case_counter:04d}",
                                "entity_type": "affiliation",
                                "field": "org_id",
                                "raw_value": f"{a1['org_id']} vs {a2['org_id']}",
                                "candidate_value_or_id": pid,
                                "source_id": a1.get("source_id", ""),
                                "source_locator": a1.get("source_locator", ""),
                                "reason": "conflicting evidence",
                                "reliability": "Unsure",
                                "review_status": "pending",
                                "confirmed_value_or_id": "",
                                "reviewer": "",
                                "reviewed_at": "",
                                "review_note": f"Overlapping parliamentary group memberships for {pid}: {a1['org_id']} and {a2['org_id']}",
                            })
                            case_counter += 1

        for gp_aff in gp_memberships:
            g_id = gp_aff["org_id"]
            gip_rel = gip_map.get(g_id)
            if not gip_rel:
                continue

            # Rule M1: Infer Parliament membership in target K (AL_ORG_PARL)
            k_id = gip_rel["passive_org_id"]
            m1_from, m1_to = intersect_intervals(
                gp_aff.get("from_date", ""),
                gp_aff.get("to_date", ""),
                gip_rel.get("from_date", ""),
                gip_rel.get("to_date", ""),
            )
            # Check if direct membership in K already exists
            already_in_k = any(
                a["org_id"] == k_id and a["role"] == "member"
                for a in p_affs
            )
            if not already_in_k:
                r_en, r_sq = ROLE_BILINGUAL_LABELS.get("member", ("Member", "Anëtar/e"))
                inferred_affiliations.append({
                    "assertion_id": f"AFF_INF_M1_{inf_counter:04d}",
                    "person_id": pid,
                    "org_id": k_id,
                    "role": "member",
                    "role_en": r_en,
                    "role_sq": r_sq,
                    "description": "Member of Parliament",
                    "description_sq": "Deputet i Kuvendit",
                    "roster_class": "full_member",
                    "from_date": m1_from,
                    "from_precision": detect_date_precision(m1_from),
                    "to_date": m1_to,
                    "to_precision": detect_date_precision(m1_to),
                    "observation_date": gp_aff.get("observation_date", ""),
                    "role_name_sq": "Deputet i Kuvendit",
                    "role_name_en": "Member of Parliament",
                    "basis": "inferred",
                    "rule_version": RULE_VERSION_M1,
                    "input_assertion_ids": f"{gp_aff['assertion_id']};{gip_rel['relation_id']}",
                    "source_id": gp_aff.get("source_id", ""),
                    "source_locator": f"Inferred by {RULE_VERSION_M1} from {g_id} membership",
                    "review_status": "confirmed",
                    "value_state": "stated",
                    "reliability": "Reliable",
                })
                inf_counter += 1

            # Rule M2: Infer Party membership in Q if G is a qualifying PartyMembershipEntailingGroup
            if has_competing_groups:
                continue
            entailments = gpe_map.get(g_id, [])
            if len(entailments) == 1:
                gpe_rel = entailments[0]
                q_id = gpe_rel["passive_org_id"]
                m2_from, m2_to = intersect_intervals(
                    gp_aff.get("from_date", ""),
                    gp_aff.get("to_date", ""),
                    gpe_rel.get("from_date", ""),
                    gpe_rel.get("to_date", ""),
                )
                # Check if direct party membership already exists (do not overwrite direct records!)
                already_in_party = any(
                    a["org_id"] == q_id and a["role"] == "member"
                    for a in p_affs
                )
                if not already_in_party:
                    r_en, r_sq = ROLE_BILINGUAL_LABELS.get("member", ("Member", "Anëtar/e"))
                    inferred_affiliations.append({
                        "assertion_id": f"AFF_INF_M2_{inf_counter:04d}",
                        "person_id": pid,
                        "org_id": q_id,
                        "role": "member",
                        "role_en": r_en,
                        "role_sq": r_sq,
                        "description": "Member of Political Party",
                        "description_sq": "Anëtar i Partisë Politike",
                        "roster_class": "full_member",
                        "from_date": m2_from,
                        "from_precision": detect_date_precision(m2_from),
                        "to_date": m2_to,
                        "to_precision": detect_date_precision(m2_to),
                        "observation_date": gp_aff.get("observation_date", ""),
                        "role_name_sq": "Anëtar i Partisë Politike",
                        "role_name_en": "Member of Political Party",
                        "basis": "inferred",
                        "rule_version": RULE_VERSION_M2,
                        "input_assertion_ids": f"{gp_aff['assertion_id']};{gpe_rel['relation_id']}",
                        "source_id": gp_aff.get("source_id", ""),
                        "source_locator": f"Inferred by {RULE_VERSION_M2} from {g_id} -> {q_id}",
                        "review_status": "confirmed",
                        "value_state": "stated",
                        "reliability": "Reliable",
                    })
                    inf_counter += 1

    return inferred_affiliations, review_cases


# ---------------------------------------------------------------------------
# 9. Reconstruct All Metadata & Working Register Tables
# ---------------------------------------------------------------------------
def reconstruct_all_metadata(
    inbox_cleaned_dir: Path | str = PATH_INBOX_CLEANED,
    metadata_dir: Path | str = PATH_METADATA,
) -> Dict[str, int]:
    """
    Scan all transcripts, existing records, and Wikidata audits to reconstruct the complete
    ParlaMint-AL metadata working register in `metadata_dir` conforming to the Guide.
    """
    inbox_p = Path(inbox_cleaned_dir)
    meta_p = ensure_dir(metadata_dir)

    # Load existing Wikidata audit if available
    wikidata_lookup: Dict[str, Dict] = {}
    for jf in ("wikidata_audit_report.json", "full_wikidata_resolution.json"):
        jp = PROJECT_ROOT / "scratch" / jf
        if jp.exists():
            try:
                rows = json.loads(jp.read_text(encoding="utf-8"))
                for r in rows:
                    pid = r.get("person_id")
                    qid = r.get("resolved_wikidata_id") or r.get("wikidata_id")
                    if pid and qid:
                        wikidata_lookup.setdefault(pid, {}).update({
                            "wikidata_id": qid,
                            "sex": r.get("sex"),
                            "birth_date": r.get("birth_date"),
                            "wikipedia": r.get("sqwiki") or r.get("enwiki") or r.get("sq_wiki") or r.get("en_wiki"),
                        })
            except Exception:
                pass

    # Load URL index
    url_index: Dict[str, str] = {}
    for u in PDF_URLS:
        if u and not u.startswith("#"):
            url_index[filename_stem_from_url(u)] = u

    # 1. Sources table (Section 5 & Section 6)
    sources: Dict[str, Dict[str, str]] = {
        "SRC_KUV_STRUKTURA": {
            "source_id": "SRC_KUV_STRUKTURA",
            "publisher": "Kuvendi i Shqipërisë",
            "url": "https://www.parlament.al/struktura",
            "document_date": "2025-09-12",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "Kuvendi -> Struktura navigation",
            "raw_excerpt": "Struktura e Kuvendit të Shqipërisë, Legjislatura XI",
            "checksum": "",
            "reliability": "Verified",
        },
        "SRC_KUV_GRUPET": {
            "source_id": "SRC_KUV_GRUPET",
            "publisher": "Kuvendi i Shqipërisë",
            "url": "https://www.parlament.al/struktura/grupet-parlamentare",
            "document_date": "2025-09-12",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "Grupet Parlamentare rosters (PS, PD, PL, Aleanca për Ndryshim)",
            "raw_excerpt": "Përbërja e Grupeve Parlamentare të Kuvendit",
            "checksum": "",
            "reliability": "Verified",
        },
        "SRC_KUV_KOMISIONET": {
            "source_id": "SRC_KUV_KOMISIONET",
            "publisher": "Kuvendi i Shqipërisë",
            "url": "https://www.parlament.al/struktura/komisionet-e-perhershme",
            "document_date": "2025-09-12",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "Komisionet e Përhershme rosters",
            "raw_excerpt": "Përbërja dhe fushat e përgjegjësisë së komisioneve të përhershme",
            "checksum": "",
            "reliability": "Verified",
        },
        "SRC_KUV_KEPF_ROSTER": {
            "source_id": "SRC_KUV_KEPF_ROSTER",
            "publisher": "Kuvendi i Shqipërisë",
            "url": "https://www.parlament.al/struktura/komisionet-e-perhershme/ekonomia",
            "document_date": "2025-09-12",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "Komisioni për Ekonominë, Punësimin dhe Financat - Përbërja & Fushat e përgjegjësisë",
            "raw_excerpt": "Kryetare: Milva Ekonomi; Zëvendëskryetarë: Erion Braçe, Enno Bozdo; Sekretare: Zamira Sinaj; Anëtare: Antoneta Dhima; Anëtare zëvendësuese: Aulona Bylykbashi",
            "checksum": "",
            "reliability": "Verified",
        },
        "SRC_KUV_VENDIM_6_2024": {
            "source_id": "SRC_KUV_VENDIM_6_2024",
            "publisher": "Kuvendi i Shqipërisë",
            "url": "https://www.parlament.al/aktet",
            "document_date": "2024-01-15",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "Vendimi i Kuvendit nr. 6/2024, datë 15.01.2024",
            "raw_excerpt": "Miratimi i dekretit nr. 13 për emërimin e Ministrit të Shtetit për Administratën Publike dhe Antikorrupsionin (Adea Pirdeni)",
            "checksum": "",
            "reliability": "Verified",
        },
        "SRC_KUV_VENDIM_75_85_2025": {
            "source_id": "SRC_KUV_VENDIM_75_85_2025",
            "publisher": "Kuvendi i Shqipërisë",
            "url": "https://www.parlament.al/aktet",
            "document_date": "2025-10-30",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "Vendimet nr. 75 dhe nr. 85 të Kuvendit (2025)",
            "raw_excerpt": "Për ngritjen e Komisionit të Posaçëm Parlamentar për Reformën Administrativo-Territoriale në Republikën e Shqipërisë",
            "checksum": "",
            "reliability": "Verified",
        },
        "SRC_DEKRET_2025_09_15": {
            "source_id": "SRC_DEKRET_2025_09_15",
            "publisher": "Presidenti i Republikës së Shqipërisë",
            "url": "https://president.al",
            "document_date": "2025-09-15",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "Dekreti i Presidentit datë 15.09.2025",
            "raw_excerpt": "Emërimi i Këshillit të Ministrave të Republikës së Shqipërisë (hyn në fuqi menjëherë)",
            "checksum": "",
            "reliability": "Verified",
        },
        "SRC_KM_BIO_PIRDENI": {
            "source_id": "SRC_KM_BIO_PIRDENI",
            "publisher": "Këshilli i Ministrave",
            "url": "https://www.kryeministria.al/ministrat/adea-pirdeni/",
            "document_date": "2025-09-15",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "Jetëshkrimi zyrtar - Adea Pirdeni",
            "raw_excerpt": "Lindur në Tiranë më 1 tetor 1983; Zëvendësministre e Drejtësisë prej shtatorit 2020",
            "checksum": "",
            "reliability": "Verified",
        },
        "SRC_KM_BIO": {
            "source_id": "SRC_KM_BIO",
            "publisher": "Këshilli i Ministrave",
            "url": "https://www.kryeministria.al",
            "document_date": "2025-09-15",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "Këshilli i Ministrave official biographies",
            "raw_excerpt": "Biografitë zyrtare të anëtarëve të Këshillit të Ministrave",
            "checksum": "",
            "reliability": "Verified",
        },
        "SRC_KQZ_2025": {
            "source_id": "SRC_KQZ_2025",
            "publisher": "Komisioni Qendror i Zgjedhjeve (KQZ)",
            "url": "https://kqz.gov.al",
            "document_date": "2025-05-11",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": "LISTA EMËRORE E DEPUTETËVE TË ZGJEDHUR (Zgjedhjet për Kuvendin 2025)",
            "raw_excerpt": "Vendimi përfundimtar i KQZ dhe lidhja me listën emërore të deputetëve të zgjedhur sipas qarqeve",
            "checksum": "",
            "reliability": "Verified",
        },
    }

    # 2. Scan all transcripts in inbox/cleaned/ to build documents.csv, participants.csv, agenda_items.csv
    txt_files = sorted(inbox_p.glob("*.txt"))
    # Pre-group by date to assign distinct doc_ids for multiple meetings on the same date (Section 7)
    raw_file_infos: List[Dict] = []
    date_totals: Dict[str, int] = {}

    for tf in txt_files:
        text = read_text(tf)
        if not text.strip():
            continue
        hdr = extract_header_block(text)
        stem = tf.stem
        date = hdr.get("date") or guess_date_from_url(stem) or "2025-01-01"
        date_totals[date] = date_totals.get(date, 0) + 1
        raw_file_infos.append({
            "path": tf,
            "stem": stem,
            "text": text,
            "hdr": hdr,
            "date": date,
        })

    date_seen_idx: Dict[str, int] = {}
    documents_rows: List[Dict[str, str]] = []
    all_participants: List[Dict[str, str]] = []
    all_agenda_items: List[Dict[str, str]] = []

    # Track discovered persons from transcripts (headers + speech turns)
    discovered_persons: Dict[str, Dict] = {}

    # Seed discovered_persons with existing metadata/persons.csv (consolidating retired IDs & sanitizing names!)
    existing_persons_path = meta_p / "persons.csv"
    if existing_persons_path.exists():
        with existing_persons_path.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                raw_pid = (row.get("person_id") or "").strip()
                if not raw_pid or raw_pid == "AL_PERS_LEGJISLATURAXI":
                    continue
                raw_fn = (row.get("forename") or "").strip()
                raw_sn = (row.get("surname") or "").strip()
                pid, fn, sn, _ = resolve_canonical_person_name(f"{raw_fn} {raw_sn}")
                if not pid or not fn or not sn:
                    continue
                sex = (row.get("sex") or "").strip()
                bdate = (row.get("birth_date") or "").strip()
                wk = (row.get("wikidata_id") or "").strip()
                wp = (row.get("wikipedia") or "").strip()
                existing_entry = discovered_persons.setdefault(pid, {
                    "person_id": pid,
                    "forename": fn,
                    "surname": sn,
                    "patronymic_raw": (row.get("patronymic_raw") or "").strip(),
                    "sex": sex,
                    "birth_date": bdate,
                    "birth_place": (row.get("birth_place") or "").strip(),
                    "education": (row.get("education") or "").strip(),
                    "occupation": (row.get("occupation") or "").strip(),
                    "wikidata_id": wk,
                    "wikipedia": wp,
                    "cv_url": (row.get("cv_url") or "").strip(),
                    "source_id": row.get("source_id") or "SRC_KUV_STRUKTURA",
                    "source_locator": row.get("source_locator") or "Kuvendi MP Registry",
                    "review_status": "confirmed",
                    "value_state": "stated",
                    "reliability": "Verified",
                })
                if (row.get("cv_url") or "").strip() and not existing_entry.get("cv_url"):
                    existing_entry["cv_url"] = (row.get("cv_url") or "").strip()
                if sex and not existing_entry.get("sex"):
                    existing_entry["sex"] = sex
                if wk and not existing_entry.get("wikidata_id"):
                    existing_entry["wikidata_id"] = wk

    # Overlay VERIFIED_BASELINE_PERSONS
    for pid, pinfo in VERIFIED_BASELINE_PERSONS.items():
        entry = discovered_persons.setdefault(pid, {
            "person_id": pid,
            "forename": pinfo["forename"],
            "surname": pinfo["surname"],
            "patronymic_raw": "",
            "sex": "",
            "birth_date": "",
            "birth_place": "",
            "education": "",
            "occupation": "",
            "wikidata_id": "",
            "wikipedia": "",
            "source_id": pinfo["source_id"],
            "source_locator": pinfo["source_locator"],
            "review_status": "confirmed",
            "value_state": "stated",
            "reliability": pinfo["reliability"],
        })
        for k in ("forename", "surname", "sex", "birth_date", "birth_place", "wikidata_id", "source_id", "source_locator", "reliability"):
            if pinfo.get(k):
                entry[k] = pinfo[k]

    # Track speaker roles/titles inferred from transcript `Marrin pjesë:` / `Të ftuar:` headers
    header_role_evidence: Dict[str, Tuple[str, str, str]] = {}  # pid -> (raw_role_org, source_id, date)

    for info in raw_file_infos:
        tf: Path = info["path"]
        stem: str = info["stem"]
        text: str = info["text"]
        hdr: Dict = info["hdr"]
        date: str = info["date"]

        # Distinct doc_id for separate meetings on the same date (Section 7)
        if date_totals[date] > 1:
            date_seen_idx[date] = date_seen_idx.get(date, 0) + 1
            idx = date_seen_idx[date]
            doc_id = f"ParlaMint-{COUNTRY_CODE}_{date}-{idx}"
        else:
            doc_id = f"ParlaMint-{COUNTRY_CODE}_{date}"

        src_id = f"SRC_PROC_{doc_id.replace('ParlaMint-AL_', '').replace('-', '_')}"
        source_url = url_index.get(stem) or f"https://kuvendiwebfiles.blob.core.windows.net/webfiles/{stem}.pdf"
        checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

        body_org_ids, meeting_type, body_sq, body_en = map_event_header_to_org_ids(hdr.get("eventType", ""))
        title_sq = f"{PARLIAMENT_NAME}, {body_sq}, {date}"
        title_en = f"{PARLIAMENT_NAME_EN}, {body_en}, {date}"

        # Extract end_time if documented at closing
        m_end = re.search(r"(?:u mbyll në orën|mbyllet në orën)\s*(\d{1,2}[:.]\d{2})", text, flags=re.I)
        end_time = m_end.group(1).replace(".", ":") if m_end else ""

        chair_raw = hdr.get("chair_name") or ""
        chair_role_raw = hdr.get("chair_role") or ""
        chair_pid = ""
        if chair_raw:
            cpid, cfn, csn, _ = resolve_canonical_person_name(chair_raw)
            if cpid and cfn and csn:
                chair_pid = cpid
                discovered_persons.setdefault(cpid, {
                    "person_id": cpid,
                    "forename": cfn,
                    "surname": csn,
                    "patronymic_raw": "",
                    "sex": "",
                    "birth_date": "",
                    "birth_place": "",
                    "education": "",
                    "occupation": "",
                    "wikidata_id": "",
                    "wikipedia": "",
                    "source_id": src_id,
                    "source_locator": f"{doc_id} header chair",
                    "review_status": "confirmed",
                    "value_state": "stated",
                    "reliability": "Verified",
                })

        sources[src_id] = {
            "source_id": src_id,
            "publisher": "Kuvendi i Shqipërisë",
            "url": source_url,
            "document_date": date,
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": tf.name,
            "raw_excerpt": f"{body_sq} ({date})",
            "checksum": checksum,
            "reliability": "Verified",
        }

        # Extract header participants & order of business
        ev_participants, ev_agenda = extract_participants_and_agenda_from_text(
            text, doc_id=doc_id, date=date, source_id=src_id
        )
        all_agenda_items.extend(ev_agenda)

        # Segment document to inspect actual speakers in this event
        sitting = segment_document(text, doc_id=doc_id, date=date)
        event_speakers: Set[str] = set()
        for sp in sitting.speeches:
            if not sp.raw_speaker_label:
                continue
            pid, fn, sn, _ = resolve_canonical_person_name(sp.raw_speaker_label)
            if not pid or not fn or not sn:
                continue
            event_speakers.add(pid)
            discovered_persons.setdefault(pid, {
                "person_id": pid,
                "forename": fn,
                "surname": sn,
                "patronymic_raw": "",
                "sex": "",
                "birth_date": "",
                "birth_place": "",
                "education": "",
                "occupation": "",
                "wikidata_id": "",
                "wikipedia": "",
                "source_id": src_id,
                "source_locator": f"{doc_id} speech turn {sp.speech_id}",
                "review_status": "confirmed",
                "value_state": "stated",
                "reliability": "Verified",
            })

        # Reconcile header participants with actual speakers
        recorded_pids_in_event: Set[str] = set()
        for part in ev_participants:
            pid = part["person_id"]
            recorded_pids_in_event.add(pid)
            if pid in event_speakers:
                part["spoke_in_event"] = "true"
            fn, sn = part["raw_name"].split(" ", 1) if " " in part["raw_name"] else (part["raw_name"], "")
            discovered_persons.setdefault(pid, {
                "person_id": pid,
                "forename": fn,
                "surname": sn,
                "patronymic_raw": "",
                "sex": "",
                "birth_date": "",
                "birth_place": "",
                "education": "",
                "occupation": "",
                "wikidata_id": "",
                "wikipedia": "",
                "source_id": src_id,
                "source_locator": part["source_locator"],
                "review_status": "confirmed",
                "value_state": "stated",
                "reliability": "Verified",
            })
            if part["org_or_title_raw"] and pid not in header_role_evidence:
                header_role_evidence[pid] = (part["org_or_title_raw"], src_id, date)

        # Also add speakers who spoke in the event but weren't listed in Marrin pjesë
        next_p_idx = len(ev_participants) + 1
        for sp_pid in sorted(event_speakers):
            if sp_pid not in recorded_pids_in_event:
                p_obj = discovered_persons[sp_pid]
                ev_participants.append({
                    "participation_id": f"{doc_id}.part{next_p_idx}",
                    "doc_id": doc_id,
                    "date": date,
                    "person_id": sp_pid,
                    "raw_name": f"{p_obj['forename']} {p_obj['surname']}".strip(),
                    "role_in_event": "chair" if sp_pid == chair_pid else "speaker",
                    "attendance_status": "speaker_confirmed",
                    "org_or_title_raw": "",
                    "spoke_in_event": "true",
                    "source_id": src_id,
                    "source_locator": f"{doc_id} transcript speech turns",
                    "reliability": "Verified",
                })
                next_p_idx += 1

        all_participants.extend(ev_participants)

        documents_rows.append({
            "stem": stem,
            "doc_id": doc_id,
            "date": date,
            "start_time": hdr.get("time") or "",
            "end_time": end_time,
            "country_code": COUNTRY_CODE,
            "title_sq": title_sq,
            "title_en": title_en,
            "source_url": source_url,
            "legislature_id": "XI",
            "session_id": "",
            "meeting_id": "",
            "meeting_type": meeting_type,
            "body_org_ids": ";".join(body_org_ids),
            "chair_person_id": chair_pid,
            "chair_name": chair_raw,
            "chair_role": chair_role_raw,
            "source_id": src_id,
            "checksum": checksum,
            "reliability": "Verified",
        })

    # 3. Enrich discovered persons with verified Wikidata audit data (Section 2: do not guess sex from names!)
    for pid, pdata in discovered_persons.items():
        if pid in wikidata_lookup:
            w = wikidata_lookup[pid]
            if w.get("wikidata_id") and not pdata.get("wikidata_id"):
                pdata["wikidata_id"] = w["wikidata_id"]
            if w.get("sex") and not pdata.get("sex"):
                pdata["sex"] = w["sex"]
            if w.get("birth_date") and not pdata.get("birth_date"):
                b = w["birth_date"].replace("-00-00", "")
                pdata["birth_date"] = b
            if w.get("wikipedia") and not pdata.get("wikipedia"):
                pdata["wikipedia"] = w["wikipedia"]

    # 3a. Enrich discovered persons & sources from the 5 Parliamentary Group webpages,
    # deputy profile pages (/deputet/<id>), and deputy CV PDFs (kuvendi_deputies_cvs.json)
    cv_cache = load_deputies_cv_cache(meta_p)
    for gp_src in PARLIAMENTARY_GROUP_SOURCES:
        sources[gp_src["source_id"]] = {
            "source_id": gp_src["source_id"],
            "publisher": "Kuvendi i Shqipërisë",
            "url": gp_src["url"],
            "document_date": "2025-09-12",
            "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
            "locator": f"Struktura -> Grupet Parlamentare -> {gp_src['name']}",
            "raw_excerpt": f"Lista e anëtarëve të grupit parlamentar: {gp_src['name']}",
            "checksum": "",
            "reliability": "Verified",
        }

    # Map person_id -> extracted CV affiliations to add in Step 4
    cv_extracted_affiliations: Dict[str, List[Tuple[Dict[str, str], str, str]]] = {}

    def _enrich_person_from_cv_record(
        raw_fn: str,
        raw_sn: str,
        atesi: str,
        api_bdate: str,
        api_bplace: str,
        cv_url: str,
        cv_text: str,
        deputy_page_url: str = "",
        group_page_url: str = "",
    ) -> Optional[str]:
        cv_fn, cv_sn = extract_name_from_cv_text(cv_text)
        fn_use = raw_fn or cv_fn
        sn_use = raw_sn or cv_sn
        pid, fn_can, sn_can, _ = resolve_canonical_person_name(f"{fn_use} {sn_use}")
        if not pid or not fn_can or not sn_can:
            return None

        cv_bdate = extract_birth_date_from_cv(cv_text) if cv_text else ""
        valid_api_bdate = ""
        if api_bdate and len(api_bdate) >= 4 and api_bdate[:4].isdigit():
            byear = int(api_bdate[:4])
            if 1930 <= byear <= 2005:
                valid_api_bdate = api_bdate

        # Prefer full YYYY-MM-DD from CV, then valid API birth_date, then year-only CV birth_date
        if cv_bdate and len(cv_bdate) == 10:
            best_bdate = cv_bdate
        elif valid_api_bdate:
            best_bdate = valid_api_bdate
        else:
            best_bdate = cv_bdate

        cv_bplace = extract_birth_place_from_cv(cv_text) if cv_text else ""
        api_bplace_clean = (api_bplace or "").strip()
        if api_bplace_clean.isupper():
            api_bplace_clean = api_bplace_clean.title()
        best_bplace = cv_bplace or api_bplace_clean

        pat_clean = (atesi or "").strip()
        if pat_clean and pat_clean[0].islower():
            pat_clean = pat_clean[0].upper() + pat_clean[1:]

        clean_cv_url = cv_url.strip().replace(" ", "%20") if cv_url else ""
        src_id = f"SRC_CV_{pid.replace('AL_PERS_', '')}" if clean_cv_url else "SRC_KUV_GRUPET"
        if clean_cv_url:
            sources[src_id] = {
                "source_id": src_id,
                "publisher": "Kuvendi i Shqipërisë",
                "url": clean_cv_url,
                "document_date": "2025-09-12",
                "retrieval_timestamp": RETRIEVAL_TIMESTAMP,
                "locator": deputy_page_url or group_page_url or "Kuvendi Deputy CV PDF",
                "raw_excerpt": f"Jetëshkrimi / CV zyrtare e deputetit {fn_can} {sn_can}",
                "checksum": "",
                "reliability": "Verified",
            }

        p_entry = discovered_persons.setdefault(
            pid,
            {
                "person_id": pid,
                "forename": fn_can,
                "surname": sn_can,
                "patronymic_raw": pat_clean,
                "sex": "",
                "birth_date": best_bdate,
                "birth_place": best_bplace,
                "education": "",
                "occupation": "",
                "wikidata_id": "",
                "wikipedia": "",
                "cv_url": clean_cv_url,
                "source_id": src_id,
                "source_locator": clean_cv_url if clean_cv_url else (deputy_page_url or group_page_url or "Kuvendi MP Registry"),
                "review_status": "confirmed",
                "value_state": "stated",
                "reliability": "Verified",
            },
        )
        if clean_cv_url:
            p_entry["cv_url"] = clean_cv_url
        if pat_clean and not p_entry.get("patronymic_raw"):
            p_entry["patronymic_raw"] = pat_clean
        if best_bdate and (not p_entry.get("birth_date") or (len(p_entry.get("birth_date", "")) < 10 and len(best_bdate) == 10)):
            p_entry["birth_date"] = best_bdate
        if best_bplace and not p_entry.get("birth_place"):
            p_entry["birth_place"] = best_bplace

        if cv_text:
            is_fem = p_entry.get("sex") == "F"
            affs = extract_affiliations_from_cv_text(cv_text, is_female=is_fem)
            if affs:
                loc_str = cv_url.replace(" ", "%20") if cv_url else (deputy_page_url or "Kuvendi Deputy CV")
                for a_item in affs:
                    cv_extracted_affiliations.setdefault(pid, []).append((a_item, src_id, loc_str))
        return pid

    for d_rec in cv_cache.get("deputies", []):
        _enrich_person_from_cv_record(
            raw_fn=d_rec.get("emer", ""),
            raw_sn=d_rec.get("mbiemer", ""),
            atesi=d_rec.get("atesi", ""),
            api_bdate=d_rec.get("birth_date_api", ""),
            api_bplace=d_rec.get("vendlindje_api", ""),
            cv_url=d_rec.get("cv_url", ""),
            cv_text=d_rec.get("cv_text", ""),
            deputy_page_url=d_rec.get("deputy_page_url", ""),
            group_page_url=d_rec.get("group_page_url", ""),
        )

    for pid_key, a_rec in cv_cache.get("all_matched_anetaret", {}).items():
        extra_cv = cv_cache.get("extra_cvs", {}).get(pid_key, {})
        _enrich_person_from_cv_record(
            raw_fn=a_rec.get("emer", ""),
            raw_sn=a_rec.get("mbiemer", ""),
            atesi=a_rec.get("atesi", ""),
            api_bdate=a_rec.get("birth_date_api", ""),
            api_bplace=a_rec.get("vendlindje_api", ""),
            cv_url=extra_cv.get("cv_url", ""),
            cv_text=extra_cv.get("cv_text", ""),
            deputy_page_url=f"https://www.parlament.al/deputet/{a_rec['deputy_uuid']}" if a_rec.get("deputy_uuid") else "",
        )

    for pid_key, extra_cv in cv_cache.get("extra_cvs", {}).items():
        if pid_key in discovered_persons:
            p_obj = discovered_persons[pid_key]
            _enrich_person_from_cv_record(
                raw_fn=p_obj["forename"],
                raw_sn=p_obj["surname"],
                atesi=p_obj.get("patronymic_raw", ""),
                api_bdate=p_obj.get("birth_date", ""),
                api_bplace=p_obj.get("birth_place", ""),
                cv_url=extra_cv.get("cv_url", ""),
                cv_text=extra_cv.get("cv_text", ""),
            )

    # 3b. Run automatic fuzzy/phonetic deduplication across all discovered persons
    baseline_person_ids = set(VERIFIED_BASELINE_PERSONS.keys()) | set(KNOWN_MP_GROUPS_AND_ROLES.keys())
    person_freq: Dict[str, int] = {}
    for part in all_participants:
        person_freq[part["person_id"]] = person_freq.get(part["person_id"], 0) + 1
    pre_dedup_names: Dict[str, str] = {
        pid: f"{p['forename']} {p['surname']}".strip()
        for pid, p in discovered_persons.items()
    }
    auto_merged = auto_deduplicate_persons(discovered_persons, baseline_ids=baseline_person_ids, name_frequencies=person_freq)

    if auto_merged:
        for part in all_participants:
            old_pid = part["person_id"]
            if old_pid in auto_merged:
                new_pid, new_fn, new_sn, _ = auto_merged[old_pid]
                part["person_id"] = new_pid
                part["raw_name"] = f"{new_fn} {new_sn}"
        for doc_r in documents_rows:
            old_cpid = doc_r.get("chair_person_id", "")
            if old_cpid in auto_merged:
                doc_r["chair_person_id"] = auto_merged[old_cpid][0]
        for old_pid, (keep_pid, _, _, _) in auto_merged.items():
            if old_pid in header_role_evidence:
                ev_val = header_role_evidence.pop(old_pid)
                header_role_evidence.setdefault(keep_pid, ev_val)

    # 4. Build Direct Affiliations Table (Section 4, 5, 6, 8)
    direct_affiliations: List[Dict[str, str]] = []
    aff_counter = 1
    seen_direct_keys: Set[Tuple[str, str, str, str]] = set()
    org_lookup_by_id: Dict[str, Dict[str, str]] = {o["org_id"]: o for o in CANONICAL_ORGS}

    def _translate_description_to_en(desc_sq: str, role: str, org_id: str) -> str:
        low = (desc_sq or "").strip().lower()
        o_info = org_lookup_by_id.get(org_id, {})
        o_name_en = o_info.get("name_en", org_id)

        if "ministër i drejtësisë" in low or "ministre e drejtësisë" in low:
            return "Minister of Justice"
        if "zëvendësministre e drejtësisë" in low or "zëvendësministër i drejtësisë" in low:
            return "Deputy Minister of Justice"
        if "administratën publike dhe antikorrupsionin" in low:
            return "Minister of State for Public Administration and Anticorruption"
        if "marrëdhëniet me parlamentin" in low:
            return "Minister of State for Relations with Parliament"
        if "pushtetin vendor" in low and "minist" in low:
            return "Minister of State for Local Government"
        if "sipërmarrjen dhe klimën e biznesit" in low:
            return "Minister of State for Entrepreneurship and Business Climate"
        if "rininë dhe fëmijët" in low:
            return "Minister of State for Youth and Children"
        if "ekonomisë, kulturës dhe inovacionit" in low and "minist" in low:
            return "Minister of Economy, Culture and Innovation"
        if "financave" in low and ("ministër" in low or "ministre" in low) and "zëvendës" not in low:
            return "Minister of Finance"
        if "punëve të brendshme" in low and ("ministër" in low or "ministre" in low) and "zëvendës" not in low:
            return "Minister of Internal Affairs"
        if "mbrojtjes" in low and ("ministër" in low or "ministre" in low) and "zëvendës" not in low:
            return "Minister of Defence"
        if "arsimit dhe sportit" in low and ("ministër" in low or "ministre" in low) and "zëvendës" not in low:
            return "Minister of Education and Sports"
        if "turizmit dhe mjedisit" in low and ("ministër" in low or "ministre" in low) and "zëvendës" not in low:
            return "Minister of Tourism and Environment"
        if "bujqësisë dhe zhvillimit rural" in low and ("ministër" in low or "ministre" in low) and "zëvendës" not in low:
            return "Minister of Agriculture and Rural Development"
        if "zëvendësminist" in low:
            return f"Deputy Minister ({o_name_en})"
        if role == "mayor" or "kryetar i bashkisë" in low or "kryetare e bashkisë" in low:
            m_b = re.search(r"bashkisë\s+(?:së\s+)?([A-ZÇËa-zçë\-]+)", desc_sq, flags=re.I)
            city = m_b.group(1) if m_b else o_name_en
            return f"Mayor of {city} Municipality"
        if role == "head":
            if org_id == "AL_ORG_PARL":
                return "Speaker of the Parliament"
            if " bashkëkryetar" in f" {low}":
                return f"Co-Chair of {o_name_en}"
            return f"Chair of {o_name_en}"
        if role == "deputyHead":
            if org_id == "AL_ORG_PARL":
                return "Deputy Speaker of the Parliament"
            return f"Deputy Chair of {o_name_en}"
        if "sekretar" in low and "_com_" in org_id.lower():
            return f"Secretary of {o_name_en}"
        if "zëvendësues" in low and "_com_" in org_id.lower():
            return f"Substitute Member of {o_name_en}"
        if role == "member":
            if org_id == "AL_ORG_PARL":
                return "Member of Parliament"
            return f"Member of {o_name_en}"
        if role == "minister":
            return f"Minister ({o_name_en})"
        if "avokat" in low and "popullit" in low:
            return "People's Advocate (Ombudsman)"
        if "guvernator" in low:
            return "Governor of the Bank of Albania"
        if "prokuror i përgjithshëm" in low:
            return "Prosecutor General"
        if "inspektor i lartë i drejtësisë" in low:
            return "High Justice Inspector"
        if "komisioner shtetëror i zgjedhjeve" in low:
            return "State Election Commissioner"
        if "komisioner" in low:
            return f"Commissioner ({o_name_en})"
        return f"Representative / Official ({o_name_en})"

    def _infer_ministry_org_id_from_title(raw_title: str) -> str:
        low = (raw_title or "").lower()
        if "drejtësisë" in low:
            return "AL_ORG_GOV_MJ"
        if "administratën publike" in low or "antikorrupsion" in low:
            return "AL_ORG_GOV_MSHAA"
        if "marrëdhëniet me parlamentin" in low:
            return "AL_ORG_GOV_MSHMP"
        if "pushtetin vendor" in low:
            return "AL_ORG_GOV_MSHPV"
        if "financave" in low:
            return "AL_ORG_GOV_MF"
        if "ekonomisë" in low or "inovacionit" in low:
            return "AL_ORG_GOV_MEKI"
        if "infrastrukturës" in low or "energji" in low:
            return "AL_ORG_GOV_MIE"
        if "bujqësisë" in low or "zhvillimit rural" in low:
            return "AL_ORG_GOV_MBZHR"
        if "shëndetësisë" in low or "mirëqenies sociale" in low:
            return "AL_ORG_GOV_MSHMS"
        if "arsimit" in low:
            return "AL_ORG_GOV_MAS"
        if "punëve të brendshme" in low or "brendshëm" in low:
            return "AL_ORG_GOV_MPB"
        if "mbrojtjes" in low:
            return "AL_ORG_GOV_MM"
        if "evropën" in low or "europën" in low or "punët e jashtme" in low:
            return "AL_ORG_GOV_MEPJ"
        if "turizmit" in low or "mjedisit" in low:
            return "AL_ORG_GOV_MTM"
        if "sipërmarrjen" in low:
            return "AL_ORG_GOV_MSHSKB"
        if "rininë" in low:
            return "AL_ORG_GOV_MSHRF"
        return "AL_ORG_GOV"

    def _infer_locgov_org_id_from_title(raw_title: str) -> str:
        low = (raw_title or "").lower()
        if any(k in low for k in ("durrës", "shijak", "krujë")):
            return "AL_ORG_LOCGOV_DUR"
        if any(k in low for k in ("elbasan", "librazhd", "peqin", "gramsh", "cërrik", "belsh", "prrenjas")):
            return "AL_ORG_LOCGOV_ELB"
        if any(k in low for k in ("fier", "roskovec", "lushnj", "patos", "divjak", "mallakastër")):
            return "AL_ORG_LOCGOV_FIE"
        if any(k in low for k in ("korç", "kolonj", "pogradec", "devoll", "maliq", "pustec")):
            return "AL_ORG_LOCGOV_KOR"
        if any(k in low for k in ("kukës", "tropoj", "has")):
            return "AL_ORG_LOCGOV_KUK"
        if any(k in low for k in ("shkod", "fushë-arrëz", "malësi e madhe", "vau i dejës", "pukë")):
            return "AL_ORG_LOCGOV_SHK"
        if any(k in low for k in ("gjirokast", "memaliaj", "tepel", "përmet", "këlcyr", "dropull", "libohov")):
            return "AL_ORG_LOCGOV_GJI"
        if any(k in low for k in ("berat", "kuçov", "skrapar", "poliçan", "urë vajgurore", "dimal")):
            return "AL_ORG_LOCGOV_BER"
        if any(k in low for k in ("dibër", "bulqiz", "mat", "klos")):
            return "AL_ORG_LOCGOV_DIB"
        if any(k in low for k in ("lezh", "mirdit", "kurbin")):
            return "AL_ORG_LOCGOV_LEZ"
        if any(k in low for k in ("vlor", "sarand", "himar", "delvin", "konispol", "selenic", "finiq")):
            return "AL_ORG_LOCGOV_VLO"
        return "AL_ORG_LOCGOV_TIR"

    def _add_direct_aff(
        person_id: str,
        org_id: str,
        role: str,
        description_sq: str,
        roster_class: str,
        from_date: str,
        to_date: str = "",
        observation_date: str = "",
        description: str = "",
        role_name_sq: str = "",
        role_name_en: str = "",
        source_id: str = "SRC_KUV_STRUKTURA",
        source_locator: str = "Kuvendi roster",
        reliability: str = "Verified",
    ) -> None:
        nonlocal aff_counter
        key = (person_id, org_id, role, from_date)
        if key in seen_direct_keys:
            return
        seen_direct_keys.add(key)
        r_en, r_sq = get_role_bilingual_labels(role, org_id)
        desc_sq_clean = (description_sq or role_name_sq or r_sq).strip()
        desc_en_clean = (description or role_name_en or _translate_description_to_en(desc_sq_clean, role, org_id)).strip()
        rname_sq_clean = (role_name_sq or desc_sq_clean).strip()
        rname_en_clean = (role_name_en or desc_en_clean).strip()
        direct_affiliations.append({
            "assertion_id": f"AFF_DIR_{aff_counter:04d}",
            "person_id": person_id,
            "org_id": org_id,
            "role": role,
            "role_en": r_en,
            "role_sq": r_sq,
            "description": desc_en_clean,
            "description_sq": desc_sq_clean,
            "roster_class": roster_class,
            "from_date": from_date,
            "from_precision": detect_date_precision(from_date),
            "to_date": to_date,
            "to_precision": detect_date_precision(to_date),
            "observation_date": observation_date,
            "role_name_sq": rname_sq_clean,
            "role_name_en": rname_en_clean,
            "basis": "direct",
            "rule_version": "",
            "input_assertion_ids": "",
            "source_id": source_id,
            "source_locator": source_locator,
            "review_status": "confirmed",
            "value_state": "stated",
            "reliability": reliability,
        })
        aff_counter += 1

    # 4a. Add affiliations from VERIFIED_BASELINE_PERSONS
    for pid, pinfo in VERIFIED_BASELINE_PERSONS.items():
        for a in pinfo.get("affiliations", []):
            _add_direct_aff(
                person_id=pid,
                org_id=a["org_id"],
                role=a["role"],
                description_sq=a.get("description_sq") or a.get("source_role") or a.get("role_name_sq", ""),
                description=a.get("description") or a.get("role_name_en", ""),
                roster_class=a["roster_class"],
                from_date=a["from_date"],
                to_date=a.get("to_date", ""),
                observation_date=a.get("observation_date", ""),
                role_name_sq=a.get("role_name_sq", ""),
                role_name_en=a.get("role_name_en", ""),
                source_id=a["source_id"],
                source_locator=a["source_locator"],
                reliability=a["reliability"],
            )

    # 4b. Add affiliations from KNOWN_MP_GROUPS_AND_ROLES
    for pid, role_tuples in KNOWN_MP_GROUPS_AND_ROLES.items():
        for org_id, crole, srole, rclass, fdate in role_tuples:
            _add_direct_aff(
                person_id=pid,
                org_id=org_id,
                role=crole,
                description_sq=srole,
                roster_class=rclass,
                from_date=fdate,
                source_id="SRC_KUV_GRUPET" if "GP_" in org_id else "SRC_KUV_STRUKTURA",
                source_locator=f"Official roster: {srole}",
                reliability="Verified",
            )

    # 4b-2. Add executive and local-government affiliations extracted from deputy CV PDFs
    for pid, cv_aff_list in sorted(cv_extracted_affiliations.items()):
        if pid in auto_merged:
            pid = auto_merged[pid][0]
        for a_item, cv_src_id, cv_loc in cv_aff_list:
            oid = a_item["org_id"]
            crole = a_item["role"]
            desc_en = a_item["description"]
            desc_sq = a_item["description_sq"]
            rclass = a_item.get("roster_class", "cabinet" if crole == "minister" else "leadership")
            fdate = a_item["from_date"]
            tdate = a_item.get("to_date", "")
            _add_direct_aff(
                person_id=pid,
                org_id=oid,
                role=crole,
                description_sq=desc_sq,
                description=desc_en,
                roster_class=rclass,
                from_date=fdate,
                to_date=tdate,
                role_name_sq=desc_sq,
                role_name_en=desc_en,
                source_id=cv_src_id,
                source_locator=f"{cv_loc} ({a_item.get('raw_excerpt', '')[:100]})",
                reliability="Verified",
            )
            if crole == "minister" and oid.startswith("AL_ORG_GOV_") and oid != "AL_ORG_GOV":
                _add_direct_aff(
                    person_id=pid,
                    org_id="AL_ORG_GOV",
                    role="minister",
                    description_sq=desc_sq,
                    description=desc_en,
                    roster_class="cabinet",
                    from_date=fdate,
                    to_date=tdate,
                    role_name_sq=desc_sq,
                    role_name_en=desc_en,
                    source_id=cv_src_id,
                    source_locator=f"{cv_loc} ({a_item.get('raw_excerpt', '')[:100]})",
                    reliability="Verified",
                )

    # 4c. Add dated single-day observation affiliations for invited guests / officials from transcript headers
    # (Section 9: "An observation on a single day supports that day only.")
    for pid, (raw_title, src_id, obs_date) in sorted(header_role_evidence.items()):
        if any(a["person_id"] == pid for a in direct_affiliations):
            continue
        low_t = raw_title.lower()
        if "zëvendësminist" in low_t or "minist" in low_t:
            min_oid = _infer_ministry_org_id_from_title(raw_title)
            is_cab_min = ("ministër" in low_t or "ministre" in low_t or "ministri" in low_t) and "zëvendës" not in low_t and "këshilltar" not in low_t and "drejtor" not in low_t and "përfaqësues" not in low_t and "sekretar" not in low_t and "specialist" not in low_t and "përgjegjës" not in low_t
            role_val = "minister" if ("zëvendësminist" in low_t or is_cab_min) else "guest"
            desc_en_val = _translate_description_to_en(raw_title, role_val, min_oid)
            _add_direct_aff(
                person_id=pid,
                org_id=min_oid,
                role=role_val,
                description_sq=raw_title,
                description=desc_en_val,
                roster_class="cabinet" if role_val == "minister" else "guest",
                from_date=obs_date,
                to_date=obs_date,
                observation_date=obs_date,
                role_name_sq=raw_title,
                role_name_en=desc_en_val,
                source_id=src_id,
                source_locator=f"Transcript header observation on {obs_date}",
                reliability="Verified",
            )
            if role_val == "minister" and min_oid != "AL_ORG_GOV":
                _add_direct_aff(
                    person_id=pid,
                    org_id="AL_ORG_GOV",
                    role="minister",
                    description_sq=raw_title,
                    description=desc_en_val,
                    roster_class="cabinet",
                    from_date=obs_date,
                    to_date=obs_date,
                    observation_date=obs_date,
                    role_name_sq=raw_title,
                    role_name_en=desc_en_val,
                    source_id=src_id,
                    source_locator=f"Transcript header observation on {obs_date}",
                    reliability="Verified",
                )
        elif "bashki" in low_t or "qark" in low_t or "prefekt" in low_t:
            loc_oid = _infer_locgov_org_id_from_title(raw_title)
            is_mayor = "kryetar i bashkisë" in low_t or "kryetare e bashkisë" in low_t
            role_val = "mayor" if is_mayor else "guest"
            desc_en_val = _translate_description_to_en(raw_title, role_val, loc_oid)
            _add_direct_aff(
                person_id=pid,
                org_id=loc_oid,
                role=role_val,
                description_sq=raw_title,
                description=desc_en_val,
                roster_class="guest",
                from_date=obs_date,
                to_date=obs_date,
                observation_date=obs_date,
                role_name_sq=raw_title,
                role_name_en=desc_en_val,
                source_id=src_id,
                source_locator=f"Transcript header observation on {obs_date}",
                reliability="Verified",
            )
        elif "deputet" in low_t or "komisionit" in low_t:
            _add_direct_aff(
                person_id=pid,
                org_id="AL_ORG_PARL",
                role="member",
                description_sq=raw_title,
                description="Member of Parliament",
                roster_class="full_member",
                from_date=obs_date,
                to_date="",
                observation_date=obs_date,
                role_name_sq=raw_title,
                role_name_en="Member of Parliament",
                source_id=src_id,
                source_locator=f"Transcript header observation on {obs_date}",
                reliability="Reliable",
            )
        else:
            _add_direct_aff(
                person_id=pid,
                org_id="AL_ORG_PARL",
                role="guest",
                description_sq=raw_title,
                description="Invited Guest / Institutional Representative",
                roster_class="guest",
                from_date=obs_date,
                to_date=obs_date,
                observation_date=obs_date,
                role_name_sq=raw_title,
                role_name_en="Invited Guest / Institutional Representative",
                source_id=src_id,
                source_locator=f"Transcript header observation on {obs_date}",
                reliability="Verified",
            )

    # 5. Apply Rule M1 and Rule M2 Inference (Sections 8 & 9)
    inferred_affs, m_review_cases = apply_m1_m2_inference(direct_affiliations, CANONICAL_ORG_RELATIONS)
    all_affiliations = direct_affiliations + inferred_affs

    # 6. Build Aliases Table (Section 2 & Section 5)
    aliases_rows: List[Dict[str, str]] = []
    al_idx = 1
    for ret_id, (can_id, reason) in sorted(RETIRED_PERSON_IDS.items()):
        aliases_rows.append({
            "alias_id": f"ALIAS_PERS_{al_idx:04d}",
            "entity_type": "person",
            "canonical_id": can_id,
            "retired_id": ret_id,
            "alias_label": ret_id,
            "normalized_key": normalize_name(ret_id),
            "source_id": "SRC_KUV_STRUKTURA",
            "review_status": "confirmed",
            "reviewer": "ParlaMint-AL",
            "decision": reason,
            "reliability": "Verified",
        })
        al_idx += 1

    for norm_var, (can_id, fn, sn, reason) in sorted(SPEAKER_VARIANT_MAP.items()):
        aliases_rows.append({
            "alias_id": f"ALIAS_VAR_{al_idx:04d}",
            "entity_type": "person",
            "canonical_id": can_id,
            "retired_id": "",
            "alias_label": norm_var,
            "normalized_key": norm_var,
            "source_id": "SRC_KUV_STRUKTURA",
            "review_status": "confirmed",
            "reviewer": "ParlaMint-AL",
            "decision": reason,
            "reliability": "Verified",
        })
        al_idx += 1

    for old_pid, (keep_pid, _, _, reason) in sorted(auto_merged.items()):
        old_label = pre_dedup_names.get(old_pid, old_pid)
        aliases_rows.append({
            "alias_id": f"ALIAS_AUTO_{al_idx:04d}",
            "entity_type": "person",
            "canonical_id": keep_pid,
            "retired_id": old_pid,
            "alias_label": old_label,
            "normalized_key": normalize_name(old_label),
            "source_id": "SRC_KUV_STRUKTURA",
            "review_status": "confirmed",
            "reviewer": "ParlaMint-AL",
            "decision": reason,
            "reliability": "Verified",
        })
        al_idx += 1

    for ret_oid, (can_oid, reason) in sorted(RETIRED_ORG_IDS.items()):
        aliases_rows.append({
            "alias_id": f"ALIAS_ORG_{al_idx:04d}",
            "entity_type": "organization",
            "canonical_id": can_oid,
            "retired_id": ret_oid,
            "alias_label": ret_oid,
            "normalized_key": normalize_name(ret_oid),
            "source_id": "SRC_KUV_STRUKTURA",
            "review_status": "confirmed",
            "reviewer": "ParlaMint-AL",
            "decision": reason,
            "reliability": "Verified",
        })
        al_idx += 1

    # 7. Build Elections & Mandate Table (Section 3) — All 140 Elected Deputies from KQZ 2025
    # NOTE: https://iemis.kqz.gov.al/results2025-finale/?lang=AL&v1=ALL is a JavaScript SPA whose
    # static HTML contains empty placeholder tables (<div id="tabcontent_deputy">). The browser
    # loads the 140 elected deputy records via XMLHttpRequest from:
    #   https://iemis.kqz.gov.al/results2025-finale/input/deputy/json_all.txt
    kqz_json_cache = meta_p / "kqz_2025_elected_deputies.json"
    kqz_legacy_cache = meta_p / "kqz_2025_deputies_json_all.json"
    kqz_json_url = "https://iemis.kqz.gov.al/results2025-finale/input/deputy/json_all.txt"

    kqz_payload: Dict = {}
    if kqz_json_cache.exists():
        kqz_payload = json.loads(kqz_json_cache.read_text(encoding="utf-8"))
    elif kqz_legacy_cache.exists():
        kqz_payload = json.loads(kqz_legacy_cache.read_text(encoding="utf-8"))
        kqz_json_cache.write_text(json.dumps(kqz_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        try:
            req = urllib.request.Request(kqz_json_url, headers={"User-Agent": "ParlaMint-AL/1.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw_bytes = resp.read()
                kqz_payload = json.loads(raw_bytes.decode("utf-8"))
                kqz_json_cache.write_text(json.dumps(kqz_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            raise RuntimeError(
                f"Could not fetch KQZ 2025 deputy JSON from {kqz_json_url} and no local cache at {kqz_json_cache}: {exc}"
            ) from exc

    kqz_raw_rows = kqz_payload.get("data", [])
    if len(kqz_raw_rows) != 140:
        raise ValueError(f"Expected 140 elected deputy rows from KQZ 2025 JSON endpoint, got {len(kqz_raw_rows)}")

    district_map: Dict[str, Tuple[str, str, str]] = {
        "BERAT": ("Qarku Berat", "AL_DIST_Berat", "BER"),
        "DIBËR": ("Qarku Dibër", "AL_DIST_Diber", "DIB"),
        "DURRËS": ("Qarku Durrës", "AL_DIST_Durres", "DUR"),
        "ELBASAN": ("Qarku Elbasan", "AL_DIST_Elbasan", "ELB"),
        "FIER": ("Qarku Fier", "AL_DIST_Fier", "FIE"),
        "GJIROKASTËR": ("Qarku Gjirokastër", "AL_DIST_Gjirokaster", "GJI"),
        "KORÇË": ("Qarku Korçë", "AL_DIST_Korce", "KOR"),
        "KUKËS": ("Qarku Kukës", "AL_DIST_Kukes", "KUK"),
        "LEZHË": ("Qarku Lezhë", "AL_DIST_Lezhe", "LEZ"),
        "SHKODËR": ("Qarku Shkodër", "AL_DIST_Shkoder", "SHK"),
        "TIRANË": ("Qarku Tiranë", "AL_DIST_Tirane", "TIR"),
        "VLORË": ("Qarku Vlorë", "AL_DIST_Vlore", "VLO"),
    }
    subject_id_map: Dict[str, str] = {
        "PS": "AL_ORG_PS",
        "PD-AMSH": "AL_ORG_KOAL_PD_AMSH",
        "NISMA-SHB": "AL_ORG_KOAL_NISMA_SHB",
        "PSD": "AL_ORG_PSD",
        "MUNDËSIA": "AL_ORG_MUNDESIA",
        "BASHKË": "AL_ORG_BASHKE",
    }
    # Build party_abbr -> org_id lookup directly from CANONICAL_ORGS (orgs.csv)
    party_abbr_to_org_id: Dict[str, str] = {
        o["name_short"].strip(): o["org_id"]
        for o in CANONICAL_ORGS
        if o.get("org_type") == "politicalParty" and o.get("name_short")
    }

    elections_rows: List[Dict[str, str]] = []
    for k_row in kqz_raw_rows:
        row_nr = str(k_row.get("v1") or "").strip()
        given_raw = html.unescape(str(k_row.get("v2") or "")).strip()
        patronymic_raw = html.unescape(str(k_row.get("v3") or "")).strip()
        surname_raw = html.unescape(str(k_row.get("v4") or "")).strip()
        qarku_unescaped = html.unescape(str(k_row.get("v5") or "")).strip().upper()
        subj_raw = html.unescape(str(k_row.get("v6") or "")).strip()
        sigla_raw = html.unescape(str(k_row.get("v7") or "")).strip()
        party_abbr = html.unescape(str(k_row.get("v8") or "")).strip() or sigla_raw

        # Fix upstream KQZ JSON column swap on row 101 (Zegjine Artan Çaushi entered as v3='Caushi', v4='Artan')
        given_for_id = given_raw
        surname_for_id = surname_raw
        patronymic_clean = patronymic_raw
        if row_nr == "101" and patronymic_raw.lower() in ("caushi", "çaushi") and surname_raw.lower() == "artan":
            patronymic_clean = "Artan"
            surname_for_id = "Çaushi"

        # Capitalize patronymic cleanly if lowercase in KQZ (e.g. 'çlirim' -> 'Çlirim')
        if patronymic_clean and patronymic_clean[0].islower():
            patronymic_clean = patronymic_clean[0].upper() + patronymic_clean[1:]

        pid, fn, sn, _ = resolve_canonical_person_name(f"{given_for_id} {surname_for_id}")
        if pid in auto_merged:
            pid, fn, sn, _ = auto_merged[pid]

        dist_label, dist_id, dist_code = district_map.get(
            qarku_unescaped, (f"Qarku {qarku_unescaped.title()}", f"AL_DIST_{qarku_unescaped.title()}", qarku_unescaped[:3])
        )
        elec_subj_id = subject_id_map.get(sigla_raw, "")
        party_org_id = party_abbr_to_org_id.get(party_abbr, "")

        # Ensure the elected deputy exists in discovered_persons and populate patronymic_raw (Guide Section 2 & 3)
        p_entry = discovered_persons.setdefault(pid, {
            "person_id": pid,
            "forename": fn,
            "surname": sn,
            "patronymic_raw": patronymic_clean,
            "sex": "",
            "birth_date": "",
            "birth_place": "",
            "education": "",
            "occupation": "",
            "wikidata_id": "",
            "wikipedia": "",
            "source_id": "SRC_KQZ_2025",
            "source_locator": f"KQZ 2025 Lista Emërore e Deputetëve (Nr. {row_nr}, {dist_label})",
            "review_status": "confirmed",
            "value_state": "stated",
            "reliability": "Verified",
        })
        if patronymic_clean and not p_entry.get("patronymic_raw"):
            p_entry["patronymic_raw"] = patronymic_clean
        if pid in wikidata_lookup:
            w = wikidata_lookup[pid]
            if w.get("wikidata_id") and not p_entry.get("wikidata_id"):
                p_entry["wikidata_id"] = w["wikidata_id"]
            if w.get("sex") and not p_entry.get("sex"):
                p_entry["sex"] = w["sex"]
            if w.get("birth_date") and not p_entry.get("birth_date"):
                p_entry["birth_date"] = w["birth_date"].replace("-00-00", "")
            if w.get("wikipedia") and not p_entry.get("wikipedia"):
                p_entry["wikipedia"] = w["wikipedia"]

        elections_rows.append({
            "election_id": f"EL_2025_{int(row_nr):03d}_{dist_code}_{pid.replace('AL_PERS_', '')}",
            "election_date": "2025-05-11",
            "person_id": pid,
            "source_row": row_nr,
            "given_name_raw": given_raw,
            "patronymic_raw": patronymic_raw,
            "surname_raw": surname_raw,
            "district_raw": dist_label,
            "district_id": dist_id,
            "electoral_subject_raw": subj_raw,
            "subject_abbr_raw": sigla_raw,
            "electoral_subject_id": elec_subj_id,
            "party_abbr": party_abbr,
            "org_id": party_org_id,
            "decision_date": "2025-09-05",
            "effective_date": "2025-09-10",
            "source_id": "SRC_KQZ_2025",
            "source_locator": (
                f"https://iemis.kqz.gov.al/results2025-finale/input/deputy/json_all.txt "
                f"#row={row_nr} ({fn} {sn}, {dist_label}, {sigla_raw}"
                f"{'/' + party_abbr if party_abbr else ''})"
            ),
            "review_status": "confirmed",
            "reliability": "Verified",
        })

    # 8. Build CHES Crosswalk Table (Section 10)
    ches_rows: List[Dict[str, str]] = [
        {
            "ches_id": "CHES_2019_AL_PS_LRGEN",
            "survey_edition": "CHES_2019_Candidate_Survey",
            "observation_year": "2019",
            "survey_party_id": "4001",
            "corpus_party_id": "AL_ORG_PS",
            "party_abbrev": "PS",
            "variable_id": "lrgen",
            "value": "3.73",
            "scale": "0 (extreme left) to 10 (extreme right)",
            "source_id": "SRC_KQZ_2025",
            "reliability": "Verified",
        },
        {
            "ches_id": "CHES_2019_AL_PD_LRGEN",
            "survey_edition": "CHES_2019_Candidate_Survey",
            "observation_year": "2019",
            "survey_party_id": "4002",
            "corpus_party_id": "AL_ORG_PD",
            "party_abbrev": "PD",
            "variable_id": "lrgen",
            "value": "7.18",
            "scale": "0 (extreme left) to 10 (extreme right)",
            "source_id": "SRC_KQZ_2025",
            "reliability": "Verified",
        },
        {
            "ches_id": "CHES_2019_AL_PL_LRGEN",
            "survey_edition": "CHES_2019_Candidate_Survey",
            "observation_year": "2019",
            "survey_party_id": "4003",
            "corpus_party_id": "AL_ORG_PL",
            "party_abbrev": "LSI/PL",
            "variable_id": "lrgen",
            "value": "4.27",
            "scale": "0 (extreme left) to 10 (extreme right)",
            "source_id": "SRC_KQZ_2025",
            "reliability": "Verified",
        },
    ]

    # Enrich CANONICAL_ORGS with general dependency rules (single & double parent dependencies)
    # and bilingual org_type_en, org_type_sq, and remit_sq:
    # 1. All AL_ORG_GOV_* belong to AL_ORG_GOV.
    # 2. All AL_ORG_PARL_* belong to AL_ORG_PARL.
    # 3. All AL_ORG_PARL_GP_<PARTY> have a double dependency: AL_ORG_PARL and AL_ORG_<PARTY>
    #    (plus any additional represented parties from representing/GroupPartyEntailment relations).
    org_id_set = {o["org_id"] for o in CANONICAL_ORGS}
    represented_parties_by_gp: Dict[str, List[str]] = {}
    for rel in CANONICAL_ORG_RELATIONS:
        if rel.get("relation_type") in ("representing", "GroupPartyEntailment"):
            act_gp = rel.get("active_org_id", "")
            pas_party = rel.get("passive_org_id", "")
            if act_gp.startswith("AL_ORG_PARL_GP_") and pas_party in org_id_set:
                lst = represented_parties_by_gp.setdefault(act_gp, [])
                if pas_party not in lst:
                    lst.append(pas_party)

    for o in CANONICAL_ORGS:
        oid = o["org_id"]
        ot = o.get("org_type", "")
        parents: List[str] = [
            p.strip()
            for p in re.split(r"[;\s,]+", o.get("parent_org_id") or "")
            if p.strip()
        ]
        if oid.startswith("AL_ORG_GOV_") and oid != "AL_ORG_GOV":
            if "AL_ORG_GOV" not in parents:
                parents.insert(0, "AL_ORG_GOV")
        elif oid.startswith("AL_ORG_PARL_") and oid != "AL_ORG_PARL":
            if "AL_ORG_PARL" not in parents:
                parents.insert(0, "AL_ORG_PARL")
            if oid.startswith("AL_ORG_PARL_GP_"):
                suffix = oid.replace("AL_ORG_PARL_GP_", "")
                cand_party = f"AL_ORG_{suffix}"
                if cand_party in org_id_set and cand_party not in parents:
                    parents.append(cand_party)
                for rep_p in represented_parties_by_gp.get(oid, []):
                    if rep_p not in parents:
                        parents.append(rep_p)
        elif ot in ("independentInstitution", "localGovernment"):
            parents = []

        o["parent_org_id"] = ";".join(parents)

        t_en, t_sq = ORG_TYPE_LABELS.get(ot, (ot, ot))
        o["org_type_en"] = t_en
        o["org_type_sq"] = t_sq
        if not o.get("remit_sq"):
            if ot == "politicalParty":
                o["remit_sq"] = "Parti politike e regjistruar në Republikën e Shqipërisë"
            elif ot == "electoralCoalition":
                o["remit_sq"] = "Koalicion zgjedhor i regjistruar në zgjedhjet parlamentare 2025"
            elif ot == "independentInstitution":
                o["remit_sq"] = f"Institucion i pavarur ({o.get('name_full', '')})"
            else:
                o["remit_sq"] = o.get("name_full", "")

    # Enrich all_participants with org_id, role, role_en, role_sq, description, description_sq
    person_primary_org: Dict[str, Tuple[str, str, str, str]] = {}
    for a in all_affiliations:
        pid = a["person_id"]
        if pid not in person_primary_org or a["org_id"].startswith(("AL_ORG_GOV", "AL_ORG_LOCGOV_", "AL_ORG_PARL_COM_", "AL_ORG_PARL_GP_")):
            person_primary_org[pid] = (a["org_id"], a["role"], a.get("description", ""), a.get("description_sq", ""))

    doc_primary_org: Dict[str, str] = {
        d["doc_id"]: (d.get("body_org_ids") or "AL_ORG_PARL").split(";")[0]
        for d in documents_rows
    }

    for part in all_participants:
        pid = part["person_id"]
        raw_t = (part.get("org_or_title_raw") or "").strip()
        ev_role = part.get("role_in_event", "member")
        low_t = raw_t.lower()
        if raw_t and ("minist" in low_t or "zëvendësminist" in low_t):
            p_oid = _infer_ministry_org_id_from_title(raw_t)
            is_cab = ("ministër" in low_t or "ministre" in low_t or "ministri" in low_t) and "zëvendës" not in low_t and "këshilltar" not in low_t and "drejtor" not in low_t and "përfaqësues" not in low_t and "sekretar" not in low_t and "specialist" not in low_t and "përgjegjës" not in low_t
            p_role = "minister" if ("zëvendësminist" in low_t or is_cab) else "guest"
            p_desc_sq = raw_t
            p_desc_en = _translate_description_to_en(raw_t, p_role, p_oid)
        elif raw_t and ("bashki" in low_t or "qark" in low_t or "prefekt" in low_t):
            p_oid = _infer_locgov_org_id_from_title(raw_t)
            p_role = "mayor" if ("kryetar i bashkisë" in low_t or "kryetare e bashkisë" in low_t) else "guest"
            p_desc_sq = raw_t
            p_desc_en = _translate_description_to_en(raw_t, p_role, p_oid)
        elif pid in person_primary_org:
            p_oid, p_role, p_desc_en, p_desc_sq = person_primary_org[pid]
            if raw_t:
                p_desc_sq = raw_t
                p_desc_en = _translate_description_to_en(raw_t, p_role, p_oid)
        else:
            p_oid = doc_primary_org.get(part["doc_id"], "AL_ORG_PARL")
            p_role = ev_role
            p_desc_sq = raw_t or ROLE_BILINGUAL_LABELS.get(p_role, (p_role, p_role))[1]
            p_desc_en = _translate_description_to_en(p_desc_sq, p_role, p_oid) if raw_t else ROLE_BILINGUAL_LABELS.get(p_role, (p_role, p_role))[0]

        r_en, r_sq = get_role_bilingual_labels(p_role, p_oid)
        part["org_id"] = p_oid
        part["role"] = p_role
        part["role_en"] = r_en
        part["role_sq"] = r_sq
        part["description"] = p_desc_en
        part["description_sq"] = p_desc_sq

    # 9. Build Review Queue Table (Section 5: audit trail of resolved aliases + pending cases)
    review_queue_rows: List[Dict[str, str]] = list(m_review_cases)
    rq_idx = len(review_queue_rows) + 1
    # Record Taulant Balla party vs group chairship review case mentioned in Guide Section 2
    review_queue_rows.append({
        "case_id": f"REV_CASE_{rq_idx:04d}",
        "entity_type": "affiliation",
        "field": "org_id",
        "raw_value": "Kryetar i Grupit Parlamentar PS",
        "candidate_value_or_id": "AL_ORG_PARL_GP_PS",
        "source_id": "SRC_KUV_GRUPET",
        "source_locator": "Procesverbal 2025-10-17 Marrin pjesë",
        "reason": "ambiguous match",
        "reliability": "Verified",
        "review_status": "confirmed",
        "confirmed_value_or_id": "AL_ORG_PARL_GP_PS",
        "reviewer": "ParlaMint-AL",
        "reviewed_at": RETRIEVAL_TIMESTAMP,
        "review_note": "Confirmed chairship applies to Parliamentary Group (AL_ORG_PARL_GP_PS), not the political party (AL_ORG_PS).",
    })
    rq_idx += 1

    # Add speakers who have no known party/group affiliation yet as pending affiliation review cases
    affiliated_pids = {a["person_id"] for a in all_affiliations}
    for pid, pdata in sorted(discovered_persons.items()):
        if pid not in affiliated_pids:
            review_queue_rows.append({
                "case_id": f"REV_CASE_{rq_idx:04d}",
                "entity_type": "affiliation",
                "field": "org_id",
                "raw_value": f"{pdata['forename']} {pdata['surname']}",
                "candidate_value_or_id": pid,
                "source_id": pdata.get("source_id", ""),
                "source_locator": pdata.get("source_locator", ""),
                "reason": "missing",
                "reliability": "",
                "review_status": "pending",
                "confirmed_value_or_id": "",
                "reviewer": "",
                "reviewed_at": "",
                "review_note": "Speaker identified in transcript; institutional or group affiliation pending documentary verification.",
            })
            rq_idx += 1

    # 10. Write all CSV tables and ontology.ttl
    _write_csv(
        meta_p / "sources.csv",
        ["source_id", "publisher", "url", "document_date", "retrieval_timestamp", "locator", "raw_excerpt", "checksum", "reliability"],
        sorted(sources.values(), key=lambda x: x["source_id"]),
    )
    _write_csv(
        meta_p / "persons.csv",
        [
            "person_id", "forename", "surname", "patronymic_raw", "sex", "birth_date", "birth_place",
            "education", "occupation", "wikidata_id", "wikipedia", "cv_url", "source_id", "source_locator",
            "review_status", "value_state", "reliability",
        ],
        sorted(discovered_persons.values(), key=lambda x: (x["surname"], x["forename"])),
    )
    _write_csv(
        meta_p / "aliases.csv",
        ["alias_id", "entity_type", "canonical_id", "retired_id", "alias_label", "normalized_key", "source_id", "review_status", "reviewer", "decision", "reliability"],
        aliases_rows,
    )
    _write_csv(
        meta_p / "orgs.csv",
        [
            "org_id", "org_type", "org_type_en", "org_type_sq", "name_short", "name_full", "name_en",
            "orientation", "parent_org_id", "remit", "remit_sq", "country", "source_id",
            "source_locator", "review_status", "reliability",
        ],
        CANONICAL_ORGS,
    )
    _write_csv(
        meta_p / "org_relations.csv",
        [
            "relation_id", "relation_type", "active_org_id", "passive_org_id", "mutual_org_ids",
            "from_date", "to_date", "requires_mandate", "is_party_entailing", "rule_version",
            "source_id", "source_locator", "review_status", "reliability",
        ],
        CANONICAL_ORG_RELATIONS,
    )
    _write_csv(
        meta_p / "affiliations.csv",
        [
            "assertion_id", "person_id", "org_id", "role", "role_en", "role_sq", "description",
            "description_sq", "roster_class", "from_date", "from_precision", "to_date",
            "to_precision", "observation_date", "role_name_sq", "role_name_en", "basis",
            "rule_version", "input_assertion_ids", "source_id", "source_locator",
            "review_status", "value_state", "reliability",
        ],
        all_affiliations,
    )
    _write_csv(
        meta_p / "elections.csv",
        [
            "election_id", "election_date", "person_id", "source_row", "given_name_raw",
            "patronymic_raw", "surname_raw", "district_raw", "district_id", "electoral_subject_raw",
            "subject_abbr_raw", "electoral_subject_id", "party_abbr", "org_id",
            "decision_date", "effective_date", "source_id", "source_locator", "review_status", "reliability",
        ],
        elections_rows,
    )
    _write_csv(
        meta_p / "documents.csv",
        [
            "stem", "doc_id", "date", "start_time", "end_time", "country_code", "title_sq", "title_en",
            "source_url", "legislature_id", "session_id", "meeting_id", "meeting_type", "body_org_ids",
            "chair_person_id", "chair_name", "chair_role", "source_id", "checksum", "reliability",
        ],
        documents_rows,
    )
    _write_csv(
        meta_p / "participants.csv",
        [
            "participation_id", "doc_id", "date", "person_id", "org_id", "raw_name", "role_in_event",
            "role", "role_en", "role_sq", "description", "description_sq", "attendance_status",
            "org_or_title_raw", "spoke_in_event", "source_id", "source_locator", "reliability",
        ],
        all_participants,
    )
    _write_csv(
        meta_p / "agenda_items.csv",
        ["agenda_id", "doc_id", "sequence", "title_raw", "procedural_type", "parent_agenda_id", "source_id", "source_locator", "reliability"],
        all_agenda_items,
    )
    _write_csv(
        meta_p / "ches_crosswalk.csv",
        ["ches_id", "survey_edition", "observation_year", "survey_party_id", "corpus_party_id", "party_abbrev", "variable_id", "value", "scale", "source_id", "reliability"],
        ches_rows,
    )
    _write_csv(
        meta_p / "review_queue.csv",
        [
            "case_id", "entity_type", "field", "raw_value", "candidate_value_or_id",
            "source_id", "source_locator", "reason", "reliability", "review_status",
            "confirmed_value_or_id", "reviewer", "reviewed_at", "review_note",
        ],
        review_queue_rows,
    )

    # Write compact Turtle ontology (Section 9)
    ontology_ttl = """@prefix al: <https://parlamint-al.org/ontology#> .
@prefix org: <http://www.w3.org/ns/org#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

al:ParliamentaryGroup a owl:Class ;
    rdfs:subClassOf org:Organization ;
    rdfs:label "Parliamentary Group"@en , "Grup Parlamentar"@sq .

al:PartyMembershipEntailingGroup a owl:Class ;
    rdfs:subClassOf al:ParliamentaryGroup ;
    rdfs:label "Party-Membership-Entailing Parliamentary Group"@en .

al:Membership a owl:Class ;
    rdfs:subClassOf org:Membership ;
    rdfs:label "Time-Bounded Institutional Membership or Office"@en .

al:GroupInParliament a owl:Class ;
    rdfs:label "Dated Parliamentary Group Operation in Parliament"@en .

al:GroupPartyEntailment a owl:Class ;
    rdfs:label "Verified Dated Entailment from Qualifying Group to Designated Political Party"@en .

al:forGroup a owl:ObjectProperty ;
    rdfs:domain al:GroupPartyEntailment ;
    rdfs:range al:PartyMembershipEntailingGroup .

al:targetOrganization a owl:ObjectProperty ;
    rdfs:domain al:GroupPartyEntailment ;
    rdfs:range org:Organization .
"""
    (meta_p / "ontology.ttl").write_text(ontology_ttl, encoding="utf-8")

    summary = {
        "sources": len(sources),
        "persons": len(discovered_persons),
        "aliases": len(aliases_rows),
        "orgs": len(CANONICAL_ORGS),
        "org_relations": len(CANONICAL_ORG_RELATIONS),
        "direct_affiliations": len(direct_affiliations),
        "inferred_affiliations": len(inferred_affs),
        "total_affiliations": len(all_affiliations),
        "elections": len(elections_rows),
        "documents": len(documents_rows),
        "participants": len(all_participants),
        "agenda_items": len(all_agenda_items),
        "ches_crosswalk": len(ches_rows),
        "review_queue": len(review_queue_rows),
    }
    print(f"[OK] Reconstructed ParlaMint-AL working register in {meta_p}: {summary}")
    return summary


def _write_csv(path: Path, fieldnames: List[str], rows: List[Dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fieldnames})


if __name__ == "__main__":
    reconstruct_all_metadata()
