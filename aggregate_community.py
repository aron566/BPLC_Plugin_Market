#!/usr/bin/env python3
"""Aggregate community BPLC plugins into dist/community.json.

Runs in the official market repository (aron566/BPLC_Plugin_Market), see
README.md next to this file. Pure Python 3 standard library. Modelled on
magpie's own aggregator (magpie-community/plugins, scripts/tagged.mjs and
scripts/tagged-search.mjs, read as magpie reads them in
yetone/magpie internal/plugin/github.go and catalog.go).

What it does (same rules as the C++ client, src/plugin/market/market_discovery.cpp):
  1. GitHub search: topic:<topic> archived:false fork:false, sorted by stars,
     paginated; archived / disabled / fork repositories and repositories of the
     official owner are skipped; owner / name / default_branch are validated.
     A first page that does not answer fails the run (nothing is written). A
     later page that does not answer, or incomplete_results, leaves the search
     "partial": every repository the previous catalog had that the search did
     not name is kept as it was.
  2. Repositories are read most stars first, FETCH_AT_ONCE at a time, until
     MAX_REPOS of them have listable plugins (the client lists no more) or
     MAX_ATTEMPTS were tried or the time budget is spent. Each read is
     https://raw.githubusercontent.com/<owner>/<repo>/<default_branch>/market.json
     (<= 1 MiB, FETCH_TRIES tries of FETCH_TIMEOUT s). DEADLINE_SECS is a hard
     cap: each try's timeout and each rate-limit wait is cut to the time left. A 404, a file over 1 MiB,
     invalid JSON or no listable plugin drops the repository; a read that does
     not answer (transport error, 5xx, rate limit, time budget) keeps the
     previous catalog's entry for it, if it had one.
  3. Entries are filtered as the client does (safe name, 64-hex sha256, https
     package URL, https readme_url), author is set to the repository owner,
     a name repeated in one repository keeps its first entry, and each entry
     keeps at most MAX_VERSIONS_PER_ENTRY versions (highest first), each
     repository at most MAX_ENTRIES_PER_REPO entries, each entry at most
     MAX_ENTRY_BYTES serialized.
  4. Repositories are sorted by stars (descending, then owner/repo), cut to
     MAX_REPOS, and then cut where the compact serialized catalog would pass
     CATALOG_BUDGET_BYTES (the client refuses anything over 8 MiB).
  5. Write {"version": 1, "generated": <RFC3339 UTC, now>, "topic": <topic>,
            "plugins": [{"repo", "owner", "default_branch", "stars", "pushed",
                         "source", "entries": [...]}]}
     on every run, as magpie writes tagged.json with a fresh generated each
     run (the client rejects a catalog older than 48 h or more than 1 h ahead).

Exit codes: 0 = written, or nothing listable (previous catalog left as it is,
changed=false); 1 = search failed (previous catalog left as it is); 2 = usage.
"""

import argparse
import concurrent.futures
import datetime as _dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CATALOG_VERSION = 1
DEFAULT_TOPIC = "bplc-plugin"
DEFAULT_OFFICIAL_OWNER = "aron566"
MAX_REPOS = 50                   # market_discovery::kTopicMaxRepos (client lists no more)
MAX_ATTEMPTS = 200               # repositories read at most per run
FETCH_AT_ONCE = 8                # magpie tagged.mjs: 8 workers
FETCH_TRIES = 3                  # magpie tagged.mjs get(): 3 tries
FETCH_TIMEOUT = 30               # seconds per try, as magpie
DEADLINE_SECS = 600              # hard cap on reading repositories (job timeout is 15 min)
MIN_TRY_SECS = 1                 # no try or wait starts with less time than this left
MAX_FEED_BYTES = 1024 * 1024     # market_discovery::kMaxRepoFeedBytes
MAX_CATALOG_BYTES = 8 * 1024 * 1024   # market_discovery::kMaxCatalogBytes (hard limit)
CATALOG_BUDGET_BYTES = 4 * 1024 * 1024  # what this script publishes at most
MAX_ENTRIES_PER_REPO = 32
MAX_VERSIONS_PER_ENTRY = 10
MAX_ENTRY_BYTES = 64 * 1024
PER_PAGE = 100
MAX_PAGES = 10                   # GitHub search returns at most 1000 results
USER_AGENT = "BPLC_Plugin_Market-community-aggregate"

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")   # plugin_name_is_safe
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")


# ----------------------------------------------------------------- validation

def valid_owner(s):
    return isinstance(s, str) and bool(_OWNER_RE.match(s))


def valid_repo_name(s):
    return isinstance(s, str) and bool(_REPO_RE.match(s)) and s not in (".", "..")


def valid_branch(s):
    return (isinstance(s, str) and bool(_BRANCH_RE.match(s)) and ".." not in s
            and not s.startswith("/") and not s.endswith("/") and "//" not in s)


def plugin_name_is_safe(s):
    return isinstance(s, str) and bool(_NAME_RE.match(s))


def is_https_url(s):
    if not isinstance(s, str):
        return False
    u = urllib.parse.urlsplit(s)
    return u.scheme.lower() == "https" and bool(u.hostname)


def raw_market_url(owner, name, branch):
    return "https://raw.githubusercontent.com/%s/%s/%s/market.json" % (owner, name, branch)


def search_url(topic, page):
    q = urllib.parse.quote("topic:%s archived:false fork:false" % topic, safe=":")
    return ("https://api.github.com/search/repositories?q=%s&sort=stars&order=desc"
            "&per_page=%d&page=%d" % (q, PER_PAGE, page))


def dumps(obj):
    """Compact serialization, as published (magpie writes tagged.json compact)."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def nbytes(obj):
    return len(dumps(obj).encode("utf-8"))


def repo_key(r):
    """Sort key: most stars first, then owner/repo (magpie: stars, then repo)."""
    full = r.get("repo") or (r["owner"] + "/" + r["name"])
    return (-int(r.get("stars") or 0), full.lower())


def _version_key(v):
    parts = re.findall(r"\d+", str(v.get("version", "")))
    return tuple(int(p) for p in parts[:4])


def filter_entries(feed, log=None):
    """Keep only entries the client would list (see parse_unofficial)."""
    if not isinstance(feed, dict) or not isinstance(feed.get("plugins"), list):
        return None
    out = []
    for p in feed["plugins"]:
        if not isinstance(p, dict):
            continue
        name = p.get("name")
        if not plugin_name_is_safe(name):
            if log:
                log("drop entry with unsafe name %r" % (name,))
            continue
        versions = p.get("versions")
        kept = []
        if isinstance(versions, list):
            for v in versions:
                if (isinstance(v, dict) and isinstance(v.get("sha256"), str)
                        and _SHA_RE.match(v["sha256"]) and is_https_url(v.get("url"))):
                    kept.append(v)
        if not kept:
            if log:
                log("drop %s: no version with valid sha256 and https url" % name)
            continue
        q = dict(p)
        q["versions"] = kept
        if "readme_url" in q and not is_https_url(q["readme_url"]):
            del q["readme_url"]
        out.append(q)
    return out


def limit_entries(entries, owner, log=None):
    """author = owner, one entry per name, and the per-entry / per-repo caps."""
    out, names = [], set()
    for p in entries:
        if p["name"] in names:      # the client keeps the first one (merge)
            if log:
                log("drop duplicate %s" % p["name"])
            continue
        q = dict(p)
        q["author"] = owner        # parse_unofficial: author = repository owner
        vs = q["versions"]
        if len(vs) > MAX_VERSIONS_PER_ENTRY:
            keep = sorted(range(len(vs)), key=lambda i: _version_key(vs[i]),
                          reverse=True)[:MAX_VERSIONS_PER_ENTRY]
            q["versions"] = [vs[i] for i in sorted(keep)]   # written order kept
            if log:
                log("%s: %d versions, kept the %d highest" % (p["name"], len(vs),
                                                             MAX_VERSIONS_PER_ENTRY))
        if nbytes(q) > MAX_ENTRY_BYTES:
            if log:
                log("drop %s: entry larger than %d bytes" % (p["name"], MAX_ENTRY_BYTES))
            continue
        names.add(p["name"])
        out.append(q)
        if len(out) == MAX_ENTRIES_PER_REPO:
            if len(entries) > len(out) and log:
                log("more than %d entries, rest dropped" % MAX_ENTRIES_PER_REPO)
            break
    return out


def parse_search_items(items, official_owner):
    """Validated repositories from search items (input order kept)."""
    out = []
    for o in items:
        if not isinstance(o, dict):
            continue
        if o.get("archived") or o.get("disabled") or o.get("fork"):
            continue
        owner = (o.get("owner") or {}).get("login")
        name = o.get("name")
        branch = o.get("default_branch")
        if not (valid_owner(owner) and valid_repo_name(name) and valid_branch(branch)):
            continue
        if owner.lower() == official_owner.lower():
            continue
        out.append({
            "owner": owner,
            "name": name,
            "default_branch": branch,
            "stars": max(0, int(o.get("stargazers_count") or 0)),
            "pushed": o.get("pushed_at") or "",
        })
    return out


def load_previous(doc, topic, official_owner, log=print):
    """Previous catalog's repositories, lowercased owner/repo -> plugin record,
    validated as the client validates them (parse_catalog) and re-filtered."""
    out = {}
    if not isinstance(doc, dict) or doc.get("version") != CATALOG_VERSION \
            or doc.get("topic") != topic or not isinstance(doc.get("plugins"), list):
        return out
    for p in doc["plugins"]:
        if not isinstance(p, dict) or not isinstance(p.get("repo"), str):
            continue
        seg = p["repo"].split("/")
        if len(seg) != 2:
            continue
        owner, name, branch = seg[0], seg[1], p.get("default_branch")
        if not (valid_owner(owner) and valid_repo_name(name) and valid_branch(branch)):
            continue
        if owner.lower() == official_owner.lower() or p.get("owner") != owner:
            continue
        if p.get("source") != raw_market_url(owner, name, branch):
            continue
        entries = filter_entries({"plugins": p.get("entries")})
        entries = limit_entries(entries or [], owner)
        if not entries:
            continue
        out.setdefault(p["repo"].lower(), {
            "repo": p["repo"], "owner": owner, "default_branch": branch,
            "stars": max(0, p["stars"]) if isinstance(p.get("stars"), int) else 0,
            "pushed": p.get("pushed") if isinstance(p.get("pushed"), str) else "",
            "source": p["source"], "entries": entries,
        })
    return out


# ----------------------------------------------------------------- network

class FetchError(Exception):
    pass


def http_get(url, token=None, max_bytes=MAX_FEED_BYTES, api=False, timeout=FETCH_TIMEOUT):
    """GET url -> (status, headers, body). Raises FetchError on transport errors."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    if api:
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        if token:
            req.add_header("Authorization", "Bearer " + token)
    # timeout bounds the whole read, not only each socket operation: a body
    # trickling in is cut off once timeout seconds have passed
    end = time.monotonic() + timeout
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), _read_until(r, max_bytes + 1, end)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), _read_until(e, max_bytes + 1, end)
    except (urllib.error.URLError, OSError) as e:
        raise FetchError(str(e))


def _read_until(r, limit, end):
    chunks, n = [], 0
    while n < limit:
        if time.monotonic() > end:
            raise FetchError("timed out reading the body")
        b = r.read(min(64 * 1024, limit - n))
        if not b:
            break
        chunks.append(b)
        n += len(b)
    return b"".join(chunks)


def _header(headers, name):
    return headers.get(name) or headers.get(name.lower())


def is_rate_limited(status, headers, body):
    if status == 429:
        return True
    if status != 403:
        return False
    if str(_header(headers, "X-RateLimit-Remaining") or "").strip() == "0":
        return True
    return b"rate limit" in (body or b"").lower()


def search_repos(topic, official_owner, token, get=http_get, sleep=time.sleep,
                 log=print, max_wait=120):
    """(repositories for the topic, most stars first; partial).

    A first page that does not answer raises FetchError. partial is None when
    the search answered whole, else why it did not (a later page failed or
    GitHub said incomplete_results): what was read is returned all the same.
    """
    repos, seen = [], set()
    partial = None
    page = 1
    limited_once = False
    tries = 0
    while page <= MAX_PAGES:
        err, doc = None, None
        try:
            status, headers, body = get(search_url(topic, page), token=token,
                                        max_bytes=8 * MAX_FEED_BYTES, api=True)
        except FetchError as e:
            if tries < 2:            # as magpie tagged-search.mjs: asked twice more
                tries += 1
                sleep(tries)
                continue
            err = e
        else:
            if is_rate_limited(status, headers, body):
                wait = 60
                try:
                    if _header(headers, "Retry-After"):
                        wait = int(_header(headers, "Retry-After"))
                    elif _header(headers, "X-RateLimit-Reset"):
                        wait = int(_header(headers, "X-RateLimit-Reset")) - int(time.time()) + 1
                except ValueError:
                    pass
                if not limited_once and wait <= max_wait:
                    log("rate limited, waiting %ss" % max(1, wait))
                    sleep(max(1, wait))
                    limited_once = True
                    continue
                err = FetchError("GitHub search rate limited (wait %ss)" % wait)
            elif status >= 500 and tries < 2:
                tries += 1
                sleep(tries)
                continue
            elif status != 200:
                err = FetchError("GitHub search HTTP %s: %s" % (status, body[:200]))
            else:
                try:
                    doc = json.loads(body.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as e:
                    err = FetchError("GitHub search: invalid JSON (%s)" % e)
        items = doc.get("items") if isinstance(doc, dict) else None
        if err is None and not isinstance(items, list):
            err = FetchError("GitHub search: no items (%s)"
                             % (doc.get("message") if isinstance(doc, dict) else None))
        if err is not None:
            if page == 1:
                raise err
            partial = "page %d: %s" % (page, err)
            break
        tries = 0
        limited_once = False
        if doc.get("incomplete_results"):
            partial = partial or "page %d: incomplete_results" % page
        for r in parse_search_items(items, official_owner):
            key = (r["owner"] + "/" + r["name"]).lower()
            if key not in seen:
                seen.add(key)
                repos.append(r)
        if len(items) < PER_PAGE:
            break
        page += 1
    repos.sort(key=repo_key)
    return repos, partial


def fetch_repo(r, get=http_get, sleep=time.sleep, stop_at=None, clock=time.monotonic):
    """("ok", entries) | ("gone", why) | ("unknown", why) for one repository.

    gone: known not listable (404, > 1 MiB, invalid JSON, nothing listable).
    unknown: did not answer after FETCH_TRIES (transport, 5xx, rate limit), or
    the time budget (stop_at, on clock) ran out. No try or wait outlasts
    stop_at: each try's timeout is cut to the time left, as magpie tagged.mjs
    bounds each fetch with a timeout signal.
    """
    src = raw_market_url(r["owner"], r["name"], r["default_branch"])
    why = "no answer"

    def left():
        return FETCH_TIMEOUT if stop_at is None else stop_at - clock()

    for i in range(FETCH_TRIES):
        if left() < MIN_TRY_SECS:
            return "unknown", why + "; time budget spent"
        try:
            status, headers, body = get(src, max_bytes=MAX_FEED_BYTES,
                                        timeout=min(FETCH_TIMEOUT, left()))
        except FetchError as e:
            why = "unreachable (%s)" % e
            continue
        if status == 404:
            return "gone", "no market.json (HTTP 404)"
        if status == 200:
            if len(body) > MAX_FEED_BYTES:
                return "gone", "market.json larger than 1 MiB"
            try:
                feed = json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return "gone", "market.json is not valid JSON"
            return "ok", feed
        why = "HTTP %s" % status
        if status in (403, 429) and i + 1 < FETCH_TRIES:
            wait = 5 * (i + 1)     # as magpie tagged.mjs get()
            if left() - wait < MIN_TRY_SECS:
                return "unknown", why + "; time budget spent"
            sleep(wait)
    return "unknown", why


def build_catalog(topic, repos, now, previous=None, partial=None, get=http_get,
                  log=print, max_repos=MAX_REPOS, max_attempts=MAX_ATTEMPTS,
                  at_once=FETCH_AT_ONCE, deadline_secs=DEADLINE_SECS,
                  clock=time.monotonic, sleep=time.sleep, budget=CATALOG_BUDGET_BYTES):
    """The catalog dict; previous is load_previous()'s map (or None)."""
    previous = previous or {}
    stop_at = clock() + deadline_secs
    plugins, stats = [], {"read": 0, "kept": 0, "unread": 0}
    candidates = repos[:max_attempts]

    def record(r, entries):
        return {
            "repo": r["owner"] + "/" + r["name"],
            "owner": r["owner"],
            "default_branch": r["default_branch"],
            "stars": r["stars"],
            "pushed": r["pushed"],
            "source": raw_market_url(r["owner"], r["name"], r["default_branch"]),
            "entries": entries,
        }

    def keep_previous(r, why):
        full = r["owner"] + "/" + r["name"]
        was = previous.get(full.lower())
        stats["unread"] += 1
        if was:
            log("%s: %s, previous entry kept" % (full, why))
            q = dict(was, stars=r["stars"])    # what the search says now
            stats["kept"] += 1
            return q
        log("%s: %s" % (full, why))
        return None

    def read_one(r):
        full = r["owner"] + "/" + r["name"]
        state, got = fetch_repo(r, get=get, sleep=sleep, stop_at=stop_at, clock=clock)
        if state != "ok":
            return state, got
        lg = lambda m, f=full: log("%s: %s" % (f, m))   # noqa: E731
        entries = filter_entries(got, log=lg)
        entries = limit_entries(entries or [], r["owner"], log=lg)
        if not entries:
            return "gone", "no listable entry"
        return "ok", entries

    idx = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, at_once)) as pool:
        while idx < len(candidates) and len(plugins) < max_repos:
            if clock() >= stop_at:
                for r in candidates[idx:]:
                    p = keep_previous(r, "not read (time budget spent)")
                    if p and len(plugins) < max_repos:
                        plugins.append(p)
                idx = len(candidates)
                break
            # at most at_once reads in flight, so the deadline is checked
            # every wave and no wave starts after it
            need = max_repos - len(plugins)
            batch = candidates[idx:idx + max(1, min(need, at_once))]
            idx += len(batch)
            results = list(pool.map(read_one, batch))
            for r, (state, got) in zip(batch, results):
                if len(plugins) >= max_repos:
                    break
                if state == "ok":
                    stats["read"] += 1
                    plugins.append(record(r, got))
                elif state == "unknown":
                    p = keep_previous(r, got)
                    if p:
                        plugins.append(p)
                else:
                    log("%s/%s: %s" % (r["owner"], r["name"], got))
    if partial:
        named = {(r["owner"] + "/" + r["name"]).lower() for r in repos}
        have = {p["repo"].lower() for p in plugins}
        for k, was in previous.items():
            if k not in named and k not in have:
                log("%s: not named by a partial search, previous entry kept" % was["repo"])
                plugins.append(was)
                stats["kept"] += 1
    plugins.sort(key=repo_key)
    plugins = plugins[:max_repos]
    catalog = {
        "version": CATALOG_VERSION,
        "generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "topic": topic,
        "plugins": [],
    }
    # cut by stars where the serialized catalog would pass the budget
    size = nbytes(catalog)
    for i, p in enumerate(plugins):
        add = nbytes(p) + (1 if i else 0)
        if size + add > budget:
            log("catalog budget %d bytes reached: %d repositories with fewer stars dropped"
                % (budget, len(plugins) - i))
            break
        catalog["plugins"].append(p)
        size += add
    stats["bytes"] = size
    return catalog, stats


def main(argv=None, search=None, get=http_get):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--topic", default=os.environ.get("BPLC_TOPIC", DEFAULT_TOPIC))
    ap.add_argument("--official-owner", default=os.environ.get("BPLC_OFFICIAL_OWNER",
                                                               DEFAULT_OFFICIAL_OWNER))
    ap.add_argument("--out", required=True, help="path of community.json to write")
    ap.add_argument("--previous", help="current community.json (entries kept on failed reads)")
    ap.add_argument("--max-repos", type=int, default=MAX_REPOS)
    ap.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"),
                    help="append changed=true|false here (GitHub Actions)")
    a = ap.parse_args(argv)
    if not _TOPIC_RE.match(a.topic) or not valid_owner(a.official_owner) \
            or not 1 <= a.max_repos <= MAX_REPOS:
        print("invalid --topic, --official-owner or --max-repos", file=sys.stderr)
        return 2
    token = os.environ.get("GITHUB_TOKEN") or None
    now = _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)

    def output(changed):
        if a.github_output:
            with open(a.github_output, "a", encoding="utf-8") as f:
                f.write("changed=%s\n" % ("true" if changed else "false"))

    try:
        repos, partial = (search or search_repos)(a.topic, a.official_owner, token)
    except (FetchError, ValueError) as e:
        print("search failed, previous catalog left as it is: %s" % e, file=sys.stderr)
        return 1
    if partial:
        print("::warning::search answered in part (%s); keeping the previous "
              "catalog's repositories it did not name" % partial)
    print("topic %s: %d repositories" % (a.topic, len(repos)))
    previous = {}
    if a.previous and os.path.exists(a.previous):
        try:
            if os.path.getsize(a.previous) > MAX_CATALOG_BYTES:
                print("previous catalog larger than 8 MiB, ignored")
            else:
                with open(a.previous, encoding="utf-8") as f:
                    previous = load_previous(json.load(f), a.topic, a.official_owner)
        except (OSError, ValueError):
            previous = {}
    catalog, stats = build_catalog(a.topic, repos, now, previous=previous,
                                   partial=partial, get=get, max_repos=a.max_repos)
    print("catalog: %d repositories (%d read, %d kept from the previous catalog, "
          "%d unread), %d bytes" % (len(catalog["plugins"]), stats["read"],
                                     stats["kept"], stats["unread"], stats["bytes"]))
    if not catalog["plugins"]:
        print("no listable repository; previous catalog left as it is")
        output(False)
        return 0
    data = (dumps(catalog) + "\n").encode("utf-8")
    if len(data) > MAX_CATALOG_BYTES:       # cannot happen with the budget; never publish it
        print("catalog %d bytes > client limit, not written" % len(data), file=sys.stderr)
        return 1
    tmp = a.out + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, a.out)
    print("written %s" % a.out)
    output(True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
