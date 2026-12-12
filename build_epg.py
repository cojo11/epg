#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Automatischer Kompakt-EPG-Builder (XMLTV -> 7-Spalten-TSV.GZ pro Land).
Erzeugt schlanke, vorverarbeitete EPG-Pakete (3-Tage-Fenster) für sofortiges
Einlesen (< 2 Sek.) ohne XML-/Datums-Parsing auf TV, FireStick oder Receiver.
"""

import calendar
import gzip
import io
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

WINDOW_PAST_MS = 2 * 3600 * 1000
WINDOW_FUTURE_MS = 3 * 24 * 3600 * 1000
MAX_SLOTS_PER_CHANNEL = 36
MAX_DESC_LEN = 420

FEEDS = {
    "de": [
        ("https://epgshare01.online/epgshare01/epg_ripper_DE1.xml.gz", "DE", False),
        ("https://github.com/matthuisman/i.mjh.nz/raw/master/SamsungTVPlus/de.xml.gz", "DE", False),
        ("https://github.com/matthuisman/i.mjh.nz/raw/master/PlutoTV/de.xml.gz", "DE", False),
        ("https://epgshare01.online/epgshare01/epg_ripper_RAKUTEN1.xml.gz", "DE", True),
    ],
    "at": [
        ("https://epgshare01.online/epgshare01/epg_ripper_AT1.xml.gz", "AT", False),
    ],
    "ch": [
        ("https://epgshare01.online/epgshare01/epg_ripper_CH1.xml.gz", "CH", False),
    ],
    "nl": [
        ("https://epgshare01.online/epgshare01/epg_ripper_NL1.xml.gz", "NL", False),
    ],
    "be": [
        ("https://epgshare01.online/epgshare01/epg_ripper_BE2.xml.gz", "BE", False),
    ],
    "tr": [
        ("https://epgshare01.online/epgshare01/epg_ripper_TR1.xml.gz", "TR", False),
        ("https://epgshare01.online/epgshare01/epg_ripper_TR3.xml.gz", "TR", False),
    ],
}

PAREN_RE = re.compile(r"\([^)]*\)")
NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
NOISE_WORDS_RE = re.compile(
    r"\b(sd|hd|fhd|uhd|4k|hevc|h265|raw|vip|backup|de|at|ch|au|sui|sw|nl|be|tr|austria|schweiz|suisse|swiss)\b"
)
FAST_SUFFIX_RE = re.compile(
    r"(?i)\s*(?:-\s*rakuten\s*tv|powered\s+by\s+myspass|x\s+pluto\s*tv)\s*$"
)
WS_RE = re.compile(r"\s+")


def normal_name(raw: str) -> str:
    if not raw:
        return ""
    s = FAST_SUFFIX_RE.sub("", raw.strip())
    s = (
        s.replace("İ", "i")
        .replace("ı", "i")
        .lower()
        .replace("ğ", "g")
        .replace("ş", "s")
        .replace("ç", "c")
        .replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("ß", "ss")
        .replace("+", " plus ")
        .replace("&", " und ")
    )
    s = PAREN_RE.sub(" ", s)
    s = NON_ALNUM_RE.sub(" ", s)
    s = NOISE_WORDS_RE.sub(" ", s)
    return WS_RE.sub(" ", s).strip()


def cid_cc(cid: str, default_cc: str, force_cc: bool = False) -> str:
    if force_cc or not cid:
        return default_cc
    c = cid.strip().lower()
    for tld, code in ((".at", "AT"), (".ch", "CH"), (".nl", "NL"), (".be", "BE"), (".tr", "TR"), (".de", "DE")):
        if c.endswith(tld):
            return code
    dot = c.rfind(".")
    if 0 <= dot < len(c) - 1:
        suf = c[dot + 1 :]
        if len(suf) == 2 and suf.isalpha():
            return suf.upper()
    return default_cc


def parse_xmltv_ts_ms(ts: str) -> int:
    if not ts or len(ts) < 14:
        return 0
    try:
        y = int(ts[0:4])
        m = int(ts[4:6])
        d = int(ts[6:8])
        hh = int(ts[8:10])
        mm = int(ts[10:12])
        ss = int(ts[12:14])
        sec = calendar.timegm((y, m, d, hh, mm, ss, 0, 0, 0))
        rest = ts[14:].strip()
        if len(rest) >= 5 and (rest[0] == "+" or rest[0] == "-"):
            sign = 1 if rest[0] == "+" else -1
            off_h = int(rest[1:3])
            off_m = int(rest[3:5])
            sec -= sign * (off_h * 3600 + off_m * 60)
        return sec * 1000
    except Exception:
        return 0


def clean_text(t: str, max_len: int = 0) -> str:
    if not t:
        return ""
    s = WS_RE.sub(" ", t.replace("\t", " ").replace("\r", " ").replace("\n", " ")).strip()
    if max_len > 0 and len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def open_xml_stream(url: str):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) EpgBuilder/1.0",
            "Accept-Encoding": "identity",
        },
    )
    resp = urllib.request.urlopen(req, timeout=90)
    raw = resp.read()
    resp.close()
    if len(raw) >= 2 and raw[0] == 0x1F and raw[1] == 0x8B:
        return gzip.GzipFile(fileobj=io.BytesIO(raw))
    return io.BytesIO(raw)


def process_country(country: str, feed_defs: list, out_dir: str, now_ms: int) -> dict:
    min_end_ms = now_ms - WINDOW_PAST_MS
    max_start_ms = now_ms + WINDOW_FUTURE_MS

    # owner_by_cc_key: "DE|sky cinema premiere" -> first feed's channel_id
    owner_by_cc_key = {}
    # slots_by_id: (cc, norm_key, cid_lower) -> list of (start_ms, end_ms, title, desc)
    slots_map = {}

    for url, feed_cc, only_de_prefix in feed_defs:
        short_name = url.rsplit("/", 1)[-1]
        print(f"[{country.upper()}] Lade {short_name} ...", flush=True)
        try:
            stream = open_xml_stream(url)
        except Exception as exc:
            print(f"[{country.upper()}] WARN: {short_name} fehlgeschlagen: {exc}", flush=True)
            continue

        ch_names = {}
        ch_cc = {}
        allowed_ids = set()
        prog_kept = 0

        try:
            context = ET.iterparse(stream, events=("end",))
            for _, elem in context:
                tag = elem.tag
                if tag == "channel":
                    cid = (elem.attrib.get("id") or "").strip()
                    if cid:
                        disp_names = [
                            (dn.text or "").strip()
                            for dn in elem.findall("display-name")
                            if (dn.text or "").strip()
                        ]
                        if only_de_prefix:
                            is_de = cid.upper().startswith("DE:") or any(
                                d.upper().startswith("DE:") or d.upper().startswith("DE ") for d in disp_names
                            )
                            if not is_de:
                                elem.clear()
                                continue
                        primary_raw = disp_names[0] if disp_names else cid
                        # Bevorzuge deutschsprachigen display-name, falls vorhanden
                        for dn in elem.findall("display-name"):
                            if (dn.attrib.get("lang") or "").lower() == "de" and (dn.text or "").strip():
                                primary_raw = dn.text.strip()
                                break
                        nkey = normal_name(primary_raw) or normal_name(cid)
                        cc = cid_cc(cid, feed_cc, force_cc=only_de_prefix)
                        if nkey:
                            cc_key = f"{cc}|{nkey}"
                            # Wenn ein höherpriorer Feed diesen Sender schon mit >= 3 Sendungen gefüllt hat, überspringen
                            prev_owner = owner_by_cc_key.get(cc_key)
                            if prev_owner is not None and prev_owner != cid.lower():
                                prev_slots = slots_map.get((cc, nkey, prev_owner))
                                if prev_slots and len(prev_slots) >= 3:
                                    elem.clear()
                                    continue
                            ch_names[cid] = nkey
                            ch_cc[cid] = cc
                            allowed_ids.add(cid)
                    elem.clear()

                elif tag == "programme":
                    cid = (elem.attrib.get("channel") or "").strip()
                    if cid in allowed_ids:
                        st = parse_xmltv_ts_ms(elem.attrib.get("start") or "")
                        en = parse_xmltv_ts_ms(elem.attrib.get("stop") or "")
                        if en > st and en > min_end_ms and st <= max_start_ms:
                            t_el = elem.find("title")
                            d_el = elem.find("desc")
                            title = clean_text(t_el.text if t_el is not None else "", 180)
                            desc = clean_text(d_el.text if d_el is not None else "", MAX_DESC_LEN)
                            if title:
                                cc = ch_cc[cid]
                                nkey = ch_names[cid]
                                cid_low = cid.lower()
                                cc_key = f"{cc}|{nkey}"
                                if cc_key not in owner_by_cc_key:
                                    owner_by_cc_key[cc_key] = cid_low
                                bucket = slots_map.setdefault((cc, nkey, cid_low), [])
                                bucket.append((st, en, title, desc))
                                prog_kept += 1
                    elem.clear()
        except Exception as exc:
            print(f"[{country.upper()}] WARN beim XML-Parsen von {short_name}: {exc}", flush=True)
        finally:
            try:
                stream.close()
            except Exception:
                pass
        print(f"[{country.upper()}] {short_name}: {prog_kept} Sendungen übernommen", flush=True)

    out_path = os.path.join(out_dir, f"epg_{country}.tsv.gz")
    total_written = 0
    total_channels = 0

    with gzip.open(out_path, "wt", encoding="utf-8", compresslevel=9) as gz:
        for (cc, nkey, cid_low), items in sorted(slots_map.items(), key=lambda x: (x[0][0], x[0][1], x[0][2])):
            if not items:
                continue
            items.sort(key=lambda s: s[0])
            dedup = []
            last_start = -1
            for s in items:
                if s[0] == last_start:
                    continue
                last_start = s[0]
                dedup.append(s)
                if len(dedup) >= MAX_SLOTS_PER_CHANNEL:
                    break
            if not dedup:
                continue
            total_channels += 1
            for st, en, title, desc in dedup:
                gz.write(f"{cc}\t{nkey}\t{cid_low}\t{st}\t{en}\t{title}\t{desc}\n")
                total_written += 1

    size_kb = round(os.path.getsize(out_path) / 1024.0, 1)
    print(
        f"[{country.upper()}] FERTIG -> {out_path} ({size_kb} KB, {total_channels} Sender, {total_written} Sendungen)",
        flush=True,
    )
    return {
        "file": f"epg_{country}.tsv.gz",
        "size_kb": size_kb,
        "channels": total_channels,
        "programmes": total_written,
    }


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else "dist"
    os.makedirs(out_dir, exist_ok=True)
    now_ms = int(time.time() * 1000)
    meta = {
        "generated_ms": now_ms,
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ms / 1000.0)),
        "countries": {},
    }
    for country, feed_defs in FEEDS.items():
        meta["countries"][country] = process_country(country, feed_defs, out_dir, now_ms)

    meta_path = os.path.join(out_dir, "meta.json")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    print(f"Alle Länder fertig: {meta_path}", flush=True)


if __name__ == "__main__":
    main()
