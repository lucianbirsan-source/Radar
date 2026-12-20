# Radar — semnale pentru BVB, SUA și cripto

O aplicație care funcționează singură, fără Claude și fără server plătit:

- **Robotul** (`radar/scan.py`) rulează gratuit pe GitHub Actions, în fiecare oră. Descarcă lumânări reale de la Yahoo Finance și calculează EMA 50/100/200, RSI 14 și divergențele RSI pe 1H, 4H, zi și lună, plus un scor fundamental pentru acțiuni.
- **Emailurile** pleacă direct din Gmail-ul tău, doar când apare un semnal nou.
- **Aplicația de telefon** (folderul `docs`) e găzduită gratuit pe GitHub Pages și se instalează pe Android ca o aplicație obișnuită. Merge și offline, cu ultimele date.

Instalarea durează cam 20 de minute și se face o singură dată. E mai comod de pe calculator.

---

## 1. Creează depozitul pe GitHub

1. Fă-ți cont gratuit pe [github.com](https://github.com), dacă nu ai.
2. Apasă **New repository**. Nume: `radar`. Alege **Public**: GitHub Pages e gratuit doar pentru depozitele publice. Lista de simboluri va fi vizibilă, dar emailul și parola rămân secrete.
3. În depozitul gol, apasă **uploading an existing file** și trage în fereastră **tot conținutul** acestei arhive: `config.json`, `README.md` și folderele `docs`, `radar`, `tradingview`. Apoi **Commit changes**.
4. Folderul `.github` e ascuns pe unele calculatoare și se poate să nu se încarce. Verifică dacă apare în depozit. Dacă nu apare:
   - apasă **Add file → Create new file**;
   - la nume scrie exact `.github/workflows/scan.yml`;
   - lipește conținutul fișierului `scan.yml` din arhivă;
   - apasă **Commit**.

## 2. Parola de aplicație Gmail

Gmail nu acceptă parola ta obișnuită de la programe, ci o parolă specială de aplicație.

1. Activează verificarea în doi pași pe contul Google, dacă nu e deja activă.
2. Deschide [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords), scrie numele `Radar` și apasă **Creează**.
3. Copiază cele 16 caractere afișate. Nu le pune în niciun fișier.

## 3. Secretele din GitHub

În depozit: **Settings → Secrets and variables → Actions → New repository secret**. Adaugă:

| Nume | Valoare |
|---|---|
| `GMAIL_USER` | `lucian.birsan@gmail.com` |
| `GMAIL_APP_PASSWORD` | cele 16 caractere de la pasul 2 |
| `ALERT_TO` | adresa unde vrei alertele (opțional; implicit e `GMAIL_USER`) |

## 4. Pornește aplicația web

**Settings → Pages → Build and deployment**: la Source alege **Deploy from a branch**, branch **main**, folder **/docs**, apoi **Save**.

După un minut, aplicația e la `https://NUMELE-TAU.github.io/radar/`.

## 5. Prima rulare

1. Deschide **Actions**. Dacă GitHub cere, apasă **I understand… enable workflows**.
2. Alege **Radar**, apoi **Run workflow**.
3. În 3–5 minute primești emailul **„Radar a pornit”**, cu starea tuturor simbolurilor.

De aici încolo robotul rulează singur în fiecare oră.

## 6. Instalează pe telefon (Android)

1. Deschide în **Chrome** adresa de la pasul 4.
2. Apasă butonul **Instalează** din aplicație sau meniul **⋮ → Instalează aplicația**.
3. Radar apare pe ecran cu iconița lui și se deschide pe tot ecranul, fără bara browserului.

Dacă vrei un fișier APK propriu-zis, intră pe [pwabuilder.com](https://www.pwabuilder.com), pune adresa aplicației și alege **Android**. Primești un pachet pe care îl poți instala direct.

---

## Cum modifici lista

Editează `config.json` direct pe GitHub, cu iconița de creion. Schimbarea se aplică la următoarea rulare.

```json
{
  "bvb": ["TLV", "SNP", {"tk": "BRD", "below": 17.5, "above": 22}],
  "sua": ["AAPL", "MSFT"],
  "crypto": ["ADA"],
  "crypto_top5": true,
  "timeframes": ["1H", "4H", "1D", "1M"],
  "email_on": ["buy", "sell"],
  "fundamentals": true
}
```

- `below` / `above`: alertă când prețul trece sub sau peste pragul tău.
- `crypto_top5`: adaugă automat primele 5 monede după capitalizare, fără stablecoin-uri.
- `email_on`: `["buy"]` dacă vrei emailuri doar la cumpărare.
- Simbolurile BVB sunt cele de pe bvb.ro. Robotul le caută în Yahoo ca `TLV.RO`. Dacă un simbol nu are date, apare în **Setări** din aplicație.

## Regulile semnalelor

Se aplică pe fiecare interval:

- **Trend:** +1 dacă prețul și EMA 50 sunt peste EMA 200; −1 dacă sunt sub.
- **RSI 14** (Wilder, ca în TradingView): +1 sub 30 sau sub 40 în trend ascendent; −1 peste 70 sau peste 60 în trend descendent.
- **Divergență RSI regulată**, confirmată de pivoți la 5 bare: +1 bullish, −1 bearish.
- **Rezultat:** suma ≥ 2 înseamnă cumpărare; ≤ −2 înseamnă vânzare.

Primești email doar când un interval trece în cumpărare sau vânzare, ori când se atinge un prag nou. Același semnal nu se repetă cât timp rămâne activ.

Același set de reguli există ca indicator TradingView, în `tradingview/radar.pine`, dacă vrei alerte instant pe grafic.

## Limite, spuse direct

- **Datele vin de la Yahoo Finance prin `yfinance`**, o bibliotecă neoficială, gratuită. Uneori Yahoo schimbă ceva și biblioteca se strică pentru câteva zile, până apare o versiune nouă. Robotul o instalează pe cea mai recentă la fiecare rulare.
- **Întârzieri:** cotațiile Yahoo pot întârzia 15–20 de minute. GitHub pornește rularea orară cu câteva minute întârziere, uneori mai mult când serverele lui sunt aglomerate. Pentru tranzacții intraday, folosește alertele TradingView.
- **BVB pe Yahoo** are lumânări orare pentru acțiunile lichide (TLV, SNP, H2O…), dar date fundamentale sărace. Scorul fundamental la BVB e orientativ.
- **Pe lunar**, EMA 200 cere peste 16 ani de istoric, deci acolo semnalul vine mai ales din RSI și divergențe.
- **GitHub oprește rularea automată** dacă depozitul nu are nicio activitate 60 de zile. Robotul face un commit la fiecare rulare, deci depozitul rămâne activ. Dacă totuși primești un email de la GitHub despre dezactivare, apasă link-ul de reactivare.
- **Regulile nu sunt testate pe istoric.** În TradingView poți transforma indicatorul în strategie și îl poți testa pe date istorice. Fă asta înainte să tranzacționezi pe baza lui.

Nu este recomandare de investiții.

## Rulare pe calculator (opțional)

```bash
pip install -r radar/requirements.txt
GMAIL_USER=... GMAIL_APP_PASSWORD=... python radar/scan.py
```
