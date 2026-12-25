# Tehnična dokumentacija – Radio klub Člani

*Različica 1.30 · Posodobljeno 25. 12. 2026*

---

## Kazalo

1. [Pregled arhitekture](#1-pregled-arhitekture)
2. [Sistemske zahteve](#2-sistemske-zahteve)
3. [Namestitev z Dockerjem](#3-namestitev-z-dockerjem)
   - [Linux x64 (Ubuntu / Debian)](#31-linux-x64-ubuntu--debian)
   - [Raspberry Pi (ARM64)](#32-raspberry-pi-arm64)
   - [Mac z Apple Silicon (ARM)](#33-mac-z-apple-silicon-arm)
   - [Synology NAS Intel](#34-synology-nas-intel)
   - [Windows 10/11 (Docker Desktop)](#35-windows-1011-docker-desktop)
4. [Konfiguracija (.env)](#4-konfiguracija-env)
5. [HTTPS z Nginx reverse proxy](#5-https-z-nginx-reverse-proxy)
6. [Vzdrževanje](#6-vzdrževanje)
   - [Backup baze podatkov](#backup-baze-podatkov)
   - [Čiščenje audit loga](#čiščenje-audit-loga)
   - [Pregled dnevnika aplikacije](#pregled-dnevnika-aplikacije)
7. [Posodobitev aplikacije](#7-posodobitev-aplikacije)
8. [CI/CD – GitHub Actions in Container Registry](#8-cicd--github-actions-in-container-registry)
9. [Lokalni razvoj brez Dockerja](#9-lokalni-razvoj-brez-dockerja)
10. [Arhitektura podatkovnega modela](#10-arhitektura-podatkovnega-modela)
11. [Varnostne opombe](#11-varnostne-opombe)
12. [Testi](#12-testi)

---

## 1. Pregled arhitekture

```
Brskalnik
    │ HTTP(S)
    ▼
[Nginx reverse proxy]   ← opcijsko, za HTTPS in javni dostop
    │
    ▼
FastAPI (uvicorn)       ← Python 3.14, port 8000
    │
    ├── Jinja2 templates  ← server-side rendering
    ├── SQLAlchemy ORM    ← dostop do baze
    │       │
    │       ▼
    │   SQLite            ← data/clanstvo.db (Docker volume ./data/)
    │
    └── openpyxl          ← uvoz/izvoz Excel
```

### Ključne komponente

| Komponenta | Tehnologija | Verzija |
|------------|-------------|---------|
| Backend | Python + FastAPI | 3.14 / 0.168.5 |
| Spletno ogrodje ASGI | Starlette | 1.11.2 |
| Obrazci in datoteke | python-multipart / aiofiles | 0.0.37 / 25.1.0 |
| Odjemalec za AKOS | HTTPX | 0.29.0 |
| ASGI strežnik | uvicorn[standard] | 0.58.0 |
| Baza podatkov | SQLite prek SQLAlchemy | 2.1.10 |
| Predloge | Jinja2 | 3.1 |
| Avtentikacija | SessionMiddleware + bcrypt 5.1.0, `UserValidationMiddleware` (preverjanje uporabnika proti bazi ob vsaki zahtevi) | — |
| Varnostni headerji | `SecurityHeadersMiddleware`: CSP z nonce-om, SRI za CDN vire | — |
| 2FA (TOTP) | pyotp + segno (SVG QR) | 2.9 / 1.6 |
| Zaupljive naprave | SHA-256 token v SQLite, httponly cookie 30 dni | — |
| IP resolving | uvicorn ProxyHeadersMiddleware (X-Forwarded-For) | — |
| Migracije | Alembic | 1.13+ |
| Logging | RotatingFileHandler → data/app.log (5 MB × 5) | — |
| Kontekst kluba | KlubContextMiddleware → request.state (60s cache, preskoči /static/) | — |
| E-pošta | smtplib (stdlib) + Jinja2 render + CID inline PNG embed | — |
| Frontend | Bootstrap 5.3 + DataTables + Bootstrap Icons + Chart.js | CDN |
| Excel | openpyxl | 3.1 |
| PDF generacija | fpdf2 + DejaVuSans TTF | 2.7+ |

### Tema in nastavitve

Skript `app/static/theme.js` pred prikazom strani nastavi Bootstrapov atribut `data-bs-theme`. Privzeta tema sledi nastavitvi naprave (`prefers-color-scheme`), tudi če se ta spremeni med uporabo. Ročna izbira ima prednost in se shrani v `localStorage` pod ključem `clanstvo.theme`. Predloga `_theme_toggle.html` se uporablja v navigaciji, ob prijavi in pri 2FA. Dogodek `themechange` osveži barve grafov Chart.js.

### Uvoz in predogledi

Administrator prenese predlogo prek `GET /izvoz/uvozi/predloga.xlsx`. Aplikacija sestavi glavo iz nastavitev uvoza članov. Podatke bere z lista `ListaVsi`, vzorčni zapis je na listu `Primer`. [Uporabniški priročnik](Uporabniski-prirocnik.md#10-uvoz-podatkov-iz-excel) opisuje pripravo lastne datoteke.

V `app/routers/izvoz.py` predogled in potrditev članov uporabljata skupno funkcijo `_vrstice_clanov`. Ta primerja pare priimka in imena z obstoječimi člani in že prebranimi vrsticami. Ob napačni ali prazni datoteki se prikaže pojasnilo. Funkcija `_stran_uvoza` ob ponovnem prikazu prebere shranjene nastavitve stolpcev za člane in plačila.

Za člane, plačila, AKOS in AKOS API se podatki predogleda začasno shranijo v `data/tmp/`. Obrazec za potrditev vsebuje `csrf_token` in `uvoz_uuid`. Strežnik preveri pripadnost seji in vrsti uvoza ter z enim preimenovanjem datoteke prepreči dvojni prevzem istega predogleda. Seja hrani največ deset odprtih predogledov. Aplikacija ob zagonu počisti preostale začasne datoteke, zato je treba po ponovnem zagonu predoglede pripraviti znova.

### Struktura map

```
UpravljanjeClanstva/
├── app/
│   ├── main.py           – FastAPI app, middleware, login/logout/2FA, _run_migrations(), _nastavi_logging()
│   ├── database.py       – SQLite engine (PRAGMA foreign_keys=ON), get_db(), sqlite_pot()
│   ├── models.py         – SQLAlchemy modeli (vključno ZaupljivaNaprava, EmailPredloga)
│   ├── auth.py           – gesla, vloge, zaščita endpointov
│   ├── config.py         – branje nastavitev iz baze
│   ├── csrf.py           – CSRF token zaščita
│   ├── audit_log.py      – log_akcija() helper
│   ├── excel.py          – dodaj_vrstico(): varen zapis v izvoze .xlsx
│   ├── upn.py            – UPN QR generiranje (ZBS standard, segno)
│   ├── email.py          – SMTP pošiljanje, UPN QR CID inline embed, Jinja2 render predlog, pogojni QR (vkljuci_qr), priponke podpora (MIMEMultipart mixed)
│   ├── email_predloge_seed.py – seed 6 predlog (2 plačilni z QR, 3 tematski: potečena RD, podatki člana, univerzalna; 1 kartica brez QR)
│   ├── routers/          – FastAPI routerji (clani, clanarine, aktivnosti, dashboard, izvoz, vloge, upn, obvestila, …)
│   ├── templates/        – Jinja2 HTML predloge (clani/, clanarine/, aktivnosti/, dashboard/, obvestila/, nastavitve/)
│   └── static/           – style.css, theme.js, ikone
│       └── fonts/        – DejaVuSans.ttf, DejaVuSans-Bold.ttf (za PDF generacijo kartice)
├── alembic/              – Alembic migracije
│   ├── env.py
│   ├── script.py.mako
│   └── versions/
│       ├── 001_initial_schema.py   – vse tabele do v1.11
│       ├── 002_zaupljive_naprave.py
│       ├── 003_login_poskusi.py
│       ├── 004_clan_vloge.py
│       ├── 005_email_predloge.py
│       ├── 006_indeksi.py
│       ├── 007_email_predloge_qr.py
│       ├── 008_email_predloge_kartica.py
│       ├── 009_login_poskusi_username.py
│       └── 010_fk_sirote_totp_korak.py
├── data/                 – SQLite baza + dnevnik (Docker volume, ni v image-u)
│   ├── tmp/              – začasni predogledi uvozov
│   ├── clanstvo.db
│   └── app.log           – rotating log (5 MB × 5)
├── tests/                – pytest testi
├── alembic.ini
├── Dockerfile
├── docker-compose.yml
├── requirements.in, requirements-dev.in    – neposredne odvisnosti (urejamo ročno)
├── requirements.txt, requirements-dev.txt  – vse različice s kontrolnimi vsotami (ustvari uv)
└── .env.example
```

---

## 2. Sistemske zahteve

### Za namestitev z Dockerjem

| Platforma | Minimalne zahteve |
|-----------|-------------------|
| **Windows 10/11** | Docker Desktop 4.x z WSL2, 4 GB RAM (priporočeno 8 GB) |
| Linux x64 | Docker Engine 24+, Docker Compose v2, 512 MB RAM |
| Raspberry Pi | Pi 3B+ ali novejši (ARM64), Docker Engine 24+, 512 MB RAM |
| Mac ARM | Docker Desktop 4.x (Apple Silicon) |
| Synology NAS Intel | DSM 7.2+, Container Manager 2.x |

> **Raspberry Pi Zero in Pi 1** nista podprta – Python 3.14 slim image ne podpira ARMv6.

### Za lokalni razvoj (brez Dockerja)

- Python 3.14+
- pip

---

## 3. Namestitev z Dockerjem

### Splošni koraki za vse platforme

Pred namestitvijo pridobite kodo aplikacije (klonirajte repozitorij ali prekopirajte mapo) in ustvarite `.env` datoteko:

```bash
cp .env.example .env
```

Uredite `.env` z ustreznimi vrednostmi (obvezno `SECRET_KEY` in `ADMIN_GESLO` – glejte [poglavje 4](#4-konfiguracija-env)).

---

### Pravice za mapo data

Lokalna konfiguracija uporablja `build: .`. Za gradnjo potrebujete izvorno kodo. Za uporabo objavljene slike vklopite `image: ghcr.io/s56oa/radioklubupravljanjeclanstva:latest` in zakomentirajte `build: .`.

Pred prvim zagonom ustvarite mapo `data`. Vsebnik jo priklopi na `/app/data`, kamor uporabnik `appuser` zapisuje dnevnik, bazo in predoglede. Če zagonski dnevnik vsebuje `Permission denied: '/app/data/app.log'`, preverite uporabnika in lastništvo priklopljene mape.

```bash
docker compose run --rm --no-deps --entrypoint id clanstvo
docker compose run --rm --no-deps --entrypoint ls clanstvo -ldn /app/data
```

Če je lastnik mape `root` in uporabnik aplikacije nima pravice pisanja, nastavite lastnika mape na uporabnika iz slike. Ukaz spremeni lastništvo same mape. Pri obstoječi namestitvi preverite tudi pravice za `app.log`, `clanstvo.db` in `tmp/`.

```bash
docker compose run --rm --no-deps --user 0:0 --entrypoint chown clanstvo --no-dereference appuser:appuser /app/data
docker compose up -d --force-recreate --wait clanstvo
docker compose ps
```

### 3.1 Linux x64 (Ubuntu / Debian)

#### Predpogoj: namestitev Dockerja

```bash
# Posodobi pakete in namesti odvisnosti
sudo apt update && sudo apt install -y ca-certificates curl gnupg

# Dodaj Docker GPG ključ in repozitorij
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
  https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list

# Namesti Docker in Compose
sudo apt update && sudo apt install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin

# Dodaj trenutnega uporabnika v skupino docker (brez sudo)
sudo usermod -aG docker $USER
newgrp docker
```

#### Zagon aplikacije

```bash
# Premaknite se v mapo z aplikacijo
cd /opt/radioklub-clanstvo   # ali katerakoli lokacija

# Ustvarite in uredite .env
cp .env.example .env
nano .env

# Ustvarite mapo za bazo podatkov
mkdir -p data

# Zaženite aplikacijo
docker compose up -d

# Preverite status
docker compose ps
docker compose logs -f
```

Aplikacija je dostopna na `http://localhost:8000` (samo lokalno). Za dostop z omrežja glejte [poglavje 5](#5-https-z-nginx-reverse-proxy).

#### Samodejni zagon ob zagonu sistema

`restart: unless-stopped` v `docker-compose.yml` poskrbi, da se vsebnik samodejno zažene po ponovnem zagonu strežnika.

---

### 3.2 Raspberry Pi (ARM64)

Podprti modeli: **Pi 3B+, Pi 4, Pi 5, Pi Zero 2 W** (ARM64 / aarch64).

#### Predpogoj: namestitev Dockerja na Pi

```bash
# Priporočen način za Raspberry Pi OS (64-bit)
curl -fsSL https://get.docker.com | sudo sh

# Dodaj pi v skupino docker
sudo usermod -aG docker pi
newgrp docker

# Preveri verzijo
docker --version
docker compose version
```

#### Prilagoditev Dockerfila (ni potrebna)

`python:3.14-slim` je **multi-arch** image in podpira ARM64 nativno – ni treba spreminjati `Dockerfile`.

#### Zagon aplikacije

```bash
cd ~/radioklub-clanstvo
cp .env.example .env
nano .env

# Ustvarite mapo za bazo podatkov
mkdir -p data

# Zaženite aplikacijo
docker compose up -d

# Preverite
docker compose ps
```

> **Namig za Pi:** Baza podatkov se nahaja v `./data/clanstvo.db`. Za zanesljivo delovanje priporočamo shranjevanje na SSD (USB) namesto na SD kartico, ki je bolj dovzetna za poškodbe ob izpadu napajanja.

```bash
# Primer premika data mape na USB SSD na /mnt/ssd
mkdir -p /mnt/ssd/radioklub/data
# V docker-compose.yml spremenite volume:
#   - /mnt/ssd/radioklub/data:/app/data
```

---

### 3.3 Mac z Apple Silicon (ARM)

#### Predpogoj: Docker Desktop

Prenesite in namestite **Docker Desktop for Mac** (Apple Silicon verzija) z uradne strani Docker.

Po namestitvi zagotovite, da je Docker Desktop zagnan (ikona v menijski vrstici).

#### Zagon aplikacije

```bash
# V Terminalu
cd ~/Projekti/radioklub-clanstvo   # ali kjer je aplikacija

cp .env.example .env
open -e .env   # uredi v TextEditu, ali uporabite nano/vim

mkdir -p data
docker compose up -d

# Preverite
docker compose ps
docker compose logs -f
```

Aplikacija je dostopna na `http://localhost:8000`.

> `python:3.14-slim` vsebuje ARM64 plast – gradnja je nativna in hitra (< 1 min na M-čipu).

#### Samodejni zagon

Docker Desktop ima vgrajeno nastavitev **"Start Docker Desktop when you log in"**. Vsebniki z `restart: unless-stopped` se zaženejo samodejno ob zagonu Docker Desktop-a.

---

### 3.4 Synology NAS Intel

Podprti modeli z Intel/AMD64 procesorjem: DS223+, DS723+, DS923+, DS1522+, RS422+ in drugi z DSM 7.2+.

Na Synology je mogoče aplikacijo zagnati na dva načina: prek grafičnega vmesnika Container Manager ali prek SSH.

---

#### Način A: Container Manager (grafični vmesnik)

**Predpogoj:** V **Package Center** namestite **Container Manager**.

**Korak 1 – Prenesite kodo na NAS**

Prenesite zip arhiv aplikacije in ga razpakirajte v skupno mapo, npr. `/volume1/docker/radioklub-clanstvo/`.

Prek **File Station** → naložite vse datoteke aplikacije.

**Korak 2 – Ustvarite .env datoteko**

Prek SSH (Putty / Terminal) ali File Station uredite oz. ustvarite `.env`:

```
SECRET_KEY=<vaš-dolg-naključni-niz>
ADMIN_GESLO=<varno-geslo>
OKOLJE=produkcija
KLUB_IME=<polno ime kluba>
KLUB_OZNAKA=<klicni znak>
```

**Korak 3 – Ustvarite projekt**

1. Odprite **Container Manager** → **Project** → **Create**.
2. Izberite **Build from docker-compose.yml**.
3. V polju **Path** izberite mapo `/volume1/docker/radioklub-clanstvo/`.
4. Potrdite nastavitve in kliknite **Build**.

**Korak 4 – Preverite dostopnost**

Aplikacija je dostopna na `http://<IP-NAS>:8000` znotraj lokalnega omrežja.

---

#### Način B: SSH (priporočen za napredne)

**Predpogoj:** V **Control Panel → Terminal & SNMP** omogočite SSH dostop.

```bash
# Povežite se na NAS
ssh admin@192.168.1.x

# Premaknite se v mapo z aplikacijo
cd /volume1/docker/radioklub-clanstvo

# Ustvarite .env
cp .env.example .env
vi .env   # uredite vrednosti

# OBVEZNO: ustvarite mapo za bazo podatkov pred prvim zagonom
# Preverite pravice za pisanje uporabnika appuser
mkdir -p data

# Zaženite (Docker Compose je na DSM 7 del Container Manager)
docker compose up -d

# Preverite – aplikacija je dostopna na http://<IP-NAS>:8080
docker compose ps
docker compose logs --tail=20
```

> **Opomba za port:** V `docker-compose.yml` nastavite port na `<IP-NAS>:8080:8000` ali samo `8080:8000` (ne `127.0.0.1:8080:8000`, ker s tem port ostane dostopen samo lokalno na NAS-u in ne iz omrežja). Aplikacijo dosežete na `http://<IP-NAS>:8080`, ne `http://localhost:8080`.

---

#### Synology Reverse Proxy (za dostop z URL-jem in HTTPS)

Za dostop prek `https://clanstvo.vasadomena.si` ali `https://NAS:443/clanstvo`:

1. **Control Panel → Login Portal → Advanced → Reverse Proxy**
2. Kliknite **Create**:
   - **Source protocol:** HTTPS, vrata 443, ime gostitelja (npr. `clanstvo.vasdns.synology.me`)
   - **Destination:** HTTP, `localhost`, vrata `8000`
3. Na zavihku **Custom Header** dodajte:
   - `X-Forwarded-For` → `$proxy_add_x_forwarded_for`
   - `X-Real-IP` → `$remote_addr`
4. Za HTTPS certifikat: **Control Panel → Security → Certificate** → ustvarite Let's Encrypt certifikat za vašo domeno.

> **Opomba za Synology QuickConnect:** QuickConnect ne podpira posredovanja za aplikacije na netandardnih portih. Priporočamo Synology DDNS + Let's Encrypt + Reverse Proxy.

---

### 3.5 Windows 10/11 (Docker Desktop)

Docker Desktop za Windows poganja Linux vsebnike prek WSL2 (Windows Subsystem for Linux 2). Ker je Docker image zgrajen za linux/amd64, deluje na Windows brez prilagoditev.

#### Predpogoj: Docker Desktop z WSL2

1. **Namestite WSL2** (če še ni):
   - Odprite **PowerShell kot administrator** in zaženite:
     ```powershell
     wsl --install
     ```
   - Po ponovnem zagonu računalnika se WSL2 z Ubuntu nastavi samodejno.

2. **Namestite Docker Desktop** z uradne strani Docker:
   - Prenesite **Docker Desktop for Windows** in zaženite namestitveni program.
   - Med namestitvijo zagotovite, da je izbrana opcija **Use WSL 2 instead of Hyper-V**.
   - Po namestitvi zaženite Docker Desktop (ikona v sistemski vrstici).

3. **Preverite namestitev** (v PowerShell ali Command Prompt):
   ```powershell
   docker --version
   docker compose version
   ```

#### Zagon aplikacije

Odprite **PowerShell** ali **Windows Terminal**:

```powershell
# Ustvarite mapo za aplikacijo
mkdir C:\radioklub-clanstvo
cd C:\radioklub-clanstvo

# Prenesite konfiguracijski datoteki
curl -fsSL https://raw.githubusercontent.com/s56oa/RadioklubUpravljanjeClanstva/main/docker-compose.yml -o docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/s56oa/RadioklubUpravljanjeClanstva/main/.env.example -o .env

# Uredite .env (obvezno SECRET_KEY in ADMIN_GESLO)
notepad .env

# Ustvarite mapo za bazo podatkov
mkdir data

# Zaženite aplikacijo
docker compose up -d

# Preverite status
docker compose ps
docker compose logs -f
```

Aplikacija je dostopna na `http://localhost:8000`.

> **Opomba:** V PowerShellu mapo ustvarite z ukazom `mkdir data`. Docker Desktop z WSL2 samodejno nastavi ustrezne pravice za bind mount volumne.

#### Samodejni zagon

Docker Desktop ima nastavitev **Settings → General → Start Docker Desktop when you sign in to your computer**. Vsebniki z `restart: unless-stopped` se zaženejo samodejno ob zagonu Docker Desktop.

#### Posebnosti za Windows

- **Pot do data mape:** `docker-compose.yml` uporablja relativno pot `./data:/app/data`. Na Windows se `./data` preslika v podmapa trenutnega direktorija (npr. `C:\radioklub-clanstvo\data`).
- **Firewall:** Windows Defender Firewall lahko vpraša za dovoljenje ob prvem zagonu Docker Desktop. Dovolite dostop za zasebna omrežja.
- **Backup baze:** Baza je v `data\clanstvo.db` — za backup prekopirajte to datoteko. Priporočamo, da backup naredite ko je vsebnik ustavljen (`docker compose stop`), ali pa uporabite funkcijo **Izvoz** v aplikaciji.
- **Posodobitev:** Enako kot na drugih platformah: `docker compose pull && docker compose up -d`.

---

## 4. Konfiguracija (.env)

Pred zagonom kopirajte `.env.example` v `.env` in nastavite vse vrednosti.

```bash
cp .env.example .env
```

### Spremenljivke okolja

| Spremenljivka | Obvezno | Opis | Primer |
|--------------|---------|------|--------|
| `SECRET_KEY` | **DA** | Ključ za podpisovanje session piškotkov. Mora biti dolg (32+ znakov), naključen, edinstven. V `OKOLJE=produkcija` se aplikacija s privzetim ali krajšim ključem **ne zažene**. | `openssl rand -hex 32` |
| `ADMIN_GESLO` | **DA** | Začetno geslo administratorja ob **prvi** namestitvi, največ 72 bajtov v zapisu UTF-8. V produkciji se aplikacija ob prvem zagonu s privzetim geslom ne zažene. Po namestitvi zamenjajte prek UI. | `MojeGeslo123!XY` |
| `OKOLJE` | ne | `razvoj` ali `produkcija`. V produkciji se gesla ne izpisujejo v loge. | `produkcija` |
| `KLUB_IME` | ne | Polno ime kluba. Nastavljivo tudi prek UI (Nastavitve). | `Radio klub Primer` |
| `KLUB_OZNAKA` | ne | Klicni znak kluba. Prikazuje se v navigacijski vrstici. Nastavljivo tudi prek UI. | `S5XYZ` |

### Generiranje SECRET_KEY

```bash
# Z Pythonom
python3 -c "import secrets; print(secrets.token_urlsafe(32))"

# Ali z opensslom
openssl rand -hex 32
```

### Primer `.env`

```ini
SECRET_KEY=kHFz8rXp2mNqL9tVbJ0yE5wA3uGcD7sI1oP6hY4
ADMIN_GESLO=MojVarnoGeslo2025!
OKOLJE=produkcija
KLUB_IME=Radio klub Primer
KLUB_OZNAKA=S5XYZ
```

> **Opomba:** `KLUB_IME` in `KLUB_OZNAKA` sta opcijski – klub in oznako je mogoče nastaviti tudi prek spletnega vmesnika **Nastavitve** po prvi prijavi. Vrednosti v `.env` se upoštevajo samo ob prvi namestitvi (ko nastavitev v bazi še ne obstaja).

> **.env datoteke ne smete shraniti v git repozitorij.** Preverite, da je `.env` vnesen v `.gitignore`.

---

## 5. HTTPS in javni dostop

### Tipična uporaba – lokalno omrežje ali VPN

Za večino radioklubov je aplikacija dostopna samo znotraj lokalnega omrežja ali prek VPN. V tem primeru **HTTPS ni potreben** – promet ne zapusti zaupljivega omrežja in aplikacija deluje varno brez sprememb.

### Javni dostop prek interneta

Kadar je aplikacija dostopna iz javnega interneta, je HTTPS obvezen. Vso varnostno konfiguracijo (SSL, HSTS) uredite na **reverse proxy-u** – kode aplikacije ni treba spreminjati.

#### HSTS (Strict-Transport-Security)

HSTS header pove brskalniku, naj za to domeno vedno uporablja HTTPS in nikoli ne pošlje piškotkov po HTTP. To zadostuje za popolno zaščito session cookijev – ni treba posegati v kodo aplikacije.

---

### 5A. Synology NAS – Let's Encrypt in vgrajen reverse proxy

Ta postopek velja za Synology NAS z DSM 7.2+ na katerem že tečejo druge storitve. Vsaka domena ima lasten certifikat in lastno reverse proxy pravilo – obstoječe storitve se ne spremenijo.

Primer spodaj uporablja domeno `clani.s59dgo.org` – zamenjajte z dejansko domeno vašega kluba.

#### Predpogoj: Port forwarding na usmerjevalniku

Let's Encrypt za pridobitev certifikata potrebuje **port 80** (HTTP-01 challenge). Poleg 443, ki je verjetno že preusmerjen, dodajte še port 80:

| Ime | Zunanji port | Protokol | Destinacija (IP NAS-a) | Interni port |
|-----|-------------|----------|------------------------|-------------|
| NAS-HTTPS | 443 | TCP | 192.168.x.x | 443 |
| NAS-HTTP | 80 | TCP | 192.168.x.x | 80 |

> Port 80 mora ostati odprt – Synology DSM ga potrebuje za samodejno obnovo certifikata (vsake 90 dni).

#### Korak 1: Pridobi Let's Encrypt certifikat

**DSM → Control Panel → Security → Certificate → Add**

1. Kliknite **Add** → **Add a new certificate** → **Next**
2. Izberite: **Get a certificate from Let's Encrypt**
3. Vnesite:
   - **Domain name:** `clani.s59dgo.org`
   - **Email:** vaš e-naslov (za obvestila o obnovi)
   - **Subject Alternative Name:** pustite prazno
4. Kliknite **Apply**

DSM bo kontaktiral Let's Encrypt, opravil HTTP challenge in shranil certifikat. Postopek traja ~30 sekund.

> Če imate wildcard certifikat (`*.s59dgo.org`), ki že pokriva `clani.s59dgo.org`, ta korak preskočite.

#### Korak 2: Nastavi Reverse Proxy

**DSM → Control Panel → Login Portal → Advanced → Reverse Proxy → Create**

Izpolnite polja:

| Polje | Vrednost |
|-------|----------|
| Reverse Proxy Name | `clani-s59dgo` |
| Protocol (Source) | `HTTPS` |
| Hostname | `clani.s59dgo.org` |
| Port | `443` |
| Protocol (Destination) | `HTTP` |
| Hostname | `localhost` |
| Port | `8000` |

> Preverite kateri port ima vaš Docker container. V `docker-compose.yml` poiščite vrstico `ports`. Če imate `- "8080:8000"`, je destinacijski port `8080`.

Po ustvaritvi pravila kliknite **Edit** → zavihek **Custom Header** → **Create** → **Header**:

| Header Name | Header Value |
|-------------|-------------|
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` |

Kliknite **Save**.

> **Opomba glede `includeSubDomains`:** Če imate na isti domeni druge subdomene brez HTTPS, uporabite samo `max-age=31536000`.

#### Korak 3: Dodeli certifikat domeni

**DSM → Control Panel → Security → Certificate → Configure**

V seznamu poiščite vrstico `clani.s59dgo.org` (reverse proxy service) in ji dodelite certifikat `clani.s59dgo.org` (Let's Encrypt, pridobljen v koraku 1).

Obstoječe storitve na NAS-u ohranijo svoje certifikate – vsaka domena je neodvisna.

#### Korak 4: Preveri Docker port binding

Synology reverse proxy komunicira z Dockerjem interno, zato mora biti port dostopen na `localhost`. Preverite `docker-compose.yml`:

```yaml
# Pravilno – dostopno lokalno na NAS-u (priporočeno):
ports:
  - "127.0.0.1:8000:8000"

# Ali brez IP omejitve (bolj ohlapno, a deluje):
ports:
  - "8000:8000"
```

Če ste med namestitvijo nastavili specifičen IP NAS-a (npr. `192.168.3.6:8080:8000`), ga zamenjajte nazaj na `127.0.0.1:8000:8000`, saj bo do aplikacije dostopala samo Synology (ne neposredno iz omrežja):

```bash
# Na NAS-u v mapi z docker-compose.yml:
docker compose down && docker compose up -d
```

#### Korak 5: Preizkus

```bash
# HTTP → HTTPS redirect (Synology to naredi samodejno)
curl -I http://clani.s59dgo.org
# Pričakovano: 301 Moved Permanently → https://clani.s59dgo.org

# HTTPS z veljavnim certifikatom
curl -I https://clani.s59dgo.org
# Pričakovano: 200 OK

# Preveri HSTS header
curl -I https://clani.s59dgo.org | grep -i strict
# Pričakovano: strict-transport-security: max-age=31536000; includeSubDomains
```

Ali v brskalniku: `https://clani.s59dgo.org` → zelena ključavnica.

#### Obnova certifikata

Synology DSM certifikat samodejno obnovi 30 dni pred iztekom. Port 80 mora ostati odprt (HTTP challenge). Ni potrebnih ročnih posegov.

---

### 5B. Linux strežnik – Nginx reverse proxy

#### Namestitev

```bash
sudo apt install -y nginx certbot python3-certbot-nginx
```

#### Nginx konfiguracija

Ustvarite `/etc/nginx/sites-available/clanstvo`:

```nginx
server {
    listen 80;
    server_name clanstvo.vasadomena.si;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name clanstvo.vasadomena.si;

    ssl_certificate     /etc/letsencrypt/live/clanstvo.vasadomena.si/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/clanstvo.vasadomena.si/privkey.pem;
    ssl_protocols       TLSv1.2 TLSv1.3;
    ssl_ciphers         HIGH:!aNULL:!MD5;

    # HSTS – brskalnik vedno uporablja HTTPS za to domeno
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;

    # Omejitev velikosti uploadov (skladno z MAX_UPLOAD_BYTES v aplikaciji)
    client_max_body_size 12M;

    location / {
        proxy_pass         http://127.0.0.1:8000;
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 60s;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/clanstvo /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

#### Let's Encrypt certifikat

```bash
sudo certbot --nginx -d clanstvo.vasadomena.si
```

Certbot samodejno nastavi certifikat in obnovo. Preverite timer:

```bash
sudo systemctl status certbot.timer
```

---

## 6. Vzdrževanje

Mapa `maintenance/` vsebuje Python skripte za rutinska vzdrževalna opravila. Skripte so samostojne – ne zahtevajo zagona aplikacije in berejo pot do baze iz okoljske spremenljivke `DATABASE_URL` (ali privzeto `data/clanstvo.db`).

```
maintenance/
├── backup_baze.py       – live/hot backup z timestampom v imenu
└── cisti_audit_log.py   – čiščenje starih vnosov iz audit_log
```

---

### Backup baze podatkov

Skripta `backup_baze.py` ustvari konsistenten snapshot delujočo baze brez zaklepanja ali zaustavitve aplikacije (SQLite Online Backup API).

**Ime datoteke** vsebuje lokalni timestamp: `clanstvo_YYYYMMDD_HHMMSS.db`

#### Osnovna uporaba

```bash
# Backup v privzeto mapo data/backups/
python3 maintenance/backup_baze.py

# Backup v poljubno mapo
python3 maintenance/backup_baze.py --mapa /backup/radioklub

# Backup in ohrani samo zadnjih 30 datotek (starejše se samodejno izbrišejo)
python3 maintenance/backup_baze.py --mapa /backup/radioklub --ohrani 30
```

#### Argumenti

| Argument | Privzeto | Opis |
|---|---|---|
| `--db POT` | `data/clanstvo.db` | Pot do izvorne baze |
| `--mapa MAPA` | `data/backups/` | Ciljna mapa (ustvari, če ne obstaja) |
| `--ohrani N` | 0 (vse) | Ohrani zadnjih N backupov, starejše izbriši |

#### Samodejni dnevni backup (cron)

```bash
# crontab -e  (na Linux strežniku ali Raspberry Pi)

# Dnevni backup ob 2:00, ohrani zadnjih 30
0 2 * * *  cd /opt/radioklub-clanstvo && python3 maintenance/backup_baze.py --mapa /backup/radioklub --ohrani 30
```

#### Backup v Docker vsebniku

```bash
# Enkraten backup iz tekočega vsebnika
docker compose exec clanstvo python3 maintenance/backup_baze.py --ohrani 30

# Cron na gostitelju, ki kliče docker exec
0 2 * * *  docker compose -f /opt/radioklub-clanstvo/docker-compose.yml exec -T clanstvo \
             python3 maintenance/backup_baze.py --ohrani 30
```

> Backup datoteke se shranijo v Docker volume (`./data/backups/`). Za hranjenje izven volumna navedite absolutno pot na gostitelju z `--mapa`.

#### Backup na oddaljeni strežnik (rsync)

```bash
# Po lokalnem backupu sinhroniziraj na NAS ali oddaljeni strežnik
python3 maintenance/backup_baze.py --mapa /tmp/radioklub-backup --ohrani 7
rsync -az /tmp/radioklub-backup/ user@backup-server:/backup/radioklub/
```

---

### Čiščenje audit loga

Skripta `cisti_audit_log.py` briše vnose iz tabele `audit_log` ki so starejši od nastavljenega števila dni. Minimalna dovoljena vrednost je **30 dni**.

#### Osnovna uporaba

```bash
# Interaktivno (prikaže statistiko, vpraša za potrditev)
python3 maintenance/cisti_audit_log.py --dni 365

# Predogled brez brisanja
python3 maintenance/cisti_audit_log.py --dni 365 --dry-run

# Brez potrditve (za cron)
python3 maintenance/cisti_audit_log.py --dni 365 -y
```

#### Argumenti

| Argument | Privzeto | Opis |
|---|---|---|
| `--dni N` | 90 | Starost za brisanje v dneh (minimum: 30) |
| `--db POT` | `data/clanstvo.db` | Pot do baze |
| `--dry-run` | – | Pokaži statistiko, ne briši |
| `-y` / `--yes` | – | Brez interaktivne potrditve |

Skripta vrne izhodni kodi `0` (uspeh) ali `1` (napaka ali neveljavni argumenti).

#### Mesečno čiščenje (cron)

```bash
# crontab -e

# Prvega v mesecu ob 3:00, ohrani zadnje leto
0 3 1 * *  cd /opt/radioklub-clanstvo && python3 maintenance/cisti_audit_log.py --dni 365 -y
```

#### Čiščenje v Docker vsebniku

```bash
# Enkratno čiščenje
docker compose exec clanstvo python3 maintenance/cisti_audit_log.py --dni 365 -y

# Cron na gostitelju
0 3 1 * *  docker compose -f /opt/radioklub-clanstvo/docker-compose.yml exec -T clanstvo \
             python3 maintenance/cisti_audit_log.py --dni 365 -y
```

---

### Pregled dnevnika aplikacije

Aplikacija piše dnevnik v `data/app.log` z avtomatsko rotacijo (5 MB × 5 datotek).

```bash
# Zadnjih 50 vrstic dnevnika
tail -50 data/app.log

# Sledenje v živo
tail -f data/app.log

# Samo napake
grep -i "error\|napaka\|warning" data/app.log | tail -30

# V Docker vsebniku (stdout + datoteka)
docker compose logs --tail=50
docker compose logs -f
```

---

### Pregled zdravja vsebnika

```bash
docker compose ps       # STATUS: running
docker compose logs -f  # sledenje logom v živo
```

### Pregled audit loga direktno v SQLite

```bash
# Zadnjih 20 akcij
sqlite3 data/clanstvo.db \
  "SELECT datetime(cas,'localtime'), uporabnik, akcija, opis \
   FROM audit_log ORDER BY cas DESC LIMIT 20;"

# Neuspešne prijave
sqlite3 data/clanstvo.db \
  "SELECT datetime(cas,'localtime'), uporabnik, ip \
   FROM audit_log WHERE akcija='login_fail' ORDER BY cas DESC LIMIT 20;"
```

### Čiščenje Docker virov

```bash
# Odstranite neuporabljene plasti in vsebniki
docker system prune -f

# Pregled prostora
docker system df
```

---

## 7. Posodobitev aplikacije

Pri lokalni gradnji po posodobitvi izvorne kode ali odvisnosti uporabite `docker compose up -d --build --wait`. Pred posodobitvijo zaključite odprte uvoze in pripravite varnostno kopijo baze.

Za namestitev z objavljeno sliko iz GHCR uporabite naslednje korake.

```bash
cd /opt/radioklub-clanstvo

# 1. Naredite backup baze pred posodobitvijo
cp data/clanstvo.db backups/clanstvo_pred_posod_$(date +%Y%m%d).db

# 2. Prenesite nov image in zaženite
docker compose pull
docker compose up -d

# 3. Preverite
docker compose ps
docker compose logs --tail=20
```

Migracije baze se izvedejo samodejno ob zagonu prek Alembic (`_run_migrations()` v `main.py`). **Podatki v `./data/` se ob posodobitvi ne izbrišejo.**

---

## 8. CI/CD – GitHub Actions in Container Registry

### Pregled

Vsak push na vejo `main` samodejno sproži GitHub Actions workflow (`.github/workflows/docker-publish.yml`), ki:

1. Požene vse teste in poskusno zažene Docker sliko (`.github/workflows/tests.yml`) – če kaj ne uspe, se slika **ne** zgradi in ne objavi
2. Zgradi Docker image za **linux/amd64** in **linux/arm64** (Raspberry Pi)
3. Potisne image v **GitHub Container Registry (GHCR)**: `ghcr.io/s56oa/radioklubupravljanjeclanstva`
4. Označi image z `main` (push na vejo `main`, za preizkušanje) oziroma z verzijsko oznako in `latest` (git tag izdaje `vX.Y.Z`)

Workflow za avtentikacijo v GHCR uporablja samodejni `secrets.GITHUB_TOKEN` – **ni potrebnih dodatnih skrivnosti ali konfiguracije**.

Isti testi se poženejo tudi ob vsakem pull requestu; ta slike ne objavi.

### Verzioniranje

Git tagi morajo biti v formatu **semver** (`vMAJOR.MINOR.PATCH`), npr. `v1.12.0`.

| Trigger | Docker tagi |
|---------|------------|
| Push na `main` | `main` (samo za preizkušanje) |
| Git tag `v1.19.0` | `1.19.0`, `1.19`, `latest` |
| Git tag predizdaje `v1.19.0-rc1` | `1.19.0-rc1` |

> **Opomba:** `v1.19` (brez patch) ni veljaven semver in workflow bo zatajil.
> Vedno uporabite obliko `v1.19.0`.

Za izdajo nove verzije:
```bash
git tag v1.19.0
git push origin v1.19.0
```

### Docker tag v `docker-compose.yml`

Pri namestitvi iz registra GHCR uporabite oznako **`:latest`**.

- **Synology Container Manager** zazna posodobitve samo za isti tag (primerja SHA digest, ne ime taga). Z versioned tagi (`1.12` → `1.13`) se "Update available" ne prikaže.
- **Git tagi** (`v1.12.0`) služijo za sledenje verzij v repozitoriju in sproži build v CI/CD – CI/CD ob vsakem tagu posodobi digest za `latest`.
- **SSH posodobitev** (`docker compose pull && docker compose up -d`) deluje za oba pristopa.

### Prednosti za končne uporabnike

Ker je image vnaprej zgrajen, **kloniranje repozitorija in lokalni build nista potrebna**. Uporabnik potrebuje samo:

```bash
# 1. Prenesite docker-compose.yml in .env.example
curl -fsSL https://raw.githubusercontent.com/s56oa/RadioklubUpravljanjeClanstva/main/docker-compose.yml -o docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/s56oa/RadioklubUpravljanjeClanstva/main/.env.example -o .env

# 2. Uredite .env (SECRET_KEY in ADMIN_GESLO)

# 3. V docker-compose.yml vključite image: in zakomentirajte build: .
mkdir -p data
docker compose up -d
```

### Posodobitev na novo verzijo

```bash
docker compose pull   # prenese novo verzijo image-a
docker compose up -d  # zažene nov vsebnik
```

### Pregled zgrajenih image-ov

Dostopno na: `https://github.com/s56oa/RadioklubUpravljanjeClanstva/pkgs/container/radioklubupravljanjeclanstva`

### Workflow datoteka

```
.github/
└── workflows/
    ├── docker-publish.yml    ← testi + gradnja in objava slike
    └── tests.yml             ← testi (pull requesti in pred objavo)
```

Ključne nastavitve workflowa:

| Nastavitev | Vrednost |
|-----------|---------|
| Platforme | `linux/amd64`, `linux/arm64` |
| Registry | `ghcr.io` |
| Cache | GitHub Actions cache (`type=gha`) |
| Avtentikacija | `secrets.GITHUB_TOKEN` (samodejno) |

---

## 9. Lokalni razvoj brez Dockerja (za razvijalce)

Za razvoj in testiranje:

**Linux / macOS:**

```bash
# Ustvari virtualno okolje
python3 -m venv venv
source venv/bin/activate

# Namesti odvisnosti
python -m pip install -r requirements-dev.txt

# Nastavi spremenljivki okolja
export SECRET_KEY="dev-kljuc-samo-za-razvoj"
export ADMIN_GESLO="DevGeslo123!"

# Zaženi razvojni strežnik
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

**Windows (PowerShell):**

```powershell
# Ustvari virtualno okolje
python -m venv venv
.\venv\Scripts\Activate.ps1

# Namesti odvisnosti
python -m pip install -r requirements-dev.txt

# Nastavi spremenljivki okolja
$env:SECRET_KEY = "dev-kljuc-samo-za-razvoj"
$env:ADMIN_GESLO = "DevGeslo123!"

# Zaženi razvojni strežnik
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

> **Windows opomba:** Če PowerShell zavrne `Activate.ps1` zaradi execution policy, zaženite najprej: `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser`.

Aplikacija je dostopna na `http://localhost:8000`. Zastavica `--reload` samodejno znova naloži kodo ob vsaki spremembi datoteke.

### Zagon testov

```bash
python -m pytest tests/ -q -W error::DeprecationWarning
```

Podrobnosti o začasni bazi in pokritosti so v [poglavju o testih](#12-testi).

---

## 10. Arhitektura podatkovnega modela

### Tabele

```
clani
├── id (PK)
├── priimek, ime
├── klicni_znak (indexed)
├── naslov_ulica, naslov_posta
├── tip_clanstva, operaterski_razred
├── mobilni_telefon, telefon_doma, elektronska_posta
├── soglasje_op, izjava
├── veljavnost_rd (Date)
├── es_stevilka
├── aktiven (Bool)
├── opombe
├── created_at, updated_at
│
├── clanarine (1:N)
│   ├── clan_id (FK)
│   ├── leto (Int)
│   ├── datum_placila (Date, nullable)
│   ├── znesek (Text, nullable)
│   └── opombe
│
├── aktivnosti (1:N)
│   ├── clan_id (FK)
│   ├── leto (Int)
│   ├── datum (Date, nullable)
│   ├── opis (String 1000)
│   └── delovne_ure (Float, nullable)
│
├── clan_vloge (1:N)               ← v1.15 (evidenca vlog z zgodovino)
│   ├── clan_id (FK, CASCADE)
│   ├── naziv (String)             ← npr. "Predsednik", "Tajnik"
│   ├── datum_od (Date, NOT NULL)
│   ├── datum_do (Date, nullable)  ← NULL = "brez poteka" (aktivna vloga)
│   └── opombe (String, nullable)
│
└── skupine (M:N prek clan_skupina)

email_predloge                      ← v1.17 (predloge za e-poštna obvestila)
├── id (PK, indexed)
├── naziv (String)                  ← ime predloge
├── zadeva (String)                 ← zadeva e-pošte (Jinja2 spremenljivke)
├── telo_html (Text)                ← HTML telo (Jinja2: ime, priimek, leto, qr_koda)
├── je_privzeta (Bool)              ← privzete predloge ni mogoče izbrisati
└── created_at (DateTime)
    ├── clan_id (FK)
    └── skupina_id (FK)

skupine
├── id (PK)
├── ime
└── opis

uporabniki
├── id (PK)
├── uporabnisko_ime (unique, indexed)
├── geslo_hash (bcrypt)
├── vloga (admin/urednik/bralec)
├── ime_priimek
├── aktiven
├── totp_skrivnost (Text, nullable)   ← base32 TOTP secret (v1.12)
├── totp_aktiven (Bool, default False) ← ali je 2FA aktivirana (v1.12)
└── created_at

nastavitve
├── kljuc (PK)
├── vrednost
└── opis

audit_log
├── id (PK)
├── cas (DateTime, indexed)
├── uporabnik
├── ip
├── akcija (String, indexed)
└── opis

zaupljive_naprave                   ← v1.12 (2FA "zapomni napravo")
├── id (PK)
├── uporabnik_id (FK → uporabniki.id, indexed)
├── token_hash (String)             ← SHA-256 hash piškotka
├── created_at (DateTime)
├── expires_at (DateTime)           ← ustvari + 30 dni
└── user_agent (String, nullable)

login_poskusi                       ← v1.13 (persistentni rate limiting)
├── id (PK)
├── ip (String, indexed)
└── cas (DateTime, timezone=True, indexed)
```

### Migracije (Alembic)

Od v1.12 aplikacija za migracije sheme uporablja **Alembic** (zamenjal ročni `_migriraj_bazo()`).

Funkcija `_run_migrations()` v `main.py` se pokliče ob vsakem zagonu:

```python
# Obstoječe baze brez Alembic zgodovine se avtomatsko označijo kot 001
if "alembic_version" not in tables and "clani" in tables:
    alembic_command.stamp(cfg, "001")
alembic_command.upgrade(cfg, "head")
```

| Revizija | Vsebina |
|----------|---------|
| `001` | Vse tabele do v1.11 (clani, clanarine, aktivnosti, skupine, clan_skupina, uporabniki, nastavitve, audit_log) |
| `002` | Nova tabela `zaupljive_naprave` (2FA "zapomni napravo") |
| `003` | Nova tabela `login_poskusi` (persistentni rate limiting prijave) |
| `004` | Nova tabela `clan_vloge` (evidenca vlog in funkcij člana z zgodovino) |
| `005` | Nova tabela `email_predloge` (predloge za e-poštna obvestila) |
| `006` | DB indeksi: `ix_clani_aktiven`, `ix_clanarine_leto`, `ix_aktivnosti_leto` |
| `007` | Novo polje `email_predloge.vkljuci_qr` (Boolean, server_default=0) – per-template konfiguracija QR kode |
| `008` | Novo polje `email_predloge.prilozi_kartico` (Boolean, server_default=0) – priložitev članske kartice PDF |
| `009` | Novo polje `login_poskusi.uporabnisko_ime` + indeks `ix_login_poskusi_user_cas` (per-username rate limiting) |
| `010` | Čiščenje osirotelih vrstic (clanarine, aktivnosti, clan_vloge, clan_skupina, zaupljive_naprave brez starša) pred vklopom `PRAGMA foreign_keys=ON`; novo polje `uporabniki.totp_zadnji_korak` (TOTP replay zaščita) |

**Obstoječe namestitve** (brez Alembic zgodovine) se ob zagonu samodejno označijo kot `001`, nato se aplicirajo `002`–`010`. **Podatki se ohranijo.**

**Tuji ključi (od v1.29):** `app/database.py` ob vsaki povezavi izvede `PRAGMA foreign_keys=ON`. Med migracijami `alembic/env.py` uveljavljanje izklopi (batch operacije kopirajo tabele) in ga po koncu povrne. Test `test_migracije_skladne_z_modeli` zagotavlja, da shema po `alembic upgrade head` ustreza `models.py`.

### Middleware sklad (vrstni red izvajanja zahteve)

`ProxyHeadersMiddleware` → `KlubContextMiddleware` → `ContentSizeLimitMiddleware` → `SessionMiddleware` → `InactivityTimeoutMiddleware` → `UserValidationMiddleware` → `SecurityHeadersMiddleware` → router.

- **`UserValidationMiddleware`** (v1.29): za vsako zahtevo prijavljenega uporabnika prebere `uporabniki` po primarnem ključu; deaktiviran ali izbrisan uporabnik je takoj odjavljen (302 `/login`), spremenjena vloga se takoj zapiše v sejo. Uporablja `get_db` z upoštevanjem `dependency_overrides` (testi).
- **`SecurityHeadersMiddleware`** (v1.29 razširjen): generira enkratni nonce (`request.state.csp_nonce`) in doda `Content-Security-Policy`: `default-src 'self'; script-src 'self' 'nonce-…' + CDN; style-src 'self' 'unsafe-inline' + CDN; img-src 'self' data:; connect-src 'self' https://cdn.datatables.net; object-src 'none'; frame-ancestors 'none'; form-action 'self'`. Vsak inline `<script>` v predlogah mora imeti `nonce="{{ request.state.csp_nonce }}"`; inline `on*=""` atributi niso dovoljeni – uporabljajo se `data-confirm`, `data-autosubmit` in `data-print` z globalnimi handlerji v `base.html`. Vsi CDN viri imajo SRI (`integrity="sha384-…"`).

### KlubContextMiddleware

`KlubContextMiddleware` (v `main.py`) se izvede pri vsaki zahtevi in prebere `klub_oznaka` ter `klub_ime` iz tabele `nastavitve`. Od v1.25 middleware predpomni vrednosti za 60 sekund in preskoči DB poizvedbe za `/static/` poti, kar zmanjša število nepotrebnih poizvedb. Poleg tega middleware nastavi statične podatke aplikacije: `request.state.app_version`, `request.state.app_release_date` in `request.state.app_license` (vsebina datoteke `LICENSE`, prebrana ob zagonu). Vse vrednosti so dostopne v vseh Jinja2 predlogah. Navigacijska vrstica in naslov strani (`<title>`) sta dinamična; verzijska značka v nogi prikazuje številko različice in odpre Bootstrap modal z datumom in licenco.

### Login tok z 2FA

Ko ima uporabnik aktivirano dvostopenjsko avtentikacijo, je potek prijave:

```
POST /login (geslo OK, totp_aktiven=True)
   ├── Preveri _2fa_device cookie → ZaupljivaNaprava (token_hash, expires_at > zdaj)?
   │   └── DA: preskoči 2FA, nastavi session["uporabnik"] → redirect /clani
   │       (log: login_2fa_zaupljiva)
   └── NE: session["_2fa_cakanje"] = uporabnisko_ime → redirect GET /login/2fa
           (log: login_2fa_caka)

POST /login/2fa (koda, zapomni_naprava)
   → pyotp.TOTP(skrivnost).verify(koda, valid_window=1)
   → OK: session["uporabnik"] = {...}  → redirect /clani
   │   + če zapomni_naprava="1": ustvari ZaupljivaNaprava + nastavi _2fa_device cookie (30 dni)
   │     (log: login_2fa_zaupljiva_nova)
   → FAIL: rate limit incr, log login_2fa_napaka, vrni stran z napako
```

Aktivacija: `/profil/2fa-nastavi` (QR SVG) → `/profil/2fa-potrdi` (shrani skrivnost šele po verifikaciji).
Onemogočanje: `POST /profil/2fa-onemogoči` zahteva veljavno OTP kodo; samodejno izbriše vse zaupljive naprave.
Upravljanje naprav: `POST /profil/odjavi-naprave` izbriše vse zaupljive naprave za tekočega uporabnika.

Audit log akcije v zvezi z 2FA:

| Akcija | Opis |
|--------|------|
| `login_2fa_caka` | Geslo pravilno, čakanje na OTP kodo |
| `login_2fa_napaka` | Napačna OTP koda pri prijavi |
| `login_2fa_zaupljiva` | Prijava preskočila 2FA prek zaupljive naprave |
| `login_2fa_zaupljiva_nova` | Nova zaupljiva naprava shranjena po uspešni 2FA |
| `2fa_aktivirana` | Uporabnik je aktiviral 2FA |
| `2fa_onemogocena` | Uporabnik je onemogočil 2FA |
| `geslo_spremenjeno` | Uporabnik je spremenil geslo prek profila |
| `2fa_vklop` | Uporabnik je vklopil 2FA prek profila |
| `2fa_izklop` | Uporabnik je izklopil 2FA prek profila |
| `naprave_odjava` | Uporabnik je odjavil vse zaupljive naprave |
| `nastavitve_urejene` | Administrator je posodobil nastavitve kluba |

---

## 11. Varnostne opombe

Podroben varnostni pregled je v datoteki `Varnost.md`.

### Kritično pred prvim zagonom

1. **Nastaviti `SECRET_KEY`** v `.env` – brez tega so session piškotki podpisani s predvidljivim nizom. V produkciji se aplikacija brez njega ne zažene (v1.29).
2. **Nastaviti `ADMIN_GESLO`** v `.env` – privzeto geslo `admin123` je splošno znano. V produkciji se aplikacija ob prvem zagonu brez njega ne zažene (v1.29).
3. **Po prijavi takoj zamenjati geslo** prek Admin → Moj profil.

### Implementirani ukrepi

| Ukrep | Različica |
|-------|-----------|
| bcrypt hashiranje gesel | v1.0 |
| Vloge in avtorizacija | v1.0 |
| XSS zaščita (Jinja2 auto-escape) | v1.0 |
| SQL injection zaščita (SQLAlchemy ORM) | v1.0 |
| Security headers (X-Frame, X-Content-Type, itd.) | v1.2 |
| Session hardening (SameSite=Strict, 1h timeout) | v1.2 |
| Rate limiting prijave (10 / 15 min per IP) | v1.2 |
| Omejitev nalaganja datotek (10 MB, samo .xlsx) | v1.2 |
| CSRF token zaščita na vseh POST endpointih | v1.3 |
| Politika gesel (14+ znakov, mixed case + digit + special) | v1.3 |
| Normalizacija vhodnih podatkov | v1.7 |
| Allowlist za tip članstva | v1.7 |
| Audit log | v1.7 |
| Predogled uvoza (2-koračni tok) | v1.8 |
| CSRF + Session temp datoteke za uvoz | v1.8 |
| TOTP dvostopenjska avtentikacija (opcijska) | v1.12 |
| Persistentni rate limiting (SQLite `login_poskusi`) | v1.13 |
| Omejitev velikosti POST zahtevkov (1 MB, `ContentSizeLimitMiddleware`) | v1.13 |
| Iztok seje ob neaktivnosti (30 min, `InactivityTimeoutMiddleware`) | v1.13 |
| Validacija vloge na dovoljene vrednosti pri urejanju uporabnikov | v1.13 |
| Začasno geslo ustreza politiki (16 znakov + posebni znaki) | v1.13 |
| SMTP geslo shranjeno v bazi (nastavitve); priporočamo geslo za aplikacijo | v1.17 |
| Email header injection zaščita (strip `\r\n` iz zadeve in naslovov) | v1.18 |
| Jinja2 SandboxedEnvironment za renderiranje email predlog | v1.18 |
| `/backup-excel` omejen samo na admin | v1.19 |
| IDOR zaščita pri brisanju članarine (`clan_id` validacija) | v1.19 |
| Validacija formata datuma veljavnosti RD in ES-številke (400 namesto 500) | v1.19 |
| IDOR zaščita vloge (uredi + izbrisi) in aktivnosti (izbrisi) – `clan_id` v DB poizvedbi | v1.21 |
| Popravek filtra neplačnikov – dodan `datum_placila != None` | v1.21 |
| `try/except ValueError` pri dodajanju plačil in aktivnosti (400 namesto 500) | v1.21 |
| Audit log pokritost za vse CRUD endpointe (vloge, aktivnosti, clanarine, uporabniki) | v1.21 |
| `ContentSizeLimitMiddleware` utrjen: specifične upload poti + HTTP 411 za manjkajoč header | v1.21 |
| `Content-Disposition` filename sanitizacija za PDF kartice (`re.sub` alfanumeričen filter) | v1.23 |
| Validacija leta (2000–2100) pri pošiljanju kartice; SMTP pre-check pred generacijo PDF | v1.23 |
| DOM XSS popravek v AJAX autocomplete (`innerHTML` → DOM API za user data) | v1.24 |
| Server-side `nacin` validacija v `POST /obvestila/posli`; H5 predloga `None` check | v1.24 |
| `/clani/iskanje` JSON endpoint zahteva editor+ vlogo (JSONResponse 401/403) | v1.24 |
| LIKE wildcard escape v iskanju članov (`%`, `_` ne delujeta kot wildcardi) | v1.25 |
| Audit log za profil operacije (geslo, 2FA vklop/izklop, odjava naprav) | v1.25 |
| Audit log za spremembe nastavitev kluba | v1.25 |
| Nadgradnja varnostnih odvisnosti: jinja2 3.1.6 (sandbox bypass), starlette 0.52.1 (Range DoS + multipart DoS), python-multipart 0.0.22 (path traversal), FastAPI 0.135.1 | v1.26 |
| Odjava POST + CSRF; rate limiting na profil operacijah; per-username lockout (`login_poskusi.uporabnisko_ime`) | v1.27 |
| Shranjeni XSS v JS atributih odpravljen (`data-confirm` + globalni handler namesto `onsubmit="confirm('…{{ x }}')"`) | v1.29 |
| Content-Security-Policy z nonce-om + SRI za CDN vire | v1.29 |
| `UserValidationMiddleware` – deaktiviran/izbrisan uporabnik takoj odjavljen, sprememba vloge takoj velja | v1.29 |
| Produkcija zavrne privzeti `SECRET_KEY` / `ADMIN_GESLO` ob zagonu | v1.29 |
| TOTP replay zaščita (`totp_zadnji_korak`); bcrypt tudi za neobstoječega uporabnika | v1.29 |
| SMTP `timeout=30` + `run_in_threadpool`; admin ne more spremeniti lastne vloge/statusa | v1.29 |
| `PRAGMA foreign_keys=ON` + Alembic 010; brisanje skupin samo admin; razširjen audit log | v1.29 |
| Nadgradnja odvisnosti: fastapi 0.141.1, starlette 1.6.0, python-multipart 0.0.32, uvicorn 0.53.0 | v1.29 |
| Menjava gesla odjavi ostale seje; nalaganje brez prijave ali nad 11 MB zavrnjeno pred branjem; preverjanje potrdila SMTP | v1.30 |
| Pripete odvisnosti s kontrolnimi vsotami; Python 3.14 | v1.30 |

### Varnostno vzdrževanje

```bash
# Preverjanje ranljivosti v odvisnostih
pip install pip-audit
pip-audit -r requirements.txt
```

### Posodabljanje odvisnosti

Neposredne odvisnosti so v `requirements.in` in `requirements-dev.in`. Datoteki `requirements.txt` in `requirements-dev.txt` ustvari [uv](https://docs.astral.sh/uv/); vsebujeta točne različice vseh paketov in kontrolne vsote SHA-256, zato ju ne urejajte ročno. `pip` ob namestitvi zavrne paket, katerega vsebina se ne ujema.

```bash
uv pip compile --upgrade --universal --python-version 3.14 --generate-hashes requirements.in -o requirements.txt
uv pip compile --upgrade --universal --python-version 3.14 --generate-hashes -c requirements.txt requirements-dev.in -o requirements-dev.txt
```

Dependabot (`.github/dependabot.yml`) mesečno predlaga posodobitve za Python pakete, GitHub Actions in Docker sliko. Knjižnic s CDN ne spremlja: ob ročni nadgradnji je treba preračunati tudi SRI (glej `Varnost.md`, N7).

---

## 12. Testi

Odvisnosti za razvoj v `requirements-dev.txt` vključujejo vse odvisnosti aplikacije, pytest 9.2.0 in httpx2 2.18.2. Starlette 1.11.2 je odpravil opozorilo o zastarelem imenu `anyio.abc.BlockingPortal` v testnem odjemalcu. Dne 25. 12. 2026 je vseh 257 testov na Pythonu 3.14 uspelo brez opozoril.

Teste zaženite v ločeni razvojni kopiji ali začasnem vsebniku. Zagon aplikacije med testi počisti začasne datoteke v `data/tmp/`.

```bash
python -m pip install -r requirements-dev.txt
python -m pip check
python -m pytest tests/ -q -W error::DeprecationWarning
```

### Testne datoteke

| Datoteka | Področje | Testov |
|----------|----------|--------|
| `test_auth.py` | Preverjanje gesel, meja 72 bajtov UTF-8, združljivost s starejšimi gesli in vloge | 12 |
| `test_csrf.py` | CSRF token, csrf_protect dependency | 5 |
| `test_normalizacija.py` | _normaliziraj_clan (title case, KZ, email) | 6 |
| `test_config.py` | get_nastavitev, get_seznam, get_tipi_clanstva | 4 |
| `test_audit.py` | log_akcija, napaka ne propagira | 3 |
| `test_routes.py` | login, /health, /clani (multi-select filtri, operaterski razred, LIKE escape), /aktivnosti, /clanarine, /dashboard (agregatne poizvedbe), neplačniki filter, verzijska značka, backup-excel dostop, IDOR clanarina+aktivnosti, validacija vnosa, filtrirani Excel izvoz, neplacniki logika, audit log (geslo, naprave, nastavitve), predogledi v več zavihkih, dvojniki, neveljaven XLSX, nastavitve stolpcev in geslo SMTP | 51 |
| `test_vloge.py` | prikaz vlog, dodaj (editor/bralec/brez seje), uredi (editor, brez pravic, IDOR, neveljavni datum), izbriši (admin/urednik/brez seje, IDOR), kaskadno brisanje, dropdown, validacija datumov | 22 |
| `test_upn.py` | UPN format (19 polj, kontrolna vsota, obreži), SVG/PNG generiranje, HTTP endpointi | 15 |
| `test_clani.py` | iskanje po imenu, iskanje po klicnem znaku, brez seje (401/302) | 3 |
| `test_obvestila.py` | seznam predlog, nova/uredi/izbrisi predloga, pošlji posamezniku, bulk (neplačniki/placniki/rd_potekla/vsi_aktivni/vsi), brez SMTP (mock smtplib), posameznik brez clan_id, neobstoječa predloga | 18 |
| `test_uvoz_akos.py` | brez seje, predogled z ujemanjem, brez ujemanja, napačna datoteka, potrditev posodobi datum, brez KZ, star datum (>10 let), zaščita pred znižanjem | 12 |
| `test_uvoz_placila.py` | _parse_referenca (veljaven/vodilne ničle/lowercase/brez vrednosti/napačen format/brez presledka), predogled po referenci/imenu/prioriteta/ES-številka/neobstoječ član/brez datuma, uvoz workbook (referenca, backward compat) | 14 |
| `test_kartica.py` | PDF download (application/pdf, %PDF header), HTML prikaz (ime člana), brez pravic (bralec → redirect), pošlji brez emaila (flash opozorilo), pošlji mock SMTP (audit log kartica_poslana) | 5 |
| `test_v129.py` | XSS v JS atributih (vloge, skupine, predloge, uporabniki), brez inline handlerjev v predlogah, CSP nonce + SRI, validacija sej (deaktiviran/izbrisan/sprememba vloge), admin lastna vloga, audit log (reset gesla, skupine, ZRS/uvoz nastavitve), brisanje skupin samo admin, PRAGMA foreign_keys + neobstoječ clan_id, izbris uporabnika z napravo, kaskadni izbris člana, migracije skladne z modeli, migracija 010 čisti sirote, ZRS ne-ASCII oznaka + privzeto leto, AKOS URL-kodiranje, LIKE escape, backup DB, značke tipov, bcrypt za neobstoječega, omejitev dolžine imena, TOTP replay, produkcijske zahteve, SMTP timeout, FK po migracijah | 39 |
| `test_v130.py` | Uvoz plačil (referenca po predlogi, soimenjaki, ponovljene vrstice, izbira stolpca, prazen znesek), datoteke .xlsx drugih programov, datumi RD, ponovni uvoz lastnega izvoza, posebni znaki in formule v izvozih, novi tipi v ZRS izvozu, seštevki, dnevnik po migracijah, iskanje s šumniki, dashboard, UPN QR, predloge e-pošte, audit log, odjava sej ob menjavi gesla, omejitve nalaganja, potrdilo SMTP, administratorski meni | 48 |
| **Skupaj** | | **257** |

### Testna infrastruktura

`tests/conftest.py` pred uvozom aplikacije nastavi `DATABASE_URL` na začasno datoteko (lifespan – migracije, seed – zato nikoli ne teče nad `data/clanstvo.db`) in ustvari:
- `engine` fixture – SQLite `/:memory:` z `StaticPool` (deljeno med sesjami)
- `db` fixture – SQLAlchemy seja na testnem engine
- `client` fixture – FastAPI `TestClient` z dependency override za `get_db`

Testi ne pišejo v `data/clanstvo.db`. Vsak test dobi svežo bazo.

---

*Radio klub Člani – tehnična dokumentacija, različica 1.30*
