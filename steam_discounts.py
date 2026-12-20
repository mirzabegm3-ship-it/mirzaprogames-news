"""Publish new game offers from Steam's public Specials hub to Lolka."""
import json
import re
import shutil
import subprocess
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

from news import download, regional_status
from publish_lolka import send_payload, webhook_url

REGIONS = {"ru": ("Россия", "RUB"), "kz": ("Казахстан", "KZT")}
STATE = Path(".discount-state/discounts.json")
STORE = "https://store.steampowered.com"
SECTION = STORE + "/specials/"
PRICE_BATCH = 40


class SaleCards(HTMLParser):
    """Select discounted app links on the Specials page, excluding navigation and bundles."""
    def __init__(self):
        super().__init__()
        self.cards = {}
        self.app = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a":
            parts = urlsplit(urljoin(STORE, values.get("href") or ""))
            match = re.match(r"^/app/(\d+)(?:/|$)", parts.path)
            self.app = match[1] if match and parts.hostname == "store.steampowered.com" else None
            self.text = []
            self.image = None
        if self.app and tag in ("img", "source", "video"):
            for key in ("data-src", "src", "poster", "srcset"):
                value = values.get(key) or ""
                if value:
                    candidate = value.split(",")[0].split()[0]
                    if urlsplit(candidate).scheme == "https" and f"/{self.app}/" in candidate:
                        self.image = self.image or candidate

    def handle_data(self, data):
        if self.app:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.app:
            if re.search(r"[-−–]\s*\d{1,3}\s*%", "".join(self.text)):
                self.cards[self.app] = self.cards.get(self.app) or self.image
            self.app = None


def sale_cards(cc):
    url = SECTION + "?" + urlencode({"cc": cc, "l": "russian"})
    parser = SaleCards()
    parser.feed(download(url).decode("utf-8"))
    if not parser.cards:
        # Some Steam responses contain only the client shell. Render the same hub.
        chrome = shutil.which("google-chrome") or shutil.which("chromium")
        if not chrome:
            raise RuntimeError(f"{cc}: Steam requires a browser to render Specials")
        with tempfile.TemporaryDirectory() as profile:
            result = subprocess.run([chrome, "--headless", "--disable-dev-shm-usage",
                                     "--user-data-dir=" + profile, "--virtual-time-budget=15000",
                                     "--dump-dom", url], capture_output=True, timeout=90, check=True)
        parser = SaleCards()
        parser.feed(result.stdout.decode("utf-8"))
    if not parser.cards:
        raise ValueError(f"{cc}: no discounted game cards on the Specials page")
    print(f"{cc}: {len(parser.cards)} discounted games on /specials/", flush=True)
    return parser.cards


def live_prices(apps, cc):
    result = {}
    for start in range(0, len(apps), PRICE_BATCH):
        batch = apps[start:start + PRICE_BATCH]
        query = urlencode({"appids": ",".join(batch), "filters": "price_overview", "cc": cc, "l": "russian"})
        records = json.loads(download(f"{STORE}/api/appdetails?" + query))
        if not isinstance(records, dict) or set(records) != set(batch):
            raise ValueError(f"{cc}: incomplete Steam price response")
        for app, record in records.items():
            details = record.get("data") or {}
            price = details.get("price_overview") if isinstance(details, dict) else None
            if price and price["currency"] == REGIONS[cc][1] and 0 < price["discount_percent"] <= 100:
                result[app] = price
    return result


def save(seen):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"section": SECTION, "seen": seen}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE)


def steam_screenshots(details, cover):
    """Select up to two distinct public Steam screenshots in store order."""
    seen = {urlsplit(cover)._replace(query="", fragment="").geturl()}
    screenshots = details.get("screenshots")
    if not isinstance(screenshots, list):
        return
    for shot in screenshots:
        if not isinstance(shot, dict):
            continue
        for field in ("path_full", "path_thumbnail"):
            image = shot.get(field)
            if not isinstance(image, str) or any(c.isspace() for c in image):
                continue
            try:
                parts = urlsplit(image)
                host = parts.hostname or ""
                if (parts.scheme != "https" or parts.username or parts.password
                        or not (host == "steamstatic.com" or host.endswith(".steamstatic.com"))):
                    continue
            except ValueError:
                continue
            key = parts._replace(query="", fragment="").geturl()
            if key in seen:
                break
            seen.add(key)
            yield image
            break
        if len(seen) == 3:
            return


def card_text(value):
    # Keep Steam's names literal and prevent accidental Lolka mentions.
    value = " ".join(str(value).split()).replace("@", "@\u200b")
    for marker in ("\\", "*", "_", "~", "|", "[", "]", "<", ">"):
        value = value.replace(marker, "\\" + marker)
    return value


def send_offer(url, app, cover, prices):
    cc = next(iter(prices))
    query = urlencode({"appids": app, "cc": cc, "l": "russian"})
    record = json.loads(download(f"{STORE}/api/appdetails?" + query)).get(app, {})
    details = record.get("data") or {}
    name = details.get("name")
    cover = cover or details.get("header_image")
    if not name or not cover or urlsplit(cover).scheme != "https":
        raise ValueError(f"Steam app {app}: missing official name or artwork")
    lines = [f"**{card_text(name)}**"]
    for region, (label, _) in REGIONS.items():
        p = prices.get(region)
        if p:
            initial = p.get("initial_formatted") or f"{p['initial'] / 100:.2f} {p['currency']}"
            final = p.get("final_formatted") or ("Бесплатно" if p["final"] == 0 else f"{p['final'] / 100:.2f} {p['currency']}")
            lines.append(f"{label}: **−{p['discount_percent']}%** · {card_text(initial)} → **{card_text(final)}**")
        else:
            lines.append(f"{label}: {card_text(regional_status(int(app), region))}")
    params = {"l": "russian"} if len(prices) > 1 else {"cc": cc, "l": "russian"}
    store_url = f"{STORE}/app/{app}/?" + urlencode(params)
    links = [f"[Открыть в Steam]({store_url})"]
    movies = details.get("movies")
    if isinstance(movies, list) and any(isinstance(movie, dict) and movie.get("id") for movie in movies):
        links.append(f"[Смотреть трейлер в Steam]({store_url}#game_highlights)")
    lines += ["", " · ".join(links)]
    embeds = [{
        "title": "🏷️ Скидка Steam",
        "description": "\n".join(lines),
        "color": 0x2563EB,
        "image": {"url": cover},
    }]
    embeds.extend({"image": {"url": image}} for image in steam_screenshots(details, cover))
    send_payload(url, {"embeds": embeds})


def main():
    url = webhook_url()
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    baseline = state.get("section") != SECTION
    seen = {} if baseline else state["seen"]
    shelves = {cc: sale_cards(cc) for cc in REGIONS}
    cards = {}
    for offers in shelves.values():
        for app, cover in offers.items():
            cards[app] = cards.get(app) or cover
    apps = list(dict.fromkeys([*cards, *seen]))
    by_region = {cc: live_prices(apps, cc) for cc in REGIONS}
    for cc in REGIONS:
        if not (shelves[cc].keys() & by_region[cc].keys()):
            raise ValueError(f"{cc}: no Specials price verified in the requested region")
    for app in apps:
        prices = {cc: entries[app] for cc, entries in by_region.items() if app in entries}
        if not prices:
            seen.pop(app, None)
            continue
        if not any(app in shelves[cc] for cc in prices):
            continue
        signature = {cc: [p["discount_percent"], p["final"]] for cc, p in prices.items()}
        if seen.get(app) == signature:
            continue
        if not baseline:
            send_offer(url, app, cards[app], prices)
            print(f"Lolka accepted Specials app {app}", flush=True)
        seen[app] = signature
        if not baseline:
            save(seen)
            time.sleep(1)
    save(seen)
    if baseline:
        print(f"Initialized Specials baseline: {len(seen)} offers; no old posts sent.", flush=True)


if __name__ == "__main__":
    main()
