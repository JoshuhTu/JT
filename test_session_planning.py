"""Tests for session_planning.py, with a small Planning Center of their own: python3 -m unittest test_session_planning"""
import base64
import json
import os
import platform
import shutil
import tempfile
import threading
import unittest
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import session_app as app
import session_planning as church

DAY = datetime.now(timezone.utc).replace(hour=17, minute=0, second=0, microsecond=0)
AT = lambda days: (DAY + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
PAIR = ("pco_app_123456", "pco_pat_abcdef")


def plan(n, days, title=None, **more):
    return {"type": "Plan", "id": str(n), "attributes": {"title": title, "dates": f"Day {n}", "short_dates": f"D{n}", "sort_date": AT(days) if days is not None else None,
                                                         "series_title": None, "items_count": 4, "can_view_order": True, **more}}


def song(n, title, key, bpm=72, order=("Verse 1", "Chorus"), item=None, **how):
    """An item with its song, arrangement and key, the way the real one sends them."""
    link = lambda kind: {"data": {"type": kind, "id": str(n)}}
    return ({"type": "Item", "id": str(n), "attributes": {"title": title, "item_type": "song", "key_name": key, "sequence": n, "length": 0, "service_position": "during",
                                                         "custom_arrangement_sequence": None, **(item or {})},
             "relationships": {"song": link("Song"), "arrangement": link("Arrangement"), "key": link("Key")}},
            [{"type": "Song", "id": str(n), "attributes": {"title": title, "author": "Somebody"}},
             {"type": "Arrangement", "id": str(n), "attributes": {"name": "Live", "bpm": bpm, "meter": "4/4", "length": 300, "sequence": list(order), **how}},
             {"type": "Key", "id": str(n), "attributes": {"starting_key": key, "ending_key": None, "name": None}}])


def thing(n, title, kind="item"):
    empty = {"data": None}
    return {"type": "Item", "id": str(n), "attributes": {"title": title, "item_type": kind, "key_name": None, "sequence": n, "custom_arrangement_sequence": None},
            "relationships": {"song": empty, "arrangement": empty, "key": empty}}, []


class Pretend(ThreadingHTTPServer):
    """A Planning Center with two services, and one that was put away."""
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Answer)
        self.asked, self.busy, self.broken = [], 0, 0
        kind = lambda n, name, **more: {"type": "ServiceType", "id": str(n), "attributes": {"name": name, "archived_at": None, "deleted_at": None, **more}}
        self.kinds = [kind(1, "Chapel"), kind(2, "Team Night "), kind(3, "Old", archived_at=AT(-900))]
        self.plans = {"1": [plan(11, 3, "First Chapel"), plan(12, 10), plan(13, -4, "Last week"), plan(14, None)], "2": [plan(21, 1), plan(22, -30)]}
        self.items = [thing(1, "Countdown"), thing(2, "Worship", "header"), song(5, "Amazing", "Ab", 145), song(4, "Praise", "Bbm", None, ()),
                      song(6, "The Blood", "C#m", 75, item={"custom_arrangement_sequence": ["Intro", "Chorus"]}), thing(7, "Message")]


class Answer(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        s, url = self.server, urllib.parse.urlsplit(self.path)
        ask = dict(urllib.parse.parse_qsl(url.query))
        s.asked.append((url.path, ask, dict(self.headers)))
        if s.busy:
            s.busy -= 1
            return self.say(429, {}, {"Retry-After": "0"})
        if s.broken:
            return self.say(s.broken, {}, {"Location": "http://example.com/"})
        if self.headers.get("Authorization") != "Basic " + base64.b64encode(":".join(PAIR).encode()).decode():
            return self.say(401, {"errors": []})
        part = url.path.split("/")[3:]
        if part in ([], [""]):
            return self.say(200, {"data": {"type": "Organization", "id": "1", "attributes": {"name": "Grace Church"}}})
        if part == ["service_types"]:
            at, most = int(ask.get("offset", 0)), min(int(ask["per_page"]), 2)       # it can answer with less than you ask for
            page = {"data": s.kinds[at:at + most], "meta": {"total_count": len(s.kinds)}}
            if at + most < len(s.kinds):
                page["meta"]["next"] = {"offset": at + most}
            return self.say(200, page)
        if len(part) == 3 and part[2] == "plans":
            now, all_ = DAY.strftime("%Y-%m-%dT%H:%M:%SZ"), s.plans.get(part[1], [])
            some = [p for p in all_ if p["attributes"]["sort_date"] and (p["attributes"]["sort_date"] > now) == (ask["filter"] == "future")]
            return self.say(200, {"data": sorted(some, key=lambda p: p["attributes"]["sort_date"], reverse=ask["order"][0] == "-")[:int(ask["per_page"])]})
        if len(part) == 5 and part[4] == "items" and part[3] == "11":
            return self.say(200, {"data": [i for i, _ in s.items], "included": [x for _, more in s.items for x in more]})
        self.say(404, {"errors": []})

    def say(self, code, what, head=None):
        body = json.dumps(what).encode()
        self.send_response(code)
        for k, v in {"Content-Type": "application/json", "Content-Length": str(len(body)), **(head or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.there = Pretend()
        threading.Thread(target=self.there.serve_forever, daemon=True).start()
        self.addCleanup(self.there.server_close)
        self.addCleanup(self.there.shutdown)
        for patch in (mock.patch.object(church, "HOST", f"http://127.0.0.1:{self.there.server_address[1]}"), mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.here = church.Planning(church.KeyFile(self.dir / "home/planning.key"), self.dir / "home/planning.json")

    def trouble(self, job, *ask, **more):
        with self.assertRaises(church.Trouble) as got:
            job(*ask, **more)
        return got.exception


class Connecting(Base):
    def test_it_keeps_a_key_that_works(self):
        self.assertEqual(self.here.status()["on"], False)
        self.assertIn("Connect", str(self.trouble(self.here.plans)))
        got = self.here.connect(*PAIR)
        self.assertEqual((got["on"], got["church"]), (True, "Grace Church"))
        self.assertEqual((self.dir / "home/planning.key").stat().st_mode & 0o777, 0o600)
        self.assertNotIn(PAIR[1], (self.dir / "home/planning.json").read_text())      # the notes have no secrets
        self.assertEqual(self.here.forget()["on"], False)
        self.assertFalse((self.dir / "home/planning.key").exists())

    def test_it_keeps_no_key_that_doesnt(self):
        wrong = self.trouble(self.here.connect, "pco_app_123456", "wrong-secret")
        self.assertTrue(wrong.key)
        self.assertFalse((self.dir / "home/planning.key").exists())
        n = len(self.there.asked)
        for pair in (("", ""), ("a b", "c" * 20), ('x"; rm', "y" * 20), ("a" * 20, "é" * 20)):
            self.assertIn("Copy both codes", str(self.trouble(self.here.connect, *pair)))
        self.assertEqual(len(self.there.asked), n)   # it didn't even ask

    @unittest.skipUnless(platform.system() == "Darwin", "Only a Mac has a Keychain.")
    def test_the_macs_keychain(self):
        store = church.Keychain(f"Stage Session test {uuid.uuid4()}")
        self.addCleanup(store.drop)
        self.assertEqual(store.read(), "")
        for value in ("pco_app_1:pco_pat_2", "pco_app_1:pco_pat_3"):
            store.write(value)
            self.assertEqual(store.read(), value)
        store.drop()
        self.assertEqual(store.read(), "")

    @unittest.skipUnless(platform.system() == "Darwin", "It has to be a Mac, on the internet.")
    def test_the_real_one_answers_this_mac(self):    # nobody's key, so it says no, but over a connection it could check
        with mock.patch.object(church, "HOST", "https://api.planningcenteronline.com"):
            self.assertTrue(self.trouble(self.here.connect, *PAIR).key)


class Reading(Base):
    def setUp(self):
        super().setUp()
        self.here.connect(*PAIR)

    def test_plans_from_every_service_soonest_first(self):
        got = self.here.plans()
        self.assertEqual([(k["id"], k["name"]) for k in got["kinds"]], [("1", "Chapel"), ("2", "Team Night")])
        self.assertEqual([p["id"] for p in got["coming"]], ["21", "11", "12"])
        self.assertEqual([p["id"] for p in got["earlier"]], ["13", "22"])
        self.assertEqual((got["coming"][1]["title"], got["coming"][0]["title"], got["coming"][1]["kind"]), ("First Chapel", "", "1"))
        self.assertTrue(all(h.get("User-Agent") == church.AGENT for _, _, h in self.there.asked))

    def test_one_service_is_remembered(self):
        got = self.here.plans("2")
        self.assertEqual(([p["id"] for p in got["coming"]], self.here.status()["kind"]), (["21"], "2"))
        self.assertEqual(self.here.plans("99")["kind"], "")

    def test_with_very_many_services_you_pick_one_first(self):
        with mock.patch.object(church, "MANY", 1):
            got = self.here.plans()
            self.assertEqual((got["pick"], got["coming"], len(got["kinds"])), (True, [], 2))
            self.assertEqual([p["id"] for p in self.here.plans("1")["coming"]], ["11", "12"])

    def test_todays_plan_is_still_coming_up(self):
        self.there.plans = {"1": [plan(15, 0)]}
        self.there.plans["1"][0]["attributes"]["sort_date"] = datetime.now().astimezone().replace(hour=0, minute=5).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual([p["id"] for p in self.here.plans()["coming"]], ["15"])

    def test_only_the_songs_in_order(self):
        got = self.here.songs("1", "11")
        self.assertEqual([(s["title"], s["key"], s["bpm"], s["sections"]) for s in got["songs"]],
                         [("Praise", "Bbm", None, []), ("Amazing", "Ab", 145, ["Verse 1", "Chorus"]), ("The Blood", "C#m", 75, ["Intro", "Chorus"])])
        self.assertEqual((got["items"], got["songs"][1]["by"], got["songs"][1]["time"], got["songs"][1]["seconds"]), (6, "Somebody", "4/4", 300))
        self.assertIn("any more", str(self.trouble(self.here.songs, "1", "12")))
        self.assertIn("any more", str(self.trouble(self.here.songs, "1", "../people")))

    def test_what_it_says_when_it_cant(self):
        self.there.busy = 1
        self.assertEqual(len(self.here.songs("1", "11")["songs"]), 3)      # it waits, then asks again
        self.there.busy = 9
        with mock.patch.object(church.time, "sleep"):
            self.assertIn("problem", str(self.trouble(self.here.plans)))
        self.there.busy = 0
        for code, says in ((500, "it said 500"), (403, "login"), (302, "it said 302")):      # it never goes on to another address
            self.there.broken = code
            self.assertIn(says, str(self.trouble(self.here.songs, "1", "11")))
        with mock.patch.object(church, "HOST", "http://127.0.0.1:9"):
            self.assertIn("internet", str(self.trouble(self.here.plans)))


class Keys(unittest.TestCase):
    def test_how_it_writes_keys(self):
        for text, key in (("E", "E"), ("Bbm", "Bbm"), ("C#m", "C#m"), ("F♯ minor", "F#m"), ("Bb", "Bb"), ("bb", "Bb"), ("G major", "G"), ("Gmaj", "G"), ("Male (D)", ""), ("", ""), (None, "")):
            self.assertEqual(church.key_in(text), key, text)


class InTheApp(Base):
    def test_the_window_asks_for_the_key_again(self):
        with mock.patch.object(app, "HOME", self.dir / "app"):
            desk = app.Desk(self.dir)
        desk.church = self.here
        ask = lambda do, **more: desk.planning({"do": do, **more})
        self.assertEqual(ask("status")["on"], False)
        self.assertIn("didn’t accept", ask("connect", id=PAIR[0], secret="not-this-one")["problem"])
        self.assertEqual(ask("connect", id=PAIR[0], secret=PAIR[1])["church"], "Grace Church")
        self.assertEqual(len(ask("songs", kind="1", plan="11")["songs"]), 3)
        self.assertEqual(ask("same", songs={"5": "Amazing-Ab-145bpm"})["songs"], {"5": "Amazing-Ab-145bpm"})
        with self.assertRaises(app.Refused):
            ask("songs", kind="1", plan="12")
        self.here.keys.write("gone:gone1234")
        got = ask("plans")
        self.assertEqual((got["on"], "didn’t accept" in got["problem"]), (False, True))


if __name__ == "__main__":
    unittest.main()
