#!/usr/bin/env python3
"""Builds ClearPage's Safari content blocker lists.

    python3 Tools/build_rules.py            # download upstream lists, convert, merge
    python3 Tools/build_rules.py --offline  # only ClearPage's own lists (Rules/sources)

Each category = ClearPage's own list (Rules/sources/<category>.txt) + public
filter lists in Adblock Plus syntax, converted to WebKit content blocker JSON:

    ads         EasyList
    privacy     EasyPrivacy
    annoyances  Fanboy's Annoyance List (includes the EasyList Cookie List)

Output:
    Rules/build/<category>.json   bundled in the app
    Rules/dist/                   upload to the update server (see Rules/README.md):
                                  <category>.json + manifest.json (version, sha256)

The upstream lists are dual licensed GPLv3 / CC BY-SA 3.0. ClearPage uses them
under CC BY-SA: credit is in the app (Settings › Acknowledgements) and the
converted lists are published as they are, on the update server.

ClearPage's own list syntax, one entry per line:
    example.com              block third-party requests to the domain and subdomains
    ##selector               hide matching elements on every site
    example.com##selector    hide matching elements on that site only
    /regex/                  block any request whose URL matches
    ! comment
"""
import argparse
import hashlib
import json
import re
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "Rules" / "sources"
BUILD = ROOT / "Rules" / "build"
DIST = ROOT / "Rules" / "dist"
CACHE = ROOT / "Rules" / ".cache"

UPSTREAM = {
    "ads": [("EasyList", "https://easylist.to/easylist/easylist.txt"),
            # Crypto-mining scripts (MIT licence).
            ("NoCoin", "https://raw.githubusercontent.com/hoshsadiq/adblock-nocoin-list/master/nocoin.txt")],
    "privacy": [("EasyPrivacy", "https://easylist.to/easylist/easyprivacy.txt")],
    "annoyances": [("Fanboy's Annoyance List", "https://secure.fanboy.co.nz/fanboy-annoyance.txt")],
}

# Ads on sites in other languages: added to the ads blocker for the languages the
# user picks (by default the device language). Same licence as EasyList.
# Key = Rules/build/region-<code>.json; <code> matches RegionalList in Shared/.
REGIONAL = {
    "it": ("EasyList Italy", "https://easylist-downloads.adblockplus.org/easylistitaly.txt"),
    "de": ("EasyList Germany", "https://easylist.to/easylistgermany/easylistgermany.txt"),
    "fr": ("Liste FR", "https://easylist-downloads.adblockplus.org/liste_fr.txt"),
    "es": ("EasyList Spanish", "https://easylist-downloads.adblockplus.org/easylistspanish.txt"),
    "pt": ("EasyList Portuguese", "https://easylist-downloads.adblockplus.org/easylistportuguese.txt"),
    "zh": ("EasyList China", "https://easylist-downloads.adblockplus.org/easylistchina.txt"),
    "ko": ("KoreanList", "https://easylist-downloads.adblockplus.org/koreanlist.txt"),
}

# Safari limit per content blocker extension (iOS 15+). Keep well below it.
MAX_RULES = 150_000
# Sites listed in one if-domain (site hiding rules grouped by selector).
SITES_PER_RULE = 500
SELECTORS_PER_RULE = 40

DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z0-9-]{1,63}$")
# WebKit's url-filter supports only a subset of regex: no alternation, no {n},
# no \d / \w / \b classes, no lookarounds or non-capturing groups.
UNSUPPORTED_REGEX = re.compile(r"\||\{|\\[dwsbDWSB]|\(\?")

# Element hiding that needs a script (uBlock / AdGuard extensions): Safari can't.
PROCEDURAL = re.compile(
    r":-abp-|:has-text|:contains|:xpath|:matches-|:upward|:remove|:style|:watch-attr|"
    r":min-text-length|:nth-ancestor|:matches-path|:others|:if\(|:if-not|:matches-attr|:matches-prop|:-ext-"
)

RESOURCE_TYPES = {
    "script": ["script"],
    "image": ["image"],
    "stylesheet": ["style-sheet"],
    "font": ["font"],
    "media": ["media"],
    "xmlhttprequest": ["fetch"],
    "websocket": ["websocket"],
    "ping": ["ping"],
    "popup": ["popup"],
    "other": ["other"],
    "subdocument": ["document"],
}
# Options that change nothing for Safari.
IGNORED_OPTIONS = {"important", "match-case", "collapse", "~collapse", "all"}


def domain_filter(domain: str) -> str:
    return r"^[^:]+://+([^:/]+\.)?" + re.escape(domain).replace(r"\-", "-") + "[:/]"


# --- ClearPage's own syntax -------------------------------------------------

def build_own(path: Path):
    blocks, generic_hides, site_hides = [], [], defaultdict(list)
    errors = []
    for number, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("!"):
            continue
        where = f"{path.name}:{number}"
        if "##" in line:
            site, selector = line.split("##", 1)
            selector = selector.strip()
            if not selector:
                errors.append(f"{where}: empty selector")
            elif site:
                if not DOMAIN_RE.match(site):
                    errors.append(f"{where}: bad domain {site!r}")
                site_hides[site].append(selector)
            else:
                generic_hides.append(selector)
        elif line.startswith("/") and line.endswith("/") and len(line) > 2:
            pattern = line[1:-1]
            if UNSUPPORTED_REGEX.search(pattern):
                errors.append(f"{where}: regex uses syntax Safari does not support")
            blocks.append({"trigger": {"url-filter": pattern}, "action": {"type": "block"}})
        else:
            domain = line.lower()
            if not DOMAIN_RE.match(domain):
                errors.append(f"{where}: bad domain {line!r}")
                continue
            blocks.append({
                "trigger": {"url-filter": domain_filter(domain), "load-type": ["third-party"]},
                "action": {"type": "block"},
            })
    if errors:
        sys.exit("\n".join(errors))
    return blocks, generic_hides, site_hides


# --- Adblock Plus syntax ----------------------------------------------------

class Converted:
    def __init__(self):
        self.blocks = []
        self.exceptions = []
        self.generic_hides = []
        self.site_hides = defaultdict(list)
        self.hide_exceptions = defaultdict(set)  # selector -> sites where it must not apply
        self.skipped = 0

    def merge_into(self, blocks, generic_hides, site_hides):
        blocks.extend(self.blocks)
        generic_hides.extend(self.generic_hides)
        for site, selectors in self.site_hides.items():
            site_hides[site].extend(selectors)


def split_domains(text, separator):
    include, exclude = [], []
    for item in text.split(separator):
        item = item.strip().lower()
        if not item:
            continue
        negated = item.startswith("~")
        item = item.lstrip("~")
        if not DOMAIN_RE.match(item):
            return None  # wildcard TLDs (example.*), IPs, non-ASCII: Safari can't
        (exclude if negated else include).append("*" + item)
    return include, exclude


def pattern_to_regex(pattern: str):
    """ABP URL pattern → WebKit url-filter, or None if not expressible."""
    if not pattern or not pattern.isascii():
        return None
    if pattern.startswith("/") and pattern.endswith("/") and len(pattern) > 2:
        regex = pattern[1:-1]
        return None if UNSUPPORTED_REGEX.search(regex) else regex

    prefix, suffix = "", ""
    if pattern.startswith("||"):
        pattern = pattern[2:]
        prefix = r"^[^:]+://+([^/:]+\.)?"
    elif pattern.startswith("|"):
        pattern = pattern[1:]
        prefix = "^"
    if pattern.endswith("|"):
        pattern = pattern[:-1]
        suffix = "$"
    # A trailing separator after a host means "end of host": the URL always goes on with / or :
    trailing_sep = pattern.endswith("^")
    if trailing_sep:
        pattern = pattern[:-1]

    out = []
    for char in pattern:
        if char == "*":
            out.append(".*")
        elif char == "^":
            out.append("[^a-zA-Z0-9_.%-]")
        elif char in ".+?$(){}[]\\/|":
            out.append("\\" + char)
        else:
            out.append(char)
    body = "".join(out)
    if trailing_sep and prefix.startswith(r"^[^:]+") and "/" not in pattern:
        # ||example.com^ must not match example.community: after a host the URL
        # always goes on with "/" or ":". After a path, end of URL is also valid,
        # and Safari has no alternation, so the separator is just dropped there.
        body += "[:/]"
    regex = prefix + body + suffix
    # Too generic to be safe (would match half the web).
    if len(body.replace(".*", "")) < 3:
        return None
    return regex


def convert_network(line: str, result: Converted):
    exception = line.startswith("@@")
    if exception:
        line = line[2:]
    options = {}
    pattern = line
    # Options follow the last "$", unless the pattern is a regex ending in "/".
    if "$" in line and not (line.startswith("/") and line.endswith("/")):
        pattern, _, option_text = line.rpartition("$")
        for option in option_text.split(","):
            name, _, value = option.partition("=")
            options[name.strip().lower()] = value.strip()

    trigger = {}
    resource_types = []
    for name, value in options.items():
        if name in IGNORED_OPTIONS:
            continue
        if name in ("third-party", "3p"):
            trigger["load-type"] = ["third-party"]
        elif name in ("~third-party", "1p", "first-party"):
            trigger["load-type"] = ["first-party"]
        elif name in RESOURCE_TYPES:
            resource_types += RESOURCE_TYPES[name]
            if name == "subdocument":
                trigger["load-context"] = ["child-frame"]
        elif name == "domain":
            domains = split_domains(value, "|")
            if domains is None:
                result.skipped += 1
                return
            include, exclude = domains
            if include and exclude:
                result.skipped += 1  # Safari can't combine both in one rule
                return
            if include:
                trigger["if-domain"] = include
            elif exclude:
                trigger["unless-domain"] = exclude
        elif name == "document" and exception:
            # @@||site^$document: nothing is blocked on that site.
            match = re.fullmatch(r"\|\|([a-z0-9.-]+)\^?", pattern)
            if not match or not DOMAIN_RE.match(match.group(1)):
                result.skipped += 1
                return
            result.exceptions.append({
                "trigger": {"url-filter": ".*", "if-domain": ["*" + match.group(1)]},
                "action": {"type": "ignore-previous-rules"},
            })
            return
        else:
            # redirect=, csp=, removeparam=, ~script, elemhide, generichide, ...
            result.skipped += 1
            return

    regex = pattern_to_regex(pattern)
    if regex is None:
        result.skipped += 1
        return
    trigger = {"url-filter": regex, **trigger}
    if resource_types:
        trigger["resource-type"] = sorted(set(resource_types))
    action = {"type": "ignore-previous-rules" if exception else "block"}
    (result.exceptions if exception else result.blocks).append({"trigger": trigger, "action": action})


def convert_abp(text: str) -> Converted:
    result = Converted()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("!") or line.startswith("["):
            continue
        if "#@#" in line:
            sites, selector = line.split("#@#", 1)
            domains = split_domains(sites, ",") if sites else ([], [])
            if domains:
                result.hide_exceptions[selector.strip()].update(domains[0])
            continue
        if re.search(r"#[?$%@]+#|##\+js|##\^", line):
            result.skipped += 1  # scriptlets, CSS injection, HTML filtering
            continue
        if "##" in line:
            sites, selector = line.split("##", 1)
            selector = selector.strip()
            if not selector or PROCEDURAL.search(selector) or not selector.isascii():
                result.skipped += 1
                continue
            if not sites:
                result.generic_hides.append(selector)
                continue
            domains = split_domains(sites, ",")
            if domains is None or not domains[0]:
                result.skipped += 1  # only exclusions: rare, skip
                continue
            for site in domains[0]:
                result.site_hides[site.lstrip("*")].append(selector)
            continue
        convert_network(line, result)
    return result


def fetch(name: str, url: str) -> str:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / (re.sub(r"[^a-z0-9]+", "-", name.lower()) + ".txt")
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "ClearPage-list-builder"})
        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read().decode("utf-8", "replace")
        path.write_text(text)
        return text
    except Exception as error:  # offline: fall back to the last download
        if path.exists():
            print(f"  {name}: download failed ({error}), using cached copy")
            return path.read_text()
        raise


# --- Output -----------------------------------------------------------------

def assemble(blocks, generic_hides, site_hides, hide_exceptions, exceptions):
    rules = list(blocks)

    # Generic hiding, grouped. Selectors with site exceptions get their own rule.
    seen = set()
    plain = []
    for selector in generic_hides:
        if selector in seen:
            continue
        seen.add(selector)
        if selector in hide_exceptions and hide_exceptions[selector]:
            rules.append({"trigger": {"url-filter": ".*", "unless-domain": sorted(hide_exceptions[selector])},
                          "action": {"type": "css-display-none", "selector": selector}})
        else:
            plain.append(selector)
    for i in range(0, len(plain), SELECTORS_PER_RULE):
        rules.append({"trigger": {"url-filter": ".*"},
                      "action": {"type": "css-display-none", "selector": ", ".join(plain[i:i + SELECTORS_PER_RULE])}})

    # Site hiding. Many sites share exactly the same selectors (one cookie platform,
    # one forum engine...): they get one rule with all those sites in if-domain.
    # Saves tens of thousands of rules, so everything fits in one content blocker.
    by_selectors = defaultdict(list)
    for site, selectors in sorted(site_hides.items()):
        unique = tuple(dict.fromkeys(s for s in selectors if "*" + site not in hide_exceptions.get(s, ())))
        if unique:
            by_selectors[unique].append("*" + site)
    for selectors, sites in sorted(by_selectors.items(), key=lambda item: item[1][0]):
        for j in range(0, len(sites), SITES_PER_RULE):
            for i in range(0, len(selectors), SELECTORS_PER_RULE):
                rules.append({"trigger": {"url-filter": ".*", "if-domain": sites[j:j + SITES_PER_RULE]},
                              "action": {"type": "css-display-none", "selector": ", ".join(selectors[i:i + SELECTORS_PER_RULE])}})

    # Exceptions must come after what they cancel.
    rules.extend(exceptions)
    return rules


def build_list(key, own_source, upstream, offline, manifest):
    """Converts one list (ClearPage's own rules + upstream lists) into Rules/build and Rules/dist."""
    if own_source:
        blocks, generic_hides, site_hides = build_own(own_source)
        credits = ["ClearPage"]
    else:
        blocks, generic_hides, site_hides = [], [], defaultdict(list)
        credits = []
    hide_exceptions, exceptions = defaultdict(set), []
    if not offline:
        for name, url in upstream:
            converted = convert_abp(fetch(name, url))
            converted.merge_into(blocks, generic_hides, site_hides)
            for selector, sites in converted.hide_exceptions.items():
                hide_exceptions[selector].update(sites)
            exceptions.extend(converted.exceptions)
            credits.append(name)
            print(f"  {name}: {len(converted.blocks)} blocks, {len(converted.generic_hides)} generic + "
                  f"{sum(map(len, converted.site_hides.values()))} site hides, "
                  f"{len(converted.exceptions)} exceptions, {converted.skipped} skipped")
    elif not own_source:
        return  # regional list, offline: keep the previous build

    rules = assemble(blocks, generic_hides, site_hides, hide_exceptions, exceptions)
    if len(rules) > MAX_RULES:
        sys.exit(f"{key}: {len(rules)} rules, over the {MAX_RULES} limit")

    data = json.dumps(rules, separators=(",", ":")).encode()
    (BUILD / f"{key}.json").write_bytes(data)
    (DIST / f"{key}.json").write_bytes(data)
    manifest["lists"][key] = {
        "file": f"{key}.json",
        "sha256": hashlib.sha256(data).hexdigest(),
        "rules": len(rules),
        "bytes": len(data),
        "sources": credits,
    }
    print(f"Rules/build/{key}.json: {len(rules)} rules, {len(data) // 1024} KB")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true", help="skip the upstream lists")
    args = parser.parse_args()

    BUILD.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)
    manifest = {"version": int(time.time()), "lists": {}}

    for source in sorted(SOURCES.glob("*.txt")):
        build_list(source.stem, source, UPSTREAM.get(source.stem, []), args.offline, manifest)
    for code, (name, url) in REGIONAL.items():
        build_list(f"region-{code}", None, [(name, url)], args.offline, manifest)

    (DIST / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print(f"Rules/dist/manifest.json: version {manifest['version']}")


if __name__ == "__main__":
    main()
