"""MirzaPROGames news collector. Preview only; does not publish."""
import argparse
import json
import urllib.request
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup
from urllib.parse import urlsplit

STEAM = "https://store.steampowered.com/feeds/news/collection/steam/?l=russian"

def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 MirzaPROGames-News/1.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        data = response.read(4_000_001)
    if len(data) > 4_000_000:
        raise ValueError("Source response exceeds size limit")
    return data

def blitz_news():
    # MAX is the sole active Blitz source; no cross-platform duplicates.
    items = max_preview()
    return [{"id": "blitz:max:" + item["url"].rsplit("/", 1)[-1],
             "title": item["title"], "url": item["url"]} for item in items]

def steam_news(strict=False):
    root = ET.fromstring(download(STEAM))
    items = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        if title and urlsplit(url).hostname in {"store.steampowered.com", "steamcommunity.com"}:
            items.append({"id": "steam:" + url, "title": title, "url": url, "image": rss_image(item, url)})
    if not items:
        raise ValueError("No Steam announcements found; check RSS format")
    # Preserve original IDs so previously published platform news stay deduplicated.
    known_urls = {urlsplit(item["url"])._replace(query="", fragment="").geturl() for item in items}
    for name, reader, category in (("Steam sales", sales_preview, "sale"),
                                   ("Steam game announcements", game_announcements, "game_news"),
                                   ("Steam catalog", steam_catalog, None)):
        try:
            entries = reader()
            if strict and not entries:
                raise ValueError(f"{name}: empty source")
            for entry in entries:
                if "id" not in entry:
                    canonical = urlsplit(entry["url"])._replace(query="", fragment="").geturl()
                    if canonical in known_urls:
                        # A sales-feed match is more specific than general news.
                        for previous in items:
                            if urlsplit(previous["url"])._replace(query="", fragment="").geturl() == canonical:
                                if category == "sale" or not previous.get("category"):
                                    previous["category"] = category
                        continue
                    known_urls.add(canonical)
                    entry = {**entry, "id": "steam:" + canonical, "url": canonical, "category": category}
                items.append(entry)
        except Exception as exc:
            print(f"{name}: supplemental source unavailable ({type(exc).__name__})")
            if strict:
                raise
    import re
    for i, entry in enumerate(items):
        if entry["id"].startswith("steam:catalog:"):
            continue  # catalog entries already carry regional status
        match = re.match(r"^/news/app/(\d+)/view/", urlsplit(entry["url"]).path)
        if match and match.group(1) != "593110":
            items[i] = annotate_regions(entry, int(match.group(1)))
    return list({item["id"]: item for item in items}.values())


def game_announcements():
    """Game announcements surfaced in Steam's featured public news feed."""
    import re
    root = ET.fromstring(download(
        "https://store.steampowered.com/feeds/news/collection/featured/?l=russian"))
    entries = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        parts = urlsplit(url)
        if (title and parts.hostname == "store.steampowered.com"
                and re.match(r"^/news/app/\d+/view/\d+/?$", parts.path)):
            entries.append({"title": title, "url": url, "image": rss_image(item, url)})
    return entries


def regional_status(appid, cc):
    """Regional storefront evidence, not a guarantee of account-level checkout."""
    return _regional_status(appid, cc)


from functools import lru_cache

@lru_cache(maxsize=512)
def _regional_status(appid, cc):
    try:
        payload = json.loads(download(
            f"https://store.steampowered.com/api/appdetails?appids={appid}&cc={cc}&l=russian"))
        result = payload.get(str(appid), {})
        if result.get("success") is not True:
            return "доступность не подтверждена"
        data = result.get("data") or {}
        if not isinstance(data, dict) or not data:
            return "доступность не подтверждена"
        if (data.get("release_date") or {}).get("coming_soon"):
            return "страница доступна, релиз впереди"
        price = data.get("price_overview") or {}
        expected = {"ru": "RUB", "kz": "KZT"}[cc]
        if price.get("currency") == expected and isinstance(price.get("final"), int):
            amount = price.get("final_formatted") or f"{price['final']/100:.2f} {expected}"
            percent = price.get("discount_percent")
            discount = f", скидка {percent}%" if isinstance(percent, int) and percent > 0 else ""
            return f"есть предложение — {amount}{discount}"
        if data.get("is_free") is True:
            return "бесплатная игра, страница доступна"
        return "страница доступна, покупка не подтверждена"
    except Exception:
        return "не удалось проверить"


def annotate_regions(entry, appid):
    statuses = [f"{label}: {regional_status(appid, cc)}"
                for cc, label in (("ru", "Россия"), ("kz", "Казахстан"))]
    return {**entry, "title": entry["title"] + " | " + "; ".join(statuses)}


def steam_catalog():
    """Combine featured store offers from Russia and Kazakhstan by app and category."""
    regions = (("ru", "Россия"), ("kz", "Казахстан"))
    categories = (("specials", "Скидка"),
                  ("coming_soon", "Скоро выйдет"),
                  ("new_releases", "Новый релиз"))
    grouped = {}
    # Require both regional requests to succeed so a temporary outage cannot
    # create a false regional availability change and duplicate sale posts.
    for cc, region in regions:
        data = json.loads(download(
            f"https://store.steampowered.com/api/featuredcategories/?cc={cc}&l=russian"))
        for category, label in categories:
            bucket = data.get(category)
            if not isinstance(bucket, dict) or not isinstance(bucket.get("items"), list):
                raise ValueError(f"Steam catalog: category missing: {cc}/{category}")
            for game in bucket["items"]:
                appid = game.get("id")
                name = game.get("name")
                if game.get("type") != 0 or not isinstance(appid, int) or not name:
                    continue
                percent = game.get("discount_percent")
                if category == "specials" and (
                    not isinstance(percent, int) or not 0 < percent <= 100
                ):
                    continue
                image = game.get("large_capsule_image") or game.get("small_capsule_image")
                if not isinstance(image, str) or urlsplit(image).scheme != "https":
                    image = None
                key = (category, appid)
                entry = grouped.setdefault(key, {
                    "id": f"steam:catalog:{category}:{appid}",
                    "title": f"{label}: {name}",
                    "url": f"https://store.steampowered.com/app/{appid}/",
                    "image": image,
                    "regions": {},
                })
                if not entry["image"] and image:
                    entry["image"] = image
                entry["regions"][cc] = (percent, game.get("final_price"), game.get("currency"))
    entries = []
    for (category, appid), entry in grouped.items():
        offers = entry.pop("regions")
        if category == "specials":
            details = [f"{region}: {offers[cc][0]}%" for cc, region in regions if cc in offers]
            entry["title"] += " — " + "; ".join(details)
            # One combined offer per game; unchanged offers have stable IDs.
            entry["id"] += ":" + ":".join(
                f"{cc}:{offers[cc][0]}:{offers[cc][1]}:{offers[cc][2]}"
                for cc, _ in regions if cc in offers)
        else:
            entry["title"] += " — " + ", ".join(
                region for cc, region in regions if cc in offers)
        entries.append(annotate_regions(entry, appid))
    return entries


def steam_major_releases():
    """Top ten positions in each official popular release list per region."""
    import re
    from urllib.parse import urlencode
    grouped = {}
    for cc in ("ru", "kz"):
        for filter_name, category, label in (
            ("popularnew", "new_releases", "Крупный релиз"),
            ("popularcomingsoon", "coming_soon", "Ожидаемый крупный релиз"),
        ):
            query = urlencode({"cc": cc, "l": "russian", "filter": filter_name, "category1": 998})
            soup = BeautifulSoup(download("https://store.steampowered.com/search/?" + query), "html.parser")
            rows = soup.select("a.search_result_row")
            if not rows:
                raise ValueError(f"Steam popular list missing: {cc}/{filter_name}")
            for row in rows[:10]:
                match = re.fullmatch(r"App_(\d+)", row.get("data-ds-itemkey", ""))
                title = row.select_one(".title")
                if not match or not title or not title.get_text(strip=True):
                    continue
                appid = int(match.group(1))
                cover = row.select_one(".search_capsule img[src]")
                image = cover.get("src") if cover else None
                if not image or urlsplit(image).scheme != "https":
                    image = None
                entry = grouped.setdefault((category, appid), {
                    "id": f"steam:catalog:{category}:{appid}",
                    "title": f"{label}: {title.get_text(strip=True)}",
                    "url": f"https://store.steampowered.com/app/{appid}/",
                    "image": image,
                })
                if not entry["image"] and image:
                    entry["image"] = image
    if not grouped:
        raise ValueError("Steam popular lists contained no games")
    # If the store lists an app as both newly released and upcoming across
    # countries, prefer the actual release; preserve the per-country evidence.
    return [annotate_regions(entry, appid)
            for (category, appid), entry in grouped.items()
            if category != "coming_soon" or ("new_releases", appid) not in grouped]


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
            url = parts._replace(query="", fragment="").geturl()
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
            items.append({"title": title, "url": url, "image": rss_image(item, url)})
    if not items:
        raise ValueError("No Steam sale announcements found")
    return items


def article_image(item):
    """Find an original article image, never substitute a generic logo."""
    from urllib.parse import urljoin
    if item.get("image"):
        return item["image"]
    try:
        soup = BeautifulSoup(download(item["url"]), "html.parser")
        for selector in ('meta[property="og:image"]', 'meta[name="twitter:image"]'):
            for tag in soup.select(selector):
                raw = tag.get("content", "").strip()
                if not raw:
                    continue
                url = urljoin(item["url"], raw)
                parts = urlsplit(url)
                low = parts.path.lower()
                if parts.scheme == "https" and parts.hostname and not any(x in low for x in ("logo", "avatar", "favicon", "default", "placeholder")):
                    return url
    except Exception as exc:
        print(f"Article image unavailable ({type(exc).__name__})")
    return None

def rss_image(item, url):
    from urllib.parse import urljoin
    for child in item:
        kind = child.tag.rsplit("}", 1)[-1]
        if kind not in ("enclosure", "content", "thumbnail"):
            continue
        raw = child.get("url", "")
        mime = child.get("type", "")
        if raw and (mime.startswith("image/") or child.get("medium") == "image" or kind == "thumbnail"):
            candidate = urljoin(url, raw)
            if urlsplit(candidate).scheme == "https":
                return candidate
    return None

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
            for item in items[:2]:
                item["image"] = article_image(item)
            print(json.dumps({"source": name, "count": len(items), "preview": items[:5]}, ensure_ascii=False))
        except Exception as exc:
            failed = True
            print(f"{name}: {type(exc).__name__}")
    # Probe new sources only in manual preview, never in live publishers.
    probes = []
    if args.source in {"blitz", "all"}:
        # MAX is already checked by blitz_news; VK is not an active source.
        pass
    if args.source in {"steam", "all"}:
        probes.extend((("Steam sales", sales_preview),
                       ("Steam game announcements", game_announcements),
                       ("Steam catalog", steam_catalog)))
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
