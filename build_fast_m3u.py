#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Automatischer FAST-TV Playlist-Builder & Stream-Health-Checker (alle 6 Std.).
Erzeugt bereinigte, geprüfte M3U-Listen (nur erreichbare HTTP-200 HLS-Streams ohne DRM):
- tcl_de.m3u      (TCL Channel / TCL TV+ · Deutschland & International)
- rakuten_de.m3u  (Rakuten TV Deutschland nach Kategorien)
- lg_de.m3u       (LG Channels Deutschland nach Kategorien)
- fast_de.m3u     (Komplettpaket für LineaIPTV Server 2: TCL DE, Rakuten DE, LG DE, Samsung DE, Pluto DE, TCL TV+ Int.)
"""

import concurrent.futures
import html
import json
import os
import re
import sys
import time
import urllib.request
import uuid

EPG_DE_URL = "https://raw.githubusercontent.com/cojo11/epg/data/epg_de.tsv.gz"

TCL_URLS = [
    "https://www.apsattv.com/tcl.m3u",
    "https://www.apsattv.com/tclplus.m3u",
]
RAKUTEN_DE_URL = "https://www.apsattv.com/rakuten_de.m3u"
LG_DE_URL = "https://www.apsattv.com/delg.m3u"
SAMSUNG_DE_URL = "https://raw.githubusercontent.com/BuddyChewChew/app-m3u-generator/main/playlists/samsungtvplus_de.m3u"
PLUTO_DE_URL = "https://raw.githubusercontent.com/BuddyChewChew/app-m3u-generator/main/playlists/plutotv_de.m3u"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)\s*=\s*"([^"]*)"')
MACRO_RE = re.compile(r"\[[A-Za-z0-9_.-]+\]")
STATIC_DID = "7b8e4c12-9a3f-4d61-b821-5c90e2f14a77"


def fetch_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def sanitize_url(raw_url: str) -> str:
    u = (raw_url or "").strip()
    if not u:
        return ""
    low = u.lower()
    if "cmaf_drm" in low or "/drm/" in low or "_drm_" in low:
        return ""
    repl = {
        "[LMT]": "0",
        "[DNS]": "0",
        "[DNT]": "0",
        "[GDPR]": "0",
        "[CONSENT]": "",
        "[US_PRIVACY]": "1---",
        "[DEVICE_ID]": STATIC_DID,
        "[IFA]": STATIC_DID,
        "[APP_BUNDLE]": "com.smarttv.live",
        "[APP_NAME]": "SmartTV",
        "[PAGE_URL]": "",
        "[CACHEBUSTER]": "1048576",
    }
    for k, v in repl.items():
        if k in u:
            u = u.replace(k, v)
    u = MACRO_RE.sub("", u)
    u = u.replace(" ", "%20")
    return u


def parse_raw_m3u(text: str):
    items = []
    cur = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            attrs = dict(ATTR_RE.findall(line))
            comma = line.rfind(",")
            disp = line[comma + 1 :].strip() if comma >= 0 else ""
            disp = html.unescape(disp or attrs.get("tvg-name", "").strip() or "Sender")
            cur = {
                "name": disp,
                "tvg_id": attrs.get("tvg-id", "").strip(),
                "tvg_name": html.unescape(attrs.get("tvg-name", "").strip()),
                "logo": attrs.get("tvg-logo", "").strip(),
                "group": html.unescape(attrs.get("group-title", "").strip()),
                "chno": attrs.get("tvg-chno", "").strip() or attrs.get("channel-number", "").strip(),
                "url": "",
            }
        elif not line.startswith("#") and cur is not None:
            u = sanitize_url(line)
            if u:
                cur["url"] = u
                items.append(cur)
            cur = None
    return items


def probe_hls(item: dict) -> bool:
    u = item.get("url") or ""
    if not u:
        return False
    try:
        req = urllib.request.Request(u, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=6) as resp:
            code = resp.getcode() or 200
            if code >= 400:
                return False
            chunk = resp.read(8192).decode("utf-8", "replace")
            if "#EXTM3U" not in chunk:
                return False
            up = chunk.upper()
            if "SAMPLE-AES" in up or "URN:UUID:" in up or "KEYFORMAT=\"COM.WIDEVINE" in up:
                return False
            return True
    except Exception:
        return False


def filter_live_items(items: list, label: str) -> list:
    if not items:
        return []
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as ex:
        flags = list(ex.map(probe_hls, items))
    alive = [it for it, ok in zip(items, flags) if ok]
    dt = time.time() - t0
    print(f"[{label}] Health-Check: {len(alive)}/{len(items)} Streams live ({dt:.1f}s)", flush=True)
    return alive


def clean_tcl_name(name: str) -> str:
    s = re.sub(r"(?i)\s*\.de\b", "", name)
    s = re.sub(r"(?i)\s*-?\s*tcl\s*(\(geo\))?\s*$", "", s)
    s = re.sub(r"(?i)\s*\(geo\)\s*$", "", s)
    s = re.sub(r"(?i)\s+german\s*$", "", s)
    return re.sub(r"\s+", " ", s).strip() or name.strip()


def classify_lg_group(num: int, name: str) -> str:
    low = name.lower()
    if any(k in low for k in ("crime", "krimi", "cops", "fbi", "autops", "medical", "forensic", "narcos")):
        return "Crime & Thriller"
    if any(k in low for k in ("film", "movie", "cinema", "kino", "defa", "grjngo", "artflix", "rakuten", "thriller", "action", "drama", "romance")):
        return "Filme & Serien"
    if any(k in low for k in ("comedy", "lustig", "fun", "fail", "myspass", "stromberg", "laugh")):
        return "Comedy & Shows"
    if any(k in low for k in ("doku", "docu", "history", "nature", "terra", "tier", "wild", "wissen", "moconomy", "travel", "welt", "space")):
        return "Doku & Wissen"
    if any(k in low for k in ("sport", "dazn", "motor", "auto", "fight", "golf", "tennis", "billiard", "poker", "red bull")):
        return "Sport"
    if any(k in low for k in ("musik", "music", "deluxe", "schlager", "rock", "pop", "club", "qwest", "stingray", "konzert")):
        return "Musik"
    if any(k in low for k in ("news", "nachrichten", "euronews", "bloomberg", "cnn", "france 24", "africanews")):
        return "Nachrichten"
    if any(k in low for k in ("kids", "kinder", "toon", "anime", "nick", "bibi", "familie")):
        return "Kinder & Familie"
    if 100 <= num < 350:
        return "Filme & Serien"
    return "Unterhaltung"


def build_tcl():
    raw_all = []
    for u in TCL_URLS:
        try:
            raw_all.extend(parse_raw_m3u(fetch_text(u)))
        except Exception as exc:
            print(f"[TCL] WARN {u}: {exc}", flush=True)

    de_candidates = []
    int_candidates = []
    seen_urls = set()
    for it in raw_all:
        nm_low = it["name"].lower()
        u_low = it["url"].lower()
        if " alt " in nm_low or nm_low.endswith(" alt -tcl"):
            continue
        # Nur DE und allgemeine/internationale Kanäle behalten (keine .FR/.ES/.IT/.BR/.AU/.MX Lokalfeeds)
        if re.search(r"\.(fr|es|it|br|au|nz|mx|in|kr|jp)\b", nm_low):
            continue
        if it["url"] in seen_urls:
            continue
        seen_urls.add(it["url"])
        is_de = (
            ".de" in nm_low
            or "-de." in u_low
            or "_de" in u_low
            or "/de/" in u_low
            or "german" in nm_low
            or "deutsch" in nm_low
        )
        cleaned = dict(it)
        cleaned["name"] = clean_tcl_name(it["name"])
        cleaned["group"] = "Deutschland" if is_de else "TCL TV+ International"
        if is_de:
            de_candidates.append(cleaned)
        else:
            int_candidates.append(cleaned)

    de_live = filter_live_items(de_candidates, "TCL-DE")
    # Für International maximal die ersten 180 Kandidaten prüfen -> ~100-120 schnelle Film/Crime/Doku-Sender
    int_live = filter_live_items(int_candidates[:180], "TCL-INT")

    dedup = []
    seen_names = set()
    for it in de_live + int_live:
        key = (it["group"], it["name"].lower())
        if key in seen_names:
            continue
        seen_names.add(key)
        dedup.append(it)
    return dedup


def build_rakuten_de():
    try:
        items = parse_raw_m3u(fetch_text(RAKUTEN_DE_URL))
    except Exception as exc:
        print(f"[RAKUTEN] WARN: {exc}", flush=True)
        return []
    out = []
    seen = set()
    for it in items:
        if it["url"] in seen:
            continue
        seen.add(it["url"])
        c = dict(it)
        nm = re.sub(r"(?i)\s*-\s*rakuten\s*tv\s*$", "", c["name"]).strip() or c["name"]
        c["name"] = nm
        c["group"] = c["group"] or "Unterhaltung"
        out.append(c)
    return filter_live_items(out, "RAKUTEN-DE")


def build_lg_de():
    try:
        items = parse_raw_m3u(fetch_text(LG_DE_URL))
    except Exception as exc:
        print(f"[LG-DE] WARN: {exc}", flush=True)
        return []
    out = []
    seen = set()
    for it in items:
        if it["url"] in seen:
            continue
        seen.add(it["url"])
        c = dict(it)
        raw_nm = c["name"].strip()
        num = 0
        m = re.match(r"^(\d{2,4})\s+(.+)$", raw_nm)
        if m:
            num = int(m.group(1))
            raw_nm = m.group(2).strip()
        raw_nm = raw_nm.replace(" | ", " · ")
        raw_nm = re.sub(r"\s+DE$", "", raw_nm).strip()
        c["name"] = raw_nm
        c["group"] = c["group"] or classify_lg_group(num, raw_nm)
        out.append(c)
    return filter_live_items(out, "LG-DE")


def build_samsung_and_pluto():
    sams, pluto = [], []
    try:
        for it in parse_raw_m3u(fetch_text(SAMSUNG_DE_URL)):
            c = dict(it)
            c["name"] = re.sub(r"(?i)\s*-\s*rakuten\s*tv\s*$", "", c["name"]).strip() or c["name"]
            c["group"] = "DE - Samsung TV Plus"
            sams.append(c)
    except Exception as exc:
        print(f"[SAMSUNG-DE] WARN: {exc}", flush=True)
    try:
        for it in parse_raw_m3u(fetch_text(PLUTO_DE_URL)):
            c = dict(it)
            c["group"] = "DE - Pluto TV"
            pluto.append(c)
    except Exception as exc:
        print(f"[PLUTO-DE] WARN: {exc}", flush=True)
    return sams, pluto


def write_m3u(path: str, items: list, group_override: str = None):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f'#EXTM3U url-tvg="{EPG_DE_URL}" x-tvg-url="{EPG_DE_URL}"\n')
        for it in items:
            grp = group_override or it.get("group") or "Allgemein"
            tid = (it.get("tvg_id") or "").replace('"', "")
            tnm = (it.get("tvg_name") or it["name"]).replace('"', "")
            logo = (it.get("logo") or "").replace('"', "")
            disp = it["name"].replace("\n", " ").strip()
            f.write(
                f'#EXTINF:-1 tvg-id="{tid}" tvg-name="{tnm}" tvg-logo="{logo}" group-title="{grp}",{disp}\n'
                f'{it["url"]}\n'
            )


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else "dist"
    os.makedirs(out_dir, exist_ok=True)

    tcl_items = build_tcl()
    rak_items = build_rakuten_de()
    lg_items = build_lg_de()
    sams_items, pluto_items = build_samsung_and_pluto()

    write_m3u(os.path.join(out_dir, "tcl_de.m3u"), tcl_items)
    write_m3u(os.path.join(out_dir, "rakuten_de.m3u"), rak_items)
    write_m3u(os.path.join(out_dir, "lg_de.m3u"), lg_items)

    # Kombiniertes Gratis-Live-TV-Paket für LineaIPTV (Server 2)
    combined = []
    for it in tcl_items:
        if it["group"] == "Deutschland":
            c = dict(it)
            c["group"] = "DE - TCL Channel"
            combined.append(c)
    for it in rak_items:
        c = dict(it)
        c["group"] = "DE - Rakuten TV"
        combined.append(c)
    for it in lg_items:
        c = dict(it)
        c["group"] = "DE - LG Channels"
        combined.append(c)
    combined.extend(sams_items)
    combined.extend(pluto_items)
    for it in tcl_items:
        if it["group"] != "Deutschland":
            c = dict(it)
            c["group"] = "DE - TCL TV+ International"
            combined.append(c)

    write_m3u(os.path.join(out_dir, "fast_de.m3u"), combined)

    fast_meta = {
        "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tcl_total": len(tcl_items),
        "tcl_de": sum(1 for x in tcl_items if x["group"] == "Deutschland"),
        "rakuten_de": len(rak_items),
        "lg_de": len(lg_items),
        "samsung_de": len(sams_items),
        "pluto_de": len(pluto_items),
        "combined_total": len(combined),
    }
    with open(os.path.join(out_dir, "fast_meta.json"), "w", encoding="utf-8") as f:
        json.dump(fast_meta, f, indent=2, ensure_ascii=False)
    print("FAST-TV M3Us fertig:", json.dumps(fast_meta, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
