"""Refresh VK RSS without using VK credentials."""
import hashlib
from html import escape
import json
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET
from news import blitz_news, article_image

FEED = Path("vk-news.xml")
STATE = Path("state/vk-rss.json")
ATOM = "http://www.w3.org/2005/Atom"
ET.register_namespace("atom", ATOM)
MEDIA = "http://search.yahoo.com/mrss/"
ET.register_namespace("media", MEDIA)

MAX_CHANNEL = "https://max.ru/tanksblitz"

def format_post(entry, headline, image):
    # VK can reinterpret Cyrillic in article titles after decoding the XML.
    # The body uses a separate rendering path that displays Russian correctly.
    posted = parsedate_to_datetime(entry.findtext("pubDate")).astimezone(ZoneInfo("Europe/Moscow"))
    entry.find("title").text = f"Tanks Blitz | {posted:%d.%m.%Y %H:%M}"
    image_html = ""
    image_path = urlsplit(image or "").path.lower()
    if image and "smile" not in image_path and "sticker" not in image_path:
        image_html = f'<p><img src="{escape(image, quote=True)}" alt="Tanks Blitz"/></p>'
    for tag in ("content", "thumbnail"):
        element = entry.find(f"{{{MEDIA}}}{tag}")
        if image_html:
            if element is None:
                element = ET.SubElement(entry, f"{{{MEDIA}}}{tag}")
            element.set("url", image)
            if tag == "content":
                element.set("medium", "image")
        elif element is not None:
            entry.remove(element)
    url = escape(entry.findtext("link"), quote=True)
    entry.find("description").text = (
        f'<p>{escape(headline)}</p>{image_html}'
        f'<p>Официальный источник Tanks Blitz в MAX: <a href="{url}">{url}</a></p>'
    )

def main():
    root = ET.parse(FEED)
    channel = root.getroot().find("channel")
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    if not isinstance(state, dict):
        raise ValueError("Invalid RSS history")
    changed = False
    failed = False
    # VK is intentionally Blitz-only; keep Steam delivery to Lolka independent.
    for entry in channel.findall("item"):
        if not (entry.findtext("link") or "").startswith(MAX_CHANNEL + "/"):
            channel.remove(entry)
            changed = True
        elif (entry.findtext("title") or "").startswith("Tanks Blitz — "):
            headline = entry.findtext("title").removeprefix("Tanks Blitz — ")
            media = entry.find(f"{{{MEDIA}}}content")
            format_post(entry, headline, media.get("url") if media is not None else None)
            changed = True
    channel_link = channel.find("link")
    if channel_link.text != MAX_CHANNEL:
        channel_link.text = MAX_CHANNEL
        changed = True
    description = channel.find("description")
    if description is not None and description.text != "Новости из официального канала Tanks Blitz в MAX для сообщества MirzaPROGames.":
        description.text = "Новости из официального канала Tanks Blitz в MAX для сообщества MirzaPROGames."
        changed = True
    now = format_datetime(datetime.now(timezone.utc), usegmt=True)
    for source, name, reader in [
        ("blitz_max", "Tanks Blitz", blitz_news),
    ]:
        try:
            collected = reader()
            items = list({x["id"]: x for x in collected}.values())
            if not items:
                raise ValueError("Empty source")
        except Exception as exc:
            print(f"{name}: source failed ({type(exc).__name__})")
            failed = True
            continue
        if source not in state:
            state[source] = sorted(set(state.get(source, [])) | {x["id"] for x in items})
            changed = True
            print(f"{name}: expanded baseline saved; no old posts added")
            continue
        seen = set(state[source])
        new = [x for x in reversed(items) if x["id"] not in seen]
        for item in new:
            entry = ET.Element("item")
            ET.SubElement(entry, "title")
            ET.SubElement(entry, "link").text = item["url"]
            ET.SubElement(entry, "guid", {"isPermaLink": "false"}).text = hashlib.sha256(item["id"].encode()).hexdigest()
            ET.SubElement(entry, "description")
            ET.SubElement(entry, "pubDate").text = now
            format_post(entry, item["title"], article_image(item))
            pos = next((i for i, child in enumerate(channel) if child.tag == "item"), len(channel))
            channel.insert(pos, entry)
            seen.add(item["id"])
        if new:
            state[source] = sorted(seen)
            changed = True
        print(f"{name}: {len(new)} new entries")
    if changed:
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        entries = channel.findall("item")
        if any(not (x.findtext("guid") or "").startswith("mirzaprogames-rss-") for x in entries):
            for entry in entries:
                if (entry.findtext("guid") or "").startswith("mirzaprogames-rss-"):
                    channel.remove(entry)
        for entry in channel.findall("item")[100:]:
            channel.remove(entry)
    # VK's RSS article importer may interpret UTF-8 title bytes as Windows-1251.
    # XML numeric character references preserve the text even through that decoding.
    if changed or not FEED.read_bytes().isascii():
        ET.indent(root, space="  ")
        data = ET.tostring(root.getroot(), encoding="us-ascii", xml_declaration=True)
        FEED.write_bytes(data.replace(b"encoding='us-ascii'", b"encoding='utf-8'", 1))
    if failed:
        print("At least one source failed; successful updates are retained.")
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
