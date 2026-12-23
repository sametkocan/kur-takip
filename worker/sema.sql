-- 2 dakikada bir alınan fiyatlar
CREATE TABLE IF NOT EXISTS kayit (
  ts INTEGER PRIMARY KEY,      -- unix saniye
  zaman TEXT NOT NULL,         -- 2026-12-10T20:04:00+03:00
  kaynak TEXT NOT NULL,        -- truncgil
  fiyatlar TEXT NOT NULL       -- {"gram_altin":{"alis":..,"satis":..},...}
);
-- TCMB günlük kapanışları, her gün için bir satır
CREATE TABLE IF NOT EXISTS gunluk (
  tarih TEXT PRIMARY KEY,      -- 2026-12-10
  fiyatlar TEXT NOT NULL       -- TCMB döviz kapanışları
);
-- Son çalışmanın sonucu gibi küçük bilgiler
CREATE TABLE IF NOT EXISTS durum (
  anahtar TEXT PRIMARY KEY,
  deger TEXT NOT NULL
);
