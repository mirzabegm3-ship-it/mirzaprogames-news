"""Publish only previously unseen news to Lolka; keep state in Git."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urljoin

from bs4 import BeautifulSoup, NavigableString, Tag
from news import blitz_news, steam_news, article_image, download

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def key(item):
    return hashlib.sha256(item["id"].encode("utf-8")).hexdigest()

def save_state(path, seen):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(seen), indent=2) + "\n", encoding="utf-8")
    subprocess.run(["git", "add", str(path)], check=True)
    subprocess.run(["git", "commit", "-m", f"Update {path.stem} news state"], check=True)
    subprocess.run(["git", "push", "origin", "HEAD"], check=True)

def steam_category(item):
    ident = item.get("id", "")
    if ident.startswith("steam:catalog:new_releases:"):
        return "🎮 Релиз Steam"
    if ident.startswith("steam:catalog:coming_soon:"):
        return "📅 Скоро выйдет в Steam"
    if ident.startswith("steam:catalog:specials:"):
        return "🏷️ Скидка Steam"
    if item.get("category") == "sale":
        return "🔥 Распродажа Steam"
    if item.get("category") == "game_news":
        return "📢 Анонсы и новости игр Steam"
    return "📰 Новости Steam"


def max_post_text(item):
    """Read the public individual MAX post, not the shortened channel teaser."""
    soup = BeautifulSoup(download(item["url"]), "html.parser")
    root = soup.body or soup
    for node in root.select("script, style, noscript, svg, template, [hidden], [aria-hidden='true']"):
        if node.parent is not None:
            node.decompose()
    blocks = {"div", "p", "section", "article", "main", "header", "footer", "li",
              "ul", "ol", "blockquote", "h1", "h2", "h3", "h4", "pre", "button"}

    def render(node):
        if isinstance(node, NavigableString):
            return re.sub(r"\s+", " ", str(node))
        if not isinstance(node, Tag):
            return ""
        if node.name == "br":
            return "\n"
        if node.name == "img":
            return ""
        value = "".join(render(child) for child in node.children)
        if node.name == "a" and value.strip():
            href = urljoin(item["url"], node.get("href", ""))
            if (urlsplit(href).scheme in ("https", "http")
                    and urlsplit(href).hostname not in ("max.ru", "www.max.ru")
                    and href not in value):
                value += f" ({href})"
        return "\n" + value + "\n" if node.name in blocks else value

    rendered = render(root)
    stamp = re.search(
        r"\b\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
        r"\s+\d{4}\s*,\s*\d{1,2}:\d{2}\b", rendered, re.IGNORECASE)
    if not stamp:
        raise ValueError("MAX post date not found")
    tail = rendered[stamp.end():]
    end = re.search(r"(?:Перейти к посту|Если у\s*вас установлено приложение|Другие публикации канала)", tail)
    if not end:
        raise ValueError("MAX post boundary not found")
    body = tail[:end.start()]
    body = "\n".join(line.strip() for line in body.splitlines())
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if not body:
        raise ValueError("MAX full post text is empty")
    return body


def split_blitz_text(text, limit=1500):
    """Preserve long posts by sending consecutive parts instead of truncating."""
    chunks = []
    while len(text) > limit:
        end = text.rfind("\n", 0, limit + 1)
        if end < limit // 2:
            end = text.rfind(" ", 0, limit + 1)
        if end <= 0:
            end = limit
        chunks.append(text[:end])
        text = text[end:].lstrip("\n ")
    if text:
        chunks.append(text)
    return chunks


def publish(url, name, item):
    title = item["title"].replace("@", "@\u200b")
    heading = (steam_category(item) if name == "Steam" else
               "🏷️ Скидки Steam" if name == "Скидки Steam" else f"📰 {name}")
    content = f"{heading}\n{title}\n{item['url']}"
    if name in ("Steam", "Скидки Steam"):
        content = f"━━━━━━━━━━━━━━━━━━━━\n{heading}\n{title}\n\n🔗 {item['url']}"
    contents = [content]
    if name == "Tanks Blitz":
        body = item["full_text"].replace("@", "@\u200b")
        chunks = split_blitz_text(body)
        contents = [f"━━━━━━━━━━━━━━━━━━━━\n📰 Tanks Blitz · MAX"
                    + (f" · {i}/{len(chunks)}" if len(chunks) > 1 else "")
                    + f"\n\n{chunk}\n\n🔗 {item['url']}"
                    for i, chunk in enumerate(chunks, 1)]
    payload = {"content": contents[0]}
    image = article_image(item)
    if image and urlsplit(image).scheme == "https":
        payload["embeds"] = [{"image": {"url": image}}]
        print(f"{name}: original image included in request.")
    else:
        print(f"{name}: no original image found; sending source link.")
    send_payload(url, payload)
    for content in contents[1:]:
        send_payload(url, {"content": content})


def send_payload(url, payload):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json",
        "User-Agent": "MirzaPROGames-News/1.0",
    }, method="POST")
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=25) as response:
            if response.status not in (200, 204):
                raise SystemExit(f"Unexpected HTTP status: {response.status}")
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"Lolka HTTP {exc.code}") from None
    except Exception:
        raise SystemExit("Lolka connection failed") from None

def webhook_url():
    url = os.environ.get("WEBHOOK_URL", "").strip()
    try:
        parts = urlsplit(url)
        valid = (parts.scheme == "https" and parts.netloc == "lolka.app"
                 and parts.path.startswith("/api/webhooks/")
                 and len(parts.path.strip("/").split("/")) == 4
                 and not parts.query and not parts.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise SystemExit("Missing or invalid Lolka webhook secret.")
    return url

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=["blitz", "steam"], required=True)
    args = parser.parse_args()
    name, reader = {"blitz": ("Tanks Blitz", blitz_news), "steam": ("Steam", steam_news)}[args.source]
    url = webhook_url()
    path = Path("state") / (("blitz-max" if args.source == "blitz" else args.source) + ".json")
    marker = hashlib.sha256(b"steam-expanded-baseline-v1").hexdigest()
    exists = path.exists()
    previous = json.loads(path.read_text(encoding="utf-8")) if exists else []
    if not isinstance(previous, list) or not all(isinstance(x, str) and len(x) == 64 for x in previous):
        raise SystemExit("Invalid state file; refusing to publish.")
    seen = set(previous)
    bootstrap = args.source == "steam" and marker not in seen
    collected = steam_news(strict=bootstrap) if args.source == "steam" else reader()
    if args.source == "steam":
        # Regional discounts already have a dedicated Lolka workflow.
        collected = [x for x in collected if not x["id"].startswith("steam:catalog:specials:")]
    items = list({key(item): item for item in collected}.items())
    if not items:
        raise SystemExit("No news returned; state unchanged.")
    if not exists or bootstrap:
        seen.update(ident for ident, _ in items)
        if args.source == "steam":
            seen.add(marker)
        save_state(path, seen)
        print(f"{name}: initialized expanded baseline; no old news published.")
        return
    pending = [(ident, item) for ident, item in reversed(items) if ident not in seen]
    print(f"{name}: {len(pending)} unseen news items.")
    for ident, item in pending[:5]:
        if args.source == "blitz":
            try:
                item["full_text"] = max_post_text(item)
            except Exception as exc:
                print(f"MAX full text unavailable ({type(exc).__name__}); will retry this post.")
                continue
        publish(url, name, item)
        seen.add(ident)
        save_state(path, seen)
        print(f"{name}: published and recorded one item.")

if __name__ == "__main__":
    main()
