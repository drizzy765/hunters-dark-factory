#!/usr/bin/env python3
import base64
import bisect
import functools
import gc
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import traceback
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

DB_PATH = os.environ.get("EXPOSURE_DB", "/app/data/exposure.sqlite3")
EXPORT_FORMAT_STAGE1 = "exposure.stage1.v1"
EXPORT_FORMAT_STAGE1_V3 = "exposure.stage1.v3"
EXPORT_FORMAT_STAGE2 = "exposure.stage2.v1"
EXPORT_FORMAT_STAGE3 = "exposure.stage3.v1"
EXPORT_FORMAT_STAGE4 = "exposure.stage4.v1"
PORT = int(os.environ.get("PORT", "8080"))

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
ECOSYSTEM_SET = set(ECOSYSTEMS)
NUMS = r"(?:0|[1-9][0-9]{0,8})"
PLAIN_RE = re.compile(rf"({NUMS})\.({NUMS})\.({NUMS})")
W_ID = r"[0-9A-Za-z-]+"
WREN_RE = re.compile(rf"({NUMS})\.({NUMS})\.({NUMS})(?:-({W_ID}(?:\.{W_ID})*))?(?:\+({W_ID}(?:\.{W_ID})*))?")
HERON_RE = re.compile(rf"(?:({NUMS})!)?({NUMS}(?:\.{NUMS}){{0,4}})(?:(a|b|rc)({NUMS})|\.(post|dev)({NUMS}))?")
CRANE_RE = re.compile(rf"(?:({NUMS}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
CRANE_DIGITS_RE = re.compile(r"[0-9]+")
HERON_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}
PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
DIGITS_RE = re.compile(r"[0-9]+")

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class ValidationError(Exception):
    pass


def error_text(code, message):
    return json.dumps({"error": {"code": code, "message": message}},
                      separators=(",", ":"), ensure_ascii=False)


def decode_zlib_b64_strict(text):
    raw_b64 = text.encode("ascii")
    raw = base64.b64decode(raw_b64, validate=True)
    if base64.b64encode(raw) != raw_b64:
        raise ValueError("non-canonical base64")
    dobj = zlib.decompressobj()
    payload = dobj.decompress(raw)
    payload += dobj.flush()
    if not dobj.eof or dobj.unused_data or dobj.unconsumed_tail:
        raise ValueError("trailing or truncated zlib stream")
    return payload


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"), check_circular=False)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def hash_body(text):
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).hexdigest()


def idem_key_id(key):
    return base64.urlsafe_b64encode(
        hashlib.blake2b(key.encode("utf-8"), digest_size=12).digest()).decode("ascii")


def encode_scan_packages(entries):
    if not entries:
        return ""
    return "\x1e".join(["%s\x1f%s\x1f%s" % (eco, pname, ver)
                         for eco, pname, ver in entries])


def decode_scan_packages(text):
    if text == "":
        return []
    if text.startswith("["):
        pkgs = json.loads(text)
        entries = []
        for x in pkgs:
            if isinstance(x, dict):
                entries.append((x.get("ecosystem", "plain"), x["package"], x["version"]))
            elif len(x) == 3:
                entries.append((x[0], x[1], x[2]))
            else:
                entries.append(("plain", x[0], x[1]))
        return entries
    out = []
    for block in text.split("\x1e"):
        parts = block.split("\x1f")
        out.append((parts[0], parts[1], parts[2]))
    return out


def encode_ref_packages(refs):
    if not refs:
        return ""
    parts = []
    append = parts.append
    for ref in refs:
        if type(ref) is int:
            append(str(ref))
        else:
            append("%d:%s" % (ref[0], ref[1]))
    return "\x1e".join(parts)


def decode_ref_packages(text):
    if text == "":
        return []
    refs = []
    for block in text.split("\x1e"):
        if ":" in block:
            idx, ver = block.split(":", 1)
            refs.append([int(idx), ver])
        else:
            refs.append(int(block))
    return refs


def raw_checksum_matches(raw, fmt, checksum):
    if raw is None:
        return False
    marker = b'"payload":'
    idx = raw.find(marker)
    if idx < 0:
        return False
    start = idx + len(marker)
    suffix = (',"checksum":"' + checksum + '"}').encode("ascii")
    if not raw.endswith(suffix):
        return False
    end = len(raw) - len(suffix)
    prefix = ('{"format":"' + fmt + '","payload":').encode("ascii")
    if raw[:start] != prefix:
        return False
    try:
        return hashlib.blake2b(raw[start:end], digest_size=16).hexdigest() == checksum
    except Exception:
        return False


def fix_by_days(severity):
    for floor, days in BANDS:
        if severity >= floor:
            return days
    return 180


def validate_ecosystem(value):
    if not isinstance(value, str) or value not in ECOSYSTEM_SET:
        raise ValidationError("invalid ecosystem")
    return value


def _crane_nd_rank(ch):
    if ch == "~":
        return 0
    if ch == ".":
        return 1000
    if ch == "+":
        return 1001
    return 2 + ord(ch)


def _crane_part_key(part):
    runs = []
    i = 0
    n = len(part)
    while i < n:
        j = i
        while j < n and not ("0" <= part[j] <= "9"):
            j += 1
        nd = part[i:j]
        i = j
        j = i
        while j < n and "0" <= part[j] <= "9":
            j += 1
        dg = part[i:j]
        i = j
        ndkey = tuple(_crane_nd_rank(ch) for ch in nd) + (1,)
        runs.append((ndkey, int(dg) if dg else 0))
    runs.append(((1,), 0))
    return tuple(runs)


@functools.lru_cache(maxsize=300000)
def parse_version_key(ecosystem, value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValidationError("invalid version")
    if ecosystem == "plain":
        m = PLAIN_RE.fullmatch(value)
        if not m:
            raise ValidationError("invalid version")
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if ecosystem == "wren":
        m = WREN_RE.fullmatch(value)
        if not m:
            raise ValidationError("invalid version")
        major, minor, patch, pre, build = m.groups()
        pre_key = None
        if pre is not None:
            items = []
            for ident in pre.split("."):
                if ident.isdigit():
                    if len(ident) > 9 or (len(ident) > 1 and ident[0] == "0"):
                        raise ValidationError("invalid version")
                    items.append((1, int(ident)))
                else:
                    items.append((0, ident))
            pre_key = tuple(items)
        if pre_key is None:
            return (int(major), int(minor), int(patch), 1)
        return (int(major), int(minor), int(patch), 0, pre_key)
    if ecosystem == "heron":
        m = HERON_RE.fullmatch(value)
        if not m:
            raise ValidationError("invalid version")
        epoch, release, skind, snum, dkind, dnum = m.groups()
        rel = [int(x) for x in release.split(".")]
        rel.extend([0] * (5 - len(rel)))
        kind = skind if skind is not None else dkind
        num = int(snum) if snum is not None else (int(dnum) if dnum is not None else 0)
        return (int(epoch) if epoch is not None else 0, tuple(rel),
                HERON_RANK[kind], num)
    if ecosystem == "crane":
        m = CRANE_RE.fullmatch(value)
        if not m:
            raise ValidationError("invalid version")
        epoch, upstream, revision = m.groups()
        for part in (upstream, revision or ""):
            for run in CRANE_DIGITS_RE.findall(part):
                if len(run) > 9:
                    raise ValidationError("invalid version")
        return (int(epoch) if epoch is not None else 0,
                _crane_part_key(upstream),
                _crane_part_key(revision if revision is not None else "0"))
    raise ValidationError("invalid ecosystem")


def validate_version(ecosystem, value):
    parse_version_key(ecosystem, value)
    return value


@functools.lru_cache(maxsize=65536)
def validate_package(value):
    if not isinstance(value, str) or not PACKAGE_RE.fullmatch(value):
        raise ValidationError("invalid package")
    return value


@functools.lru_cache(maxsize=65536)
def validate_id(value):
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ValidationError("invalid id")
    return value


def validate_day(value):
    if type(value) is not int or value < 0:
        raise ValidationError("day must be a non-negative integer")
    return value


def validate_int_range(value, low, high):
    if type(value) is not int or value < low or value > high:
        raise ValidationError("integer out of range")
    return value


def validate_windows(value):
    if not isinstance(value, list) or not value:
        raise ValidationError("windows must be a non-empty list")
    seen = set()
    for item in value:
        if type(item) is not int or item < 0 or item > 6:
            raise ValidationError("invalid window")
        if item in seen:
            raise ValidationError("duplicate window")
        seen.add(item)
    return list(value)


def validate_ranges(value, ecosystem):
    if not isinstance(value, list) or not (1 <= len(value) <= 10):
        raise ValidationError("ranges must hold 1 to 10 ranges")
    out = []
    for r in value:
        if not isinstance(r, dict) or set(r.keys()) != {"introduced", "fixed"}:
            raise ValidationError("invalid range object")
        intro = r["introduced"]
        fixed = r["fixed"]
        iv = None
        fv = None
        if intro is not None:
            iv = parse_version_key(ecosystem, intro)
        if fixed is not None:
            fv = parse_version_key(ecosystem, fixed)
        if iv is not None and fv is not None and not (iv < fv):
            raise ValidationError("introduced must be older than fixed")
        out.append({"introduced": intro, "fixed": fixed})
    return out


def validate_requires(value, ecosystem, own_package):
    if not isinstance(value, list) or len(value) > 10:
        raise ValidationError("requires must be a list of up to 10 requirements")
    seen = set()
    out = []
    for item in value:
        if not isinstance(item, dict) or set(item.keys()) != {"package", "range"}:
            raise ValidationError("invalid requirement object")
        pname = validate_package(item["package"])
        if pname == own_package:
            raise ValidationError("requirement names own package")
        if pname in seen:
            raise ValidationError("duplicate requirement package")
        seen.add(pname)
        rng = item["range"]
        if not isinstance(rng, dict) or set(rng.keys()) != {"introduced", "fixed"}:
            raise ValidationError("invalid requirement range")
        intro = rng["introduced"]
        fixed = rng["fixed"]
        iv = None
        fv = None
        if intro is not None:
            iv = parse_version_key(ecosystem, intro)
        if fixed is not None:
            fv = parse_version_key(ecosystem, fixed)
        if iv is not None and fv is not None and not (iv < fv):
            raise ValidationError("introduced must be older than fixed")
        out.append({"package": pname, "range": {"introduced": intro, "fixed": fixed}})
    return out


def inside_key(vk, intro, fixed):
    if intro is not None and vk < intro:
        return False
    if fixed is not None and vk >= fixed:
        return False
    return True


def parse_ranges_parsed(ranges, ecosystem):
    out = []
    for r in ranges:
        intro = parse_version_key(ecosystem, r["introduced"]) if r["introduced"] is not None else None
        fixed = parse_version_key(ecosystem, r["fixed"]) if r["fixed"] is not None else None
        out.append((intro, fixed))
    return out


def inside_parsed(version_key, ranges_parsed):
    for intro, fixed in ranges_parsed:
        if intro is not None and version_key < intro:
            continue
        if fixed is not None and version_key >= fixed:
            continue
        return True
    return False


def require_exact(obj, fields):
    if not isinstance(obj, dict):
        raise ValidationError("body must be an object")
    if len(obj) != len(fields):
        raise ValidationError("invalid fields")
    for field in fields:
        if field not in obj:
            raise ValidationError("invalid fields")


def parse_json_object(raw):
    try:
        text = raw.decode("utf-8")
    except Exception:
        raise ValidationError("body must be utf-8 json")
    if not text.strip():
        raise ValidationError("empty body")
    try:
        obj = json.loads(text, parse_constant=lambda _x: (_ for _ in ()).throw(ValueError()))
    except Exception:
        raise ValidationError("malformed json")
    if not isinstance(obj, dict):
        raise ValidationError("body must be an object")
    return obj


class RWLock:
    def __init__(self):
        self._cond = threading.Condition(threading.Lock())
        self._readers = 0
        self._writer = False

    def acquire_read(self):
        with self._cond:
            while self._writer:
                self._cond.wait()
            self._readers += 1

    def release_read(self):
        with self._cond:
            self._readers -= 1
            if self._readers == 0:
                self._cond.notify_all()

    def acquire_write(self):
        with self._cond:
            while self._writer or self._readers > 0:
                self._cond.wait()
            self._writer = True

    def release_write(self):
        with self._cond:
            self._writer = False
            self._cond.notify_all()


class Service:
    def __init__(self, db_path):
        gc.disable()
        if db_path != ":memory:":
            parent = os.path.dirname(db_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
        self.lock = RWLock()
        self.summary_lock = threading.RLock()
        self.cache_lock = threading.RLock()
        self.summary_cache = None
        self.export_cache = None
        self.read_cache = {}
        self.highest_day = 0
        self.conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA wal_autocheckpoint=0")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.as_of_floor = 0
        self.scan_floor = 0
        self.known_floor = 0
        self.seq_counter = 0
        self.cur_seq = 0
        self._load_caches()

    def _init_schema(self):
        c = self.conn
        c.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS teams(team_id TEXT PRIMARY KEY)")
        c.execute("CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY, caller TEXT NOT NULL, active INTEGER NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS deployments(deployment_id TEXT PRIMARY KEY, team_id TEXT NOT NULL, criticality INTEGER NOT NULL, windows TEXT NOT NULL, last_scan_day INTEGER, initial_criticality INTEGER, initial_windows TEXT)")
        c.execute("CREATE TABLE IF NOT EXISTS deployment_packages(deployment_id TEXT NOT NULL, ecosystem TEXT NOT NULL, package TEXT NOT NULL, version TEXT NOT NULL, PRIMARY KEY(deployment_id, ecosystem, package))")
        c.execute("CREATE TABLE IF NOT EXISTS releases(ecosystem TEXT NOT NULL, package TEXT NOT NULL, version TEXT NOT NULL, day INTEGER NOT NULL, yanked INTEGER NOT NULL DEFAULT 0, requires TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(ecosystem, package, version))")
        c.execute("CREATE TABLE IF NOT EXISTS advisories(advisory_id TEXT PRIMARY KEY, ecosystem TEXT NOT NULL, package TEXT NOT NULL, ranges TEXT NOT NULL, severity INTEGER NOT NULL, likelihood INTEGER NOT NULL, published_day INTEGER NOT NULL, exploited_day INTEGER, amended_day INTEGER, withdrawn_day INTEGER, published_seq INTEGER, flag_seq INTEGER)")
        c.execute("CREATE TABLE IF NOT EXISTS advisory_events(advisory_id TEXT NOT NULL, day INTEGER NOT NULL, seq INTEGER NOT NULL, ranges TEXT NOT NULL, severity INTEGER NOT NULL, covering INTEGER NOT NULL, PRIMARY KEY(advisory_id, seq))")
        c.execute("CREATE TABLE IF NOT EXISTS scans(id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id TEXT NOT NULL, day INTEGER NOT NULL, seq INTEGER NOT NULL DEFAULT 0, packages TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS changes(id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id TEXT NOT NULL, day INTEGER NOT NULL, seq INTEGER NOT NULL DEFAULT 0, criticality INTEGER, windows TEXT)")
        c.execute("CREATE TABLE IF NOT EXISTS exposures(id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id TEXT NOT NULL, advisory_id TEXT NOT NULL, version TEXT NOT NULL, opened_day INTEGER NOT NULL, fix_by INTEGER NOT NULL, open INTEGER NOT NULL, closed_day INTEGER)")
        c.execute("CREATE TABLE IF NOT EXISTS acceptances(id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id TEXT NOT NULL, advisory_id TEXT NOT NULL, from_day INTEGER NOT NULL, until_day INTEGER NOT NULL, day INTEGER NOT NULL, seq INTEGER NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS accepted_log(seq INTEGER PRIMARY KEY, day INTEGER NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS plans(day INTEGER PRIMARY KEY, slots INTEGER NOT NULL, upgrades TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS freezes(id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id TEXT NOT NULL, from_day INTEGER NOT NULL, until_day INTEGER NOT NULL, day INTEGER NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS idempotency(caller TEXT NOT NULL, key TEXT NOT NULL, path TEXT NOT NULL, body TEXT NOT NULL, status INTEGER NOT NULL, response TEXT NOT NULL, body_z TEXT, response_z TEXT, PRIMARY KEY(caller, key))")
        cols = [r[1] for r in c.execute("PRAGMA table_info(idempotency)").fetchall()]
        if "response_z" not in cols:
            c.execute("ALTER TABLE idempotency ADD COLUMN response_z TEXT")
        if "body_z" not in cols:
            c.execute("ALTER TABLE idempotency ADD COLUMN body_z TEXT")
        dep_cols = [r[1] for r in c.execute("PRAGMA table_info(deployments)").fetchall()]
        if "initial_criticality" not in dep_cols:
            c.execute("ALTER TABLE deployments ADD COLUMN initial_criticality INTEGER")
        if "initial_windows" not in dep_cols:
            c.execute("ALTER TABLE deployments ADD COLUMN initial_windows TEXT")
        rel_cols = [r[1] for r in c.execute("PRAGMA table_info(releases)").fetchall()]
        if "requires" not in rel_cols:
            c.execute("ALTER TABLE releases ADD COLUMN requires TEXT NOT NULL DEFAULT '[]'")
        exp_cols = [r[1] for r in c.execute("PRAGMA table_info(exposures)").fetchall()]
        if "closed_day" not in exp_cols:
            c.execute("ALTER TABLE exposures ADD COLUMN closed_day INTEGER")
        adv_cols = [r[1] for r in c.execute("PRAGMA table_info(advisories)").fetchall()]
        for col, ddl in (("amended_day", "INTEGER"), ("withdrawn_day", "INTEGER"),
                         ("published_seq", "INTEGER"), ("flag_seq", "INTEGER")):
            if col not in adv_cols:
                c.execute(f"ALTER TABLE advisories ADD COLUMN {col} {ddl}")
        scan_cols = [r[1] for r in c.execute("PRAGMA table_info(scans)").fetchall()]
        if "seq" not in scan_cols:
            c.execute("ALTER TABLE scans ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
        chg_cols = [r[1] for r in c.execute("PRAGMA table_info(changes)").fetchall()]
        if "seq" not in chg_cols:
            c.execute("ALTER TABLE changes ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
        for key in ("highest_day", "as_of_floor", "scan_floor", "known_floor", "seq_counter"):
            row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            if row is None:
                c.execute("INSERT INTO meta(key, value) VALUES(?, '0')", (key,))

    def _meta_int(self, key, default=0):
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return int(row[0])
        except Exception:
            return default

    def _load_caches(self):
        c = self.conn
        highest = self._meta_int("highest_day", 0)
        floor = self._meta_int("as_of_floor", 0)
        scan_floor = self._meta_int("scan_floor", 0)
        known_floor = self._meta_int("known_floor", 0)
        seq_counter = self._meta_int("seq_counter", 0)
        accepted_log = [0] * seq_counter
        for seq, day in c.execute("SELECT seq, day FROM accepted_log ORDER BY seq"):
            if 1 <= seq <= seq_counter:
                accepted_log[seq - 1] = day
        teams = [r[0] for r in c.execute("SELECT team_id FROM teams")]
        tokens = [(t, ca, ac) for t, ca, ac in
                  c.execute("SELECT token, caller, active FROM tokens")]
        deps = []
        dep_map = {}
        dep_initial = []
        for did, tid, crit, wins, last_scan, icrit, iwins in c.execute(
                "SELECT deployment_id, team_id, criticality, windows, last_scan_day, initial_criticality, initial_windows FROM deployments"):
            dep_map[did] = len(deps)
            deps.append([did, tid, crit, json.loads(wins), last_scan, []])
            if icrit is None or iwins is None:
                dep_initial.append([did, crit, json.loads(wins)])
            else:
                dep_initial.append([did, icrit, json.loads(iwins)])
        for did, eco, pkg, ver in c.execute(
                "SELECT deployment_id, ecosystem, package, version FROM deployment_packages"):
            if did in dep_map:
                deps[dep_map[did]][5].append((eco, pkg, ver))
        deps = [tuple(d) for d in deps]
        releases = []
        for eco, p, v, d, yanked, reqs_json in c.execute(
                "SELECT ecosystem, package, version, day, yanked, requires FROM releases ORDER BY rowid"):
            try:
                rq = json.loads(reqs_json) if reqs_json else []
            except Exception:
                rq = []
            releases.append([eco, p, v, d, 1 if yanked else 0, rq])
        advisories = []
        for (aid, eco, pkg, ranges_json, sev, like, pub, exp, amd, wdr,
             pseq, fseq) in c.execute(
                "SELECT advisory_id, ecosystem, package, ranges, severity, likelihood, published_day, exploited_day, amended_day, withdrawn_day, published_seq, flag_seq FROM advisories ORDER BY rowid"):
            advisories.append([aid, eco, pkg, json.loads(ranges_json), sev, like,
                               pub, exp, amd, wdr, pseq, fseq])
        adv_events = []
        for aid, day, seq, ranges_json, sev, cov in c.execute(
                "SELECT advisory_id, day, seq, ranges, severity, covering FROM advisory_events ORDER BY seq"):
            adv_events.append((aid, day, seq, json.loads(ranges_json), sev, cov))
        scans = []
        for sid, did, day, seq, pkgs_text in c.execute(
                "SELECT id, deployment_id, day, seq, packages FROM scans ORDER BY id"):
            if "\x1f" in pkgs_text or pkgs_text.startswith("["):
                data = decode_scan_packages(pkgs_text)
            else:
                data = decode_ref_packages(pkgs_text)
            scans.append((sid, did, day, seq, data))
        changes = []
        for did, day, seq, crit, wins in c.execute(
                "SELECT deployment_id, day, seq, criticality, windows FROM changes ORDER BY id"):
            changes.append((did, day, seq, crit, None if wins is None else json.loads(wins)))
        acceptances = []
        for did, aid, frm, until, day, seq in c.execute(
                "SELECT deployment_id, advisory_id, from_day, until_day, day, seq FROM acceptances ORDER BY id"):
            acceptances.append((did, aid, frm, until, day, seq))
        plans = []
        for day, slots, ups_json in c.execute("SELECT day, slots, upgrades FROM plans ORDER BY day"):
            ups = json.loads(ups_json)
            norm = []
            for u in ups:
                if isinstance(u, dict):
                    norm.append([u["deployment_id"], u.get("ecosystem", "plain"),
                                 u["package"], u["version"]])
                elif len(u) == 4:
                    norm.append([u[0], u[1], u[2], u[3]])
                else:
                    norm.append([u[0], "plain", u[1], u[2]])
            plans.append((day, slots, norm))
        freezes = [(did, frm, until, day) for did, frm, until, day in
                   c.execute("SELECT deployment_id, from_day, until_day, day FROM freezes ORDER BY id")]
        idems = []
        for caller, key, path, bz, status, rz in c.execute(
                "SELECT caller, key, path, body_z, status, response_z FROM idempotency ORDER BY rowid"):
            if not bz.startswith("h:") and not bz.startswith("s:"):
                body = zlib.decompress(base64.b64decode(bz.encode("ascii"))).decode("utf-8")
                bz = "h:" + hash_body(body)
            idems.append((caller, key, path, bz, status, rz))
        state = {
            "highest_day": highest,
            "as_of_floor": floor,
            "scan_floor": scan_floor,
            "known_floor": known_floor,
            "seq_counter": seq_counter,
            "accepted_log": accepted_log,
            "dep_initial": dep_initial,
            "teams": teams,
            "tokens": tokens,
            "deployments": deps,
            "releases": releases,
            "advisories": advisories,
            "advisory_events": adv_events,
            "scans": scans,
            "changes": changes,
            "acceptances": acceptances,
            "plans": plans,
            "freezes": freezes,
            "idempotency": idems,
        }
        self._apply_state(state)

    def _apply_state(self, state):
        self.highest_day = state["highest_day"]
        self.as_of_floor = state.get("as_of_floor", 0)
        self.scan_floor = state.get("scan_floor", 0)
        self.known_floor = state.get("known_floor", 0)
        self.seq_counter = state.get("seq_counter", 0)
        self.accepted_log = list(state.get("accepted_log", ()))
        if len(self.accepted_log) < self.seq_counter:
            self.accepted_log.extend([0] * (self.seq_counter - len(self.accepted_log)))
        self.teams = set(state["teams"])
        self.tokens_state = {}
        self.tokens_cache = {}
        self.tokens_all = set()
        for tok, caller, active in state["tokens"]:
            self.tokens_state[tok] = [caller, active]
            self.tokens_all.add(tok)
            if active:
                self.tokens_cache[tok] = caller
        self.release_list = []
        self.release_index = {}
        self.release_vks = []
        self.release_reqs_parsed = []
        self.pkg_releases = {}
        self.pkg_release_keys = {}
        for idx, rec in enumerate(state["releases"]):
            if len(rec) >= 6:
                eco, pkg, ver, day, yanked, reqs = rec[:6]
            else:
                eco, pkg, ver, day, yanked = rec[:5]
                reqs = []
            vk = parse_version_key(eco, ver)
            self.release_list.append([eco, pkg, ver, day, 1 if yanked else 0, reqs])
            self.release_index[(eco, pkg, vk)] = idx
            self.release_vks.append(vk)
            parsed = []
            for rq in reqs:
                intro = rq["range"]["introduced"]
                fixed = rq["range"]["fixed"]
                parsed.append(((eco, rq["package"]),
                               parse_version_key(eco, intro) if intro is not None else None,
                               parse_version_key(eco, fixed) if fixed is not None else None))
            self.release_reqs_parsed.append(parsed)
            self.pkg_release_keys.setdefault((eco, pkg), set()).add(vk)
            bisect.insort(self.pkg_releases.setdefault((eco, pkg), []), (vk, idx))
        self.adv_by_id = {}
        self.pkg_advs = {}
        self.adv_order = []
        self.adv_index = {}
        self.adv_rows = {}
        events_by_aid = {}
        for ev in state.get("advisory_events", ()):
            aid, day, seq, ranges, sev, cov = ev
            events_by_aid.setdefault(aid, []).append(
                (day, seq, ranges, sev, cov))
        for adv_rec in state["advisories"]:
            if len(adv_rec) >= 12:
                (aid, eco, pkg, ranges, sev, like, pub, exp, amd, wdr,
                 pseq, fseq) = adv_rec[:12]
            else:
                aid, eco, pkg, ranges, sev, like, pub, exp = adv_rec[:8]
                amd = wdr = None
                pseq = 0
                fseq = 0 if exp is not None else None
            evs = events_by_aid.pop(aid, None)
            if not evs:
                evs = [(pub, pseq or 0, ranges, sev, 1)]
                if wdr is not None:
                    evs.append((wdr, (pseq or 0) + 1, ranges, sev, 0))
            evs_fixed = []
            for eday, eseq, eranges, esev, ecov in evs:
                evs_fixed.append((eday, eseq, eranges,
                                  parse_ranges_parsed(eranges, eco), esev, ecov))
            evs_fixed.sort(key=lambda e: (e[0], e[1]))
            self.adv_order.append(aid)
            self.adv_index[aid] = len(self.adv_order) - 1
            self.adv_rows[aid] = [aid, eco, pkg, ranges, sev, like, pub, exp,
                                  amd, wdr, pseq, fseq]
            lst = self.pkg_advs.setdefault((eco, pkg), [])
            self.adv_by_id[aid] = {
                "id": aid, "ecosystem": eco, "package": pkg, "ranges": ranges,
                "ranges_parsed": parse_ranges_parsed(ranges, eco),
                "severity": sev, "likelihood": like, "published_day": pub,
                "exploited_day": exp, "amended_day": amd, "withdrawn_day": wdr,
                "published_seq": pseq, "flag_seq": fseq,
                "timeline": evs_fixed,
                "timeline_days": [e[0] for e in evs_fixed],
                "idx": len(lst)}
            lst.append(aid)
        self.dep_order = sorted(d[0] for d in state["deployments"])
        self.dep_index = {did: i for i, did in enumerate(self.dep_order)}
        self.dep_info = {}
        self.dep_pkgs = {}
        self.team_of_dep = {}
        self.pkg_running = {}
        initial_map = {}
        for item in state.get("dep_initial", ()):
            if len(item) == 3:
                initial_map[item[0]] = [item[1], list(item[2])]
        self.dep_initial = {}
        self.dep_last_scan = {}
        stored_pkg_maps = {}
        for did, tid, crit, wlist, last_scan, pkgs in state["deployments"]:
            mask = 0
            for w in wlist:
                mask |= 1 << w
            self.dep_info[did] = [crit, mask, list(wlist)]
            self.dep_last_scan[did] = last_scan
            self.team_of_dep[did] = tid
            if did in initial_map:
                self.dep_initial[did] = [initial_map[did][0], list(initial_map[did][1])]
            else:
                self.dep_initial[did] = [crit, list(wlist)]
            pmap = {}
            for eco, pname, ver in pkgs:
                pmap[(eco, pname)] = ver
            stored_pkg_maps[did] = pmap
        self.scan_rows = []
        self.scan_by_id = {}
        self.scan_sorted = {}
        self.scans_by_seq = []
        dep_index = self.dep_index
        rel_index = self.release_index
        rel_list = self.release_list
        ref_cache = {}
        for idx, rec in enumerate(state["scans"]):
            if len(rec) == 5:
                sid, did, day, seq, payload = rec
            else:
                sid = idx + 1
                did, day, payload = rec[:3]
                seq = 0
            if payload and (type(payload[0]) is int or
                            (isinstance(payload[0], list) and len(payload[0]) == 2)):
                refs = payload
            else:
                refs = []
                for eco, pname, ver in payload:
                    key = (eco, pname, ver)
                    ref = ref_cache.get(key)
                    if ref is None:
                        ri = rel_index[(eco, pname, parse_version_key(eco, ver))]
                        ref = ri if rel_list[ri][2] == ver else [ri, ver]
                        ref_cache[key] = ref
                    refs.append(ref)
            self.scan_by_id[sid] = (did, day, refs)
            self.scan_rows.append([dep_index[did], day, seq, refs])
            pmap = {}
            for ref in refs:
                eco, pname, ver = self._ref_entry(ref)
                pmap[(eco, pname)] = ver
            self.scan_sorted.setdefault(did, []).append((day, seq, refs, pmap))
            self.scans_by_seq.append((seq, did, day))
        for did, lst in self.scan_sorted.items():
            lst.sort(key=lambda x: (x[0], x[1]))
        self.scans_by_seq.sort(key=lambda x: x[0])
        self.change_rows = []
        self.dep_change_hist = {}
        for rec in state["changes"]:
            if len(rec) == 5:
                did, day, seq, crit, wins = rec
            else:
                did, day, crit, wins = rec
                seq = 0
            self.change_rows.append([dep_index[did], day, seq, crit, wins])
            self.dep_change_hist.setdefault(did, []).append((day, seq, crit, wins))
        for did, lst in self.dep_change_hist.items():
            lst.sort(key=lambda x: (x[0], x[1]))
        self.acceptance_rows = []
        self.acc_by_pair = {}
        for rec in state.get("acceptances", ()):
            did, aid, frm, until, day, seq = rec
            self.acceptance_rows.append([did, aid, frm, until, day, seq])
            self.acc_by_pair.setdefault((did, aid), []).append((frm, until, seq))
        self.plan_days = set()
        self.plan_rows = []
        self.plan_by_day = {}
        for day, slots, ups in state["plans"]:
            self.plan_days.add(day)
            uidx = []
            for did, eco, pname, ver in ups:
                ri = rel_index[(eco, pname, parse_version_key(eco, ver))]
                uidx.append([dep_index[did], ri])
            self.plan_rows.append([day, slots, uidx])
            self.plan_by_day[day] = (slots, uidx)
        self.freeze_rows = []
        self.dep_freezes = {}
        for did, frm, until, day in state.get("freezes", ()):
            self.freeze_rows.append([dep_index[did], frm, until, day])
            self.dep_freezes.setdefault(did, []).append((frm, until))
        self.idem_rows = {}
        for caller, key, path, bz, status, rz in state["idempotency"]:
            bh = bz[2:] if (bz.startswith("h:") or bz.startswith("s:")) else bz
            self.idem_rows[(caller, key)] = [caller, key, path, bh, status, rz]
        for did in self.dep_order:
            srt = self.scan_sorted.get(did)
            if srt:
                stored_pkg_maps[did] = dict(srt[-1][3])
                self.dep_last_scan[did] = srt[-1][0]
            pmap = stored_pkg_maps[did]
            self.dep_pkgs[did] = pmap
            for pkey, ver in pmap.items():
                self.pkg_running.setdefault(pkey, {})[did] = ver
        self.mask_cache = {}
        self.pkg_plan_cache = {}
        self.summary_cache = None
        self.export_cache = None
        self.read_cache = {}
        self.via_current_cache = {}
        self.hist_rows_cache = {}
        self.hist_summary_cache = {}
        self.known_rows_cache = {}
        self.hist_state_cache = {}
        self.current_rows_cache = None
        self.cutoff_cache = {}
        self.frag_clean = not bool(state["scans"] or state["idempotency"])
        self.scan_str = []
        self.idem_str = {}
        self._scan_prev_refs = {}
        self.dep_intervals = {did: [] for did in self.dep_order}
        self.open_iv = {}
        seed = state.get("seed_intervals")
        if seed is not None:
            for item in seed:
                did, aid, opened, closed = item
                if did not in self.dep_intervals or aid not in self.adv_by_id:
                    continue
                iv = [aid, opened, closed]
                self.dep_intervals[did].append(iv)
                if closed is None:
                    self.open_iv[(did, aid)] = iv
        else:
            self._recompute_all_intervals()

    def _recompute_dep_intervals_data(self, did, cutoff=None, max_day=None):
        scans = self.scan_sorted.get(did)
        if not scans:
            return []
        sfiltered = []
        pkgs_ever = set()
        for day, seq, refs, pmap in scans:
            if max_day is not None and day > max_day:
                continue
            if cutoff is not None and seq >= cutoff:
                continue
            sfiltered.append((day, seq, pmap))
            pkgs_ever.update(pmap.keys())
        if not sfiltered:
            return []
        events = []
        advs_seen = set()
        for pkey in pkgs_ever:
            for aid in self.pkg_advs.get(pkey, ()):
                if aid in advs_seen:
                    continue
                advs_seen.add(aid)
                adv = self.adv_by_id[aid]
                for ev in adv["timeline"]:
                    eday, eseq, eranges, eparsed, esev, ecov = ev
                    if max_day is not None and eday > max_day:
                        continue
                    if cutoff is not None and eseq >= cutoff:
                        continue
                    events.append((eday, eseq, 1, aid, ecov, eparsed))
        for day, seq, pmap in sfiltered:
            events.append((day, seq, 0, pmap, None, None))
        events.sort(key=lambda e: (e[0], e[1]))
        adv_state = {}
        pmap = {}
        open_local = {}
        intervals = []
        pkg_advs = self.pkg_advs
        adv_by_id = self.adv_by_id
        for eday, eseq, typ, payload, cov, parsed in events:
            if typ == 0:
                new_pmap = payload
                affected = set(pmap) | set(new_pmap)
                for pkey in affected:
                    oldv = pmap.get(pkey)
                    newv = new_pmap.get(pkey)
                    if oldv == newv:
                        continue
                    eco, pkg = pkey
                    for aid in pkg_advs.get(pkey, ()):
                        st = adv_state.get(aid)
                        if st is None or not st[0]:
                            new_exposed = False
                        elif newv is None:
                            new_exposed = False
                        else:
                            try:
                                vk = parse_version_key(eco, newv)
                                new_exposed = inside_parsed(vk, st[1])
                            except Exception:
                                new_exposed = False
                        if new_exposed:
                            if aid not in open_local:
                                iv = [aid, eday, None]
                                open_local[aid] = iv
                                intervals.append(iv)
                        else:
                            iv = open_local.pop(aid, None)
                            if iv is not None:
                                iv[2] = eday
                pmap = new_pmap
            else:
                aid = payload
                adv_state[aid] = (cov == 1, parsed)
                adv = adv_by_id[aid]
                pkey = (adv["ecosystem"], adv["package"])
                ver = pmap.get(pkey)
                new_exposed = False
                if cov == 1 and ver is not None:
                    try:
                        vk = parse_version_key(pkey[0], ver)
                        new_exposed = inside_parsed(vk, parsed)
                    except Exception:
                        new_exposed = False
                if new_exposed:
                    if aid not in open_local:
                        iv = [aid, eday, None]
                        open_local[aid] = iv
                        intervals.append(iv)
                else:
                    iv = open_local.pop(aid, None)
                    if iv is not None:
                        iv[2] = eday
        return [iv for iv in intervals if iv[2] is None or iv[2] > iv[1]]

    def _recompute_all_intervals(self):
        self.dep_intervals = {did: [] for did in self.dep_order}
        self.open_iv = {}
        for did in self.dep_order:
            ivs = self._recompute_dep_intervals_data(did, None, None)
            self.dep_intervals[did] = ivs
            for iv in ivs:
                if iv[2] is None:
                    self.open_iv[(did, iv[0])] = iv
        self.current_rows_cache = None
        self.hist_rows_cache = {}
        self.hist_summary_cache = {}
        self.known_rows_cache = {}
        self.summary_cache = None

    def _recompute_dep_current(self, did):
        old_open = [(k, v) for k, v in self.open_iv.items() if k[0] == did]
        for k, _iv in old_open:
            del self.open_iv[k]
        ivs = self._recompute_dep_intervals_data(did, None, None)
        self.dep_intervals[did] = ivs
        for iv in ivs:
            if iv[2] is None:
                self.open_iv[(did, iv[0])] = iv
        self._invalidate_rows_caches()

    def _open_at(self, did, aid, day):
        if (did, aid) in self.open_iv:
            return
        iv = [aid, day, None]
        self.dep_intervals.setdefault(did, []).append(iv)
        self.open_iv[(did, aid)] = iv
        self.current_rows_cache = None

    def _close_at(self, did, aid, day):
        iv = self.open_iv.pop((did, aid), None)
        if iv is not None:
            iv[2] = day
            self.current_rows_cache = None

    def _set_current_packages(self, did, new_pmap):
        old_pmap = self.dep_pkgs.get(did, {})
        if old_pmap == new_pmap:
            return
        running = self.pkg_running
        for pkey in old_pmap:
            if pkey not in new_pmap:
                pmap = running.get(pkey)
                if pmap is not None:
                    pmap.pop(did, None)
                    if not pmap:
                        del running[pkey]
        for pkey, ver in new_pmap.items():
            running.setdefault(pkey, {})[did] = ver
        self.dep_pkgs[did] = dict(new_pmap)
        self.via_current_cache.pop(did, None)

    def _apply_scan_normal(self, did, day, old_pmap, new_pmap):
        affected = set(old_pmap) | set(new_pmap)
        for pkey in affected:
            oldv = old_pmap.get(pkey)
            newv = new_pmap.get(pkey)
            if oldv == newv:
                continue
            eco, pkg = pkey
            for aid in self.pkg_advs.get(pkey, ()):
                adv = self.adv_by_id[aid]
                if adv["withdrawn_day"] is not None or newv is None:
                    new_exposed = False
                else:
                    try:
                        vk = parse_version_key(eco, newv)
                        new_exposed = inside_parsed(vk, adv["ranges_parsed"])
                    except Exception:
                        new_exposed = False
                if new_exposed:
                    self._open_at(did, aid, day)
                else:
                    self._close_at(did, aid, day)

    def _invalidate_summary_caches(self):
        self.summary_cache = None
        self.hist_summary_cache = {}
        self.cutoff_cache = {}

    def _invalidate_rows_caches(self):
        self.current_rows_cache = None
        self.hist_rows_cache = {}
        self.known_rows_cache = {}
        self.hist_state_cache = {}

    def _invalidate_read_caches(self):
        self._invalidate_summary_caches()
        self._invalidate_rows_caches()
        self.read_cache = {}

    def _rel_ref(self, eco, pkg, ver):
        ri = self.release_index[(eco, pkg, parse_version_key(eco, ver))]
        if self.release_list[ri][2] == ver:
            return ri
        return [ri, ver]

    def _ref_entry(self, ref):
        if isinstance(ref, list):
            rel = self.release_list[ref[0]]
            return (rel[0], rel[1], ref[1])
        rel = self.release_list[ref]
        return (rel[0], rel[1], rel[2])

    def _is_frozen(self, deployment_id, day):
        blocks = self.dep_freezes.get(deployment_id)
        if not blocks:
            return False
        for frm, until in blocks:
            if frm <= day <= until:
                return True
        return False

    @staticmethod
    def _scan_delta_row(row, prev):
        didx, day, seq, refs = row
        if prev is None or len(prev) != len(refs):
            return [didx, day, seq, 0, refs]
        changes = []
        for i in range(len(refs)):
            if refs[i] != prev[i]:
                changes.append([i, refs[i]])
        if len(changes) * 2 < len(refs):
            return [didx, day, seq, 1, changes]
        return [didx, day, seq, 0, refs]

    def _idem_export_row(self, row):
        caller, kid, path, bh, status, resp = row
        bh16 = bh[:16]
        if resp.startswith("@R|"):
            recipe = resp[3:]
            parts = recipe.split("|")
            kind = parts[0]
            if kind == "S":
                return ["s", kid, bh16, int(parts[1]), int(parts[2]), parts[3]]
            if kind == "R":
                return ["r", kid, bh16, int(parts[1])]
            if kind == "r":
                return ["r0", kid, bh16, int(parts[1])]
            if kind == "A":
                return ["a", kid, bh16, parts[1]]
            if kind == "X":
                return ["x", kid, bh16, parts[1], int(parts[2])]
            if kind == "P":
                return ["p", kid, bh16, int(parts[1])]
        return ["g", caller, kid, path, bh16, status, resp]

    def _put_idem_row(self, key, row):
        self.idem_rows[key] = row
        if self.frag_clean:
            self.idem_str[key] = dumps(self._idem_export_row(row))

    def ensure_export_fragments(self):
        if self.frag_clean:
            return
        self.scan_str = []
        prev = {}
        for row in self.scan_rows:
            didx = row[0]
            drow = self._scan_delta_row(row, prev.get(didx))
            self.scan_str.append(dumps(drow))
            prev[didx] = row[3]
        self._scan_prev_refs = prev
        self.idem_str = {key: dumps(self._idem_export_row(row))
                         for key, row in self.idem_rows.items()}
        self.frag_clean = True

    def _replay_recipe(self, recipe):
        parts = recipe.split("|")
        if parts[0] == "S":
            sid = int(parts[1])
            crit = int(parts[2])
            wins = [int(x) for x in parts[3].split(",") if x != ""]
            did, day, refs = self.scan_by_id[sid]
            entries = [self._ref_entry(ref) for ref in refs]
            entries.sort(key=lambda e: (e[0], e[1]))
            packages = [{"ecosystem": e, "package": p, "version": v}
                        for e, p, v in entries]
            return dumps({"deployment": {
                "deployment_id": did,
                "team_id": self.team_of_dep[did],
                "criticality": crit,
                "windows": wins,
                "packages": packages,
                "last_scan_day": day,
            }})
        if parts[0] == "R":
            idx = int(parts[1])
            rel = self.release_list[idx]
            return dumps({"release": {
                "ecosystem": rel[0], "package": rel[1],
                "version": rel[2], "day": rel[3],
                "requires": rel[5],
            }})
        if parts[0] == "r":
            idx = int(parts[1])
            rel = self.release_list[idx]
            return dumps({"release": {
                "ecosystem": rel[0], "package": rel[1],
                "version": rel[2], "day": rel[3],
            }})
        if parts[0] == "A":
            aid = parts[1]
            adv = self.adv_by_id[aid]
            return dumps({"advisory": {
                "advisory_id": aid,
                "ecosystem": adv["ecosystem"],
                "package": adv["package"],
                "ranges": adv["ranges"],
                "severity": adv["severity"],
                "likelihood": adv["likelihood"],
                "published_day": adv["published_day"],
                "exploited_day": None,
            }})
        if parts[0] == "X":
            aid = parts[1]
            day = int(parts[2])
            adv = self.adv_by_id[aid]
            return dumps({"advisory": {
                "advisory_id": aid,
                "ecosystem": adv["ecosystem"],
                "package": adv["package"],
                "ranges": adv["ranges"],
                "severity": adv["severity"],
                "likelihood": adv["likelihood"],
                "published_day": adv["published_day"],
                "exploited_day": day,
            }})
        if parts[0] == "P":
            day = int(parts[1])
            slots, uidx = self.plan_by_day[day]
            upgrades = []
            for di, ri in uidx:
                rel = self.release_list[ri]
                upgrades.append({
                    "deployment_id": self.dep_order[di],
                    "ecosystem": rel[0],
                    "package": rel[1],
                    "version": rel[2],
                })
            return dumps({"plan": {"day": day, "slots": slots,
                                   "upgrades": upgrades}})
        raise ValueError("unknown replay recipe")

    def get_highest_day(self):
        return self.highest_day

    def set_highest_day(self, day):
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('highest_day', ?)", (str(day),))
        if day != self.highest_day:
            self.summary_cache = None
        self.highest_day = day

    def authenticate(self, header):
        if not isinstance(header, str):
            raise ApiError(401, "unauthenticated", "missing token")
        parts = header.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
            raise ApiError(401, "unauthenticated", "missing token")
        token = parts[1]
        caller = self.tokens_cache.get(token)
        if caller is None:
            raise ApiError(401, "unauthenticated", "unknown token")
        return caller

    def caller_kind(self, caller):
        if caller.startswith("role:"):
            return caller[5:], None
        if caller.startswith("team:"):
            return "team", caller[5:]
        return None, None

    def permitted(self, route, caller):
        kind, _team = self.caller_kind(caller)
        if route in ("tokens", "advisory_get", "deployment_changes", "plans_create", "summary"):
            return kind == "ops"
        if route in ("releases", "advisories_create", "advisory_exploited",
                     "advisory_amendments", "advisory_withdrawal", "yanks"):
            return kind == "feed"
        if route == "deployment_scans":
            return kind == "scanner"
        if route in ("deployment_get", "exposures_list", "freezes", "acceptances"):
            return kind in ("ops", "team")
        return False

    def route_for(self, method, path):
        segs = path.split("/")
        if method == "GET":
            if path == "/health":
                return ("health", {})
            if path == "/dashboard":
                return ("dashboard", {})
            if path == "/_test/export":
                return ("test_export", {})
            if path == "/exposures":
                return ("exposures_list", {})
            if path == "/summary":
                return ("summary", {})
            if len(segs) == 3 and segs[0] == "" and segs[1] == "deployments" and segs[2]:
                return ("deployment_get", {"deployment_id": segs[2]})
            if len(segs) == 3 and segs[0] == "" and segs[1] == "advisories" and segs[2]:
                return ("advisory_get", {"advisory_id": segs[2]})
        if method == "POST":
            if path == "/_test/reset":
                return ("test_reset", {})
            if path == "/_test/import":
                return ("test_import", {})
            if path == "/tokens":
                return ("tokens", {})
            if path == "/releases":
                return ("releases", {})
            if path == "/advisories":
                return ("advisories_create", {})
            if path == "/plans":
                return ("plans_create", {})
            if path == "/yanks":
                return ("yanks", {})
            if path == "/freezes":
                return ("freezes", {})
            if path == "/acceptances":
                return ("acceptances", {})
            if len(segs) == 4 and segs[0] == "" and segs[1] == "advisories" and segs[2] and segs[3] == "exploited":
                return ("advisory_exploited", {"advisory_id": segs[2]})
            if len(segs) == 4 and segs[0] == "" and segs[1] == "advisories" and segs[2] and segs[3] == "amendments":
                return ("advisory_amendments", {"advisory_id": segs[2]})
            if len(segs) == 4 and segs[0] == "" and segs[1] == "advisories" and segs[2] and segs[3] == "withdrawal":
                return ("advisory_withdrawal", {"advisory_id": segs[2]})
            if len(segs) == 4 and segs[0] == "" and segs[1] == "deployments" and segs[2]:
                if segs[3] == "scans":
                    return ("deployment_scans", {"deployment_id": segs[2]})
                if segs[3] == "changes":
                    return ("deployment_changes", {"deployment_id": segs[2]})
        return None

    def handle(self, method, target, headers, read_body):
        parsed = urlsplit(target)
        path = parsed.path
        query = parsed.query
        route = self.route_for(method, path)
        if route is not None and route[0] == "health":
            return 200, dumps({"status": "ok"})
        if route is not None and route[0] == "dashboard":
            return 200, DASHBOARD_HTML
        if route is not None and route[0] in ("test_reset", "test_export", "test_import"):
            self.lock.acquire_write()
            try:
                return self.handle_route(route[0], route[1], None, query, headers, read_body)
            except ValidationError as exc:
                return 422, dumps({"error": {"code": "validation_failed", "message": str(exc)}})
            except ApiError as exc:
                return exc.status, error_text(exc.code, exc.message)
            except Exception:
                traceback.print_exc()
                return 500, error_text("internal_error", "internal error")
            finally:
                self.lock.release_write()
        name = route[0] if route is not None else None
        read_routes = ("deployment_get", "advisory_get", "exposures_list", "summary")
        if route is not None and name in read_routes:
            self.lock.acquire_read()
            release = self.lock.release_read
        else:
            self.lock.acquire_write()
            release = self.lock.release_write
        try:
            caller = self.authenticate(headers.get("Authorization"))
            if route is None:
                return 404, error_text("not_found", "not found")
            name, params = route
            if not self.permitted(name, caller):
                return 403, error_text("forbidden", "forbidden")
            if name in read_routes:
                ck = (caller, target)
                with self.cache_lock:
                    cached = self.read_cache.get(ck)
                    if cached is not None:
                        return 200, cached
                    res = self.handle_route(name, params, caller, query, headers, read_body)
                    if res[0] == 200:
                        if len(self.read_cache) > 256:
                            self.read_cache.clear()
                        self.read_cache[ck] = res[1]
                    return res
            return self.handle_route(name, params, caller, query, headers, read_body)
        except ValidationError as exc:
            return 422, dumps({"error": {"code": "validation_failed", "message": str(exc)}})
        except ApiError as exc:
            return exc.status, error_text(exc.code, exc.message)
        except Exception:
            traceback.print_exc()
            return 500, error_text("internal_error", "internal error")
        finally:
            release()

    def handle_route(self, name, params, caller, query, headers, read_body):
        if name == "health":
            return 200, dumps({"status": "ok"})
        if name == "dashboard":
            return 200, DASHBOARD_HTML
        if name == "test_reset":
            return self.do_reset(read_body)
        if name == "test_export":
            return self.do_export()
        if name == "test_import":
            return self.do_import(read_body)
        if name == "tokens":
            return self.do_tokens(caller, headers, read_body)
        if name == "releases":
            return self.do_releases(caller, headers, read_body)
        if name == "advisories_create":
            return self.do_advisories_create(caller, headers, read_body)
        if name == "advisory_exploited":
            return self.do_advisory_exploited(caller, params["advisory_id"], headers, read_body)
        if name == "advisory_amendments":
            return self.do_advisory_amendments(caller, params["advisory_id"], headers, read_body)
        if name == "advisory_withdrawal":
            return self.do_advisory_withdrawal(caller, params["advisory_id"], headers, read_body)
        if name == "acceptances":
            return self.do_acceptances(caller, headers, read_body)
        if name == "advisory_get":
            return self.do_advisory_get(params["advisory_id"])
        if name == "deployment_scans":
            return self.do_deployment_scans(caller, params["deployment_id"], headers, read_body)
        if name == "deployment_changes":
            return self.do_deployment_changes(caller, params["deployment_id"], headers, read_body)
        if name == "deployment_get":
            return self.do_deployment_get(caller, params["deployment_id"], query)
        if name == "exposures_list":
            return self.do_exposures_list(caller, query)
        if name == "plans_create":
            return self.do_plans_create(caller, headers, read_body)
        if name == "yanks":
            return self.do_yanks(caller, headers, read_body)
        if name == "freezes":
            return self.do_freezes(caller, headers, read_body)
        if name == "summary":
            return self.do_summary(query)
        raise ApiError(404, "not_found", "not found")

    def read_json(self, read_body):
        raw = read_body()
        return parse_json_object(raw)

    def do_reset(self, read_body):
        body = self.read_json(read_body)
        require_exact(body, ("teams", "deployments", "feed_token", "scanner_token", "ops_token"))
        teams = body["teams"]
        deployments = body["deployments"]
        if not isinstance(teams, list) or not isinstance(deployments, list):
            raise ValidationError("teams and deployments must be lists")
        feed_token = body["feed_token"]
        scanner_token = body["scanner_token"]
        ops_token = body["ops_token"]
        for tok in (feed_token, scanner_token, ops_token):
            if not isinstance(tok, str) or tok == "":
                raise ValidationError("token must be a non-empty string")
        all_tokens = [feed_token, scanner_token, ops_token]
        parsed_teams = []
        team_ids = set()
        for item in teams:
            require_exact(item, ("team_id", "token"))
            tid = validate_id(item["team_id"])
            tok = item["token"]
            if not isinstance(tok, str) or tok == "":
                raise ValidationError("token must be a non-empty string")
            if tid in team_ids:
                raise ValidationError("duplicate team_id")
            team_ids.add(tid)
            all_tokens.append(tok)
            parsed_teams.append((tid, tok))
        if len(set(all_tokens)) != len(all_tokens):
            raise ValidationError("tokens must be unique")
        parsed_deployments = []
        dep_ids = set()
        for item in deployments:
            require_exact(item, ("deployment_id", "team_id", "criticality", "windows"))
            did = validate_id(item["deployment_id"])
            tid = validate_id(item["team_id"])
            if did in dep_ids:
                raise ValidationError("duplicate deployment_id")
            if tid not in team_ids:
                raise ValidationError("deployment references unknown team")
            crit = validate_int_range(item["criticality"], 1, 5)
            windows = validate_windows(item["windows"])
            dep_ids.add(did)
            parsed_deployments.append((did, tid, crit, windows))
        c = self.conn
        c.execute("BEGIN IMMEDIATE")
        try:
            for table in ("idempotency", "plans", "exposures", "changes", "scans",
                          "advisories", "advisory_events", "acceptances", "accepted_log",
                          "releases", "deployment_packages",
                          "deployments", "tokens", "teams", "freezes"):
                c.execute(f"DELETE FROM {table}")
            c.execute("DELETE FROM sqlite_sequence")
            for key in ("as_of_floor", "scan_floor", "known_floor", "seq_counter"):
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, '0')", (key,))
            for tid, tok in parsed_teams:
                c.execute("INSERT INTO teams(team_id) VALUES(?)", (tid,))
                c.execute("INSERT INTO tokens(token, caller, active) VALUES(?, ?, 1)", (tok, f"team:{tid}"))
            c.execute("INSERT INTO tokens(token, caller, active) VALUES(?, 'role:feed', 1)", (feed_token,))
            c.execute("INSERT INTO tokens(token, caller, active) VALUES(?, 'role:scanner', 1)", (scanner_token,))
            c.execute("INSERT INTO tokens(token, caller, active) VALUES(?, 'role:ops', 1)", (ops_token,))
            for did, tid, crit, windows in parsed_deployments:
                wjson = dumps(windows)
                c.execute("INSERT INTO deployments(deployment_id, team_id, criticality, windows, last_scan_day, initial_criticality, initial_windows) VALUES(?, ?, ?, ?, NULL, ?, ?)",
                          (did, tid, crit, wjson, crit, wjson))
            self.set_highest_day(0)
            self.as_of_floor = 0
            self.scan_floor = 0
            self.known_floor = 0
            self.seq_counter = 0
            self.accepted_log = []
            self.cur_seq = 0
            c.execute("COMMIT")
            self._load_caches()
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            c.execute("ROLLBACK")
            raise
        return 204, None

    def _json_array(self, sql):
        row = self.conn.execute(sql).fetchone()
        return row[0] if row and row[0] is not None else "[]"

    def do_export(self):
        if self.export_cache is not None:
            return 200, self.export_cache
        gc_was = gc.isenabled()
        gc.disable()
        try:
            tok_rows = [[tok, c[0], c[1]] for tok, c in sorted(self.tokens_state.items())]
            dep_rows = []
            dep_pkgs = self.dep_pkgs
            dep_info = self.dep_info
            team_of_dep = self.team_of_dep
            dep_last_scan = self.dep_last_scan
            ref_cache = {}
            for did in self.dep_order:
                info = dep_info[did]
                pkgs = dep_pkgs.get(did, {})
                refs = []
                for eco, pname in sorted(pkgs):
                    ver = pkgs[(eco, pname)]
                    key = (eco, pname, ver)
                    ref = ref_cache.get(key)
                    if ref is None:
                        ref = self._rel_ref(eco, pname, ver)
                        ref_cache[key] = ref
                    refs.append(ref)
                dep_rows.append([did, team_of_dep[did], info[0], info[2],
                                 dep_last_scan.get(did), refs])
            self.ensure_export_fragments()
            dep_initial = [[did, self.dep_initial[did][0],
                            list(self.dep_initial[did][1])]
                           for did in self.dep_order]
            adv_events_out = []
            for aid in self.adv_order:
                adv = self.adv_by_id[aid]
                for ev in adv["timeline"]:
                    eday, eseq, eranges, _eparsed, esev, ecov = ev
                    adv_events_out.append([aid, eday, eseq, eranges, esev, ecov])
            parts = [
                '{"highest_day":', str(self.highest_day),
                ',"as_of_floor":', str(self.as_of_floor),
                ',"scan_floor":', str(self.scan_floor),
                ',"known_floor":', str(self.known_floor),
                ',"seq_counter":', str(self.seq_counter),
                ',"accepted_log":', dumps(self.accepted_log),
                ',"teams":', dumps(sorted(self.teams)),
                ',"tokens":', dumps(tok_rows),
                ',"deployments":', dumps(dep_rows),
                ',"dep_initial":', dumps(dep_initial),
                ',"releases":', dumps(self.release_list),
                ',"advisories":', dumps([self.adv_rows[aid] for aid in self.adv_order]),
                ',"advisory_events":', dumps(adv_events_out),
                ',"scans":[', ",".join(self.scan_str), ']',
                ',"changes":', dumps(self.change_rows),
                ',"acceptances":', dumps(self.acceptance_rows),
                ',"plans":', dumps(self.plan_rows),
                ',"freezes":', dumps(self.freeze_rows),
                ',"idempotency":[', ",".join(self.idem_str.values()), ']}',
            ]
            payload_text = "".join(parts)
            raw_payload = payload_text.encode("utf-8")
            checksum = hashlib.blake2b(raw_payload, digest_size=16).hexdigest()
            data = base64.b64encode(zlib.compress(raw_payload, 1)).decode("ascii")
            text = "".join(['{"format":"', EXPORT_FORMAT_STAGE4,
                            '","encoding":"zlib+b64","data":"', data,
                            '","checksum":"', checksum, '"}'])
            self.export_cache = text
            return 200, text
        finally:
            if gc_was:
                gc.enable()

    def validate_export_doc(self, doc, raw=None):
        if not isinstance(doc, dict):
            raise ValidationError("body must be an object")
        fmt = doc.get("format")
        if fmt in (EXPORT_FORMAT_STAGE2, EXPORT_FORMAT_STAGE3, EXPORT_FORMAT_STAGE4):
            require_exact(doc, ("format", "encoding", "data", "checksum"))
            data = doc["data"]
            checksum = doc["checksum"]
            if not isinstance(data, str) or not isinstance(checksum, str):
                raise ValidationError("invalid export document")
            if doc["encoding"] == "zlib+b64" and fmt in (EXPORT_FORMAT_STAGE2, EXPORT_FORMAT_STAGE3, EXPORT_FORMAT_STAGE4):
                try:
                    payload_bytes = decode_zlib_b64_strict(data)
                    if hashlib.blake2b(payload_bytes, digest_size=16).hexdigest() != checksum:
                        raise ValidationError("invalid export checksum")
                    payload = json.loads(payload_bytes.decode("utf-8"),
                                         parse_constant=lambda _x: (_ for _ in ()).throw(ValueError()))
                except ValidationError:
                    raise
                except Exception:
                    raise ValidationError("invalid export document")
                if not isinstance(payload, dict):
                    raise ValidationError("invalid export payload")
                if fmt == EXPORT_FORMAT_STAGE4:
                    return self._validate_export_stage4(payload)
                if fmt == EXPORT_FORMAT_STAGE3:
                    return self._validate_export_stage3(payload)
                return self._validate_export_stage2(payload)
            if doc["encoding"] == "base64" and fmt in (EXPORT_FORMAT_STAGE2, EXPORT_FORMAT_STAGE3):
                try:
                    payload_bytes = base64.b64decode(data.encode("ascii"), validate=True)
                    if hashlib.sha256(payload_bytes).hexdigest() != checksum:
                        raise ValidationError("invalid export checksum")
                    payload = json.loads(payload_bytes.decode("utf-8"),
                                         parse_constant=lambda _x: (_ for _ in ()).throw(ValueError()))
                except ValidationError:
                    raise
                except Exception:
                    raise ValidationError("invalid export document")
                if not isinstance(payload, dict):
                    raise ValidationError("invalid export payload")
                if fmt == EXPORT_FORMAT_STAGE3:
                    return self._validate_export_stage3_legacy(payload)
                return self._validate_export_stage2_alt(payload)
            raise ValidationError("unknown export format")
        if fmt == EXPORT_FORMAT_STAGE1_V3:
            require_exact(doc, ("format", "payload", "checksum"))
            payload = doc["payload"]
            checksum = doc["checksum"]
            if not isinstance(payload, dict) or not isinstance(checksum, str):
                raise ValidationError("invalid export document")
            if not raw_checksum_matches(raw, fmt, checksum):
                canonical = json.dumps(payload, separators=(",", ":"),
                                       ensure_ascii=False, check_circular=False)
                if hashlib.blake2b(canonical.encode("utf-8"),
                                   digest_size=16).hexdigest() != checksum:
                    raise ValidationError("invalid export checksum")
            return self._validate_export_v3(payload)
        require_exact(doc, ("format", "encoding", "data", "checksum"))
        if fmt != EXPORT_FORMAT_STAGE1 or doc["encoding"] != "base64":
            raise ValidationError("unknown export format")
        return self._validate_export_v1(doc)

    def _validate_export_ref(self, ref, rel_objs):
        if type(ref) is int:
            if not (0 <= ref < len(rel_objs)):
                raise ValidationError("invalid package reference")
            rel = rel_objs[ref]
            return (rel[0], rel[1], rel[2])
        if isinstance(ref, list) and len(ref) == 2 and type(ref[0]) is int:
            idx = ref[0]
            if not (0 <= idx < len(rel_objs)):
                raise ValidationError("invalid package reference")
            rel = rel_objs[idx]
            eco, pkg, released = rel[0], rel[1], rel[2]
            ver = ref[1]
            validate_version(eco, ver)
            if parse_version_key(eco, ver) != parse_version_key(eco, released):
                raise ValidationError("invalid package reference version")
            return (eco, pkg, ver)
        raise ValidationError("invalid package reference")

    def _validate_export_stage2(self, payload):
        require_exact(payload, ("highest_day", "teams", "tokens", "deployments", "releases",
                                "advisories", "scans", "changes", "exposures", "plans",
                                "freezes", "idempotency"))
        try:
            highest_day = payload["highest_day"]
            if type(highest_day) is not int or highest_day < 0:
                raise ValidationError("invalid day")
            teams = list(payload["teams"])
            team_set = set()
            for t in teams:
                validate_id(t)
                if t in team_set:
                    raise ValidationError("duplicate team")
                team_set.add(t)
            parsed_tokens = [(t[0], t[1], t[2]) for t in payload["tokens"]]
            parsed_releases = []
            rel_objs = []
            rel_ver = []
            seen_rel = set()
            for r in payload["releases"]:
                eco = validate_ecosystem(r[0])
                pname = validate_package(r[1])
                validate_version(eco, r[2])
                vk = parse_version_key(eco, r[2])
                key = (eco, pname, vk)
                if key in seen_rel:
                    raise ValidationError("duplicate release")
                seen_rel.add(key)
                parsed_releases.append((eco, pname, r[2], r[3], r[4]))
                rel_objs.append((eco, pname, r[2]))
                rel_ver.append(r[2])
            nrel = len(rel_objs)
            resolved_refs = list(rel_objs)
            parsed_advisories = []
            adv_ids = []
            adv_id_set = set()
            for a in payload["advisories"]:
                aid = validate_id(a[0])
                if aid in adv_id_set:
                    raise ValidationError("duplicate advisory")
                adv_id_set.add(aid)
                eco = validate_ecosystem(a[1])
                pname = validate_package(a[2])
                ranges = validate_ranges(a[3], eco)
                parsed_advisories.append((aid, eco, pname, ranges,
                                          a[4], a[5], a[6], a[7]))
                adv_ids.append(aid)
            dep_ids = []
            parsed_deps = []
            for d in payload["deployments"]:
                did, tid, crit, wins, last_scan, refs = d
                validate_id(did)
                dep_ids.append(did)
                entries = []
                for ref in refs:
                    if type(ref) is int:
                        entry = resolved_refs[ref]
                    else:
                        rel = rel_objs[ref[0]]
                        validate_version(rel[0], ref[1])
                        entry = (rel[0], rel[1], ref[1])
                    entries.append(entry)
                parsed_deps.append((did, tid, crit, wins, last_scan, entries))
            scans = payload["scans"]
            parsed_scans = []
            prev_refs = {}
            for sc in scans:
                di, day, mode, data = sc
                if mode == 0:
                    refs = data
                elif mode == 1:
                    old = prev_refs[di]
                    refs = list(old)
                    for change in data:
                        pos, val = change
                        if pos >= len(refs):
                            refs.extend([0] * (pos + 1 - len(refs)))
                        refs[pos] = val
                else:
                    raise ValidationError("invalid scan mode")
                prev_refs[di] = refs
                parsed_scans.append((dep_ids[di], day, refs))
            parsed_changes = [(dep_ids[c[0]], c[1], c[2], c[3])
                              for c in payload["changes"]]
            parsed_exposures = []
            for e in payload["exposures"]:
                di, ai, ref, opened, fix_by, is_open = e
                if type(ref) is int:
                    entry = resolved_refs[ref]
                else:
                    rel = rel_objs[ref[0]]
                    validate_version(rel[0], ref[1])
                    entry = (rel[0], rel[1], ref[1])
                parsed_exposures.append((dep_ids[di], adv_ids[ai], entry[0],
                                         entry[1], entry[2], opened, fix_by,
                                         is_open, None if is_open else opened))
            parsed_plans = []
            plan_days = set()
            for p in payload["plans"]:
                day, slots, uidx = p
                plan_days.add(day)
                ups = []
                for di, ri in uidx:
                    rel = rel_objs[ri]
                    ups.append([dep_ids[di], rel[0], rel[1], rel_ver[ri]])
                parsed_plans.append((day, slots, ups))
            parsed_freezes = [(dep_ids[f[0]], f[1], f[2], f[3])
                              for f in payload["freezes"]]
            idems = payload["idempotency"]
            scan_did_by_sid = {i + 1: sc[0] for i, sc in enumerate(parsed_scans)}
            parsed_idems = []
            idem_keys = set()
            for item in idems:
                typ = item[0]
                if typ == "s":
                    _, kid, bh16, sid, crit, wins = item
                    caller = "role:scanner"
                    path = "/deployments/%s/scans" % scan_did_by_sid[sid]
                    status = 200
                    resp = "@R|S|%d|%d|%s" % (sid, crit, wins)
                elif typ == "r":
                    _, kid, bh16, idx = item
                    caller = "role:feed"
                    path = "/releases"
                    status = 201
                    resp = "@R|r|%d" % idx
                elif typ == "a":
                    _, kid, bh16, aid = item
                    caller = "role:feed"
                    path = "/advisories"
                    status = 201
                    resp = "@R|A|" + aid
                elif typ == "x":
                    _, kid, bh16, aid, day = item
                    caller = "role:feed"
                    path = "/advisories/%s/exploited" % aid
                    status = 200
                    resp = "@R|X|%s|%d" % (aid, day)
                elif typ == "p":
                    _, kid, bh16, day = item
                    caller = "role:ops"
                    path = "/plans"
                    status = 201
                    resp = "@R|P|%d" % day
                elif typ == "g":
                    _, caller, kid, path, bh16, status, resp = item
                    try:
                        decode_zlib_b64_strict(resp)
                    except Exception:
                        raise ValidationError("invalid idempotency record")
                else:
                    raise ValidationError("invalid idempotency record")
                if (caller, kid) in idem_keys:
                    raise ValidationError("duplicate idempotency key")
                idem_keys.add((caller, kid))
                parsed_idems.append((caller, kid, path, "s:" + bh16[:16],
                                     status, resp))
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("invalid export payload")
        floor_days = [highest_day]
        for r in parsed_releases:
            floor_days.append(r[3])
        for a in parsed_advisories:
            floor_days.append(a[6])
            if a[7] is not None:
                floor_days.append(a[7])
        for sc in parsed_scans:
            floor_days.append(sc[1])
        for ch in parsed_changes:
            floor_days.append(ch[1])
        for e in parsed_exposures:
            floor_days.append(e[5])
        for p in parsed_plans:
            floor_days.append(p[0])
        for f in parsed_freezes:
            floor_days.append(f[3])
        return {
            "highest_day": highest_day,
            "as_of_floor": max(floor_days),
            "teams": teams,
            "tokens": parsed_tokens,
            "deployments": parsed_deps,
            "releases": parsed_releases,
            "advisories": parsed_advisories,
            "scans": parsed_scans,
            "changes": parsed_changes,
            "exposures": parsed_exposures,
            "plans": parsed_plans,
            "freezes": parsed_freezes,
            "idempotency": parsed_idems,
        }

    def _validate_export_v1(self, doc):
        data = doc["data"]
        checksum = doc["checksum"]
        if not isinstance(data, str) or not isinstance(checksum, str):
            raise ValidationError("invalid export document")
        try:
            raw = base64.b64decode(data.encode("ascii"), validate=True)
            want = hashlib.sha256(raw).hexdigest()
            if checksum != want:
                raise ValidationError("invalid export checksum")
            payload = json.loads(raw.decode("utf-8"),
                                 parse_constant=lambda _x: (_ for _ in ()).throw(ValueError()))
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("invalid export document")
        if not isinstance(payload, dict):
            raise ValidationError("invalid export payload")
        require_exact(payload, ("highest_day", "teams", "tokens", "deployments", "releases",
                                "advisories", "scans", "changes", "exposures", "plans", "idempotency"))
        highest_day = validate_day(payload["highest_day"])
        teams = payload["teams"]
        if not isinstance(teams, list):
            raise ValidationError("teams must be a list")
        team_set = set()
        for t in teams:
            validate_id(t)
            if t in team_set:
                raise ValidationError("duplicate team")
            team_set.add(t)
        tokens = payload["tokens"]
        if not isinstance(tokens, list):
            raise ValidationError("tokens must be a list")
        tok_set = set()
        parsed_tokens = []
        active_callers = set()
        for t in tokens:
            require_exact(t, ("token", "caller", "active"))
            tok = t["token"]
            caller = t["caller"]
            active = t["active"]
            if not isinstance(tok, str) or tok == "" or tok in tok_set:
                raise ValidationError("invalid token")
            if type(active) is not bool:
                raise ValidationError("invalid token active")
            if not isinstance(caller, str):
                raise ValidationError("invalid caller")
            if caller.startswith("role:"):
                if caller[5:] not in ("feed", "scanner", "ops"):
                    raise ValidationError("invalid caller role")
            elif caller.startswith("team:"):
                if caller[5:] not in team_set:
                    raise ValidationError("unknown team caller")
            else:
                raise ValidationError("invalid caller")
            if active and caller in active_callers:
                raise ValidationError("duplicate active caller")
            if active:
                active_callers.add(caller)
            tok_set.add(tok)
            parsed_tokens.append((tok, caller, 1 if active else 0))
        deployments = payload["deployments"]
        if not isinstance(deployments, list):
            raise ValidationError("deployments must be a list")
        dep_ids = set()
        parsed_deps = []
        for d in deployments:
            require_exact(d, ("deployment_id", "team_id", "criticality", "windows", "last_scan_day", "packages"))
            did = validate_id(d["deployment_id"])
            if did in dep_ids:
                raise ValidationError("duplicate deployment")
            dep_ids.add(did)
            tid = validate_id(d["team_id"])
            if tid not in team_set:
                raise ValidationError("unknown deployment team")
            crit = validate_int_range(d["criticality"], 1, 5)
            windows = validate_windows(d["windows"])
            last_scan = d["last_scan_day"]
            if last_scan is not None:
                last_scan = validate_day(last_scan)
            pkgs = d["packages"]
            if not isinstance(pkgs, list):
                raise ValidationError("packages must be a list")
            parsed_pkgs = []
            seen_pkg = set()
            for p in pkgs:
                require_exact(p, ("package", "version"))
                pname = validate_package(p["package"])
                ver = validate_version("plain", p["version"])
                if pname in seen_pkg:
                    raise ValidationError("duplicate package")
                seen_pkg.add(pname)
                parsed_pkgs.append((did, pname, p["version"]))
            parsed_deps.append((did, tid, crit, windows, last_scan, parsed_pkgs))
        releases = payload["releases"]
        if not isinstance(releases, list):
            raise ValidationError("releases must be a list")
        parsed_releases = []
        seen_rel = set()
        for r in releases:
            require_exact(r, ("package", "version", "day"))
            pname = validate_package(r["package"])
            validate_version("plain", r["version"])
            day = validate_day(r["day"])
            key = (pname, r["version"])
            if key in seen_rel:
                raise ValidationError("duplicate release")
            seen_rel.add(key)
            parsed_releases.append((pname, r["version"], day))
        advisories = payload["advisories"]
        if not isinstance(advisories, list):
            raise ValidationError("advisories must be a list")
        parsed_advisories = []
        adv_ids = set()
        for a in advisories:
            require_exact(a, ("advisory_id", "package", "ranges", "severity", "likelihood", "published_day", "exploited_day"))
            aid = validate_id(a["advisory_id"])
            if aid in adv_ids:
                raise ValidationError("duplicate advisory")
            adv_ids.add(aid)
            pname = validate_package(a["package"])
            ranges = validate_ranges(a["ranges"], "plain")
            sev = validate_int_range(a["severity"], 0, 100)
            like = validate_int_range(a["likelihood"], 0, 1000)
            pub = validate_day(a["published_day"])
            exp = a["exploited_day"]
            if exp is not None:
                exp = validate_day(exp)
            parsed_advisories.append((aid, pname, ranges, sev, like, pub, exp))
        scans = payload["scans"]
        if not isinstance(scans, list):
            raise ValidationError("scans must be a list")
        parsed_scans = []
        for s in scans:
            require_exact(s, ("deployment_id", "day", "packages"))
            did = validate_id(s["deployment_id"])
            if did not in dep_ids:
                raise ValidationError("unknown scan deployment")
            day = validate_day(s["day"])
            pkgs = s["packages"]
            if not isinstance(pkgs, list):
                raise ValidationError("scan packages must be a list")
            seen_pkg = set()
            parsed_pkgs = []
            for p in pkgs:
                require_exact(p, ("package", "version"))
                pname = validate_package(p["package"])
                validate_version("plain", p["version"])
                if pname in seen_pkg:
                    raise ValidationError("duplicate scan package")
                seen_pkg.add(pname)
                parsed_pkgs.append([pname, p["version"]])
            parsed_scans.append((did, day, parsed_pkgs))
        changes = payload["changes"]
        if not isinstance(changes, list):
            raise ValidationError("changes must be a list")
        parsed_changes = []
        for ch in changes:
            require_exact(ch, ("deployment_id", "day", "criticality", "windows"))
            did = validate_id(ch["deployment_id"])
            if did not in dep_ids:
                raise ValidationError("unknown change deployment")
            day = validate_day(ch["day"])
            crit = ch["criticality"]
            if crit is not None:
                crit = validate_int_range(crit, 1, 5)
            wins = ch["windows"]
            if wins is not None:
                wins = validate_windows(wins)
            if crit is None and wins is None:
                raise ValidationError("empty change")
            parsed_changes.append((did, day, crit, wins))
        exposures = payload["exposures"]
        if not isinstance(exposures, list):
            raise ValidationError("exposures must be a list")
        parsed_exposures = []
        open_pairs = set()
        adv_pkg = {a[0]: a[1] for a in parsed_advisories}
        for e in exposures:
            require_exact(e, ("deployment_id", "advisory_id", "package", "version", "opened_day", "fix_by", "open"))
            did = validate_id(e["deployment_id"])
            aid = validate_id(e["advisory_id"])
            if did not in dep_ids or aid not in adv_ids:
                raise ValidationError("unknown exposure reference")
            pname = validate_package(e["package"])
            validate_version("plain", e["version"])
            if adv_pkg[aid] != pname:
                raise ValidationError("exposure package mismatch")
            opened = validate_day(e["opened_day"])
            fix_by = validate_day(e["fix_by"])
            is_open = e["open"]
            if type(is_open) is not bool:
                raise ValidationError("invalid exposure open")
            if is_open:
                if (did, aid) in open_pairs:
                    raise ValidationError("duplicate open exposure")
                open_pairs.add((did, aid))
            parsed_exposures.append((did, aid, pname, e["version"], opened, fix_by, 1 if is_open else 0, None if is_open else opened))
        plans = payload["plans"]
        if not isinstance(plans, list):
            raise ValidationError("plans must be a list")
        parsed_plans = []
        plan_days = set()
        for p in plans:
            require_exact(p, ("day", "slots", "upgrades"))
            day = validate_day(p["day"])
            if day in plan_days:
                raise ValidationError("duplicate plan day")
            plan_days.add(day)
            slots = validate_int_range(p["slots"], 0, 1000)
            ups = p["upgrades"]
            if not isinstance(ups, list):
                raise ValidationError("plan upgrades must be a list")
            parsed_ups = []
            for u in ups:
                require_exact(u, ("deployment_id", "package", "version"))
                udid = validate_id(u["deployment_id"])
                if udid not in dep_ids:
                    raise ValidationError("unknown upgrade deployment")
                upkg = validate_package(u["package"])
                validate_version("plain", u["version"])
                parsed_ups.append([udid, upkg, u["version"]])
            parsed_plans.append((day, slots, parsed_ups))
        idems = payload["idempotency"]
        if not isinstance(idems, list):
            raise ValidationError("idempotency must be a list")
        parsed_idems = []
        idem_keys = set()
        for item in idems:
            require_exact(item, ("caller", "key", "path", "body_z", "status", "response_z"))
            caller = item["caller"]
            if not isinstance(caller, str):
                raise ValidationError("invalid idempotency caller")
            if caller.startswith("role:"):
                if caller[5:] not in ("feed", "scanner", "ops"):
                    raise ValidationError("invalid idempotency caller")
            elif caller.startswith("team:"):
                if caller[5:] not in team_set:
                    raise ValidationError("invalid idempotency caller")
            else:
                raise ValidationError("invalid idempotency caller")
            key = item["key"]
            if not isinstance(key, str) or not (1 <= len(key) <= 200):
                raise ValidationError("invalid idempotency key")
            kid = idem_key_id(key)
            if (caller, kid) in idem_keys:
                raise ValidationError("duplicate idempotency key")
            idem_keys.add((caller, kid))
            bz = item["body_z"]
            rz = item["response_z"]
            if not isinstance(item["path"], str) or not isinstance(bz, str) or not isinstance(rz, str):
                raise ValidationError("invalid idempotency record")
            try:
                body_canon = decode_zlib_b64_strict(bz).decode("utf-8")
                response = decode_zlib_b64_strict(rz).decode("utf-8")
            except Exception:
                raise ValidationError("invalid idempotency record")
            if type(item["status"]) is not int or not (100 <= item["status"] <= 599):
                raise ValidationError("invalid idempotency status")
            parsed_idems.append((caller, kid, item["path"], "h:" + hash_body(body_canon), item["status"], rz))
        floor_days = [highest_day]
        for rec in parsed_releases:
            floor_days.append(rec[2])
        for a in parsed_advisories:
            floor_days.append(a[5])
            if a[6] is not None:
                floor_days.append(a[6])
        for sc in parsed_scans:
            floor_days.append(sc[1])
        for ch in parsed_changes:
            floor_days.append(ch[1])
        for e in parsed_exposures:
            floor_days.append(e[4])
        for pl in parsed_plans:
            floor_days.append(pl[0])
        return {
            "highest_day": highest_day,
            "as_of_floor": max(floor_days),
            "teams": list(team_set),
            "tokens": parsed_tokens,
            "deployments": [(did, tid, crit, wins, last_scan,
                             [("plain", pname, ver) for _pdid, pname, ver in pkgs])
                            for did, tid, crit, wins, last_scan, pkgs in parsed_deps],
            "releases": [("plain", p, v, d, 0) for p, v, d in parsed_releases],
            "advisories": [(aid, "plain", p, r, s, l, pub, exp)
                           for aid, p, r, s, l, pub, exp in parsed_advisories],
            "scans": [(did, day, [["plain", p, v] for p, v in pkgs])
                      for did, day, pkgs in parsed_scans],
            "changes": parsed_changes,
            "exposures": [(did, aid, "plain", p, v, opened, fix, is_open, closed_day)
                          for did, aid, p, v, opened, fix, is_open, closed_day in parsed_exposures],
            "plans": [(day, slots, [[did, "plain", p, v] for did, p, v in ups])
                      for day, slots, ups in parsed_plans],
            "freezes": [],
            "idempotency": parsed_idems,
        }

    def _validate_export_v3(self, payload):
        if not isinstance(payload, dict):
            raise ValidationError("invalid export payload")
        require_exact(payload, ("highest_day", "teams", "tokens", "deployments", "releases",
                                "advisories", "scans", "changes", "exposures", "plans", "idempotency"))
        try:
            highest_day = payload["highest_day"]
            if type(highest_day) is not int or highest_day < 0:
                raise ValidationError("invalid day")
            teams = payload["teams"]
            if not isinstance(teams, list):
                raise ValidationError("teams must be a list")
            team_set = set()
            for t in teams:
                validate_id(t)
                if t in team_set:
                    raise ValidationError("duplicate team")
                team_set.add(t)
            tokens = payload["tokens"]
            if not isinstance(tokens, list):
                raise ValidationError("tokens must be a list")
            tok_set = set()
            parsed_tokens = []
            active_callers = set()
            for t in tokens:
                if not isinstance(t, list) or len(t) != 3:
                    raise ValidationError("invalid token")
                tok, caller, active = t
                if not isinstance(tok, str) or tok == "" or tok in tok_set:
                    raise ValidationError("invalid token")
                if type(active) is not int or active not in (0, 1):
                    raise ValidationError("invalid token active")
                if not isinstance(caller, str):
                    raise ValidationError("invalid caller")
                if caller.startswith("role:"):
                    if caller[5:] not in ("feed", "scanner", "ops"):
                        raise ValidationError("invalid caller role")
                elif caller.startswith("team:"):
                    if caller[5:] not in team_set:
                        raise ValidationError("unknown team caller")
                else:
                    raise ValidationError("invalid caller")
                if active and caller in active_callers:
                    raise ValidationError("duplicate active caller")
                if active:
                    active_callers.add(caller)
                tok_set.add(tok)
                parsed_tokens.append((tok, caller, active))
            releases = payload["releases"]
            if not isinstance(releases, list):
                raise ValidationError("releases must be a list")
            parsed_releases = []
            rel_pkg = []
            rel_ver = []
            for r in releases:
                if not isinstance(r, list) or len(r) != 3:
                    raise ValidationError("invalid release")
                pname = validate_package(r[0])
                validate_version("plain", r[1])
                parsed_releases.append((pname, r[1], r[2]))
                rel_pkg.append(pname)
                rel_ver.append(r[1])
            nrel = len(parsed_releases)
            advisories = payload["advisories"]
            if not isinstance(advisories, list):
                raise ValidationError("advisories must be a list")
            parsed_advisories = []
            adv_ids = []
            adv_pkg = []
            adv_id_set = set()
            for a in advisories:
                if not isinstance(a, list) or len(a) != 7:
                    raise ValidationError("invalid advisory")
                aid = a[0]
                validate_id(aid)
                if aid in adv_id_set:
                    raise ValidationError("duplicate advisory")
                adv_id_set.add(aid)
                pname = validate_package(a[1])
                ranges = validate_ranges(a[2], "plain")
                sev = validate_int_range(a[3], 0, 100)
                like = validate_int_range(a[4], 0, 1000)
                if type(a[5]) is not int or a[5] < 0:
                    raise ValidationError("invalid day")
                exp = a[6]
                if exp is not None and (type(exp) is not int or exp < 0):
                    raise ValidationError("invalid day")
                adv_ids.append(aid)
                adv_pkg.append(pname)
                parsed_advisories.append((aid, pname, ranges, sev, like, a[5], exp))
            deployments = payload["deployments"]
            if not isinstance(deployments, list):
                raise ValidationError("deployments must be a list")
            parsed_deps = []
            dep_ids = []
            dep_id_set = set()
            for d in deployments:
                if not isinstance(d, list) or len(d) != 6:
                    raise ValidationError("invalid deployment")
                did, tid, crit, wins, last_scan, idxs = d
                validate_id(did)
                if did in dep_id_set:
                    raise ValidationError("duplicate deployment")
                dep_id_set.add(did)
                dep_ids.append(did)
                validate_id(tid)
                if tid not in team_set:
                    raise ValidationError("unknown deployment team")
                crit = validate_int_range(crit, 1, 5)
                wins = validate_windows(wins)
                if last_scan is not None and (type(last_scan) is not int or last_scan < 0):
                    raise ValidationError("invalid day")
                pkgs = {}
                for idx in idxs:
                    pname = rel_pkg[idx]
                    if pname in pkgs:
                        raise ValidationError("duplicate package")
                    pkgs[pname] = rel_ver[idx]
                parsed_deps.append((did, tid, crit, wins, last_scan,
                                    [(did, p, v) for p, v in pkgs.items()]))
            ndep = len(parsed_deps)
            scans = payload["scans"]
            if not isinstance(scans, list):
                raise ValidationError("scans must be a list")
            parsed_scans = []
            for sc in scans:
                if not isinstance(sc, list) or len(sc) != 3:
                    raise ValidationError("invalid scan")
                di, day, idxs = sc
                if type(day) is not int or day < 0:
                    raise ValidationError("invalid day")
                did = dep_ids[di]
                pkgs = [[rel_pkg[i], rel_ver[i]] for i in idxs]
                parsed_scans.append((did, day, pkgs))
            changes = payload["changes"]
            if not isinstance(changes, list):
                raise ValidationError("changes must be a list")
            parsed_changes = []
            for ch in changes:
                if not isinstance(ch, list) or len(ch) != 4:
                    raise ValidationError("invalid change")
                di, day, crit, wins = ch
                if type(day) is not int or day < 0:
                    raise ValidationError("invalid day")
                if crit is not None:
                    crit = validate_int_range(crit, 1, 5)
                if wins is not None:
                    wins = validate_windows(wins)
                if crit is None and wins is None:
                    raise ValidationError("empty change")
                parsed_changes.append((dep_ids[di], day, crit, wins))
            exposures = payload["exposures"]
            if not isinstance(exposures, list):
                raise ValidationError("exposures must be a list")
            parsed_exposures = []
            for e in exposures:
                if not isinstance(e, list) or len(e) != 6:
                    raise ValidationError("invalid exposure")
                di, ai, ri, opened, fix_by, is_open = e
                did = dep_ids[di]
                aid = adv_ids[ai]
                pname = rel_pkg[ri]
                if adv_pkg[ai] != pname:
                    raise ValidationError("exposure package mismatch")
                parsed_exposures.append((did, aid, pname, rel_ver[ri],
                                         opened, fix_by, is_open,
                                         None if is_open else opened))
            plans = payload["plans"]
            if not isinstance(plans, list):
                raise ValidationError("plans must be a list")
            parsed_plans = []
            for p in plans:
                if not isinstance(p, list) or len(p) != 3:
                    raise ValidationError("invalid plan")
                day = p[0]
                if type(day) is not int or day < 0:
                    raise ValidationError("invalid day")
                slots = validate_int_range(p[1], 0, 1000)
                ups = [[dep_ids[di], rel_pkg[ri], rel_ver[ri]]
                       for di, ri in p[2]]
                parsed_plans.append((day, slots, ups))
            idems = payload["idempotency"]
            if not isinstance(idems, list):
                raise ValidationError("idempotency must be a list")
            parsed_idems = [(c, idem_key_id(k), pth, "h:" + bh, st, rz)
                            for c, k, pth, bh, st, rz in idems]
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("invalid export payload")
        floor_days = [highest_day]
        for rec in parsed_releases:
            floor_days.append(rec[2])
        for a in parsed_advisories:
            floor_days.append(a[5])
            if a[6] is not None:
                floor_days.append(a[6])
        for sc in parsed_scans:
            floor_days.append(sc[1])
        for ch in parsed_changes:
            floor_days.append(ch[1])
        for e in parsed_exposures:
            floor_days.append(e[4])
        for pl in parsed_plans:
            floor_days.append(pl[0])
        return {
            "highest_day": highest_day,
            "as_of_floor": max(floor_days),
            "teams": list(team_set),
            "tokens": parsed_tokens,
            "deployments": [(did, tid, crit, wins, last_scan,
                             [("plain", pname, ver) for _pdid, pname, ver in pkgs])
                            for did, tid, crit, wins, last_scan, pkgs in parsed_deps],
            "releases": [("plain", p, v, d, 0) for p, v, d in parsed_releases],
            "advisories": [(aid, "plain", p, r, s, l, pub, exp)
                           for aid, p, r, s, l, pub, exp in parsed_advisories],
            "scans": [(did, day, [["plain", p, v] for p, v in pkgs])
                      for did, day, pkgs in parsed_scans],
            "changes": parsed_changes,
            "exposures": [(did, aid, "plain", p, v, opened, fix, is_open, closed_day)
                          for did, aid, p, v, opened, fix, is_open, closed_day in parsed_exposures],
            "plans": [(day, slots, [[did, "plain", p, v] for did, p, v in ups])
                      for day, slots, ups in parsed_plans],
            "freezes": [],
            "idempotency": parsed_idems,
        }

    def _validate_export_stage2_alt(self, payload):
        require_exact(payload, ("highest_day", "teams", "tokens", "deployments",
                                "releases", "advisories", "scans", "changes",
                                "exposures", "plans", "freezes", "idempotency"))
        try:
            highest_day = payload["highest_day"]
            if type(highest_day) is not int or highest_day < 0:
                raise ValidationError("invalid day")
            teams = payload["teams"]
            if not isinstance(teams, list):
                raise ValidationError("teams must be a list")
            team_set = set()
            for t in teams:
                validate_id(t)
                if t in team_set:
                    raise ValidationError("duplicate team")
                team_set.add(t)
            tokens = payload["tokens"]
            if not isinstance(tokens, list):
                raise ValidationError("tokens must be a list")
            tok_set = set()
            parsed_tokens = []
            active_callers = set()
            for t in tokens:
                require_exact(t, ("token", "caller", "active"))
                tok = t["token"]
                caller = t["caller"]
                active = t["active"]
                if not isinstance(tok, str) or tok == "" or tok in tok_set:
                    raise ValidationError("invalid token")
                if type(active) is not bool:
                    raise ValidationError("invalid token active")
                if not isinstance(caller, str):
                    raise ValidationError("invalid caller")
                if caller.startswith("role:"):
                    if caller[5:] not in ("feed", "scanner", "ops"):
                        raise ValidationError("invalid caller role")
                elif caller.startswith("team:"):
                    if caller[5:] not in team_set:
                        raise ValidationError("unknown team caller")
                else:
                    raise ValidationError("invalid caller")
                if active and caller in active_callers:
                    raise ValidationError("duplicate active caller")
                if active:
                    active_callers.add(caller)
                tok_set.add(tok)
                parsed_tokens.append((tok, caller, 1 if active else 0))
            deployments = payload["deployments"]
            if not isinstance(deployments, list):
                raise ValidationError("deployments must be a list")
            dep_ids = set()
            parsed_deps = []
            for d in deployments:
                require_exact(d, ("deployment_id", "team_id", "criticality",
                                  "windows", "last_scan_day", "packages"))
                did = validate_id(d["deployment_id"])
                if did in dep_ids:
                    raise ValidationError("duplicate deployment")
                dep_ids.add(did)
                tid = validate_id(d["team_id"])
                if tid not in team_set:
                    raise ValidationError("unknown deployment team")
                crit = validate_int_range(d["criticality"], 1, 5)
                windows = validate_windows(d["windows"])
                last_scan = d["last_scan_day"]
                if last_scan is not None:
                    last_scan = validate_day(last_scan)
                pkgs = d["packages"]
                if not isinstance(pkgs, list):
                    raise ValidationError("packages must be a list")
                parsed_pkgs = []
                seen_pkg = set()
                for p in pkgs:
                    require_exact(p, ("ecosystem", "package", "version"))
                    eco = validate_ecosystem(p["ecosystem"])
                    pname = validate_package(p["package"])
                    ver = p["version"]
                    validate_version(eco, ver)
                    if (eco, pname) in seen_pkg:
                        raise ValidationError("duplicate package")
                    seen_pkg.add((eco, pname))
                    parsed_pkgs.append((did, eco, pname, ver))
                parsed_deps.append((did, tid, crit, windows, last_scan, parsed_pkgs))
            releases = payload["releases"]
            if not isinstance(releases, list):
                raise ValidationError("releases must be a list")
            parsed_releases = []
            seen_rel = set()
            for r in releases:
                require_exact(r, ("ecosystem", "package", "version", "day", "yanked"))
                eco = validate_ecosystem(r["ecosystem"])
                pname = validate_package(r["package"])
                ver = r["version"]
                validate_version(eco, ver)
                day = validate_day(r["day"])
                yanked = r["yanked"]
                if type(yanked) is not bool:
                    raise ValidationError("invalid yanked")
                key = (eco, pname, parse_version_key(eco, ver))
                if key in seen_rel:
                    raise ValidationError("duplicate release")
                seen_rel.add(key)
                parsed_releases.append((eco, pname, ver, day, 1 if yanked else 0))
            advisories = payload["advisories"]
            if not isinstance(advisories, list):
                raise ValidationError("advisories must be a list")
            parsed_advisories = []
            adv_ids = set()
            for a in advisories:
                require_exact(a, ("advisory_id", "ecosystem", "package", "ranges",
                                  "severity", "likelihood", "published_day",
                                  "exploited_day"))
                aid = validate_id(a["advisory_id"])
                if aid in adv_ids:
                    raise ValidationError("duplicate advisory")
                adv_ids.add(aid)
                eco = validate_ecosystem(a["ecosystem"])
                pname = validate_package(a["package"])
                ranges = validate_ranges(a["ranges"], eco)
                sev = validate_int_range(a["severity"], 0, 100)
                like = validate_int_range(a["likelihood"], 0, 1000)
                pub = validate_day(a["published_day"])
                exp = a["exploited_day"]
                if exp is not None:
                    exp = validate_day(exp)
                parsed_advisories.append((aid, eco, pname, ranges, sev, like, pub, exp))
            scans = payload["scans"]
            if not isinstance(scans, list):
                raise ValidationError("scans must be a list")
            parsed_scans = []
            for sc in scans:
                require_exact(sc, ("deployment_id", "day", "packages"))
                did = validate_id(sc["deployment_id"])
                if did not in dep_ids:
                    raise ValidationError("unknown scan deployment")
                day = validate_day(sc["day"])
                pkgs = sc["packages"]
                if not isinstance(pkgs, list):
                    raise ValidationError("scan packages must be a list")
                seen_pkg = set()
                parsed_pkgs = []
                for p in pkgs:
                    require_exact(p, ("ecosystem", "package", "version"))
                    eco = validate_ecosystem(p["ecosystem"])
                    pname = validate_package(p["package"])
                    ver = p["version"]
                    validate_version(eco, ver)
                    if (eco, pname) in seen_pkg:
                        raise ValidationError("duplicate scan package")
                    seen_pkg.add((eco, pname))
                    parsed_pkgs.append([eco, pname, ver])
                parsed_scans.append((did, day, parsed_pkgs))
            changes = payload["changes"]
            if not isinstance(changes, list):
                raise ValidationError("changes must be a list")
            parsed_changes = []
            for ch in changes:
                require_exact(ch, ("deployment_id", "day", "criticality", "windows"))
                did = validate_id(ch["deployment_id"])
                if did not in dep_ids:
                    raise ValidationError("unknown change deployment")
                day = validate_day(ch["day"])
                crit = ch["criticality"]
                if crit is not None:
                    crit = validate_int_range(crit, 1, 5)
                wins = ch["windows"]
                if wins is not None:
                    wins = validate_windows(wins)
                if crit is None and wins is None:
                    raise ValidationError("empty change")
                parsed_changes.append((did, day, crit, wins))
            exposures = payload["exposures"]
            if not isinstance(exposures, list):
                raise ValidationError("exposures must be a list")
            parsed_exposures = []
            open_pairs = set()
            adv_pkg = {a[0]: (a[1], a[2]) for a in parsed_advisories}
            for e in exposures:
                require_exact(e, ("deployment_id", "advisory_id", "ecosystem",
                                  "package", "version", "opened_day", "fix_by", "open"))
                did = validate_id(e["deployment_id"])
                aid = validate_id(e["advisory_id"])
                if did not in dep_ids or aid not in adv_ids:
                    raise ValidationError("unknown exposure reference")
                eco = validate_ecosystem(e["ecosystem"])
                pname = validate_package(e["package"])
                if adv_pkg[aid] != (eco, pname):
                    raise ValidationError("exposure package mismatch")
                ver = e["version"]
                validate_version(eco, ver)
                opened = validate_day(e["opened_day"])
                fix_by = validate_day(e["fix_by"])
                is_open = e["open"]
                if type(is_open) is not bool:
                    raise ValidationError("invalid exposure open")
                if is_open:
                    if (did, aid) in open_pairs:
                        raise ValidationError("duplicate open exposure")
                    open_pairs.add((did, aid))
                parsed_exposures.append((did, aid, eco, pname, ver, opened,
                                         fix_by, 1 if is_open else 0,
                                         None if is_open else opened))
            plans = payload["plans"]
            if not isinstance(plans, list):
                raise ValidationError("plans must be a list")
            parsed_plans = []
            plan_days = set()
            for p in plans:
                require_exact(p, ("day", "slots", "upgrades"))
                day = validate_day(p["day"])
                if day in plan_days:
                    raise ValidationError("duplicate plan day")
                plan_days.add(day)
                slots = validate_int_range(p["slots"], 0, 1000)
                ups = p["upgrades"]
                if not isinstance(ups, list):
                    raise ValidationError("plan upgrades must be a list")
                parsed_ups = []
                seen_pair = set()
                for u in ups:
                    require_exact(u, ("deployment_id", "ecosystem", "package", "version"))
                    udid = validate_id(u["deployment_id"])
                    if udid not in dep_ids:
                        raise ValidationError("unknown upgrade deployment")
                    eco = validate_ecosystem(u["ecosystem"])
                    pname = validate_package(u["package"])
                    ver = u["version"]
                    validate_version(eco, ver)
                    if (udid, eco, pname) in seen_pair:
                        raise ValidationError("duplicate plan upgrade")
                    seen_pair.add((udid, eco, pname))
                    parsed_ups.append([udid, eco, pname, ver])
                parsed_plans.append((day, slots, parsed_ups))
            freezes = payload["freezes"]
            if not isinstance(freezes, list):
                raise ValidationError("freezes must be a list")
            parsed_freezes = []
            for f in freezes:
                require_exact(f, ("deployment_id", "from", "until", "day"))
                fd = validate_id(f["deployment_id"])
                if fd not in dep_ids:
                    raise ValidationError("unknown freeze deployment")
                frm = validate_day(f["from"])
                until = validate_day(f["until"])
                fday = validate_day(f["day"])
                if frm < fday or until < frm:
                    raise ValidationError("invalid freeze")
                parsed_freezes.append((fd, frm, until, fday))
            idems = payload["idempotency"]
            if not isinstance(idems, list):
                raise ValidationError("idempotency must be a list")
            parsed_idems = []
            idem_keys = set()
            for item in idems:
                require_exact(item, ("caller", "key", "path", "body_z", "status", "response_z"))
                caller = item["caller"]
                if not isinstance(caller, str):
                    raise ValidationError("invalid idempotency caller")
                if caller.startswith("role:"):
                    if caller[5:] not in ("feed", "scanner", "ops"):
                        raise ValidationError("invalid idempotency caller")
                elif caller.startswith("team:"):
                    if caller[5:] not in team_set:
                        raise ValidationError("invalid idempotency caller")
                else:
                    raise ValidationError("invalid idempotency caller")
                key = item["key"]
                if not isinstance(key, str) or not (1 <= len(key) <= 200):
                    raise ValidationError("invalid idempotency key")
                kid = idem_key_id(key)
                if (caller, kid) in idem_keys:
                    raise ValidationError("duplicate idempotency key")
                idem_keys.add((caller, kid))
                bz = item["body_z"]
                rz = item["response_z"]
                if not isinstance(item["path"], str) or not isinstance(bz, str) or not isinstance(rz, str):
                    raise ValidationError("invalid idempotency record")
                try:
                    body_canon = decode_zlib_b64_strict(bz).decode("utf-8")
                    decode_zlib_b64_strict(rz).decode("utf-8")
                except Exception:
                    raise ValidationError("invalid idempotency record")
                if type(item["status"]) is not int or not (100 <= item["status"] <= 599):
                    raise ValidationError("invalid idempotency status")
                parsed_idems.append((caller, kid, item["path"], "h:" + hash_body(body_canon), item["status"], rz))
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("invalid export payload")
        floor_days = [highest_day]
        for r in parsed_releases:
            floor_days.append(r[3])
        for a in parsed_advisories:
            floor_days.append(a[6])
            if a[7] is not None:
                floor_days.append(a[7])
        for sc in parsed_scans:
            floor_days.append(sc[1])
        for ch in parsed_changes:
            floor_days.append(ch[1])
        for e in parsed_exposures:
            floor_days.append(e[5])
        for pl in parsed_plans:
            floor_days.append(pl[0])
        for f in parsed_freezes:
            floor_days.append(f[3])
        return {
            "highest_day": highest_day,
            "as_of_floor": max(floor_days),
            "teams": list(team_set),
            "tokens": parsed_tokens,
            "deployments": [(did, tid, crit, wins, last_scan,
                             [(eco, p, v) for _pdid, eco, p, v in pkgs])
                            for did, tid, crit, wins, last_scan, pkgs in parsed_deps],
            "releases": parsed_releases,
            "advisories": parsed_advisories,
            "scans": parsed_scans,
            "changes": parsed_changes,
            "exposures": parsed_exposures,
            "plans": parsed_plans,
            "freezes": parsed_freezes,
            "idempotency": parsed_idems,
        }

    def _validate_export_stage3(self, payload):
        require_exact(payload, ("highest_day", "as_of_floor", "teams", "tokens",
                                "deployments", "dep_initial", "releases",
                                "advisories", "scans", "changes", "exposures",
                                "plans", "freezes", "idempotency"))
        try:
            highest_day = payload["highest_day"]
            if type(highest_day) is not int or highest_day < 0:
                raise ValidationError("invalid day")
            as_of_floor = payload["as_of_floor"]
            if type(as_of_floor) is not int or as_of_floor < 0:
                raise ValidationError("invalid day")
            teams = list(payload["teams"])
            team_set = set()
            for t in teams:
                validate_id(t)
                if t in team_set:
                    raise ValidationError("duplicate team")
                team_set.add(t)
            parsed_tokens = [(t[0], t[1], t[2]) for t in payload["tokens"]]
            parsed_releases = []
            rel_objs = []
            rel_ver = []
            seen_rel = set()
            for r in payload["releases"]:
                if not isinstance(r, list) or len(r) != 6:
                    raise ValidationError("invalid release")
                eco = validate_ecosystem(r[0])
                pname = validate_package(r[1])
                validate_version(eco, r[2])
                day = validate_day(r[3])
                yanked = r[4]
                if type(yanked) is not int or yanked not in (0, 1):
                    raise ValidationError("invalid release yanked")
                reqs = validate_requires(r[5], eco, pname)
                vk = parse_version_key(eco, r[2])
                key = (eco, pname, vk)
                if key in seen_rel:
                    raise ValidationError("duplicate release")
                seen_rel.add(key)
                parsed_releases.append((eco, pname, r[2], day, yanked, reqs))
                rel_objs.append((eco, pname, r[2]))
                rel_ver.append(r[2])
            resolved_refs = list(rel_objs)
            parsed_advisories = []
            adv_ids = []
            adv_id_set = set()
            for a in payload["advisories"]:
                aid = validate_id(a[0])
                if aid in adv_id_set:
                    raise ValidationError("duplicate advisory")
                adv_id_set.add(aid)
                eco = validate_ecosystem(a[1])
                pname = validate_package(a[2])
                ranges = validate_ranges(a[3], eco)
                parsed_advisories.append((aid, eco, pname, ranges,
                                          a[4], a[5], a[6], a[7]))
                adv_ids.append(aid)
            dep_ids = []
            parsed_deps = []
            for d in payload["deployments"]:
                did, tid, crit, wins, last_scan, refs = d
                validate_id(did)
                dep_ids.append(did)
                entries = []
                for ref in refs:
                    if type(ref) is int:
                        entry = resolved_refs[ref]
                    else:
                        rel = rel_objs[ref[0]]
                        validate_version(rel[0], ref[1])
                        entry = (rel[0], rel[1], ref[1])
                    entries.append(entry)
                parsed_deps.append((did, tid, crit, wins, last_scan, entries))
            dep_id_set = set(dep_ids)
            if len(dep_id_set) != len(dep_ids):
                raise ValidationError("duplicate deployment")
            parsed_initial = []
            init_seen = set()
            for item in payload["dep_initial"]:
                did, crit, wins = item
                if did not in dep_id_set or did in init_seen:
                    raise ValidationError("invalid deployment initial")
                init_seen.add(did)
                crit = validate_int_range(crit, 1, 5)
                wins = validate_windows(wins)
                parsed_initial.append((did, crit, wins))
            for did in dep_ids:
                if did not in init_seen:
                    raise ValidationError("missing deployment initial")
            scans = payload["scans"]
            parsed_scans = []
            prev_refs = {}
            for sc in scans:
                di, day, mode, data = sc
                if mode == 0:
                    refs = data
                elif mode == 1:
                    old = prev_refs[di]
                    refs = list(old)
                    for change in data:
                        pos, val = change
                        if pos >= len(refs):
                            refs.extend([0] * (pos + 1 - len(refs)))
                        refs[pos] = val
                else:
                    raise ValidationError("invalid scan mode")
                prev_refs[di] = refs
                parsed_scans.append((dep_ids[di], day, refs))
            parsed_changes = [(dep_ids[c[0]], c[1], c[2], c[3])
                              for c in payload["changes"]]
            parsed_exposures = []
            for e in payload["exposures"]:
                if not isinstance(e, list) or len(e) != 7:
                    raise ValidationError("invalid exposure")
                di, ai, ref, opened, fix_by, is_open, closed_day = e
                if type(ref) is int:
                    entry = resolved_refs[ref]
                else:
                    rel = rel_objs[ref[0]]
                    validate_version(rel[0], ref[1])
                    entry = (rel[0], rel[1], ref[1])
                if closed_day is not None and (type(closed_day) is not int or closed_day < 0):
                    raise ValidationError("invalid exposure close day")
                parsed_exposures.append((dep_ids[di], adv_ids[ai], entry[0],
                                         entry[1], entry[2], opened, fix_by,
                                         is_open, closed_day))
            parsed_plans = []
            for p in payload["plans"]:
                day, slots, uidx = p
                ups = []
                for di, ri in uidx:
                    rel = rel_objs[ri]
                    ups.append([dep_ids[di], rel[0], rel[1], rel_ver[ri]])
                parsed_plans.append((day, slots, ups))
            parsed_freezes = [(dep_ids[f[0]], f[1], f[2], f[3])
                              for f in payload["freezes"]]
            scan_did_by_sid = {i + 1: sc[0] for i, sc in enumerate(parsed_scans)}
            parsed_idems = []
            idem_keys = set()
            for item in payload["idempotency"]:
                typ = item[0]
                if typ == "s":
                    _, kid, bh16, sid, crit, wins = item
                    caller = "role:scanner"
                    path = "/deployments/%s/scans" % scan_did_by_sid[sid]
                    status = 200
                    resp = "@R|S|%d|%d|%s" % (sid, crit, wins)
                elif typ == "r":
                    _, kid, bh16, idx = item
                    caller = "role:feed"
                    path = "/releases"
                    status = 201
                    resp = "@R|R|%d" % idx
                elif typ == "r0":
                    _, kid, bh16, idx = item
                    caller = "role:feed"
                    path = "/releases"
                    status = 201
                    resp = "@R|r|%d" % idx
                elif typ == "a":
                    _, kid, bh16, aid = item
                    caller = "role:feed"
                    path = "/advisories"
                    status = 201
                    resp = "@R|A|" + aid
                elif typ == "x":
                    _, kid, bh16, aid, day = item
                    caller = "role:feed"
                    path = "/advisories/%s/exploited" % aid
                    status = 200
                    resp = "@R|X|%s|%d" % (aid, day)
                elif typ == "p":
                    _, kid, bh16, day = item
                    caller = "role:ops"
                    path = "/plans"
                    status = 201
                    resp = "@R|P|%d" % day
                elif typ == "g":
                    _, caller, kid, path, bh16, status, resp = item
                    try:
                        decode_zlib_b64_strict(resp)
                    except Exception:
                        raise ValidationError("invalid idempotency record")
                else:
                    raise ValidationError("invalid idempotency record")
                if (caller, kid) in idem_keys:
                    raise ValidationError("duplicate idempotency key")
                idem_keys.add((caller, kid))
                parsed_idems.append((caller, kid, path, "s:" + bh16[:16],
                                     status, resp))
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("invalid export payload")
        return {
            "highest_day": highest_day,
            "as_of_floor": as_of_floor,
            "teams": teams,
            "tokens": parsed_tokens,
            "deployments": parsed_deps,
            "dep_initial": parsed_initial,
            "releases": parsed_releases,
            "advisories": parsed_advisories,
            "scans": parsed_scans,
            "changes": parsed_changes,
            "exposures": parsed_exposures,
            "plans": parsed_plans,
            "freezes": parsed_freezes,
            "idempotency": parsed_idems,
        }

    def _validate_export_stage3_legacy(self, payload):
        require_exact(payload, ("highest_day", "as_of_floor", "teams", "tokens",
                                "deployments", "releases", "advisories", "scans",
                                "changes", "exposures", "plans", "freezes",
                                "idempotency"))
        try:
            highest_day = validate_day(payload["highest_day"])
            as_of_floor = validate_day(payload["as_of_floor"])
            teams = payload["teams"]
            if not isinstance(teams, list):
                raise ValidationError("teams must be a list")
            team_set = set()
            for t in teams:
                validate_id(t)
                if t in team_set:
                    raise ValidationError("duplicate team")
                team_set.add(t)
            tokens = payload["tokens"]
            if not isinstance(tokens, list):
                raise ValidationError("tokens must be a list")
            tok_set = set()
            parsed_tokens = []
            active_callers = set()
            for t in tokens:
                if not isinstance(t, dict):
                    raise ValidationError("invalid token")
                require_exact(t, ("token", "caller", "active"))
                tok = t["token"]
                caller = t["caller"]
                active = t["active"]
                if not isinstance(tok, str) or tok == "" or tok in tok_set:
                    raise ValidationError("invalid token")
                if type(active) is not bool:
                    raise ValidationError("invalid token active")
                if not isinstance(caller, str):
                    raise ValidationError("invalid caller")
                if caller.startswith("role:"):
                    if caller[5:] not in ("feed", "scanner", "ops"):
                        raise ValidationError("invalid caller role")
                elif caller.startswith("team:"):
                    if caller[5:] not in team_set:
                        raise ValidationError("unknown team caller")
                else:
                    raise ValidationError("invalid caller")
                if active and caller in active_callers:
                    raise ValidationError("duplicate active caller")
                if active:
                    active_callers.add(caller)
                tok_set.add(tok)
                parsed_tokens.append((tok, caller, 1 if active else 0))
            deployments = payload["deployments"]
            if not isinstance(deployments, list):
                raise ValidationError("deployments must be a list")
            dep_ids = set()
            parsed_deps = []
            parsed_initial = []
            for d in deployments:
                if not isinstance(d, dict):
                    raise ValidationError("invalid deployment")
                require_exact(d, ("deployment_id", "team_id", "criticality",
                                  "windows", "last_scan_day", "init_criticality",
                                  "init_windows", "packages"))
                did = validate_id(d["deployment_id"])
                if did in dep_ids:
                    raise ValidationError("duplicate deployment")
                dep_ids.add(did)
                tid = validate_id(d["team_id"])
                if tid not in team_set:
                    raise ValidationError("unknown deployment team")
                crit = validate_int_range(d["criticality"], 1, 5)
                windows = validate_windows(d["windows"])
                last_scan = d["last_scan_day"]
                if last_scan is not None:
                    last_scan = validate_day(last_scan)
                init_crit = validate_int_range(d["init_criticality"], 1, 5)
                init_windows = validate_windows(d["init_windows"])
                pkgs = d["packages"]
                if not isinstance(pkgs, list):
                    raise ValidationError("packages must be a list")
                parsed_pkgs = []
                seen_pkg = set()
                for p in pkgs:
                    if not isinstance(p, dict):
                        raise ValidationError("invalid package")
                    require_exact(p, ("ecosystem", "package", "version"))
                    eco = validate_ecosystem(p["ecosystem"])
                    pname = validate_package(p["package"])
                    validate_version(eco, p["version"])
                    key = (eco, pname)
                    if key in seen_pkg:
                        raise ValidationError("duplicate package")
                    seen_pkg.add(key)
                    parsed_pkgs.append((eco, pname, p["version"]))
                parsed_deps.append((did, tid, crit, windows, last_scan, parsed_pkgs))
                parsed_initial.append((did, init_crit, init_windows))
            releases = payload["releases"]
            if not isinstance(releases, list):
                raise ValidationError("releases must be a list")
            parsed_releases = []
            seen_rel = set()
            for r in releases:
                if not isinstance(r, dict):
                    raise ValidationError("invalid release")
                require_exact(r, ("ecosystem", "package", "version", "day",
                                  "yanked", "requires"))
                eco = validate_ecosystem(r["ecosystem"])
                pname = validate_package(r["package"])
                ver = r["version"]
                validate_version(eco, ver)
                day = validate_day(r["day"])
                yanked = r["yanked"]
                if type(yanked) is not bool:
                    raise ValidationError("invalid release yanked")
                requires = validate_requires(r["requires"], eco, pname)
                key = (eco, pname, parse_version_key(eco, ver))
                if key in seen_rel:
                    raise ValidationError("duplicate release")
                seen_rel.add(key)
                parsed_releases.append((eco, pname, ver, day, 1 if yanked else 0, requires))
            advisories = payload["advisories"]
            if not isinstance(advisories, list):
                raise ValidationError("advisories must be a list")
            parsed_advisories = []
            adv_ids = set()
            for a in advisories:
                if not isinstance(a, dict):
                    raise ValidationError("invalid advisory")
                require_exact(a, ("advisory_id", "ecosystem", "package", "ranges",
                                  "severity", "likelihood", "published_day",
                                  "exploited_day"))
                aid = validate_id(a["advisory_id"])
                if aid in adv_ids:
                    raise ValidationError("duplicate advisory")
                adv_ids.add(aid)
                eco = validate_ecosystem(a["ecosystem"])
                pname = validate_package(a["package"])
                ranges = validate_ranges(a["ranges"], eco)
                sev = validate_int_range(a["severity"], 0, 100)
                like = validate_int_range(a["likelihood"], 0, 1000)
                pub = validate_day(a["published_day"])
                exp = a["exploited_day"]
                if exp is not None:
                    exp = validate_day(exp)
                parsed_advisories.append((aid, eco, pname, ranges, sev, like, pub, exp))
            scans = payload["scans"]
            if not isinstance(scans, list):
                raise ValidationError("scans must be a list")
            parsed_scans = []
            for s in scans:
                if not isinstance(s, dict):
                    raise ValidationError("invalid scan")
                require_exact(s, ("deployment_id", "day", "packages"))
                did = validate_id(s["deployment_id"])
                if did not in dep_ids:
                    raise ValidationError("unknown scan deployment")
                day = validate_day(s["day"])
                pkgs = s["packages"]
                if not isinstance(pkgs, list):
                    raise ValidationError("scan packages must be a list")
                seen_pkg = set()
                parsed_pkgs = []
                for p in pkgs:
                    if not isinstance(p, dict):
                        raise ValidationError("invalid scan package")
                    require_exact(p, ("ecosystem", "package", "version"))
                    eco = validate_ecosystem(p["ecosystem"])
                    pname = validate_package(p["package"])
                    validate_version(eco, p["version"])
                    key = (eco, pname)
                    if key in seen_pkg:
                        raise ValidationError("duplicate scan package")
                    seen_pkg.add(key)
                    parsed_pkgs.append((eco, pname, p["version"]))
                parsed_scans.append((did, day, parsed_pkgs))
            changes = payload["changes"]
            if not isinstance(changes, list):
                raise ValidationError("changes must be a list")
            parsed_changes = []
            for ch in changes:
                if not isinstance(ch, dict):
                    raise ValidationError("invalid change")
                require_exact(ch, ("deployment_id", "day", "criticality",
                                   "windows", "counted"))
                did = validate_id(ch["deployment_id"])
                if did not in dep_ids:
                    raise ValidationError("unknown change deployment")
                day = validate_day(ch["day"])
                crit = ch["criticality"]
                if crit is not None:
                    crit = validate_int_range(crit, 1, 5)
                wins = ch["windows"]
                if wins is not None:
                    wins = validate_windows(wins)
                if crit is None and wins is None:
                    raise ValidationError("empty change")
                if type(ch["counted"]) is not bool:
                    raise ValidationError("invalid change counted")
                parsed_changes.append((did, day, crit, wins))
            exposures = payload["exposures"]
            if not isinstance(exposures, list):
                raise ValidationError("exposures must be a list")
            parsed_exposures = []
            open_pairs = set()
            adv_pkg = {a[0]: (a[1], a[2]) for a in parsed_advisories}
            for e in exposures:
                if not isinstance(e, dict):
                    raise ValidationError("invalid exposure")
                require_exact(e, ("deployment_id", "advisory_id", "ecosystem",
                                  "package", "version", "opened_day", "fix_by",
                                  "open"))
                did = validate_id(e["deployment_id"])
                aid = validate_id(e["advisory_id"])
                if did not in dep_ids or aid not in adv_ids:
                    raise ValidationError("unknown exposure reference")
                eco = validate_ecosystem(e["ecosystem"])
                pname = validate_package(e["package"])
                validate_version(eco, e["version"])
                if adv_pkg[aid] != (eco, pname):
                    raise ValidationError("exposure package mismatch")
                opened = validate_day(e["opened_day"])
                fix_by = validate_day(e["fix_by"])
                is_open = e["open"]
                if type(is_open) is not bool:
                    raise ValidationError("invalid exposure open")
                if is_open:
                    if (did, aid) in open_pairs:
                        raise ValidationError("duplicate open exposure")
                    open_pairs.add((did, aid))
                parsed_exposures.append((did, aid, eco, pname, e["version"], opened,
                                         fix_by, 1 if is_open else 0))
            plans = payload["plans"]
            if not isinstance(plans, list):
                raise ValidationError("plans must be a list")
            parsed_plans = []
            plan_days = set()
            for p in plans:
                if not isinstance(p, dict):
                    raise ValidationError("invalid plan")
                require_exact(p, ("day", "slots", "upgrades"))
                day = validate_day(p["day"])
                if day in plan_days:
                    raise ValidationError("duplicate plan day")
                plan_days.add(day)
                slots = validate_int_range(p["slots"], 0, 1000)
                ups = p["upgrades"]
                if not isinstance(ups, list):
                    raise ValidationError("plan upgrades must be a list")
                parsed_ups = []
                for u in ups:
                    if not isinstance(u, dict):
                        raise ValidationError("invalid upgrade")
                    require_exact(u, ("deployment_id", "ecosystem", "package", "version"))
                    udid = validate_id(u["deployment_id"])
                    if udid not in dep_ids:
                        raise ValidationError("unknown upgrade deployment")
                    ueco = validate_ecosystem(u["ecosystem"])
                    upkg = validate_package(u["package"])
                    validate_version(ueco, u["version"])
                    parsed_ups.append([udid, ueco, upkg, u["version"]])
                parsed_plans.append((day, slots, parsed_ups))
            freezes = payload["freezes"]
            if not isinstance(freezes, list):
                raise ValidationError("freezes must be a list")
            parsed_freezes = []
            for fr in freezes:
                if not isinstance(fr, dict):
                    raise ValidationError("invalid freeze")
                require_exact(fr, ("deployment_id", "from", "until", "day"))
                did = validate_id(fr["deployment_id"])
                if did not in dep_ids:
                    raise ValidationError("unknown freeze deployment")
                start = validate_day(fr["from"])
                until = validate_day(fr["until"])
                day = validate_day(fr["day"])
                if start < day or until < start:
                    raise ValidationError("invalid freeze range")
                parsed_freezes.append((did, start, until, day))
            idems = payload["idempotency"]
            if not isinstance(idems, list):
                raise ValidationError("idempotency must be a list")
            parsed_idems = []
            idem_keys = set()
            for item in idems:
                if not isinstance(item, dict):
                    raise ValidationError("invalid idempotency record")
                require_exact(item, ("caller", "key", "path", "body_z", "status",
                                     "response_z"))
                caller = item["caller"]
                if not isinstance(caller, str):
                    raise ValidationError("invalid idempotency caller")
                if caller.startswith("role:"):
                    if caller[5:] not in ("feed", "scanner", "ops"):
                        raise ValidationError("invalid idempotency caller")
                elif caller.startswith("team:"):
                    if caller[5:] not in team_set:
                        raise ValidationError("invalid idempotency caller")
                else:
                    raise ValidationError("invalid idempotency caller")
                raw_key = item["key"]
                if not isinstance(raw_key, str) or not (1 <= len(raw_key) <= 200):
                    raise ValidationError("invalid idempotency key")
                kid = idem_key_id(raw_key)
                if (caller, kid) in idem_keys:
                    raise ValidationError("duplicate idempotency key")
                idem_keys.add((caller, kid))
                bz = item["body_z"]
                rz = item["response_z"]
                if not isinstance(item["path"], str) or not isinstance(bz, str) or not isinstance(rz, str):
                    raise ValidationError("invalid idempotency record")
                try:
                    body_canon = decode_zlib_b64_strict(bz).decode("utf-8")
                    decode_zlib_b64_strict(rz)
                except Exception:
                    raise ValidationError("invalid idempotency record")
                if type(item["status"]) is not int or not (100 <= item["status"] <= 599):
                    raise ValidationError("invalid idempotency status")
                parsed_idems.append((caller, kid, item["path"],
                                     "h:" + hash_body(body_canon),
                                     item["status"], rz))
            return {
                "highest_day": highest_day,
                "as_of_floor": as_of_floor,
                "teams": list(team_set),
                "tokens": parsed_tokens,
                "deployments": parsed_deps,
                "dep_initial": parsed_initial,
                "releases": parsed_releases,
                "advisories": parsed_advisories,
                "scans": parsed_scans,
                "changes": parsed_changes,
                "exposures": parsed_exposures,
                "plans": parsed_plans,
                "freezes": parsed_freezes,
                "idempotency": parsed_idems,
            }
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("invalid export payload")

    def _validate_export_stage4(self, payload):
        require_exact(payload, ("highest_day", "as_of_floor", "scan_floor",
                                "known_floor", "seq_counter", "accepted_log",
                                "teams", "tokens", "deployments", "dep_initial",
                                "releases", "advisories", "advisory_events",
                                "scans", "changes", "acceptances", "plans",
                                "freezes", "idempotency"))
        try:
            highest_day = validate_day(payload["highest_day"])
            as_of_floor = validate_day(payload["as_of_floor"])
            scan_floor = validate_day(payload["scan_floor"])
            known_floor = validate_day(payload["known_floor"])
            seq_counter = validate_day(payload["seq_counter"])
            raw_log = payload["accepted_log"]
            if not isinstance(raw_log, list):
                raise ValidationError("invalid accepted log")
            accepted_log = []
            for d in raw_log:
                accepted_log.append(validate_day(d))
            if len(accepted_log) != seq_counter:
                raise ValidationError("invalid accepted log")
            teams = payload["teams"]
            if not isinstance(teams, list):
                raise ValidationError("teams must be a list")
            team_set = set()
            for t in teams:
                validate_id(t)
                if t in team_set:
                    raise ValidationError("duplicate team")
                team_set.add(t)
            parsed_tokens = []
            for t in payload["tokens"]:
                if not isinstance(t, list) or len(t) != 3:
                    raise ValidationError("invalid token record")
                validate_id(t[0])
                parsed_tokens.append((t[0], t[1], t[2]))
            parsed_releases = []
            rel_objs = []
            rel_ver = []
            seen_rel = set()
            for r in payload["releases"]:
                if not isinstance(r, list) or len(r) != 6:
                    raise ValidationError("invalid release")
                eco = validate_ecosystem(r[0])
                pname = validate_package(r[1])
                validate_version(eco, r[2])
                day = validate_day(r[3])
                yanked = r[4]
                if type(yanked) is not int or yanked not in (0, 1):
                    raise ValidationError("invalid release yanked")
                reqs = validate_requires(r[5], eco, pname)
                vk = parse_version_key(eco, r[2])
                key = (eco, pname, vk)
                if key in seen_rel:
                    raise ValidationError("duplicate release")
                seen_rel.add(key)
                parsed_releases.append((eco, pname, r[2], day, yanked, reqs))
                rel_objs.append((eco, pname, r[2]))
                rel_ver.append(r[2])
            parsed_advisories = []
            adv_ids = []
            adv_eco = {}
            adv_id_set = set()
            for a in payload["advisories"]:
                if not isinstance(a, list) or len(a) != 12:
                    raise ValidationError("invalid advisory")
                aid = validate_id(a[0])
                if aid in adv_id_set:
                    raise ValidationError("duplicate advisory")
                adv_id_set.add(aid)
                eco = validate_ecosystem(a[1])
                pname = validate_package(a[2])
                ranges = validate_ranges(a[3], eco)
                sev = validate_int_range(a[4], 0, 100)
                like = validate_int_range(a[5], 0, 1000)
                pub = validate_day(a[6])
                exp = a[7]
                if exp is not None:
                    exp = validate_day(exp)
                amd = a[8]
                if amd is not None:
                    amd = validate_day(amd)
                wdr = a[9]
                if wdr is not None:
                    wdr = validate_day(wdr)
                pseq = a[10]
                if pseq is not None:
                    if type(pseq) is not int or pseq < 0 or pseq > seq_counter:
                        raise ValidationError("invalid advisory sequence")
                fseq = a[11]
                if fseq is not None:
                    if type(fseq) is not int or fseq < 0 or fseq > seq_counter:
                        raise ValidationError("invalid advisory flag sequence")
                parsed_advisories.append((aid, eco, pname, ranges, sev, like,
                                          pub, exp, amd, wdr, pseq, fseq))
                adv_ids.append(aid)
                adv_eco[aid] = eco
            parsed_adv_events = []
            seen_ev = set()
            for ev in payload["advisory_events"]:
                if not isinstance(ev, list) or len(ev) != 6:
                    raise ValidationError("invalid advisory event")
                aid = validate_id(ev[0])
                if aid not in adv_id_set:
                    raise ValidationError("unknown advisory event")
                day = validate_day(ev[1])
                seq = ev[2]
                if type(seq) is not int or seq < 0 or seq > seq_counter:
                    raise ValidationError("invalid event sequence")
                eco = adv_eco[aid]
                ranges = validate_ranges(ev[3], eco)
                sev = validate_int_range(ev[4], 0, 100)
                cov = ev[5]
                if type(cov) is not int or cov not in (0, 1):
                    raise ValidationError("invalid event covering")
                if (aid, seq) in seen_ev:
                    raise ValidationError("duplicate advisory event")
                seen_ev.add((aid, seq))
                parsed_adv_events.append((aid, day, seq, ranges, sev, cov))
            dep_ids = []
            parsed_deps = []
            for d in payload["deployments"]:
                if not isinstance(d, list) or len(d) != 6:
                    raise ValidationError("invalid deployment")
                did, tid, crit, wins, last_scan, refs = d
                validate_id(did)
                validate_id(tid)
                crit = validate_int_range(crit, 1, 5)
                wins = validate_windows(wins)
                if last_scan is not None:
                    last_scan = validate_day(last_scan)
                if not isinstance(refs, list):
                    raise ValidationError("invalid deployment packages")
                entries = []
                for ref in refs:
                    entries.append(self._validate_export_ref(ref, rel_objs))
                dep_ids.append(did)
                parsed_deps.append((did, tid, crit, wins, last_scan, entries))
            dep_id_set = set(dep_ids)
            if len(dep_id_set) != len(dep_ids):
                raise ValidationError("duplicate deployment")
            parsed_initial = []
            init_seen = set()
            for item in payload["dep_initial"]:
                if not isinstance(item, list) or len(item) != 3:
                    raise ValidationError("invalid deployment initial")
                did, crit, wins = item
                if did not in dep_id_set or did in init_seen:
                    raise ValidationError("invalid deployment initial")
                init_seen.add(did)
                crit = validate_int_range(crit, 1, 5)
                wins = validate_windows(wins)
                parsed_initial.append((did, crit, wins))
            for did in dep_ids:
                if did not in init_seen:
                    raise ValidationError("missing deployment initial")
            parsed_scans = []
            prev_refs = {}
            for idx, sc in enumerate(payload["scans"]):
                if not isinstance(sc, list) or len(sc) != 5:
                    raise ValidationError("invalid scan")
                di, day, seq, mode, data = sc
                if type(di) is not int or not (0 <= di < len(dep_ids)):
                    raise ValidationError("invalid scan deployment")
                validate_day(day)
                if type(seq) is not int or seq < 0 or seq > seq_counter:
                    raise ValidationError("invalid scan sequence")
                if mode == 0:
                    if not isinstance(data, list):
                        raise ValidationError("invalid scan data")
                    refs = data
                elif mode == 1:
                    if di not in prev_refs:
                        raise ValidationError("invalid scan delta")
                    old = prev_refs[di]
                    refs = list(old)
                    if not isinstance(data, list):
                        raise ValidationError("invalid scan delta")
                    for change in data:
                        if not isinstance(change, list) or len(change) != 2:
                            raise ValidationError("invalid scan delta")
                        pos, val = change
                        if type(pos) is not int or pos < 0:
                            raise ValidationError("invalid scan delta")
                        if pos >= len(refs):
                            refs.extend([0] * (pos + 1 - len(refs)))
                        refs[pos] = val
                else:
                    raise ValidationError("invalid scan mode")
                for ref in refs:
                    self._validate_export_ref(ref, rel_objs)
                prev_refs[di] = refs
                parsed_scans.append([idx + 1, dep_ids[di], day, seq, refs])
            parsed_changes = []
            for c in payload["changes"]:
                if not isinstance(c, list) or len(c) != 5:
                    raise ValidationError("invalid change")
                di, day, seq, crit, wins = c
                if type(di) is not int or not (0 <= di < len(dep_ids)):
                    raise ValidationError("invalid change deployment")
                validate_day(day)
                if type(seq) is not int or seq < 0 or seq > seq_counter:
                    raise ValidationError("invalid change sequence")
                if crit is not None:
                    crit = validate_int_range(crit, 1, 5)
                if wins is not None:
                    wins = validate_windows(wins)
                parsed_changes.append((dep_ids[di], day, seq, crit, wins))
            parsed_acceptances = []
            for a in payload["acceptances"]:
                if not isinstance(a, list) or len(a) != 6:
                    raise ValidationError("invalid acceptance")
                did, aid, frm, until, day, seq = a
                validate_id(did)
                validate_id(aid)
                if did not in dep_id_set or aid not in adv_id_set:
                    raise ValidationError("invalid acceptance reference")
                frm = validate_day(frm)
                until = validate_day(until)
                day = validate_day(day)
                if until < frm:
                    raise ValidationError("invalid acceptance range")
                if type(seq) is not int or seq < 0 or seq > seq_counter:
                    raise ValidationError("invalid acceptance sequence")
                parsed_acceptances.append((did, aid, frm, until, day, seq))
            parsed_plans = []
            plan_days = set()
            for p in payload["plans"]:
                if not isinstance(p, list) or len(p) != 3:
                    raise ValidationError("invalid plan")
                day, slots, uidx = p
                day = validate_day(day)
                slots = validate_int_range(slots, 0, 1000)
                if day in plan_days:
                    raise ValidationError("duplicate plan")
                plan_days.add(day)
                ups = []
                for pair in uidx:
                    if not isinstance(pair, list) or len(pair) != 2:
                        raise ValidationError("invalid plan upgrade")
                    di, ri = pair
                    if type(di) is not int or not (0 <= di < len(dep_ids)):
                        raise ValidationError("invalid plan deployment")
                    if type(ri) is not int or not (0 <= ri < len(rel_objs)):
                        raise ValidationError("invalid plan release")
                    rel = rel_objs[ri]
                    ups.append([dep_ids[di], rel[0], rel[1], rel_ver[ri]])
                parsed_plans.append((day, slots, ups))
            parsed_freezes = []
            for f in payload["freezes"]:
                if not isinstance(f, list) or len(f) != 4:
                    raise ValidationError("invalid freeze")
                di, frm, until, day = f
                if type(di) is not int or not (0 <= di < len(dep_ids)):
                    raise ValidationError("invalid freeze deployment")
                frm = validate_day(frm)
                until = validate_day(until)
                day = validate_day(day)
                if until < frm:
                    raise ValidationError("invalid freeze range")
                parsed_freezes.append((dep_ids[di], frm, until, day))
            scan_did_by_sid = {sc[0]: sc[1] for sc in parsed_scans}
            parsed_idems = []
            idem_keys = set()
            for item in payload["idempotency"]:
                if not isinstance(item, list) or not item:
                    raise ValidationError("invalid idempotency record")
                typ = item[0]
                if typ == "s":
                    if len(item) != 6:
                        raise ValidationError("invalid idempotency record")
                    _, kid, bh16, sid, crit, wins = item
                    if sid not in scan_did_by_sid:
                        raise ValidationError("invalid idempotency scan")
                    caller = "role:scanner"
                    path = "/deployments/%s/scans" % scan_did_by_sid[sid]
                    status = 200
                    resp = "@R|S|%d|%d|%s" % (sid, crit, wins)
                elif typ == "r":
                    if len(item) != 4:
                        raise ValidationError("invalid idempotency record")
                    _, kid, bh16, idx = item
                    if type(idx) is not int or not (0 <= idx < len(rel_objs)):
                        raise ValidationError("invalid idempotency release")
                    caller = "role:feed"
                    path = "/releases"
                    status = 201
                    resp = "@R|R|%d" % idx
                elif typ == "r0":
                    if len(item) != 4:
                        raise ValidationError("invalid idempotency record")
                    _, kid, bh16, idx = item
                    if type(idx) is not int or not (0 <= idx < len(rel_objs)):
                        raise ValidationError("invalid idempotency release")
                    caller = "role:feed"
                    path = "/releases"
                    status = 201
                    resp = "@R|r|%d" % idx
                elif typ in ("a", "x"):
                    if len(item) != (4 if typ == "a" else 5):
                        raise ValidationError("invalid idempotency record")
                    _, kid, bh16, aid = item[0], item[1], item[2], item[3]
                    day = None
                    if typ == "x":
                        day = item[4]
                    if aid not in adv_id_set:
                        raise ValidationError("invalid idempotency advisory")
                    caller = "role:feed"
                    if typ == "a":
                        path = "/advisories"
                        status = 201
                        resp = "@R|A|" + aid
                    else:
                        path = "/advisories/%s/exploited" % aid
                        status = 200
                        resp = "@R|X|%s|%d" % (aid, day)
                elif typ == "p":
                    if len(item) != 4:
                        raise ValidationError("invalid idempotency record")
                    _, kid, bh16, day = item
                    validate_day(day)
                    caller = "role:ops"
                    path = "/plans"
                    status = 201
                    resp = "@R|P|%d" % day
                elif typ == "g":
                    if len(item) != 7:
                        raise ValidationError("invalid idempotency record")
                    _, caller, kid, path, bh16, status, resp = item
                    if type(status) is not int or not (100 <= status <= 599):
                        raise ValidationError("invalid idempotency status")
                    try:
                        decode_zlib_b64_strict(resp)
                    except Exception:
                        raise ValidationError("invalid idempotency record")
                else:
                    raise ValidationError("invalid idempotency record")
                if not isinstance(kid, str) or not isinstance(bh16, str):
                    raise ValidationError("invalid idempotency record")
                if (caller, kid) in idem_keys:
                    raise ValidationError("duplicate idempotency key")
                idem_keys.add((caller, kid))
                parsed_idems.append((caller, kid, path, "s:" + bh16[:16],
                                     status, resp))
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("invalid export payload")
        return {
            "highest_day": highest_day,
            "as_of_floor": as_of_floor,
            "scan_floor": scan_floor,
            "known_floor": known_floor,
            "seq_counter": seq_counter,
            "accepted_log": accepted_log,
            "teams": teams,
            "tokens": parsed_tokens,
            "deployments": parsed_deps,
            "dep_initial": parsed_initial,
            "releases": parsed_releases,
            "advisories": parsed_advisories,
            "advisory_events": parsed_adv_events,
            "scans": parsed_scans,
            "changes": parsed_changes,
            "acceptances": parsed_acceptances,
            "plans": parsed_plans,
            "freezes": parsed_freezes,
            "idempotency": parsed_idems,
            "_stage4": True,
        }

    def _augment_legacy_state(self, state):
        if state.get("_stage4"):
            return state
        highest = state["highest_day"]
        seq = 0
        log_days = []
        adv_rows = []
        adv_events = []
        for rec in state["advisories"]:
            if len(rec) >= 12:
                aid, eco, pname, ranges, sev, like, pub, exp = rec[:8]
            else:
                aid, eco, pname, ranges, sev, like, pub, exp = rec[:8]
            seq += 1
            pseq = seq
            log_days.append(pub)
            fseq = 0 if exp is not None else None
            adv_rows.append([aid, eco, pname, ranges, sev, like, pub, exp,
                             None, None, pseq, fseq])
            adv_events.append((aid, pub, seq, ranges, sev, 1))
        scans = []
        for i, rec in enumerate(state["scans"]):
            if len(rec) == 5:
                scans.append(rec)
                continue
            did, day, payload = rec[:3]
            seq += 1
            log_days.append(day)
            scans.append([i + 1, did, day, seq, payload])
        changes = []
        for rec in state["changes"]:
            if len(rec) == 5:
                changes.append(rec)
                continue
            did, day, crit, wins = rec[:4]
            seq += 1
            log_days.append(day)
            changes.append((did, day, seq, crit, wins))
        state = dict(state)
        state.update({
            "advisories": adv_rows,
            "advisory_events": adv_events,
            "scans": scans,
            "changes": changes,
            "acceptances": [],
            "accepted_log": log_days,
            "seq_counter": seq,
            "scan_floor": max(state.get("scan_floor", 0), highest),
            "known_floor": max(state.get("known_floor", 0), highest),
            "as_of_floor": state.get("as_of_floor", highest),
            "_stage4": True,
        })
        adv_map = {r[0]: r for r in adv_rows}
        new_idems = []
        for (caller, key, path, bz, status, rz) in state.get("idempotency", ()):
            if isinstance(rz, str) and rz.startswith("@R|A|"):
                aid = rz[5:]
                r = adv_map.get(aid)
                if r is not None:
                    obj = {"advisory_id": r[0], "ecosystem": r[1],
                           "package": r[2], "ranges": r[3], "severity": r[4],
                           "likelihood": r[5], "published_day": r[6],
                           "exploited_day": None}
                    resp = dumps({"advisory": obj})
                    rz = base64.b64encode(zlib.compress(resp.encode("utf-8"), 6)).decode("ascii")
            elif isinstance(rz, str) and rz.startswith("@R|X|"):
                parts = rz[3:].split("|")
                aid = parts[1]
                flag_day = int(parts[2])
                r = adv_map.get(aid)
                if r is not None:
                    obj = {"advisory_id": r[0], "ecosystem": r[1],
                           "package": r[2], "ranges": r[3], "severity": r[4],
                           "likelihood": r[5], "published_day": r[6],
                           "exploited_day": flag_day}
                    resp = dumps({"advisory": obj})
                    rz = base64.b64encode(zlib.compress(resp.encode("utf-8"), 6)).decode("ascii")
            new_idems.append((caller, key, path, bz, status, rz))
        state["idempotency"] = new_idems
        return state

    def do_import(self, read_body):
        raw = read_body()
        doc = parse_json_object(raw)
        state = self.validate_export_doc(doc, raw)
        state = self._augment_legacy_state(state)
        c = self.conn
        gc_was = gc.isenabled()
        gc.disable()
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                for table in ("idempotency", "plans", "exposures", "changes", "scans",
                              "advisories", "advisory_events", "acceptances",
                              "accepted_log", "releases", "deployment_packages",
                              "deployments", "tokens", "teams", "freezes"):
                    c.execute(f"DELETE FROM {table}")
                c.execute("DELETE FROM sqlite_sequence")
                c.executemany("INSERT INTO teams(team_id) VALUES(?)",
                              [(tid,) for tid in state["teams"]])
                c.executemany("INSERT INTO tokens(token, caller, active) VALUES(?, ?, ?)",
                              state["tokens"])
                dep_rows = []
                dp_rows = []
                init_map = {x[0]: x for x in state.get("dep_initial", ())}
                for did, tid, crit, windows, last_scan, pkgs in state["deployments"]:
                    if did in init_map:
                        icrit, iwins = init_map[did][1], init_map[did][2]
                    else:
                        icrit, iwins = crit, windows
                    dep_rows.append((did, tid, crit, dumps(windows), last_scan,
                                     icrit, dumps(iwins)))
                    for eco, pname, ver in pkgs:
                        dp_rows.append((did, eco, pname, ver))
                c.executemany("INSERT INTO deployments(deployment_id, team_id, criticality, windows, last_scan_day, initial_criticality, initial_windows) VALUES(?, ?, ?, ?, ?, ?, ?)",
                              dep_rows)
                c.executemany("INSERT INTO deployment_packages(deployment_id, ecosystem, package, version) VALUES(?, ?, ?, ?)",
                              dp_rows)
                rel_rows = []
                for rec in state["releases"]:
                    if len(rec) >= 6:
                        eco, pname, ver, day, yanked, reqs = rec[:6]
                    else:
                        eco, pname, ver, day, yanked = rec[:5]
                        reqs = []
                    rel_rows.append((eco, pname, ver, day, yanked, dumps(reqs)))
                c.executemany("INSERT INTO releases(ecosystem, package, version, day, yanked, requires) VALUES(?, ?, ?, ?, ?, ?)",
                              rel_rows)
                c.executemany("INSERT INTO advisories(advisory_id, ecosystem, package, ranges, severity, likelihood, published_day, exploited_day, amended_day, withdrawn_day, published_seq, flag_seq) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                              [(r[0], r[1], r[2], dumps(r[3]), r[4], r[5], r[6],
                                r[7], r[8], r[9], r[10], r[11])
                               for r in state["advisories"]])
                c.executemany("INSERT INTO advisory_events(advisory_id, day, seq, ranges, severity, covering) VALUES(?, ?, ?, ?, ?, ?)",
                              [(aid, day, seq, dumps(ranges), sev, cov)
                               for aid, day, seq, ranges, sev, cov in state["advisory_events"]])
                scan_rows_db = []
                for sid, did, day, seq, pkgs in state["scans"]:
                    if pkgs and (type(pkgs[0]) is int or
                                 (isinstance(pkgs[0], list) and len(pkgs[0]) == 2)):
                        enc = encode_ref_packages(pkgs)
                    else:
                        enc = encode_scan_packages(pkgs)
                    scan_rows_db.append((sid, did, day, seq, enc))
                c.executemany("INSERT INTO scans(id, deployment_id, day, seq, packages) VALUES(?, ?, ?, ?, ?)",
                              scan_rows_db)
                c.executemany("INSERT INTO changes(deployment_id, day, seq, criticality, windows) VALUES(?, ?, ?, ?, ?)",
                              [(did, day, seq, crit, None if wins is None else dumps(wins))
                               for did, day, seq, crit, wins in state["changes"]])
                c.executemany("INSERT INTO acceptances(deployment_id, advisory_id, from_day, until_day, day, seq) VALUES(?, ?, ?, ?, ?, ?)",
                              state["acceptances"])
                c.executemany("INSERT INTO accepted_log(seq, day) VALUES(?, ?)",
                              [(i + 1, d) for i, d in enumerate(state["accepted_log"])])
                c.executemany("INSERT INTO plans(day, slots, upgrades) VALUES(?, ?, ?)",
                              [(day, slots, dumps(ups)) for day, slots, ups in state["plans"]])
                c.executemany("INSERT INTO freezes(deployment_id, from_day, until_day, day) VALUES(?, ?, ?, ?)",
                              state.get("freezes", []))
                c.executemany("INSERT INTO idempotency(caller, key, path, body, status, response, body_z, response_z) VALUES(?, ?, ?, '', ?, '', ?, ?)",
                              [(caller, key, path, status, bz, rz)
                               for caller, key, path, bz, status, rz in state["idempotency"]])
                self.set_highest_day(state["highest_day"])
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('as_of_floor', ?)",
                          (str(state.get("as_of_floor", state["highest_day"])),))
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('scan_floor', ?)",
                          (str(state.get("scan_floor", 0)),))
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('known_floor', ?)",
                          (str(state.get("known_floor", 0)),))
                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('seq_counter', ?)",
                          (str(state.get("seq_counter", 0)),))
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise
            self._apply_state(state)
        finally:
            if gc_was:
                gc.enable()
        return 204, None

    def idem_key(self, headers):
        val = headers.get("Idempotency-Key")
        if val is None or not isinstance(val, str) or not (1 <= len(val) <= 200):
            raise ValidationError("missing or invalid Idempotency-Key")
        return val

    def idem_lookup(self, caller, key, path, body_canon):
        kid = idem_key_id(key)
        row = self.conn.execute(
            "SELECT path, body_z, status, response_z FROM idempotency WHERE caller=? AND key=?",
            (caller, kid)).fetchone()
        if row is None:
            return None
        rpath, bz, status, rz = row
        if bz.startswith("h:"):
            same = rpath == path and bz == "h:" + hash_body(body_canon)
        elif bz.startswith("s:"):
            same = rpath == path and bz[2:] == hash_body(body_canon)[:16]
        else:
            rbody = zlib.decompress(base64.b64decode(bz.encode("ascii"))).decode("utf-8")
            same = rpath == path and rbody == body_canon
        if same:
            if rz.startswith("@R|"):
                response = self._replay_recipe(rz[3:])
            else:
                response = zlib.decompress(base64.b64decode(rz.encode("ascii"))).decode("utf-8")
            return (status, response)
        return (409, error_text("idempotency_key_reuse", "idempotency key reused"))

    def run_idempotent(self, caller, path, key, body_canon, day, action, scan_late=False):
        repeat = self.idem_lookup(caller, key, path, body_canon)
        if repeat is not None:
            return repeat
        c = self.conn
        self._read_state_changed = True
        self._invalidate_deployment_reads = None
        c.execute("BEGIN IMMEDIATE")
        try:
            repeat = self.idem_lookup(caller, key, path, body_canon)
            if repeat is not None:
                c.execute("ROLLBACK")
                return repeat
            highest = self.get_highest_day()
            if scan_late:
                stale = (day < highest - 14) or (day < self.scan_floor)
            else:
                stale = day < highest
            if stale:
                text = error_text("stale_time", "day is lower than the highest accepted day")
                self.store_idem(caller, key, path, body_canon, 409, text)
                c.execute("COMMIT")
                self.export_cache = None
                return 409, text
            prev_seq = self.seq_counter
            self.seq_counter = prev_seq + 1
            self.cur_seq = self.seq_counter
            try:
                res = action()
                if len(res) == 4:
                    status, obj, day_accepted, recipe = res
                else:
                    status, obj, day_accepted = res
                    recipe = None
            except ApiError as exc:
                self.seq_counter = prev_seq
                self.cur_seq = prev_seq
                text = error_text(exc.code, exc.message)
                if exc.status not in (401, 403):
                    self.store_idem(caller, key, path, body_canon, exc.status, text)
                    c.execute("COMMIT")
                    self.export_cache = None
                else:
                    c.execute("ROLLBACK")
                return exc.status, text
            text = dumps(obj)
            self.store_idem(caller, key, path, body_canon, status, text, recipe)
            seq = self.cur_seq
            self.accepted_log.append(day)
            c.execute("INSERT INTO accepted_log(seq, day) VALUES(?, ?)", (seq, day))
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('seq_counter', ?)",
                      (str(self.seq_counter),))
            if day_accepted is not None:
                self.set_highest_day(day_accepted)
            c.execute("COMMIT")
            self.export_cache = None
            if self._read_state_changed:
                self._invalidate_summary_caches()
                self.read_cache = {}
            else:
                did_inv = self._invalidate_deployment_reads
                if did_inv is not None:
                    prefix = "/deployments/" + did_inv
                    self.read_cache = {
                        k: v for k, v in self.read_cache.items()
                        if not (k[1] == prefix or k[1].startswith(prefix + "?"))}
            return status, text
        except Exception:
            c.execute("ROLLBACK")
            self._load_caches()
            raise

    def store_idem(self, caller, key, path, body_canon, status, response, recipe=None):
        if recipe is not None:
            rz = "@R|" + recipe
        else:
            rz = base64.b64encode(zlib.compress(response.encode("utf-8"), 6)).decode("ascii")
        bh = "h:" + hash_body(body_canon)
        kid = idem_key_id(key)
        self.conn.execute(
            "INSERT OR REPLACE INTO idempotency(caller, key, path, body, status, response, body_z, response_z) VALUES(?, ?, ?, '', ?, '', ?, ?)",
            (caller, kid, path, status, bh, rz))
        self._put_idem_row((caller, kid), [caller, kid, path, bh[2:], status, rz])

    def do_tokens(self, caller, headers, read_body):
        body = self.read_json(read_body)
        allowed = {"token", "day", "role", "team_id"}
        extra = set(body.keys()) - allowed
        if extra:
            raise ValidationError("invalid fields")
        if "token" not in body or "day" not in body:
            raise ValidationError("missing field")
        token = body["token"]
        if not isinstance(token, str) or token == "":
            raise ValidationError("invalid token")
        day = validate_day(body["day"])
        has_role = "role" in body
        has_team = "team_id" in body
        if has_role == has_team:
            raise ValidationError("name exactly one of role or team_id")
        role = None
        team_id = None
        if has_role:
            role = body["role"]
            if role not in ("feed", "scanner"):
                raise ValidationError("role must be feed or scanner")
        else:
            team_id = validate_id(body["team_id"])
        path = "/tokens"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            if team_id is not None:
                if team_id not in self.teams:
                    raise ApiError(404, "not_found", "unknown team")
                new_caller = f"team:{team_id}"
            else:
                new_caller = f"role:{role}"
            if token in self.tokens_state:
                raise ApiError(409, "token_taken", "token already held")
            self.conn.execute("UPDATE tokens SET active=0 WHERE caller=? AND active=1", (new_caller,))
            self.conn.execute("INSERT INTO tokens(token, caller, active) VALUES(?, ?, 1)", (token, new_caller))
            for old_tok, rec in self.tokens_state.items():
                if rec[0] == new_caller and rec[1]:
                    rec[1] = 0
            self.tokens_state[token] = [new_caller, 1]
            self.tokens_all.add(token)
            for old_tok in [t for t, c in self.tokens_cache.items() if c == new_caller]:
                del self.tokens_cache[old_tok]
            self.tokens_cache[token] = new_caller
            resp = {"team_id": team_id, "day": day} if team_id is not None else {"role": role, "day": day}
            return 200, {"token": resp}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_releases(self, caller, headers, read_body):
        body = self.read_json(read_body)
        if not isinstance(body, dict):
            raise ValidationError("body must be an object")
        extra = set(body.keys()) - {"package", "version", "day", "ecosystem", "requires"}
        if extra or not {"package", "version", "day"} <= set(body.keys()):
            raise ValidationError("invalid fields")
        ecos = body.get("ecosystem", "plain") if "ecosystem" in body else "plain"
        eco = validate_ecosystem(ecos)
        package = validate_package(body["package"])
        version = body["version"]
        validate_version(eco, version)
        vk = parse_version_key(eco, version)
        day = validate_day(body["day"])
        requires = validate_requires(body["requires"], eco, package) if "requires" in body else []
        path = "/releases"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            if (eco, package, vk) in self.release_index:
                raise ApiError(409, "already_released", "release already exists")
            self.conn.execute(
                "INSERT INTO releases(ecosystem, package, version, day, yanked, requires) VALUES(?, ?, ?, ?, 0, ?)",
                (eco, package, version, day, dumps(requires)))
            idx = len(self.release_list)
            self.release_index[(eco, package, vk)] = idx
            self.release_list.append([eco, package, version, day, 0, requires])
            self.release_vks.append(vk)
            parsed = []
            for rq in requires:
                intro = rq["range"]["introduced"]
                fixed = rq["range"]["fixed"]
                parsed.append(((eco, rq["package"]),
                               parse_version_key(eco, intro) if intro is not None else None,
                               parse_version_key(eco, fixed) if fixed is not None else None))
            self.release_reqs_parsed.append(parsed)
            self.pkg_release_keys.setdefault((eco, package), set()).add(vk)
            bisect.insort(self.pkg_releases.setdefault((eco, package), []), (vk, idx))
            self.pkg_plan_cache.pop((eco, package), None)
            self.mask_cache.pop((eco, package), None)
            return (201, {"release": {"ecosystem": eco, "package": package,
                                      "version": version, "day": day,
                                      "requires": requires}}, day,
                    "R|%d" % idx)

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def advisory_obj_cached(self, advisory_id):
        adv = self.adv_by_id.get(advisory_id)
        if adv is None:
            return None
        return {
            "advisory_id": advisory_id,
            "ecosystem": adv["ecosystem"],
            "package": adv["package"],
            "ranges": adv["ranges"],
            "severity": adv["severity"],
            "likelihood": adv["likelihood"],
            "published_day": adv["published_day"],
            "exploited_day": adv["exploited_day"],
            "amended_day": adv["amended_day"],
            "withdrawn_day": adv["withdrawn_day"],
        }

    def get_advisory_row(self, advisory_id):
        return self.conn.execute(
            "SELECT advisory_id, ecosystem, package, ranges, severity, likelihood, published_day, exploited_day, amended_day, withdrawn_day FROM advisories WHERE advisory_id=?",
            (advisory_id,)).fetchone()

    def do_advisories_create(self, caller, headers, read_body):
        body = self.read_json(read_body)
        if not isinstance(body, dict):
            raise ValidationError("body must be an object")
        extra = set(body.keys()) - {"advisory_id", "package", "ranges", "severity",
                                    "likelihood", "day", "ecosystem"}
        if extra or not {"advisory_id", "package", "ranges", "severity",
                         "likelihood", "day"} <= set(body.keys()):
            raise ValidationError("invalid fields")
        eco = validate_ecosystem(body["ecosystem"]) if "ecosystem" in body else "plain"
        advisory_id = validate_id(body["advisory_id"])
        package = validate_package(body["package"])
        ranges = validate_ranges(body["ranges"], eco)
        severity = validate_int_range(body["severity"], 0, 100)
        likelihood = validate_int_range(body["likelihood"], 0, 1000)
        day = validate_day(body["day"])
        path = "/advisories"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            if advisory_id in self.adv_by_id:
                raise ApiError(409, "already_exists", "advisory already exists")
            seq = self.cur_seq
            parsed_ranges = parse_ranges_parsed(ranges, eco)
            self.conn.execute(
                "INSERT INTO advisories(advisory_id, ecosystem, package, ranges, severity, likelihood, published_day, exploited_day, amended_day, withdrawn_day, published_seq, flag_seq) VALUES(?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?, NULL)",
                (advisory_id, eco, package, dumps(ranges), severity, likelihood, day, seq))
            self.conn.execute(
                "INSERT INTO advisory_events(advisory_id, day, seq, ranges, severity, covering) VALUES(?, ?, ?, ?, ?, 1)",
                (advisory_id, day, seq, dumps(ranges), severity))
            pkey = (eco, package)
            lst = self.pkg_advs.setdefault(pkey, [])
            self.adv_by_id[advisory_id] = {
                "id": advisory_id, "ecosystem": eco, "package": package,
                "ranges": ranges, "ranges_parsed": parsed_ranges,
                "severity": severity, "likelihood": likelihood,
                "published_day": day, "exploited_day": None,
                "amended_day": None, "withdrawn_day": None,
                "published_seq": seq, "flag_seq": None,
                "timeline": [(day, seq, ranges, parsed_ranges, severity, 1)],
                "timeline_days": [day], "idx": len(lst)}
            lst.append(advisory_id)
            self.adv_index[advisory_id] = len(self.adv_order)
            self.adv_order.append(advisory_id)
            self.adv_rows[advisory_id] = [advisory_id, eco, package, ranges,
                                          severity, likelihood, day, None,
                                          None, None, seq, None]
            self.mask_cache.pop(pkey, None)
            self.pkg_plan_cache.pop(pkey, None)
            for did, ver in list(self.pkg_running.get(pkey, {}).items()):
                try:
                    inside = inside_parsed(parse_version_key(eco, ver), parsed_ranges)
                except Exception:
                    inside = False
                if inside:
                    self._open_at(did, advisory_id, day)
            self._invalidate_rows_caches()
            return (201, {"advisory": self.advisory_obj_cached(advisory_id)},
                    day, None)

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_advisory_exploited(self, caller, advisory_id, headers, read_body):
        if advisory_id not in self.adv_by_id:
            raise ApiError(404, "not_found", "unknown advisory")
        body = self.read_json(read_body)
        if not isinstance(body, dict):
            raise ValidationError("body must be an object")
        extra = set(body.keys()) - {"day", "since"}
        if extra or "day" not in body:
            raise ValidationError("invalid fields")
        day = validate_day(body["day"])
        since = None
        if "since" in body:
            since = body["since"]
            if type(since) is not int or since < 0 or since > day:
                raise ValidationError("since must be an integer from 0 to day")
        path = f"/advisories/{advisory_id}/exploited"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            adv = self.adv_by_id.get(advisory_id)
            if adv is None:
                raise ApiError(404, "not_found", "unknown advisory")
            if adv["withdrawn_day"] is not None:
                raise ApiError(409, "withdrawn", "advisory is withdrawn")
            if adv["exploited_day"] is not None:
                raise ApiError(409, "already_exploited", "advisory already flagged exploited")
            if since is not None and since < adv["published_day"]:
                raise ApiError(409, "before_publication",
                               "since is earlier than the advisory's publication")
            exp_day = since if since is not None else day
            seq = self.cur_seq
            self.conn.execute(
                "UPDATE advisories SET exploited_day=?, flag_seq=? WHERE advisory_id=?",
                (exp_day, seq, advisory_id))
            adv["exploited_day"] = exp_day
            adv["flag_seq"] = seq
            row = self.adv_rows[advisory_id]
            row[7] = exp_day
            row[11] = seq
            return (200, {"advisory": self.advisory_obj_cached(advisory_id)}, day,
                    None)

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_advisory_amendments(self, caller, advisory_id, headers, read_body):
        if advisory_id not in self.adv_by_id:
            raise ApiError(404, "not_found", "unknown advisory")
        adv0 = self.adv_by_id[advisory_id]
        eco = adv0["ecosystem"]
        body = self.read_json(read_body)
        if not isinstance(body, dict):
            raise ValidationError("body must be an object")
        extra = set(body.keys()) - {"day", "ranges", "severity"}
        if extra or "day" not in body or ("ranges" not in body and "severity" not in body):
            raise ValidationError("invalid fields")
        day = validate_day(body["day"])
        new_ranges = None
        new_sev = None
        if "ranges" in body:
            new_ranges = validate_ranges(body["ranges"], eco)
        if "severity" in body:
            new_sev = validate_int_range(body["severity"], 0, 100)
        path = f"/advisories/{advisory_id}/amendments"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            adv = self.adv_by_id.get(advisory_id)
            if adv is None:
                raise ApiError(404, "not_found", "unknown advisory")
            if adv["withdrawn_day"] is not None:
                raise ApiError(409, "withdrawn", "advisory is withdrawn")
            ranges = new_ranges if new_ranges is not None else adv["ranges"]
            severity = new_sev if new_sev is not None else adv["severity"]
            parsed_ranges = parse_ranges_parsed(ranges, eco)
            seq = self.cur_seq
            self.conn.execute(
                "UPDATE advisories SET ranges=?, severity=?, amended_day=? WHERE advisory_id=?",
                (dumps(ranges), severity, day, advisory_id))
            self.conn.execute(
                "INSERT INTO advisory_events(advisory_id, day, seq, ranges, severity, covering) VALUES(?, ?, ?, ?, ?, 1)",
                (advisory_id, day, seq, dumps(ranges), severity))
            adv["ranges"] = ranges
            adv["ranges_parsed"] = parsed_ranges
            adv["severity"] = severity
            adv["amended_day"] = day
            adv["timeline"].append((day, seq, ranges, parsed_ranges, severity, 1))
            adv["timeline_days"].append(day)
            row = self.adv_rows[advisory_id]
            row[3] = ranges
            row[4] = severity
            row[8] = day
            pkey = (eco, adv["package"])
            for did, ver in list(self.pkg_running.get(pkey, {}).items()):
                try:
                    inside = inside_parsed(parse_version_key(eco, ver), parsed_ranges)
                except Exception:
                    inside = False
                if inside:
                    self._open_at(did, advisory_id, day)
                else:
                    self._close_at(did, advisory_id, day)
            self.mask_cache.pop(pkey, None)
            self.pkg_plan_cache.pop(pkey, None)
            self._invalidate_rows_caches()
            return (200, {"advisory": self.advisory_obj_cached(advisory_id)}, day,
                    None)

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_advisory_withdrawal(self, caller, advisory_id, headers, read_body):
        if advisory_id not in self.adv_by_id:
            raise ApiError(404, "not_found", "unknown advisory")
        body = self.read_json(read_body)
        require_exact(body, ("day",))
        day = validate_day(body["day"])
        path = f"/advisories/{advisory_id}/withdrawal"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            adv = self.adv_by_id.get(advisory_id)
            if adv is None:
                raise ApiError(404, "not_found", "unknown advisory")
            if adv["withdrawn_day"] is not None:
                raise ApiError(409, "withdrawn", "advisory is withdrawn")
            seq = self.cur_seq
            self.conn.execute(
                "UPDATE advisories SET withdrawn_day=? WHERE advisory_id=?",
                (day, advisory_id))
            self.conn.execute(
                "INSERT INTO advisory_events(advisory_id, day, seq, ranges, severity, covering) VALUES(?, ?, ?, ?, ?, 0)",
                (advisory_id, day, seq, dumps(adv["ranges"]), adv["severity"]))
            adv["withdrawn_day"] = day
            adv["timeline"].append((day, seq, adv["ranges"], adv["ranges_parsed"],
                                    adv["severity"], 0))
            adv["timeline_days"].append(day)
            self.adv_rows[advisory_id][9] = day
            pkey = (adv["ecosystem"], adv["package"])
            for did in list(self.pkg_running.get(pkey, {})):
                self._close_at(did, advisory_id, day)
            self.mask_cache.pop(pkey, None)
            self.pkg_plan_cache.pop(pkey, None)
            self._invalidate_rows_caches()
            return (200, {"advisory": self.advisory_obj_cached(advisory_id)}, day,
                    None)

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_acceptances(self, caller, headers, read_body):
        body = self.read_json(read_body)
        require_exact(body, ("deployment_id", "advisory_id", "until", "day"))
        did = validate_id(body["deployment_id"])
        aid = validate_id(body["advisory_id"])
        day = validate_day(body["day"])
        until = validate_day(body["until"])
        if until < day:
            raise ValidationError("until must be at least day")
        path = "/acceptances"
        body_canon = canonical(body)
        key = self.idem_key(headers)
        kind, team_id = self.caller_kind(caller)

        def action():
            if did not in self.dep_info:
                raise ApiError(404, "not_found", "unknown deployment")
            if kind == "team" and self.team_of_dep[did] != team_id:
                raise ApiError(404, "not_found", "unknown deployment")
            if (did, aid) not in self.open_iv:
                raise ApiError(409, "not_exposed", "deployment has no open exposure")
            seq = self.cur_seq
            self.conn.execute(
                "INSERT INTO acceptances(deployment_id, advisory_id, from_day, until_day, day, seq) VALUES(?, ?, ?, ?, ?, ?)",
                (did, aid, day, until, day, seq))
            self.acceptance_rows.append([did, aid, day, until, day, seq])
            self.acc_by_pair.setdefault((did, aid), []).append((day, until, seq))
            return (201, {"acceptance": {"deployment_id": did,
                                         "advisory_id": aid,
                                         "from": day, "until": until}}, day, None)

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_advisory_get(self, advisory_id):
        adv = self.advisory_obj_cached(advisory_id)
        if adv is None:
            raise ApiError(404, "not_found", "unknown advisory")
        return 200, dumps({"advisory": adv})

    def _crit_windows_at(self, deployment_id, day):
        crit, wins = self.dep_initial[deployment_id]
        crit = crit
        wins = list(wins)
        for cday, _seq, c, w in self.dep_change_hist.get(deployment_id, ()):
            if cday <= day:
                if c is not None:
                    crit = c
                if w is not None:
                    wins = list(w)
            else:
                break
        return crit, wins

    def _dep_packages_at(self, deployment_id, day, cutoff=None):
        lst = self.scan_sorted.get(deployment_id)
        if not lst:
            return {}, None
        i = bisect.bisect_right(lst, (day, 10 ** 30)) - 1
        if i < 0:
            return {}, None
        if cutoff is None:
            ent = lst[i]
            return dict(ent[3]), ent[0]
        while i >= 0:
            ent = lst[i]
            if ent[1] < cutoff:
                return dict(ent[3]), ent[0]
            i -= 1
        return {}, None

    def _compute_via_map(self, pmap):
        edges = {k: [] for k in pmap}
        required = set()
        for key in pmap:
            eco, pkg = key
            ver = pmap[key]
            ri = self.release_index.get((eco, pkg, parse_version_key(eco, ver)))
            if ri is None:
                continue
            for (eco2, target_pkg), _intro, _fixed in self.release_reqs_parsed[ri]:
                tk = (eco2, target_pkg)
                if tk in pmap and tk != key:
                    edges[key].append(tk)
                    required.add(tk)
        via = {k: [] for k in pmap}
        for root in pmap:
            if root in required:
                continue
            rname = root[1]
            stack = [root]
            seen = {root}
            while stack:
                node = stack.pop()
                via[node].append(rname)
                for nxt in edges[node]:
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
        for k in via:
            via[k].sort()
        return via

    def _current_via_for(self, deployment_id):
        cached = self.via_current_cache.get(deployment_id)
        if cached is not None:
            return cached
        vm = self._compute_via_map(self.dep_pkgs.get(deployment_id, {}))
        self.via_current_cache[deployment_id] = vm
        return vm

    def _deployment_record_at(self, deployment_id, day):
        crit, wins = self._crit_windows_at(deployment_id, day)
        pkgs, last_scan = self._dep_packages_at(deployment_id, day)
        packages = [{"ecosystem": eco, "package": pname, "version": pkgs[(eco, pname)]}
                    for eco, pname in sorted(pkgs)]
        return {
            "deployment_id": deployment_id,
            "team_id": self.team_of_dep[deployment_id],
            "criticality": crit,
            "windows": wins,
            "packages": packages,
            "last_scan_day": last_scan,
        }

    def _adv_severity_at(self, adv, day):
        days = adv["timeline_days"]
        i = bisect.bisect_right(days, day) - 1
        if i < 0:
            return adv["severity"]
        return adv["timeline"][i][4]

    def _adv_exploited_at(self, adv, day, cutoff):
        exp = adv["exploited_day"]
        if exp is None:
            return False
        if cutoff is not None:
            fs = adv["flag_seq"]
            if fs is not None and fs >= cutoff:
                return False
        return exp <= day

    def _accepted_until_at(self, pair, day, cutoff):
        lst = self.acc_by_pair.get(pair)
        if not lst:
            return None
        best = None
        for frm, until, seq in lst:
            if frm <= day <= until:
                if cutoff is not None and seq >= cutoff:
                    continue
                if best is None or until > best:
                    best = until
        return best

    def _cutoff_for_known(self, known):
        if known >= self.highest_day:
            return None
        cached = self.cutoff_cache.get(known, -1)
        if cached != -1:
            return cached
        res = None
        for seq, d in enumerate(self.accepted_log, 1):
            if d > known:
                res = seq
                break
        self.cutoff_cache[known] = res
        return res

    def _parse_as_of_text(self, raw):
        if not isinstance(raw, str) or not DIGITS_RE.fullmatch(raw):
            raise ValidationError("invalid as_of")
        val = int(raw)
        if val < self.as_of_floor or val > self.highest_day:
            raise ValidationError("as_of out of range")
        return val

    def _parse_known_text(self, raw, as_of):
        if not isinstance(raw, str) or not DIGITS_RE.fullmatch(raw):
            raise ValidationError("invalid known")
        val = int(raw)
        if val < as_of or val > self.highest_day or val < self.known_floor:
            raise ValidationError("known out of range")
        return val

    def _open_rows_at(self, day, cutoff=None):
        if cutoff is None:
            cached = self.hist_rows_cache.get(day)
            if cached is not None:
                return cached
            rows = []
            for did in self.dep_order:
                for iv in self.dep_intervals.get(did, ()):
                    aid, opened, closed = iv
                    if opened <= day and (closed is None or closed > day):
                        rows.append((did, aid, opened))
            rows.sort(key=lambda r: (r[0], r[1]))
            self.hist_rows_cache[day] = rows
            return rows
        ck = (day, cutoff)
        cached = self.known_rows_cache.get(ck)
        if cached is not None:
            return cached
        affected = set()
        for seq, did, sday in self.scans_by_seq:
            if seq >= cutoff and sday <= day:
                affected.add(did)
        rows = []
        for did in self.dep_order:
            if did in affected:
                ivs = self._recompute_dep_intervals_data(did, cutoff, day)
            else:
                ivs = self.dep_intervals.get(did, ())
            for iv in ivs:
                aid, opened, closed = iv
                if opened <= day and (closed is None or closed > day):
                    rows.append((did, aid, opened))
        rows.sort(key=lambda r: (r[0], r[1]))
        self.known_rows_cache[ck] = rows
        return rows

    def _current_open_rows(self):
        cached = self.current_rows_cache
        if cached is not None:
            return cached
        rows = []
        for (did, aid), iv in self.open_iv.items():
            rows.append((did, aid, iv[1]))
        rows.sort(key=lambda r: (r[0], r[1]))
        self.current_rows_cache = rows
        return rows

    def deployment_record(self, deployment_id):
        info = self.dep_info.get(deployment_id)
        if info is None:
            return None
        pkgs = self.dep_pkgs.get(deployment_id, {})
        packages = [{"ecosystem": eco, "package": pname, "version": pkgs[(eco, pname)]}
                    for eco, pname in sorted(pkgs)]
        return {
            "deployment_id": deployment_id,
            "team_id": self.team_of_dep[deployment_id],
            "criticality": info[0],
            "windows": list(info[2]),
            "packages": packages,
            "last_scan_day": self.dep_last_scan.get(deployment_id),
        }

    def do_deployment_scans(self, caller, deployment_id, headers, read_body):
        if deployment_id not in self.dep_info:
            raise ApiError(404, "not_found", "unknown deployment")
        body = self.read_json(read_body)
        if not isinstance(body, dict):
            raise ValidationError("body must be an object")
        extra = set(body.keys()) - {"day", "packages"}
        if extra or "day" not in body or "packages" not in body:
            raise ValidationError("invalid fields")
        day = validate_day(body["day"])
        packages = body["packages"]
        if not isinstance(packages, list):
            raise ValidationError("packages must be a list")
        parsed = {}
        for item in packages:
            if not isinstance(item, dict):
                raise ValidationError("body must be an object")
            extra = set(item.keys()) - {"package", "version", "ecosystem"}
            if extra or "package" not in item or "version" not in item:
                raise ValidationError("invalid fields")
            eco = validate_ecosystem(item["ecosystem"]) if "ecosystem" in item else "plain"
            pname = validate_package(item["package"])
            ver = item["version"]
            validate_version(eco, ver)
            pkey = (eco, pname)
            if pkey in parsed:
                raise ValidationError("duplicate package")
            parsed[pkey] = ver
        path = f"/deployments/{deployment_id}/scans"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            for (eco, pname), ver in parsed.items():
                vk = parse_version_key(eco, ver)
                if vk not in self.pkg_release_keys.get((eco, pname), ()):
                    raise ApiError(409, "unknown_release", "package version not released")
            highest_before = self.highest_day
            is_late = day < self.highest_day
            old_pkgs = self.dep_pkgs.get(deployment_id, {})
            didx = self.dep_index[deployment_id]
            entries = [[eco, pname, parsed[(eco, pname)]]
                       for eco, pname in sorted(parsed)]
            refs = [self._rel_ref(eco, pname, ver) for eco, pname, ver in entries]
            seq = self.cur_seq
            cur = self.conn.execute(
                "INSERT INTO scans(deployment_id, day, seq, packages) VALUES(?, ?, ?, ?)",
                (deployment_id, day, seq, encode_ref_packages(refs)))
            sid = cur.lastrowid
            self.scan_by_id[sid] = (deployment_id, day, refs)
            row = [didx, day, seq, refs]
            self.scan_rows.append(row)
            pmap = dict(parsed)
            lst = self.scan_sorted.setdefault(deployment_id, [])
            lst.append((day, seq, refs, pmap))
            lst.sort(key=lambda x: (x[0], x[1]))
            self.scans_by_seq.append((seq, deployment_id, day))
            latest = lst[-1]
            if is_late:
                self._set_current_packages(deployment_id, dict(latest[3]))
                self._recompute_dep_current(deployment_id)
            else:
                self._apply_scan_normal(deployment_id, day, old_pkgs, pmap)
                self._set_current_packages(deployment_id, pmap)
            if self.frag_clean:
                prev = self._scan_prev_refs.get(didx)
                self.scan_str.append(dumps(self._scan_delta_row(row, prev)))
                self._scan_prev_refs[didx] = refs
            new_cur = self.dep_pkgs.get(deployment_id, {})
            pkgs_changed = new_cur != old_pkgs
            if pkgs_changed:
                self.conn.execute("DELETE FROM deployment_packages WHERE deployment_id=?",
                                  (deployment_id,))
                self.conn.executemany(
                    "INSERT INTO deployment_packages(deployment_id, ecosystem, package, version) VALUES(?, ?, ?, ?)",
                    [(deployment_id, eco, pname, ver)
                     for (eco, pname), ver in new_cur.items()])
                self.via_current_cache.pop(deployment_id, None)
            max_day = lst[-1][0]
            self.dep_last_scan[deployment_id] = max_day
            self.conn.execute(
                "UPDATE deployments SET last_scan_day=? WHERE deployment_id=?",
                (max_day, deployment_id))
            if is_late or pkgs_changed:
                self._invalidate_rows_caches()
            elif day == highest_before:
                self._read_state_changed = False
                self._invalidate_deployment_reads = deployment_id
            info = self.dep_info[deployment_id]
            if is_late:
                return (200, {"deployment": self.deployment_record(deployment_id)},
                        None, None)
            recipe = "S|%d|%d|%s" % (sid, info[0], ",".join(str(w) for w in info[2]))
            return (200, {"deployment": self.deployment_record(deployment_id)},
                    day, recipe)

        return self.run_idempotent(caller, path, key, body_canon, day, action,
                                   scan_late=True)

    def do_deployment_changes(self, caller, deployment_id, headers, read_body):
        if deployment_id not in self.dep_info:
            raise ApiError(404, "not_found", "unknown deployment")
        body = self.read_json(read_body)
        allowed = {"day", "criticality", "windows"}
        if set(body.keys()) - allowed:
            raise ValidationError("invalid fields")
        if "day" not in body:
            raise ValidationError("missing day")
        if "criticality" not in body and "windows" not in body:
            raise ValidationError("change needs criticality or windows")
        day = validate_day(body["day"])
        crit = None
        wins = None
        if "criticality" in body:
            crit = validate_int_range(body["criticality"], 1, 5)
        if "windows" in body:
            wins = validate_windows(body["windows"])
        path = f"/deployments/{deployment_id}/changes"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            if deployment_id not in self.dep_info:
                raise ApiError(404, "not_found", "unknown deployment")
            if crit is not None:
                self.conn.execute("UPDATE deployments SET criticality=? WHERE deployment_id=?", (crit, deployment_id))
            if wins is not None:
                self.conn.execute("UPDATE deployments SET windows=? WHERE deployment_id=?", (dumps(wins), deployment_id))
            seq = self.cur_seq
            self.conn.execute("INSERT INTO changes(deployment_id, day, seq, criticality, windows) VALUES(?, ?, ?, ?, ?)",
                              (deployment_id, day, seq, crit, None if wins is None else dumps(wins)))
            info = self.dep_info.get(deployment_id)
            if info is not None:
                if crit is not None:
                    info[0] = crit
                if wins is not None:
                    mask = 0
                    for w in wins:
                        mask |= 1 << w
                    info[1] = mask
                    info[2] = list(wins)
            self.change_rows.append([self.dep_index[deployment_id], day, seq, crit, wins])
            self.dep_change_hist.setdefault(deployment_id, []).append((day, seq, crit, wins))
            self.summary_cache = None
            self.hist_summary_cache = {}
            return 200, {"deployment": self.deployment_record(deployment_id)}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_deployment_get(self, caller, deployment_id, query=""):
        if deployment_id not in self.dep_info:
            raise ApiError(404, "not_found", "unknown deployment")
        kind, team_id = self.caller_kind(caller)
        if kind == "team" and self.team_of_dep[deployment_id] != team_id:
            raise ApiError(404, "not_found", "unknown deployment")
        params = parse_qs(query, keep_blank_values=True)
        if "as_of" in params:
            vals = params["as_of"]
            if len(vals) != 1:
                raise ValidationError("repeated query parameter")
            day = self._parse_as_of_text(vals[0])
            return 200, dumps({"deployment": self._deployment_record_at(deployment_id, day)})
        return 200, dumps({"deployment": self.deployment_record(deployment_id)})

    @staticmethod
    def _after_index(rows, after):
        if after is None:
            return 0
        a_dep, a_adv = after
        target = (a_dep, a_adv)
        lo, hi = 0, len(rows)
        while lo < hi:
            mid = (lo + hi) // 2
            row = rows[mid]
            if (row[0], row[1]) <= target:
                lo = mid + 1
            else:
                hi = mid
        return lo

    def do_exposures_list(self, caller, query):
        params = parse_qs(query, keep_blank_values=True)
        allowed = {"deployment_id", "limit", "after", "ecosystem", "as_of", "known"}
        if set(params.keys()) - allowed:
            raise ValidationError("unknown query parameter")
        for key, vals in params.items():
            if len(vals) != 1:
                raise ValidationError("repeated query parameter")
        eco_filter = None
        if "ecosystem" in params:
            eco_filter = validate_ecosystem(params["ecosystem"][0])
        limit = 100
        if "limit" in params:
            raw = params["limit"][0]
            if not DIGITS_RE.fullmatch(raw):
                raise ValidationError("invalid limit")
            limit = int(raw)
            if not (1 <= limit <= 500):
                raise ValidationError("limit out of range")
        after_dep = None
        after_adv = None
        if "after" in params:
            raw = params["after"][0]
            parts = raw.split("/")
            if len(parts) != 2 or not ID_RE.fullmatch(parts[0]) or not ID_RE.fullmatch(parts[1]):
                raise ValidationError("invalid after")
            after_dep, after_adv = parts
        as_of = None
        if "as_of" in params:
            as_of = self._parse_as_of_text(params["as_of"][0])
        known = None
        if "known" in params:
            if as_of is None:
                raise ValidationError("known requires as_of")
            known = self._parse_known_text(params["known"][0], as_of)
        cutoff = None if known is None else self._cutoff_for_known(known)
        kind, team_id = self.caller_kind(caller)
        dep_filter = None
        if "deployment_id" in params:
            dep_filter = params["deployment_id"][0]
            if dep_filter not in self.dep_info:
                raise ApiError(404, "not_found", "unknown deployment")
            if kind == "team" and self.team_of_dep[dep_filter] != team_id:
                raise ApiError(404, "not_found", "unknown deployment")
        if as_of is None:
            source = self._current_open_rows()
        else:
            source = self._open_rows_at(as_of, cutoff)
        if dep_filter is not None:
            source = [row for row in source if row[0] == dep_filter]
        if kind == "team":
            source = [row for row in source if self.team_of_dep[row[0]] == team_id]
        adv_by_id = self.adv_by_id
        if eco_filter is not None:
            source = [row for row in source
                      if adv_by_id[row[1]]["ecosystem"] == eco_filter]
        start_idx = self._after_index(source, None if after_dep is None else (after_dep, after_adv))
        page = source[start_idx:start_idx + limit]
        has_more = start_idx + limit < len(source)
        day_read = self.highest_day if as_of is None else as_of
        out = []
        state_cache = {}
        for did, aid, opened in page:
            adv = adv_by_id[aid]
            eco = adv["ecosystem"]
            pkg = adv["package"]
            st = state_cache.get(did)
            if st is None:
                if as_of is None:
                    pmap = self.dep_pkgs.get(did, {})
                    vm = self._current_via_for(did)
                else:
                    sck = (did, as_of, cutoff)
                    st = self.hist_state_cache.get(sck)
                    if st is None:
                        pmap, _last = self._dep_packages_at(did, as_of, cutoff)
                        vm = self._compute_via_map(pmap)
                        st = (pmap, vm)
                        self.hist_state_cache[sck] = st
                if as_of is None:
                    st = (pmap, vm)
                state_cache[did] = st
            pmap, vm = st
            pkey = (eco, pkg)
            ver = pmap.get(pkey, "")
            sev = self._adv_severity_at(adv, day_read)
            fix_by = opened + fix_by_days(sev)
            accepted_until = self._accepted_until_at((did, aid), day_read, cutoff)
            exploited = self._adv_exploited_at(adv, day_read, cutoff)
            out.append({
                "deployment_id": did,
                "advisory_id": aid,
                "ecosystem": eco,
                "package": pkg,
                "version": ver,
                "opened_day": opened,
                "fix_by": fix_by,
                "exploited": exploited,
                "overdue": (accepted_until is None) and (day_read > fix_by),
                "via": vm.get(pkey, []),
                "accepted_until": accepted_until,
            })
        return 200, dumps({"exposures": out, "has_more": has_more})

    def do_summary(self, query=""):
        params = parse_qs(query, keep_blank_values=True)
        allowed = {"as_of", "known"}
        if set(params.keys()) - allowed:
            raise ValidationError("unknown query parameter")
        for key, vals in params.items():
            if len(vals) != 1:
                raise ValidationError("repeated query parameter")
        as_of = None
        if "as_of" in params:
            as_of = self._parse_as_of_text(params["as_of"][0])
        known = None
        if "known" in params:
            if as_of is None:
                raise ValidationError("known requires as_of")
            known = self._parse_known_text(params["known"][0], as_of)
        cutoff = None if known is None else self._cutoff_for_known(known)
        if as_of is None and cutoff is None:
            cached = self.summary_cache
            if cached is not None:
                return 200, cached
            with self.summary_lock:
                cached = self.summary_cache
                if cached is not None:
                    return 200, cached
                text = self._compute_summary_text(self.highest_day, None, None, True)
                self.summary_cache = text
                return 200, text
        ck = (as_of, cutoff)
        cached = self.hist_summary_cache.get(ck)
        if cached is not None:
            return 200, cached
        with self.cache_lock:
            cached = self.hist_summary_cache.get(ck)
            if cached is not None:
                return 200, cached
            text = self._compute_summary_text(as_of, cutoff, as_of, False)
            self.hist_summary_cache[ck] = text
            return 200, text

    def _compute_summary_text(self, day, cutoff, as_of, is_current):
        if is_current:
            rows = self._current_open_rows()
        else:
            rows = self._open_rows_at(as_of, cutoff)
        count = 0
        overdue = 0
        exploited_open = 0
        risk = 0
        adv_by_id = self.adv_by_id
        crit_cache = {}
        dep_info = self.dep_info
        for did, aid, opened in rows:
            adv = adv_by_id[aid]
            sev = self._adv_severity_at(adv, day)
            fix_by = opened + fix_by_days(sev)
            accepted = self._accepted_until_at((did, aid), day, cutoff)
            exploited = self._adv_exploited_at(adv, day, cutoff)
            if is_current:
                crit = dep_info[did][0]
            else:
                crit = crit_cache.get(did)
                if crit is None:
                    crit = self._crit_windows_at(did, day)[0]
                    crit_cache[did] = crit
            count += 1
            late = day > fix_by
            if (accepted is None) and late:
                overdue += 1
            if exploited:
                exploited_open += 1
            if accepted is not None:
                w = 0
            else:
                w = crit * sev
                if exploited:
                    w *= 10
                if late:
                    w *= 5
            risk += w
        return dumps({"day": day, "open_exposures": count, "overdue": overdue,
                      "exploited_open": exploited_open, "risk": risk})

    def do_plans_create(self, caller, headers, read_body):
        body = self.read_json(read_body)
        require_exact(body, ("day", "slots"))
        day = validate_day(body["day"])
        slots = validate_int_range(body["slots"], 0, 1000)
        path = "/plans"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            if day in self.plan_days:
                raise ApiError(409, "already_planned", "plan already exists for day")
            upgrades = self.compute_plan(day, slots)
            up_rows = [[u["deployment_id"], u["ecosystem"], u["package"], u["version"]]
                       for u in upgrades]
            self.conn.execute("INSERT INTO plans(day, slots, upgrades) VALUES(?, ?, ?)",
                              (day, slots, dumps(up_rows)))
            uidx = []
            for did, eco, pname, ver in up_rows:
                ri = self.release_index[(eco, pname, parse_version_key(eco, ver))]
                uidx.append([self.dep_index[did], ri])
            self.plan_rows.append([day, slots, uidx])
            self.plan_by_day[day] = (slots, uidx)
            self.plan_days.add(day)
            return (201, {"plan": {"day": day, "slots": slots, "upgrades": upgrades}},
                    day, "P|%d" % day)

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_yanks(self, caller, headers, read_body):
        body = self.read_json(read_body)
        if not isinstance(body, dict):
            raise ValidationError("body must be an object")
        extra = set(body.keys()) - {"ecosystem", "package", "version", "day"}
        if extra or not {"package", "version", "day"} <= set(body.keys()):
            raise ValidationError("invalid fields")
        eco = validate_ecosystem(body["ecosystem"]) if "ecosystem" in body else "plain"
        package = validate_package(body["package"])
        version = body["version"]
        validate_version(eco, version)
        vk = parse_version_key(eco, version)
        day = validate_day(body["day"])
        path = "/yanks"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            ridx = self.release_index.get((eco, package, vk))
            if ridx is None:
                raise ApiError(409, "unknown_release", "release not found")
            rel = self.release_list[ridx]
            if rel[4]:
                raise ApiError(409, "already_yanked", "release already yanked")
            self.conn.execute(
                "UPDATE releases SET yanked=1 WHERE ecosystem=? AND package=? AND version=?",
                (eco, package, rel[2]))
            rel[4] = 1
            self.pkg_plan_cache.pop((eco, package), None)
            return 200, {"yank": {"ecosystem": eco, "package": package,
                                   "version": rel[2], "day": day}}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_freezes(self, caller, headers, read_body):
        body = self.read_json(read_body)
        require_exact(body, ("deployment_id", "from", "until", "day"))
        did = validate_id(body["deployment_id"])
        frm = validate_day(body["from"])
        until = validate_day(body["until"])
        day = validate_day(body["day"])
        if frm < day or until < frm:
            raise ValidationError("invalid freeze range")
        path = "/freezes"
        body_canon = canonical(body)
        key = self.idem_key(headers)
        kind, team_id = self.caller_kind(caller)

        def action():
            if did not in self.dep_info:
                raise ApiError(404, "not_found", "unknown deployment")
            if kind == "team" and self.team_of_dep[did] != team_id:
                raise ApiError(404, "not_found", "unknown deployment")
            self.conn.execute(
                "INSERT INTO freezes(deployment_id, from_day, until_day, day) VALUES(?, ?, ?, ?)",
                (did, frm, until, day))
            self.freeze_rows.append([self.dep_index[did], frm, until, day])
            self.dep_freezes.setdefault(did, []).append((frm, until))
            return 201, {"freeze": {"deployment_id": did, "from": frm,
                                    "until": until, "day": day}}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def _pkg_plan_info(self, pkey):
        info = self.pkg_plan_cache.get(pkey)
        if info is not None:
            return info
        eco, package = pkey
        adv_ids = tuple(self.pkg_advs.get(pkey, ()))
        advs_parsed = [self.adv_by_id[aid]["ranges_parsed"] for aid in adv_ids]
        rels = []
        for vk, ridx in self.pkg_releases.get(pkey, ()):
            r = self.release_list[ridx]
            rels.append((vk, r[2], ridx, r[4]))
        masks = []
        for vk, _vs, _ridx, _yanked in rels:
            m = 0
            for i, rp in enumerate(advs_parsed):
                if inside_parsed(vk, rp):
                    m |= 1 << i
            masks.append(m)
        ver_index = {}
        for i, (vk, _vs, _ridx, _yanked) in enumerate(rels):
            ver_index[vk] = i
        info = {"adv_ids": adv_ids, "rels": rels, "masks": masks,
                "ver_index": ver_index, "options": {}}
        self.pkg_plan_cache[pkey] = info
        return info

    @staticmethod
    def _pair_options(info, running_key):
        cached = info["options"].get(running_key)
        if cached is not None:
            return cached
        idx = info["ver_index"].get(running_key)
        if idx is None:
            info["options"][running_key] = []
            return []
        rels = info["rels"]
        masks = info["masks"]
        run_mask = masks[idx]
        opts = {}
        for j in range(idx + 1, len(rels)):
            vt, vs, ridx, yanked = rels[j]
            if yanked:
                continue
            cmask = masks[j]
            closed = run_mask & ~cmask
            if not closed:
                continue
            if closed not in opts:
                opts[closed] = (vt, vs, ridx)
        result = [(closed, vt, vs, ridx) for closed, (vt, vs, ridx) in opts.items()]
        info["options"][running_key] = result
        return result

    def compute_plan(self, day, slots):
        if slots <= 0 or not self.open_iv:
            return []
        adv_by_id = self.adv_by_id
        dep_info = self.dep_info
        dep_pkgs = self.dep_pkgs
        dep_pairs = {}
        for (did, aid), iv in self.open_iv.items():
            adv = adv_by_id.get(aid)
            if adv is None:
                continue
            if self._accepted_until_at((did, aid), day, None) is not None:
                continue
            pkey = (adv["ecosystem"], adv["package"])
            pmap = dep_pkgs.get(did)
            if not pmap or pkey not in pmap:
                continue
            sev = adv["severity"]
            fix_by = iv[1] + fix_by_days(sev)
            dep_pairs.setdefault(did, {}).setdefault(pkey, {})[aid] = fix_by
        if not dep_pairs:
            return []
        bit = 1 << (day % 7)
        horizon = 90
        rel_list = self.release_list
        rel_vks = self.release_vks
        rel_reqs = self.release_reqs_parsed
        base_cache = {}
        solve_memo = {}

        def get_base(did):
            info = base_cache.get(did)
            if info is not None:
                return info
            pmap = dep_pkgs.get(did, {})
            base_vks = {}
            base_ridx = {}
            for pkey, ver in pmap.items():
                eco, pkg = pkey
                vk = parse_version_key(eco, ver)
                base_vks[pkey] = vk
                base_ridx[pkey] = self.release_index[(eco, pkg, vk)]
            base_reqs = {pkey: rel_reqs[base_ridx[pkey]] for pkey in pmap}
            incoming = {}
            for P in base_reqs:
                for (tp, intro, fixed) in base_reqs[P]:
                    incoming.setdefault(tp, []).append((P, intro, fixed))
            info = {"pmap": pmap, "base_vks": base_vks,
                    "base_ridx": base_ridx, "base_reqs": base_reqs,
                    "incoming": incoming, "eligible": {}}
            base_cache[did] = info
            return info

        def get_eligible(binfo, pkey):
            c = binfo["eligible"]
            cached = c.get(pkey)
            if cached is not None:
                return cached
            eco, pkg = pkey
            bvk = binfo["base_vks"][pkey]
            out = []
            for vk, ridx in self.pkg_releases.get((eco, pkg), ()):
                if vk > bvk and not rel_list[ridx][4]:
                    out.append((vk, ridx))
            c[pkey] = out
            return out

        def find_violations(binfo, choices):
            base_vks = binfo["base_vks"]
            incoming = binfo["incoming"]
            for U in choices:
                ridx = choices[U]
                for (tp, intro, fixed) in rel_reqs[ridx]:
                    if tp not in base_vks:
                        return ("MISS", U, tp)
                    tvk = rel_vks[choices[tp]] if tp in choices else base_vks[tp]
                    if not inside_key(tvk, intro, fixed):
                        return ("A", U, tp, intro, fixed)
            for T in choices:
                tvk = rel_vks[choices[T]]
                for (P, intro, fixed) in incoming.get(T, ()):
                    if P in choices:
                        continue
                    if not inside_key(tvk, intro, fixed):
                        return ("B", P, T, intro, fixed)
            return None

        def solve_local(did, binfo, fixed_choices, req_pkey, req_ridx):
            if req_pkey in fixed_choices:
                return dict(fixed_choices) if fixed_choices[req_pkey] == req_ridx else None
            if not fixed_choices:
                base_vks = binfo["base_vks"]
                ok = True
                for (tp, intro, fixed) in rel_reqs[req_ridx]:
                    if tp not in base_vks:
                        ok = False
                        break
                    if tp == req_pkey:
                        tvk = rel_vks[req_ridx]
                    else:
                        tvk = base_vks[tp]
                    if not inside_key(tvk, intro, fixed):
                        ok = False
                        break
                if ok:
                    tvk = rel_vks[req_ridx]
                    for (P, intro, fixed) in binfo["incoming"].get(req_pkey, ()):
                        if P == req_pkey:
                            continue
                        if not inside_key(tvk, intro, fixed):
                            ok = False
                            break
                if ok:
                    return {req_pkey: req_ridx}
            mkey = (did, tuple(sorted(fixed_choices.items())), req_pkey, req_ridx)
            if mkey in solve_memo:
                return solve_memo[mkey]
            root = dict(fixed_choices)
            root[req_pkey] = req_ridx
            start_keys = set(root.keys())
            max_extra = len(binfo["base_vks"]) - len(root)
            if max_extra < 0:
                max_extra = 0
            result = None
            for limit in range(0, max_extra + 1):
                seen = set()
                nodes = [0]

                def dfs(choices, fixed_keys):
                    nodes[0] += 1
                    if nodes[0] > 2500:
                        return None
                    state_key = tuple(sorted(choices.items()))
                    if state_key in seen:
                        return None
                    seen.add(state_key)
                    viol = find_violations(binfo, choices)
                    if viol is None:
                        return dict(choices)
                    vtype = viol[0]
                    opts = []
                    if vtype == "MISS":
                        return None
                    if vtype == "A":
                        _, U, T, intro, fixed = viol
                        if T in choices:
                            if T not in fixed_keys:
                                cur = choices[T]
                                for tvk, tridx in get_eligible(binfo, T):
                                    if tridx == cur:
                                        continue
                                    if inside_key(tvk, intro, fixed):
                                        nc = dict(choices)
                                        nc[T] = tridx
                                        opts.append(nc)
                        else:
                            for tvk, tridx in get_eligible(binfo, T):
                                if inside_key(tvk, intro, fixed):
                                    nc = dict(choices)
                                    nc[T] = tridx
                                    opts.append(nc)
                    elif vtype == "B":
                        _, P, T, intro, fixed = viol
                        if T not in fixed_keys:
                            cur = choices[T]
                            for tvk, tridx in get_eligible(binfo, T):
                                if tridx == cur:
                                    continue
                                if inside_key(tvk, intro, fixed):
                                    nc = dict(choices)
                                    nc[T] = tridx
                                    opts.append(nc)
                        tgt_vk = rel_vks[choices[T]]
                        for pvk, tridx in get_eligible(binfo, P):
                            ok = True
                            for (tp, intro2, fixed2) in rel_reqs[tridx]:
                                if tp == T and not inside_key(tgt_vk, intro2, fixed2):
                                    ok = False
                                    break
                            if ok:
                                nc = dict(choices)
                                nc[P] = tridx
                                opts.append(nc)
                    for nc in opts:
                        added = 0
                        for k in nc:
                            if k not in start_keys:
                                added += 1
                        if added > limit:
                            continue
                        r = dfs(nc, fixed_keys)
                        if r is not None:
                            return r
                    return None

                res = dfs(root, start_keys)
                if res is not None:
                    result = res
                    break
            solve_memo[mkey] = result
            return result

        def score_ups(did, ups, crit):
            benefit = 0
            total_weight = 0
            min_aid = None
            dpm = dep_pairs.get(did, {})
            for pkey, ridx in ups.items():
                tvk = rel_vks[ridx]
                amap = dpm.get(pkey)
                if not amap:
                    continue
                for aid, fix_by in amap.items():
                    adv = adv_by_id[aid]
                    if inside_parsed(tvk, adv["ranges_parsed"]):
                        continue
                    sev = adv["severity"]
                    expd = adv["exploited_day"]
                    base = crit * sev * (10 if expd is not None else 1)
                    w = base * (5 if day > fix_by else 1)
                    total_weight += w
                    days_until_over = fix_by - day + 1
                    if days_until_over < 0:
                        days_until_over = 0
                    elif days_until_over > horizon:
                        days_until_over = horizon
                    overdue_days = horizon - days_until_over
                    benefit += base * (horizon + 4 * overdue_days)
                    if min_aid is None or aid < min_aid:
                        min_aid = aid
            return benefit, total_weight, min_aid

        def build_action(did, ups, crit, benefit, total_weight, min_aid):
            slot_keys = set()
            for pkey, ridx in ups.items():
                eco, pkg = pkey
                tvk = rel_vks[ridx]
                if eco == "plain":
                    slot_keys.add(("plain", did, eco, pkg))
                else:
                    slot_keys.add(("shared", eco, pkg, tvk))
            return {"did": did, "ups": dict(ups), "slot_keys": slot_keys,
                    "benefit": benefit, "max_weight": total_weight,
                    "aid": min_aid or "", "upgrade_count": len(ups)}

        actions = []
        for did in self.dep_order:
            info = dep_info[did]
            if not (info[1] & bit):
                continue
            if self._is_frozen(did, day):
                continue
            dpm = dep_pairs.get(did)
            if not dpm:
                continue
            pmap = dep_pkgs.get(did)
            if not pmap:
                continue
            binfo = None
            crit = info[0]
            for pkey in sorted(dpm):
                amap = dpm[pkey]
                if not amap or pkey not in pmap:
                    continue
                if binfo is None:
                    binfo = get_base(did)
                pinfo = self._pkg_plan_info(pkey)
                if not pinfo["adv_ids"]:
                    continue
                open_mask = 0
                for aid in amap:
                    adv = adv_by_id.get(aid)
                    if adv is not None:
                        open_mask |= 1 << adv["idx"]
                if not open_mask:
                    continue
                running_vk = binfo["base_vks"][pkey]
                tgcache = pinfo.setdefault("target_groups", {})
                agkey = (running_vk, open_mask)
                groups = tgcache.get(agkey)
                if groups is None:
                    rels = pinfo["rels"]
                    masks = pinfo["masks"]
                    gmap = {}
                    order = []
                    for i, (vk, vs, ridx, yanked) in enumerate(rels):
                        if vk <= running_vk or yanked:
                            continue
                        closed_mask = open_mask & ~masks[i]
                        if not closed_mask:
                            continue
                        lst = gmap.get(closed_mask)
                        if lst is None:
                            lst = []
                            gmap[closed_mask] = lst
                            order.append(closed_mask)
                        lst.append((vk, ridx))
                    groups = [(cm, gmap[cm]) for cm in order]
                    tgcache[agkey] = groups
                pair_best = None
                for closed_mask, tlist in groups:
                    found_res = None
                    found_vk = None
                    found_ridx = None
                    for vk, ridx in tlist:
                        res = solve_local(did, binfo, {}, pkey, ridx)
                        if res is not None:
                            found_res = res
                            found_vk = vk
                            found_ridx = ridx
                            break
                    if found_res is None:
                        continue
                    benefit, total_weight, min_aid = score_ups(did, found_res, crit)
                    key = (-benefit, -total_weight, found_vk, len(found_res))
                    if pair_best is None or key < pair_best[0]:
                        pair_best = (key, found_res, found_vk, found_ridx,
                                     benefit, total_weight, min_aid)
                if pair_best is not None:
                    _k, res, fvk, fridx, benefit, tw, maid = pair_best
                    act = build_action(did, res, crit, benefit, tw, maid)
                    act["primary"] = (pkey, fridx)
                    act["primary_vk"] = fvk
                    actions.append(act)
        if not actions:
            return []
        actions.sort(key=lambda a: (-a["benefit"], -a["max_weight"],
                                    a["did"], a["aid"], a["primary_vk"],
                                    a["upgrade_count"],
                                    a["primary"][0]))
        plan_ups = {}
        used_slots = set()

        def slot_keys_for_choices(did, choices):
            keys = set()
            for pkey, ridx in choices.items():
                eco, pkg = pkey
                tvk = rel_vks[ridx]
                if eco == "plain":
                    keys.add(("plain", did, eco, pkg))
                else:
                    keys.add(("shared", eco, pkg, tvk))
            return keys

        def try_add(act):
            did = act["did"]
            existing = plan_ups.get(did, {})
            primary = act.get("primary")
            if primary is not None and primary[0] in existing:
                return None
            merged = dict(existing)
            conflict = False
            for pkey, ridx in act["ups"].items():
                if pkey in merged and merged[pkey] != ridx:
                    conflict = True
                    break
                merged[pkey] = ridx
            binfo = get_base(did)
            if not conflict and find_violations(binfo, merged) is None:
                new_part = {k: v for k, v in act["ups"].items()
                            if existing.get(k) != v}
                if not new_part:
                    return None
                return merged, new_part
            if primary is not None:
                ppk, pridx = primary
                if ppk in existing:
                    return None
                res = solve_local(did, binfo, existing, ppk, pridx)
                if res is None or find_violations(binfo, res) is not None:
                    return None
                new_part = {k: v for k, v in res.items()
                            if existing.get(k) != v}
                if not new_part:
                    return None
                return res, new_part
            return None

        for act in actions:
            if len(used_slots) >= slots:
                if not any(k[0] == "shared" for k in used_slots):
                    break
                if not act["slot_keys"] <= used_slots:
                    continue
            r = try_add(act)
            if r is None:
                continue
            merged, new_part = r
            all_keys = slot_keys_for_choices(act["did"], merged)
            marginal = all_keys - used_slots
            if len(used_slots) + len(marginal) > slots:
                continue
            plan_ups[act["did"]] = merged
            used_slots |= marginal

        if len(used_slots) < slots:
            while len(used_slots) < slots:
                exp_cands = []
                for did in self.dep_order:
                    info = dep_info[did]
                    if not (info[1] & bit):
                        continue
                    if self._is_frozen(did, day):
                        continue
                    pmap = dep_pkgs.get(did)
                    if not pmap:
                        continue
                    dpm = dep_pairs.get(did)
                    if not dpm:
                        continue
                    existing = plan_ups.get(did, {})
                    crit = info[0]
                    for pkey, amap in dpm.items():
                        if pkey in existing or pkey not in pmap:
                            continue
                        for aid, fix_by in amap.items():
                            adv = adv_by_id[aid]
                            sev = adv["severity"]
                            expd = adv["exploited_day"]
                            base = crit * sev * (10 if expd is not None else 1)
                            w = base * (5 if day > fix_by else 1)
                            exp_cands.append((-w, did, aid, pkey, aid))
                if not exp_cands:
                    break
                exp_cands.sort()
                added = False
                for item in exp_cands:
                    did = item[1]
                    pkey = item[3]
                    aid = item[4]
                    existing = plan_ups.get(did, {})
                    if pkey in existing:
                        continue
                    binfo = get_base(did)
                    adv = adv_by_id[aid]
                    targets = [(tvk, tridx) for (tvk, tridx)
                               in get_eligible(binfo, pkey)
                               if not inside_parsed(tvk, adv["ranges_parsed"])]
                    targets.sort(key=lambda x: x[0])
                    for tvk, tridx in targets:
                        res = solve_local(did, binfo, existing, pkey, tridx)
                        if res is None or find_violations(binfo, res) is not None:
                            continue
                        keys = slot_keys_for_choices(did, res)
                        marginal = keys - used_slots
                        if len(used_slots) + len(marginal) > slots:
                            continue
                        plan_ups[did] = res
                        used_slots |= marginal
                        added = True
                        break
                    if added:
                        break
                if not added:
                    break
        upgrades = []
        for did in sorted(plan_ups):
            for pkey in sorted(plan_ups[did]):
                ridx = plan_ups[did][pkey]
                rel = rel_list[ridx]
                upgrades.append({"deployment_id": did, "ecosystem": rel[0],
                                 "package": rel[1], "version": rel[2]})
        return upgrades

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Exposure operations</title>
<style>
body { font-family: system-ui, sans-serif; margin: 24px; color: #1f2933; background: #f7f9fb; }
h1 { font-size: 22px; margin: 0 0 16px; }
.controls { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 16px; }
input, select, button { font: inherit; padding: 6px 10px; }
button { cursor: pointer; }
[data-testid="dashboard-error"] { background: #fde8e8; color: #9b1c1c; padding: 10px 12px; border-radius: 6px; margin-bottom: 16px; }
.summary { display: flex; flex-wrap: wrap; gap: 18px; margin-bottom: 16px; }
.summary div { background: #fff; border: 1px solid #d9e2ec; border-radius: 6px; padding: 10px 14px; }
.summary strong { display: block; font-size: 12px; text-transform: uppercase; color: #627d98; }
.summary span { font-size: 18px; }
.row { display: grid; grid-template-columns: 2fr 1fr 1fr 1fr 1fr; gap: 8px; background: #fff; border: 1px solid #d9e2ec; border-radius: 6px; padding: 8px 12px; margin-bottom: 6px; }
.row .id { font-weight: 600; }
</style>
</head>
<body>
<h1>Exposure operations</h1>
<div class="controls">
  <input data-testid="dashboard-token" type="text" placeholder="Ops token" autocomplete="off">
  <button data-testid="dashboard-open" type="button">Open</button>
  <button data-testid="dashboard-refresh" type="button">Refresh</button>
  <label>Ecosystem
    <select data-testid="exposures-ecosystem">
      <option value="">All ecosystems</option>
      <option value="plain">plain</option>
      <option value="wren">wren</option>
      <option value="heron">heron</option>
      <option value="crane">crane</option>
    </select>
  </label>
</div>
<div data-testid="dashboard-error" hidden></div>
<div id="summary" class="summary">
  <span data-testid="summary-day" hidden></span>
  <span data-testid="summary-open-exposures" hidden></span>
  <span data-testid="summary-overdue" hidden></span>
  <span data-testid="summary-exploited-open" hidden></span>
  <span data-testid="summary-risk" hidden></span>
</div>
<div id="exposures" data-testid="exposures"></div>
<script>
(function () {
  var tokenInput = document.querySelector('[data-testid="dashboard-token"]');
  var openBtn = document.querySelector('[data-testid="dashboard-open"]');
  var refreshBtn = document.querySelector('[data-testid="dashboard-refresh"]');
  var ecoSel = document.querySelector('[data-testid="exposures-ecosystem"]');
  var errEl = document.querySelector('[data-testid="dashboard-error"]');
  var summaryEl = document.getElementById('summary');
  var exposuresEl = document.getElementById('exposures');
  var opened = false;
  var activeToken = null;

  function showError(message) {
    errEl.textContent = message || 'Could not load the fleet';
    errEl.hidden = false;
    summaryEl.innerHTML = '';
    exposuresEl.innerHTML = '';
    opened = false;
  }

  function hideError() {
    errEl.hidden = true;
    errEl.textContent = '';
  }

  function getJson(url, token) {
    return fetch(url, { headers: { 'Authorization': 'Bearer ' + token } })
      .then(function (res) {
        if (!res.ok) { throw new Error('Request failed with status ' + res.status); }
        return res.json();
      });
  }

  function addSummary(field, value) {
    var box = document.createElement('div');
    var label = document.createElement('strong');
    label.textContent = field;
    var val = document.createElement('span');
    val.setAttribute('data-testid', 'summary-' + field.replace(/_/g, '-'));
    val.textContent = String(value);
    box.appendChild(label);
    box.appendChild(val);
    summaryEl.appendChild(box);
  }

  function addRow(row) {
    var rowEl = document.createElement('div');
    rowEl.className = 'row';
    rowEl.setAttribute('data-testid', 'exposure-' + row.deployment_id + '/' + row.advisory_id);
    var idEl = document.createElement('span');
    idEl.className = 'id';
    idEl.textContent = row.deployment_id + ' / ' + row.advisory_id;
    rowEl.appendChild(idEl);
    var fields = [
      ['package', row.ecosystem + ' ' + row.package],
      ['version', row.version],
      ['due', String(row.fix_by)],
      ['state', row.exploited ? 'exploited' : (row.overdue ? 'overdue' : 'open')]
    ];
    for (var i = 0; i < fields.length; i++) {
      var span = document.createElement('span');
      span.setAttribute('data-testid', rowEl.getAttribute('data-testid') + '-' + fields[i][0]);
      span.textContent = fields[i][1];
      rowEl.appendChild(span);
    }
    exposuresEl.appendChild(rowEl);
  }

  function load(tokenOverride) {
    var token = (tokenOverride !== undefined) ? tokenOverride : tokenInput.value;
    var eco = ecoSel.value;
    summaryEl.innerHTML = '';
    exposuresEl.innerHTML = '';
    opened = false;
    var exposuresUrl = '/exposures?limit=50';
    if (eco !== '') { exposuresUrl += '&ecosystem=' + encodeURIComponent(eco); }
    getJson('/summary', token)
      .then(function (summary) {
        return getJson(exposuresUrl, token).then(function (data) {
          return { summary: summary, data: data };
        });
      })
      .then(function (result) {
        hideError();
        summaryEl.innerHTML = '';
        exposuresEl.innerHTML = '';
        var summary = result.summary;
        addSummary('day', summary.day);
        addSummary('open_exposures', summary.open_exposures);
        addSummary('overdue', summary.overdue);
        addSummary('exploited_open', summary.exploited_open);
        addSummary('risk', summary.risk);
        var rows = result.data.exposures || [];
        for (var i = 0; i < rows.length && i < 50; i++) { addRow(rows[i]); }
        opened = true;
        activeToken = token;
      })
      .catch(function (err) {
        showError(err && err.message ? err.message : 'Could not load the fleet');
      });
  }

  openBtn.addEventListener('click', function () { load(); });
  refreshBtn.addEventListener('click', function () { load(); });
  ecoSel.addEventListener('change', function () {
    if (activeToken !== null) { load(activeToken); }
  });
})();
</script>
</body>
</html>
"""

SERVICE = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, fmt, *args):
        return

    def log_error(self, fmt, *args):
        return

    def _read_raw_body(self):
        cl = self.headers.get("Content-Length")
        if cl is None:
            return b""
        try:
            n = int(cl)
        except Exception:
            raise ValidationError("invalid Content-Length")
        if n < 0:
            raise ValidationError("invalid Content-Length")
        return self.rfile.read(n)

    def _read_body(self):
        if getattr(self, "_body_error", None) is not None:
            raise self._body_error
        return self._body_cache

    def _handle(self, method):
        self._body_cache = None
        self._body_error = None
        try:
            self._body_cache = self._read_raw_body()
        except ValidationError as exc:
            self._body_error = exc
            self._body_cache = b""
        try:
            target = self.path
            status, text = SERVICE.handle(method, target, self.headers, self._read_body)
        except ValidationError as exc:
            status, text = 422, dumps({"error": {"code": "validation_failed", "message": str(exc)}})
        except Exception:
            traceback.print_exc()
            status, text = 500, error_text("internal_error", "internal error")
        try:
            self.send_response(status)
            if status == 204:
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                body = (text or "").encode("utf-8")
                ctype = ("text/html; charset=utf-8"
                         if urlsplit(self.path).path == "/dashboard"
                         else "application/json")
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        except Exception:
            pass

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_PATCH(self):
        self._handle("PATCH")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


def main():
    global SERVICE
    SERVICE = Service(DB_PATH)
    server = Server(("0.0.0.0", PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
