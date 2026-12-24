#!/usr/bin/env python3
"""Offline self-test for aggregate_community.py (no network; fake HTTP).

    python3 test_aggregate_community.py
"""
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aggregate_community as ag  # noqa: E402

SHA = "a" * 64


def ver(v, sha=SHA, url=None, **extra):
    d = {"version": v, "url": url or "https://example.invalid/p-%s.zip" % v, "sha256": sha}
    d.update(extra)
    return d


def item(owner, name, stars=0, branch="main", **flags):
    d = {"owner": {"login": owner}, "name": name, "default_branch": branch,
         "stargazers_count": stars, "pushed_at": "2026-12-20T00:00:00Z",
         "archived": False, "disabled": False, "fork": False}
    d.update(flags)
    return d


class FakeGet:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.timeouts = []
        self.lock = threading.Lock()

    def __call__(self, url, token=None, max_bytes=ag.MAX_FEED_BYTES, api=False, timeout=None):
        with self.lock:
            self.calls.append(url)
            self.timeouts.append(timeout)
            r = self.routes.get(url)
            if isinstance(r, list):
                r = r.pop(0) if len(r) > 1 else r[0]
        if r is None:
            return 404, {}, b"Not Found"
        if isinstance(r, Exception):
            raise r
        return r


def ok(obj):
    return 200, {}, json.dumps(obj).encode()


class AggregateTest(unittest.TestCase):
    def test_validation_matches_client(self):
        self.assertTrue(ag.valid_owner("alice") and not ag.valid_owner("../x"))
        self.assertTrue(ag.valid_repo_name("bplc.a_b-c") and not ag.valid_repo_name(".."))
        self.assertTrue(ag.valid_branch("dev/v2"))
        for b in ("a/../b", "/x", "x/", "a//b", "-x y"):
            self.assertFalse(ag.valid_branch(b), b)
        self.assertTrue(ag.plugin_name_is_safe("js-topo") and not ag.plugin_name_is_safe("../evil"))
        self.assertTrue(ag.is_https_url("https://h/x") and not ag.is_https_url("http://h/x"))

    def test_filter_entries(self):
        feed = {"plugins": [
            {"name": "a", "readme_url": "http://x/README.md",
             "versions": [ver("1.0.0", sha=""), ver("1.1.0", min_wire_version=12, min_app_version="2.0.0")]},
            {"name": "nosha", "versions": [ver("1.0.0", sha="xyz")]},
            {"name": "http", "versions": [ver("1.0.0", url="http://x/p.zip")]},
            {"name": "../evil", "versions": [ver("1.0.0")]},
            {"name": "b", "readme_url": "https://x/README.md", "author": "Mallory",
             "versions": [ver("2.0.0", sha="A" * 64)]},
        ]}
        out = ag.filter_entries(feed)
        self.assertEqual([p["name"] for p in out], ["a", "b"])
        self.assertEqual([v["version"] for v in out[0]["versions"]], ["1.1.0"])
        self.assertEqual(out[0]["versions"][0]["min_wire_version"], 12)   # min_* kept
        self.assertNotIn("readme_url", out[0])                             # non-https removed
        self.assertEqual(out[1]["readme_url"], "https://x/README.md")
        self.assertIsNone(ag.filter_entries({"items": []}))

    def test_search_skips_and_sorts(self):
        items = [item("low", "r", 1), item("forker", "r", 99, fork=True),
                 item("old", "r", 98, archived=True), item("aron566", "other", 97),
                 item("ARON566", "BPLC_Plugin_Market", 96), item("../x", "r", 95),
                 item("high", "r", 30), item("tie1", "r", 5), item("tie2", "r", 5),
                 item("HIGH", "R", 30)]
        get = FakeGet({ag.search_url("bplc-plugin", 1): ok({"items": items})})
        repos, partial = ag.search_repos("bplc-plugin", "aron566", None, get=get, log=lambda m: None)
        self.assertIsNone(partial)
        self.assertEqual([r["owner"] for r in repos], ["high", "tie1", "tie2", "low"])
        self.assertIn("archived:false", get.calls[0])
        self.assertIn("fork:false", get.calls[0])

    def test_search_paginates(self):
        p1 = [item("u%d" % i, "r", 200 - i) for i in range(ag.PER_PAGE)]
        p2 = [item("v1", "r", 1)]
        get = FakeGet({ag.search_url("bplc-plugin", 1): ok({"items": p1}),
                       ag.search_url("bplc-plugin", 2): ok({"items": p2})})
        repos, partial = ag.search_repos("bplc-plugin", "aron566", None, get=get, log=lambda m: None)
        self.assertIsNone(partial)
        self.assertEqual(len(repos), ag.PER_PAGE + 1)
        self.assertEqual(len(get.calls), 2)

    def test_rate_limit_waits_once_then_fails(self):
        url = ag.search_url("bplc-plugin", 1)
        limited = (403, {"X-RateLimit-Remaining": "0", "Retry-After": "3"}, b"API rate limit exceeded")
        slept = []
        get = FakeGet({url: [limited, ok({"items": [item("a", "r")]})]})
        repos, _ = ag.search_repos("bplc-plugin", "aron566", "tok", get=get,
                                   sleep=slept.append, log=lambda m: None)
        self.assertEqual(slept, [3])
        self.assertEqual(len(repos), 1)
        get = FakeGet({url: [limited, limited]})
        with self.assertRaises(ag.FetchError):
            ag.search_repos("bplc-plugin", "aron566", None, get=get,
                            sleep=lambda s: None, log=lambda m: None)

    def test_build_catalog_format(self):
        now = dt.datetime(2026, 12, 24, 2, 0, 0, tzinfo=dt.timezone.utc)
        repos = [{"owner": "bob", "name": "b", "default_branch": "dev/v2", "stars": 9, "pushed": "p"},
                 {"owner": "alice", "name": "a", "default_branch": "main", "stars": 2, "pushed": "q"},
                 {"owner": "carol", "name": "c", "default_branch": "main", "stars": 1, "pushed": ""},
                 {"owner": "dave", "name": "d", "default_branch": "main", "stars": 0, "pushed": ""}]
        get = FakeGet({
            ag.raw_market_url("bob", "b", "dev/v2"): ok({"plugins": [{"name": "x", "versions": [ver("1.0.0")]}]}),
            ag.raw_market_url("alice", "a", "main"): ok({"plugins": [{"name": "x", "versions": [ver("2.0.0")]}]}),
            ag.raw_market_url("carol", "c", "main"): (200, {}, b"not json"),
            # dave: 404
        })
        cat, _ = ag.build_catalog("bplc-plugin", repos, now, get=get, log=lambda m: None,
                                  sleep=lambda s: None)
        self.assertEqual(cat["version"], 1)
        self.assertEqual(cat["generated"], "2026-12-24T02:00:00Z")
        self.assertEqual(cat["topic"], "bplc-plugin")
        self.assertEqual([p["repo"] for p in cat["plugins"]], ["bob/b", "alice/a"])
        b = cat["plugins"][0]
        self.assertEqual(b["source"], "https://raw.githubusercontent.com/bob/b/dev/v2/market.json")
        self.assertEqual((b["owner"], b["default_branch"], b["stars"]), ("bob", "dev/v2", 9))
        self.assertEqual(b["entries"][0]["name"], "x")

    def test_main_writes_output_flag(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "community.json")
            gh = os.path.join(d, "gh_output")
            # nothing listable: nothing written, changed=false (previous kept)
            self.assertEqual(ag.main(["--out", out, "--github-output", gh],
                                     search=lambda *a, **k: ([], None)), 0)
            self.assertFalse(os.path.exists(out))
            with open(gh, encoding="utf-8") as f:
                self.assertIn("changed=false", f.read())
            # search failure: exit 1, nothing written
            def boom(*a, **k):
                raise ag.FetchError("down")
            self.assertEqual(ag.main(["--out", out], search=boom), 1)
            self.assertFalse(os.path.exists(out))
            self.assertEqual(ag.main(["--out", out, "--topic", "Bad Topic"]), 2)


NOW = dt.datetime(2026, 12, 24, 2, 0, 0, tzinfo=dt.timezone.utc)
QUIET = dict(log=lambda m: None, sleep=lambda s: None)


def repo(owner, stars, name="r", branch="main"):
    return {"owner": owner, "name": name, "default_branch": branch, "stars": stars, "pushed": "p"}


def feed(*names, **extra):
    return {"plugins": [dict({"name": n, "versions": [ver("1.0.0")]}, **extra) for n in names]}


def prev_record(owner, stars, names=("x",), name="r", branch="main"):
    return {"repo": owner + "/" + name, "owner": owner, "default_branch": branch,
            "stars": stars, "pushed": "old",
            "source": ag.raw_market_url(owner, name, branch),
            "entries": [{"name": n, "versions": [ver("0.9.0")]} for n in names]}


def prev_doc(*records, generated="2026-12-24T01:30:00Z"):
    return {"version": 1, "generated": generated, "topic": "bplc-plugin", "plugins": list(records)}


class LimitsTest(unittest.TestCase):
    def test_author_is_owner_and_same_repo_duplicates_dropped(self):
        f = {"plugins": [{"name": "x", "author": "Mallory", "versions": [ver("1.0.0")]},
                         {"name": "x", "versions": [ver("2.0.0")]},
                         {"name": "y", "versions": [ver("1.0.0")]}]}
        out = ag.limit_entries(ag.filter_entries(f), "bob")
        self.assertEqual([(p["name"], p["author"]) for p in out], [("x", "bob"), ("y", "bob")])
        self.assertEqual(out[0]["versions"][0]["version"], "1.0.0")      # first one kept

    def test_per_repo_caps(self):
        many = [ver("1.%d.0" % i) for i in range(ag.MAX_VERSIONS_PER_ENTRY + 5)]
        big = "z" * ag.MAX_ENTRY_BYTES
        f = {"plugins": [{"name": "v", "versions": many},
                         {"name": "huge", "description": big, "versions": [ver("1.0.0")]}]
             + [{"name": "p%d" % i, "versions": [ver("1.0.0")]} for i in range(40)]}
        out = ag.limit_entries(ag.filter_entries(f), "bob")
        self.assertEqual(len(out), ag.MAX_ENTRIES_PER_REPO)
        self.assertNotIn("huge", [p["name"] for p in out])
        vs = [v["version"] for v in out[0]["versions"]]
        self.assertEqual(len(vs), ag.MAX_VERSIONS_PER_ENTRY)
        self.assertEqual(vs[0], "1.5.0")                          # highest kept, order kept
        self.assertEqual(vs[-1], "1.%d.0" % (ag.MAX_VERSIONS_PER_ENTRY + 4))
        for p in out:
            self.assertLessEqual(ag.nbytes(p), ag.MAX_ENTRY_BYTES)


class SizeCapTest(unittest.TestCase):
    def _fat(self, n_repos):
        desc = "d" * (ag.MAX_ENTRY_BYTES - 1024)
        repos = [repo("u%02d" % i, 100 - (i // 2)) for i in range(n_repos)]   # pairs tie on stars
        routes = {ag.raw_market_url(r["owner"], "r", "main"):
                  ok(feed(*["p%d" % k for k in range(15)], description=desc))
                  for r in repos}
        for b in routes.values():                     # each just under the 1 MiB feed limit
            assert ag.MAX_FEED_BYTES * 0.9 < len(b[2]) <= ag.MAX_FEED_BYTES
        return repos, routes

    def test_catalog_cut_by_stars_under_budget_and_client_limit(self):
        repos, routes = self._fat(ag.MAX_REPOS)       # ~1 MiB per repo, ~47 MiB in all
        cat, st = ag.build_catalog("bplc-plugin", list(reversed(repos)), NOW,
                                   get=FakeGet(routes), **QUIET)
        size = ag.nbytes(cat)
        self.assertLessEqual(size, ag.CATALOG_BUDGET_BYTES)
        self.assertLess(ag.CATALOG_BUDGET_BYTES, ag.MAX_CATALOG_BYTES)
        self.assertEqual(st["bytes"], size)
        got = [p["repo"] for p in cat["plugins"]]
        self.assertGreater(len(got), 0)
        # most stars first, ties by owner/repo, whatever order the search gave
        self.assertEqual(got, ["u%02d/r" % i for i in range(len(got))])
        again, _ = ag.build_catalog("bplc-plugin", repos, NOW, get=FakeGet(routes), **QUIET)
        self.assertEqual(ag.dumps(again), ag.dumps(cat))                 # deterministic

    def test_budget_boundary(self):
        routes = {ag.raw_market_url("a%d" % i, "r", "main"): ok(feed("x")) for i in range(3)}
        repos = [repo("a%d" % i, 10 - i) for i in range(3)]
        full, _ = ag.build_catalog("bplc-plugin", repos, NOW, get=FakeGet(routes), **QUIET)
        exact = ag.nbytes(full)
        cat, _ = ag.build_catalog("bplc-plugin", repos, NOW, get=FakeGet(routes),
                                  budget=exact, **QUIET)
        self.assertEqual(len(cat["plugins"]), 3)                         # == budget fits
        cat, _ = ag.build_catalog("bplc-plugin", repos, NOW, get=FakeGet(routes),
                                  budget=exact - 1, **QUIET)
        self.assertEqual([p["repo"] for p in cat["plugins"]], ["a0/r", "a1/r"])  # last cut

    def test_main_output_within_client_limit(self):
        repos, routes = self._fat(ag.MAX_REPOS)
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "community.json")
            self.assertEqual(ag.main(["--out", out], search=lambda *a, **k: (repos, None),
                                     get=FakeGet(routes)), 0)
            self.assertLessEqual(os.path.getsize(out), ag.MAX_CATALOG_BYTES)
            with open(out, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["version"], 1)


class PartialTest(unittest.TestCase):
    def test_unread_repo_keeps_previous_entry(self):
        repos = [repo("flaky", 9), repo("gone", 8), repo("fresh", 7), repo("newflaky", 6)]
        prev = ag.load_previous(prev_doc(prev_record("flaky", 1), prev_record("gone", 1)),
                                "bplc-plugin", "aron566")
        routes = {ag.raw_market_url("flaky", "r", "main"): (503, {}, b"busy"),
                  ag.raw_market_url("fresh", "r", "main"): ok(feed("y")),
                  ag.raw_market_url("newflaky", "r", "main"): ag.FetchError("reset")}
        get = FakeGet(routes)
        cat, st = ag.build_catalog("bplc-plugin", repos, NOW, previous=prev, get=get, **QUIET)
        by = {p["repo"]: p for p in cat["plugins"]}
        self.assertEqual(sorted(by), ["flaky/r", "fresh/r"])        # 404 drops, no previous: omitted
        self.assertEqual(by["flaky/r"]["entries"][0]["versions"][0]["version"], "0.9.0")
        self.assertEqual(by["flaky/r"]["stars"], 9)                   # stars from this search
        self.assertEqual(by["flaky/r"]["entries"][0]["author"], "flaky")
        self.assertEqual(get.calls.count(ag.raw_market_url("flaky", "r", "main")), ag.FETCH_TRIES)
        self.assertEqual((st["kept"], st["unread"]), (1, 2))

    def test_partial_search_keeps_unnamed_previous(self):
        p1 = [item("u%d" % i, "r", 300 - i) for i in range(ag.PER_PAGE)]
        get = FakeGet({ag.search_url("bplc-plugin", 1): ok({"items": p1}),
                       ag.search_url("bplc-plugin", 2): (502, {}, b"bad gateway")})
        repos, partial = ag.search_repos("bplc-plugin", "aron566", None, get=get, **QUIET)
        self.assertEqual(len(repos), ag.PER_PAGE)
        self.assertIn("page 2", partial)
        get = FakeGet({ag.search_url("bplc-plugin", 1):
                       ok({"incomplete_results": True, "items": [item("a", "r", 1)]})})
        repos, partial = ag.search_repos("bplc-plugin", "aron566", None, get=get, **QUIET)
        self.assertIn("incomplete_results", partial)
        prev = ag.load_previous(prev_doc(prev_record("unnamed", 5)), "bplc-plugin", "aron566")
        routes = {ag.raw_market_url("a", "r", "main"): ok(feed("x"))}
        cat, _ = ag.build_catalog("bplc-plugin", repos, NOW, previous=prev, partial=partial,
                                  get=FakeGet(routes), **QUIET)
        self.assertEqual([p["repo"] for p in cat["plugins"]], ["unnamed/r", "a/r"])
        cat, _ = ag.build_catalog("bplc-plugin", repos, NOW, previous=prev, partial=None,
                                  get=FakeGet(routes), **QUIET)
        self.assertEqual([p["repo"] for p in cat["plugins"]], ["a/r"])   # whole search: gone

    def test_first_page_failure_raises(self):
        get = FakeGet({ag.search_url("bplc-plugin", 1): (502, {}, b"bad gateway")})
        with self.assertRaises(ag.FetchError):
            ag.search_repos("bplc-plugin", "aron566", None, get=get, **QUIET)
        self.assertEqual(len(get.calls), 3)                              # asked twice more

    def test_time_budget_keeps_previous(self):
        repos = [repo("a", 9), repo("b", 8), repo("c", 7), repo("d", 6)]
        prev = ag.load_previous(prev_doc(prev_record("c", 1)), "bplc-plugin", "aron566")
        routes = {ag.raw_market_url(o, "r", "main"): ok(feed("x")) for o in "cd"}   # a, b: 404
        t = {"now": 0}
        inner = FakeGet(routes)

        def get(url, **k):
            r = inner(url, **k)
            if len(inner.calls) >= 2:
                t["now"] = 1000                  # a, b read; then past the budget
            return r
        get.calls = inner.calls
        cat, st = ag.build_catalog("bplc-plugin", repos, NOW, previous=prev, get=get,
                                   max_repos=2, at_once=1, clock=lambda: t["now"], deadline_secs=10,
                                   **QUIET)
        self.assertEqual([p["repo"] for p in cat["plugins"]], ["c/r"])    # kept, d unknown
        self.assertEqual(cat["plugins"][0]["entries"][0]["versions"][0]["version"], "0.9.0")
        self.assertNotIn(ag.raw_market_url("c", "r", "main"), get.calls)
        cat, _ = ag.build_catalog("bplc-plugin", repos, NOW, previous=prev, get=FakeGet(routes),
                                  clock=lambda: 0, deadline_secs=0, **QUIET)
        self.assertEqual([p["repo"] for p in cat["plugins"]], ["c/r"])     # nothing read: kept

    def test_deadline_is_hard_with_default_batching(self):
        # every repository hangs until its timeout (or rate-limits): with the
        # default 8 at once, 50 wanted and 200 candidates, reading must still
        # end by the deadline (plus one short try), and no try may ask for
        # more time than is left
        import time as _t
        old = (ag.FETCH_TIMEOUT, ag.MIN_TRY_SECS)
        ag.FETCH_TIMEOUT, ag.MIN_TRY_SECS = 0.2, 0.01
        try:
            repos = [repo("h%03d" % i, 1000 - i) for i in range(200)]
            prev = ag.load_previous(prev_doc(prev_record("h000", 1)), "bplc-plugin", "aron566")
            for hang in ("hang", "429"):
                timeouts = []
                lock = threading.Lock()

                def get(url, max_bytes=None, timeout=None, hang=hang, **k):
                    with lock:
                        timeouts.append(timeout)
                    if hang == "429":
                        return 429, {}, b"slow down"
                    _t.sleep(timeout)
                    raise ag.FetchError("timed out")

                start = _t.monotonic()
                cat, st = ag.build_catalog("bplc-plugin", repos, NOW, previous=prev, get=get,
                                           deadline_secs=0.5,
                                           **dict(QUIET, sleep=lambda s: _t.sleep(s / 50)))
                took = _t.monotonic() - start
                self.assertLess(took, 0.5 + 0.2 + 0.15, hang)     # deadline + one try + slack
                self.assertTrue(all(x is not None and 0 < x <= 0.2 for x in timeouts), hang)
                self.assertEqual([p["repo"] for p in cat["plugins"]], ["h000/r"], hang)
                self.assertEqual(st["read"], 0)
        finally:
            ag.FETCH_TIMEOUT, ag.MIN_TRY_SECS = old


class ScanTest(unittest.TestCase):
    def test_scan_until_max_repos_listable(self):
        repos = [repo("n%03d" % i, 1000 - i) for i in range(30)] + \
                [repo("y%03d" % i, 900 - i) for i in range(60)]
        routes = {ag.raw_market_url(r["owner"], "r", "main"): ok(feed("x"))
                  for r in repos if r["owner"].startswith("y")}             # first 30: no market.json
        get = FakeGet(routes)
        cat, st = ag.build_catalog("bplc-plugin", repos, NOW, get=get, **QUIET)
        self.assertEqual(len(cat["plugins"]), ag.MAX_REPOS)
        self.assertEqual(cat["plugins"][0]["repo"], "y000/r")
        self.assertEqual(cat["plugins"][-1]["repo"], "y%03d/r" % (ag.MAX_REPOS - 1))
        self.assertLess(len(get.calls), len(repos))                     # stopped once full

    def test_attempt_cap(self):
        repos = [repo("n%03d" % i, 1000 - i) for i in range(30)]
        get = FakeGet({})
        cat, _ = ag.build_catalog("bplc-plugin", repos, NOW, get=get, max_attempts=12, **QUIET)
        self.assertEqual(cat["plugins"], [])
        self.assertEqual(len(get.calls), 12)


class PreviousTest(unittest.TestCase):
    def test_load_previous_validates(self):
        bad_src = dict(prev_record("evil", 3), source="https://evil.invalid/market.json")
        official = prev_record("aron566", 3)
        wrong_owner = dict(prev_record("bob", 3), owner="alice")
        doc = prev_doc(prev_record("good", 3), bad_src, official, wrong_owner)
        self.assertEqual(sorted(ag.load_previous(doc, "bplc-plugin", "aron566")), ["good/r"])
        self.assertEqual(ag.load_previous(dict(doc, topic="other"), "bplc-plugin", "aron566"), {})
        self.assertEqual(ag.load_previous(dict(doc, version=2), "bplc-plugin", "aron566"), {})

    def test_generated_rewritten_even_when_previous_ahead(self):
        routes = {ag.raw_market_url("a", "r", "main"): ok(feed("x"))}
        with tempfile.TemporaryDirectory() as d:
            out, prev = os.path.join(d, "community.json"), os.path.join(d, "previous.json")
            with open(prev, "w", encoding="utf-8") as f:
                json.dump(prev_doc(prev_record("a", 1), generated="2099-01-01T00:00:00Z"), f)
            gh = os.path.join(d, "gh")
            before = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
            self.assertEqual(ag.main(["--out", out, "--previous", prev, "--github-output", gh],
                                     search=lambda *a, **k: ([repo("a", 1)], None),
                                     get=FakeGet(routes)), 0)
            with open(out, encoding="utf-8") as f:
                cat = json.load(f)
            gen = dt.datetime.strptime(cat["generated"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=dt.timezone.utc)
            self.assertLessEqual(abs((gen - before).total_seconds()), 5)
            with open(gh, encoding="utf-8") as f:
                self.assertIn("changed=true", f.read())
            # an oversized previous catalog is ignored, not parsed
            with open(prev, "w", encoding="utf-8") as f:
                f.write(" " * (ag.MAX_CATALOG_BYTES + 1))
            self.assertEqual(ag.main(["--out", out, "--previous", prev],
                                     search=lambda *a, **k: ([repo("a", 1)], None),
                                     get=FakeGet(routes)), 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
