"""MirzaPROGames news collector. Preview only; does not publish."""
import argparse
import json
import urllib.request
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup
from urllib.parse import urlsplit

BLITZ = "https://t.me/s/tanks_blitz_official"
STEAM = "https://store.steampowered.com/feeds/news/collection/steam/?l=russian"

def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 MirzaPROGames-News/1.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        data = response.read(4_000_001)
    if len(data) > 4_000_000:
        raise ValueError("Source response exceeds size limit")
    return data

def blitz_news():
    soup = BeautifulSoup(download(BLITZ), "html.parser")
    items = []
    for post in soup.select(".tgme_widget_message[data-post]"):
        ident = post.get("data-post", "")
        if not ident.startswith("tanks_blitz_official/") or not ident.split("/")[-1].isdigit():
            continue
        body = post.select_one(".tgme_widget_message_text")
        if not body:
            continue
        title = " ".join(body.get_text(" ", strip=True).split())[:140]
        if title:
            items.append({"id": "blitz:" + ident, "title": title, "url": "https://t.me/" + ident})
    if not items:
        raise ValueError("No Blitz text posts found; check source markup")
    return list(reversed(items))

def steam_news():
    root = ET.fromstring(download(STEAM))
    items = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        if title and urlsplit(url).hostname in {"store.steampowered.com", "steamcommunity.com"}:
            items.append({"id": "steam:" + url, "title": title, "url": url})
    if not items:
        raise ValueError("No Steam announcements found; check RSS format")
    # Keep the original platform feed; include only platform-wide sale announcements
    # from the additional collection, not publisher or individual-game promotions.
    try:
        for sale in sales_preview():
            parts = urlsplit(sale["url"])
            if parts.hostname != "store.steampowered.com":
                continue
            if not parts.path.startswith("/news/app/593110/view/"):
                continue
            canonical = parts._replace(query="", fragment="").geturl()
            items.append({"id": "steam:" + canonical, "title": sale["title"], "url": canonical})
    except Exception as exc:
        print(f"Steam sales: supplemental feed unavailable ({type(exc).__name__})")
    return list({item["id"]: item for item in items}.values())


def max_preview():
    from urllib.parse import urljoin
    soup = BeautifulSoup(download("https://max.ru/tanksblitz"), "html.parser")
    found = {}
    for a in soup.select("a[href]"):
        url = urljoin("https://max.ru/tanksblitz", a["href"])
        parts = urlsplit(url)
        path = parts.path.strip("/").split("/")
        title = " ".join(a.get_text(" ", strip=True).split())
        if parts.hostname == "max.ru" and len(path) == 2 and path[0] == "tanksblitz" and title:
            found[url] = {"title": title[:180], "url": url}
    if not found:
        raise ValueError("No public MAX post links found")
    return list(found.values())

def vk_preview():
    import re
    from urllib.parse import urljoin
    soup = BeautifulSoup(download("https://vk.com/tanksblitz"), "html.parser")
    found = {}
    for a in soup.select("a[href]"):
        url = urljoin("https://vk.com/", a["href"])
        parts = urlsplit(url)
        if parts.hostname in {"vk.com", "m.vk.com"} and re.fullmatch(r"/wall-\d+_\d+", parts.path):
            found[parts.path] = {"url": "https://vk.com" + parts.path}
    if not found:
        raise ValueError("No public VK wall links found")
    return list(found.values())

def sales_preview():
    root = ET.fromstring(download("https://store.steampowered.com/feeds/news/collection/sales/?l=russian"))
    items = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        if title and urlsplit(url).hostname in {"store.steampowered.com", "steamcommunity.com"}:
            items.append({"title": title, "url": url})
    if not items:
        raise ValueError("No Steam sale announcements found")
    return items


def main():
    parser = argparse.ArgumentParser(description="Preview news by source")
    parser.add_argument("--source", choices=["blitz", "steam", "all"], default="all")
    args = parser.parse_args()
    readers = {"blitz": ("Tanks Blitz", blitz_news), "steam": ("Steam", steam_news)}
    selected = readers.values() if args.source == "all" else [readers[args.source]]
    failed = False
    for name, reader in selected:
        try:
            items = list({item["id"]: item for item in reader()}.values())
            print(json.dumps({"source": name, "count": len(items), "preview": items[:5]}, ensure_ascii=False))
        except Exception as exc:
            failed = True
            print(f"{name}: {type(exc).__name__}")
    # Probe new sources only in manual preview, never in live publishers.
    probes = []
    if args.source in {"blitz", "all"}:
        probes.extend([("MAX", max_preview), ("VK", vk_preview)])
    if args.source in {"steam", "all"}:
        probes.append(("Steam sales", sales_preview))
    for name, reader in probes:
        try:
            items = reader()
            print(json.dumps({"probe": name, "count": len(items), "preview": items[:3]}, ensure_ascii=False))
        except Exception as exc:
            print(f"{name}: probe failed ({type(exc).__name__})")
            failed = True
    print("Preview only. No messages sent to VK or Lolka.")
    if failed:
        raise SystemExit(1)

if __name__ == "__main__":
    main()
