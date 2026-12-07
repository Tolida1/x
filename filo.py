# -*- coding: utf-8 -*-
"""fullhdfilmizlesene.nl -> yelon.m3u"""

from __future__ import annotations

import argparse
import base64
import logging
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from time import sleep

import requests
from bs4 import BeautifulSoup
from requests.exceptions import RequestException

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BASE = "https://www.fullhdfilmizlesene.now"
OUTPUT_FILE = "yelon.m3u"
MIN_KAYIT = 10  # bundan az kayıt çıkarsa eski dosya korunur

headers = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}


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


def get_film_slugs_from_page(page_num, max_retries=3):
    """Belirtilen sayfadan film slug'larını toplar (sıra korunur)."""
    url = f"{BASE}/yeni-filmler/{page_num}"
    for attempt in range(max_retries):
        try:
            response = requests.get(url, headers=headers, timeout=10)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            slugs: dict[str, None] = {}
            for link in soup.find_all("a", href=True):
                match = re.search(r"/film/([^/]+)", link["href"])
                if match:
                    slugs[match.group(1)] = None
            logging.info(f"Sayfa {page_num}: {len(slugs)} slug bulundu.")
            return list(slugs)
        except RequestException as e:
            logging.error(f"Sayfa {page_num} alınamadı (deneme {attempt + 1}/{max_retries}): {e}")
            if attempt < max_retries - 1:
                sleep(1)
    return []


def get_video_and_subtitles(slug, max_retries=3):
    """Film slug'ından video, altyazı, poster, tür ve başlık bilgilerini çeker."""
    for attempt in range(max_retries):
        try:
            film_url = f"{BASE}/film/{slug}"
            film_page = requests.get(film_url, headers=headers, timeout=10).text
            soup = BeautifulSoup(film_page, "html.parser")

            vidid = re.search(r"vidid\s*=\s*'([^']+)'", film_page)
            poster = re.search(r"vidimg\s*=\s*'([^']+)'", film_page)

            h1_tag = soup.find("h1")
            h2_tag = soup.find("h2")
            tr_title = h1_tag.find("a").text.strip() if h1_tag and h1_tag.find("a") else None
            en_title = h2_tag.text.strip() if h2_tag else None
            if not tr_title:
                tr_title = slug.replace("-", " ").title()

            genre = "Bilinmeyen Tür"
            for dt in soup.find_all("span", class_="dt"):
                if dt.text.strip() == "Tür":
                    dd = dt.find_next_sibling("div", class_="dd")
                    if dd and dd.find("a"):
                        genre = dd.find("a").text.strip()
                        break

            if not vidid:
                logging.warning(f"{slug}: vidid bulunamadı.")
                return None, [], None, genre, tr_title, en_title

            vid = vidid.group(1)
            poster_url = poster.group(1) if poster else None

            api_url = f"{BASE}/player/api.php?id={vid}&type=t&name=atom&get=video&format=json"
            api_response = requests.get(api_url, headers=headers, timeout=10).text.replace("\\", "")
            html_match = re.search(r'"html":"(.*?)"', api_response)
            if not html_match:
                logging.warning(f"{slug}: API HTML bulunamadı.")
                return None, [], poster_url, genre, tr_title, en_title

            iframe_url = html_match.group(1)
            iframe_page = requests.get(iframe_url, headers=headers, timeout=10).text

            file_match = re.search(r'"file":\s*av\([\'"]([^\'"]+)[\'"]\)', iframe_page)
            video_url = decode_link(file_match.group(1)) if file_match else None

            tracks = re.findall(
                r'<track[^>]+src=[\'"]([^\'"]+)[\'"][^>]*label=[\'"]([^\'"]+)[\'"]',
                iframe_page,
            )
            return video_url, tracks, poster_url, genre, tr_title, en_title
        except RequestException as e:
            logging.error(f"{slug} için veri alınamadı (deneme {attempt + 1}/{max_retries}): {e}")
            if attempt < max_retries - 1:
                sleep(1)
    return None, [], None, "Bilinmeyen Tür", slug.replace("-", " ").title(), None


def _q(metin: str) -> str:
    """Öznitelik içinde çift tırnak sorun çıkarmasın."""
    return (metin or "").replace('"', "'")


def build_entry(slug, video_url, subtitles, poster_url, genre, tr_title, en_title) -> str:
    """Bir film için M3U girişini metin olarak döndürür."""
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
    """Tek film için M3U girişini üretir; olmazsa None."""
    try:
        video_url, subtitles, poster_url, genre, tr_title, en_title = get_video_and_subtitles(slug)
        if not video_url:
            logging.warning(f"{slug} çözümlenemedi ⚠️")
            return None
        giris = build_entry(slug, video_url, subtitles, poster_url, genre, tr_title, en_title)
        logging.info(f"{tr_title} eklendi ✅")
        return giris
    except Exception as e:  # tek film tüm işi bozmasın
        logging.error(f"{slug} işlenirken hata: {e}")
        return None


def build_m3u(pages=5, output_file=OUTPUT_FILE, max_workers=5) -> int:
    """M3U çalma listesini oluşturur. 0 = başarılı, 1 = hata."""
    with ThreadPoolExecutor(max_workers=3) as page_executor:
        page_results = list(page_executor.map(get_film_slugs_from_page, range(1, pages + 1)))

    tum: dict[str, None] = {}
    for page_num, slugs in enumerate(page_results, 1):
        logging.info(f"Sayfa {page_num} işlendi: {len(slugs)} slug.")
        for sl in slugs:
            tum[sl] = None
    all_slugs = list(tum)
    logging.info(f"Toplam {len(all_slugs)} benzersiz film.")

    with ThreadPoolExecutor(max_workers=max_workers) as slug_executor:
        sonuclar = list(slug_executor.map(process_slug, all_slugs))  # sıra korunur

    girisler = [g for g in sonuclar if g]
    logging.info(f"Başarılı: {len(girisler)}  Atlanan: {len(sonuclar) - len(girisler)}")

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
    ap.add_argument("--workers", type=int, default=5, help="paralel iş sayısı")
    a = ap.parse_args()
    sys.exit(build_m3u(pages=a.pages, max_workers=a.workers))
