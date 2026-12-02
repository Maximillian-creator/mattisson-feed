"""Tests voor portaal.py (dealerportaal-feed) — `python test_portaal.py` of pytest. Geen netwerk.

Pint vast wat de getallen in de log betekenen: 'beschikbaar' = regels met available=true
in de feed, 'uit_portaal' = feedregels waarvan de code niet meer in het portaal staat.
"""
from __future__ import annotations

import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import portaal  # noqa: E402

VORIGE = [
    {"sku": "MT1", "barcode": "8710000000001", "title": "A", "vendor": "Mattisson", "price": "19.95",
     "actieprijs": "14.96", "quantity": "0", "available": "false", "handle": "a", "option1": ""},
    {"sku": "MT2", "barcode": "8710000000002", "title": "B", "vendor": "Mattisson", "price": "9.95",
     "actieprijs": "9.95", "quantity": "0", "available": "true", "handle": "b", "option1": ""},
    {"sku": "MT3", "barcode": "8710000000003", "title": "C", "vendor": "Mattisson", "price": "5.00",
     "actieprijs": "5.00", "quantity": "0", "available": "true", "handle": "c", "option1": ""},
    {"sku": "MT4", "barcode": "8710000000004", "title": "D", "vendor": "Mattisson", "price": "7.00",
     "actieprijs": "7.00", "quantity": "0", "available": "true", "handle": "d", "option1": ""},
]
PORTAAL = {"MT1": {"kleur": "green"}, "MT2": {"kleur": "red"}, "MT4": {"kleur": "purple"},
           "MT9": {"kleur": "green"}}


def test_beschikbaarheid_volgt_voorraadkleur():
    regels, _ = portaal.bouw_regels(VORIGE, PORTAAL)
    stand = {r["sku"]: r["available"] for r in regels}
    assert stand["MT1"] == "true"     # groen -> te koop
    assert stand["MT2"] == "false"    # rood -> dicht
    assert stand["MT3"] == "false"    # niet meer in het portaal -> dicht
    assert stand["MT4"] == "true"     # onbekende kleur -> vorige stand, niet gokken


def test_telling_betekent_wat_het_etiket_zegt():
    regels, tel = portaal.bouw_regels(VORIGE, PORTAAL)
    assert tel["beschikbaar"] == sum(r["available"] == "true" for r in regels) == 2
    assert tel["niet_beschikbaar"] == sum(r["available"] == "false" for r in regels) == 2
    assert tel["uit_portaal"] == 1 and tel["onbekende_kleur"] == 1
    assert tel["gewijzigd"] == 3      # MT1 aan, MT2 uit, MT3 uit
    assert len(regels) == len(VORIGE)  # nooit regels kwijt: Stock Sync archiveert wat ontbreekt


def test_prijzen_en_barcodes_blijven_uit_de_vorige_feed():
    regels, _ = portaal.bouw_regels(VORIGE, PORTAAL)
    for oud, nieuw in zip(VORIGE, regels):
        for veld in ("barcode", "price", "actieprijs", "handle", "title"):
            assert nieuw[veld] == oud[veld]
        assert nieuw["quantity"] == "0"


def test_nieuwe_portaalartikelen_komen_niet_in_de_updatefeed():
    regels, _ = portaal.bouw_regels(VORIGE, PORTAAL)
    assert "MT9" not in {r["sku"] for r in regels}


def test_geen_prijzen_in_verkenning():
    item = {"ItemCode": "MT1", "SalesPrice": 10.39, "DefaultSalesPrice": 12, "Sub": {"NetPrice": 1, "X": 2},
            "Lijst": [{"PurchasePrice": 3, "StockColor": "green"}]}
    schoon = portaal.zonder_prijzen(item)
    assert "price" not in str(schoon).lower()
    assert schoon["Sub"] == {"X": 2} and schoon["Lijst"] == [{"StockColor": "green"}]


def test_ean_uit_details_vrij_veld_of_sleutel():
    assert portaal.ean_uit_details({"FreeFields": [{"Key": "EAN-code", "Value": "8720791840587"}]}) == "8720791840587"
    assert portaal.ean_uit_details({"Item": {"EanCode": "8720791840587"}}) == "8720791840587"
    assert portaal.ean_uit_details({"Item": {"EanCode": "geen"}}) is None


def test_xml_rondje():
    d = tempfile.mkdtemp()
    pad = os.path.join(d, "f.xml")
    regels, _ = portaal.bouw_regels(VORIGE, PORTAAL)
    portaal.schrijf_xml(regels, pad)
    terug = portaal.lees_vorige_feed(pad)
    assert [r["sku"] for r in terug] == ["MT1", "MT2", "MT3", "MT4"]
    assert terug[0]["available"] == "true" and terug[0]["price"] == "19.95"
    assert [c.tag for c in ET.parse(pad).getroot().find("product")] == portaal.VELDEN


def test_echte_vorige_feed_blijft_heel_als_alles_groen_is():
    """Rookproef op de echte feed van 21-11: zelfde regels, zelfde prijzen."""
    pad = Path(__file__).parent / "mattisson_feed.xml"
    vorige = portaal.lees_vorige_feed(pad)
    alles_groen = {r["sku"]: {"kleur": "green"} for r in vorige}
    regels, tel = portaal.bouw_regels(vorige, alles_groen)
    assert len(regels) == len(vorige) and tel["beschikbaar"] == len(vorige)
    assert [r["price"] for r in regels] == [r["price"] for r in vorige]


if __name__ == "__main__":
    for naam, f in list(globals().items()):
        if naam.startswith("test_"):
            f()
            print("ok ", naam)
