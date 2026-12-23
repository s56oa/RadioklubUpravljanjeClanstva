import io
import json
import re
from datetime import date

from openpyxl import Workbook

from app.auth import hash_geslo
from app.main import APP_VERSION
from app.models import Uporabnik, Clan, Clanarina, Aktivnost, Nastavitev


def _login_csrf(client, db, vloga="admin") -> str:
    """Ustvari uporabnika, ga prijavi in vrne svež CSRF token."""
    u = Uporabnik(
        uporabnisko_ime="testuser2",
        geslo_hash=hash_geslo("Veljavno1234!ab"),
        vloga=vloga,
        ime_priimek="Test User2",
        aktiven=True,
    )
    db.add(u)
    db.commit()
    resp = client.get("/login")
    csrf = re.search(r'<input[^>]*name="csrf_token"[^>]*value="([^"]+)"', resp.text).group(1)
    client.post("/login", data={"csrf_token": csrf, "uporabnisko_ime": "testuser2",
                                "geslo": "Veljavno1234!ab"}, follow_redirects=False)
    resp = client.get("/profil")
    return re.search(r'<input[^>]*name="csrf_token"[^>]*value="([^"]+)"', resp.text).group(1)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _login(client, db, vloga="admin"):
    """Ustvari testnega uporabnika in ga prijavi. Vrne ime."""
    u = Uporabnik(
        uporabnisko_ime="testuser",
        geslo_hash=hash_geslo("Veljavno1234!ab"),
        vloga=vloga,
        ime_priimek="Test User",
        aktiven=True,
    )
    db.add(u)
    db.commit()

    resp = client.get("/login")
    match = re.search(r'<input[^>]*name="csrf_token"[^>]*value="([^"]+)"', resp.text)
    csrf_token = match.group(1)
    client.post(
        "/login",
        data={
            "csrf_token": csrf_token,
            "uporabnisko_ime": "testuser",
            "geslo": "Veljavno1234!ab",
        },
        follow_redirects=False,
    )


# ---------------------------------------------------------------------------
# Osnovni testi
# ---------------------------------------------------------------------------

def test_get_login(client):
    resp = client.get("/login")
    assert resp.status_code == 200


def test_get_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_verzijska_znacka_vsebuje_verzijo(client, db):
    _login(client, db)
    resp = client.get("/clani")
    assert resp.status_code == 200
    assert f"v{APP_VERSION}" in resp.text


def test_get_clani_brez_seje(client):
    resp = client.get("/clani", follow_redirects=False)
    assert resp.status_code == 302
    assert "/login" in resp.headers["location"]


def test_login_ok(client, db):
    # Ročno ustvari admin uporabnika (lifespan ne teče nad testno DB)
    u = Uporabnik(
        uporabnisko_ime="testadmin",
        geslo_hash=hash_geslo("Veljavno1234!ab"),
        vloga="admin",
        ime_priimek="Test Admin",
        aktiven=True,
    )
    db.add(u)
    db.commit()

    # Pridobi CSRF token iz GET /login
    resp = client.get("/login")
    assert resp.status_code == 200
    match = re.search(r'<input[^>]*name="csrf_token"[^>]*value="([^"]+)"', resp.text)
    assert match, "CSRF token not found in login form"
    csrf_token = match.group(1)

    # Pošlji login z CSRF tokenom
    resp = client.post(
        "/login",
        data={
            "csrf_token": csrf_token,
            "uporabnisko_ime": "testadmin",
            "geslo": "Veljavno1234!ab",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert "/clani" in resp.headers["location"]


def test_login_fail(client):
    # Pridobi CSRF token
    resp = client.get("/login")
    match = re.search(r'<input[^>]*name="csrf_token"[^>]*value="([^"]+)"', resp.text)
    assert match
    csrf_token = match.group(1)

    resp = client.post(
        "/login",
        data={
            "csrf_token": csrf_token,
            "uporabnisko_ime": "neobstaja",
            "geslo": "napacnoGeslo123!",
        },
        follow_redirects=False,
    )
    # Ostane na /login s statusom 200
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Testi za /aktivnosti
# ---------------------------------------------------------------------------

def test_get_aktivnosti_brez_seje(client):
    resp = client.get("/aktivnosti", follow_redirects=False)
    assert resp.status_code == 302
    assert "/login" in resp.headers["location"]


def test_get_aktivnosti_z_sejo(client, db):
    _login(client, db)
    resp = client.get("/aktivnosti")
    assert resp.status_code == 200
    assert "Evidenca aktivnosti" in resp.text


def test_get_aktivnosti_filtri(client, db):
    _login(client, db)
    for filtr in ("leto", "2leti", "10let", "vse"):
        resp = client.get(f"/aktivnosti?filter={filtr}")
        assert resp.status_code == 200


def test_get_aktivnosti_z_podatki(client, db):
    _login(client, db)
    # Ustvari testnega člana in aktivnost
    clan = Clan(priimek="Testni", ime="Član", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)
    akt = Aktivnost(clan_id=clan.id, leto=date.today().year, opis="Testna aktivnost", delovne_ure=2.0)
    db.add(akt)
    db.commit()

    resp = client.get("/aktivnosti?filter=leto")
    assert resp.status_code == 200
    assert "Testna aktivnost" in resp.text
    assert "Testni" in resp.text


# ---------------------------------------------------------------------------
# Testi za /clanarine
# ---------------------------------------------------------------------------

def test_get_clanarine_brez_seje(client):
    resp = client.get("/clanarine", follow_redirects=False)
    assert resp.status_code == 302
    assert "/login" in resp.headers["location"]


def test_get_clanarine_z_sejo(client, db):
    _login(client, db)
    resp = client.get("/clanarine")
    assert resp.status_code == 200
    assert "Evidenca plačil" in resp.text


def test_get_clanarine_filtri(client, db):
    _login(client, db)
    for filtr in ("leto", "2leti", "10let", "vse"):
        resp = client.get(f"/clanarine?filter={filtr}")
        assert resp.status_code == 200


def test_get_clanarine_z_podatki(client, db):
    _login(client, db)
    clan = Clan(priimek="Plačnik", ime="Janez", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)
    c = Clanarina(
        clan_id=clan.id,
        leto=date.today().year,
        datum_placila=date.today(),
        znesek="25.00",
    )
    db.add(c)
    db.commit()

    resp = client.get("/clanarine?filter=leto")
    assert resp.status_code == 200
    assert "Plačnik" in resp.text


# ---------------------------------------------------------------------------
# Testi za /dashboard
# ---------------------------------------------------------------------------

def test_get_dashboard_brez_seje(client):
    resp = client.get("/dashboard", follow_redirects=False)
    assert resp.status_code == 302
    assert "/login" in resp.headers["location"]


def test_get_dashboard_z_sejo(client, db):
    _login(client, db)
    resp = client.get("/dashboard")
    assert resp.status_code == 200
    assert "dashboard" in resp.text.lower()


def test_get_dashboard_z_clani(client, db):
    _login(client, db)
    # Ustvari testne podatke
    for priimek in ("Alfa", "Beta", "Gama"):
        c = Clan(priimek=priimek, ime="Test", tip_clanstva="Osebni", aktiven=True)
        db.add(c)
    db.commit()

    resp = client.get("/dashboard")
    assert resp.status_code == 200
    # Stat cards should show counts
    assert "3" in resp.text


# ---------------------------------------------------------------------------
# Testi za neplačniki filter na /clani
# ---------------------------------------------------------------------------

def test_clani_filter_leto_placila(client, db):
    _login(client, db)
    clan = Clan(priimek="Tester", ime="Filter", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)

    leto_zdaj = date.today().year
    c = Clanarina(
        clan_id=clan.id,
        leto=leto_zdaj,
        datum_placila=date.today(),
        znesek="25.00",
    )
    db.add(c)
    db.commit()

    # Filter na plačane za tekoče leto
    resp = client.get(f"/clani?placal=da&leto_placila={leto_zdaj}")
    assert resp.status_code == 200
    assert "Tester" in resp.text

    # Filter na neplačane za tekoče leto – clan je plačal, ne sme biti prikazan
    resp = client.get(f"/clani?placal=ne&leto_placila={leto_zdaj}")
    assert resp.status_code == 200
    assert "Tester" not in resp.text

    # Filter na neplačane za preteklo leto – ni plačila, mora biti prikazan
    resp = client.get(f"/clani?placal=ne&leto_placila={leto_zdaj - 1}")
    assert resp.status_code == 200
    assert "Tester" in resp.text


# ---------------------------------------------------------------------------
# V1: backup-excel – samo admin
# ---------------------------------------------------------------------------

def test_backup_excel_admin(client, db):
    """Admin dobi 200 in Excel vsebino."""
    _login(client, db, vloga="admin")
    resp = client.get("/izvoz/backup-excel")
    assert resp.status_code == 200
    assert "spreadsheetml" in resp.headers.get("content-type", "")


def test_backup_excel_urednik_zavrnjen(client, db):
    """Urednik dobi redirect – ne sme imeti dostopa."""
    _login(client, db, vloga="urednik")
    resp = client.get("/izvoz/backup-excel", follow_redirects=False)
    assert resp.status_code == 302
    assert "/izvoz" in resp.headers["location"]


def test_backup_excel_bralec_zavrnjen(client, db):
    """Bralec dobi redirect."""
    _login(client, db, vloga="bralec")
    resp = client.get("/izvoz/backup-excel", follow_redirects=False)
    assert resp.status_code == 302


# ---------------------------------------------------------------------------
# V2: clanarina izbrisi – IDOR zaščita (clan_id mora ujemati)
# ---------------------------------------------------------------------------

def test_clanarina_izbrisi_idor_blokiran(client, db):
    """Brisanje z napačnim clan_id ne izbriše clanarine drugega člana."""
    token = _login_csrf(client, db, vloga="urednik")
    clan_a = Clan(priimek="A", ime="Clan", tip_clanstva="Osebni", aktiven=True)
    clan_b = Clan(priimek="B", ime="Clan", tip_clanstva="Osebni", aktiven=True)
    db.add_all([clan_a, clan_b])
    db.commit()
    db.refresh(clan_a)
    db.refresh(clan_b)

    c = Clanarina(clan_id=clan_a.id, leto=2025, datum_placila=date(2025, 1, 1))
    db.add(c)
    db.commit()
    db.refresh(c)
    cid = c.id

    # Napadalec pošlje clan_id=clan_b.id, ampak clanarina_id pripada clan_a
    resp = client.post(
        f"/clanarine/izbrisi/{cid}",
        data={"csrf_token": token, "clan_id": clan_b.id},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    # Clanarina mora ostati – clan_id se ni ujemal
    assert db.query(Clanarina).filter(Clanarina.id == cid).first() is not None


def test_clanarina_izbrisi_pravilno(client, db):
    """Brisanje z ujemajočim clan_id uspešno zbriše clanarina."""
    token = _login_csrf(client, db, vloga="urednik")
    clan = Clan(priimek="Del", ime="Clan", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)

    c = Clanarina(clan_id=clan.id, leto=2025, datum_placila=date(2025, 1, 1))
    db.add(c)
    db.commit()
    db.refresh(c)
    cid = c.id

    resp = client.post(
        f"/clanarine/izbrisi/{cid}",
        data={"csrf_token": token, "clan_id": clan.id},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert db.query(Clanarina).filter(Clanarina.id == cid).first() is None


# ---------------------------------------------------------------------------
# C1+C2: validacija vnosa – napačen datum / es_stevilka → 200 z napako, ne 500
# ---------------------------------------------------------------------------

def test_clan_nov_napacen_datum_rd(client, db):
    """POST /clani/nov z neveljavnim datumom RD vrne 200 z napako, ne 500."""
    token = _login_csrf(client, db, vloga="urednik")
    resp = client.post(
        "/clani/nov",
        data={
            "csrf_token": token,
            "priimek": "Test",
            "ime": "Clan",
            "tip_clanstva": "Osebni",
            "veljavnost_rd": "ni-datum",
            "es_stevilka": "",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 200
    assert "Napačen format" in resp.text or "napak" in resp.text.lower()


def test_clan_nov_napacna_es_stevilka(client, db):
    """POST /clani/nov z neštevilčno E.S. številko vrne 200 z napako, ne 500."""
    token = _login_csrf(client, db, vloga="urednik")
    resp = client.post(
        "/clani/nov",
        data={
            "csrf_token": token,
            "priimek": "Test",
            "ime": "Clan",
            "tip_clanstva": "Osebni",
            "veljavnost_rd": "",
            "es_stevilka": "abc",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 200
    assert "Napačen format" in resp.text or "napak" in resp.text.lower()


# ---------------------------------------------------------------------------
# Multi-select filtri na /clani
# ---------------------------------------------------------------------------

def test_multi_select_tip(client, db):
    """?tip=Osebni&tip=Mladi → oba tipa v rezultatu, tretji ne."""
    _login(client, db)
    c1 = Clan(priimek="Osebni", ime="Clan", tip_clanstva="Osebni", aktiven=True)
    c2 = Clan(priimek="Mladi", ime="Clan", tip_clanstva="Mladi", aktiven=True)
    c3 = Clan(priimek="Druzinski", ime="Clan", tip_clanstva="Družinski", aktiven=True)
    db.add_all([c1, c2, c3])
    db.commit()

    resp = client.get("/clani?tip=Osebni&tip=Mladi&aktiven=")
    assert resp.status_code == 200
    assert "Osebni" in resp.text
    assert "Mladi" in resp.text
    assert "Druzinski" not in resp.text


def test_operaterski_razred_filter(client, db):
    """?operaterski_razred=A → samo člani z razredom A."""
    _login(client, db)
    c1 = Clan(priimek="RazredA", ime="Clan", tip_clanstva="Osebni", operaterski_razred="A", aktiven=True)
    c2 = Clan(priimek="RazredN", ime="Clan", tip_clanstva="Osebni", operaterski_razred="N", aktiven=True)
    db.add_all([c1, c2])
    db.commit()

    resp = client.get("/clani?operaterski_razred=A&aktiven=")
    assert resp.status_code == 200
    assert "RazredA" in resp.text
    assert "RazredN" not in resp.text


def test_filtrirani_izvoz(client, db):
    """GET /izvoz/clani-filtrirani?aktiven=da → 200 + Excel MIME type."""
    _login(client, db)
    c = Clan(priimek="Izvoz", ime="Test", tip_clanstva="Osebni", aktiven=True)
    db.add(c)
    db.commit()

    resp = client.get("/izvoz/clani-filtrirani?aktiven=da", follow_redirects=False)
    assert resp.status_code == 200
    assert "spreadsheetml" in resp.headers.get("content-type", "")


# ---------------------------------------------------------------------------
# Uredi clanarine
# ---------------------------------------------------------------------------

def test_uredi_clanarino_post(client, db):
    """POST /clanarine/uredi/{id} → posodobi datum, znesek, opombe."""
    token = _login_csrf(client, db, vloga="urednik")
    clan = Clan(priimek="UrejevalecC", ime="Test", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)
    c = Clanarina(clan_id=clan.id, leto=2024, datum_placila=date(2024, 1, 1), znesek="20")
    db.add(c)
    db.commit()
    db.refresh(c)

    resp = client.post(
        f"/clanarine/uredi/{c.id}",
        data={
            "csrf_token": token,
            "clan_id": clan.id,
            "datum_placila": "2024-03-15",
            "znesek": "25",
            "opombe": "Popravljeno",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    db.refresh(c)
    assert c.datum_placila == date(2024, 3, 15)
    assert c.znesek == "25"
    assert c.opombe == "Popravljeno"


def test_uredi_clanarino_neveljavni_datum(client, db):
    """POST /clanarine/uredi/{id} z napačnim datumom → redirect, vrednost nespremenjena."""
    token = _login_csrf(client, db, vloga="urednik")
    clan = Clan(priimek="UrejevalecCD", ime="Test", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)
    c = Clanarina(clan_id=clan.id, leto=2024, datum_placila=date(2024, 1, 1))
    db.add(c)
    db.commit()
    db.refresh(c)

    resp = client.post(
        f"/clanarine/uredi/{c.id}",
        data={"csrf_token": token, "clan_id": clan.id, "datum_placila": "ni-datum"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    db.refresh(c)
    assert c.datum_placila == date(2024, 1, 1)  # nespremenjen


def test_uredi_clanarino_idor_blokiran(client, db):
    """IDOR: uredi z napačnim clan_id ne sme posodobiti clanarine."""
    token = _login_csrf(client, db, vloga="urednik")
    clan_a = Clan(priimek="ClanAU", ime="Test", tip_clanstva="Osebni", aktiven=True)
    clan_b = Clan(priimek="ClanBU", ime="Test", tip_clanstva="Osebni", aktiven=True)
    db.add_all([clan_a, clan_b])
    db.commit()
    db.refresh(clan_a)
    db.refresh(clan_b)
    c = Clanarina(clan_id=clan_a.id, leto=2024, datum_placila=date(2024, 1, 1), znesek="20")
    db.add(c)
    db.commit()
    db.refresh(c)

    resp = client.post(
        f"/clanarine/uredi/{c.id}",
        data={"csrf_token": token, "clan_id": clan_b.id, "datum_placila": "2024-06-01", "znesek": "99"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    db.refresh(c)
    assert c.znesek == "20"  # nespremenjen


# ---------------------------------------------------------------------------
# Uredi aktivnosti
# ---------------------------------------------------------------------------

def test_uredi_aktivnost_post(client, db):
    """POST /aktivnosti/uredi/{id} → posodobi opis, leto, datum, ure."""
    token = _login_csrf(client, db, vloga="urednik")
    clan = Clan(priimek="UrejevalecA", ime="Test", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)
    a = Aktivnost(clan_id=clan.id, leto=2023, opis="Stara aktivnost", delovne_ure=2.0)
    db.add(a)
    db.commit()
    db.refresh(a)

    resp = client.post(
        f"/aktivnosti/uredi/{a.id}",
        data={
            "csrf_token": token,
            "clan_id": clan.id,
            "leto": 2024,
            "datum": "2024-05-10",
            "opis": "Nova aktivnost",
            "delovne_ure": "4.5",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    db.refresh(a)
    assert a.leto == 2024
    assert a.datum == date(2024, 5, 10)
    assert a.opis == "Nova aktivnost"
    assert a.delovne_ure == 4.5


def test_uredi_aktivnost_neveljavni_datum(client, db):
    """POST /aktivnosti/uredi/{id} z napačnim datumom → redirect, opis nespremenjen."""
    token = _login_csrf(client, db, vloga="urednik")
    clan = Clan(priimek="UrejevalecAD", ime="Test", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)
    a = Aktivnost(clan_id=clan.id, leto=2023, opis="Original")
    db.add(a)
    db.commit()
    db.refresh(a)

    resp = client.post(
        f"/aktivnosti/uredi/{a.id}",
        data={
            "csrf_token": token,
            "clan_id": clan.id,
            "leto": 2023,
            "datum": "ni-datum",
            "opis": "Spremenjen",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    db.refresh(a)
    assert a.opis == "Original"  # nespremenjen


def test_uredi_aktivnost_brez_pravic(client, db):
    """Bralec ne sme urejati aktivnosti."""
    token = _login_csrf(client, db, vloga="bralec")
    clan = Clan(priimek="UrejevalecAP", ime="Test", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)
    a = Aktivnost(clan_id=clan.id, leto=2023, opis="Original")
    db.add(a)
    db.commit()
    db.refresh(a)

    resp = client.post(
        f"/aktivnosti/uredi/{a.id}",
        data={"csrf_token": token, "clan_id": clan.id, "leto": 2023, "datum": "", "opis": "Spremenjen"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    db.refresh(a)
    assert a.opis == "Original"  # nespremenjen


def test_izbrisi_aktivnost_idor_blokiran(client, db):
    """Urednik ne sme brisati aktivnosti drugega člana z napačnim clan_id (IDOR zaščita)."""
    token = _login_csrf(client, db)
    clan_a = Clan(priimek="ClanA_AkIdr", ime="Test", tip_clanstva="Osebni", aktiven=True)
    clan_b = Clan(priimek="ClanB_AkIdr", ime="Test", tip_clanstva="Osebni", aktiven=True)
    db.add_all([clan_a, clan_b])
    db.commit()
    db.refresh(clan_a)
    db.refresh(clan_b)
    a = Aktivnost(clan_id=clan_a.id, leto=2023, opis="Original aktivnost")
    db.add(a)
    db.commit()
    db.refresh(a)
    aktivnost_id = a.id

    # Pošljemo pravilen aktivnost_id, a napačen clan_id (clan_b)
    resp = client.post(
        f"/aktivnosti/izbrisi/{aktivnost_id}",
        data={"csrf_token": token, "clan_id": clan_b.id},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    # Aktivnost mora ostati v bazi
    assert db.query(Aktivnost).filter(Aktivnost.id == aktivnost_id).first() is not None


def test_neplacniki_clan_z_vnosom_brez_datuma(client, db):
    """Član z Clanarina vnosom brez datum_placila mora biti med neplacniki."""
    from unittest.mock import patch
    _login(client, db)
    clan = Clan(priimek="NeplNoDatum", ime="Test", tip_clanstva="Osebni", aktiven=True,
                elektronska_posta="neplacnik@test.si")
    db.add(clan)
    db.commit()
    db.refresh(clan)

    # Clanarina obstaja za leto, ampak datum_placila je None
    c = Clanarina(clan_id=clan.id, leto=date.today().year, datum_placila=None)
    db.add(c)
    db.commit()

    # Preverimo da je člen v neplacniki filtru (prek clani.py, ne obvestila)
    resp = client.get(f"/clani?placal=ne&aktiven=da")
    assert resp.status_code == 200
    assert "NeplNoDatum" in resp.text


# ---------------------------------------------------------------------------
# v1.25: Dashboard agregatne poizvedbe
# ---------------------------------------------------------------------------

def test_dashboard_z_placili_in_urami(client, db):
    """Dashboard prikaže pravilne podatke za plačila in ure po letih (agregatne poizvedbe)."""
    _login(client, db)
    leto = date.today().year
    clan = Clan(priimek="DashTest", ime="Clan", tip_clanstva="Osebni", aktiven=True)
    db.add(clan)
    db.commit()
    db.refresh(clan)

    # Dodaj plačila za 2 leti
    for y in (leto, leto - 1):
        db.add(Clanarina(clan_id=clan.id, leto=y, datum_placila=date(y, 6, 1), znesek="25"))
    # Dodaj aktivnosti z urami
    db.add(Aktivnost(clan_id=clan.id, leto=leto, opis="Test", delovne_ure=5.5))
    db.add(Aktivnost(clan_id=clan.id, leto=leto - 1, opis="Lani", delovne_ure=3.0))
    db.commit()

    resp = client.get("/dashboard")
    assert resp.status_code == 200
    placila = json.loads(re.search(r"const placilaData = (\[.*?\]);", resp.text).group(1))
    ure = json.loads(re.search(r"const ureData = (\[.*?\]);", resp.text).group(1))
    assert placila[-2:] == [1, 1]
    assert ure[-2:] == [3.0, 5.5]


# ---------------------------------------------------------------------------
# v1.25: LIKE wildcard escape
# ---------------------------------------------------------------------------

def test_clani_iskanje_wildcard_escape(client, db):
    """Iskanje z % ali _ v nizu ne vrne vseh zapisov."""
    _login(client, db)
    c1 = Clan(priimek="Novak", ime="Janez", tip_clanstva="Osebni", aktiven=True)
    c2 = Clan(priimek="Kovač", ime="Ana", tip_clanstva="Osebni", aktiven=True)
    db.add_all([c1, c2])
    db.commit()

    # Iskanje z % ne sme vrniti vseh
    resp = client.get("/clani?q=%25&aktiven=")
    assert resp.status_code == 200
    # Noben clan nima % v imenu, rezultat mora biti prazen ali brez članov
    assert "Novak" not in resp.text
    assert "Kovač" not in resp.text


# ---------------------------------------------------------------------------
# v1.25: Audit log za profil operacije
# ---------------------------------------------------------------------------

def test_audit_log_geslo_spremenjeno(client, db):
    """Sprememba gesla zapiše audit log."""
    from app.models import AuditLog
    token = _login_csrf(client, db, vloga="admin")
    resp = client.post(
        "/profil/geslo",
        data={
            "csrf_token": token,
            "staro_geslo": "Veljavno1234!ab",
            "novo_geslo": "NovoGeslo5678!xy",
            "novo_geslo2": "NovoGeslo5678!xy",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    log = db.query(AuditLog).filter(AuditLog.akcija == "geslo_spremenjeno").first()
    assert log is not None


def test_audit_log_naprave_odjava(client, db):
    """Odjava zaupljivih naprav zapiše audit log."""
    from app.models import AuditLog
    token = _login_csrf(client, db, vloga="admin")
    resp = client.post(
        "/profil/odjavi-naprave",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    log = db.query(AuditLog).filter(AuditLog.akcija == "naprave_odjava").first()
    assert log is not None


# ---------------------------------------------------------------------------
# v1.25: Audit log za nastavitve
# ---------------------------------------------------------------------------

def test_audit_log_nastavitve_urejene(client, db):
    """Shranjevanje nastavitev zapiše audit log."""
    from app.models import AuditLog
    token = _login_csrf(client, db, vloga="admin")
    resp = client.post(
        "/nastavitve",
        data={
            "csrf_token": token,
            "klub_ime": "Test klub",
            "klub_oznaka": "S59TST",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    log = db.query(AuditLog).filter(AuditLog.akcija == "nastavitve_urejene").first()
    assert log is not None


# ---------------------------------------------------------------------------
# v1.27: H1 – Logout POST + CSRF
# ---------------------------------------------------------------------------

def test_logout_get_vrne_405(client, db):
    """GET /logout mora vrniti 405 – logout je samo POST."""
    _login(client, db)
    resp = client.get("/logout", follow_redirects=False)
    assert resp.status_code == 405


def test_logout_post_uspesen(client, db):
    """POST /logout z veljavnim CSRF tokenom odjavlja in preusmeri na /login."""
    token = _login_csrf(client, db)
    resp = client.post("/logout", data={"csrf_token": token}, follow_redirects=False)
    assert resp.status_code == 302
    assert "/login" in resp.headers["location"]


def test_logout_post_brez_csrf_zavrne(client, db):
    """POST /logout brez CSRF tokena vrne 403."""
    _login(client, db)
    resp = client.post("/logout", data={}, follow_redirects=False)
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# v1.27: C1 – CSRF token v obrazcu za brisanje uporabnika
# ---------------------------------------------------------------------------

def test_csrf_token_v_izbrisi_formi_uporabnikov(client, db):
    """Stran /uporabniki vsebuje CSRF token v obrazcu za brisanje."""
    _login(client, db)
    # Dodamo drugega uporabnika, ki ga admin vidi in mu se prikaže gumb za brisanje
    from app.models import Uporabnik as UporabnikModel
    from app.auth import hash_geslo as hg
    drugi = UporabnikModel(
        uporabnisko_ime="drugi",
        geslo_hash=hg("Veljavno1234!ab"),
        vloga="bralec",
        aktiven=True,
    )
    db.add(drugi)
    db.commit()
    resp = client.get("/uporabniki")
    assert resp.status_code == 200
    assert 'name="csrf_token"' in resp.text
    assert 'action="/uporabniki/' in resp.text
    assert "izbrisi" in resp.text


def test_izbrisi_uporabnika_z_csrf(client, db):
    """Admin uspešno izbriše drugega uporabnika z veljavnim CSRF tokenom."""
    token = _login_csrf(client, db, vloga="admin")
    from app.models import Uporabnik as UporabnikModel
    from app.auth import hash_geslo as hg
    brisanec = UporabnikModel(
        uporabnisko_ime="brisanec",
        geslo_hash=hg("Veljavno1234!ab"),
        vloga="bralec",
        aktiven=True,
    )
    db.add(brisanec)
    db.commit()
    db.refresh(brisanec)
    uid = brisanec.id

    resp = client.post(f"/uporabniki/{uid}/izbrisi", data={"csrf_token": token},
                       follow_redirects=False)
    assert resp.status_code == 302
    assert db.query(UporabnikModel).filter(UporabnikModel.id == uid).first() is None


# ---------------------------------------------------------------------------
# v1.27: H2 – Rate limiting na profil operacijah
# ---------------------------------------------------------------------------

def test_rate_limit_profil_geslo(client, db):
    """Po 10+ neuspelih poskusih po username-u vrne sporočilo o zaklepanju."""
    from datetime import datetime, timezone
    from app.models import LoginPoizkus
    token = _login_csrf(client, db, vloga="admin")
    # Simuliramo 10 neuspelih poskusov za username "testuser2" z drugega IP
    for _ in range(10):
        db.add(LoginPoizkus(
            ip="1.2.3.4",
            uporabnisko_ime="testuser2",
            cas=datetime.now(timezone.utc),
        ))
    db.commit()
    resp = client.post(
        "/profil/geslo",
        data={
            "csrf_token": token,
            "staro_geslo": "Veljavno1234!ab",
            "novo_geslo": "NovoGeslo5678!xy",
            "novo_geslo2": "NovoGeslo5678!xy",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 200
    assert "Preveč" in resp.text


# ---------------------------------------------------------------------------
# v1.27: H3 – Per-username rate limiting pri prijavi
# ---------------------------------------------------------------------------

def test_login_rate_limit_per_username(client, db):
    """10 neuspelih poskusov za isti username zaklene račun ne glede na IP."""
    from datetime import datetime, timezone
    from app.models import Uporabnik as UporabnikModel, LoginPoizkus
    from app.auth import hash_geslo as hg
    u = UporabnikModel(
        uporabnisko_ime="tarča",
        geslo_hash=hg("Veljavno1234!ab"),
        vloga="bralec",
        aktiven=True,
    )
    db.add(u)
    db.commit()
    for _ in range(10):
        db.add(LoginPoizkus(
            ip="9.9.9.9",
            uporabnisko_ime="tarča",
            cas=datetime.now(timezone.utc),
        ))
    db.commit()

    resp = client.get("/login")
    csrf = re.search(r'<input[^>]*name="csrf_token"[^>]*value="([^"]+)"', resp.text).group(1)
    resp = client.post(
        "/login",
        data={"csrf_token": csrf, "uporabnisko_ime": "tarča", "geslo": "Veljavno1234!ab"},
        follow_redirects=False,
    )
    assert resp.status_code == 200
    assert "Preveč" in resp.text


def test_predogledi_clanov_in_dvojniki(client, db):
    csrf = _login_csrf(client, db)
    db.add(Nastavitev(kljuc="uvoz_stolpec_ime", vrednost="Osebno ime"))
    db.add(Nastavitev(kljuc="uvoz_placila_znesek", vrednost="Plačano EUR"))
    db.commit()

    def predogled(priimek):
        wb = Workbook()
        wb.active.append(["Priimek", "Osebno ime"])
        wb.active.append([priimek, "Ana"])
        wb.active.append([priimek.upper(), " ana "])
        buf = io.BytesIO()
        wb.save(buf)
        resp = client.post("/izvoz/uvozi", data={"csrf_token": csrf},
                           files={"datoteka": ("test.xlsx", buf.getvalue())})
        assert "Preskočeni duplikati (1)" in resp.text
        return re.search(r'name="uvoz_uuid" value="([^"]+)"', resp.text).group(1)

    def potrdi(oznaka):
        return client.post("/izvoz/uvozi-potrdi", data={"csrf_token": csrf, "uvoz_uuid": oznaka})

    prvi = predogled("Novak")
    drugi = predogled("Kovač")
    assert "Predogled je potekel" in potrdi("").text
    assert "Predogled je potekel" in client.post(
        "/izvoz/uvozi-placila-potrdi", data={"csrf_token": csrf, "uvoz_uuid": prvi}
    ).text
    resp = potrdi(prvi)
    assert 'value="Osebno ime"' in resp.text
    assert 'value="Plačano EUR"' in resp.text
    assert "1 uvoženih, 1 preskočenih" in resp.text
    db.expire_all()
    assert db.query(Clan).one().priimek == "Novak"
    assert "Predogled je potekel" in potrdi(prvi).text
    assert "1 uvoženih, 1 preskočenih" in potrdi(drugi).text
    assert sorted(c.priimek for c in db.query(Clan)) == ["Kovač", "Novak"]


def test_neveljaven_excel_ohrani_nastavitve(client, db):
    csrf = _login_csrf(client, db)
    db.add(Nastavitev(kljuc="uvoz_stolpec_ime", vrednost="Osebno ime"))
    db.commit()
    prazen = io.BytesIO()
    Workbook().save(prazen)
    for url in ("/izvoz/uvozi", "/izvoz/uvozi-placila"):
        for podatki in (b"", b"pokvarjen xlsx", prazen.getvalue()):
            resp = client.post(url, data={"csrf_token": csrf},
                               files={"datoteka": ("test.xlsx", podatki)})
            assert resp.status_code == 200
            assert "Datoteke ni mogoče prebrati" in resp.text or "Datoteka je prazna" in resp.text
            assert 'value="Osebno ime"' in resp.text
    assert db.query(Clan).count() == 0


def test_smtp_geslo_v_nastavitvah(client, db):
    csrf = _login_csrf(client, db)
    db.add(Nastavitev(kljuc="smtp_geslo", vrednost="testno-geslo"))
    db.commit()
    assert "testno-geslo" not in client.get("/nastavitve").text

    def shrani(geslo, pricakovano, **dodatno):
        resp = client.post("/nastavitve", data={"csrf_token": csrf, "smtp_geslo": geslo, **dodatno})
        assert resp.status_code == 200
        assert "testno-geslo" not in resp.text
        assert "novo-geslo" not in resp.text
        db.expire_all()
        assert db.get(Nastavitev, "smtp_geslo").vrednost == pricakovano

    shrani("", "testno-geslo")
    shrani("novo-geslo", "novo-geslo")
    shrani("", "", izbrisi_smtp_geslo="1")
