import secrets
import string

from fastapi import APIRouter, Request, Form, Depends
from fastapi.responses import RedirectResponse, HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Uporabnik, ZaupljivaNaprava, VLOGE
from ..auth import require_login, podatki_seje, is_admin, hash_geslo, preveri_zahteve_gesla
from ..csrf import get_csrf_token, csrf_protect
from ..audit_log import log_akcija


def _generiraj_geslo(dolzina: int = 16) -> str:
    """Generira varno naključno geslo ki ustreza politiki (16 znakov, mešano + posebni)."""
    mali    = string.ascii_lowercase.translate(str.maketrans("", "", "loi"))
    veliki  = string.ascii_uppercase.translate(str.maketrans("", "", "OI"))
    stevilke = string.digits.translate(str.maketrans("", "", "01"))
    posebni  = "!@#$%*-_+?"
    vsi = mali + veliki + stevilke + posebni
    # Zagotovi po en znak iz vsake kategorije (politika gesla)
    geslo: list[str] = [
        secrets.choice(mali),
        secrets.choice(veliki),
        secrets.choice(stevilke),
        secrets.choice(posebni),
    ]
    geslo += [secrets.choice(vsi) for _ in range(dolzina - 4)]
    # Premešaj da zagotovljeni znaki niso vedno na enakih mestih
    for i in range(len(geslo) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        geslo[i], geslo[j] = geslo[j], geslo[i]
    return "".join(geslo)


router = APIRouter(prefix="/uporabniki")
templates = Jinja2Templates(directory="app/templates")
templates.env.globals["csrf_token"] = get_csrf_token


@router.get("", response_class=HTMLResponse)
async def seznam(request: Request, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/clani", status_code=302)

    uporabniki = db.query(Uporabnik).order_by(Uporabnik.ime_priimek).all()
    return templates.TemplateResponse(
        request,
        "uporabniki/seznam.html",
        {
            "request": request,
            "user": user,
            "uporabniki": uporabniki,
            "is_admin": True,
        },
    )


@router.get("/nov", response_class=HTMLResponse)
async def nov_form(request: Request) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/clani", status_code=302)
    return templates.TemplateResponse(
        request,
        "uporabniki/form.html",
        {
            "request": request,
            "user": user,
            "u": None,
            "vloge": VLOGE,
            "is_admin": True,
        },
    )


@router.post("/nov")
async def nov_shrani(
    request: Request,
    uporabnisko_ime: str = Form(...),
    geslo: str = Form(...),
    ime_priimek: str = Form(""),
    vloga: str = Form("bralec"),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/clani", status_code=302)

    uporabnisko_ime = uporabnisko_ime.strip()
    napaka_geslo = preveri_zahteve_gesla(geslo) if uporabnisko_ime else "Vnesite uporabniško ime."
    if napaka_geslo:
        return templates.TemplateResponse(
            request,
            "uporabniki/form.html",
            {
                "request": request,
                "user": user,
                "u": None,
                "vloge": VLOGE,
                "is_admin": True,
                "napaka": napaka_geslo,
            },
        )

    if db.query(Uporabnik).filter(Uporabnik.uporabnisko_ime == uporabnisko_ime).first():
        return templates.TemplateResponse(
            request,
            "uporabniki/form.html",
            {
                "request": request,
                "user": user,
                "u": None,
                "vloge": VLOGE,
                "is_admin": True,
                "napaka": f"Uporabnik '{uporabnisko_ime}' že obstaja.",
            },
        )

    if vloga not in VLOGE:
        vloga = "bralec"

    u = Uporabnik(
        uporabnisko_ime=uporabnisko_ime,
        geslo_hash=hash_geslo(geslo),
        ime_priimek=ime_priimek.strip() or None,
        vloga=vloga,
        aktiven=True,
    )
    db.add(u)
    db.commit()
    ip = request.client.host if request.client else None
    log_akcija(db, user.get("uporabnisko_ime") if user else None, "uporabnik_dodan",
               f"Nov uporabnik: {uporabnisko_ime} ({vloga})", ip=ip)
    return RedirectResponse(url="/uporabniki", status_code=302)


@router.get("/{uid}/uredi", response_class=HTMLResponse)
async def uredi_form(request: Request, uid: int, db: Session = Depends(get_db)) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/clani", status_code=302)

    u = db.query(Uporabnik).filter(Uporabnik.id == uid).first()
    if not u:
        return RedirectResponse(url="/uporabniki", status_code=302)

    # Preberi enkratno flash sporočilo z generiranim geslom
    zacasno_geslo = request.session.pop("zacasno_geslo", None)

    return templates.TemplateResponse(
        request,
        "uporabniki/form.html",
        {
            "request": request,
            "user": user,
            "u": u,
            "vloge": VLOGE,
            "is_admin": True,
            "zacasno_geslo": zacasno_geslo,
        },
    )


@router.post("/{uid}/reset-geslo")
async def reset_geslo(request: Request, uid: int, db: Session = Depends(get_db), _csrf: None = Depends(csrf_protect)) -> RedirectResponse:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/clani", status_code=302)

    u = db.query(Uporabnik).filter(Uporabnik.id == uid).first()
    if not u:
        return RedirectResponse(url="/uporabniki", status_code=302)

    novo_geslo = _generiraj_geslo(16)
    u.geslo_hash = hash_geslo(novo_geslo)
    db.commit()
    if user.get("id") == uid:
        request.session["uporabnik"] = podatki_seje(u)
    ip = request.client.host if request.client else None
    log_akcija(db, user.get("uporabnisko_ime") if user else None, "geslo_ponastavljeno",
               f"Začasno geslo generirano za: {u.uporabnisko_ime}", ip=ip)

    # Shrani geslo enkrat v session – prikazano na naslednji strani, nato izbrisano
    request.session["zacasno_geslo"] = novo_geslo
    return RedirectResponse(url=f"/uporabniki/{uid}/uredi", status_code=302)


@router.post("/{uid}/uredi")
async def uredi_shrani(
    request: Request,
    uid: int,
    ime_priimek: str = Form(""),
    vloga: str = Form("bralec"),
    novo_geslo: str = Form(""),
    aktiven: str = Form("da"),
    db: Session = Depends(get_db),
    _csrf: None = Depends(csrf_protect),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/clani", status_code=302)

    u = db.query(Uporabnik).filter(Uporabnik.id == uid).first()
    if not u:
        return RedirectResponse(url="/uporabniki", status_code=302)

    # Admin ne more spremeniti lastne vloge ali statusa (zaklep zadnjega admina)
    if user.get("id") == uid and (vloga != u.vloga or (aktiven == "da") != u.aktiven):
        return templates.TemplateResponse(
            request,
            "uporabniki/form.html",
            {
                "request": request,
                "user": user,
                "u": u,
                "vloge": VLOGE,
                "is_admin": True,
                "napaka": "Lastne vloge ali statusa ne morete spremeniti. To lahko stori drug administrator.",
            },
        )

    if novo_geslo.strip():
        napaka_geslo = preveri_zahteve_gesla(novo_geslo)
        if napaka_geslo:
            return templates.TemplateResponse(
                request,
                "uporabniki/form.html",
                {
                    "request": request,
                    "user": user,
                    "u": u,
                    "vloge": VLOGE,
                    "is_admin": True,
                    "napaka": napaka_geslo,
                },
            )
        u.geslo_hash = hash_geslo(novo_geslo)

    u.ime_priimek = ime_priimek.strip() or None
    u.vloga = vloga if vloga in VLOGE else "bralec"
    u.aktiven = aktiven == "da"
    db.commit()
    if user.get("id") == uid:
        request.session["uporabnik"] = podatki_seje(u)
    ip = request.client.host if request.client else None
    log_akcija(db, user.get("uporabnisko_ime") if user else None, "uporabnik_urejen",
               f"Uporabnik urejen: {u.uporabnisko_ime} (vloga={u.vloga}, aktiven={u.aktiven})", ip=ip)
    return RedirectResponse(url="/uporabniki", status_code=302)


@router.post("/{uid}/izbrisi")
async def izbrisi(request: Request, uid: int, db: Session = Depends(get_db), _csrf: None = Depends(csrf_protect)) -> RedirectResponse:
    user, redirect = require_login(request)
    if redirect:
        return redirect
    if not is_admin(user):
        return RedirectResponse(url="/clani", status_code=302)

    # Ne dovolimo izbrisa samega sebe
    if user.get("id") == uid:
        return RedirectResponse(url="/uporabniki", status_code=302)

    u = db.query(Uporabnik).filter(Uporabnik.id == uid).first()
    if u:
        ime = u.uporabnisko_ime
        db.query(ZaupljivaNaprava).filter(ZaupljivaNaprava.uporabnik_id == uid).delete()
        db.delete(u)
        db.commit()
        ip = request.client.host if request.client else None
        log_akcija(db, user.get("uporabnisko_ime") if user else None, "uporabnik_izbrisan",
                   f"Uporabnik izbrisan: {ime}", ip=ip)
    return RedirectResponse(url="/uporabniki", status_code=302)
