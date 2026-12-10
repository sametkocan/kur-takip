"""Kur ve altın fiyatlarını çekip veriler.json dosyasına ekler.

Birincil kaynak: Trunçgil Finans (https://finans.truncgil.com)
Yedek kaynak:    TCMB gösterge kurları (https://www.tcmb.gov.tr) - sadece döviz
"""
import json
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

DOSYA = Path(__file__).with_name("veriler.json")
MAKS_KAYIT = 750
TR_SAATI = timezone(timedelta(hours=3))

TRUNCGIL_URL = "https://finans.truncgil.com/v4/today.json"
TCMB_URL = "https://www.tcmb.gov.tr/kurlar/today.xml"
# Geçmiş gün arşivi: kurlar/YYYYAA/GGAAYYYY.xml (hafta sonu ve tatillerde dosya yoktur)
TCMB_ARSIV_URL = "https://www.tcmb.gov.tr/kurlar/{yil}{ay:02d}/{gun:02d}{ay:02d}{yil}.xml"
GECMIS_DOSYA = Path(__file__).with_name("gecmis.json")
GECMIS_GUN = 365          # tek seferlik doldurulacak gün sayısı
GECMIS_MAKS = 800         # gecmis.json en fazla bu kadar iş günü tutar (~3 yıl)
ISTEK_ARASI = 1.5         # TCMB'yi yormamak için istekler arası bekleme (saniye)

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


def tcmb_cek(url=TCMB_URL):
    kok = ET.fromstring(indir(url))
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


def gecmis_oku():
    try:
        veri = json.loads(GECMIS_DOSYA.read_text(encoding="utf-8"))
        if isinstance(veri, dict) and isinstance(veri.get("kayitlar"), list):
            return veri
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {"doldurma_tamam": False, "kayitlar": []}


def gecmis_guncelle(simdi):
    """gecmis.json: TCMB'nin günlük gösterge kurları (sadece döviz).

    İlk seferde son GECMIS_GUN günü arşivden yavaşça tek tek çeker. Sonra her
    iş günü 15:30'dan sonra o günün kurunu bir kez ekler. Böylece TCMB'ye
    saatte en fazla bir istek gider.
    """
    gecmis = gecmis_oku()
    kayitlar = {k["tarih"]: k for k in gecmis["kayitlar"] if "tarih" in k}
    bugun = simdi.date()
    istenen = []

    if not gecmis.get("doldurma_tamam"):
        for once in range(GECMIS_GUN, 0, -1):
            gun = bugun - timedelta(days=once)
            if gun.weekday() < 5 and gun.isoformat() not in kayitlar:
                istenen.append(gun)
    if (bugun.weekday() < 5 and bugun.isoformat() not in kayitlar
            and (simdi.hour, simdi.minute) >= (15, 45)):
        istenen.append(bugun)
    if not istenen:
        return

    basarili = 0
    for i, gun in enumerate(istenen):
        if i:
            time.sleep(ISTEK_ARASI)
        url = TCMB_URL if gun == bugun else TCMB_ARSIV_URL.format(yil=gun.year, ay=gun.month, gun=gun.day)
        try:
            fiyatlar = tcmb_cek(url)
        except Exception:
            continue  # hafta içi tatiller vb. (dosya yok)
        kayitlar[gun.isoformat()] = {"tarih": gun.isoformat(), "fiyatlar": fiyatlar}
        basarili += 1

    if not gecmis.get("doldurma_tamam") and len(istenen) > 1:
        # Ağ sorunu olduysa bir sonraki çalışmada eksikleri tekrar dener
        gecmis["doldurma_tamam"] = basarili >= len(istenen) * 0.8
        print(f"TCMB geçmişi: {len(istenen)} günden {basarili} tanesi alındı.")
    gecmis["kayitlar"] = sorted(kayitlar.values(), key=lambda k: k["tarih"])[-GECMIS_MAKS:]
    GECMIS_DOSYA.write_text(
        json.dumps(gecmis, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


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

    simdi = datetime.now(TR_SAATI)
    veriler = oku()
    gecmis_guncelle(simdi)

    if veriler and veriler[-1].get("fiyatlar") == fiyatlar:
        print("Fiyatlar son kayıtla aynı, yeni kayıt eklenmedi.")
        return 0
    zaman = simdi.strftime("%Y-%m-%dT%H:%M:%S+03:00")
    veriler.append({"zaman": zaman, "kaynak": kaynak, "fiyatlar": fiyatlar})
    veriler = veriler[-MAKS_KAYIT:]

    DOSYA.write_text(
        json.dumps(veriler, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(f"Kaydedildi ({kaynak}, {len(fiyatlar)} varlık). Toplam {len(veriler)} kayıt.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
