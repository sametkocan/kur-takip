"""Kur ve altın fiyatlarını çekip veriler.json dosyasına ekler.

Birincil kaynak: Trunçgil Finans (https://finans.truncgil.com)
Yedek kaynak:    TCMB gösterge kurları (https://www.tcmb.gov.tr) - sadece döviz
"""
import json
import os
import sys
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

DOSYA = Path(__file__).with_name("veriler.json")
# Kayıt seyreltme: son 7 gün her kayıt (15 dk), 7-35 gün arası saatte bir,
# daha eskisi günde bir kayıt tutulur. Böylece 7G ve 1A grafikleri dolu kalır,
# dosya da büyümez (en fazla ~2000 kayıt).
TAM_GUN = 7
SAATLIK_GUN = 35
MAKS_KAYIT = 2000
TR_SAATI = timezone(timedelta(hours=3))

TRUNCGIL_URL = "https://finans.truncgil.com/v4/today.json"
TCMB_URL = "https://www.tcmb.gov.tr/kurlar/today.xml"
# Geçmiş gün arşivi: kurlar/YYYYAA/GGAAYYYY.xml (hafta sonu ve tatillerde dosya yoktur)
TCMB_ARSIV_URL = "https://www.tcmb.gov.tr/kurlar/{yil}{ay:02d}/{gun:02d}{ay:02d}{yil}.xml"
GECMIS_DOSYA = Path(__file__).with_name("gecmis.json")
GECMIS_GUN = 365          # tek seferlik doldurulacak gün sayısı
GECMIS_MAKS = 800         # gecmis.json en fazla bu kadar iş günü tutar (~3 yıl)
# TCMB EVDS: gram altın (külçe, TL/gr) günlük geçmişi. Anahtar GitHub Secret'tan
# EVDS_API_KEY ortam değişkeni olarak gelir; koda, dosyaya ya da loga yazılmaz.
EVDS_URL = "https://evds3.tcmb.gov.tr/igmevdsms-dis/series={seri}&startDate={bas}&endDate={bit}&type=json"
EVDS_ALTIN_SERI = "TP.MK.KUL.YTL"
GECMIS_ISCI = 4           # aynı anda en fazla bu kadar istek (TCMB'yi yormamak için)
GECMIS_TIMEOUT = 6        # her istek için en fazla bekleme (saniye)
GECMIS_SURE = 240         # bir çalışmada geçmişe en fazla bu kadar saniye ayrılır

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


def indir(url, timeout=20, basliklar=None):
    istek = urllib.request.Request(url, headers={"User-Agent": "kur-takip/1.0", **(basliklar or {})})
    with urllib.request.urlopen(istek, timeout=timeout) as yanit:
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


def tcmb_cek(url=TCMB_URL, timeout=20):
    kok = ET.fromstring(indir(url, timeout))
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


def log(mesaj):
    print(mesaj, flush=True)


def gun_cek(gun, bugun):
    """Bir günün TCMB kurlarını çeker. Dönüş: (gun, fiyatlar | None, durum)."""
    if gun == bugun:
        url = TCMB_URL
    else:
        url = TCMB_ARSIV_URL.format(yil=gun.year, ay=gun.month, gun=gun.day)
    for deneme in range(2):
        try:
            return gun, tcmb_cek(url, GECMIS_TIMEOUT), "tamam"
        except urllib.error.HTTPError as hata:
            if hata.code == 404:
                return gun, None, "yok"  # tatil, o gün kur açıklanmamış
            sebep = hata
        except Exception as hata:
            sebep = hata
        if deneme == 0:
            time.sleep(2)
    return gun, None, f"hata: {sebep}"


def dovizli(kayitlar, tarih):
    return "USD" in kayitlar.get(tarih, {}).get("fiyatlar", {})


def gecmis_guncelle(simdi):
    """gecmis.json: TCMB'nin günlük gösterge kurları (sadece döviz).

    İlk seferde son GECMIS_GUN günü arşivden çeker: en fazla GECMIS_ISCI istek
    aynı anda, her istekte GECMIS_TIMEOUT saniye sınır. Süre (GECMIS_SURE)
    dolarsa alınanları kaydeder, kalanlara bir sonraki çalışmada devam eder.
    Sonrasında her iş günü 15:45'ten sonra o günün kurunu bir kez ekler.
    """
    gecmis = gecmis_oku()
    kayitlar = {k["tarih"]: k for k in gecmis["kayitlar"] if "tarih" in k}
    tatiller = set(gecmis.get("tatiller", []))
    bugun = simdi.date()
    istenen = []

    if not gecmis.get("doldurma_tamam"):
        for once in range(GECMIS_GUN, 0, -1):
            gun = bugun - timedelta(days=once)
            g = gun.isoformat()
            if gun.weekday() < 5 and not dovizli(kayitlar, g) and g not in tatiller:
                istenen.append(gun)
    if (bugun.weekday() < 5 and not dovizli(kayitlar, bugun.isoformat())
            and (simdi.hour, simdi.minute) >= (15, 45)):
        istenen.append(bugun)
    if not istenen:
        if not gecmis.get("doldurma_tamam"):
            gecmis["doldurma_tamam"] = True
            gecmis_yaz(gecmis, kayitlar, tatiller)
        return

    log(f"TCMB geçmişi: {len(istenen)} gün çekilecek ({GECMIS_ISCI} paralel, {GECMIS_TIMEOUT} sn sınır)...")
    baslangic = time.monotonic()
    alinan = yok = hatali = 0
    with ThreadPoolExecutor(max_workers=GECMIS_ISCI) as havuz:
        isler = [havuz.submit(gun_cek, gun, bugun) for gun in istenen]
        for i, is_ in enumerate(as_completed(isler), 1):
            gun, fiyatlar, durum = is_.result()
            if fiyatlar:
                kayit = kayitlar.setdefault(gun.isoformat(), {"tarih": gun.isoformat(), "fiyatlar": {}})
                kayit["fiyatlar"].update(fiyatlar)
                alinan += 1
            elif durum == "yok":
                if gun != bugun:
                    tatiller.add(gun.isoformat())
                yok += 1
            else:
                hatali += 1
                log(f"  {gun}: {durum}")
            if i % 25 == 0 or i == len(isler):
                log(f"  {i}/{len(isler)} gün işlendi ({alinan} alındı, {yok} tatil, {hatali} hata)")
            if time.monotonic() - baslangic > GECMIS_SURE:
                log("  Süre doldu, kalan günler bir sonraki çalışmada çekilecek.")
                for kalan in isler:
                    kalan.cancel()
                break

    eksik = [g for g in istenen if g != bugun and not dovizli(kayitlar, g.isoformat()) and g.isoformat() not in tatiller]
    gecmis["doldurma_tamam"] = not eksik
    gecmis_yaz(gecmis, kayitlar, tatiller)
    log(f"TCMB geçmişi kaydedildi: toplam {len(kayitlar)} gün" + (f", {len(eksik)} gün sonra denenecek." if eksik else "."))


def gecmis_yaz(gecmis, kayitlar, tatiller):
    gecmis["tatiller"] = sorted(tatiller)[-60:]
    gecmis["kayitlar"] = sorted(kayitlar.values(), key=lambda k: k["tarih"])[-GECMIS_MAKS:]
    GECMIS_DOSYA.write_text(
        json.dumps(gecmis, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def evds_altin_cek(anahtar, bas, bit):
    """EVDS'den [bas, bit] aralığındaki gram altın fiyatlarını {tarih: fiyat} olarak döner."""
    url = EVDS_URL.format(seri=EVDS_ALTIN_SERI, bas=bas.strftime("%d-%m-%Y"), bit=bit.strftime("%d-%m-%Y"))
    try:
        veri = json.loads(indir(url, timeout=30, basliklar={"key": anahtar}))
    except urllib.error.HTTPError as hata:
        raise RuntimeError(f"EVDS HTTP {hata.code}") from None  # URL/anahtar loga düşmesin
    except urllib.error.URLError as hata:
        raise RuntimeError(f"EVDS bağlantı hatası ({hata.reason})") from None
    alan = EVDS_ALTIN_SERI.replace(".", "_")
    sonuc = {}
    for satir in veri.get("items", []):
        tarih, deger = satir.get("Tarih"), sayi(satir.get(alan))
        if not tarih or deger is None:
            continue
        try:
            gun = datetime.strptime(tarih, "%d-%m-%Y").date()
        except ValueError:
            continue
        sonuc[gun.isoformat()] = deger
    return sonuc


def altin_gecmis_guncelle(simdi):
    """gecmis.json'a EVDS'den gram altın ekler.

    İlk seferde son GECMIS_GUN günü tek istekle çeker, sonra günde bir kez
    (17:00'den sonra) son 10 günü tekrar çekip eksikleri tamamlar.
    """
    anahtar = os.environ.get("EVDS_API_KEY", "").strip()
    if not anahtar:
        return
    gecmis = gecmis_oku()
    bugun = simdi.date()
    if gecmis.get("altin_tamam"):
        if gecmis.get("altin_son") == bugun.isoformat() or simdi.hour < 17:
            return
        bas = bugun - timedelta(days=10)
    else:
        bas = bugun - timedelta(days=GECMIS_GUN)

    log("EVDS: gram altın geçmişi çekiliyor...")
    try:
        fiyatlar = evds_altin_cek(anahtar, bas, bugun)
    except Exception as hata:
        log(f"EVDS'den altın alınamadı: {hata}")
        return

    kayitlar = {k["tarih"]: k for k in gecmis["kayitlar"] if "tarih" in k}
    for tarih, fiyat in fiyatlar.items():
        kayit = kayitlar.setdefault(tarih, {"tarih": tarih, "fiyatlar": {}})
        kayit["fiyatlar"]["gram_altin"] = {"alis": None, "satis": fiyat}
    if fiyatlar:
        gecmis["altin_tamam"] = True
    gecmis["altin_son"] = bugun.isoformat()
    gecmis["altin_kaynak"] = "TCMB EVDS " + EVDS_ALTIN_SERI
    gecmis_yaz(gecmis, kayitlar, set(gecmis.get("tatiller", [])))
    log(f"EVDS: {len(fiyatlar)} günlük gram altın fiyatı kaydedildi.")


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
        log(f"Trunçgil'e ulaşılamadı ({hata}), TCMB deneniyor...")
        kaynak = "tcmb"
        try:
            fiyatlar = tcmb_cek()
        except Exception as hata2:
            log(f"TCMB'ye de ulaşılamadı ({hata2}). Bu sefer veri eklenmedi.")
            return 0

    simdi = datetime.now(TR_SAATI)
    veriler = oku()
    if veriler and veriler[-1].get("fiyatlar") == fiyatlar:
        log("Fiyatlar son kayıtla aynı, yeni kayıt eklenmedi.")
    else:
        kaydet(veriler, simdi, kaynak, fiyatlar)

    try:
        gecmis_guncelle(simdi)
    except Exception as hata:
        log(f"TCMB geçmişi güncellenemedi ({hata}).")
    try:
        altin_gecmis_guncelle(simdi)
    except Exception as hata:
        log(f"EVDS altın geçmişi güncellenemedi ({type(hata).__name__}).")
    return 0


def seyrelt(veriler, simdi):
    """Eski kayıtları seyreltir: her saat / her gün için ilk kaydı tutar."""
    sonuc, gorulen = [], set()
    for kayit in veriler:
        try:
            zaman = datetime.fromisoformat(kayit["zaman"])
        except (KeyError, ValueError):
            continue
        yas = simdi - zaman
        if yas <= timedelta(days=TAM_GUN):
            sonuc.append(kayit)
            continue
        anahtar = kayit["zaman"][:13] if yas <= timedelta(days=SAATLIK_GUN) else kayit["zaman"][:10]
        if anahtar not in gorulen:
            gorulen.add(anahtar)
            sonuc.append(kayit)
    return sonuc


def kaydet(veriler, simdi, kaynak, fiyatlar):
    zaman = simdi.strftime("%Y-%m-%dT%H:%M:%S+03:00")
    veriler.append({"zaman": zaman, "kaynak": kaynak, "fiyatlar": fiyatlar})
    veriler = seyrelt(veriler, simdi)[-MAKS_KAYIT:]

    DOSYA.write_text(
        json.dumps(veriler, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    log(f"Kaydedildi ({kaynak}, {len(fiyatlar)} varlık). Toplam {len(veriler)} kayıt.")


if __name__ == "__main__":
    sys.exit(main())
