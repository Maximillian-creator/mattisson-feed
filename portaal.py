"""
Mattisson UPDATE-feed via het dealerportaal (App4Sales)
=======================================================
Sinds 22-11-2026 zit mattisson.nl achter een botcheck (Anubis). Die omzeilen we
NIET. Deze feed haalt de beschikbaarheid uit het dealerportaal van Mattisson
(shop.app4sales.net/Mattisson), waar Good For You met een eigen dealeraccount
inlogt, precies zoals de portaal-app zelf doet: HTTP Basic op elke API-aanroep.
Geen captcha (reCAPTCHA zit alleen op het registratieformulier voor nieuwe dealers).

Wat het portaal levert, per artikel: artikelcode (MT1261), omschrijving,
voorraadkleur (green/orange/red) en de verwachte leverdatum bij "niet op voorraad".
EAN staat op de artikeldetails; die halen we alleen op voor codes die we nog
niet kennen.

Wat het portaal NIET levert: de adviesprijs. Die blijft staan zoals hij in de
vorige feed stond (stand 21-11-2026, laatste run van de mattisson.nl-scraper).
Inkoopprijzen vragen we niet eens op (ExcludeSalesPrices) en ze komen nergens in
de feed of de log: deze repo is publiek.

Uitvoer, zelfde opbouw als scraper.py (Stock Sync matcht op barcode):
  sku, barcode, title, vendor, price, actieprijs, quantity=0, available, handle, option1
  available = voorraadkleur green/orange -> true, red -> false,
              artikel niet (meer) in het portaal -> false.
Extra: mattisson_leverdata.json (code -> verwachte leverdatum), voor Sirius.

Remmen:
  - minder dan MIN_ARTIKELEN in het portaal -> STOP, niets weggeschreven
    (Stock Sync archiveert wat niet in de feed staat);
  - alleen regels uit de vorige feed komen erin (nieuwe artikelen = add-feed-werk).

Secrets (GitHub, door Max): MATTISSON_GEBRUIKER, MATTISSON_WACHTWOORD.
Lokaal: PORTAAL_OUTPUT=<bestand> om naar een ander bestand te schrijven.
"""

import base64
import json
import os
import sys
import time
import xml.etree.ElementTree as ET

import requests

PORTAAL = "https://shop.app4sales.net/Mattisson/"
LOOKUP = "https://lookup.app4sales.net/api/url/resolve"
VORIGE_FEED = "mattisson_feed.xml"
OUTPUT_FILE = os.environ.get("PORTAAL_OUTPUT", "mattisson_feed.xml")
LEVERDATA = "mattisson_leverdata.json"
VERKENNING = "portaal_verkenning.json"
MIN_ARTIKELEN = 400          # peiling 02-12-2026: 457 artikelen in het portaal
PAGINA = 100                 # zelfde paginagrootte als de portaal-app
PAUZE = 1.0                  # seconden tussen aanroepen; we zijn een gewone klant
BESCHIKBAAR = {"green", "orange"}
NIET_BESCHIKBAAR = {"red"}


# ---------------------------------------------------------------- portaal-API

class Portaal:
    def __init__(self, gebruiker, wachtwoord, sessie=None):
        # Alleen vormkenmerken voor de foutmelding, nooit de waarden zelf.
        self.diag = (f"gebruiker {len(gebruiker)} tekens{', e-mail' if '@' in gebruiker else ''}"
                     f"{', spatie/regeleinde aan de rand' if gebruiker != gebruiker.strip() else ''}; "
                     f"wachtwoord {len(wachtwoord)} tekens"
                     f"{', spatie/regeleinde aan de rand' if wachtwoord != wachtwoord.strip() else ''}"
                     f"{', bevat niet-ASCII-tekens' if not (gebruiker + wachtwoord).isascii() else ''}")
        gebruiker, wachtwoord = gebruiker.strip(), wachtwoord.strip("\r\n")
        self.s = sessie or requests.Session()
        paar = f"{gebruiker}:{wachtwoord}"
        try:  # zoals btoa() in de portaal-app: Latin-1, niet UTF-8 (verschilt bij é, ë, £, §)
            ruw = paar.encode("latin-1")
        except UnicodeEncodeError:
            ruw = paar.encode("utf-8")
        token = base64.b64encode(ruw).decode()
        self.s.headers.update({
            "Authorization": f"Basic {token}",
            "OptP4S": "V2",
            "OptCustomerCode": "",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "GoodForYou-voorraadfeed/1.0 (dealer Good For You Beverwijk)",
        })
        self.basis = None

    def _basis(self):
        if not self.basis:
            r = self.s.post(LOOKUP, data=json.dumps({"Url": PORTAAL}), timeout=30)
            r.raise_for_status()
            url = r.text.strip().strip('"')
            if not url.startswith("https://"):
                raise SystemExit(f"STOP: onverwacht antwoord van de portaal-lookup: {url[:80]!r}")
            self.basis = url if url.endswith("/") else url + "/"
        return self.basis

    def get(self, route, params=None):
        time.sleep(PAUZE)
        r = self.s.get(self._basis() + route, params=params, timeout=60)
        if r.status_code == 401:
            raise SystemExit("STOP: inloggen op het portaal mislukt (401). Kloppen de secrets "
                             "MATTISSON_GEBRUIKER / MATTISSON_WACHTWOORD nog? "
                             f"[api {self.basis}; {self.diag}; antwoord: {zonder_prijzen_tekst(r.text)[:200]}]")
        r.raise_for_status()
        return r.json() if r.content else None

    def post(self, route, body):
        time.sleep(PAUZE)
        r = self.s.post(self._basis() + route, data=json.dumps(body), timeout=120)
        if r.status_code == 401:
            raise SystemExit("STOP: inloggen op het portaal mislukt (401).")
        r.raise_for_status()
        return r.json()

    def inloggen(self):
        return self.get("api/portal4sales/authenticate")

    def catalogus(self):
        """Alle artikelen, pagina voor pagina (pagina 0 eerst, zoals de app)."""
        alles, pagina, totaal = [], 0, None
        while True:
            antw = self.post("api/portal4sales/v2/catalog", {
                "Edition": None, "IsMyItems": False, "IsFavorites": False, "Filters": [],
                "SearchText": "", "MinPrice": None, "MaxPrice": None, "Language": "nl",
                "HasNoFiltersOrLinkedProducts": True, "OnlyStockItems": False,
                "OrderTypeName": None, "ExcludeSalesPrices": True,
                "Page": pagina, "SortOn": None, "SortDescending": False, "PageSize": PAGINA,
            })
            items = antw.get("Items") or []
            totaal = antw.get("ItemCount", totaal)
            alles += items
            pagina += 1
            if not items or (totaal is not None and len(alles) >= totaal) or pagina > 50:
                return alles, totaal, antw

    def details(self, item_id, is_matrix=False):
        return self.get("api/portal4sales/catalog/details", {
            "language": "nl", "id": item_id, "isMatrix": str(bool(is_matrix)).lower(),
            "ExcludeSalesPrices": "true"})


# ---------------------------------------------------------------- pure logica

def zonder_prijzen(obj):
    """Alles met 'price'/'prijs' in de sleutel eruit: deze repo is publiek."""
    if isinstance(obj, dict):
        return {k: zonder_prijzen(v) for k, v in obj.items()
                if "price" not in k.lower() and "prijs" not in k.lower()}
    if isinstance(obj, list):
        return [zonder_prijzen(x) for x in obj]
    return obj


def zonder_prijzen_tekst(tekst):
    """Foutantwoord voor in een openbare annotatie: als het JSON is, zonder prijsvelden."""
    try:
        return json.dumps(zonder_prijzen(json.loads(tekst)), ensure_ascii=False)
    except ValueError:
        return tekst


def ean_uit_details(det):
    """Zoek de EAN in het detailantwoord, waar die ook staat (veldnaam of vrij veld)."""
    gevonden = []

    def zoek(o, sleutel=""):
        if isinstance(o, dict):
            naam = str(o.get("Key") or o.get("Name") or o.get("Caption") or "")
            if "ean" in naam.lower() and o.get("Value"):
                gevonden.append(str(o["Value"]))
            for k, v in o.items():
                zoek(v, k)
        elif isinstance(o, list):
            for x in o:
                zoek(x, sleutel)
        elif "ean" in sleutel.lower() and o:
            gevonden.append(str(o))

    zoek(det)
    for g in gevonden:
        g = g.strip()
        if g.isdigit() and len(g) in (8, 12, 13, 14):
            return g
    return None


def lees_vorige_feed(pad):
    """Regels van de vorige feed, in volgorde, als dicts."""
    root = ET.parse(pad).getroot()
    return [{c.tag: (c.text or "") for c in p} for p in root.findall("product")]


def bouw_regels(vorige, portaal_items):
    """Vorige feed + portaal -> nieuwe regels en een telling.

    portaal_items: {artikelcode: {"kleur": .., "levering": ..}}
    Prijs, titel, handle en barcode komen uit de vorige feed; alleen 'available'
    verandert. Een regel zonder artikelcode houdt zijn vorige stand.
    """
    regels, tel = [], {"beschikbaar": 0, "niet_beschikbaar": 0, "uit_portaal": 0,
                       "onbekende_kleur": 0, "zonder_code": 0, "gewijzigd": 0}
    for v in vorige:
        r = dict(v)
        code = (v.get("sku") or "").strip()
        if not code:
            tel["zonder_code"] += 1
        elif code not in portaal_items:
            r["available"] = "false"
            tel["uit_portaal"] += 1
        else:
            kleur = (portaal_items[code].get("kleur") or "").lower()
            if kleur in BESCHIKBAAR:
                r["available"] = "true"
            elif kleur in NIET_BESCHIKBAAR:
                r["available"] = "false"
            else:
                tel["onbekende_kleur"] += 1      # vorige stand houden, niet gokken
        tel["beschikbaar" if r.get("available") == "true" else "niet_beschikbaar"] += 1
        if r.get("available") != v.get("available"):
            tel["gewijzigd"] += 1
        r["quantity"] = "0"
        regels.append(r)
    return regels, tel


VELDEN = ["sku", "barcode", "title", "vendor", "price", "actieprijs", "quantity",
          "available", "handle", "option1"]


def schrijf_xml(regels, pad):
    root = ET.Element("products")
    for r in regels:
        p = ET.SubElement(root, "product")
        for veld in VELDEN:
            ET.SubElement(p, veld).text = r.get(veld, "") or None
    ET.indent(root, space="  ")
    with open(pad, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        f.write(ET.tostring(root, encoding="unicode"))
        f.write("\n")


# ---------------------------------------------------------------- hoofdlijn

def main():
    gebruiker = os.environ.get("MATTISSON_GEBRUIKER")
    wachtwoord = os.environ.get("MATTISSON_WACHTWOORD")
    if not gebruiker or not wachtwoord:
        raise SystemExit("STOP: MATTISSON_GEBRUIKER / MATTISSON_WACHTWOORD ontbreken (GitHub-secrets).")

    start = time.time()
    p = Portaal(gebruiker, wachtwoord)
    login = p.inloggen()
    print(f"Ingelogd op het portaal (soort: {login if isinstance(login, str) else type(login).__name__})")

    items, totaal, laatste = p.catalogus()
    print(f"Portaal: {len(items)} artikelen opgehaald (portaal meldt {totaal})")
    if len(items) < MIN_ARTIKELEN:
        raise SystemExit(f"STOP: slechts {len(items)} artikelen (ondergrens {MIN_ARTIKELEN}). "
                         f"Geen feed weggeschreven.")

    portaal = {}
    for it in items:
        code = str(it.get("ItemCode") or "").strip()
        if code:
            portaal[code] = {"kleur": it.get("StockColor"), "levering": it.get("NextDeliveryString") or "",
                             "id": it.get("ID"), "matrix": bool(it.get("IsMatrixItem"))}

    vorige = lees_vorige_feed(VORIGE_FEED)
    regels, tel = bouw_regels(vorige, portaal)

    # Steekproef: klopt de koppeling artikelcode -> EAN met wat het portaal zegt?
    steek, bekend, det_sleutels = [], {r["sku"]: r["barcode"] for r in vorige if r.get("sku")}, None
    for code in [c for c in bekend if c in portaal][:5]:
        try:
            det = p.details(portaal[code]["id"], portaal[code]["matrix"])
        except (requests.RequestException, ValueError) as e:
            steek.append({"code": code, "fout": type(e).__name__, "klopt": False})
            continue
        ean = ean_uit_details(det)
        steek.append({"code": code, "feed": bekend[code], "portaal": ean,
                      "klopt": bool(ean) and ean.lstrip("0") == bekend[code].lstrip("0")})
        if det_sleutels is None:
            det_sleutels = sorted(zonder_prijzen(det).keys()) if isinstance(det, dict) else type(det).__name__

    nieuw = sorted(set(portaal) - set(bekend))
    kleuren = {}
    for v in portaal.values():
        kleuren[str(v["kleur"])] = kleuren.get(str(v["kleur"]), 0) + 1

    # Verkenning altijd eerst wegschrijven (ook als we hierna stoppen): zonder prijzen.
    with open(VERKENNING, "w", encoding="utf-8") as f:
        json.dump({
            "tijd_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime()),
            "portaal_artikelen": len(items), "portaal_meldt": totaal,
            "voorraadkleuren": kleuren,
            "matrix_artikelen": sum(v["matrix"] for v in portaal.values()),
            "sleutels_artikel": sorted(zonder_prijzen(items[0]).keys()) if items else [],
            "sleutels_antwoord": sorted(zonder_prijzen(laatste).keys()) if isinstance(laatste, dict) else [],
            "sleutels_details": det_sleutels,
            "steekproef_ean": steek,
            "telling_feed": tel, "regels_feed": len(regels),
            "nieuw_in_portaal_niet_in_feed": nieuw,
        }, f, ensure_ascii=False, indent=1)

    if steek and sum(s["klopt"] for s in steek) < len(steek) - 1:
        raise SystemExit(f"STOP: artikelcode en EAN lopen uiteen tussen vorige feed en portaal "
                         f"(zie {VERKENNING}). Geen feed weggeschreven.")
    if tel["onbekende_kleur"] > len(regels) // 4:
        raise SystemExit(f"STOP: {tel['onbekende_kleur']} regels met een onbekende voorraadkleur "
                         f"(zie {VERKENNING}). Geen feed weggeschreven.")

    schrijf_xml(regels, OUTPUT_FILE)
    with open(LEVERDATA, "w", encoding="utf-8") as f:
        json.dump({c: v["levering"] for c, v in sorted(portaal.items()) if v["levering"]},
                  f, ensure_ascii=False, indent=1)

    print(f"Feed: {len(regels)} regels -> {OUTPUT_FILE}")
    print("  " + ", ".join(f"{k} {v}" for k, v in tel.items()))
    print(f"  EAN-steekproef: {sum(s['klopt'] for s in steek)}/{len(steek)} klopt")
    print(f"  {len(nieuw)} artikelen in het portaal die niet in de feed staan (add-feed-werk)")
    print(f"Klaar in {time.time() - start:.0f}s")


def _meld(niveau, tekst):
    """GitHub-annotatie: leesbaar via de openbare API, ook zonder toegang tot de log.
    Nooit inloggegevens of prijzen in `tekst` stoppen."""
    print(f"::{niveau}::{' '.join(str(tekst).split())[:900]}")


if __name__ == "__main__":
    try:
        main()
        _meld("notice", open(VERKENNING, encoding="utf-8").read()[:900])
    except SystemExit as e:
        if e.code not in (None, 0):
            _meld("error", e.code)
        raise
    except requests.HTTPError as e:
        r = e.response
        _meld("error", f"HTTP {r.status_code} op {r.request.method} {r.url.split('?')[0]}: "
                       f"{zonder_prijzen_tekst(r.text)[:300]}")
        raise
    except Exception as e:  # noqa: BLE001
        _meld("error", f"{type(e).__name__}: {e}")
        raise
