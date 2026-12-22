"""
BIST Takip - Fon Fiyat & Sözlük Güncelleyici
1. alsat/veriler.json içindeki aktif FON kodlarını okur.
2. Birincil kaynak olarak TEFAS resmi JSON API'sini (pytefas) kullanarak
   son 14 günün resmi fiyatlarını, önceki iş günü fiyatlarını ve fon adlarını çeker.
3. TEFAS'ta bulunamayan veya geçici erişim hatası yaşanan fonlar için
   yedek kaynak olarak ing.com.tr fon fiyatları sayfasını (hata korumalı) kullanır.
4. Hiçbir canlı kaynaktan veri alınamazsa fon_arsiv.json arşivine düşer,
   sözlüğü günceller ve fon_veriler.json dosyasını üretir.
"""

from __future__ import annotations

import html as html_lib
import http.cookiejar
import json
import math
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Istanbul")
ALSAT_VERILER_URL = "https://mbsarsiv-web.github.io/alsat/veriler.json"
ING_FON_URL = "https://www.ing.com.tr/tr/bilgi-destek/yatirim/fon-fiyatlari"
FVT_FON_URL = "https://fvt.com.tr/fonlar/{kod}"
FINTABLES_FON_URL = "https://fintables.com/fonlar/{kod}"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

SOZLUK_PATH = Path("fon_sozluk.json")
ARSIV_PATH = Path("fon_arsiv.json")
CIKTI_PATH = Path("fon_veriler.json")

VARSAYILAN_SOZLUK = {
    "AFT": "AK PORTFÖY YENİ TEKNOLOJİLER YABANCI HİSSE SENEDİ FONU",
    "AIS": "AK PORTFÖY PARA PİYASASI KATILIM FONU",
    "BDS": "BULLS PORTFÖY ALTINCI HİSSE SENEDİ SERBEST FON (HİSSE SENEDİ YOĞUN FON)",
    "DDH": "TERA PORTFÖY DÖRDÜNCÜ",
    "GGK": "INVEO PORTFÖY ALTIN FON",
    "GPN": "GARANTİ PORTFÖY PARA PİYASASI KATILIM (TL) FONU",
    "HRZ": "AKTİF PORTFÖY BIST HALKA ARZ ŞİRKETLERİ HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "IDH": "İŞ PORTFÖY BIST 100 DIŞI ŞİRKETLER HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "KHA": "PARDUS PORTFÖY İKİNCİ HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "KZL": "KUVEYT TÜRK PORTFÖY ALTIN KATILIM FONU",
    "MAC": "MARMARA CAPİTAL PORTFÖY HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "MTH": "MT PORTFÖY BİRİNCİ HİSSE SENEDİ FONU (HİSSE SENEDİ YOĞUN FON)",
    "NNF": "HEDEF PORTFÖY BİRİNCİ HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "PLR": "OSMANLI PORTFÖY PARA PİYASASI FONU",
    "PNU": "PUSULA PORTFÖY İKİNCİ PARA PİYASASI (TL) FONU",
    "PPJ": "AK PORTFÖY İKİNCİ PARA PİYASASI SERBEST (TL) FON",
    "THF": "TERA PORTFÖY HİSSE SENEDİ (TL) FONU (HİSSE SENEDİ YOĞUN FON)",
    "TUA": "TEB PORTFÖY ALTIN FONU",
}


def tr_temizle(metin: str) -> str:
    if not metin:
        return ""
    tab = str.maketrans("İıŞşĞğÇçÖöÜü", "IiSsGgCcOoUu")
    return metin.translate(tab).strip().upper()


def ing_html_temizle(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]*>", " ", s)
    s = html_lib.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def ing_ad_norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", tr_temizle(ing_html_temizle(s)))


def tr_sayi_oku(val) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    if not val:
        return 0.0
    s = re.sub(r"[^0-9,.\-]", "", str(val))
    s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def tarih_str_yap(val) -> str:
    if val is None:
        return ""
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d")
    s = str(val).strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    m2 = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})", s)
    if m2:
        return f"{m2.group(3)}-{int(m2.group(2)):02d}-{int(m2.group(1)):02d}"
    return ""


def load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_url(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fvt_uzun_ad_bul(kod: str) -> str | None:
    url = FVT_FON_URL.format(kod=urllib.parse.quote(kod))
    try:
        page = fetch_url(url, timeout=8)
        m_h1 = re.search(r'<h1[^>]*class="sr-only"[^>]*>(.*?)</h1>', page, re.IGNORECASE | re.DOTALL)
        if m_h1:
            temiz = re.sub(r"<!--.*?-->", "", m_h1.group(1), flags=re.DOTALL)
            temiz = html_lib.unescape(re.sub(r"<[^>]*>", " ", temiz))
            temiz = re.sub(r"\s+", " ", temiz).strip()
            m_ad = re.match(rf"^{re.escape(kod)}\s+(.+?)\s+yatırım\s+fonu\b", temiz, re.IGNORECASE)
            if m_ad:
                return m_ad.group(1).strip()
    except Exception as exc:
        print(f"FVT sorgu hatasi ({kod}): {exc}")
    return None


def fintables_uzun_ad_bul(kod: str) -> str | None:
    ad = fvt_uzun_ad_bul(kod)
    if ad:
        return ad
    url = FINTABLES_FON_URL.format(kod=urllib.parse.quote(kod))
    try:
        page = fetch_url(url, timeout=8)
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.IGNORECASE | re.DOTALL)
        if not m:
            return None
        title = html_lib.unescape(m.group(1)).strip()
        if "just a moment" in title.lower():
            return None
        m_ad = re.search(rf"^{re.escape(kod)}\s+fon\s+analiz\s*[-–|:]\s*(.+)$", title, re.IGNORECASE)
        if m_ad:
            ad = m_ad.group(1).strip()
            if ad and "fintables" not in ad.lower():
                return ad
        if " - " in title:
            parca = title.split(" - ", 1)[1].strip()
            if parca and "fintables" not in parca.lower():
                return parca
    except Exception as exc:
        print(f"Fintables sorgu hatasi ({kod}): {exc}")
    return None


def alsat_fonlari_oku(yedek_kodlar: list[str]) -> tuple[list[str], dict[str, float]]:
    try:
        raw = fetch_url(f"{ALSAT_VERILER_URL}?t={int(datetime.now().timestamp())}", timeout=30)
        data = json.loads(raw)
        islemler = data if isinstance(data, list) else data.get("islemler", [])
    except Exception as exc:
        print(f"alsat/veriler.json okuma hatasi, sozluk kodlari kullanilacak: {exc}")
        return sorted(yedek_kodlar), {}

    def rank(r):
        tip = r.get("islem_tipi") or ""
        if "SATIŞ" in tip:
            return 2
        if tip == "TEMETTÜ":
            return 1
        return 0

    chrono = sorted(
        [r for r in islemler if "FON" in (r.get("islem_tipi") or "")],
        key=lambda r: (r.get("tarih") or "", rank(r)),
    )

    net_lot: dict[str, float] = {}
    son_fiyat: dict[str, float] = {}
    tum_kodlar: set[str] = set()

    for r in chrono:
        kod = str(r.get("hisse") or "").strip().upper()
        if not kod:
            continue
        tum_kodlar.add(kod)
        tip = r.get("islem_tipi") or ""
        lot = float(r.get("lot") or 0)
        fiyat = float(r.get("fiyat") or 0)
        if fiyat > 0:
            son_fiyat[kod] = fiyat
        if "SATIŞ" in tip:
            net_lot[kod] = max(0.0, net_lot.get(kod, 0.0) - lot)
        elif "ALIŞ" in tip:
            net_lot[kod] = net_lot.get(kod, 0.0) + lot

    aktif_kodlar = sorted(k for k, l in net_lot.items() if l >= 0.5)
    return aktif_kodlar or sorted(tum_kodlar) or sorted(yedek_kodlar), son_fiyat


def tefas_verisi_cek(aktif_kodlar: list[str], simdi: datetime) -> dict[str, dict]:
    sonuc: dict[str, dict] = {}
    if not aktif_kodlar:
        return sonuc

    try:
        from pytefas import Crawler  # type: ignore
    except Exception as exc:
        print(f"pytefas yuklu degil, yedek ING kaynagi kullanilacak: {exc}")
        return sonuc

    hedef_set = set(aktif_kodlar)
    baslangic = (simdi - timedelta(days=14)).strftime("%Y-%m-%d")
    bitis = simdi.strftime("%Y-%m-%d")

    gecmis: dict[str, dict[str, float]] = {}
    adlar: dict[str, str] = {}

    try:
        crawler = Crawler(timeout=45, max_retry=3)
    except Exception as exc:
        print(f"pytefas baslatma hatasi: {exc}")
        return sonuc

    def tur_tara(tur: str, aranan: set[str]) -> None:
        if not aranan:
            return
        try:
            df = crawler.fetch(baslangic, bitis, kind=tur, columns="info")
        except Exception as exc:
            print(f"TEFAS API sorgu hatasi ({tur}): {exc}")
            return
        if df is None or getattr(df, "empty", True):
            return
        try:
            kayitlar = df.to_dict("records")
        except Exception as exc:
            print(f"TEFAS veri donusum hatasi ({tur}): {exc}")
            return
        for row in kayitlar:
            kod = str(row.get("fund_code") or "").strip().upper()
            if kod not in aranan:
                continue
            try:
                fiyat = float(row.get("price"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(fiyat) or fiyat <= 0:
                continue
            tarih = tarih_str_yap(row.get("date"))
            if not tarih:
                continue
            gecmis.setdefault(kod, {})[tarih] = fiyat
            ad = str(row.get("fund_name") or "").strip()
            if ad and ad.lower() != "nan":
                adlar[kod] = ad

    tur_tara("YAT", hedef_set)
    eksikler = hedef_set - set(gecmis.keys())
    if eksikler:
        tur_tara("BYF", eksikler)
    eksikler = hedef_set - set(gecmis.keys())
    if eksikler:
        tur_tara("EMK", eksikler)

    for kod, tarih_harita in gecmis.items():
        sirali_tarihler = sorted(tarih_harita.keys())
        if not sirali_tarihler:
            continue
        son_tarih = sirali_tarihler[-1]
        son_fiyat = tarih_harita[son_tarih]
        onceki_fiyat = 0.0
        onceki_tarih = ""
        if len(sirali_tarihler) >= 2:
            onceki_tarih = sirali_tarihler[-2]
            onceki_fiyat = tarih_harita[onceki_tarih]
        sonuc[kod] = {
            "fiyat": son_fiyat,
            "fiyat_tarihi": son_tarih,
            "onceki_fiyat": onceki_fiyat,
            "onceki_tarih": onceki_tarih,
            "ad": adlar.get(kod, ""),
            "gecmis": [{"tarih": t, "fiyat": tarih_harita[t]} for t in sirali_tarihler],
        }

    print(f"TEFAS API sonucu: {len(sonuc)}/{len(aktif_kodlar)} fon alindi.")
    return sonuc


def ing_tablo_ayikla(page_html: str) -> list[dict]:
    liste = []
    for row_html in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", page_html, re.IGNORECASE):
        cells = [ing_html_temizle(c) for c in re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", row_html, re.IGNORECASE)]
        if len(cells) < 2 or not cells[0]:
            continue
        fiyat = tr_sayi_oku(cells[1])
        if fiyat <= 0:
            continue
        liste.append({"ad": cells[0], "norm": ing_ad_norm(cells[0]), "fiyat": fiyat})
    return liste


def ing_ozellik_al(tag: str, ad: str) -> str | None:
    m = re.search(rf'(?:^|[\s<]){ad}\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', tag, re.IGNORECASE)
    if not m:
        return None
    return html_lib.unescape(m.group(1) if m.group(1) is not None else m.group(2))


def ing_form_alanlari(page_html: str) -> dict:
    alanlar: dict[str, str] = {}
    tarih_alani = None
    tarih_deger = None
    bicim = "%d/%m/%Y"
    buton_adi = "5954$BtnSend"

    for tag in re.findall(r"<input\b[^>]*>", page_html, re.IGNORECASE):
        ad = ing_ozellik_al(tag, "name")
        if not ad:
            continue
        tip = (ing_ozellik_al(tag, "type") or "text").lower()
        deger = ing_ozellik_al(tag, "value") or ""
        if tip in ("submit", "button", "image", "checkbox", "radio", "file"):
            continue
        alanlar[ad] = deger
        if tip == "text" and not tarih_alani:
            m = re.match(r"^(\d{1,2})([./-])(\d{1,2})\2(\d{4})$", deger.strip())
            if m or re.search(r"tarih|date", ad, re.IGNORECASE):
                tarih_alani = ad
                tarih_deger = deger.strip()
                if m:
                    sep = m.group(2)
                    bicim = f"%d{sep}%m{sep}%Y"

    m_btn = re.search(r'WebForm_PostBackOptions\((?:&quot;|")([^"&]+)(?:&quot;|")', page_html)
    if m_btn:
        buton_adi = m_btn.group(1)

    return {
        "alanlar": alanlar,
        "tarih_alani": tarih_alani,
        "tarih_deger": tarih_deger,
        "bicim": bicim,
        "buton_adi": buton_adi,
    }


def ing_sayfa_getir(opener: urllib.request.OpenerDirector, tarih: datetime | None = None) -> str | None:
    try:
        req1 = urllib.request.Request(
            ING_FON_URL,
            headers={"User-Agent": UA, "Accept-Language": "tr-TR,tr;q=0.9"},
        )
        with opener.open(req1, timeout=30) as r1:
            if r1.status != 200:
                return None
            html1 = r1.read().decode("utf-8", errors="replace")

        if tarih is None:
            return html1

        form = ing_form_alanlari(html1)
        if not form["tarih_alani"]:
            return None
        payload = dict(form["alanlar"])
        payload[form["tarih_alani"]] = tarih.strftime(form["bicim"])
        payload["__EVENTTARGET"] = form["buton_adi"]
        payload["__EVENTARGUMENT"] = ""

        encoded = urllib.parse.urlencode(payload).encode("utf-8")
        req2 = urllib.request.Request(
            ING_FON_URL,
            data=encoded,
            headers={
                "User-Agent": UA,
                "Accept-Language": "tr-TR,tr;q=0.9",
                "Referer": ING_FON_URL,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        with opener.open(req2, timeout=30) as r2:
            if r2.status != 200:
                return None
            return r2.read().decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"ING sayfa erisim hatasi ({tarih.strftime('%Y-%m-%d') if tarih else 'bugun'}): {exc}")
        return None


def ing_aday_sec(liste: list[dict], norm: str, hedef: float = 0.0) -> dict | None:
    if not norm:
        return None
    adaylar = [x for x in liste if x["norm"] == norm]
    if not adaylar and len(norm) >= 15:
        adaylar = [
            x
            for x in liste
            if len(x["norm"]) >= 15 and (x["norm"].startswith(norm) or norm.startswith(x["norm"]))
        ]
    if not adaylar:
        adaylar = [x for x in liste if norm[:18] and norm[:18] in x["norm"]]
    if not adaylar:
        return None
    if len(adaylar) == 1 or hedef <= 0:
        return adaylar[0]
    return min(adaylar, key=lambda x: abs(math.log(x["fiyat"] / hedef)))


def ing_seviyeler(hist: list[dict]) -> list[dict]:
    sirali = sorted(hist, key=lambda x: (x.get("tarih", ""), x.get("idx", 0)))
    sev: list[dict] = []
    for item in sirali:
        if not sev or abs(sev[-1]["fiyat"] - item["fiyat"]) > 1e-7:
            sev.append(item)
    return sev


def arsive_kaydet(hist: list[dict], tarih: str, fiyat: float, idx: int) -> list[dict]:
    if not tarih or fiyat <= 0:
        return hist
    guncellendi = False
    for item in hist:
        if item.get("tarih") == tarih:
            item["fiyat"] = fiyat
            item["idx"] = idx
            guncellendi = True
            break
    if not guncellendi:
        hist.append({"tarih": tarih, "fiyat": fiyat, "idx": idx})
    hist.sort(key=lambda x: (x.get("tarih", ""), x.get("idx", 0)))
    return hist[-60:]


def main() -> None:
    simdi = datetime.now(TZ)
    bugun_str = simdi.strftime("%Y-%m-%d")

    sozluk: dict[str, str] = load_json(SOZLUK_PATH, dict(VARSAYILAN_SOZLUK))
    arsiv: dict[str, list[dict]] = load_json(ARSIV_PATH, {})

    sozluk_degisti = False
    for vk, vad in VARSAYILAN_SOZLUK.items():
        if (
            not sozluk.get(vk)
            or (vk == "GGK" and sozluk.get(vk) == "INVE0 PORTFÖY ALTIN FONU")
            or (vk == "HRZ" and sozluk.get(vk) == "AKTİF PORTFÖY DİST HALKA")
        ):
            sozluk[vk] = vad
            sozluk_degisti = True

    aktif_kodlar, son_fiyatlar = alsat_fonlari_oku(list(sozluk.keys()))
    print(f"Aktif fon kodlari ({len(aktif_kodlar)}): {', '.join(aktif_kodlar)}")

    # 1. Birincil kaynak: TEFAS resmi API
    tefas_harita = tefas_verisi_cek(aktif_kodlar, simdi)

    for kod in aktif_kodlar:
        if not sozluk.get(kod):
            tefas_ad = (tefas_harita.get(kod) or {}).get("ad") or ""
            if tefas_ad:
                sozluk[kod] = tefas_ad
                sozluk_degisti = True
                print(f"Yeni fon TEFAS'tan bulundu: {kod} -> {tefas_ad}")
            else:
                bulunan = fintables_uzun_ad_bul(kod)
                if bulunan:
                    sozluk[kod] = bulunan
                    sozluk_degisti = True
                    print(f"Yeni fon web'den bulundu: {kod} -> {bulunan}")
                else:
                    print(f"UYARI: {kod} icin uzun ad bulunamadi.")

    if sozluk_degisti or not SOZLUK_PATH.exists():
        save_json(SOZLUK_PATH, dict(sorted(sozluk.items())))

    # 2. Yedek kaynak: Yalnizca TEFAS'ta bulunmayan fonlar varsa ING'yi sorgula
    ing_gerekli_kodlar = [k for k in aktif_kodlar if k not in tefas_harita]
    liste_ing: list[dict] = []
    ing_sayfa_tarihi = simdi
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    if ing_gerekli_kodlar:
        print(f"ING yedegi sorgulaniyor ({len(ing_gerekli_kodlar)} fon): {', '.join(ing_gerekli_kodlar)}")
        html_bugun = ing_sayfa_getir(opener, None)
        if html_bugun:
            liste_ing = ing_tablo_ayikla(html_bugun)
            frm = ing_form_alanlari(html_bugun)
            if frm["tarih_deger"]:
                m_t = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", frm["tarih_deger"])
                if m_t:
                    ing_sayfa_tarihi = datetime(
                        int(m_t.group(3)), int(m_t.group(2)), int(m_t.group(1)), 12, 0, tzinfo=TZ
                    )
        print(
            f"ING satir sayisi: {len(liste_ing)} | ING sayfa tarihi: {ing_sayfa_tarihi.strftime('%Y-%m-%d')}"
        )

    sonuclar: dict[str, dict] = {}
    ing_onceki_gerekli: list[str] = []
    sayac = int(simdi.timestamp())

    for kod in aktif_kodlar:
        uzun_ad = sozluk.get(kod) or (tefas_harita.get(kod) or {}).get("ad") or ""
        hist = arsiv.get(kod, [])

        # A) TEFAS verisi varsa birincil olarak kullan
        if kod in tefas_harita:
            tf = tefas_harita[kod]
            fiyat = tf["fiyat"]
            fiyat_tarihi = tf["fiyat_tarihi"]
            onceki_fiyat = tf["onceki_fiyat"]
            kaynak_adi = tf["ad"] or uzun_ad

            for g_item in tf["gecmis"]:
                sayac += 1
                hist = arsive_kaydet(hist, g_item["tarih"], g_item["fiyat"], sayac)
            arsiv[kod] = hist

            if onceki_fiyat <= 0:
                sev = ing_seviyeler(hist)
                if len(sev) >= 2:
                    onceki_fiyat = sev[-2]["fiyat"]

            degisim_yuzde = ((fiyat / onceki_fiyat) - 1.0) * 100.0 if onceki_fiyat > 0 else 0.0

            sonuclar[kod] = {
                "kod": kod,
                "uzun_ad": uzun_ad or kaynak_adi,
                "ing_ad": kaynak_adi,
                "fiyat": fiyat,
                "onceki_fiyat": onceki_fiyat,
                "degisim_yuzde": degisim_yuzde,
                "fiyat_tarihi": fiyat_tarihi,
                "kaynak": "TEFAS",
            }
            continue

        # B) TEFAS'ta yoksa ING veya Arsive dus
        if not uzun_ad:
            continue
        norm = ing_ad_norm(uzun_ad)
        sev0 = ing_seviyeler(hist)
        son_sev = sev0[-1] if sev0 else None
        hedef = son_fiyatlar.get(kod, 0.0) or (son_sev["fiyat"] if son_sev else 0.0)

        aday = ing_aday_sec(liste_ing, norm, hedef) if liste_ing else None
        if aday:
            fiyat = aday["fiyat"]
            ing_adi = aday["ad"]
            kaynak = "ING"
            fiyat_tarihi = ing_sayfa_tarihi.strftime("%Y-%m-%d")
            if not son_sev or abs(son_sev["fiyat"] - fiyat) > 1e-7:
                sayac += 1
                hist = arsive_kaydet(hist, fiyat_tarihi, fiyat, sayac)
                arsiv[kod] = hist
            elif son_sev.get("tarih"):
                fiyat_tarihi = son_sev["tarih"]
        elif son_sev:
            fiyat = son_sev["fiyat"]
            ing_adi = uzun_ad
            kaynak = "ARSIV"
            fiyat_tarihi = son_sev.get("tarih") or bugun_str
        else:
            continue

        sonuclar[kod] = {
            "kod": kod,
            "uzun_ad": uzun_ad,
            "ing_ad": ing_adi,
            "fiyat": fiyat,
            "onceki_fiyat": 0.0,
            "degisim_yuzde": 0.0,
            "fiyat_tarihi": fiyat_tarihi,
            "kaynak": kaynak,
        }

        if aday and len(ing_seviyeler(arsiv.get(kod, []))) < 2:
            ing_onceki_gerekli.append(kod)

    # ING'den gelen ve arsivde 2. seviyesi olmayan fonlar icin onceki is gunlerini sorgula
    if ing_onceki_gerekli and liste_ing:
        kalan = list(ing_onceki_gerekli)
        d = ing_sayfa_tarihi
        deneme = 0
        guvenlik = 0
        while kalan and deneme < 5 and guvenlik < 14:
            guvenlik += 1
            d = d - timedelta(days=1)
            if d.weekday() >= 5:
                continue
            deneme += 1
            html_onceki = ing_sayfa_getir(opener, d)
            if not html_onceki:
                break
            liste_onceki = ing_tablo_ayikla(html_onceki)
            if not liste_onceki:
                break
            yeni_kalan = []
            for kod in kalan:
                aday_o = ing_aday_sec(liste_onceki, ing_ad_norm(sozluk[kod]), sonuclar[kod]["fiyat"])
                if aday_o and abs(aday_o["fiyat"] - sonuclar[kod]["fiyat"]) > 1e-7:
                    sayac += 1
                    arsiv[kod] = arsive_kaydet(arsiv.get(kod, []), d.strftime("%Y-%m-%d"), aday_o["fiyat"], sayac)
                else:
                    yeni_kalan.append(kod)
            kalan = yeni_kalan

    # ING veya ARSIV kayitlari icin onceki fiyat ve yuzde degisimi tamamla
    for kod, bilgi in sonuclar.items():
        if bilgi["kaynak"] == "TEFAS":
            continue
        sev = ing_seviyeler(arsiv.get(kod, []))
        if len(sev) >= 2:
            onceki = sev[-2]["fiyat"]
            bilgi["onceki_fiyat"] = onceki
            if onceki > 0:
                bilgi["degisim_yuzde"] = ((bilgi["fiyat"] / onceki) - 1.0) * 100.0

    en_yeni_tarih = max(
        (b.get("fiyat_tarihi", "") for b in sonuclar.values() if b.get("fiyat_tarihi")),
        default=bugun_str,
    )

    save_json(ARSIV_PATH, arsiv)
    cikti = {
        "son_guncelleme": simdi.strftime("%d.%m.%Y %H:%M"),
        "sayfa_tarihi": en_yeni_tarih,
        "guncelleme_tarihi": bugun_str,
        "fonlar": sonuclar,
    }
    save_json(CIKTI_PATH, cikti)
    print(f"Tamamlandi: {len(sonuclar)} fon fon_veriler.json dosyasina yazildi (en yeni tarih: {en_yeni_tarih}).")


if __name__ == "__main__":
    main()
