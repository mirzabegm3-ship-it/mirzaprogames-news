"""Refresh VK RSS without using VK credentials."""
import hashlib
from html import escape
import json
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
import xml.etree.ElementTree as ET
from news import blitz_news, steam_major_releases, article_image

FEED = Path("vk-news.xml")
STATE = Path("state/vk-rss.json")
ATOM = "http://www.w3.org/2005/Atom"
ET.register_namespace("atom", ATOM)
MEDIA = "http://search.yahoo.com/mrss/"
ET.register_namespace("media", MEDIA)

def main():
    root = ET.parse(FEED)
    channel = root.getroot().find("channel")
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    if not isinstance(state, dict):
        raise ValueError("Invalid RSS history")
    changed = False
    failed = False
    now = format_datetime(datetime.now(timezone.utc), usegmt=True)
    for source, name, reader in [
        ("blitz_max", "Tanks Blitz", blitz_news), ("steam", "Steam", steam_major_releases)
    ]:
        try:
            bootstrap = source == "steam" and not state.get("steam_major_v1")
            collected = reader()
            items = list({x["id"]: x for x in collected}.values())
            if not items:
                raise ValueError("Empty source")
        except Exception as exc:
            print(f"{name}: source failed ({type(exc).__name__})")
            failed = True
            continue
        if source not in state or bootstrap:
            state[source] = sorted(set(state.get(source, [])) | {x["id"] for x in items})
            if source == "steam":
                state["steam_major_v1"] = True
                # Remove old general Steam entries from RSS only. Do not
                # touch posts already published on VK or the Blitz entries.
                allowed = {hashlib.sha256(x["id"].encode()).hexdigest() for x in items}
                for entry in channel.findall("item"):
                    if ((entry.findtext("title") or "").startswith("Steam — ")
                            and entry.findtext("guid") not in allowed):
                        channel.remove(entry)
            changed = True
            print(f"{name}: expanded baseline saved; no old posts added")
            continue
        seen = set(state[source])
        new = [x for x in reversed(items) if x["id"] not in seen]
        # Cap each Steam refresh, leaving remaining entries unseen for later runs.
        if source == "steam":
            new = new[:3]
        for item in new:
            entry = ET.Element("item")
            ET.SubElement(entry, "title").text = f"{name} — {item['title']}"
            ET.SubElement(entry, "link").text = item["url"]
            ET.SubElement(entry, "guid", {"isPermaLink": "false"}).text = hashlib.sha256(item["id"].encode()).hexdigest()
            image = article_image(item)
            description = escape(item["title"])
            if image:
                ET.SubElement(entry, f"{{{MEDIA}}}content", {"url": image, "medium": "image"})
                description += '<br/><img src="' + escape(image, quote=True) + '" alt=""/>'
                print(f"{name}: image included")
            else:
                print(f"{name}: no original image found")
            ET.SubElement(entry, "description").text = description
            ET.SubElement(entry, "pubDate").text = now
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
