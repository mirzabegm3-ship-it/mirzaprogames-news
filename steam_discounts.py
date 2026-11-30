"""Find new Steam game discounts in Russia and Kazakhstan for the Lolka Steam channel."""
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from bs4 import BeautifulSoup

from news import download, regional_status
from publish_lolka import publish, webhook_url

REGIONS = {"ru": ("Россия", "RUB"), "kz": ("Казахстан", "KZT")}
PAGE_SIZE = 100
PAGES_PER_REGION = 120
SEND_BATCH = 40
STATE = Path(".discount-state/discounts.json")
STORE = "https://store.steampowered.com"
EXAMPLE = "1174180"


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {
        "regions": {cc: {"cursor": 0, "ready": False, "seen": [], "missing": [], "offers": {}}
                    for cc in REGIONS},
        "queue": {}, "sent": {}, "started": False,
    }


def save(state):
    raw = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(raw, encoding="utf-8")
    tmp.replace(STATE)


def search_page(cc, start, term=None):
    query = {"cc": cc, "l": "russian", "specials": 1, "category1": 998, "infinite": 1,
             "start": start, "count": PAGE_SIZE, "sort_by": "Name_ASC"}
    if term:
        query["term"] = term
    data = json.loads(download(f"{STORE}/search/results/?" + urlencode(query)))
    if not data.get("success") or int(data["start"]) != start:
        raise ValueError(f"{cc}: Steam returned an incomplete search response")
    total = int(data["total_count"])
    rows = BeautifulSoup(data["results_html"], "html.parser").select("a.search_result_row")
    if not rows and start < total:
        raise ValueError(f"{cc}: Steam search returned an empty page at {start}")
    offers = {}
    for row in rows:
        key = re.fullmatch(r"App_(\d+)", row.get("data-ds-itemkey", ""))
        block = row.select_one(".discount_block[data-discount][data-price-final]")
        if not key or block is None:
            continue
        percent = int(block["data-discount"])
        if not 0 < percent <= 100:
            continue
        title = row.select_one(".title")
        cover = row.select_one(".search_capsule img[src]")
        if not title or not cover or urlsplit(cover["src"]).scheme != "https":
            raise ValueError(f"{cc}: incomplete Steam sale card for {key[1]}")
        offers[key[1]] = (percent, int(block["data-price-final"]), title.get_text(strip=True), cover["src"])
    return total, len(rows), offers


def scan(cc, state):
    region = state["regions"][cc]
    seen = set(region["seen"])
    try:
        for _ in range(PAGES_PER_REGION):
            start = region["cursor"]
            total, count, offers = search_page(cc, start)
            if total <= 0 or (start == 0 and not offers):
                raise ValueError(f"{cc}: search contained no discounted games")
            for app, (percent, amount, title, cover) in offers.items():
                current = [percent, amount]
                if region["ready"] and region["offers"].get(app) != current:
                    state["queue"][app] = [title, cover]
                region["offers"][app] = current
                seen.add(app)
            region["cursor"] += count
            if region["cursor"] >= total:
                # A moving search result can shift one title across a page boundary.
                missing = region["offers"].keys() - seen
                for app in missing.intersection(region["missing"]):
                    del region["offers"][app]
                    if app in state["sent"]:
                        state["sent"][app].pop(cc, None)
                        if not state["sent"][app]:
                            del state["sent"][app]
                region.update(ready=True, cursor=0, missing=sorted(missing & region["offers"].keys()))
                print(f"{cc}: completed scan of {len(seen)} discounted games", flush=True)
                seen.clear()
                break
            time.sleep(1)
    finally:
        region["seen"] = sorted(seen)
        save(state)


def live_prices(apps, cc):
    query = urlencode({"appids": ",".join(apps), "filters": "price_overview", "cc": cc, "l": "russian"})
    data = json.loads(download(f"{STORE}/api/appdetails?" + query))
    if not isinstance(data, dict) or set(data) != set(apps):
        raise ValueError(f"{cc}: incomplete Steam price response")
    result = {}
    for app, record in data.items():
        details = record.get("data") or {}
        price = details.get("price_overview") if isinstance(details, dict) else None
        if price and price["currency"] == REGIONS[cc][1] and 0 < price["discount_percent"] <= 100:
            result[app] = price
    return result


def send_pending(state, url):
    apps = list(state["queue"])[:SEND_BATCH]
    if not apps:
        return
    by_region = {cc: live_prices(apps, cc) for cc in REGIONS}
    for app in apps:
        title, cover = state["queue"][app]
        prices = {cc: results[app] for cc, results in by_region.items() if app in results}
        signature = {cc: [p["discount_percent"], p["final"]] for cc, p in prices.items()}
        if prices and signature != state["sent"].get(app):
            lines = [title]
            for cc in REGIONS:
                if cc not in prices:
                    lines.append(f"{REGIONS[cc][0]}: {regional_status(int(app), cc)}")
                    continue
                p = prices[cc]
                original = p["initial_formatted"]
                final = p["final_formatted"] or ("Бесплатно" if p["final"] == 0 else "")
                lines.append(f'{REGIONS[cc][0]}: −{p["discount_percent"]}% · {original} → {final}')
            # A single-region link opens that storefront; otherwise use the reader's own store.
            query = "?l=russian" if len(prices) > 1 else "?cc=" + next(iter(prices)) + "&l=russian"
            item = {"title": "\n".join(lines), "url": f"{STORE}/app/{app}/{query}", "image": cover}
            publish(url, "Скидки Steam", item)
            print(f"Lolka accepted Steam app {app}: {signature}", flush=True)
            state["sent"][app] = signature
        if not prices:
            state["sent"].pop(app, None)
        del state["queue"][app]
        save(state)
        time.sleep(1)


def main():
    url = webhook_url()
    state = load_state()
    if not state["started"]:
        # Start with the requested example only when Steam actually lists the deal.
        for cc in REGIONS:
            _, _, offers = search_page(cc, 0, "Red Dead Redemption 2")
            if EXAMPLE in offers:
                state["queue"][EXAMPLE] = list(offers[EXAMPLE][2:])
                break
        state["started"] = True
        save(state)
    send_pending(state, url)
    failed = False
    for cc in REGIONS:
        try:
            scan(cc, state)
        except Exception as exc:
            print(f"{cc}: scan paused at {state['regions'][cc]['cursor']}: {type(exc).__name__}: {exc}", flush=True)
            failed = True
    send_pending(state, url)
    print(f"Pending discounted games: {len(state['queue'])}", flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
