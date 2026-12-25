import asyncio
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import uuid as uuid_lib
from urllib.parse import quote
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from typing import List

import httpx
from fastapi import APIRouter, Request, Form, Depends, UploadFile, File, Query
from fastapi.responses import RedirectResponse, HTMLResponse, StreamingResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from ..database import get_db, sqlite_pot
from ..models import Clan, Clanarina, Aktivnost, Nastavitev, ClanVloga
from ..auth import require_login, is_admin, is_editor
from ..config import get_nastavitev, get_tipi_clanstva, get_operaterski_razredi
from ..csrf import get_csrf_token, csrf_protect
from ..audit_log import log_akcija

router = APIRouter(prefix="/izvoz")
templates = Jinja2Templates(directory="app/templates")
templates.env.globals["csrf_token"] = get_csrf_token

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
DOVOLJENE_PRIPONE = {".xlsx"}
TMP_DIR = "data/tmp"


def _ascii_ime(vrednost: str) -> str:
    """Sanitizira niz za uporabo v Content-Disposition (samo ASCII alfanumerični znaki in -)."""
    return re.sub(r"[^A-Za-z0-9\-]", "_", vrednost or "")

# ---------------------------------------------------------------------------
# ZRS izvoz – konfigurabilni stolpci, mapiranja, transformacije
# ---------------------------------------------------------------------------

ZRS_CONFIG_KEY = "zrs_izvoz_config"

# Definicija stolpcev ZRS izvoza (fiksni kljuci, nastavljiva imena/vrstni red/vkljuci)
ZRS_STOLPCI_DEF: list[dict] = [
    {"kljuc": "es",           "privzeti_naziv": "ES",                                  "privzeto_vkljuci": True},
    {"kljuc": "priimek",      "privzeti_naziv": "Priimek",                             "privzeto_vkljuci": True},
    {"kljuc": "ime",          "privzeti_naziv": "Ime",                                 "privzeto_vkljuci": True},
    {"kljuc": "klicni_znak",  "privzeti_naziv": "Klicni znak",                        "privzeto_vkljuci": True},
    {"kljuc": "naslov_ulica", "privzeti_naziv": "Naslov - ulica/naselje",              "privzeto_vkljuci": True},
    {"kljuc": "naslov_posta", "privzeti_naziv": "Naslov - pošta",                     "privzeto_vkljuci": True},
    {"kljuc": "tip_clanstva", "privzeti_naziv": "Tip članstva",                       "privzeto_vkljuci": True},
    {"kljuc": "nosilci",      "privzeti_naziv": "Klicni znak nosilci druž. članstva", "privzeto_vkljuci": True},
    {"kljuc": "op_razred",    "privzeti_naziv": "Operaterski razred",                 "privzeto_vkljuci": True},
]

# Privzeto mapiranje tipov članstva: interni naziv → ZRS naziv (prazno = izključi iz izvoza)
ZRS_TIPI_PRIVZETO: dict[str, str] = {
    "Osebni":       "Osebni",
    "Družinski":    "Družinski",
    "Mladi":        "Mladi-18 let",
    "Invalid":      "Invalid",
    "Simpatizerji": "",   # privzeto izključeni
}

_ZRS_COLUMN_WIDTHS: dict[str, int] = {
    "es": 8, "priimek": 18, "ime": 15, "klicni_znak": 12,
    "naslov_ulica": 30, "naslov_posta": 20, "tip_clanstva": 20,
    "nosilci": 22, "op_razred": 16,
}


def _zrs_config_privzeto(db: Session) -> dict:
    """Vrne privzeto ZRS konfiguracijo glede na trenutne nastavitve."""
    tipi = get_tipi_clanstva(db)
    razredi = get_operaterski_razredi(db)
    return {
        "uppercase": True,
        "stolpci": [
            {"kljuc": d["kljuc"], "naziv": d["privzeti_naziv"],
             "vrstni_red": i + 1, "vkljuci": d["privzeto_vkljuci"]}
            for i, d in enumerate(ZRS_STOLPCI_DEF)
        ],
        "tipi": {t: ZRS_TIPI_PRIVZETO.get(t, t) for t in tipi},
        "razredi": {r: r for r in razredi},
    }


def _get_zrs_config(db: Session) -> dict:
    """Prebere ZRS konfiguracijo iz baze (JSON). Ob manjkajočem ali neveljavnem zapisu vrne privzeto."""
    raw = get_nastavitev(db, ZRS_CONFIG_KEY, "")
    if raw:
        try:
            return json.loads(raw)
        except Exception:
            pass
    return _zrs_config_privzeto(db)


def _zrs_vrednost(clan: Clan, kljuc: str, zap_st: int, config: dict):
    """Vrne vrednost stolpca za danega člana z aplikacijo mappingov in uppercase transformacije."""
    tipi: dict = config.get("tipi", {})
    razredi: dict = config.get("razredi", {})
    uppercase: bool = config.get("uppercase", False)

    if kljuc == "es":
        return clan.es_stevilka if clan.es_stevilka else zap_st  # integer – brez uppercase

    val_map: dict[str, str] = {
        "priimek":      clan.priimek or "",
        "ime":          clan.ime or "",
        "klicni_znak":  clan.klicni_znak or "",
        "naslov_ulica": clan.naslov_ulica or "",
        "naslov_posta": clan.naslov_posta or "",
        "tip_clanstva": tipi.get(clan.tip_clanstva or "", clan.tip_clanstva or ""),
        "nosilci":      clan.klicni_znak_nosilci or "",
        "op_razred":    razredi.get(clan.operaterski_razred or "", clan.operaterski_razred or ""),
    }
    val = val_map.get(kljuc, "")
    return val.upper() if uppercase and val else val


# ---------------------------------------------------------------------------
# Uvoz iz Excel – privzeta mapiranja stolpcev Excel → polja baze
# ---------------------------------------------------------------------------

# Privzeta mapiranja stolpcev Excel → polja baze (vejica = alternativna imena)
UVOZ_STOLPCI_PRIVZETO: dict[str, str] = {
    "priimek":            "priimek",
    "ime":                "ime",
    "klicni_znak":        "klicni znak",
    "tip_clanstva":       "tip članstva, tip clanstva, tip",
    "veljavnost_rd":      "veljavnost",
    "naslov_ulica":       "naslov - ulica/naselje, ulica",
    "naslov_posta":       "naslov - pošta, naslov - posta, pošta",
    "nosilci":            "klicni znak nosilci, nosilci",
    "operaterski_razred": "operaterski razred, operaterski",
    "mobilni":            "mobilni telefon, mobilni",
    "telefon_doma":       "telefon doma",
    "email":              "elektronska posta, e-mail, email",
    "soglasje":           "soglasje op, soglasje",
    "izjava":             "izjava",
    "es_stevilka":        "ES številka, es stevilka, es",
    "opombe":             "opombe",
}


def _get_uvoz_mapping(db: Session) -> dict[str, list[str]]:
    """Prebere mapiranje stolpcev iz nastavitev baze. Vrednosti ločene z vejico."""
    result: dict[str, list[str]] = {}
    for kljuc, privzeto in UVOZ_STOLPCI_PRIVZETO.items():
        vrednost = get_nastavitev(db, f"uvoz_stolpec_{kljuc}", privzeto)
        result[kljuc] = [s.strip() for s in vrednost.split(",") if s.strip()]
    return result


# ---------------------------------------------------------------------------
# Uvoz plačil – privzeta mapiranja stolpcev Excel → polja
# ---------------------------------------------------------------------------

UVOZ_PLACILA_STOLPCI_PRIVZETO: dict[str, str] = {
    "priimek":   "priimek",
    "ime":       "ime",
    "datum":     "datum plačila, datum",
    "znesek":    "znesek",
    "referenca": "referenca, sklic, ref",
}

KLJUCI_UVOZ_PLACILA = [
    ("uvoz_placila_priimek",   "Priimek"),
    ("uvoz_placila_ime",       "Ime"),
    ("uvoz_placila_datum",     "Datum plačila"),
    ("uvoz_placila_znesek",    "Znesek"),
    ("uvoz_placila_referenca", "Referenca (opcijsko)"),
]


def _get_uvoz_placila_mapping(db: Session) -> dict[str, list[str]]:
    """Prebere mapiranje stolpcev plačil iz nastavitev baze."""
    result: dict[str, list[str]] = {}
    for field, privzeto in UVOZ_PLACILA_STOLPCI_PRIVZETO.items():
        vrednost = get_nastavitev(db, f"uvoz_placila_{field}", privzeto)
        result[field] = [s.strip() for s in vrednost.split(",") if s.strip()]
    return result


def _parse_datum_celice(v) -> date | None:
    """Razčleni vrednost Excel celice v datum (datetime, date ali niz)."""
    if v is None:
        return None
    if hasattr(v, "date"):
        return v.date()
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d. %m. %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


_RE_REFERENCA = re.compile(r'si00\s*(\d+)-\d{4}', re.IGNORECASE)


def _parse_referenca(vrednost) -> int | None:
    """Razčleni SI00 referenco UPN QR in vrne ID ali None.

    Podprt format: ``SI00 1234-2026`` ali ``SI00 0056-2026``.
    """
    if not vrednost:
        return None
    m = _RE_REFERENCA.search(str(vrednost).strip())
    return int(m.group(1)) if m else None


def _najdi_clana_po_referenci(ref_id: int, db: Session) -> Clan | None:
    """Poišče člana po ID-ju iz reference; fallback na ES številko."""
    clan = db.query(Clan).filter(Clan.id == ref_id).first()
    if clan:
        return clan
    return db.query(Clan).filter(Clan.es_stevilka == ref_id).first()


def _parse_excel_placila_pregled(
    vsebina: bytes, db: Session, mapping: dict[str, list[str]]
) -> tuple[list[dict], list[dict]]:
    """Parsira Excel plačil in vrne (za_uvoz, preskoceni) za predogled."""
    za_uvoz:    list[dict] = []
    preskoceni: list[dict] = []

    for headers, row in _vrstice_excel(vsebina):
        ref_raw   = _col(row, headers, *mapping.get("referenca", [])) if mapping.get("referenca") else ""
        ref_id    = _parse_referenca(ref_raw)
        priimek   = _col(row, headers, *mapping["priimek"])
        ime       = _col(row, headers, *mapping["ime"])

        if not ref_id and not priimek and not ime:
            continue

        priimek_n = (priimek or "").strip().title()
        ime_n     = (ime or "").strip().title()

        # Datum iz stolpca
        datum_val: date | None = None
        for i, h in enumerate(headers):
            if h and any(t.lower() in str(h).strip().lower() for t in mapping["datum"]):
                datum_val = _parse_datum_celice(row[i].value)
                break

        if not datum_val:
            preskoceni.append({
                "priimek": priimek_n, "ime": ime_n,
                "razlog": "Datum ni veljavno",
            })
            continue

        # Identifikacija člana: referenca ima prednost pred imenom
        clan: Clan | None = None
        metoda = "ime"
        if ref_id is not None:
            clan = _najdi_clana_po_referenci(ref_id, db)
            if clan:
                metoda = "referenca"
        if not clan and priimek_n and ime_n:
            clan = db.query(Clan).filter(
                Clan.priimek == priimek_n, Clan.ime == ime_n
            ).first()

        if not clan:
            preskoceni.append({
                "priimek": priimek_n, "ime": ime_n,
                "razlog": "Član ni najden",
            })
            continue

        leto = datum_val.year
        znesek = _col(row, headers, *mapping["znesek"])
        obstaja = db.query(Clanarina).filter(
            Clanarina.clan_id == clan.id, Clanarina.leto == leto
        ).first()

        za_uvoz.append({
            "priimek":       clan.priimek,
            "ime":           clan.ime,
            "leto":          leto,
            "datum_placila": datum_val,
            "znesek":        znesek,
            "posodobi":      obstaja is not None,
            "metoda":        metoda,
        })

    return za_uvoz, preskoceni


def _uvozi_placila_workbook(
    vsebina: bytes, db: Session, mapping: dict[str, list[str]]
) -> tuple[int, int]:
    """Uvozi plačila iz Excel. Vrne (uvozeni, preskoceni)."""
    uvozeni  = 0
    preskoceni = 0

    for headers, row in _vrstice_excel(vsebina):
        ref_raw = _col(row, headers, *mapping.get("referenca", [])) if mapping.get("referenca") else ""
        ref_id  = _parse_referenca(ref_raw)
        priimek = _col(row, headers, *mapping["priimek"])
        ime     = _col(row, headers, *mapping["ime"])

        if not ref_id and not priimek and not ime:
            continue

        priimek_n = (priimek or "").strip().title()
        ime_n     = (ime or "").strip().title()

        datum_val: date | None = None
        for i, h in enumerate(headers):
            if h and any(t.lower() in str(h).strip().lower() for t in mapping["datum"]):
                datum_val = _parse_datum_celice(row[i].value)
                break

        if not datum_val:
            preskoceni += 1
            continue

        # Identifikacija: referenca ima prednost
        clan: Clan | None = None
        if ref_id is not None:
            clan = _najdi_clana_po_referenci(ref_id, db)
        if not clan and priimek_n and ime_n:
            clan = db.query(Clan).filter(
                Clan.priimek == priimek_n, Clan.ime == ime_n
            ).first()

        if not clan:
            preskoceni += 1
            continue

        leto   = datum_val.year
        znesek = _col(row, headers, *mapping["znesek"]) or None

        obstoječe = db.query(Clanarina).filter(
            Clanarina.clan_id == clan.id, Clanarina.leto == leto
        ).first()
        if obstoječe:
            obstoječe.datum_placila = datum_val
            obstoječe.znesek        = znesek
        else:
            db.add(Clanarina(
                clan_id=clan.id, leto=leto,
                datum_placila=datum_val, znesek=znesek,
            ))
        uvozeni += 1

    db.commit()
    return uvozeni, preskoceni


# Labele za UI (kljuc brez "uvoz_stolpec_" predpone)
KLJUCI_UVOZ = [
    ("uvoz_stolpec_priimek",            "Priimek"),
    ("uvoz_stolpec_ime",                "Ime"),
    ("uvoz_stolpec_klicni_znak",        "Klicni znak"),
    ("uvoz_stolpec_tip_clanstva",       "Tip članstva"),
    ("uvoz_stolpec_veljavnost_rd",      "Veljavnost RD"),
    ("uvoz_stolpec_naslov_ulica",       "Naslov – ulica"),
    ("uvoz_stolpec_naslov_posta",       "Naslov – pošta"),
    ("uvoz_stolpec_nosilci",            "Klicni znak nosilci"),
    ("uvoz_stolpec_operaterski_razred", "Operaterski razred"),
    ("uvoz_stolpec_mobilni",            "Mobilni telefon"),
    ("uvoz_stolpec_telefon_doma",       "Telefon doma"),
    ("uvoz_stolpec_email",              "E-poštni naslov"),
    ("uvoz_stolpec_soglasje",           "Soglasje OP"),
    ("uvoz_stolpec_izjava",             "Izjava"),
    ("uvoz_stolpec_es_stevilka",        "ES številka"),
    ("uvoz_stolpec_opombe",             "Opombe"),
]


# ---------------------------------------------------------------------------
# Pomožne funkcije za branje Excel stolpcev
# ---------------------------------------------------------------------------

def _col(row, headers, *iskani) -> str:
    """Vrni vrednost prvega stolpca ki se ujema z enim od iskalnih nizov."""
    # 1. pass: natančno ujemanje
    for iskanje in iskani:
        for i, h in enumerate(headers):
            if h and str(h).strip().lower() == iskanje.lower():
                v = row[i].value
                return str(v).strip() if v is not None else ""
    # 2. pass: vsebuje (celo besedo)
    for iskanje in iskani:
        for i, h in enumerate(headers):
            if h:
                h_l = str(h).strip().lower()
                s_l = iskanje.lower()
                if re.search(r'(?<![a-zčšž])' + re.escape(s_l) + r'(?![a-zčšž])', h_l):
                    v = row[i].value
                    return str(v).strip() if v is not None else ""
    return ""


def _parse_rd(row, headers, iskani: list[str]) -> date | None:
    """Vrne datum veljavnosti RD ali None. iskani = seznam možnih imen stolpca."""
    for i, h in enumerate(headers):
        if h and any(t.lower() in str(h).strip().lower() for t in iskani):
            v = row[i].value
            if v:
                if hasattr(v, "date"):
                    return v.date()
                else:
                    try:
                        return datetime.strptime(str(v), "%Y-%m-%d").date()
                    except Exception:
                        pass
            break
    return None


def _parse_datum_placila(row, headers, leto: int) -> date | None:
    """Vrne datum plačila za izbrano leto ali None."""
    for i, h in enumerate(headers):
        if h and str(leto) in str(h):
            v = row[i].value
            if v:
                if hasattr(v, "date"):
                    return v.date()
                elif str(v).strip().lower() not in ("", "ne", "n", "0"):
                    try:
                        return datetime.strptime(str(v), "%Y-%m-%d").date()
                    except Exception:
                        return date(leto, 1, 1)
            break
    return None


class NapakaExcel(ValueError):
    pass


def _vrstice_excel(vsebina: bytes):
    """Napake pri odpiranju in lenem branju XLSX prestrežemo ob branju vrstic."""
    try:
        wb = load_workbook(io.BytesIO(vsebina), data_only=True, read_only=True)
        try:
            ime = next((ime for ime in wb.sheetnames if "Lista" in ime), wb.sheetnames[0])
            rows = wb[ime].iter_rows()
            headers = [cell.value for cell in next(rows, ())]
            if not any(headers):
                raise NapakaExcel("Datoteka je prazna ali nima naslovov stolpcev.")
            for row in rows:
                yield headers, row
        finally:
            wb.close()
    except NapakaExcel:
        raise
    except Exception as exc:
        raise NapakaExcel("Datoteke ni mogoče prebrati. Preverite, ali je veljavna datoteka .xlsx.") from exc


def _vrstice_clanov(vsebina: bytes, db: Session, mapping: dict[str, list[str]]):
    """Predogled in potrditev uporabita ista pravila za prepoznavanje dvojnikov."""
    imena = {(priimek.strip().title(), ime.strip().title())
             for priimek, ime in db.query(Clan.priimek, Clan.ime)}
    for headers, row in _vrstice_excel(vsebina):
        priimek = _col(row, headers, *mapping["priimek"]).title()
        ime = _col(row, headers, *mapping["ime"]).title()
        if not priimek or not ime:
            continue
        kljuc = (priimek, ime)
        obstaja = kljuc in imena
        imena.add(kljuc)
        yield headers, row, priimek, ime, obstaja


def _parse_excel_pregled(vsebina: bytes, db: Session, mapping: dict[str, list[str]]) -> tuple[list[dict], list[dict]]:
    tipi = get_tipi_clanstva(db)
    novi: list[dict] = []
    preskoceni: list[dict] = []

    for headers, row, priimek_n, ime_n, obstaja in _vrstice_clanov(vsebina, db, mapping):
        tip = _col(row, headers, *mapping["tip_clanstva"])
        if tip not in tipi:
            tip = tipi[0] if tipi else "Osebni"

        entry = {
            "priimek": priimek_n,
            "ime": ime_n,
            "klicni_znak": _col(row, headers, *mapping["klicni_znak"]).strip().upper() or "–",
            "tip_clanstva": tip,
            "veljavnost_rd": _parse_rd(row, headers, mapping["veljavnost_rd"]),
        }

        if obstaja:
            preskoceni.append(entry)
        else:
            novi.append(entry)

    return novi, preskoceni


def _uvozi_workbook(vsebina: bytes, db: Session, mapping: dict[str, list[str]]) -> tuple[int, int]:
    """Izvede dejanski uvoz članov iz Excel vsebine. Vrne (uvozeni, preskoceni)."""
    tipi = get_tipi_clanstva(db)
    uvozeni = 0
    preskoceni = 0

    for headers, row, priimek_n, ime_n, obstaja in _vrstice_clanov(vsebina, db, mapping):
        if obstaja:
            preskoceni += 1
            continue

        tip = _col(row, headers, *mapping["tip_clanstva"])
        if tip not in tipi:
            tip = tipi[0] if tipi else "Osebni"

        es_str = _col(row, headers, *mapping["es_stevilka"])
        try:
            es_stevilka = int(es_str) if es_str else None
        except (ValueError, TypeError):
            es_stevilka = None

        clan = Clan(
            priimek=priimek_n,
            ime=ime_n,
            klicni_znak=(_col(row, headers, *mapping["klicni_znak"]).strip().upper() or None),
            naslov_ulica=_col(row, headers, *mapping["naslov_ulica"]) or None,
            naslov_posta=_col(row, headers, *mapping["naslov_posta"]) or None,
            tip_clanstva=tip,
            klicni_znak_nosilci=_col(row, headers, *mapping["nosilci"]) or None,
            operaterski_razred=_col(row, headers, *mapping["operaterski_razred"]) or None,
            mobilni_telefon=_col(row, headers, *mapping["mobilni"]) or None,
            telefon_doma=_col(row, headers, *mapping["telefon_doma"]) or None,
            elektronska_posta=_col(row, headers, *mapping["email"]) or None,
            soglasje_op=_col(row, headers, *mapping["soglasje"]) or None,
            izjava=_col(row, headers, *mapping["izjava"]) or None,
            veljavnost_rd=_parse_rd(row, headers, mapping["veljavnost_rd"]),
            es_stevilka=es_stevilka,
            opombe=_col(row, headers, *mapping["opombe"]) or None,
            aktiven=True,
        )
        db.add(clan)
        uvozeni += 1

    db.commit()
    return uvozeni, preskoceni


def _sestevki_placil(db: Session) -> list[dict]:
    """Vrne seštevke plačil po letu: leto, st_placnikov, skupaj_znesek, brez_zneska."""
    from collections import defaultdict
    vsa = db.query(Clanarina).filter(Clanarina.datum_placila != None).all()
    po_letu: dict = defaultdict(lambda: {"st_placnikov": 0, "skupaj": 0.0, "brez_zneska": 0})
    for c in vsa:
        po_letu[c.leto]["st_placnikov"] += 1
        if c.znesek and c.znesek.strip():
            try:
                po_letu[c.leto]["skupaj"] += float(c.znesek.replace(",", "."))
            except ValueError:
                po_letu[c.leto]["brez_zneska"] += 1
        else:
            po_letu[c.leto]["brez_zneska"] += 1
    return [
        {"leto": leto, **vrednosti}
        for leto, vrednosti in sorted(po_letu.items(), reverse=True)
    ]


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------

@router.get("", response_class=HTMLResponse)
async def izvoz_stran(request: Request, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    leto = date.today().year
    return templates.TemplateResponse(
        request,
        "izvoz/index.html",
        {
            "request": request,
            "user": user,
            "leto": leto,
            "sestevki": _sestevki_placil(db),
            "zrs_config": _get_zrs_config(db),
            "zrs_stolpci_def": ZRS_STOLPCI_DEF,
            "zrs_shranjeno": request.query_params.get("zrs_shranjeno") == "1",
            "is_admin": is_admin(user),
            "is_editor": is_editor(user),
        },
    )


@router.get("/zrs")
async def izvoz_zrs(
    request: Request,
    leto: int = 0,
    db: Session = Depends(get_db),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not leto:
        leto = date.today().year

    config = _get_zrs_config(db)

    # Tipi ki so vključeni v izvoz (neprazen ZRS naziv)
    vkljuceni_tipi = {t for t, zrs_t in config["tipi"].items() if zrs_t}

    placali_ids = {
        c.clan_id
        for c in db.query(Clanarina)
        .filter(Clanarina.leto == leto, Clanarina.datum_placila != None)
        .all()
    }

    if vkljuceni_tipi:
        clani = [
            c for c in db.query(Clan)
            .filter(Clan.aktiven == True, Clan.tip_clanstva.in_(vkljuceni_tipi))
            .order_by(Clan.priimek, Clan.ime)
            .all()
            if c.id in placali_ids
        ]
    else:
        clani = []

    # Stolpci v želenem vrstnem redu (samo vključeni)
    aktivni_stolpci = sorted(
        [s for s in config["stolpci"] if s["vkljuci"]],
        key=lambda s: s["vrstni_red"],
    )

    wb = Workbook()

    # Sheet 1: Podatki radiokluba
    ws_klub = wb.active
    ws_klub.title = "Podatki radiokluba"
    klub_ime = get_nastavitev(db, "klub_ime", "")
    klub_oznaka = get_nastavitev(db, "klub_oznaka", "")
    klub_naslov = get_nastavitev(db, "klub_naslov", "")
    klub_posta = get_nastavitev(db, "klub_posta", "")
    klub_email = get_nastavitev(db, "klub_email", "")
    ws_klub.append(["Ime radiokluba:", klub_ime])
    ws_klub.append(["Klicni znak:", klub_oznaka])
    ws_klub.append(["Naslov:", klub_naslov])
    ws_klub.append(["Pošta:", klub_posta])
    ws_klub.append(["E-pošta:", klub_email])
    ws_klub.append(["Leto prijave:", leto])
    ws_klub.column_dimensions["A"].width = 20
    ws_klub.column_dimensions["B"].width = 40

    # Sheet 2: Lista članov
    ws = wb.create_sheet("ListaClanov")
    header_font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="DDEEFF")
    ws.append([s["naziv"] for s in aktivni_stolpci])
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")

    for zap_st, clan in enumerate(clani, start=1):
        ws.append([_zrs_vrednost(clan, s["kljuc"], zap_st, config) for s in aktivni_stolpci])

    for ci, stolpec in enumerate(aktivni_stolpci, start=1):
        ws.column_dimensions[get_column_letter(ci)].width = _ZRS_COLUMN_WIDTHS.get(stolpec["kljuc"], 15)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"prijava_clanov_{leto}_{_ascii_ime(klub_oznaka)}.xlsx"
    ip = request.client.host if request.client else None
    log_akcija(db, user.get("uporabnisko_ime") if user else None, "izvoz_zrs",
               f"Leto {leto}", ip=ip)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/zrs-nastavitve")
async def zrs_nastavitve_shrani(
    request: Request,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    form = await request.form()

    uppercase = form.get("zrs_uppercase") == "1"

    tipi: dict[str, str] = {}
    i = 0
    while form.get(f"tip_kljuc_{i}") is not None:
        kljuc = str(form.get(f"tip_kljuc_{i}"))
        tipi[kljuc] = str(form.get(f"tip_vrednost_{i}", "")).strip()
        i += 1

    razredi: dict[str, str] = {}
    i = 0
    while form.get(f"razred_kljuc_{i}") is not None:
        kljuc = str(form.get(f"razred_kljuc_{i}"))
        razredi[kljuc] = str(form.get(f"razred_vrednost_{i}", "")).strip()
        i += 1

    stolpci: list[dict] = []
    i = 0
    while form.get(f"stolpec_kljuc_{i}") is not None:
        stolpci.append({
            "kljuc":      str(form.get(f"stolpec_kljuc_{i}")),
            "naziv":      str(form.get(f"stolpec_naziv_{i}", "")).strip(),
            "vrstni_red": int(form.get(f"stolpec_red_{i}", i + 1)),  # type: ignore[arg-type]
            "vkljuci":    form.get(f"stolpec_vkljuci_{i}") == "1",
        })
        i += 1

    config = {"uppercase": uppercase, "tipi": tipi, "razredi": razredi, "stolpci": stolpci}
    raw = json.dumps(config, ensure_ascii=False)

    n = db.query(Nastavitev).filter(Nastavitev.kljuc == ZRS_CONFIG_KEY).first()
    if n:
        n.vrednost = raw
    else:
        db.add(Nastavitev(kljuc=ZRS_CONFIG_KEY, vrednost=raw, opis="Konfiguracija ZRS izvoza (JSON)"))
    db.commit()
    log_akcija(db, user.get("uporabnisko_ime"), "zrs_nastavitve_urejene",
               ip=request.client.host if request.client else None)

    return RedirectResponse(url="/izvoz?zrs_shranjeno=1", status_code=302)


@router.get("/clani-filtrirani")
async def izvozi_filtrirane_clane(
    request: Request,
    q: str = "",
    tip: List[str] = Query(default=[]),
    aktiven: str = "",
    placal: str = "",
    rd: List[str] = Query(default=[]),
    operaterski_razred: List[str] = Query(default=[]),
    leto_placila: int = Query(default=0),
    db: Session = Depends(get_db),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_editor(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    from .clani import _filtriraj_clane
    danes = date.today()
    kmalu_meja = danes + timedelta(days=180)
    leto_ef = leto_placila if leto_placila else danes.year

    clani = _filtriraj_clane(db, q=q, tip=tip, aktiven=aktiven, rd=rd,
                              operaterski_razred=operaterski_razred,
                              danes=danes, kmalu_meja=kmalu_meja)

    if placal in ("da", "ne"):
        placali_ids = {
            c.clan_id
            for c in db.query(Clanarina).filter(Clanarina.leto == leto_ef).all()
            if c.datum_placila is not None
        }
        if placal == "da":
            clani = [c for c in clani if c.id in placali_ids]
        else:
            clani = [c for c in clani if c.id not in placali_ids]

    wb = Workbook()
    ws = wb.active
    ws.title = "Clani"
    header_font = Font(bold=True)

    headers = [
        "ID", "Priimek", "Ime", "Klicni znak", "Naslov - ulica/naselje",
        "Naslov - pošta", "Tip članstva", "Klicni znak nosilci",
        "Operaterski razred", "Mobilni telefon", "Telefon doma",
        "E-pošta", "Soglasje OP", "Izjava", "Veljavnost RD",
        "ES številka", "Aktiven", "Opombe",
    ]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = header_font

    for clan in clani:
        ws.append([
            clan.id,
            clan.priimek,
            clan.ime,
            clan.klicni_znak or "",
            clan.naslov_ulica or "",
            clan.naslov_posta or "",
            clan.tip_clanstva,
            clan.klicni_znak_nosilci or "",
            clan.operaterski_razred or "",
            clan.mobilni_telefon or "",
            clan.telefon_doma or "",
            clan.elektronska_posta or "",
            clan.soglasje_op or "",
            clan.izjava or "",
            clan.veljavnost_rd.isoformat() if clan.veljavnost_rd else "",
            clan.es_stevilka or "",
            "Da" if clan.aktiven else "Ne",
            clan.opombe or "",
        ])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    today = date.today().isoformat()
    ip = request.client.host if request.client else None
    log_akcija(db, user.get("uporabnisko_ime") if user else None, "izvoz_clani_filtrirani", ip=ip)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="clani_izvoz_{today}.xlsx"'},
    )


@router.get("/backup-excel")
async def backup_excel(request: Request, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    clani = db.query(Clan).order_by(Clan.priimek, Clan.ime).all()

    wb = Workbook()
    ws = wb.active
    ws.title = "Clani"
    header_font = Font(bold=True)

    # Glava
    headers = [
        "ID", "Priimek", "Ime", "Klicni znak", "Naslov - ulica/naselje",
        "Naslov - pošta", "Tip članstva", "Klicni znak nosilci",
        "Operaterski razred", "Mobilni telefon", "Telefon doma",
        "E-pošta", "Soglasje OP", "Izjava", "Veljavnost RD",
        "ES številka", "Aktiven", "Opombe",
    ]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = header_font

    for clan in clani:
        ws.append([
            clan.id,
            clan.priimek,
            clan.ime,
            clan.klicni_znak or "",
            clan.naslov_ulica or "",
            clan.naslov_posta or "",
            clan.tip_clanstva,
            clan.klicni_znak_nosilci or "",
            clan.operaterski_razred or "",
            clan.mobilni_telefon or "",
            clan.telefon_doma or "",
            clan.elektronska_posta or "",
            clan.soglasje_op or "",
            clan.izjava or "",
            clan.veljavnost_rd.isoformat() if clan.veljavnost_rd else "",
            clan.es_stevilka or "",
            "Da" if clan.aktiven else "Ne",
            clan.opombe or "",
        ])

    # Sheet za clanarine
    ws2 = wb.create_sheet("Clanarine")
    ws2.append(["ID", "Clan ID", "Priimek", "Ime", "Leto", "Datum plačila", "Znesek (€)", "Opombe"])
    ws2[1][0].font = header_font
    clanarine = db.query(Clanarina).order_by(Clanarina.clan_id, Clanarina.leto.desc()).all()
    clan_map = {c.id: c for c in clani}
    for c in clanarine:
        clan = clan_map.get(c.clan_id)
        ws2.append([
            c.id,
            c.clan_id,
            clan.priimek if clan else "",
            clan.ime if clan else "",
            c.leto,
            c.datum_placila.isoformat() if c.datum_placila else "",
            c.znesek or "",
            c.opombe or "",
        ])

    # Sheet za aktivnosti
    ws3 = wb.create_sheet("Aktivnosti")
    ws3.append(["ID", "Clan ID", "Priimek", "Ime", "Leto", "Datum aktivnosti", "Aktivnost", "Delovne ure"])
    ws3[1][0].font = header_font
    aktivnosti = db.query(Aktivnost).order_by(
        Aktivnost.clan_id, Aktivnost.leto.desc(), Aktivnost.datum.desc()
    ).all()
    for a in aktivnosti:
        clan = clan_map.get(a.clan_id)
        ws3.append([
            a.id,
            a.clan_id,
            clan.priimek if clan else "",
            clan.ime if clan else "",
            a.leto,
            a.datum.isoformat() if a.datum else "",
            a.opis,
            a.delovne_ure if a.delovne_ure is not None else "",
        ])

    # Sheet za vloge
    ws4 = wb.create_sheet("Vloge")
    ws4.append(["Priimek", "Ime", "Klicni znak", "Naziv", "Datum od", "Datum do", "Opombe"])
    ws4[1][0].font = header_font
    vloge = db.query(ClanVloga).order_by(ClanVloga.clan_id, ClanVloga.datum_od.desc()).all()
    for v in vloge:
        clan = clan_map.get(v.clan_id)
        ws4.append([
            clan.priimek if clan else "",
            clan.ime if clan else "",
            clan.klicni_znak or "" if clan else "",
            v.naziv,
            v.datum_od.isoformat() if v.datum_od else "",
            v.datum_do.isoformat() if v.datum_do else "",
            v.opombe or "",
        ])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    today = date.today().isoformat()
    ip = request.client.host if request.client else None
    log_akcija(db, user.get("uporabnisko_ime") if user else None, "izvoz_backup_excel", ip=ip)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="backup_clanstvo_{today}.xlsx"'},
    )


@router.get("/backup-db")
async def backup_db(request: Request, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    db_path = sqlite_pot()
    if not db_path or not os.path.exists(db_path):
        return RedirectResponse(url="/izvoz", status_code=302)

    # Konsistenten posnetek prek SQLite Online Backup API (varno tudi med pisanjem / WAL)
    tmp = tempfile.NamedTemporaryFile(prefix="backup_", suffix=".db", delete=False)
    tmp.close()
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp.name)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    today = date.today().isoformat()
    ip = request.client.host if request.client else None
    log_akcija(db, user.get("uporabnisko_ime") if user else None, "izvoz_backup_db", ip=ip)

    def iter_file():
        try:
            with open(tmp.name, "rb") as f:
                yield from f
        finally:
            os.remove(tmp.name)

    return StreamingResponse(
        iter_file(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="backup_clanstvo_{today}.db"'},
    )


def _shrani_predogled(request: Request, vrsta: str, vsebina: bytes) -> str:
    # V podpisani seji hranimo le omejeno število identifikatorjev za odprte zavihke.
    predogledi = request.session.setdefault("_predogledi", {})
    mapa = Path(TMP_DIR)
    mapa.mkdir(parents=True, exist_ok=True)
    oznaka = uuid_lib.uuid4().hex
    pripona = "json" if vrsta == "akos_api" else "xlsx"
    ime = f"{vrsta}_{oznaka}.{pripona}"
    (mapa / ime).write_bytes(vsebina)
    predogledi[oznaka] = ime
    if len(predogledi) > 10:
        staro_ime = predogledi.pop(next(iter(predogledi)))
        (mapa / staro_ime).unlink(missing_ok=True)
    return oznaka


def _prevzemi_predogled(request: Request, vrsta: str, oznaka: str) -> bytes | None:
    predogledi = request.session.get("_predogledi", {})
    ime = predogledi.get(oznaka)
    if not ime or not ime.startswith(f"{vrsta}_{oznaka}."):
        return None
    del predogledi[oznaka]
    pot = Path(TMP_DIR) / ime
    prevzeta = pot.with_name(f"{vrsta}_prevzeto_{oznaka}{pot.suffix}")
    try:
        # Samo ena sočasna potrditev lahko prevzame isto datoteko.
        pot.rename(prevzeta)
    except FileNotFoundError:
        return None
    try:
        return prevzeta.read_bytes()
    finally:
        prevzeta.unlink(missing_ok=True)


@router.get("/uvozi", response_class=HTMLResponse)
async def uvozi_stran(request: Request, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    return _stran_uvoza(request, db, user)


def _stran_uvoza(request: Request, db: Session, user: dict, **sporocila: str) -> Response:
    nas = {n.kljuc: n.vrednost for n in db.query(Nastavitev).filter(
        Nastavitev.kljuc.like("uvoz_stolpec_%")
    ).all()}
    for kljuc, _ in KLJUCI_UVOZ:
        if kljuc not in nas or not nas[kljuc]:
            field = kljuc[len("uvoz_stolpec_"):]
            nas[kljuc] = UVOZ_STOLPCI_PRIVZETO.get(field, "")

    placila_nas = {n.kljuc: n.vrednost for n in db.query(Nastavitev).filter(
        Nastavitev.kljuc.like("uvoz_placila_%")
    ).all()}
    for kljuc, _ in KLJUCI_UVOZ_PLACILA:
        if kljuc not in placila_nas or not placila_nas[kljuc]:
            field = kljuc[len("uvoz_placila_"):]
            placila_nas[kljuc] = UVOZ_PLACILA_STOLPCI_PRIVZETO.get(field, "")

    return templates.TemplateResponse(
        request,
        "izvoz/uvoz.html",
        {
            "request": request,
            "user": user,
            "is_admin": True,
            "kljuci_uvoz": KLJUCI_UVOZ,
            **sporocila,
            "uvoz_nas": nas,
            "uvoz_shranjeno": request.query_params.get("uvoz_shranjeno") == "1",
            "kljuci_uvoz_placila": KLJUCI_UVOZ_PLACILA,
            "placila_nas": placila_nas,
            "placila_shranjeno": request.query_params.get("placila_shranjeno") == "1",
        },
    )


@router.get("/uvozi/predloga.xlsx")
def predloga_clanov(request: Request, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    mapping = _get_uvoz_mapping(db)
    tipi = get_tipi_clanstva(db)
    primer = {
        "priimek": "Vzorčnik",
        "ime": "Ana",
        "klicni_znak": "S5TEST",
        "tip_clanstva": tipi[0] if tipi else "Osebni",
        "veljavnost_rd": date(2030, 6, 15),
        "naslov_ulica": "Vzorčna ulica 1",
        "naslov_posta": "6000 Koper",
        "mobilni": "040 000 000",
        "email": "ana@example.org",
        "opombe": "Primer vnosa",
    }
    wb = Workbook()
    wb.active.title = "ListaVsi"
    vzorec = wb.create_sheet("Primer")
    for ws in wb:
        ws.freeze_panes = "C2"
        for i, (polje, imena) in enumerate(mapping.items(), start=1):
            if not imena:
                continue
            glava = ws.cell(1, i, imena[0])
            glava.data_type = "s"
            glava.font = Font(bold=True, color="FFFFFF")
            glava.fill = PatternFill("solid", fgColor="203854")
            stolpec = ws.column_dimensions[get_column_letter(i)]
            vrednost = primer.get(polje)
            stolpec.width = max(16, len(imena[0]) + 4, len(str(vrednost)) + 3)
            if polje in ("mobilni", "telefon_doma"):
                stolpec.number_format = "@"
            if ws is vzorec and vrednost is not None:
                celica = ws.cell(2, i, vrednost)
                if isinstance(vrednost, str):
                    celica.data_type = "s"
                elif isinstance(vrednost, date):
                    celica.number_format = "dd.mm.yyyy"

    buf = io.BytesIO()
    wb.save(buf)
    return Response(
        buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="predloga_clanov.xlsx"'},
    )


@router.post("/uvozi-nastavitve")
async def uvozi_nastavitve_shrani(
    request: Request,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    form = await request.form()
    for kljuc, _ in KLJUCI_UVOZ:
        vrednost = str(form.get(kljuc, "")).strip()
        n = db.query(Nastavitev).filter(Nastavitev.kljuc == kljuc).first()
        if n:
            n.vrednost = vrednost
        else:
            db.add(Nastavitev(kljuc=kljuc, vrednost=vrednost))
    db.commit()
    log_akcija(db, user.get("uporabnisko_ime"), "uvoz_nastavitve_urejene",
               ip=request.client.host if request.client else None)
    return RedirectResponse(url="/izvoz/uvozi?uvoz_shranjeno=1", status_code=302)


@router.post("/uvozi", response_class=HTMLResponse)
async def uvozi_pregled(
    request: Request,
    datoteka: UploadFile = File(...),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    def _uvoz_err(napaka: str) -> Response:
        return _stran_uvoza(request, db, user, napaka=napaka)

    ime = (datoteka.filename or "").lower()
    if not any(ime.endswith(p) for p in DOVOLJENE_PRIPONE):
        return _uvoz_err("Dovoljena je samo datoteka .xlsx.")

    vsebina = await datoteka.read()
    if len(vsebina) > MAX_UPLOAD_BYTES:
        return _uvoz_err("Datoteka je prevelika (max 10 MB).")

    mapping = _get_uvoz_mapping(db)
    try:
        novi, preskoceni = _parse_excel_pregled(vsebina, db, mapping)
    except NapakaExcel as exc:
        return _uvoz_err(str(exc))
    if not novi and not preskoceni:
        return _uvoz_err("Ni podatkov za uvoz. Preverite naslove stolpcev in izpolnjene vrstice.")

    uvoz_uuid = _shrani_predogled(request, "clani", vsebina)

    return templates.TemplateResponse(
        request,
        "izvoz/uvoz-pregled.html",
        {
            "uvoz_uuid": uvoz_uuid,
            "request": request,
            "user": user,
            "is_admin": True,
            "novi": novi,
            "preskoceni": preskoceni,
        },
    )


@router.post("/uvozi-potrdi", response_class=HTMLResponse)
async def uvozi_potrdi(
    request: Request,
    uvoz_uuid: str = Form(""),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    vsebina = _prevzemi_predogled(request, "clani", uvoz_uuid)
    if vsebina is None:
        return _stran_uvoza(
            request, db, user,
            napaka="Predogled je potekel ali je že potrjen. Pripravite nov predogled.",
        )

    mapping = _get_uvoz_mapping(db)
    uvozeni, preskoceni_st = _uvozi_workbook(vsebina, db, mapping)
    ip = request.client.host if request.client else None
    log_akcija(
        db, user.get("uporabnisko_ime") if user else None,
        "uvoz_clanov",
        f"{uvozeni} uvoženih, {preskoceni_st} preskočenih",
        ip=ip,
    )
    return _stran_uvoza(
        request, db, user,
        sporocilo=f"Uvoz zaključen: {uvozeni} uvoženih, {preskoceni_st} preskočenih (duplikati).",
    )


@router.post("/uvozi-placila", response_class=HTMLResponse)
async def uvozi_placila_pregled(
    request: Request,
    datoteka: UploadFile = File(...),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    def _placila_err(napaka: str) -> Response:
        return _stran_uvoza(request, db, user, napaka_placila=napaka)

    ime = (datoteka.filename or "").lower()
    if not any(ime.endswith(p) for p in DOVOLJENE_PRIPONE):
        return _placila_err("Dovoljena je samo datoteka .xlsx.")

    vsebina = await datoteka.read()
    if len(vsebina) > MAX_UPLOAD_BYTES:
        return _placila_err("Datoteka je prevelika (max 10 MB).")

    mapping = _get_uvoz_placila_mapping(db)
    try:
        za_uvoz, preskoceni = _parse_excel_placila_pregled(vsebina, db, mapping)
    except NapakaExcel as exc:
        return _placila_err(str(exc))
    if not za_uvoz and not preskoceni:
        return _placila_err("Ni podatkov za uvoz. Preverite naslove stolpcev in izpolnjene vrstice.")

    uvoz_uuid = _shrani_predogled(request, "placila", vsebina)

    return templates.TemplateResponse(
        request,
        "izvoz/uvoz-placila-pregled.html",
        {
            "uvoz_uuid": uvoz_uuid,
            "request": request,
            "user": user,
            "is_admin": True,
            "za_uvoz": za_uvoz,
            "preskoceni": preskoceni,
        },
    )


@router.post("/uvozi-placila-potrdi", response_class=HTMLResponse)
async def uvozi_placila_potrdi(
    request: Request,
    uvoz_uuid: str = Form(""),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    vsebina = _prevzemi_predogled(request, "placila", uvoz_uuid)
    if vsebina is None:
        return _stran_uvoza(
            request, db, user,
            napaka_placila="Predogled je potekel ali je že potrjen. Pripravite nov predogled.",
        )

    mapping = _get_uvoz_placila_mapping(db)
    uvozeni, preskoceni_st = _uvozi_placila_workbook(vsebina, db, mapping)
    ip = request.client.host if request.client else None
    log_akcija(
        db, user.get("uporabnisko_ime") if user else None,
        "uvoz_placil",
        f"{uvozeni} uvoženih, {preskoceni_st} preskočenih",
        ip=ip,
    )
    return _stran_uvoza(
        request, db, user,
        sporocilo_placila=f"Uvoz plačil zaključen: {uvozeni} uvoženih, {preskoceni_st} preskočenih.",
    )


# ---------------------------------------------------------------------------
# AKOS uvoz veljavnosti RD
# ---------------------------------------------------------------------------

def _parse_akos_xml(xml_text: str) -> date | None:
    """Razčleni AKOS XML odgovor in vrne datum till ali None.

    Vrne None, če datum manjka, je neveljavnega formata ali starejši od 10 let
    (AKOS API vrne stare datume za potečene/neveljavne klicne znake).
    """
    try:
        root = ET.fromstring(xml_text.strip())
        till = root.findtext("HAM/till") or ""
        if not till.strip():
            return None
        parsed = datetime.strptime(till.strip(), "%d.%m.%Y").date()
        if parsed < date.today() - timedelta(days=365 * 10):
            return None
        return parsed
    except Exception:
        return None


async def _fetch_akos_all(klicni_znaki: list[str]) -> dict[str, date | None]:
    """Kliče AKOS API za vsak KZ. Vrne {kz_upper: datum_till | None}."""
    AKOS_BASE = "https://cept.akos-rs.si/"
    TIMEOUT = 10.0
    sem = asyncio.Semaphore(5)

    async def fetch_one(client: httpx.AsyncClient, kz: str) -> tuple[str, date | None]:
        async with sem:
            try:
                r = await client.get(f"{AKOS_BASE}{quote(kz, safe='')}", timeout=TIMEOUT)
                return kz, _parse_akos_xml(r.text)
            except Exception:
                return kz, None

    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(*[fetch_one(client, kz) for kz in klicni_znaki])
        return dict(results)


def _akos_api_pregled_iz_podatkov(
    db: Session, api_data: dict[str, date | None]
) -> tuple[list[dict], int]:
    """Iz {KZ_upper: till_date|None} zgradi isti pregled kot _parse_akos_pregled."""
    clani_s_kz = (
        db.query(Clan)
        .filter(Clan.aktiven == True, Clan.klicni_znak != None)
        .all()
    )
    posodobljeni: list[dict] = []
    brez_ujemanja = 0
    for c in clani_s_kz:
        kz = (c.klicni_znak or "").strip().upper()
        if kz in api_data and api_data[kz] is not None:
            nova = api_data[kz]
            stara = c.veljavnost_rd
            # Ne posodabljamo, če je nova vrednost starejša od obstoječe v bazi
            spremenjen = stara != nova and (stara is None or nova > stara)
            posodobljeni.append({
                "clan_id": c.id,
                "priimek": c.priimek,
                "ime": c.ime,
                "klicni_znak": c.klicni_znak,
                "stara_veljavnost": stara,
                "nova_veljavnost": nova,
                "spremenjen": spremenjen,
            })
        else:
            brez_ujemanja += 1
    return posodobljeni, brez_ujemanja


def _parse_akos_pregled(vsebina: bytes, db: Session) -> tuple[list[dict], int, list[str]]:
    """Parsira AKOS Excel in vrne (posodobljeni, brez_ujemanja, napake).

    posodobljeni – seznam dict z: priimek, ime, klicni_znak, stara_veljavnost, nova_veljavnost, spremenjen
    brez_ujemanja – število aktivnih članov s KZ, ki niso v AKOS datoteki
    napake – seznam opisov vrstic z napako (format datuma)
    """
    try:
        wb = load_workbook(io.BytesIO(vsebina), read_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
    except Exception:
        raise ValueError("Datoteka ni veljavna Excel datoteka.")

    if len(rows) < 2:
        raise ValueError("Datoteka ne vsebuje podatkov (prazna ali samo glava).")

    # Preveri glavo – pričakujemo vsaj stolpca Klicni znak in Velja do
    header = [str(c).strip() if c else "" for c in rows[0]]
    kz_idx = next((i for i, h in enumerate(header) if h.lower() == "klicni znak"), None)
    vd_idx = next((i for i, h in enumerate(header) if h.lower() == "velja do"), None)
    if kz_idx is None or vd_idx is None:
        raise ValueError(
            "Datoteka ne vsebuje pričakovanih stolpcev 'Klicni znak' in 'Velja do'."
        )

    # Zgradi lookup: klicni_znak (uppercase) → nova veljavnost
    akos: dict[str, date] = {}
    napake: list[str] = []
    for i, row in enumerate(rows[1:], start=2):
        kz_val = str(row[kz_idx]).strip().upper() if row[kz_idx] else ""
        vd_val = str(row[vd_idx]).strip() if row[vd_idx] else ""
        if not kz_val or not vd_val:
            continue
        try:
            nova = datetime.strptime(vd_val, "%d.%m.%Y").date()
        except ValueError:
            napake.append(f"Vrstica {i}: neveljaven datum '{vd_val}' za {kz_val}")
            continue
        akos[kz_val] = nova

    # Primerjaj z aktivnimi člani v bazi (samo tisti s klicnim znakom)
    clani_s_kz = (
        db.query(Clan)
        .filter(Clan.aktiven == True, Clan.klicni_znak != None)
        .all()
    )

    posodobljeni: list[dict] = []
    brez_ujemanja = 0

    for c in clani_s_kz:
        kz = (c.klicni_znak or "").strip().upper()
        if kz in akos:
            nova = akos[kz]
            posodobljeni.append({
                "clan_id": c.id,
                "priimek": c.priimek,
                "ime": c.ime,
                "klicni_znak": c.klicni_znak,
                "stara_veljavnost": c.veljavnost_rd,
                "nova_veljavnost": nova,
                "spremenjen": c.veljavnost_rd != nova,
            })
        else:
            brez_ujemanja += 1

    return posodobljeni, brez_ujemanja, napake


def _uvozi_akos_workbook(vsebina: bytes, db: Session) -> tuple[int, int]:
    """Posodobi veljavnost_rd za ujemajoče se člane. Vrne (posodobljeni, preskoceni)."""
    posodobljeni_list, _, _ = _parse_akos_pregled(vsebina, db)

    posodobljeni = 0
    preskoceni = 0
    for zapis in posodobljeni_list:
        if not zapis["spremenjen"]:
            preskoceni += 1
            continue
        clan = db.query(Clan).filter(Clan.id == zapis["clan_id"]).first()
        if clan:
            clan.veljavnost_rd = zapis["nova_veljavnost"]
            posodobljeni += 1
    db.commit()
    return posodobljeni, preskoceni


@router.post("/uvozi-akos", response_class=HTMLResponse)
async def uvozi_akos_pregled(
    request: Request,
    datoteka: UploadFile = File(...),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    def _akos_err(napaka: str) -> Response:
        return _stran_uvoza(request, db, user, napaka_akos=napaka)

    ime = (datoteka.filename or "").lower()
    if not any(ime.endswith(p) for p in DOVOLJENE_PRIPONE):
        return _akos_err("Dovoljena je samo datoteka .xlsx.")

    vsebina = await datoteka.read()
    if len(vsebina) > MAX_UPLOAD_BYTES:
        return _akos_err("Datoteka je prevelika (max 10 MB).")

    try:
        posodobljeni, brez_ujemanja, napake = _parse_akos_pregled(vsebina, db)
    except ValueError as e:
        return _akos_err(str(e))

    uvoz_uuid = _shrani_predogled(request, "akos", vsebina)

    return templates.TemplateResponse(
        request,
        "izvoz/uvoz-akos-pregled.html",
        {
            "uvoz_uuid": uvoz_uuid,
            "request": request, "user": user, "is_admin": True,
            "posodobljeni": posodobljeni,
            "brez_ujemanja": brez_ujemanja,
            "napake": napake,
            "potrditev_url": "/izvoz/uvozi-akos-potrdi",
        },
    )


@router.post("/uvozi-akos-potrdi", response_class=HTMLResponse)
async def uvozi_akos_potrdi(
    request: Request,
    uvoz_uuid: str = Form(""),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    vsebina = _prevzemi_predogled(request, "akos", uvoz_uuid)
    if vsebina is None:
        return _stran_uvoza(
            request, db, user,
            napaka_akos="Predogled je potekel ali je že potrjen. Pripravite nov predogled.",
        )

    posodobljeni, preskoceni = _uvozi_akos_workbook(vsebina, db)
    ip = request.client.host if request.client else None
    log_akcija(
        db, user.get("uporabnisko_ime") if user else None,
        "uvoz_akos",
        f"{posodobljeni} posodobljenih, {preskoceni} brez spremembe",
        ip=ip,
    )
    return _stran_uvoza(
        request, db, user,
        sporocilo_akos=f"Uvoz AKOS zaključen: {posodobljeni} posodobljenih, {preskoceni} brez spremembe.",
    )


@router.post("/uvozi-akos-api", response_class=HTMLResponse)
async def uvozi_akos_api_pregled(
    request: Request,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    def _err(napaka: str) -> Response:
        return _stran_uvoza(request, db, user, napaka_akos=napaka)

    clani_s_kz = (
        db.query(Clan)
        .filter(Clan.aktiven == True, Clan.klicni_znak != None)
        .all()
    )
    if not clani_s_kz:
        return _err("V bazi ni aktivnih članov s klicnim znakom.")

    klicni_znaki = [(c.klicni_znak or "").strip().upper() for c in clani_s_kz if c.klicni_znak]

    try:
        api_data = await _fetch_akos_all(klicni_znaki)
    except Exception as e:
        return _err(f"Napaka pri klicu AKOS API: {e}")

    posodobljeni, brez_ujemanja = _akos_api_pregled_iz_podatkov(db, api_data)

    napake = [
        f"Ni najden v AKOS registru: {kz}"
        for kz in klicni_znaki
        if kz not in api_data or api_data[kz] is None
    ]

    tmp_data = [
        {
            "clan_id": z["clan_id"],
            "nova_veljavnost": z["nova_veljavnost"].isoformat(),
            "spremenjen": z["spremenjen"],
        }
        for z in posodobljeni
    ]
    vsebina = json.dumps(tmp_data).encode()
    uvoz_uuid = _shrani_predogled(request, "akos_api", vsebina)

    return templates.TemplateResponse(
        request,
        "izvoz/uvoz-akos-pregled.html",
        {
            "uvoz_uuid": uvoz_uuid,
            "request": request, "user": user, "is_admin": True,
            "posodobljeni": posodobljeni,
            "brez_ujemanja": brez_ujemanja,
            "napake": napake,
            "potrditev_url": "/izvoz/uvozi-akos-api-potrdi",
        },
    )


@router.post("/uvozi-akos-api-potrdi", response_class=HTMLResponse)
async def uvozi_akos_api_potrdi(
    request: Request,
    uvoz_uuid: str = Form(""),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    vsebina = _prevzemi_predogled(request, "akos_api", uvoz_uuid)
    if vsebina is None:
        return _stran_uvoza(
            request, db, user,
            napaka_akos="Predogled je potekel ali je že potrjen. Pripravite nov predogled.",
        )

    tmp_data = json.loads(vsebina)
    posodobljeni = 0
    preskoceni = 0
    for zapis in tmp_data:
        if not zapis.get("spremenjen"):
            preskoceni += 1
            continue
        clan = db.query(Clan).filter(Clan.id == zapis["clan_id"]).first()
        if clan:
            clan.veljavnost_rd = date.fromisoformat(zapis["nova_veljavnost"])
            posodobljeni += 1
    db.commit()
    ip = request.client.host if request.client else None
    log_akcija(
        db, user.get("uporabnisko_ime") if user else None,
        "uvoz_akos_api",
        f"{posodobljeni} posodobljenih, {preskoceni} brez spremembe",
        ip=ip,
    )
    return _stran_uvoza(
        request, db, user,
        sporocilo_akos=f"Osvežitev AKOS (API) zaključena: {posodobljeni} posodobljenih, {preskoceni} brez spremembe.",
    )


@router.post("/uvozi-placila-nastavitve")
async def uvozi_placila_nastavitve_shrani(
    request: Request,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/izvoz", status_code=302)

    form = await request.form()
    for kljuc, _ in KLJUCI_UVOZ_PLACILA:
        vrednost = str(form.get(kljuc, "")).strip()
        n = db.query(Nastavitev).filter(Nastavitev.kljuc == kljuc).first()
        if n:
            n.vrednost = vrednost
        else:
            db.add(Nastavitev(kljuc=kljuc, vrednost=vrednost))
    db.commit()
    log_akcija(db, user.get("uporabnisko_ime"), "uvoz_placila_nastavitve_urejene",
               ip=request.client.host if request.client else None)
    return RedirectResponse(url="/izvoz/uvozi?placila_shranjeno=1", status_code=302)
