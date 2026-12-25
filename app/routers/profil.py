import io
from datetime import datetime, timezone

import pyotp
import segno
from fastapi import APIRouter, Request, Form, Depends
from fastapi.responses import RedirectResponse, HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Uporabnik, ZaupljivaNaprava
from ..auth import require_login, podatki_seje, hash_geslo, preveri_geslo, preveri_zahteve_gesla, preveri_totp
from ..csrf import get_csrf_token, csrf_protect
from ..audit_log import log_akcija
from ..rate_limit import check_rate_limit, record_failed_attempt

router = APIRouter(prefix="/profil")
templates = Jinja2Templates(directory="app/templates")
templates.env.globals["csrf_token"] = get_csrf_token


@router.get("", response_class=HTMLResponse)
async def profil_stran(request: Request, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect

    u = db.query(Uporabnik).filter(Uporabnik.id == user["id"]).first()
    if not u:
        return RedirectResponse(url="/logout", status_code=302)

    zaupljive_naprave = (
        db.query(ZaupljivaNaprava)
        .filter(
            ZaupljivaNaprava.uporabnik_id == u.id,
            ZaupljivaNaprava.expires_at > datetime.now(timezone.utc),
        )
        .order_by(ZaupljivaNaprava.created_at.desc())
        .all()
    )

    return templates.TemplateResponse(
        request,
        "profil/index.html",
        {
            "request": request,
            "user": user,
            "u": u,
            "ime_shranjeno": request.query_params.get("ime") == "1",
            "geslo_spremenjeno": request.query_params.get("geslo") == "1",
            "tfa_aktivirana": request.query_params.get("2fa") == "1",
            "tfa_onemogocena": request.query_params.get("2fa_off") == "1",
            "naprave_odjavil": request.query_params.get("naprave") == "0",
            "zaupljive_naprave": zaupljive_naprave,
        },
    )


@router.post("/ime", response_class=HTMLResponse)
async def shrani_ime(
    request: Request,
    ime_priimek: str = Form(""),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> RedirectResponse:
    user, redirect = require_login(request)
    if redirect:
        return redirect

    u = db.query(Uporabnik).filter(Uporabnik.id == user["id"]).first()
    if not u:
        return RedirectResponse(url="/logout", status_code=302)

    u.ime_priimek = ime_priimek.strip() or None
    db.commit()

    # Posodobi prikazno ime v aktivni seji
    request.session["uporabnik"]["ime"] = u.ime_priimek or u.uporabnisko_ime

    return RedirectResponse(url="/profil?ime=1", status_code=302)


@router.post("/geslo", response_class=HTMLResponse)
async def spremeni_geslo(
    request: Request,
    staro_geslo: str = Form(...),
    novo_geslo: str = Form(...),
    novo_geslo2: str = Form(...),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect

    ip = request.client.host if request.client else "unknown"
    uporabnisko_ime = user.get("uporabnisko_ime")

    u = db.query(Uporabnik).filter(Uporabnik.id == user["id"]).first()
    if not u:
        return RedirectResponse(url="/logout", status_code=302)

    def vrni_napako(napaka: str):
        return templates.TemplateResponse(
            request,
            "profil/index.html",
            {
                "request": request,
                "user": user,
                "u": u,
                "napaka_geslo": napaka,
            },
        )

    if not check_rate_limit(ip, db, uporabnisko_ime):
        return vrni_napako("Preveč neuspešnih poskusov. Počakajte 15 minut.")

    if not preveri_geslo(staro_geslo, u.geslo_hash):
        record_failed_attempt(ip, db, uporabnisko_ime)
        return vrni_napako("Trenutno geslo ni pravilno.")

    if novo_geslo != novo_geslo2:
        return vrni_napako("Novi gesli se ne ujemata.")

    napaka_politike = preveri_zahteve_gesla(novo_geslo)
    if napaka_politike:
        return vrni_napako(napaka_politike)

    u.geslo_hash = hash_geslo(novo_geslo)
    db.commit()
    request.session["uporabnik"] = podatki_seje(u)  # ostale seje so s tem odjavljene

    log_akcija(db, u.uporabnisko_ime, "geslo_spremenjeno",
               f"Uporabnik {u.uporabnisko_ime} spremenil geslo",
               ip=ip)

    return RedirectResponse(url="/profil?geslo=1", status_code=302)


def _generiraj_qr_svg(skrivnost: str, uporabnisko_ime: str, klub_ime: str) -> str:
    """Vrne inline SVG QR kode za TOTP provisioning URI."""
    uri = pyotp.TOTP(skrivnost).provisioning_uri(
        name=uporabnisko_ime,
        issuer_name=klub_ime or "Radio klub",
    )
    buf = io.BytesIO()
    segno.make(uri).save(buf, kind="svg", scale=6, xmldecl=False, svgns=True, nl=False)
    return buf.getvalue().decode("utf-8")


@router.get("/2fa-nastavi", response_class=HTMLResponse)
async def tfa_nastavi_stran(request: Request, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect

    u = db.query(Uporabnik).filter(Uporabnik.id == user["id"]).first()
    if not u:
        return RedirectResponse(url="/logout", status_code=302)

    skrivnost = pyotp.random_base32()
    request.session["_2fa_nova_skrivnost"] = skrivnost

    klub_ime = getattr(request.state, "klub_ime", "") or ""
    qr_svg = _generiraj_qr_svg(skrivnost, u.uporabnisko_ime, klub_ime)

    return templates.TemplateResponse(
        request,
        "profil/2fa-nastavi.html",
        {
            "request": request,
            "user": user,
            "u": u,
            "qr_svg": qr_svg,
            "skrivnost": skrivnost,
        },
    )


@router.post("/2fa-potrdi", response_class=HTMLResponse)
async def tfa_potrdi(
    request: Request,
    koda: str = Form(...),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect

    ip = request.client.host if request.client else "unknown"
    uporabnisko_ime = user.get("uporabnisko_ime")

    skrivnost = request.session.get("_2fa_nova_skrivnost")
    if not skrivnost:
        return RedirectResponse(url="/profil", status_code=302)

    u = db.query(Uporabnik).filter(Uporabnik.id == user["id"]).first()
    if not u:
        return RedirectResponse(url="/logout", status_code=302)

    if not check_rate_limit(ip, db, uporabnisko_ime):
        klub_ime = getattr(request.state, "klub_ime", "") or ""
        qr_svg = _generiraj_qr_svg(skrivnost, u.uporabnisko_ime, klub_ime)
        return templates.TemplateResponse(
            request, "profil/2fa-nastavi.html",
            {"request": request, "user": user, "u": u, "qr_svg": qr_svg,
             "skrivnost": skrivnost, "napaka": "Preveč neuspešnih poskusov. Počakajte 15 minut."},
        )

    totp = pyotp.TOTP(skrivnost)
    if totp.verify(koda.strip().replace(" ", ""), valid_window=1):
        u.totp_skrivnost = skrivnost
        u.totp_aktiven = True
        # Koda, uporabljena za aktivacijo, ne sme biti ponovno uporabna za prijavo
        u.totp_zadnji_korak = totp.timecode(datetime.now(timezone.utc)) + 1
        db.commit()
        request.session.pop("_2fa_nova_skrivnost", None)
        log_akcija(db, u.uporabnisko_ime, "2fa_vklop",
                   f"Uporabnik {u.uporabnisko_ime} vklopil 2FA", ip=ip)
        return RedirectResponse(url="/profil?2fa=1", status_code=302)

    record_failed_attempt(ip, db, uporabnisko_ime)
    # Napaka – QR regeneriramo iz iste skrivnosti
    klub_ime = getattr(request.state, "klub_ime", "") or ""
    qr_svg = _generiraj_qr_svg(skrivnost, u.uporabnisko_ime, klub_ime)

    return templates.TemplateResponse(
        request,
        "profil/2fa-nastavi.html",
        {
            "request": request,
            "user": user,
            "u": u,
            "qr_svg": qr_svg,
            "skrivnost": skrivnost,
            "napaka": "Napačna koda. Preverite čas na napravi in poskusite znova.",
        },
    )


@router.post("/2fa-onemogoči", response_class=HTMLResponse)
async def tfa_onemogoči(
    request: Request,
    koda: str = Form(...),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect

    ip = request.client.host if request.client else "unknown"
    uporabnisko_ime = user.get("uporabnisko_ime")

    u = db.query(Uporabnik).filter(Uporabnik.id == user["id"]).first()
    if not u:
        return RedirectResponse(url="/logout", status_code=302)

    if not check_rate_limit(ip, db, uporabnisko_ime):
        return templates.TemplateResponse(
            request, "profil/index.html",
            {"request": request, "user": user, "u": u,
             "napaka_2fa": "Preveč neuspešnih poskusov. Počakajte 15 minut.", "zaupljive_naprave": []},
        )

    if preveri_totp(u, koda):
        u.totp_skrivnost = None
        u.totp_aktiven = False
        u.totp_zadnji_korak = None
        # Ob onemogočitvi 2FA izbrišemo tudi vse zaupljive naprave
        db.query(ZaupljivaNaprava).filter(ZaupljivaNaprava.uporabnik_id == u.id).delete()
        db.commit()
        log_akcija(db, u.uporabnisko_ime, "2fa_izklop",
                   f"Uporabnik {u.uporabnisko_ime} izklopil 2FA", ip=ip)
        response = RedirectResponse(url="/profil?2fa_off=1", status_code=302)
        response.delete_cookie("_2fa_device")
        return response

    record_failed_attempt(ip, db, uporabnisko_ime)
    return templates.TemplateResponse(
        request,
        "profil/index.html",
        {
            "request": request,
            "user": user,
            "u": u,
            "napaka_2fa": "Napačna koda. 2FA ni bila onemogočena.",
            "zaupljive_naprave": [],
        },
    )


@router.post("/odjavi-naprave", response_class=HTMLResponse)
async def odjavi_naprave(
    request: Request,
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect

    db.query(ZaupljivaNaprava).filter(
        ZaupljivaNaprava.uporabnik_id == user["id"]
    ).delete()
    db.commit()
    log_akcija(db, user.get("uporabnisko_ime"), "naprave_odjava",
               f"Uporabnik {user['ime']} odjavil vse zaupljive naprave",
               ip=request.client.host if request.client else None)
    response = RedirectResponse(url="/profil?naprave=0", status_code=302)
    response.delete_cookie("_2fa_device")
    return response
