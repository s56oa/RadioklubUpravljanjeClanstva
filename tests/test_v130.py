"""Regresijski testi za napake, najdene ob pregledu kode za v1.30."""
import io
import logging
import re
import sqlite3
import zipfile
from datetime import date

import openpyxl
import pytest

from app.auth import hash_geslo
from app.config import get_clanarina_zneski
from app.models import Aktivnost, AuditLog, Clan, Clanarina, Nastavitev, Uporabnik
from app.routers import izvoz

GESLO = "Veljavno1234!ab"
MAPPING = {k: v.split(", ") for k, v in izvoz.UVOZ_PLACILA_STOLPCI_PRIVZETO.items()}


def _xlsx(*vrstice, ime="ListaVsi") -> bytes:
    wb = openpyxl.Workbook()
    wb.active.title = ime
    for v in vrstice:
        wb.active.append(v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _prepisi_list(vsebina: bytes, zamenjaj) -> bytes:
    """Spremeni XML prvega lista – posnema datoteke drugih programov."""
    izhod = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(vsebina)) as vir, zipfile.ZipFile(izhod, "w") as cilj:
        for ime in vir.namelist():
            podatki = vir.read(ime)
            if ime == "xl/worksheets/sheet1.xml":
                podatki = zamenjaj(podatki.decode()).encode()
            cilj.writestr(ime, podatki)
    return izhod.getvalue()


def _clan(db, priimek="Novak", ime="Ana", **kw) -> Clan:
    c = Clan(priimek=priimek, ime=ime, **{"tip_clanstva": "Osebni", "aktiven": True, **kw})
    db.add(c)
    db.commit()
    return c


def _nastavi(db, kljuc, vrednost):
    db.merge(Nastavitev(kljuc=kljuc, vrednost=vrednost))
    db.commit()


def _csrf(client, pot="/profil"):
    return re.search(r'name="csrf_token"[^>]*value="([^"]+)"', client.get(pot).text).group(1)


@pytest.fixture
def admin(client, db):
    db.add(Uporabnik(uporabnisko_ime="skrbnik", geslo_hash=hash_geslo(GESLO), vloga="admin",
                     ime_priimek="Prikazno Ime", aktiven=True))
    db.commit()
    client.post("/login", data={"csrf_token": _csrf(client, "/login"), "uporabnisko_ime": "skrbnik",
                                "geslo": GESLO})
    return client


def _list(odgovor, ime=None):
    assert odgovor.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(odgovor.content))
    return wb[ime] if ime else wb.active


# --- Uvoz plačil ----------------------------------------------------------

GLAVA = ("Priimek", "Ime", "Datum plačila", "Znesek", "Referenca")


def test_referenca_po_es_ne_zadene_clana_z_istim_id(db):
    napacen = _clan(db, "Napačen", "Član")
    pravi = _clan(db, "Pravi", "Član", es_stevilka=napacen.id)
    _nastavi(db, "upn_referenca_predloga", "SI00 {es}-{leto}")
    datoteka = _xlsx(GLAVA, ("", "", date(2026, 3, 1), "25", f"SI00 {napacen.id}-2026"))
    za_uvoz, _ = izvoz._parse_excel_placila_pregled(datoteka, db, MAPPING)
    assert za_uvoz[0]["priimek"] == "Pravi"
    izvoz._uvozi_placila_workbook(datoteka, db, MAPPING)
    assert db.query(Clanarina).one().clan_id == pravi.id


def test_skupna_referenca_ne_doloca_clana(db):
    for i in range(6):
        _clan(db, f"Član{i}", "Test")
    _nastavi(db, "upn_referenca_predloga", "SI00 5-{leto}")
    datoteka = _xlsx(GLAVA, ("Član0", "Test", date(2026, 3, 1), "25", "SI00 5-2026"))
    za_uvoz, _ = izvoz._parse_excel_placila_pregled(datoteka, db, MAPPING)
    assert (za_uvoz[0]["priimek"], za_uvoz[0]["metoda"]) == ("Član0", "ime")


def test_referenca_z_letom_na_zacetku(db):
    clan = _clan(db)
    _nastavi(db, "upn_referenca_predloga", "SI00 {leto}-{id}")
    datoteka = _xlsx(GLAVA, ("", "", date(2026, 3, 1), "25", f"SI00 2026-{clan.id}"))
    za_uvoz, _ = izvoz._parse_excel_placila_pregled(datoteka, db, MAPPING)
    assert len(za_uvoz) == 1


def test_dve_vrstici_istega_clana_ne_podvojita_placila(admin, db):
    clan = _clan(db)
    datoteka = _xlsx(GLAVA, ("Novak", "Ana", date(2026, 1, 5), "10", ""),
                     ("Novak", "Ana", date(2026, 2, 5), "25", ""))
    odgovor = admin.post("/izvoz/uvozi-placila", data={"csrf_token": _csrf(admin)},
                         files={"datoteka": ("p.xlsx", datoteka)})
    oznaka = re.search(r'name="uvoz_uuid" value="([^"]+)"', odgovor.text).group(1)
    # Produkcijska seja ima autoflush=False
    from app.database import get_db
    from app.main import app
    from sqlalchemy.orm import sessionmaker

    def seja():
        s = sessionmaker(bind=db.get_bind(), autoflush=False)()
        try:
            yield s
        finally:
            s.close()
    app.dependency_overrides[get_db] = seja
    admin.post("/izvoz/uvozi-placila-potrdi", data={"csrf_token": _csrf(admin), "uvoz_uuid": oznaka})
    vnosi = db.query(Clanarina).filter_by(clan_id=clan.id, leto=2026).all()
    assert [v.znesek for v in vnosi] == ["25"]


def test_placilo_po_imenu_ne_ugiba_med_soimenjaki(db):
    _clan(db)
    _clan(db)
    datoteka = _xlsx(GLAVA, ("Novak", "Ana", date(2026, 1, 5), "10", ""))
    za_uvoz, preskoceni = izvoz._parse_excel_placila_pregled(datoteka, db, MAPPING)
    assert za_uvoz == [] and "Več članov" in preskoceni[0]["razlog"]
    assert izvoz._uvozi_placila_workbook(datoteka, db, MAPPING) == (0, 1)


def test_datum_placila_ima_prednost_pred_drugimi_datumi(db):
    _clan(db)
    datoteka = _xlsx(("Datum rojstva", *GLAVA), (date(1980, 1, 1), "Novak", "Ana", date(2026, 3, 1), "25", ""))
    za_uvoz, _ = izvoz._parse_excel_placila_pregled(datoteka, db, MAPPING)
    assert za_uvoz[0]["leto"] == 2026


def test_prazen_znesek_ne_izbrise_obstojecega(db):
    clan = _clan(db)
    db.add(Clanarina(clan_id=clan.id, leto=2026, datum_placila=date(2026, 1, 1), znesek="25"))
    db.commit()
    izvoz._uvozi_placila_workbook(_xlsx(GLAVA, ("Novak", "Ana", date(2026, 3, 1), None, None)), db, MAPPING)
    placilo = db.query(Clanarina).one()
    assert (placilo.znesek, placilo.datum_placila) == ("25", date(2026, 3, 1))


# --- Branje datotek .xlsx -------------------------------------------------

@pytest.mark.parametrize("zamenjaj", [
    lambda x: re.sub(r"<dimension[^>]*/>", "", x),
    lambda x: re.sub(r'<dimension[^>]*/>', '<dimension ref="A1"/>', x),
], ids=["brez-dimenzij", "napacne-dimenzije"])
def test_uvoz_datotek_drugih_programov(db, zamenjaj):
    datoteka = _prepisi_list(_xlsx(("Priimek", "Ime", "Opombe"), ("Novak", "Ana")), zamenjaj)
    novi, _ = izvoz._parse_excel_pregled(datoteka, db, izvoz._get_uvoz_mapping(db))
    assert [n["priimek"] for n in novi] == ["Novak"]
    akos = _prepisi_list(_xlsx(("Klicni znak", "Velja do"), ("S5A",), ("S5TST", "15.06.2030")), zamenjaj)
    _clan(db, klicni_znak="S5TST")
    assert len(izvoz._parse_akos_pregled(akos, db)[0]) == 1


@pytest.mark.parametrize("vrednost", ["15.06.2030", "15. 6. 2030", "2030-06-15", date(2030, 6, 15)])
def test_uvoz_veljavnosti_rd(db, vrednost):
    datoteka = _xlsx(("Priimek", "Ime", "Veljavnost RD"), ("Novak", "Ana", vrednost))
    novi, _ = izvoz._parse_excel_pregled(datoteka, db, izvoz._get_uvoz_mapping(db))
    assert novi[0]["veljavnost_rd"] == date(2030, 6, 15)


def test_akos_prebere_datumske_celice(db):
    _clan(db, klicni_znak="S5TST")
    zapisi, _, napake = izvoz._parse_akos_pregled(
        _xlsx(("Klicni znak", "Velja do"), ("S5TST", date(2030, 6, 15))), db)
    assert napake == [] and zapisi[0]["nova_veljavnost"] == date(2030, 6, 15)


def test_izvoz_clanov_je_mogoce_znova_uvoziti(admin, db):
    _clan(db, elektronska_posta="ana@example.org", naslov_posta="6000 Koper")
    vsebina = admin.get("/izvoz/clani-filtrirani").content
    db.query(Clan).delete()
    db.commit()
    izvoz._uvozi_workbook(vsebina, db, izvoz._get_uvoz_mapping(db))
    clan = db.query(Clan).one()
    assert (clan.elektronska_posta, clan.naslov_posta) == ("ana@example.org", "6000 Koper")


# --- Izvozi ---------------------------------------------------------------

@pytest.mark.parametrize("pot", ["/izvoz/clani-filtrirani", "/izvoz/backup-excel"])
def test_izvoz_prenese_posebne_znake_in_formule(admin, db, pot):
    _clan(db, opombe="=1+1", naslov_ulica="Ulica\x0b1")
    ws = _list(admin.get(pot))
    celice = {c.value: c.data_type for c in ws[2]}
    assert celice["=1+1"] == "s"
    assert "Ulica1" in celice


def test_audit_izvoz_prenese_vnos_neprijavljenega_obiskovalca(admin, db):
    db.add(AuditLog(uporabnik='=HYPERLINK("http://x")', akcija="login_fail", opis="a\x00\x0bb"))
    db.commit()
    ws = _list(admin.get("/audit/izvoz"))
    assert all(c.data_type != "f" for vrstica in ws.iter_rows() for c in vrstica)


def test_zrs_izvoz_vkljuci_tip_dodan_po_shranjeni_konfiguraciji(admin, db):
    import json
    config = izvoz._zrs_config_privzeto(db)
    _nastavi(db, izvoz.ZRS_CONFIG_KEY, json.dumps(config))
    _nastavi(db, "tipi_clanstva", "Osebni\nSimpatizerji\nŠtudent")
    clan = _clan(db, tip_clanstva="Študent")
    db.add(Clanarina(clan_id=clan.id, leto=2026, datum_placila=date(2026, 1, 1)))
    db.commit()
    assert "Študent" in admin.get("/izvoz").text
    assert _list(admin.get("/izvoz/zrs?leto=2026"), "ListaClanov").max_row == 2
    assert izvoz._get_zrs_config(db)["tipi"]["Simpatizerji"] == ""


def test_zrs_nastavitve_z_neveljavnim_vrstnim_redom(admin):
    odgovor = admin.post("/izvoz/zrs-nastavitve", follow_redirects=False, data={
        "csrf_token": _csrf(admin), "stolpec_kljuc_0": "ime", "stolpec_naziv_0": "Ime", "stolpec_red_0": ""})
    assert odgovor.status_code == 302


def test_sestevki_placil_prenesejo_razlicne_zapise(db):
    clan = _clan(db)
    for znesek in ("25 €", "10,50", "nan", "1.000,00", None):
        db.add(Clanarina(clan_id=clan.id, leto=2026, datum_placila=date(2026, 1, 1), znesek=znesek))
    db.commit()
    vsota = izvoz._sestevki_placil(db)[0]
    assert (vsota["skupaj"], vsota["brez_zneska"]) == (1035.5, 2)


def test_backup_db_ne_pusti_zacasne_kopije(admin, tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    odgovor = admin.get("/izvoz/backup-db")
    assert odgovor.content.startswith(b"SQLite format 3")
    assert list(tmp_path.iterdir()) == []
    pot = tmp_path / "kopija.db"
    pot.write_bytes(odgovor.content)
    assert sqlite3.connect(pot).execute("PRAGMA integrity_check").fetchone() == ("ok",)


# --- Ostalo ---------------------------------------------------------------

def test_dnevnik_deluje_po_migracijah(client):
    from app import main
    dnevnik = logging.getLogger("app.routers.obvestila")
    dnevnik.disabled = False  # testi migracij prek ukazne vrstice Alembic ga izklopijo
    main._nastavi_logging()
    main._run_migrations()
    assert not dnevnik.disabled
    assert any(isinstance(h, logging.handlers.RotatingFileHandler) for h in logging.getLogger().handlers)


def test_iskanje_ne_razlikuje_velikosti_sumnikov(admin, db):
    _clan(db, "Čop", "Žiga")
    for q in ("čop", "Čop", "ČOP", "žiga"):
        assert len(admin.get("/clani/iskanje", params={"q": q}).json()) == 1, q
        assert "Čop" in admin.get("/clani", params={"q": q}).text.split("<tbody")[1], q


def test_dashboard_neplacniki_steje_samo_aktivne(admin, db):
    _clan(db, "Aktiven", "Neplačnik")
    bivsi = _clan(db, "Bivši", "Plačnik", aktiven=False)
    db.add(Clanarina(clan_id=bivsi.id, leto=date.today().year, datum_placila=date.today()))
    db.commit()
    besedilo = re.sub(r"<[^>]+>|\s+", " ", admin.get("/dashboard").text)
    assert re.search(r"\b1\s+Neplačalo", besedilo)


def test_podvojeno_uporabnisko_ime_s_presledkom(admin, db):
    odgovor = admin.post("/uporabniki/nov", data={
        "csrf_token": _csrf(admin), "uporabnisko_ime": " skrbnik ", "geslo": GESLO})
    assert "že obstaja" in odgovor.text


def test_zneski_clanarine_z_decimalno_vejico(db):
    _nastavi(db, "clanarina_zneski", "Osebni=25,50\nMladi=10.00")
    assert get_clanarina_zneski(db) == {"Osebni": 25.5, "Mladi": 10.0}


def test_upn_privzeta_referenca_je_enaka_povsod(admin, db):
    clan = _clan(db)
    _nastavi(db, "upn_referenca_predloga", "")
    assert "SI00 {id}-{leto}" in admin.get("/nastavitve").text
    from app import upn
    assert upn.podatki_upn(clan, 2026, db)["referenca"] == f"SI00 {clan.id}-2026"


def test_upn_prenese_znake_zunaj_iso_8859_2(admin, db):
    clan = _clan(db, "Muñoz", "Ana")
    _nastavi(db, "upn_opis_predloga", "Članarina {leto} – klub")
    assert admin.get(f"/upn/{clan.id}/2026/png").status_code == 200


def test_ime_kluba_v_telesu_sporocila(db, monkeypatch):
    from app import email
    poslano = []

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def send_message(self, m): poslano.append(m)

    monkeypatch.setattr(email.smtplib, "SMTP", Smtp)
    _nastavi(db, "klub_ime", "Radioklub Test")
    email.posli_email(_clan(db, elektronska_posta="a@example.org"), "Z", "Lp, {{ klub_ime }}", 2026,
                      {"host": "h", "port": 25, "nacin": "plain", "uporabnik": "", "geslo": "", "od": "k@example.org"}, db)
    telo = poslano[0].get_payload()[0].get_payload(decode=True).decode()
    assert "Radioklub Test" in telo
    assert poslano[0]["Date"]


@pytest.mark.parametrize("ure", ["nan", "inf", "-3"])
def test_neveljavne_delovne_ure(admin, db, ure):
    clan = _clan(db)
    admin.post("/aktivnosti/dodaj", data={"csrf_token": _csrf(admin), "clan_id": clan.id, "leto": 2026,
                                          "opis": "Delo", "delovne_ure": ure})
    assert db.query(Aktivnost).one().delovne_ure is None
    assert admin.get("/dashboard").status_code == 200


def test_audit_zapise_uporabnisko_ime(admin, db):
    admin.post("/profil/odjavi-naprave", data={"csrf_token": _csrf(admin)})
    assert db.query(AuditLog).filter_by(akcija="naprave_odjava").one().uporabnik == "skrbnik"


# --- Varnostni pregled ------------------------------------------------------

def _seja(client, ime="skrbnik", geslo=GESLO):
    from fastapi.testclient import TestClient
    c = TestClient(client.app)
    c.post("/login", data={"csrf_token": _csrf(c, "/login"), "uporabnisko_ime": ime, "geslo": geslo})
    return c


def _prijavljen(c) -> bool:
    return c.get("/clani", follow_redirects=False).status_code == 200


def test_menjava_gesla_odjavi_ostale_seje(admin):
    druga = _seja(admin)
    assert _prijavljen(druga)
    novo = "Drugo-geslo-5678!X"
    admin.post("/profil/geslo", data={"csrf_token": _csrf(admin), "staro_geslo": GESLO,
                                      "novo_geslo": novo, "novo_geslo2": novo})
    assert _prijavljen(admin) and not _prijavljen(druga)


@pytest.mark.parametrize("dejanje", ["reset-geslo", "uredi"])
def test_administratorjeva_menjava_gesla_odjavi_uporabnika(admin, db, dejanje):
    u = Uporabnik(uporabnisko_ime="bralec", geslo_hash=hash_geslo(GESLO), vloga="bralec", aktiven=True)
    db.add(u)
    db.commit()
    seja = _seja(admin, "bralec")
    assert _prijavljen(seja)
    admin.post(f"/uporabniki/{u.id}/{dejanje}", data={"csrf_token": _csrf(admin), "novo_geslo": "Drugo-geslo-5678!X"})
    assert not _prijavljen(seja) and _prijavljen(admin)


def test_administrator_ostane_prijavljen_po_menjavi_lastnega_gesla(admin, db):
    uid = db.query(Uporabnik).one().id
    admin.post(f"/uporabniki/{uid}/uredi", data={"csrf_token": _csrf(admin), "vloga": "admin",
                                                 "novo_geslo": "Drugo-geslo-5678!X"})
    assert _prijavljen(admin)


@pytest.mark.parametrize("pot", ["/izvoz/uvozi", "/izvoz/uvozi-akos", "/izvoz/uvozi-placila"])
def test_nalaganje_brez_prijave_se_zavrne_pred_branjem(client, pot, monkeypatch):
    from starlette.requests import Request
    monkeypatch.setattr(Request, "form", lambda *a, **k: pytest.fail("telo zahteve je bilo prebrano"))
    odgovor = client.post(pot, files={"datoteka": ("x.xlsx", b"0" * 1000)}, follow_redirects=False)
    assert odgovor.headers["location"] == "/login"


def test_nalaganje_je_omejeno_ze_pred_branjem(admin):
    def odgovor(**kw):
        return admin.post("/izvoz/uvozi", follow_redirects=False, **kw).status_code
    assert odgovor(content=b"", headers={"content-length": str(12 * 1024 * 1024)}) == 413
    assert odgovor(content=iter([b"x"])) == 411
    assert odgovor(content=b"", headers={"content-length": "abc"}) == 411


@pytest.mark.parametrize("nacin", ["starttls", "ssl"])
def test_smtp_preveri_potrdilo_streznika(db, monkeypatch, nacin):
    import ssl
    from app import email
    konteksti = []

    class Smtp:
        def __init__(self, *a, context=None, **k): konteksti.append(context)
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def ehlo(self): pass
        def starttls(self, context=None): konteksti.append(context)
        def send_message(self, m): pass

    monkeypatch.setattr(email.smtplib, "SMTP", Smtp)
    monkeypatch.setattr(email.smtplib, "SMTP_SSL", Smtp)
    email.posli_email(_clan(db, elektronska_posta="a@example.org"), "Z", "T", 2026,
                      {"host": "h", "port": 1, "nacin": nacin, "uporabnik": "", "geslo": "", "od": "k@example.org"}, db)
    assert konteksti[-1].verify_mode == ssl.CERT_REQUIRED and konteksti[-1].check_hostname


# --- Meni -------------------------------------------------------------------

ADMIN_POVEZAVE = [f'class="nav-link " href="/{p}"' for p in ("uporabniki", "nastavitve", "audit")]


@pytest.mark.parametrize("pot", ["/clani/{id}/kartica", "/profil", "/profil/2fa-nastavi"])
def test_administratorski_meni_je_na_vseh_straneh(admin, db, pot):
    stran = admin.get(pot.format(id=_clan(db).id)).text
    assert all(p in stran for p in ADMIN_POVEZAVE)


def test_bralec_nima_administratorskega_menija(admin, db):
    db.add(Uporabnik(uporabnisko_ime="bralec", geslo_hash=hash_geslo(GESLO), vloga="bralec", aktiven=True))
    db.commit()
    seja = _seja(admin, "bralec")
    for pot in ("/profil", "/clani"):
        stran = seja.get(pot).text
        assert "Moj profil" in stran and not any(p in stran for p in ADMIN_POVEZAVE)
