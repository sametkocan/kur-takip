"""Kur ve altın fiyatlarını çekip veriler.json dosyasına ekler.

Birincil kaynak: Trunçgil Finans (https://finans.truncgil.com)
Yedek kaynak:    TCMB gösterge kurları (https://www.tcmb.gov.tr) - sadece döviz
"""
import json
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

DOSYA = Path(__file__).with_name("veriler.json")
MAKS_KAYIT = 750
TR_SAATI = timezone(timedelta(hours=3))

TRUNCGIL_URL = "https://finans.truncgil.com/v4/today.json"
TCMB_URL = "https://www.tcmb.gov.tr/kurlar/today.xml"

# veriler.json içindeki anahtar -> Trunçgil anahtarı
VARLIKLAR = {
    "gram_altin": "GRA",
    "ceyrek_altin": "CEYREKALTIN",
    "gumus": "GUMUS",
    "USD": "USD",
    "EUR": "EUR",
    "GBP": "GBP",
}
DOVIZLER = ["USD", "EUR", "GBP"]


def indir(url):
    istek = urllib.request.Request(url, headers={"User-Agent": "kur-takip/1.0"})
    with urllib.request.urlopen(istek, timeout=20) as yanit:
        return yanit.read()


def sayi(deger):
    if deger is None:
        return None
    if isinstance(deger, str):
        deger = deger.replace("%", "").strip()
        if not deger:
            return None
        # "1.234,56" gibi Türkçe yazımları da kabul et
        if "," in deger:
            deger = deger.replace(".", "").replace(",", ".")
    try:
        return round(float(deger), 4)
    except (TypeError, ValueError):
        return None


def truncgil_cek():
    veri = json.loads(indir(TRUNCGIL_URL))
    fiyatlar = {}
    for anahtar, kaynak_anahtar in VARLIKLAR.items():
        kalem = veri.get(kaynak_anahtar) or {}
        alis, satis = sayi(kalem.get("Buying")), sayi(kalem.get("Selling"))
        if alis is None and satis is None:
            continue
        fiyatlar[anahtar] = {"alis": alis, "satis": satis}
    if not fiyatlar:
        raise ValueError("Trunçgil yanıtında beklenen alanlar yok")
    return fiyatlar


def tcmb_cek():
    kok = ET.fromstring(indir(TCMB_URL))
    fiyatlar = {}
    for kur in kok.findall("Currency"):
        kod = kur.get("Kod") or kur.get("CurrencyCode")
        if kod not in DOVIZLER:
            continue
        alis = sayi(kur.findtext("ForexBuying"))
        satis = sayi(kur.findtext("ForexSelling"))
        if alis is None and satis is None:
            continue
        fiyatlar[kod] = {"alis": alis, "satis": satis}
    if not fiyatlar:
        raise ValueError("TCMB yanıtında döviz kuru bulunamadı")
    return fiyatlar


def oku():
    try:
        veriler = json.loads(DOSYA.read_text(encoding="utf-8"))
        return veriler if isinstance(veriler, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def main():
    kaynak = "truncgil"
    try:
        fiyatlar = truncgil_cek()
    except Exception as hata:
        print(f"Trunçgil'e ulaşılamadı ({hata}), TCMB deneniyor...")
        kaynak = "tcmb"
        try:
            fiyatlar = tcmb_cek()
        except Exception as hata2:
            print(f"TCMB'ye de ulaşılamadı ({hata2}). Bu sefer veri eklenmedi.")
            return 0

    veriler = oku()
    if veriler and veriler[-1].get("fiyatlar") == fiyatlar:
        print("Fiyatlar son kayıtla aynı, yeni kayıt eklenmedi.")
        return 0

    zaman = datetime.now(TR_SAATI).strftime("%Y-%m-%dT%H:%M:%S+03:00")
    veriler.append({"zaman": zaman, "kaynak": kaynak, "fiyatlar": fiyatlar})
    veriler = veriler[-MAKS_KAYIT:]

    DOSYA.write_text(
        json.dumps(veriler, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(f"{zaman} kaydı eklendi ({kaynak}, {len(fiyatlar)} varlık). Toplam {len(veriler)} kayıt.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
