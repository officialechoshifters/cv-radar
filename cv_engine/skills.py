"""Skill taxonomy engine — the "Collector" backend.

Reads the recruiter's skill catalogue (``Skills.xlsx``) and turns it into a
structured taxonomy of 9 skill areas:

    Industry · Function · Issue · Education · International Experience ·
    Languages · Experience years · Experience Type · Soft Skills

Then, for EVERY CV in the pool, it extracts what that CV shows in each area
(deterministic keyword + profile matching, no LLM calls — fast enough to run
over hundreds of CVs), and grades the pool **on a bell curve per area**: each
candidate's raw value is mapped through van der Waerden normal scores, so the
pool's scores per area follow a bell shape (most candidates in the middle,
few at the extremes).

The *collector* takes a recruiter brief split into general idea + essential /
important / nice-to-have requirements. Each requirement is cross-referenced
against every skill type (the taxonomy entries its words mention are found
automatically), pinned to a primary area, and every candidate gets a verdict
(score 0-100 + met) computed from the area's bell-curve score, adjusted for
any min / max marker the recruiter wrote:

- **min** (e.g. "min 10 years", "at least B2"): below the minimum -> 0 (hard
  disqualify); at/above -> bell score, floored at 50 (passing the bar is a
  pass).
- **max** (e.g. "max 5 years", "no more than C1"): exceeding the maximum is
  fine (still 100) — same convention as the LLM scorer; within the ceiling ->
  bell score, scaled by how close the value is to the ceiling.
- neither: bell score.

Ranking follows the project rule: one more **essential** beats everything
below it; then important = 3 pts, nice-to-have = 1 pt; ties broken by the
average bell score across all requirements.
"""

from __future__ import annotations

import json
import math
import re
import time
import unicodedata
from functools import lru_cache
from pathlib import Path
from statistics import mean, pstdev

from . import config
from .scoring import _LANG_TERMS

SKILLS_FILE = config.PROJECT_ROOT / "Skills.xlsx"
CANDIDATE_SKILLS_FILE = config.DATA_DIR / "candidate_skills.json"
POOL_SCORES_FILE = config.DATA_DIR / "pool_scores.json"
COLLECTOR_RESULTS_FILE = config.DATA_DIR / "collector_results.json"

# Canonical order of the 9 skill areas (matches the sheet order in Skills.xlsx).
AREAS = ["Industry", "Function", "Issue", "Education", "International",
         "Languages", "Years", "Type", "Soft"]

LEVELS = ("essential", "important", "nice_to_have")


# ---------------------------------------------------------------------------
# Text normalisation
# ---------------------------------------------------------------------------
def _norm(s):
    """Lowercase, strip accents, collapse whitespace (keeps punctuation)."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", s.lower()).strip()


def _rx(phrase):
    """Word-boundary regex for a phrase, e.g. 'cost cutting' -> \\bcost\\s+cutting\\b."""
    return re.compile(r"\b" + re.escape(phrase).replace(r"\ ", r"\s+") + r"\b")


# ---------------------------------------------------------------------------
# Taxonomy loading
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def load_skills(path=None):
    """Parse Skills.xlsx into {area: {"title", "entries": [...]}}.

    Each entry: {"id", "label", "level" (1..3), "parent" (id or None),
    "aliases" (searchable phrases)}. Hierarchy is kept for Industry/Function
    (coded sheets); the other sheets are flat lists.
    """
    import openpyxl
    path = Path(path or SKILLS_FILE)
    wb = openpyxl.load_workbook(str(path), data_only=True)

    def rows(sheet):
        out = []
        for row in wb[sheet].iter_rows(values_only=True):
            vals = [c for c in row if c is not None and str(c).strip() != ""]
            if vals:
                out.append(str(vals[0]).strip())
        return out

    # ---- Industry / Function: "code label" rows with hierarchy ----
    def coded(sheet, cat_level, mod1, mod2):
        entries = []
        by_code = {}
        for v in rows(sheet)[1:]:
            m = re.match(r"^(\d+)\s+(.*)$", v)
            if not m:
                continue
            code, label = int(m.group(1)), m.group(2).strip()
            if code % mod1 == 0:
                level = 1
            elif code % mod2 == 0:
                level = 2
            else:
                level = 3
            entry = {"id": str(code), "label": label, "level": level,
                     "parent": None, "aliases": [label]}
            entries.append(entry)
            by_code[code] = entry
        # wire parents: level 3 -> level 2 (code//10*10) -> level 1 (code//100*100)
        for e in entries:
            code = int(e["id"])
            if e["level"] == 2:
                e["parent"] = by_code.get((code // mod1) * mod1, {}).get("id")
            elif e["level"] == 3:
                e["parent"] = by_code.get((code // mod2) * mod2, {}).get("id")
        return entries

    industry = coded("Industry", 100, 100, 10)
    function = coded("Function", 100, 100, 10)

    # ---- flat sheets ----
    def flat(sheet, skip_headers=1):
        return [{"id": v, "label": v, "level": 1, "parent": None, "aliases": [v]}
                for v in rows(sheet)[skip_headers:]]

    issue_raw = rows("Issue")[1:]
    issue = []
    for v in issue_raw:
        if v.isupper() and len(v) > 3:  # category banner (e.g. "PERFORMANCE IMPROVEMENT")
            continue
        issue.append({"id": v, "label": v, "level": 1, "parent": None, "aliases": [v]})

    education = flat("Education")
    international = flat("International Experience")
    types = flat("Experience Type")
    soft = flat("Soft Skills")

    # ---- Experience years: "< 5 years" / "> 20 - < 25 years" / "25+ years" ----
    years = []
    for v in rows("Experience years")[1:]:
        m = re.match(r"^(<|>)\s*(\d+)(?:\s*-\s*<\s*(\d+))?.*$", v)
        if not m:
            continue
        op, first, second = m.group(1), int(m.group(2)), m.group(3)
        if op == "<":
            lo, hi = 0, first
        elif second:
            lo, hi = first, int(second)
        else:
            lo, hi = first, first + 100
        years.append({"id": v, "label": v, "level": 1, "parent": None,
                      "aliases": [v], "lo": lo, "hi": hi})

    # ---- Languages: "English", "English Basic", "English Fluent", ... ----
    languages = []
    for v in rows("Languages")[1:]:
        m = re.match(r"^(.*?)\s+(Basic|Fluent|Proficient)$", v)
        base = m.group(1) if m else v
        lvl = m.group(2).lower() if m else "spoken"
        languages.append({"id": v, "label": v, "base": base, "level_word": lvl,
                          "level": 1, "parent": None, "aliases": [v]})

    return {
        "Industry": {"title": "Industry", "entries": industry},
        "Function": {"title": "Function", "entries": function},
        "Issue": {"title": "Issue", "entries": issue},
        "Education": {"title": "Education", "entries": education},
        "International": {"title": "International experience", "entries": international},
        "Languages": {"title": "Languages", "entries": languages},
        "Years": {"title": "Experience years", "entries": years},
        "Type": {"title": "Experience type", "entries": types},
        "Soft": {"title": "Soft skills", "entries": soft},
    }


def area_entries(area):
    return load_skills().get(area, {}).get("entries", [])


# ---------------------------------------------------------------------------
# Synonym maps (EN / IT / FR / DE / ES) -> canonical taxonomy label
# ---------------------------------------------------------------------------
# industry: common Italian/French/German terms -> canonical leaf label
INDUSTRY_SYNONYMS = {
    "food": "3000 FOOD", "alimentare": "3000 FOOD", "alimentari": "3000 FOOD",
    "alimentazione": "3000 FOOD", "food & beverage": "3010 Processed food & soft drinks",
    "food and beverage": "3010 Processed food & soft drinks", "f&b": "3010 Processed food & soft drinks",
    "frozen": "3012 Frozen foods", "surge\u0301lati": "3012 Frozen foods", "surgelati": "3012 Frozen foods",
    "wine": "3023 Wines", "vino": "3023 Wines", "vini": "3023 Wines",
    "beer": "3022 Beers", "birra": "3022 Beers", "birre": "3022 Beers",
    "spirits": "3021 Distilled spirits", "liquori": "3021 Distilled spirits",
    "soft drink": "3010 Processed food & soft drinks", "beverage": "3010 Processed food & soft drinks",
    "bevande": "3010 Processed food & soft drinks", "confectionery": "3011 Oil & fat",
    "dairy": "3010 Processed food & soft drinks", "latte": "3010 Processed food & soft drinks",
    "pasta": "3016 Canned food/dry products/long life", "pet food": "3040 Pet foods",
    "fashion": "3121 Fashion accessories", "moda": "3121 Fashion accessories",
    "clothing": "3120 Clothing", "abbigliamento": "3120 Clothing", "apparel": "3120 Clothing",
    "textile": "3110 Textiles", "tessile": "3110 Textiles", "tessili": "3110 Textiles",
    "knitwear": "3111 Hosiery/underwear/wool", "hosiery": "3111 Hosiery/underwear/wool",
    "lingerie": "3111 Hosiery/underwear/wool", "underwear": "3111 Hosiery/underwear/wool",
    "footwear": "3151 Footwear", "calzature": "3151 Footwear", "shoes": "3151 Footwear",
    "leather": "3152 Leatherwear & fur products", "pelle": "3152 Leatherwear & fur products",
    "furniture": "3132 Furniture", "arredamento": "3132 Furniture", "mobilificio": "3132 Furniture",
    "luxury": "3160 Luxury goods (incl jewellery/watches)", "lusso": "3160 Luxury goods (incl jewellery/watches)",
    "jewellery": "3160 Luxury goods (incl jewellery/watches)", "jewelry": "3160 Luxury goods (incl jewellery/watches)",
    "watches": "3160 Luxury goods (incl jewellery/watches)", "orologi": "3160 Luxury goods (incl jewellery/watches)",
    "white goods": "3140 White goods, domestic appliances", "elettrodomestici": "3140 White goods, domestic appliances",
    "household": "3100 TEXTILES & HOUSEHOLD GOODS", "carpets": "3130 Carpets & furniture",
    "toys": "3170 Leisure goods & toys", "giocattoli": "3170 Leisure goods & toys",
    "packaging": "3300 PACKAGING", "imballaggio": "3300 PACKAGING", "imballaggi": "3300 PACKAGING",
    "plastic": "3520 Plastics", "plastica": "3520 Plastics", "plastics": "3520 Plastics",
    "rubber": "3521 Rubber/elastomer", "gomma": "3521 Rubber/elastomer",
    "chemical": "3500 CHEMICALS", "chimica": "3500 CHEMICALS", "chimico": "3500 CHEMICALS", "chemicals": "3500 CHEMICALS",
    "petrochemical": "3510 Oil processing & petrochemical", "petrolchimica": "3510 Oil processing & petrochemical",
    "paint": "3530 Paints & other coatings", "vernici": "3530 Paints & other coatings", "coatings": "3530 Paints & other coatings",
    "pharma": "3580 Pharmacy", "pharmaceutical": "3580 Pharmacy", "farmaceutica": "3580 Pharmacy",
    "farmaceutico": "3580 Pharmacy", "farmaco": "3580 Pharmacy", "drug": "3580 Pharmacy",
    "cosmetic": "3571 Cosmetics", "cosmetics": "3571 Cosmetics", "cosmetica": "3571 Cosmetics",
    "toiletries": "3570 Cosmetics & toiletries", "personal care": "3570 Cosmetics & toiletries",
    "ceramic": "3600 CERAMICS & GLASS", "ceramica": "3600 CERAMICS & GLASS",
    "glass": "3600 CERAMICS & GLASS", "vetro": "3600 CERAMICS & GLASS",
    "metal": "3700 METAL PROCESSING & MECHANICAL ENGINEERING", "metallo": "3700 METAL PROCESSING & MECHANICAL ENGINEERING",
    "metals": "3710 Metal products", "steel": "3710 Metal products", "acciaio": "3710 Metal products",
    "machinery": "3741 Machinery", "macchine": "3741 Machinery", "macchinari": "3741 Machinery",
    "mechanical": "3700 METAL PROCESSING & MECHANICAL ENGINEERING", "meccanica": "3700 METAL PROCESSING & MECHANICAL ENGINEERING",
    "meccanico": "3700 METAL PROCESSING & MECHANICAL ENGINEERING",
    "automotive": "3760 Automotive", "auto parts": "3760 Automotive",
    "aerospace": "3775 Aerospace", "aeronautica": "3775 Aerospace",
    "robotics": "3745 Robotics & computer driven machines", "robotica": "3745 Robotics & computer driven machines",
    "electrical": "3800 ELECTRICAL & ELECTRONIC EQUIPMENT & ENGINEERI",
    "elettrico": "3800 ELECTRICAL & ELECTRONIC EQUIPMENT & ENGINEERI", "elettrica": "3800 ELECTRICAL & ELECTRONIC EQUIPMENT & ENGINEERI",
    "electronic": "3830 Electrical & electronics engineering", "elettronica": "3830 Electrical & electronics engineering",
    "electronics": "3830 Electrical & electronics engineering",
    "software": "3823 Software houses", "computer": "3820 Computer & Information systems",
    "information systems": "3820 Computer & Information systems", "information technology": "3820 Computer & Information systems",
    "telecom": "6150 Telecomms services", "telecoms": "6150 Telecomms services", "telecommunications": "6150 Telecomms services",
    "tlc": "6150 Telecomms services", "telecomunicazioni": "6150 Telecomms services",
    "construction": "3900 CONSTRUCTION", "costruzioni": "3900 CONSTRUCTION", "edilizia": "3900 CONSTRUCTION",
    "building": "3900 CONSTRUCTION", "building materials": "3900 CONSTRUCTION",
    "retail": "4120 Non food retail", "retailing": "4100 RETAILING", "retailer": "4100 RETAILING",
    "grocery": "4110 Food retail", "supermarket": "4110 Food retail", "supermercati": "4110 Food retail",
    "food retail": "4110 Food retail", "distribuzione": "4200 WHOLESALING", "wholesale": "4200 WHOLESALING",
    "wholesaler": "4200 WHOLESALING", "trade": "4000 GENERAL TRADE", "commercio": "4000 GENERAL TRADE",
    "department store": "4100 RETAILING", "grande distribuzione": "4110 Food retail", "gdo": "4110 Food retail",
    "energy": "1200 ENERGY", "energia": "1200 ENERGY", "oil": "1220 Petroleum", "petroleum": "1220 Petroleum",
    "gas": "1230 Gas", "nuclear": "1240 Nuclear energy", "solar": "1291 Solar energy", "renewable": "1292 New energies",
    "rinnovabili": "1292 New energies", "utilities": "6100 Utilities", "utility": "6100 Utilities",
    "water": "6100 Utilities", "acqua": "6100 Utilities", "waste": "6100 Utilities", "rifiuti": "6100 Utilities",
    "logistics": "5100 LOGISTICS & TRANSPORTATION", "logistica": "5100 LOGISTICS & TRANSPORTATION",
    "transport": "5100 LOGISTICS & TRANSPORTATION", "transportation": "5100 LOGISTICS & TRANSPORTATION",
    "trasporti": "5100 LOGISTICS & TRANSPORTATION", "shipping": "5111 Marine transportation",
    "freight": "5111 Marine transportation", "warehousing": "5100 LOGISTICS & TRANSPORTATION",
    "3pl": "5100 LOGISTICS & TRANSPORTATION", "courier": "5100 LOGISTICS & TRANSPORTATION",
    "bank": "5200 FINANCIAL SERVICES", "banking": "5210 Retail banking", "banca": "5200 FINANCIAL SERVICES",
    "banche": "5200 FINANCIAL SERVICES", "insurance": "5200 FINANCIAL SERVICES", "assicurazioni": "5200 FINANCIAL SERVICES",
    "assicurazione": "5200 FINANCIAL SERVICES", "asset management": "5200 FINANCIAL SERVICES",
    "private equity": "5200 FINANCIAL SERVICES", "investment bank": "5200 FINANCIAL SERVICES",
    "fintech": "5200 FINANCIAL SERVICES", "leasing": "5200 FINANCIAL SERVICES", "factoring": "5200 FINANCIAL SERVICES",
    "real estate": "3900 CONSTRUCTION", "immobiliare": "3900 CONSTRUCTION", "immobiliari": "3900 CONSTRUCTION",
    "consulting": "5300 AGENCIES & PROFESSIONALS", "consulenza": "5300 AGENCIES & PROFESSIONALS",
    "advisory": "5300 AGENCIES & PROFESSIONALS", "accounting": "5300 AGENCIES & PROFESSIONALS",
    "audit": "5300 AGENCIES & PROFESSIONALS", "legal": "5300 AGENCIES & PROFESSIONALS",
    "avvocati": "5300 AGENCIES & PROFESSIONALS", "law firm": "5300 AGENCIES & PROFESSIONALS",
    "engineering consultancy": "5300 AGENCIES & PROFESSIONALS", "big four": "5300 AGENCIES & PROFESSIONALS",
    "hotel": "5500 HOTEL & TOURISM", "hotels": "5500 HOTEL & TOURISM", "alberghi": "5500 HOTEL & TOURISM",
    "tourism": "5500 HOTEL & TOURISM", "turismo": "5500 HOTEL & TOURISM", "hospitality": "5500 HOTEL & TOURISM",
    "travel": "5500 HOTEL & TOURISM", "catering": "5500 HOTEL & TOURISM",
    "media": "5600 ENTERTAINMENT & MEDIA", "entertainment": "5600 ENTERTAINMENT & MEDIA",
    "intrattenimento": "5600 ENTERTAINMENT & MEDIA", "publishing": "5600 ENTERTAINMENT & MEDIA",
    "editoria": "5600 ENTERTAINMENT & MEDIA", "advertising": "5600 ENTERTAINMENT & MEDIA",
    "pubblicita": "5600 ENTERTAINMENT & MEDIA", "cinema": "5600 ENTERTAINMENT & MEDIA",
    "music": "5600 ENTERTAINMENT & MEDIA", "gaming": "5600 ENTERTAINMENT & MEDIA",
    "sport": "5600 ENTERTAINMENT & MEDIA", "toy": "3170 Leisure goods & toys",
    "agriculture": "1100 AGRICOLTURE", "agricoltura": "1100 AGRICOLTURE", "farming": "1110 Farming",
    "horticulture": "1120 Horticulture", "mining": "1300 Mining & quarrying", "mineraria": "1300 Mining & quarrying",
    "coal": "1210 Coal", "carbone": "1210 Coal",
    "forestry": "3200 FORESTRY PRODUCTS", "wood": "3200 FORESTRY PRODUCTS", "legno": "3200 FORESTRY PRODUCTS",
    "paper": "3210 Paper production", "carta": "3210 Paper production", "pulp": "3210 Paper production",
    "printing": "3400 PRINTING & GRAPHIC SUPPLIES", "stampa": "3400 PRINTING & GRAPHIC SUPPLIES",
    "graphic": "3400 PRINTING & GRAPHIC SUPPLIES", "grafica": "3400 PRINTING & GRAPHIC SUPPLIES",
    "services": "5000 SERVICES", "servizi": "5000 SERVICES", "facility": "5700 OTHER COMMERCIAL SERVICES",
    "security": "5700 OTHER COMMERCIAL SERVICES", "call center": "5700 OTHER COMMERCIAL SERVICES",
    "cleaning": "5700 OTHER COMMERCIAL SERVICES", "manpower": "5700 OTHER COMMERCIAL SERVICES",
    "staffing": "5700 OTHER COMMERCIAL SERVICES", "recruitment": "5700 OTHER COMMERCIAL SERVICES",
    "government": "6200 GOVERNMENTAL", "public administration": "6200 GOVERNMENTAL",
    "pubblica amministrazione": "6200 GOVERNMENTAL", "minister": "6200 GOVERNMENTAL",
    "healthcare": "6240 Medical care & social services", "sanita": "6240 Medical care & social services",
    "sanit\u00e0": "6240 Medical care & social services", "hospital": "6240 Medical care & social services",
    "medical": "6240 Medical care & social services", "clinics": "6240 Medical care & social services",
    "pharmaceutical industry": "3580 Pharmacy",
    "fashion retail": "4120 Non food retail", "apparel retail": "4120 Non food retail",
    "holding": "2000 HOLDING", "holding company": "2000 HOLDING",
    "industrial": "3700 METAL PROCESSING & MECHANICAL ENGINEERING", "industriale": "3700 METAL PROCESSING & MECHANICAL ENGINEERING",
    "manufacturing": "3700 METAL PROCESSING & MECHANICAL ENGINEERING", "manifatturiero": "3700 METAL PROCESSING & MECHANICAL ENGINEERING",
    "consumer goods": "3100 TEXTILES & HOUSEHOLD GOODS", "beni di largo consumo": "3000 FOOD",
    "fmcg": "3000 FOOD", "fashion accessories": "3121 Fashion accessories",
    "luxury goods": "3160 Luxury goods (incl jewellery/watches)", "fashion & luxury": "3121 Fashion accessories",
}

# function: title keywords -> canonical function label
FUNCTION_SYNONYMS = {
    "ceo": "120 CEO/Group MD", "chief executive": "120 CEO/Group MD",
    "amministratore delegato": "120 CEO/Group MD", "amministratore unico": "111 Company Owner/Independent",
    "general manager": "140 General Manager/COO", "direttore generale": "140 General Manager/COO",
    "managing director": "130 Managing Director", "md": "130 Managing Director",
    "chief operating": "140 General Manager/COO", "coo": "140 General Manager/COO",
    "operations director": "600 OPERATIONS/INDUSTRIAL MGMNT", "direttore operativo": "140 General Manager/COO",
    "plant manager": "600 OPERATIONS/INDUSTRIAL MGMNT", "direttore di stabilimento": "600 OPERATIONS/INDUSTRIAL MGMNT",
    "operations manager": "600 OPERATIONS/INDUSTRIAL MGMNT", "direttore produzione": "600 OPERATIONS/INDUSTRIAL MGMNT",
    "production director": "600 OPERATIONS/INDUSTRIAL MGMNT", "industrial director": "600 OPERATIONS/INDUSTRIAL MGMNT",
    "supply chain": "600 OPERATIONS/INDUSTRIAL MGMNT", "logistics director": "600 OPERATIONS/INDUSTRIAL MGMNT",
    "cfo": "400 FINANCIAL MANAGEMENT/CFO", "chief financial": "400 FINANCIAL MANAGEMENT/CFO",
    "finance director": "410 Finance Director", "direttore amministrativo": "450 General Accounting & Admin",
    "direttore finanziario": "410 Finance Director", "direttore amministrazione": "450 General Accounting & Admin",
    "financial controller": "420 Financial Controller", "controllo di gestione": "420 Financial Controller",
    "controlling": "420 Financial Controller", "management control": "420 Financial Controller",
    "credit manager": "421 Credit Manager", "treasurer": "430 Treasurer", "tesoriere": "430 Treasurer",
    "tax manager": "440 Tax Manager", "tax director": "440 Tax Manager", "fisco": "440 Tax Manager",
    "accounting": "450 General Accounting & Admin", "amministrazione": "450 General Accounting & Admin",
    "general accounting": "450 General Accounting & Admin", "chief accountant": "450 General Accounting & Admin",
    "audit": "460 Audit", "internal audit": "460 Audit", "revisione": "460 Audit",
    "business analyst": "471 Business Analyst", "financial analyst": "471 Business Analyst",
    "analista": "471 Business Analyst", "fp&a": "410 Finance Director", "financial planning": "410 Finance Director",
    "head of finance": "410 Finance Director", "m&a": "411 M&A Manager", "mergers": "411 M&A Manager",
    "corporate finance": "411 M&A Manager", "cfo/": "400 FINANCIAL MANAGEMENT/CFO",
    "sales director": "310 Sales Director/Manager", "direttore commerciale": "310 Sales Director/Manager",
    "direttore vendite": "310 Sales Director/Manager", "sales manager": "310 Sales Director/Manager",
    "key account": "310 Sales Director/Manager", "area manager": "311 Sales Manager Zone",
    "sales representative": "313 Sales Representative", "international sales": "315 International Sales",
    "export": "315 International Sales", "commercial director": "310 Sales Director/Manager",
    "chief commercial": "310 Sales Director/Manager", "cmo": "320 Marketing Director/Manager CMO",
    "marketing director": "320 Marketing Director/Manager CMO", "marketing manager": "320 Marketing Director/Manager CMO",
    "direttore marketing": "320 Marketing Director/Manager CMO", "brand manager": "323 Product Manager",
    "product manager": "323 Product Manager", "product development": "323 Product Manager",
    "market research": "324 Market Research", "category manager": "310 Sales Director/Manager",
    "communication": "330 Communications Director/Manager", "comunicazione": "330 Communications Director/Manager",
    "pr manager": "331 PR Manager", "public relations": "331 PR Manager",
    "customer service": "340 After Sales & Customer Services", "after sales": "340 After Sales & Customer Services",
    "customer care": "340 After Sales & Customer Services", "customer success": "340 After Sales & Customer Services",
    "chief information": "210 Chief Information Officer /CIO", "cio": "210 Chief Information Officer /CIO",
    "it director": "220 IT/MIS Director/Manager", "it manager": "220 IT/MIS Director/Manager",
    "mis director": "220 IT/MIS Director/Manager", "information technology director": "220 IT/MIS Director/Manager",
    "cto": "210 Chief Information Officer /CIO", "chief technology": "210 Chief Information Officer /CIO",
    "project manager": "230 IT Project Manager", "program manager": "230 IT Project Manager",
    "erp": "231 ERP Project Manager", "sap": "232 SAP Project Manager",
    "it operations": "240 IT Operations Manager", "database administrator": "251 Database Administration Manager",
    "it security": "252 IT Security Manager", "cyber": "252 IT Security Manager",
    "software development": "253 Software Development Manager", "head of it": "220 IT/MIS Director/Manager",
    "hr director": "700 HUMAN RESOURCES MANAGEMENT", "human resources": "700 HUMAN RESOURCES MANAGEMENT",
    "risorse umane": "700 HUMAN RESOURCES MANAGEMENT", "hr manager": "700 HUMAN RESOURCES MANAGEMENT",
    "direttore del personale": "700 HUMAN RESOURCES MANAGEMENT", "direttore risorse umane": "700 HUMAN RESOURCES MANAGEMENT",
    "talent": "700 HUMAN RESOURCES MANAGEMENT", "recruiting": "700 HUMAN RESOURCES MANAGEMENT",
    "head of hr": "700 HUMAN RESOURCES MANAGEMENT", "personale": "700 HUMAN RESOURCES MANAGEMENT",
    "chairman": "110 Chairman/President", "president": "110 Chairman/President", "presidente": "110 Chairman/President",
    "board": "150 NED", "non-executive": "150 NED", "neds": "150 NED",
    "strategy director": "160 Planning & Strategy Director/Manager", "strategic planning": "160 Planning & Strategy Director/Manager",
    "company secretary": "170 Company Secretary", "counsel": "170 Company Secretary",
    "legal": "800 MISCELLANEOUS", "general counsel": "800 MISCELLANEOUS",
    "quality": "600 OPERATIONS/INDUSTRIAL MGMNT", "quality manager": "600 OPERATIONS/INDUSTRIAL MGMNT",
    "procurement": "600 OPERATIONS/INDUSTRIAL MGMNT", "purchasing": "600 OPERATIONS/INDUSTRIAL MGMNT",
    "acquisti": "600 OPERATIONS/INDUSTRIAL MGMNT", "buyer": "600 OPERATIONS/INDUSTRIAL MGMNT",
    "maintenance": "600 OPERATIONS/INDUSTRIAL MGMNT", "engineering director": "600 OPERATIONS/INDUSTRIAL MGMNT",
    "chief procurement": "600 OPERATIONS/INDUSTRIAL MGMNT", "head of purchasing": "600 OPERATIONS/INDUSTRIAL MGMNT",
    "responsabile amministrazione": "450 General Accounting & Admin",
    "direttore amministrativo e finanziario": "400 FINANCIAL MANAGEMENT/CFO",
    "general manager & cfo": "400 FINANCIAL MANAGEMENT/CFO",
    "amministrazione, finanza e controllo": "400 FINANCIAL MANAGEMENT/CFO",
    "afc": "400 FINANCIAL MANAGEMENT/CFO",
}

# issue: keywords -> canonical issue label
ISSUE_SYNONYMS = {
    "m&a": "M&A - management and integration", "merger": "M&A - management and integration",
    "acquisition": "Acquisitions and Post-Merger Integrations", "acquisizioni": "Acquisitions and Post-Merger Integrations",
    "post-merger": "Post-Merger Integrations", "integration": "Post-Merger Integrations",
    "carve-out": "Carve-Out and Spin-off Management", "carve out": "Carve-Out and Spin-off Management",
    "spin-off": "Carve-Out and Spin-off Management", "spin off": "Carve-Out and Spin-off Management",
    "ipo": "IPO Management", "initial public offering": "IPO Management",
    "delisting": "Delisting", "turnaround": "Industrial restruct. & turnaround / Plant Closure",
    "ristrutturazione": "Industrial restruct. & turnaround / Plant Closure",
    "restructuring": "Industrial restruct. & turnaround / Plant Closure",
    "cost cutting": "Cost Cutting", "cost reduction": "Cost Cutting", "riduzione costi": "Cost Cutting",
    "cost saving": "Cost Cutting", "downsizing": "Right/down sizing", "rightsizing": "Rightsizing",
    "layoff": "Right/down sizing", "redundancy": "Right/down sizing",
    "due diligence": "Due Diligence and Industry Expertise", "diligence": "Due Diligence and Industry Expertise",
    "private equity": "Work with PE Firms and LBO-MBO", "pe firm": "Work with PE Firms and LBO-MBO",
    "lbo": "Work with PE Firms and LBO-MBO", "mbo": "Work with PE Firms and LBO-MBO",
    "leveraged buyout": "Work with PE Firms and LBO-MBO", "buy-out": "Work with PE Firms and LBO-MBO",
    "start up": "Start up Management", "startup": "Start up Management", "start-up": "Start up Management",
    "greenfield": "Greenfield project & Plan (re) launch", "new plant": "Greenfield project & Plan (re) launch",
    "plant closure": "Industrial restruct. & turnaround / Plant Closure", "closure": "Industrial restruct. & turnaround / Plant Closure",
    "chiusura": "Industrial restruct. & turnaround / Plant Closure",
    "offshoring": "Offshoring / Delocaliz. / Outsourcing / Greenfield", "offshore": "Offshoring / Delocaliz. / Outsourcing / Greenfield",
    "delocaliz": "Offshoring / Delocaliz. / Outsourcing / Greenfield", "outsourcing": "Offshoring / Delocaliz. / Outsourcing / Greenfield",
    "relocation": "Relocation / establishing of production", "relocating": "Relocation / establishing of production",
    "internationaliz": "Internationalization", "internazionalizzaz": "Internationalization",
    "new market": "New Markets/business opening", "market entry": "New Markets/business opening",
    "business development": "TLG - Top Line Growth & Business Development", "top line growth": "TLG - Top Line Growth & Business Development",
    "erp": "ERP Implementation", "erp/sap": "ERP/SAP Implementation", "sap implementation": "ERP/SAP Implementation",
    "crm": "CRM implementation", "shared service": "Shared service center implementation", "ssc": "Shared service center implementation",
    "change management": "Change management", "change program": "Change management",
    "digital transformation": "Digital Transformation", "digitalization": "Digital Transformation",
    "digitale": "Digital Transformation", "industry 4.0": "Digital Transformation",
    "fast closing": "Reporting & Fast Closing", "reporting": "Reporting & Fast Closing",
    "closing": "Reporting & Fast Closing", "cash management": "Cash Management and Working Capital reduction",
    "working capital": "Cash Management and Working Capital reduction", "cash flow": "Cash Management and Working Capital reduction",
    "debt restructuring": "Debt Restructuring and refinincing", "refinanc": "Debt Restructuring and refinincing",
    "debt": "Debt Restructuring and refinincing", "debt refinancing": "Debt Restructuring and refinincing",
    "lean": "Lean Manufacturing - Supply chain redesign (six sigma/OpEx)", "lean manufacturing": "Lean Manufacturing - Supply chain redesign (six sigma/OpEx)",
    "six sigma": "Industrial Operational Excellence TQM & SixSigma", "sixsigma": "Industrial Operational Excellence TQM & SixSigma",
    "tqm": "Industrial Operational Excellence TQM & SixSigma", "kaizen": "Industrial Operational Excellence TQM & SixSigma",
    "operational excellence": "Industrial Operational Excellence TQM & SixSigma", "continuous improvement": "Industrial Operational Excellence TQM & SixSigma",
    "process improvement": "Process Improvement / Reorganiz. & re-engineering", "process reengineering": "Process Improvement / Reorganiz. & re-engineering",
    "re-engineering": "Process Improvement / Reorganiz. & re-engineering", "reengineering": "Process Improvement / Reorganiz. & re-engineering",
    "reorganization": "Functional Reorgan. & Mngt Control Implementation", "reorganisation": "Functional Reorgan. & Mngt Control Implementation",
    "reorganiz": "Process Improvement / Reorganiz. & re-engineering", "riorganizzazione": "Functional Reorgan. & Mngt Control Implementation",
    "management control": "Governance & Financial Planning / Control", "governance": "Governance & Financial Planning / Control",
    "budget": "Governance & Financial Planning / Control", "budgeting": "Governance & Financial Planning / Control",
    "sales control": "Sales control", "commercial network": "Commercial Networks Restructuring",
    "network restructur": "Commercial Networks Restructuring", "distribution network": "Commercial Networks Restructuring",
    "sales network": "Commercial Networks Restructuring", "tutorship": "Tutorship", "tutoring": "Tutorship",
    "mentor": "Tutorship", "distance management": "Distance management", "management at a distance": "Management at a Distance",
    "board advising": "Board advising", "vacancy": "Vacancy bridging", "interim": "Vacancy bridging",
    "expansions": "Expansion Funding and Management", "expansion funding": "Expansion Funding and Management",
    "funding": "Expansion Funding and Management", "growth": "TLG - Top Line Growth & Business Development",
    "expansion": "Expansion Funding and Management", "finanziamento": "Expansion Funding and Management",
    "new product": "New product development process", "product launch": "New product development process",
    "profit improvement": "PERFORMANCE IMPROVEMENT", "performance improvement": "PERFORMANCE IMPROVEMENT",
}

# soft skills: keywords -> canonical soft-skill label
SOFT_SYNONYMS = {
    "adaptive": "Adaptive", "resilient": "Adaptive", "resilience": "Adaptive",
    "adattabil": "Adaptive", "flexibility": "Flexible", "adattamento": "Adaptive",
    "analytical": "Analytical", "analitico": "Analytical", "analysis": "Analytical",
    "listening": "Can listen", "ascolto": "Can listen", "listen": "Can listen",
    "communicative": "Chatty/ detailed", "communication": "Monitored communication / managerial skills",
    "comunicazione": "Monitored communication / managerial skills",
    "confident": "confident / stress-free", "stress-free": "confident / stress-free",
    "stress free": "confident / stress-free", "under pressure": "confident / stress-free",
    "sotto pressione": "confident / stress-free", "pressure": "confident / stress-free",
    "convincing": "Convincing", "persuasive": "Convincing", "convincere": "Convincing",
    "customer centric": "Customer Centricity", "customer orientation": "Customer Centricity",
    "customer-centric": "Customer Centricity", "client centric": "Customer Centricity",
    "orientamento al cliente": "Customer Centricity", "customer focus": "Customer Centricity",
    "change": "Drives Change- & Innovation", "innovation": "Drives Change- & Innovation",
    "innovazione": "Drives Change- & Innovation", "innovative": "Drives Change- & Innovation",
    "change agent": "Drives Change- & Innovation", "dynamic": "Dynamic", "dinamico": "Dynamic",
    "entrepreneur": "Entrepreneur", "entrepreneurial": "Entrepreneur", "imprenditore": "Entrepreneur",
    "entrepreneurship": "Entrepreneur", "project management": "Expertise in Project Management",
    "project manager": "Expertise in Project Management", "pmp": "Expertise in Project Management",
    "gestione progetti": "Expertise in Project Management", "project delivery": "Expertise in Project Management",
    "extrovert": "Extrovert", "estroverso": "Extrovert", "outgoing": "Extrovert",
    "expertise": "Factual Expertise", "know-how": "Factual Expertise", "know how": "Factual Expertise",
    "competenza": "Factual Expertise", "competence": "Factual Expertise", "deep knowledge": "Factual Expertise",
    "flexible": "Flexible", "flessibile": "Flexible", "adaptable": "Flexible", "versatile": "Flexible",
    "intercultural": "Intercultural Inisghts (Diversity)", "interculturale": "Intercultural Inisghts (Diversity)",
    "multicultural": "Intercultural Inisghts (Diversity)", "multiculturale": "Intercultural Inisghts (Diversity)",
    "diversity": "Intercultural Inisghts (Diversity)", "cross-cultural": "Intercultural Inisghts (Diversity)",
    "cross cultural": "Intercultural Inisghts (Diversity)", "international mindset": "Intercultural Inisghts (Diversity)",
    "introvert": "Introvert", "introverso": "Introvert",
    "leadership": "Leadership", "leader": "Leadership", "lead": "Leadership",
    "lead teams": "Leadership", "team leadership": "Leadership", "leadership team": "Leadership",
    "loyal": "Loyal", "leale": "Loyal", "loyalty": "Loyal", "commitment": "Responsible",
    "market knowledge": "Market knowledge", "mercato": "Market knowledge", "market insight": "Market knowledge",
    "conoscenza del mercato": "Market knowledge", "methodology": "Methodology", "metodologia": "Methodology",
    "methodical": "Methodology", "systematic": "Methodology", "metodo": "Methodology",
    "managerial skills": "Monitored communication / managerial skills", "stakeholder": "Monitored communication / managerial skills",
    "stakeholder management": "Monitored communication / managerial skills", "presentation": "Monitored communication / managerial skills",
    "network": "Networker", "networking": "Networker", "networker": "Networker",
    "relationship": "Networker", "relazioni": "Networker", "personal network": "Networker",
    "precise": "precise / detailed", "precision": "precise / detailed", "attention to detail": "precise / detailed",
    "detail-oriented": "precise / detailed", "detail oriented": "precise / detailed",
    "preciso": "precise / detailed", "dettaglio": "precise / detailed", "meticulous": "precise / detailed",
    "accurate": "precise / detailed", "responsible": "Responsible", "responsabile": "Responsible",
    "reliable": "Responsible", "affidabile": "Responsible", "accountability": "Responsible",
    "straightforward": "Straight forward/ circular", "straight forward": "Straight forward/ circular",
    "direct": "Straight forward/ circular", "diretto": "Straight forward/ circular", "transparent": "Straight forward/ circular",
    "strategic": "Strategic Thinking", "strategico": "Strategic Thinking", "strategy": "Strategic Thinking",
    "strategic thinking": "Strategic Thinking", "vision": "Strategic Thinking",
    "result-oriented": "Target/Result-oriented", "result oriented": "Target/Result-oriented",
    "results-oriented": "Target/Result-oriented", "results driven": "Target/Result-oriented",
    "target": "Target/Result-oriented", "goal-oriented": "Target/Result-oriented", "goal oriented": "Target/Result-oriented",
    "orientato ai risultati": "Target/Result-oriented", "achievement": "Target/Result-oriented",
    "ambitious": "Target/Result-oriented", "deliver results": "Target/Result-oriented",
}

# country aliases -> canonical display name
COUNTRY_ALIASES = {
    "Afghanistan": ["afghanistan"],
    "Algeria": ["algeria", "alg\u00e9rie"],
    "America": ["america", "usa", "united states", "stati uniti", "u.s.a.", "us"],
    "Argentina": ["argentina"],
    "Australia": ["australia"],
    "Austria": ["austria", "\u00f6sterreich"],
    "Balcani/Macedonia": ["balcani", "balkan", "macedonia", "serbia", "slovenia", "croatia", "croazia"],
    "Bangladesh": ["bangladesh"],
    "Belgio": ["belgium", "belgio", "belgique", "belgien"],
    "Brasile": ["brazil", "brasil", "brasile"],
    "Canada": ["canada"],
    "Cile": ["chile"],
    "Cina": ["china", "cina", "chinese"],
    "Colombia": ["colombia"],
    "Corea del Sud": ["south korea", "korea", "corea"],
    "Danimarca": ["denmark", "danimarca", "danemark"],
    "Egitto": ["egypt", "egitto", "\u00e9gypte"],
    "Etiopia": ["ethiopia", "etiopia"],
    "Filippine": ["philippines", "filippine"],
    "Finlandia": ["finland", "finlandia"],
    "France": ["france", "francia", "french"],
    "Germania": ["germany", "germania", "deutschland", "german"],
    "Giappone": ["japan", "giappone", "japanese"],
    "Grecia": ["greece", "grecia", "gr\u00e8ce"],
    "Greenland": ["greenland"],
    "Honduras": ["honduras"],
    "India": ["india", "indian"],
    "Indonesia": ["indonesia"],
    "Iran": ["iran"],
    "Irlanda": ["ireland", "irlanda", "irlande"],
    "Italia": ["italy", "italia", "italian"],
    "Kenya": ["kenya"],
    "Libia": ["libya", "libia"],
    "Lussemburgo": ["luxembourg", "lussemburgo"],
    "Maldive": ["maldives", "maldive"],
    "Malesia": ["malaysia", "malesia"],
    "Marocco": ["morocco", "marocco"],
    "Messico": ["mexico", "messico", "m\u00e9xico"],
    "Mongolia": ["mongolia"],
    "Nepal": ["nepal"],
    "Nigeria": ["nigeria"],
    "Norvegia": ["norway", "norvegia"],
    "Paesi Bassi": ["netherlands", "paesi bassi", "holland", "olanda", "pays-bas", "niederlande"],
    "Pakistan": ["pakistan"],
    "Paraguay": ["paraguay"],
    "Per\u00f9": ["peru", "per\u00fa"],
    "Polonia": ["poland", "polonia", "pologne"],
    "Portogallo": ["portugal", "portogallo"],
    "Repubblica Ceca": ["czech republic", "repubblica ceca", "czechia", "czech"],
    "Romania": ["romania", "rom\u00e2nia"],
    "Russia": ["russia", "russo", "russian"],
    "Saudi Arabia": ["saudi arabia", "arabia saudita"],
    "Singapore": ["singapore", "singapore"],
    "Slovacchia": ["slovakia", "slovacchia"],
    "Spagna": ["spain", "spagna", "spanish", "espagne", "spanien"],
    "Sud Africa": ["south africa", "sud africa"],
    "Svezia": ["sweden", "svezia", "su\u00e8de"],
    "Svizzera": ["switzerland", "svizzera", "suisse", "schweiz", "swiss"],
    "Thailandia": ["thailand", "thailandia"],
    "Turchia": ["turkey", "turchia", "turquie"],
    "Ucraina": ["ukraine", "ucraina"],
    "Ungheria": ["hungary", "ungheria", "hongrie"],
    "United Kingdom": ["united kingdom", "uk", "england", "inghilterra", "britain", "great britain", "london"],
    "Vietnam": ["vietnam"],
    "Alaska": ["alaska"],
    "Caraibi e Repubblica Dominicana": ["caribbean", "caraibi", "dominican republic", "repubblica dominicana"],
    "Nord America": ["north america"],
    "Sud America": ["south america", "sud america"],
    "Africa": ["africa"],
    "Asia": ["asia", "apac"],
    "Middle East": ["middle east", "medio oriente", "emirati", "dubai", "uae", "qatar"],
    "Mediterraneo": ["mediterranean", "mediterraneo"],
}

# education: degree keywords -> level ordinal
EDUCATION_KEYWORDS = {
    "phd": 5, "doctorate": 5, "dottorato": 5, "ph.d": 5,
    "mba": 4, "m.b.a": 4,
    "master": 3, "magistrale": 3, "laurea magistrale": 3, "laurea specialistica": 3,
    "laurea": 3, "licence": 3, "m.sc": 3, "msc": 3, "m.s.": 3, "ma in": 3,
    "bachelor": 2, "bsc": 2, "b.a.": 2, "b.s.": 2, "laurea triennale": 2, "triennale": 2,
    "bachelor's": 2, "bachelors": 2, "undergraduate": 2, "degree": 2,
    "high school": 1, "diploma": 1, "liceo": 1, "maturit\u00e0": 1, "maturita": 1,
    "a-level": 1, "school leaving": 1, "school diploma": 1, "secondary school": 1,
}
EDUCATION_LABELS = {5: "PHD", 4: "MBA", 3: "Master Degree", 2: "Bachelor Degree", 1: "High School Diploma"}

# experience type keywords: {phrase -> canonical type label}
TYPE_SYNONYMS = {
    "international corporate": "International Corporate", "multinational": "International Corporate",
    "multinazionale": "International Corporate", "global company": "International Corporate",
    "worldwide": "International Corporate", "global group": "International Corporate",
    "international group": "International Corporate",
    "$500m": "Large   $500m+", "500 million": "Large   $500m+", "billion": "Large   $500m+",
    "miliardi": "Large   $500m+", "turnover of": "Large   $500m+", "revenue of": "Large   $500m+",
    "fatturato di": "Large   $500m+", "large corporate": "Large   $500m+",
    "large group": "Large   $500m+", "large industrial": "Large   $500m+",
    "$50m": "Medium   $50m - $500m", "50 million": "Medium   $50m - $500m",
    "medium size": "Medium   $50m - $500m", "mid-size": "Medium   $50m - $500m",
    "mid size": "Medium   $50m - $500m", "medium-sized": "Medium   $50m - $500m",
    "medium sized": "Medium   $50m - $500m", "medium enterprise": "Medium   $50m - $500m",
    "small": "Small   up to $50m", "sme": "Small   up to $50m", "pmi": "Small   up to $50m",
    "piccola": "Small   up to $50m", "small business": "Small   up to $50m",
    "small-medium": "Small   up to $50m", "small medium": "Small   up to $50m",
    "startup": "Small   up to $50m", "start-up": "Small   up to $50m", "start up": "Small   up to $50m",
    "family business": "Small   up to $50m", "azienda familiare": "Small   up to $50m",
    "family-owned": "Small   up to $50m", "family owned": "Small   up to $50m",
    "founder": "Owned Managed Company", "fondatore": "Owned Managed Company",
    "owned": "Owned Managed Company", "proprietario": "Owned Managed Company",
    "own company": "Owned Managed Company", "co-founder": "Owned Managed Company",
    "cofounder": "Owned Managed Company", "founded": "Owned Managed Company",
    "fondata": "Owned Managed Company", "owned managed": "Owned Managed Company",
    "private equity": "Private Equity Portfolio Company", "portfolio company": "Private Equity Portfolio Company",
    "pe-backed": "Private Equity Portfolio Company", "pe backed": "Private Equity Portfolio Company",
    "pe owned": "Private Equity Portfolio Company", "private equity owned": "Private Equity Portfolio Company",
    "leveraged": "Private Equity Portfolio Company",
    "listed": "Listed Company", "quotata": "Listed Company", "stock exchange": "Listed Company",
    "borsa": "Listed Company", "nyse": "Listed Company", "nasdaq": "Listed Company",
    "euronext": "Listed Company", "ftse": "Listed Company", "s&p 500": "Listed Company",
    "london stock exchange": "Listed Company", "publicly traded": "Listed Company",
    "public company": "Listed Company",
}

# languages: CEFR / word level -> ordinal scale used for min/max comparisons
CEFR_ORDER = {"a1": 1, "a2": 2, "b1": 3, "b2": 4, "c1": 5, "c2": 6}
WORD_LEVEL_ORDER = {"basic": 2, "elementary": 2, "intermediate": 3, "professional": 4,
                    "working": 3, "fluent": 5, "fluently": 5, "proficient": 6,
                    "native": 6, "mother tongue": 6, "madrelingua": 6, "bilingual": 6}

# ordinal level -> readable label (same scale used by CEFR min/max markers)
LANG_LEVEL_LABELS = {0: "not stated", 1: "A1", 2: "A2", 3: "B1", 4: "B2", 5: "C1", 6: "C2"}


def _build_regex_map(syn_map):
    """syn_map: {synonym phrase -> canonical label} -> list of (regex, label)."""
    out = []
    for phrase, label in syn_map.items():
        out.append((_rx(_norm(phrase)), label))
    return out


_INDUSTRY_RX = _build_regex_map(INDUSTRY_SYNONYMS)
_FUNCTION_RX = _build_regex_map(FUNCTION_SYNONYMS)
_ISSUE_RX = _build_regex_map(ISSUE_SYNONYMS)
_SOFT_RX = _build_regex_map(SOFT_SYNONYMS)
_TYPE_RX = _build_regex_map(TYPE_SYNONYMS)
_COUNTRY_RX = [(re.compile(r"\b" + re.escape(a) + r"\b"), canon)
               for canon, aliases in COUNTRY_ALIASES.items() for a in aliases]


def _label_rx(entry):
    """Regex matching an entry's label (and its ancestors' labels) in text."""
    rx = _rx(_norm(entry["label"]))
    if entry.get("label") != entry.get("base"):  # language entries: label is "English Basic"
        rx = _rx(_norm(entry["label"]))
    return rx


# ---------------------------------------------------------------------------
# Per-area extraction for ONE candidate (deterministic)
# ---------------------------------------------------------------------------
def _highest_label(entries):
    by_id = {e["id"]: e for e in entries}
    leaf = max(entries, key=lambda e: e.get("level", 1) or 1)
    out = {leaf["id"]}
    parent = leaf.get("parent")
    while parent:
        p = by_id.get(parent)
        if not p:
            break
        out.add(p["id"])
        parent = p.get("parent")
    return [by_id[i]["label"] for i in out]


def _match_taxonomy(text_norm, area):
    """Return the list of matched leaf labels (with ancestors) for an area."""
    entries = area_entries(area)
    if area in ("Industry", "Function"):
        hits = set()
        for e in entries:
            if e["level"] != 3:
                continue
            if _label_rx(e).search(text_norm):
                hits.update(_highest_label([e]))
        return sorted(hits)
    # flat areas
    hits = set()
    for e in entries:
        if _label_rx(e).search(text_norm):
            hits.add(e["label"])
    return sorted(hits)


def _match_synonyms(text_norm, rx_list):
    out = set()
    for rx, label in rx_list:
        if rx.search(text_norm):
            out.add(label)
    return sorted(out)


def _extract_industry(text_norm, profile):
    labels = set()
    for rx, label in _INDUSTRY_RX:
        if rx.search(text_norm):
            labels.add(label)
    # profile.industries (already English-ish) via label matching
    for ind in profile.get("industries") or []:
        n = _norm(ind)
        for e in area_entries("Industry"):
            if e["level"] == 3 and _label_rx(e).search(n):
                labels.update(_highest_label([e]))
    return sorted(labels)


def _extract_function(text_norm, profile):
    labels = set(_match_synonyms(text_norm, _FUNCTION_RX))
    # titles from the profile
    for title in [profile.get("current_title") or ""] + [w.get("title") or ""
                                                         for w in profile.get("work_history") or []]:
        n = _norm(title)
        for rx, label in _FUNCTION_RX:
            if rx.search(n):
                labels.add(label)
    return sorted(labels)


def _extract_issue(text_norm, profile):
    labels = set(_match_synonyms(text_norm, _ISSUE_RX))
    for sk in profile.get("key_skills") or []:
        n = _norm(sk)
        for rx, label in _ISSUE_RX:
            if rx.search(n):
                labels.add(label)
    return sorted(labels)


def _extract_education(text_norm, profile):
    best = 0
    for edu in profile.get("education") or []:
        n = _norm(f"{edu.get('degree')} {edu.get('field')}")
        best = max(best, _education_level(n))
    best = max(best, _education_level(text_norm))
    return best  # ordinal 0-5


def _education_level(norm_text):
    best = 0
    for kw, lvl in EDUCATION_KEYWORDS.items():
        if _rx(kw).search(norm_text):
            best = max(best, lvl)
    return best


def _extract_international(text_norm):
    return sorted({canon for rx, canon in _COUNTRY_RX if rx.search(text_norm)})


def _extract_languages(text_norm, profile):
    """Return list of {language, level (0-6), label} claimed in the CV."""
    from .scoring import _LANG_TERMS
    found = {}
    profile_langs = profile.get("languages_spoken") or []
    for pl in profile_langs:
        lang = _norm(pl.get("language") or "")
        level = pl.get("level") or ""
        for name, rx in _LANG_TERMS.items():
            if rx.search(lang):
                lvl = _word_level(level)
                if lvl > found.get(name, 0):
                    found[name] = lvl
    # raw-text scan: language name + nearby level words / CEFR
    for name, rx in _LANG_TERMS.items():
        if name in found:
            continue
        for m in rx.finditer(text_norm):
            s, e = m.start(), m.end()
            # a CEFR level right AFTER the name wins ("French C1", "Inglese B2")
            cefr = re.search(r"\b([A-Ca-c][12])\b", text_norm[e:e + 15])
            window = text_norm[max(0, s - 40):e + 40]
            lvl = CEFR_ORDER.get(cefr.group(1).lower(), 0) if cefr else _word_level(window)
            if lvl == 0 and _LANG_CONTEXT.search(window):
                lvl = 2  # listed without a level ("Lingue: Italiano, Inglese") -> basic
            if lvl and lvl > found.get(name, 0):
                found[name] = lvl
    out = []
    for name, lvl in found.items():
        if lvl <= 0:
            continue
        word = next((w for w, o in WORD_LEVEL_ORDER.items()
                     if o == min(lvl, 5)), "fluent")
        label = f"{name.title()} {word.title()}"
        out.append({"language": name, "level": lvl, "label": label})
    return out


# Keywords that mark a language mention as a real languages-section claim
# (same idea as scoring._is_language_claim, but window-based).
_LANG_CONTEXT = re.compile(
    r"\b(?:language|languages|lingue?|langues?|fluen\w*|native|mother\s*tongue|"
    r"proficien\w*|speak\w*|parl\w*|madrelingua|couran\w*|bilingue|bilingual|"
    r"conoscenze\s*linguistiche|linguistic|C1|C2|B2|B1|A2|A1|niveau|level)\b", re.I)


def _word_level(text):
    """Map CEFR / level words found in `text` to an ordinal 0-6."""
    m = re.search(r"\b([A-Ca-c][12])\b", text)
    if m:
        return CEFR_ORDER.get(m.group(1).lower(), 0)
    t = text
    if re.search(r"\bmadrelingua\b|\bnative\b|\bmother\s*tongue\b|\bbilingue\b|\bbilingual\b", t):
        return 6
    if re.search(r"\bproficien\w*", t):
        return 6
    if re.search(r"\bfluen\w*|\bcouran\w*", t):
        return 5
    if re.search(r"\bprofession\w*|\bbusiness\b|\bcommerciale\b", t):
        return 4
    if re.search(r"\bintermed\w*|\bmedi\b|\bmedium\b|\bconversational\b|\bparlato\b|\bparlata\b", t):
        return 3
    if re.search(r"\bbasic\b|\belementary\b|\bprincipiant\w*|\bscolastico\b|\bnotions\b", t):
        return 2
    return 0


def _extract_years(text_norm, profile):
    yrs = profile.get("years_experience")
    if isinstance(yrs, (int, float)) and yrs > 0:
        return float(yrs)
    # explicit statements: "25 years of experience", "oltre 20 anni di esperienza"
    for m in re.finditer(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:years|anni|ans)\s*(?:of\s*)?(?:experience|esperienza|exp\.?)",
                         text_norm):
        v = int(m.group(1))
        if 1 <= v <= 55:
            return float(v)
    # date ranges per role: "1998 - 2005", "1998/2005", "1998 – present"
    spans = []
    for m in re.finditer(r"(19|20)\d{2}\s*[-/\u2013\u2014]\s*((19|20)\d{2}|present|oggi|today|now)",
                         text_norm):
        start = int(m.group(0)[:4])
        end_s = m.group(2)
        end = 2026 if not end_s.isdigit() else int(end_s)
        if 1950 <= start <= end <= 2030 and end - start >= 1:
            spans.append((start, end))
    if spans:
        merged = sorted(spans)
        total = 0
        cur_s, cur_e = merged[0]
        for s, e in merged[1:]:
            if s <= cur_e:
                cur_e = max(cur_e, e)
            else:
                total += cur_e - cur_s
                cur_s, cur_e = s, e
        total += cur_e - cur_s
        return float(min(total, 55))
    # earliest year on the CV -> years since (assume career start ~22)
    yrs_list = [int(m.group(0)) for m in re.finditer(r"\b(19[5-9]\d|20[0-2]\d)\b", text_norm)]
    if yrs_list:
        earliest = min(yrs_list)
        return float(min(max(2026 - earliest - 2, 0), 55))
    return 0.0


def _extract_type(text_norm, profile):
    labels = set(_match_synonyms(text_norm, _TYPE_RX))
    ce = profile.get("company_experience") or {}
    if ce.get("multinational") in (1, "1", True):
        labels.add("International Corporate")
    if ce.get("sme") in (1, "1", True):
        labels.add("Small   up to $50m")
    for w in profile.get("work_history") or []:
        ct = (w.get("company_type") or "").lower()
        if ct == "multinational" or ct == "large":
            labels.add("International Corporate")
        elif ct == "sme":
            labels.add("Small   up to $50m")
        elif ct == "startup":
            labels.add("Owned Managed Company")
    return sorted(labels)


def _extract_soft(text_norm):
    return _match_synonyms(text_norm, _SOFT_RX)


def extract_candidate_skills(cand):
    """Extract, for one candidate, what it shows in every skill area.

    Returns {"Industry": [labels], "Function": [labels], "Issue": [labels],
             "Education": ordinal 0-5, "International": [countries],
             "Languages": [{"language","level","label"}], "Years": float,
             "Type": [labels], "Soft": [labels]}.
    """
    text_norm = _norm((cand.get("text") or "")[:config.EMBED_DOC_CHARS])
    profile = cand.get("profile") or {}
    return {
        "Industry": _extract_industry(text_norm, profile),
        "Function": _extract_function(text_norm, profile),
        "Issue": _extract_issue(text_norm, profile),
        "Education": _extract_education(text_norm, profile),
        "International": _extract_international(text_norm),
        "Languages": _extract_languages(text_norm, profile),
        "Years": _extract_years(text_norm, profile),
        "Type": _extract_type(text_norm, profile),
        "Soft": _extract_soft(text_norm),
    }


def _raw_value(sk, area):
    """The scalar raw value of an area's extraction (used for the bell curve)."""
    if area == "Industry":
        # distinct L1 industries matched (breadth), +0.2 per extra leaf
        l1s = {label.split(" ", 1)[0] for label in sk["Industry"]
               if re.match(r"^\d{4} ", label)}
        return len(l1s) + 0.2 * max(len(sk["Industry"]) - len(l1s), 0)
    if area == "Function":
        l1s = {label.split(" ", 1)[0] for label in sk["Function"]
               if re.match(r"^\d{3} ", label)}
        return len(l1s) + 0.2 * max(len(sk["Function"]) - len(l1s), 0)
    if area == "Issue":
        return len(sk["Issue"])
    if area == "Education":
        return float(sk["Education"])
    if area == "International":
        return len(sk["International"])
    if area == "Languages":
        return float(len(sk["Languages"]))
    if area == "Years":
        return float(sk["Years"])
    if area == "Type":
        return len(sk["Type"])
    if area == "Soft":
        return len(sk["Soft"])
    return 0.0


def _describe(sk, area):
    """Human-readable summary of the area extraction for one candidate."""
    if area == "Education":
        edu = sk.get("Education") or 0
        return EDUCATION_LABELS.get(edu, "None") if edu else "None"
    if area == "Languages":
        return ", ".join(f"{l['language'].title()} ({l['level']})" for l in sk.get("Languages") or []) or "None"
    if area == "Years":
        return f"{sk.get('Years', 0):g} years"
    return ", ".join(sk.get(area) or []) or "None"


_LIST_AREAS = ("Industry", "Function", "Issue", "International", "Type", "Soft")


def _evidence_comment(cand_skills, area, langs, cross=None):
    """Short 'what the CV actually shows' note for one requirement's verdict.

    Languages name the target language with a readable level (e.g. "French C1").
    List areas (Industry, Function, Issue, …) prefer the taxonomy labels the
    requirement itself cross-referenced — the CV labels that match the words of
    the requirement — falling back to the candidate's area summary; Years /
    Education are scalar ("28 years", "Master Degree").
    """
    if area == "Languages" and langs:
        return ", ".join(
            f"{lang.title()} {LANG_LEVEL_LABELS.get(_language_level_for(cand_skills, lang), 'not stated')}"
            for lang in langs)
    if area in _LIST_AREAS:
        got = list(cand_skills.get(area) or [])
        if cross and cross.get(area):
            wanted = {_norm(x) for x in cross[area]}
            hit = [x for x in got if _norm(x) in wanted]
            if hit:
                got = hit
        if len(got) > 8:
            got = got[:8] + ["…"]
        return ", ".join(got) or "None"
    return _describe(cand_skills, area)


# ---------------------------------------------------------------------------
# Bell-curve scoring (van der Waerden normal scores)
# ---------------------------------------------------------------------------
def _normal_ppf(p):
    """Inverse normal CDF (Acklam approximation), p in (0, 1)."""
    a = (-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00)
    b = (-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01)
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00)
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00)
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
               (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
    q = math.sqrt(-2 * math.log(1 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
           ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)


def bell_scores(raw_values):
    """Map a list of raw values to bell-curve scores (0-100).

    Van der Waerden normal scores: ranks -> quantiles of a standard normal,
    then score = 50 + 25*z, clamped to [1, 100]. The pool's scores therefore
    follow a bell shape — most candidates around 50, few near the extremes —
    which is the "grading on the curve" rule. Ties share the same score.
    """
    n = len(raw_values)
    if n == 0:
        return {}
    order = sorted(range(n), key=lambda i: raw_values[i])
    scores = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and raw_values[order[j + 1]] == raw_values[order[i]]:
            j += 1
        # average rank of the tie group -> percentile p = (avg_rank - 0.5) / n
        avg_rank = (i + j) / 2 + 1
        p = (avg_rank - 0.5) / n
        z = _normal_ppf(max(1e-6, min(1 - 1e-6, p)))
        score = round(50 + 25 * z)
        score = max(1, min(100, score))
        for k in range(i, j + 1):
            scores[order[k]] = score
        i = j + 1
    return [scores[i] for i in range(n)]


def score_pool(candidates, force=False, progress_cb=None):
    """Extract skills for every candidate and grade each area on a bell curve.

    Cached at data/candidate_skills.json + data/pool_scores.json (keyed by
    candidate id), so repeated runs are instant. Returns:
        {"skills": {cid: {area: [...]}}, "raw": {cid: {area: float}},
         "bell": {cid: {area: 1-100}}, "areas": AREAS,
         "stats": {area: {"min","p25","median","mean","p75","max","n"}}}
    """
    skills, raw = {}, {}
    cache = {}
    if not force and CANDIDATE_SKILLS_FILE.exists():
        try:
            cache = json.loads(CANDIDATE_SKILLS_FILE.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    done, total = 0, len(candidates)
    for c in candidates:
        cid = c["id"]
        cached = cache.get(cid)
        if cached and not force:
            skills[cid] = cached
        else:
            skills[cid] = extract_candidate_skills(c)
        raw[cid] = {area: _raw_value(skills[cid], area) for area in AREAS}
        done += 1
        if progress_cb and (done % 25 == 0 or done == total):
            progress_cb(done, total, f"Extracting skills from CVs ({done}/{total})")

    # bell curve per area over the whole pool
    bell = {}
    stats = {}
    for area in AREAS:
        vals = [raw[cid][area] for cid in raw]
        sc = bell_scores(vals)
        for i, cid in enumerate(raw):
            bell.setdefault(cid, {})[area] = sc[i]
        vv = [v for v in vals if v > 0] or [0]
        stats[area] = {
            "min": round(min(vals), 2), "p25": round(sorted(vals)[len(vals) // 4], 2),
            "median": round(sorted(vals)[len(vals) // 2], 2),
            "mean": round(mean(vals), 2), "p75": round(sorted(vals)[3 * len(vals) // 4], 2),
            "max": round(max(vals), 2),
            "mean_nonzero": round(mean(vv), 2),
            "n": len(vals),
        }

    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    CANDIDATE_SKILLS_FILE.write_text(
        json.dumps(skills, ensure_ascii=False), encoding="utf-8")
    POOL_SCORES_FILE.write_text(
        json.dumps({"raw": raw, "bell": bell, "areas": AREAS, "stats": stats,
                    "built_at": time.time()},
                   ensure_ascii=False), encoding="utf-8")
    return {"skills": skills, "raw": raw, "bell": bell, "areas": AREAS, "stats": stats}


def load_pool_scores():
    """Load a previously computed pool (or None).

    Reattaches the per-candidate skill extractions (data/candidate_skills.json)
    so the collector has the labels to describe and the language levels to
    compare against min/max markers.
    """
    if not POOL_SCORES_FILE.exists():
        return None
    try:
        d = json.loads(POOL_SCORES_FILE.read_text(encoding="utf-8"))
        d["areas"] = d.get("areas") or AREAS
        try:
            d["skills"] = json.loads(CANDIDATE_SKILLS_FILE.read_text(encoding="utf-8"))
        except Exception:
            d["skills"] = {}
        return d
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Cross-referencing a requirement against every skill type
# ---------------------------------------------------------------------------
def cross_reference(text):
    """Map a requirement's words to taxonomy entries in EVERY skill area.

    Returns {"Industry": [labels], "Function": [labels], ..., "Languages": [...]}
    — i.e. the skill types the requirement touches.
    """
    tn = _norm(text)
    out = {}
    out["Industry"] = _match_synonyms(tn, _INDUSTRY_RX)
    out["Function"] = _match_synonyms(tn, _FUNCTION_RX)
    out["Issue"] = _match_synonyms(tn, _ISSUE_RX)
    edu_lvl = _education_level(tn)
    out["Education"] = [EDUCATION_LABELS[edu_lvl]] if edu_lvl else []
    out["International"] = sorted({c for rx, c in _COUNTRY_RX if rx.search(tn)})
    out["Languages"] = [name.title() for name, rx in _LANG_TERMS.items() if rx.search(tn)]
    out["Years"] = sorted({f"{m.group(0)}" for m in re.finditer(
        r"\b\d{1,2}\s*(?:\+|plus)?\s*(?:years|years'|yrs|anni)\b", tn)})
    out["Type"] = _match_synonyms(tn, _TYPE_RX)
    out["Soft"] = _match_synonyms(tn, _SOFT_RX)
    return out


# Area detection heuristics: requirement text -> primary skill type
_AREA_HINTS = [
    ("Languages", lambda t: bool(re.search(
        r"\b(?:language|lingua|lingue|langue|fran\w*ais|francese|french|italian|italiano|"
        r"english|inglese|german|tedesco|spanish|spagnolo|fluen\w*|madrelingua|native|"
        r"c1|c2|b2|b1|a2|a1|speak|parl\w*)\b", t))),
    ("Education", lambda t: bool(re.search(
        r"\b(?:degree|laurea|bachelor|master|mba|phd|diploma|liceo|education|"
        r"formazione|universit\w*|graduat\w*)\b", t))),
    ("Years", lambda t: bool(re.search(r"\b\d{1,2}\s*(?:\+|plus)?\s*(?:years|yrs|anni|years')\b", t))),
    ("Type", lambda t: bool(re.search(
        r"\b(?:multinational|multinazionale|listed|quotata|sme|pmi|corporate|"
        r"startup|start-up|private equity|public company|family)\b", t))),
    ("International", lambda t: bool(re.search(
        r"\b(?:international|estero|abroad|country|paesi|france|francia|germany|germania|"
        r"china|cina|spain|spagna|usa|uk|america|europe|europa)\b", t))),
    ("Function", lambda t: bool(re.search(
        r"\b(?:cfo|chief financial|finance director|direttore finanziario|controller|controlling|"
        r"management control|audit|financial|accounting|amministrazione|ceo|general manager|"
        r"managing director|operations|supply chain|procurement|plant manager|sales director|"
        r"marketing director|hr director|head of|director|manager)\b", t))),
    ("Issue", lambda t: bool(re.search(
        r"\b(?:m&a|merger|acquisition|turnaround|restructur|ristruttur|erp|sap|cost cutting|"
        r"cost reduction|due diligence|ipo|carve|outsourcing|offshoring|greenfield|change "
        r"management|digital|lean|six sigma|profit|performance|transformation|reorganization|"
        r"working capital|refinanc|closure|interim|vacancy|turnaround|cost control)\b", t))),
    ("Soft", lambda t: bool(re.search(
        r"\b(?:leadership|team building|communication|strategic|analytical|networker|"
        r"entrepreneur|flexible|negotiat\w*|presentation|stakeholder|soft skill)\b", t))),
    ("Industry", lambda t: bool(re.search(
        r"\b(?:fashion|moda|food|alimentar|automotive|pharma|pharmaceutical|farmaceutic|"
        r"chemical|chimic|retail|logistic|bank|banca|insurance|assicurazion|energy|energia|"
        r"industrial|industry|manufactur|manifattur|textile|tessile|construction|costruzion|media|"
        r"telecom|luxury|lusso|machinery|macchin|metal|steel|acciaio|consumer|fmcg|sector)\b", t))),
]


def detect_area(text):
    """Best-guess primary skill type for a requirement, or None."""
    t = _norm(text)
    hits = [area for area, fn in _AREA_HINTS if fn(t)]
    if not hits:
        return None
    return hits[0]


# ---------------------------------------------------------------------------
# The collector: brief -> per-candidate verdicts -> ranking
# ---------------------------------------------------------------------------
def _parse_minmax(value, area, text):
    """Convert a min/max string to a comparable number for the area, or None."""
    if value is None:
        return None
    s = str(value).strip().lower()
    if not s:
        return None
    if area == "Languages":
        m = re.search(r"\b([a-c][12])\b", s)
        if m:
            return CEFR_ORDER[m.group(1)]
        for word, lvl in WORD_LEVEL_ORDER.items():
            if re.search(r"\b" + word.replace(" ", r"\s+") + r"\b", s):
                return lvl
        return None
    if area == "Education":
        lvl = _education_level(_norm(s))
        if lvl:
            return lvl
        m = re.search(r"\b(mba|phd|master|bachelor|diploma|high school)\b", s)
        if m:
            return _education_level(m.group(1))
        return None
    m = re.search(r"\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def _language_level_for(cand_skills, lang):
    """CEFR ordinal (0-6) of a specific language for a candidate, or 0."""
    for l in cand_skills.get("Languages") or []:
        if l["language"] == lang:
            return l["level"]
    return 0


def _requirement_raw(cand_skills, pool, cid, area, langs):
    """The raw value used for the requirement verdict (area-aware)."""
    if area == "Languages" and langs:
        return _language_level_for(cand_skills, langs[0])
    return pool["raw"][cid][area]


def _verdict(cand_skills, pool, cid, area, min_v, max_v, langs, min_s=None, max_s=None,
             cross=None):
    """Compute {score, met, raw, comment, note} for one requirement vs one candidate.

    ``comment`` carries the evidence (what the CV shows in that skill area) plus
    the min/max marker status, e.g. "French C1 — meets min B2" or "28 years —
    below min 10 years".
    """
    raw = _requirement_raw(cand_skills, pool, cid, area, langs)
    bell = pool["bell"][cid][area]
    score = float(bell)
    comment = _evidence_comment(cand_skills, area, langs, cross)
    if min_v is not None and raw < min_v:
        score, met = 0.0, 0
        note = f"below minimum ({raw:g} < {min_v:g})"
        comment += f" — below min {min_s or min_v}"
    elif max_v is not None and raw > max_v:
        score, met = 100.0, 1
        note = f"exceeds maximum ({raw:g} > {max_v:g}) — ceiling met"
        comment += f" — above max {max_s or max_v}"
    else:
        if min_v is not None and raw >= min_v:
            score = max(score, 50.0)  # meeting the bar is at least a pass
        if max_v is not None and raw <= max_v and max_v > 0:
            score = max(score, 100.0 * raw / max_v)
        met = score >= 50
        note = ""
        if min_v is not None:
            comment += f" — meets min {min_s or min_v}"
        elif max_v is not None:
            comment += f" — within max {max_s or max_v}"
    return {"score": round(max(0.0, min(100.0, score))), "met": int(met),
            "raw": round(raw, 2), "bell": int(bell), "note": note,
            "comment": comment}


def run_collector(general, items, candidates, pool=None, progress_cb=None,
                  save=True):
    """Score every candidate against the collector brief and rank them.

    items: list of {"text", "level" ("essential"/"important"/"nice_to_have"),
                    "area" (area name or None/"Auto"), "min_value", "max_value"}.

    Returns the ranked results (each with per-item verdicts) plus the resolved
    items (with detected area and cross-reference). With save=True (default),
    also persists a copy to data/collector_results.json for the app to
    restore; tests pass save=False so they never touch the real file.
    """
    if pool is None:
        pool = load_pool_scores()
    if pool is None:
        raise ValueError("No pool scores yet — run scripts/collector.py --score first.")

    resolved = []
    for it in items:
        text = (it.get("text") or "").strip()
        if not text:
            continue
        area = it.get("area") or "Auto"
        if area in (None, "", "Auto", "auto"):
            area = detect_area(text) or "Industry"
        cross = cross_reference(text)
        langs = [l.lower() for l in cross.get("Languages") or []]
        min_v = _parse_minmax(it.get("min_value"), area, text)
        max_v = _parse_minmax(it.get("max_value"), area, text)
        resolved.append({
            "text": text, "level": it.get("level") or "nice_to_have",
            "area": area, "min_value": min_v, "max_value": max_v,
            "min_s": (str(it.get("min_value") or "").strip()) or None,
            "max_s": (str(it.get("max_value") or "").strip()) or None,
            "cross": cross, "langs": langs,
        })

    results = []
    done, total = 0, len(candidates)
    for c in candidates:
        cid = c["id"]
        cand_skills = pool["skills"].get(cid, {})
        verdicts, ess = {}, 0
        for i, it in enumerate(resolved):
            v = _verdict(cand_skills, pool, cid, it["area"], it["min_value"],
                         it["max_value"], it["langs"], it.get("min_s"), it.get("max_s"),
                         it.get("cross"))
            verdicts[f"R{i + 1}"] = v
            if v["met"] and it["level"] == "essential":
                ess += 1
        results.append({
            "id": cid, "name": c.get("name", "?"), "language": c.get("language", ""),
            "files": c.get("files", []), "criteria": verdicts,
            "skills": {a: _describe(cand_skills, a) for a in AREAS},
        })
        done += 1
        if progress_cb and (done % 25 == 0 or done == total):
            progress_cb(done, total, f"Scoring against the brief ({done}/{total})")

    # ranking: essentials met desc, then weighted (imp=3, nice=1), then avg score
    for r in results:
        ess = [v for k, v in r["criteria"].items()
               if resolved[int(k[1:]) - 1]["level"] == "essential"]
        imp = [v for k, v in r["criteria"].items()
               if resolved[int(k[1:]) - 1]["level"] == "important"]
        nic = [v for k, v in r["criteria"].items()
               if resolved[int(k[1:]) - 1]["level"] == "nice_to_have"]
        r["essentials_met"] = sum(1 for v in ess if v["met"])
        r["important_met"] = sum(1 for v in imp if v["met"])
        r["nice_met"] = sum(1 for v in nic if v["met"])
        r["weighted"] = 3 * r["important_met"] + r["nice_met"]
        r["avg_score"] = round(mean([v["score"] for v in r["criteria"].values()]), 1)
    results.sort(key=lambda r: (-r["essentials_met"], -r["weighted"], -r["avg_score"],
                                r["name"].lower()))
    for i, r in enumerate(results, 1):
        r["rank"] = i

    payload = {
        "general": general or "", "items": resolved, "ranked": results,
        "pool_size": len(candidates), "areas": AREAS,
        "timestamp": time.time(),
    }
    if save:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        COLLECTOR_RESULTS_FILE.write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return payload
