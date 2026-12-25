from fastapi import APIRouter, Request, Depends
from fastapi.responses import Response, RedirectResponse
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Clan
from ..auth import require_login
from ..upn import generiraj_upn_svg, generiraj_upn_png, podatki_upn

router = APIRouter(prefix="/upn")


@router.get("/{clan_id}/{leto}")
async def upn_qr(
    request: Request,
    clan_id: int,
    leto: int,
    db: Session = Depends(get_db),
) -> Response:
    user, redirect = require_login(request)
    if redirect:
        return redirect

    clan = db.query(Clan).filter(Clan.id == clan_id).first()
    if not clan:
        return RedirectResponse(url="/clani", status_code=302)

    svg = generiraj_upn_svg(**podatki_upn(clan, leto, db))
    return Response(content=svg, media_type="image/svg+xml")


@router.get("/{clan_id}/{leto}/png")
async def upn_qr_png(
    request: Request,
    clan_id: int,
    leto: int,
    db: Session = Depends(get_db),
) -> Response:
    """PNG različica UPN QR kode (za tiskanje / pošiljanje po emailu)."""
    user, redirect = require_login(request)
    if redirect:
        return redirect

    clan = db.query(Clan).filter(Clan.id == clan_id).first()
    if not clan:
        return Response(content=b"", status_code=404)

    png = generiraj_upn_png(**podatki_upn(clan, leto, db))
    es = clan.es_stevilka or str(clan.id)
    filename = f"{es}_{leto}.png"
    return Response(
        content=png,
        media_type="image/png",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

