"""MirzaPROGames news integration: test mode, no external publication."""
import json
import os
import urllib.request
import xml.etree.ElementTree as ET

def read_feed(url):
    request = urllib.request.Request(url, headers={"User-Agent": "MirzaPROGames-News/1.0"})
    with urllib.request.urlopen(request, timeout=25) as response:
        root = ET.fromstring(response.read(2_000_001))
    return [
        {"title": item.findtext("title", ""), "url": item.findtext("link", "")}
        for item in root.findall("./channel/item")
        if item.findtext("title") and item.findtext("link")
    ]

def main():
    sources = {
        "Tanks Blitz": os.environ.get("TANKS_BLITZ_FEED_URL", ""),
        "Steam": os.environ.get("STEAM_FEED_URL", ""),
    }
    for name, url in sources.items():
        if not url:
            print(f"{name}: source not configured")
            continue
        if not url.startswith("https://"):
            raise ValueError("Feed must use HTTPS")
        items = read_feed(url)
        print(json.dumps({"source": name, "items": items[:5]}, ensure_ascii=False))
    print("Dry run only: VK and Lolka publishing disabled.")

if __name__ == "__main__":
    main()
