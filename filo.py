# -*- coding: utf-8 -*-
"""fullhdfilmizlesene.now -> yelon.m3u"""

from __future__ import annotations

import argparse
import base64
import logging
import os
import re
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import sleep
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests.exceptions import RequestException

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BASE = "https://www.fullhdfilmizlesene.now"
OUTPUT_FILE = "yelon.m3u"
MIN_KAYIT = 10  # bundan az kayıt çıkarsa eski dosya korunur

# Liste sayfası adres adayları ({n} = sayfa numarası). İlk çalışan seçilir.
LISTE_SABLONLARI = [
    "/yeni-filmler/{n}/",
    "/yeni-filmler/page/{n}/",
    "/yeni-filmler/sayfa/{n}/",
    "/yeni-filmler/?page={n}",
    "/filmler/page/{n}/",
    "/film/page/{n}/",
    "/page/{n}/",
    "/?page={n}",
]
AKTIF_SABLON: str | None = None

headers = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}

_yerel = threading.local()
nedenler: Counter = Counter()
_kilit = threading.Lock()


def neden(metin: str) -> None:
    with _kilit:
        nedenler[metin] += 1


def oturum() -> requests.Session:
    if not hasattr(_yerel, "s"):
        s = requests.Session()
        s.headers.update(headers)
        _yerel.s = s
    return _yerel.s


def al(url: str, referer: str | None = None, max_retries: int = 4,
       sessiz: bool = False) -> requests.Response | None:
    """GET + yeniden deneme. 404'te tekrar denemez."""
    h = {"Referer": referer} if referer else {}
    son = "bilinmiyor"
    for n in range(max_retries):
        try:
            r = oturum().get(url, headers=h, timeout=15)
        except RequestException as e:
            son = e.__class__.__name__
        else:
            cloudflare = "Just a moment" in r.text[:4000]
            if r.status_code == 200 and not cloudflare:
                return r
            son = f"HTTP {r.status_code}" + (" (Cloudflare doğrulaması)" if cloudflare else "")
            if r.status_code == 404 and not cloudflare:
                break  # yok, tekrar denemenin anlamı yok
        sleep(1.5 * (n + 1))
    neden(son)
    if not sessiz:
        logging.warning(f"{url} alınamadı: {son}")
    return None


def decode_link(encoded):
    """Kodlanmış bağlantıyı çözer."""
    key = "K9L"
    reversed_str = encoded[::-1]
    try:
        step1 = base64.b64decode(reversed_str).decode("utf-8", errors="ignore")
    except Exception as e:
        logging.error(f"Base64 decode hatası: {e}")
        return None

    output = ""
    for i in range(len(step1)):
        r = key[i % 3]
        n = ord(step1[i]) - (ord(r) % 5 + 1)
        output += chr(n)

    try:
        return base64.b64decode(output).decode("utf-8", errors="ignore")
    except Exception as e:
        logging.error(f"Son decode hatası: {e}")
        return None


def _slug_topla(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    slugs: dict[str, None] = {}
    for link in soup.find_all("a", href=True):
        m = re.search(r"/film/([^/?#]+)", link["href"])
        if m:
            slugs[m.group(1)] = None
    return list(slugs)


def liste_sablonu_bul(manuel: str | None = None) -> str | None:
    """Çalışan liste adresi biçimini bulur (2. sayfayı dener)."""
    adaylar = [manuel] if manuel else LISTE_SABLONLARI
    for sablon in adaylar:
        r = al(BASE + sablon.format(n=2), sessiz=True)
        if r is not None and _slug_topla(r.text):
            logging.info(f"Liste adresi bulundu: {sablon}")
            return sablon
        logging.info(f"Liste adresi çalışmadı: {sablon}")
    return None


def get_film_slugs_from_page(page_num):
    """Belirtilen sayfadan film slug'larını toplar (sıra korunur)."""
    r = al(BASE + AKTIF_SABLON.format(n=page_num), sessiz=True)
    if r is None and page_num == 1:
        r = al(BASE + "/", sessiz=True)  # 1. sayfa ana sayfa olabilir
    if r is None:
        return []
    slugs = _slug_topla(r.text)
    logging.info(f"Sayfa {page_num}: {len(slugs)} slug bulundu.")
    return slugs


def _ilk(kalip: str, metin: str) -> str | None:
    m = re.search(kalip, metin)
    return m.group(1) if m else None


def get_video_and_subtitles(slug):
    """Film slug'ından video, altyazı, poster, tür ve başlık bilgilerini çeker."""
    film_url = f"{BASE}/film/{slug}/"
    tr_title = slug.replace("-", " ").title()
    en_title = None
    genre = "Bilinmeyen Tür"
    poster_url = None

    r = al(film_url)
    if r is None:
        return None, [], None, genre, tr_title, en_title
    film_page = r.text
    soup = BeautifulSoup(film_page, "html.parser")

    h1_tag = soup.find("h1")
    h2_tag = soup.find("h2")
    if h1_tag and h1_tag.find("a"):
        tr_title = h1_tag.find("a").text.strip() or tr_title
    en_title = h2_tag.text.strip() if h2_tag else None

    for dt in soup.find_all("span", class_="dt"):
        if dt.text.strip() == "Tür":
            dd = dt.find_next_sibling("div", class_="dd")
            if dd and dd.find("a"):
                genre = dd.find("a").text.strip()
                break

    vid = _ilk(r"vidid\s*=\s*['\"]([^'\"]+)['\"]", film_page)
    poster_url = _ilk(r"vidimg\s*=\s*['\"]([^'\"]+)['\"]", film_page)
    if not vid:
        neden("vidid yok (sayfa yapısı değişmiş olabilir)")
        logging.warning(
            f"{slug}: vidid bulunamadı (sayfa başlığı: "
            f"{soup.title.text.strip()[:60] if soup.title else '-'})."
        )
        return None, [], poster_url, genre, tr_title, en_title

    api_url = f"{BASE}/player/api.php?id={vid}&type=t&name=atom&get=video&format=json"
    ar = al(api_url, referer=film_url)
    if ar is None:
        return None, [], poster_url, genre, tr_title, en_title
    html_match = re.search(r'"html":"(.*?)"', ar.text.replace("\\", ""))
    if not html_match:
        neden("API html yok")
        logging.warning(f"{slug}: API HTML bulunamadı.")
        return None, [], poster_url, genre, tr_title, en_title

    iframe_url = html_match.group(1)
    if iframe_url.startswith("//"):
        iframe_url = "https:" + iframe_url
    iframe_url = urljoin(BASE + "/", iframe_url)

    ir = al(iframe_url, referer=film_url)
    if ir is None:
        return None, [], poster_url, genre, tr_title, en_title
    iframe_page = ir.text

    kodlu = _ilk(r"\"file\"\s*:\s*av\(['\"]([^'\"]+)['\"]\)", iframe_page) or _ilk(
        r"\bav\(['\"]([^'\"]+)['\"]\)", iframe_page
    )
    video_url = decode_link(kodlu) if kodlu else None
    if not video_url:
        neden("iframe'de video kodu yok")

    tracks = re.findall(
        r'<track[^>]+src=[\'"]([^\'"]+)[\'"][^>]*label=[\'"]([^\'"]+)[\'"]',
        iframe_page,
    )
    return video_url, tracks, poster_url, genre, tr_title, en_title


def _q(metin: str) -> str:
    """Öznitelik içinde çift tırnak sorun çıkarmasın."""
    return (metin or "").replace('"', "'")


def build_entry(slug, video_url, subtitles, poster_url, genre, tr_title, en_title) -> str:
    display_title = f"{tr_title} ({en_title})" if en_title else tr_title
    satir = f'#EXTINF:-1 tvg-id="{_q(slug)}" tvg-name="{_q(tr_title)}"'
    if poster_url:
        satir += f' tvg-logo="{_q(poster_url)}"'
    satir += f' group-title="{_q(genre)}",{display_title}\n'

    sorted_subs = sorted(subtitles, key=lambda x: ("Türkçe" not in x[1], x[1]))
    for sub_url, _label in sorted_subs:
        satir += f"#EXTVLCOPT:sub-file={sub_url}\n"
    return satir + video_url + "\n"


def process_slug(slug: str) -> str | None:
    try:
        video_url, subtitles, poster_url, genre, tr_title, en_title = get_video_and_subtitles(slug)
        if not video_url:
            logging.warning(f"{slug} çözümlenemedi ⚠️")
            return None
        giris = build_entry(slug, video_url, subtitles, poster_url, genre, tr_title, en_title)
        logging.info(f"{tr_title} eklendi ✅")
        return giris
    except Exception as e:
        neden(f"beklenmeyen hata: {e.__class__.__name__}")
        logging.error(f"{slug} işlenirken hata: {e}")
        return None


def build_m3u(pages=5, output_file=OUTPUT_FILE, max_workers=3, liste=None) -> int:
    global AKTIF_SABLON
    AKTIF_SABLON = liste_sablonu_bul(liste)
    if not AKTIF_SABLON:
        logging.error(
            "Çalışan liste sayfası adresi bulunamadı. Sitede 2. sayfaya geçip "
            "adres çubuğundaki adresi --liste ile verin. "
            f"Mevcut {output_file} KORUNDU."
        )
        return 1

    with ThreadPoolExecutor(max_workers=3) as page_executor:
        page_results = list(page_executor.map(get_film_slugs_from_page, range(1, pages + 1)))

    tum: dict[str, None] = {}
    for slugs in page_results:
        for sl in slugs:
            tum[sl] = None
    all_slugs = list(tum)
    logging.info(f"Toplam {len(all_slugs)} benzersiz film.")

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        sonuclar = list(ex.map(process_slug, all_slugs))  # sıra korunur

    girisler = [g for g in sonuclar if g]
    logging.info(f"Başarılı: {len(girisler)}  Atlanan: {len(sonuclar) - len(girisler)}")
    if nedenler:
        logging.info("Atlama/hata nedenleri:")
        for n, c in nedenler.most_common():
            logging.info(f"  {c:5d} x {n}")

    if len(girisler) < MIN_KAYIT:
        logging.error(
            f"Sadece {len(girisler)} kayıt bulundu (eşik {MIN_KAYIT}). "
            f"Mevcut {output_file} KORUNDU."
        )
        return 1

    gecici = output_file + ".tmp"
    with open(gecici, "w", encoding="utf-8", newline="\n") as f:
        f.write("#EXTM3U\n")
        f.writelines(girisler)
    os.replace(gecici, output_file)
    logging.info(f"{len(girisler)} film {output_file} dosyasına yazıldı.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", type=int, default=100, help="kaç sayfa taransın")
    ap.add_argument("--workers", type=int, default=3, help="paralel iş sayısı")
    ap.add_argument("--liste", default=None,
                    help='liste sayfası biçimi, örn: "/yeni-filmler/page/{n}/"')
    a = ap.parse_args()
    sys.exit(build_m3u(pages=a.pages, max_workers=a.workers, liste=a.liste))
