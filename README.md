# Radio klub Člani – Upravljanje Članstva

Spletna aplikacija za upravljanje podatkov o članstvu radiokluba.
Deluje v brskalniku, gostuje na Windows, Linux, Mac, Synology NAS ali Raspberry Pi z Docker.

![Docker Image](https://github.com/s56oa/RadioklubUpravljanjeClanstva/actions/workflows/docker-publish.yml/badge.svg)

---

Za zagon lokalnih sprememb sledite [navodilom za razvoj](#razvoj-in-lokalni-build). [Pregled sprememb v 1.30](Izboljsave.md#različica-130) vključuje temno temo, predlogo za uvoz članov in posodobitve odvisnosti.

## Hitra namestitev z objavljeno sliko

Za namestitev iz registra GHCR potrebujete **dve konfiguracijski datoteki**.

### 1. Prenesite konfiguracijski datoteki

**Linux / macOS / Windows (PowerShell):**

```bash
mkdir radioklub-clanstvo
cd radioklub-clanstvo

# docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/s56oa/RadioklubUpravljanjeClanstva/main/docker-compose.yml -o docker-compose.yml

# .env predloga
curl -fsSL https://raw.githubusercontent.com/s56oa/RadioklubUpravljanjeClanstva/main/.env.example -o .env
```

### 2. Nastavite `.env` in zaženite

V `docker-compose.yml` pod `clanstvo` vključite `image: ghcr.io/s56oa/radioklubupravljanjeclanstva:latest` in zakomentirajte `build: .`, če je aktiven. V `.env` nastavite naključni ključ in začetno geslo administratorja (največ 72 bajtov UTF-8).

```ini
SECRET_KEY=<generirajte: python3 -c "import secrets; print(secrets.token_urlsafe(32))">
ADMIN_GESLO=<varno-geslo>
OKOLJE=produkcija
```

Pred prvim zagonom ustvarite mapo `data` z ukazom `mkdir data`. Aplikacija vanjo zapisuje bazo in dnevnik. Če se ob zagonu pojavi `Permission denied: '/app/data/app.log'`, [preverite lastništvo mape](Tehnicna-dokumentacija.md#pravice-za-mapo-data).

```bash
docker compose up -d --wait
```

Aplikacija je dostopna na: **http://localhost:8000**

Privzeti admin: `admin` / geslo iz `ADMIN_GESLO`. **Takoj po prijavi zamenjajte geslo!**

> Docker image se samodejno prenese iz GitHub Container Registry – gradnja ni potrebna.

---

## Posodobitev objavljene slike

```bash
docker compose pull
docker compose up -d --wait
```

Podatki v `./data/` ostanejo nespremenjeni. Migracije baze se izvedejo samodejno.

---

## Dokumentacija

| Dokument | Vsebina |
|----------|---------|
| **[Uporabniski-prirocnik.md](Uporabniski-prirocnik.md)** | Navodila za vse vloge: iskanje, vnos, plačila, aktivnosti, uvoz/izvoz |
| **[Tehnicna-dokumentacija.md](Tehnicna-dokumentacija.md)** | Namestitev z Docker, konfiguracija, HTTPS, vzdrževanje, arhitektura |
| **[Varnost.md](Varnost.md)** | Varnostni pregled, odprte ranljivosti, GDPR |
| **[Izboljsave.md](Izboljsave.md)** | Backlog funkcionalnosti in razvoj po različicah |

---

## Vloge uporabnikov

| Vloga | Opis |
|-------|------|
| **admin** | Polni dostop: člani, uporabniki, nastavitve, uvoz/izvoz, audit log |
| **urednik** | Dodaj/uredi člane, beleži plačila in aktivnosti, izvoz |
| **bralec** | Samo ogled |

Vsi uporabniki lahko prek **Moj profil** aktivirajo opcijsko **dvostopenjsko avtentikacijo (TOTP)** – Google Authenticator, Aegis ali katera koli TOTP aplikacija.

---

## Podprte platforme

- **Windows 10/11** (Docker Desktop z WSL2)
- Linux x64 (Ubuntu, Debian, …)
- Raspberry Pi 3B+ / 4 / 5 (ARM64)
- Mac z Apple Silicon (M1/M2/M3)
- Synology NAS Intel (DSM 7.2+, Container Manager)

Podrobna navodila za vsako platformo: **[Tehnicna-dokumentacija.md](Tehnicna-dokumentacija.md)**

---

## Razvoj in lokalni build

```bash
git clone https://github.com/s56oa/RadioklubUpravljanjeClanstva.git
cd RadioklubUpravljanjeClanstva

# Samo ob prvi namestitvi
cp .env.example .env
mkdir -p data
```

V `.env` nastavite `SECRET_KEY` in `ADMIN_GESLO`. V `docker-compose.yml` uporabite `build: .` in zakomentirajte `image:`. Po vsaki spremembi kode ali odvisnosti znova zgradite sliko.

```bash
docker compose up -d --build --wait
docker compose ps
```

### Testi

V ločeni razvojni kopiji s Pythonom 3.14 zaženite spodnje ukaze. `requirements-dev.txt` vključuje tudi odvisnosti aplikacije. Zadnji preverjeni zagon je uspešno opravil vseh 257 testov brez opozoril.

```bash
python -m pip install -r requirements-dev.txt
python -m pip check
python -m pytest tests/ -q -W error::DeprecationWarning
```
