import requests

URL = "https://m3u.work/VYaQo6he.m3u"


def get_m3u():
    r = requests.get(URL, timeout=30)
    r.raise_for_status()
    return r.text.splitlines()


lines = [l for l in get_m3u() if l.strip()]

# Başlık satırını (#EXTM3U) ayır
header = "#EXTM3U"
if lines and lines[0].startswith("#EXTM3U"):
    header = lines[0]
    lines = lines[1:]

# #EXTINF + URL çiftlerini bozmamak için kanal bazlı böl
channels = []
current = []
for l in lines:
    if l.startswith("#EXTINF") and current:
        channels.append(current)
        current = []
    current.append(l)
if current:
    channels.append(current)

half = len(channels) // 2
parts = {"1.m3u": channels[:half], "2.m3u": channels[half:]}

for name, chs in parts.items():
    with open(name, "w", encoding="utf-8") as f:
        f.write(header + "\n")
        for ch in chs:
            f.write("\n".join(ch) + "\n")

print("M3U split tamamlandı")
