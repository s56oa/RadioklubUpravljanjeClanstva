from fastapi import APIRouter, Request, Form, Depends
from fastapi.responses import RedirectResponse, HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Nastavitev
from ..auth import require_login, is_admin
from ..config import get_seznam, get_tipi_clanstva, get_operaterski_razredi
from ..models import TIPI_CLANSTVA_PRIVZETO, OPERATERSKI_RAZREDI_PRIVZETO, VLOGE_CLANOV_PRIVZETO
from ..csrf import get_csrf_token, csrf_protect
from ..audit_log import log_akcija
from ..upn import UPN_NAMEN_PRIVZETO, UPN_OPIS_PRIVZETO, UPN_REFERENCA_PRIVZETO

# Vsa polja članske kartice (v zaporedju prikaza)
KARTICA_POLJA_VSA = [
    ("klicni_znak", "Klicni znak"),
    ("tip_clanstva", "Tip članstva"),
    ("operaterski_razred", "Operaterski razred"),
    ("es_stevilka", "ES-številka"),
    ("veljavnost_rd", "Veljavnost RD"),
]
KARTICA_POLJA_PRIVZETO = "klicni_znak,tip_clanstva,operaterski_razred,es_stevilka,veljavnost_rd"

router = APIRouter(prefix="/nastavitve")
templates = Jinja2Templates(directory="app/templates")
templates.env.globals["csrf_token"] = get_csrf_token

# Polja kluba (enostavni tekst)
KLJUCI_KLUB = [
    ("klub_ime", "Ime kluba"),
    ("klub_oznaka", "Klicni znak / oznaka"),
    ("klub_naslov", "Naslov (ulica in hišna številka)"),
    ("klub_posta", "Poštna številka in kraj"),
    ("klub_email", "E-poštni naslov kluba"),
    ("klub_iban", "IBAN bančnega računa (za UPN QR)"),
]

# Polja ki so seznami (ena vrednost na vrstico)
KLJUCI_SEZNAM = [
    ("tipi_clanstva", "Tipi članstva", TIPI_CLANSTVA_PRIVZETO),
    ("operaterski_razredi", "Operaterski razredi", OPERATERSKI_RAZREDI_PRIVZETO),
    ("vloge_clanov", "Vloge in funkcije članov", VLOGE_CLANOV_PRIVZETO),
    ("clanarina_zneski", "Zneski članarine za UPN QR (Tip=Znesek, ena vrstica na tip)",
     ["Osebni=25.00", "Mladi=10.00", "Družinski=35.00", "Simpatizerji=15.00", "Invalid=10.00"]),
]

# UPN QR predloge
KLJUCI_UPN = [
    ("upn_referenca_predloga", "Predloga reference (spremenljivke: {leto}, {id}, {es})"),
    ("upn_namen", "Koda namena (4 znaki, npr. OTHR)"),
    ("upn_opis_predloga", "Predloga opisa plačila (spremenljivka: {leto})"),
]

# SMTP nastavitve za e-poštno pošiljanje
KLJUCI_SMTP = [
    ("smtp_host", "SMTP strežnik (npr. smtp.gmail.com)"),
    ("smtp_port", "SMTP vrata (587 = STARTTLS, 465 = SSL, 25 = plain)"),
    ("smtp_nacin", "SMTP način (starttls / ssl / plain)"),
    ("smtp_uporabnik", "SMTP uporabniško ime"),
    ("smtp_geslo", "SMTP geslo"),
    ("smtp_od", "Pošiljatelj (npr. klub@s59dgo.org)"),
]


@router.get("", response_class=HTMLResponse)
async def nastavitve_stran(request: Request, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/clani", status_code=302)

    nas = {n.kljuc: n.vrednost for n in db.query(Nastavitev).all()}
    smtp_geslo_shranjeno = bool(nas.pop("smtp_geslo", ""))

    # Za sezname zagotovi privzete vrednosti če še niso shranjene
    for kljuc, _, privzeto in KLJUCI_SEZNAM:
        if kljuc not in nas or not nas[kljuc]:
            nas[kljuc] = "\n".join(privzeto)

    # UPN predloge – privzete vrednosti
    upn_privzeto = {
        "upn_referenca_predloga": UPN_REFERENCA_PRIVZETO,
        "upn_namen": UPN_NAMEN_PRIVZETO,
        "upn_opis_predloga": UPN_OPIS_PRIVZETO,
    }
    for k, v in upn_privzeto.items():
        if k not in nas or not nas[k]:
            nas[k] = v

    kartica_polja_vrednost = nas.get("kartica_polja", KARTICA_POLJA_PRIVZETO) or KARTICA_POLJA_PRIVZETO
    kartica_polja_set = set(kartica_polja_vrednost.split(","))

    return templates.TemplateResponse(
        request,
        "nastavitve/index.html",
        {
            "request": request,
            "user": user,
            "nas": nas,
            "kljuci_klub": KLJUCI_KLUB,
            "kljuci_seznam": KLJUCI_SEZNAM,
            "kljuci_upn": KLJUCI_UPN,
            "kljuci_smtp": KLJUCI_SMTP,
            "smtp_geslo_shranjeno": smtp_geslo_shranjeno,
            "kartica_polja_vsa": KARTICA_POLJA_VSA,
            "kartica_polja_set": kartica_polja_set,
            "is_admin": True,
            "shranjen": request.query_params.get("shranjen") == "1",
        },
    )


@router.post("")
async def nastavitve_shrani(request: Request, db: Session = Depends(get_db), _csrf: None = Depends(csrf_protect)) -> RedirectResponse:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/clani", status_code=302)

    form = await request.form()

    vse_kljuce = [k for k, _ in KLJUCI_KLUB] + [k for k, _, _ in KLJUCI_SEZNAM] + [k for k, _ in KLJUCI_UPN] + [k for k, _ in KLJUCI_SMTP]
    spremenjeni = []
    for kljuc in vse_kljuce:
        vrednost = str(form.get(kljuc, "")).strip()
        if kljuc == "smtp_geslo" and not vrednost and not form.get("izbrisi_smtp_geslo"):
            continue
        spremenjeni.append(kljuc)
        n = db.query(Nastavitev).filter(Nastavitev.kljuc == kljuc).first()
        if n:
            n.vrednost = vrednost
        else:
            db.add(Nastavitev(kljuc=kljuc, vrednost=vrednost))

    # kartica_polja – zberi čekirana polja v vejicami ločen niz (ohranj vrstni red)
    izbrana = [k for k, _ in KARTICA_POLJA_VSA if form.get(f"kartica_polje_{k}")]
    kartica_vrednost = ",".join(izbrana)
    n = db.query(Nastavitev).filter(Nastavitev.kljuc == "kartica_polja").first()
    if n:
        n.vrednost = kartica_vrednost
    else:
        db.add(Nastavitev(kljuc="kartica_polja", vrednost=kartica_vrednost))

    db.commit()

    spremenjeni.append("kartica_polja")
    log_akcija(db, user.get("uporabnisko_ime"), "nastavitve_urejene",
               f"Posodobljene nastavitve: {', '.join(spremenjeni)}",
               ip=request.client.host if request.client else None)

    return RedirectResponse(url="/nastavitve?shranjen=1", status_code=302)
