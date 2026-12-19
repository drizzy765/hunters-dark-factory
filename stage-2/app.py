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
EXPORT_FORMAT = "exposure.stage1.v1"
EXPORT_FORMAT_V3 = "exposure.stage1.v3"
PORT = int(os.environ.get("PORT", "8080"))

VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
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


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def hash_body(text):
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).hexdigest()


def fix_by_days(severity):
    for floor, days in BANDS:
        if severity >= floor:
            return days
    return 180


@functools.lru_cache(maxsize=None)
def parse_version(value):
    if not isinstance(value, str):
        raise ValidationError("version must be a string")
    m = VERSION_RE.fullmatch(value)
    if not m:
        raise ValidationError("invalid version")
    return tuple(int(x) for x in m.groups())


def validate_version(value):
    return parse_version(value)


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


def validate_ranges(value):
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
            iv = validate_version(intro)
        if fixed is not None:
            fv = validate_version(fixed)
        if iv is not None and fv is not None and not (iv < fv):
            raise ValidationError("introduced must be older than fixed")
        out.append({"introduced": intro, "fixed": fixed})
    return out


def inside(version_tuple, ranges):
    for r in ranges:
        intro = r["introduced"]
        fixed = r["fixed"]
        if intro is not None and version_tuple < parse_version(intro):
            continue
        if fixed is not None and version_tuple >= parse_version(fixed):
            continue
        return True
    return False


def inside_parsed(version_tuple, ranges_parsed):
    for intro, fixed in ranges_parsed:
        if intro is not None and version_tuple < intro:
            continue
        if fixed is not None and version_tuple >= fixed:
            continue
        return True
    return False


def parse_ranges_parsed(ranges):
    out = []
    for r in ranges:
        intro = parse_version(r["introduced"]) if r["introduced"] is not None else None
        fixed = parse_version(r["fixed"]) if r["fixed"] is not None else None
        out.append((intro, fixed))
    return out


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
        if db_path != ":memory:":
            parent = os.path.dirname(db_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
        self.lock = RWLock()
        self.summary_lock = threading.Lock()
        self.summary_cache = None
        self.export_cache = None
        self.highest_day = 0
        self.conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self._load_caches()

    def _init_schema(self):
        c = self.conn
        c.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS teams(team_id TEXT PRIMARY KEY)")
        c.execute("CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY, caller TEXT NOT NULL, active INTEGER NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS deployments(deployment_id TEXT PRIMARY KEY, team_id TEXT NOT NULL, criticality INTEGER NOT NULL, windows TEXT NOT NULL, last_scan_day INTEGER)")
        c.execute("CREATE TABLE IF NOT EXISTS deployment_packages(deployment_id TEXT NOT NULL, package TEXT NOT NULL, version TEXT NOT NULL, PRIMARY KEY(deployment_id, package))")
        c.execute("CREATE TABLE IF NOT EXISTS releases(package TEXT NOT NULL, version TEXT NOT NULL, day INTEGER NOT NULL, PRIMARY KEY(package, version))")
        c.execute("CREATE TABLE IF NOT EXISTS advisories(advisory_id TEXT PRIMARY KEY, package TEXT NOT NULL, ranges TEXT NOT NULL, severity INTEGER NOT NULL, likelihood INTEGER NOT NULL, published_day INTEGER NOT NULL, exploited_day INTEGER)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_adv_package ON advisories(package)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_dp_package ON deployment_packages(package)")
        c.execute("CREATE TABLE IF NOT EXISTS scans(id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id TEXT NOT NULL, day INTEGER NOT NULL, packages TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS changes(id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id TEXT NOT NULL, day INTEGER NOT NULL, criticality INTEGER, windows TEXT)")
        c.execute("CREATE TABLE IF NOT EXISTS exposures(id INTEGER PRIMARY KEY AUTOINCREMENT, deployment_id TEXT NOT NULL, advisory_id TEXT NOT NULL, package TEXT NOT NULL, version TEXT NOT NULL, opened_day INTEGER NOT NULL, fix_by INTEGER NOT NULL, open INTEGER NOT NULL)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_exp_open ON exposures(open, deployment_id, advisory_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_exp_dep ON exposures(open, deployment_id)")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS uniq_open_exposure ON exposures(deployment_id, advisory_id) WHERE open = 1")
        c.execute("CREATE TABLE IF NOT EXISTS plans(day INTEGER PRIMARY KEY, slots INTEGER NOT NULL, upgrades TEXT NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS idempotency(caller TEXT NOT NULL, key TEXT NOT NULL, path TEXT NOT NULL, body TEXT NOT NULL, status INTEGER NOT NULL, response TEXT NOT NULL, body_z TEXT, response_z TEXT, PRIMARY KEY(caller, key))")
        cols = [r[1] for r in c.execute("PRAGMA table_info(idempotency)").fetchall()]
        if "response_z" not in cols:
            c.execute("ALTER TABLE idempotency ADD COLUMN response_z TEXT")
        if "body_z" not in cols:
            c.execute("ALTER TABLE idempotency ADD COLUMN body_z TEXT")
        missing_r = c.execute("SELECT caller, key, response FROM idempotency WHERE response_z IS NULL").fetchall()
        for caller, key, response in missing_r:
            rz = base64.b64encode(zlib.compress(response.encode("utf-8"), 6)).decode("ascii")
            c.execute("UPDATE idempotency SET response_z=? WHERE caller=? AND key=?", (rz, caller, key))
        missing_b = c.execute("SELECT caller, key, body FROM idempotency WHERE body_z IS NULL").fetchall()
        for caller, key, body in missing_b:
            bz = base64.b64encode(zlib.compress(body.encode("utf-8"), 6)).decode("ascii")
            c.execute("UPDATE idempotency SET body_z=? WHERE caller=? AND key=?", (bz, caller, key))
        row = c.execute("SELECT value FROM meta WHERE key='highest_day'").fetchone()
        if row is None:
            c.execute("INSERT INTO meta(key, value) VALUES('highest_day', '0')")

    def _load_caches(self):
        c = self.conn
        row = c.execute("SELECT value FROM meta WHERE key='highest_day'").fetchone()
        highest = int(row[0]) if row else 0
        teams = [r[0] for r in c.execute("SELECT team_id FROM teams")]
        tokens = [(t, ca, ac) for t, ca, ac in
                  c.execute("SELECT token, caller, active FROM tokens")]
        deps = []
        dep_map = {}
        for did, tid, crit, wins, last_scan in c.execute(
                "SELECT deployment_id, team_id, criticality, windows, last_scan_day FROM deployments"):
            dep_map[did] = len(deps)
            deps.append([did, tid, crit, json.loads(wins), last_scan, []])
        for did, pkg, ver in c.execute(
                "SELECT deployment_id, package, version FROM deployment_packages"):
            if did in dep_map:
                deps[dep_map[did]][5].append((did, pkg, ver))
        deps = [tuple(d) for d in deps]
        releases = [(p, v, d) for p, v, d in
                    c.execute("SELECT package, version, day FROM releases ORDER BY rowid")]
        advisories = []
        for aid, pkg, ranges_json, sev, like, pub, exp in c.execute(
                "SELECT advisory_id, package, ranges, severity, likelihood, published_day, exploited_day FROM advisories ORDER BY rowid"):
            advisories.append((aid, pkg, json.loads(ranges_json), sev, like, pub, exp))
        scans = []
        for sid, did, day, pkgs_json in c.execute(
                "SELECT id, deployment_id, day, packages FROM scans ORDER BY id"):
            pkgs = json.loads(pkgs_json)
            if pkgs and isinstance(pkgs[0], dict):
                pkgs = [[x["package"], x["version"]] for x in pkgs]
            scans.append((did, day, pkgs))
        changes = []
        for did, day, crit, wins in c.execute(
                "SELECT deployment_id, day, criticality, windows FROM changes ORDER BY id"):
            changes.append((did, day, crit, None if wins is None else json.loads(wins)))
        exps = []
        exp_ids = []
        for eid, did, aid, pkg, ver, opened, fix, is_open in c.execute(
                "SELECT id, deployment_id, advisory_id, package, version, opened_day, fix_by, open FROM exposures ORDER BY id"):
            exps.append((did, aid, pkg, ver, opened, fix, is_open))
            exp_ids.append(eid)
        plans = []
        for day, slots, ups_json in c.execute("SELECT day, slots, upgrades FROM plans ORDER BY day"):
            ups = json.loads(ups_json)
            if ups and isinstance(ups[0], dict):
                ups = [[u["deployment_id"], u["package"], u["version"]] for u in ups]
            plans.append((day, slots, ups))
        idems = []
        for caller, key, path, bz, status, rz in c.execute(
                "SELECT caller, key, path, body_z, status, response_z FROM idempotency ORDER BY rowid"):
            if not bz.startswith("h:"):
                body = zlib.decompress(base64.b64decode(bz.encode("ascii"))).decode("utf-8")
                bz = "h:" + hash_body(body)
            idems.append((caller, key, path, bz, status, rz))
        state = {
            "highest_day": highest,
            "teams": teams,
            "tokens": tokens,
            "deployments": deps,
            "releases": releases,
            "advisories": advisories,
            "scans": scans,
            "changes": changes,
            "exposures": exps,
            "plans": plans,
            "idempotency": idems,
            "_exposure_ids": exp_ids,
        }
        self._apply_state(state)

    def _apply_state(self, state):
        self.highest_day = state["highest_day"]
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
        self.release_cache = {}
        self.release_versions = {}
        for idx, (pkg, ver, day) in enumerate(state["releases"]):
            self.release_index[(pkg, ver)] = idx
            self.release_list.append((pkg, ver, day))
            bisect.insort(self.release_cache.setdefault(pkg, []), (parse_version(ver), ver))
            self.release_versions.setdefault(pkg, set()).add(ver)
        self.adv_by_id = {}
        self.pkg_advs = {}
        self.adv_order = []
        self.adv_index = {}
        self.adv_rows = {}
        for idx, (aid, pkg, ranges, sev, like, pub, exp) in enumerate(state["advisories"]):
            self.adv_order.append(aid)
            self.adv_index[aid] = idx
            self.adv_rows[aid] = [aid, pkg, ranges, sev, like, pub, exp]
            lst = self.pkg_advs.setdefault(pkg, [])
            self.adv_by_id[aid] = {
                "id": aid, "package": pkg, "ranges": ranges,
                "ranges_parsed": parse_ranges_parsed(ranges),
                "severity": sev, "likelihood": like, "published_day": pub,
                "exploited_day": exp, "idx": len(lst)}
            lst.append(aid)
        self.dep_order = sorted(d[0] for d in state["deployments"])
        self.dep_index = {did: i for i, did in enumerate(self.dep_order)}
        self.dep_info = {}
        self.dep_pkgs = {}
        self.dep_last_scan = {}
        self.team_of_dep = {}
        self.pkg_running = {}
        for did, tid, crit, wlist, last_scan, pkgs in state["deployments"]:
            mask = 0
            for w in wlist:
                mask |= 1 << w
            self.dep_info[did] = [crit, mask, list(wlist)]
            self.dep_last_scan[did] = last_scan
            self.team_of_dep[did] = tid
            pmap = {}
            for _pdid, pname, ver in pkgs:
                pmap[pname] = ver
                self.pkg_running.setdefault(pname, {})[did] = ver
            self.dep_pkgs[did] = pmap
        self.scan_rows = []
        rel_index = self.release_index
        dep_index = self.dep_index
        for did, day, pkgs in state["scans"]:
            ridxs = [rel_index[(p, v)] for p, v in pkgs]
            self.scan_rows.append([dep_index[did], day, ridxs])
        self.change_rows = []
        for did, day, crit, wins in state["changes"]:
            self.change_rows.append([dep_index[did], day, crit, wins])
        self.exp_rows = {}
        self.dep_open = {}
        self.dep_pairs = {}
        self.exp_by_team = {}
        self.exp_by_dep = {}
        rows_tmp = []
        exp_ids = state.get("_exposure_ids")
        adv_index = self.adv_index
        for i, (did, aid, pkg, ver, opened, fix, is_open) in enumerate(state["exposures"]):
            eid = exp_ids[i] if exp_ids is not None else i + 1
            di = dep_index[did]
            ai = adv_index[aid]
            ri = rel_index[(pkg, ver)]
            self.exp_rows[eid] = [di, ai, ri, opened, fix, 1 if is_open else 0]
            if is_open:
                self.dep_open.setdefault(did, {})[aid] = [eid, pkg, ver, opened, fix]
                self.dep_pairs.setdefault(did, {}).setdefault(pkg, {})[aid] = fix
                rows_tmp.append((did, aid, pkg, ver, opened, fix, self.team_of_dep[did]))
        rows_tmp.sort(key=lambda r: (r[0], r[1]))
        self.exp_global = rows_tmp
        for row in rows_tmp:
            self.exp_by_team.setdefault(row[6], []).append(row)
            self.exp_by_dep.setdefault(row[0], []).append(row)
        self.plan_days = set()
        self.plan_rows = []
        for day, slots, ups in state["plans"]:
            self.plan_days.add(day)
            uidx = [[dep_index[did], rel_index[(p, v)]] for did, p, v in ups]
            self.plan_rows.append([day, slots, uidx])
        self.idem_rows = {}
        for caller, key, path, bz, status, rz in state["idempotency"]:
            bh = bz[2:] if bz.startswith("h:") else bz
            self.idem_rows[(caller, key)] = [caller, key, path, bh, status, rz]
        self.mask_cache = {}
        self.pkg_plan_cache = {}
        self.summary_cache = None
        self.export_cache = None

    def _row_add(self, row):
        bisect.insort(self.exp_global, row)
        bisect.insort(self.exp_by_team.setdefault(row[6], []), row)
        bisect.insort(self.exp_by_dep.setdefault(row[0], []), row)

    def _row_remove(self, row):
        for lst in (self.exp_global, self.exp_by_team.get(row[6]), self.exp_by_dep.get(row[0])):
            if lst is None:
                continue
            i = bisect.bisect_left(lst, row)
            if i < len(lst) and lst[i] == row:
                lst.pop(i)

    def _warm_pkg(self, pkg):
        info = self._pkg_plan_info(pkg)
        for _vt, vs in info["rels"]:
            self._pair_options(info, vs)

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
        if route in ("releases", "advisories_create", "advisory_exploited"):
            return kind == "feed"
        if route == "deployment_scans":
            return kind == "scanner"
        if route == "deployment_get":
            return kind in ("ops", "team")
        if route == "exposures_list":
            return kind in ("ops", "team")
        return False

    def route_for(self, method, path):
        segs = path.split("/")
        if method == "GET":
            if path == "/health":
                return ("health", {})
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
            if len(segs) == 4 and segs[0] == "" and segs[1] == "advisories" and segs[2] and segs[3] == "exploited":
                return ("advisory_exploited", {"advisory_id": segs[2]})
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
        if name == "advisory_get":
            return self.do_advisory_get(params["advisory_id"])
        if name == "deployment_scans":
            return self.do_deployment_scans(caller, params["deployment_id"], headers, read_body)
        if name == "deployment_changes":
            return self.do_deployment_changes(caller, params["deployment_id"], headers, read_body)
        if name == "deployment_get":
            return self.do_deployment_get(caller, params["deployment_id"])
        if name == "exposures_list":
            return self.do_exposures_list(caller, query)
        if name == "plans_create":
            return self.do_plans_create(caller, headers, read_body)
        if name == "summary":
            return self.do_summary()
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
                          "advisories", "releases", "deployment_packages",
                          "deployments", "tokens", "teams"):
                c.execute(f"DELETE FROM {table}")
            for tid, tok in parsed_teams:
                c.execute("INSERT INTO teams(team_id) VALUES(?)", (tid,))
                c.execute("INSERT INTO tokens(token, caller, active) VALUES(?, ?, 1)", (tok, f"team:{tid}"))
            c.execute("INSERT INTO tokens(token, caller, active) VALUES(?, 'role:feed', 1)", (feed_token,))
            c.execute("INSERT INTO tokens(token, caller, active) VALUES(?, 'role:scanner', 1)", (scanner_token,))
            c.execute("INSERT INTO tokens(token, caller, active) VALUES(?, 'role:ops', 1)", (ops_token,))
            for did, tid, crit, windows in parsed_deployments:
                c.execute("INSERT INTO deployments(deployment_id, team_id, criticality, windows, last_scan_day) VALUES(?, ?, ?, ?, NULL)",
                          (did, tid, crit, dumps(windows)))
            self.set_highest_day(0)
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
            rel_index = self.release_index
            dep_pkgs = self.dep_pkgs
            dep_info = self.dep_info
            team_of_dep = self.team_of_dep
            dep_last_scan = self.dep_last_scan
            for did in self.dep_order:
                info = dep_info[did]
                pkgs = dep_pkgs.get(did, {})
                dep_rows.append([did, team_of_dep[did], info[0], info[2],
                                 dep_last_scan.get(did),
                                 [rel_index[(p, pkgs[p])] for p in sorted(pkgs)]])
            payload_text = (
                '{"highest_day":' + str(self.highest_day) +
                ',"teams":' + dumps(sorted(self.teams)) +
                ',"tokens":' + dumps(tok_rows) +
                ',"deployments":' + dumps(dep_rows) +
                ',"releases":' + dumps(self.release_list) +
                ',"advisories":' + dumps([self.adv_rows[aid] for aid in self.adv_order]) +
                ',"scans":' + dumps(self.scan_rows) +
                ',"changes":' + dumps(self.change_rows) +
                ',"exposures":' + dumps(list(self.exp_rows.values())) +
                ',"plans":' + dumps(self.plan_rows) +
                ',"idempotency":' + dumps(list(self.idem_rows.values())) + '}')
            checksum = hashlib.blake2b(payload_text.encode("utf-8"),
                                       digest_size=16).hexdigest()
            text = ('{"format":"' + EXPORT_FORMAT_V3 + '","payload":' +
                    payload_text + ',"checksum":"' + checksum + '"}')
            self.export_cache = text
            return 200, text
        finally:
            if gc_was:
                gc.enable()

    def validate_export_doc(self, doc):
        if not isinstance(doc, dict):
            raise ValidationError("body must be an object")
        fmt = doc.get("format")
        if fmt == EXPORT_FORMAT_V3:
            require_exact(doc, ("format", "payload", "checksum"))
            payload = doc["payload"]
            checksum = doc["checksum"]
            if not isinstance(payload, dict) or not isinstance(checksum, str):
                raise ValidationError("invalid export document")
            canonical = dumps(payload)
            if hashlib.blake2b(canonical.encode("utf-8"),
                               digest_size=16).hexdigest() != checksum:
                raise ValidationError("invalid export checksum")
            return self._validate_export_v3(payload)
        require_exact(doc, ("format", "encoding", "data", "checksum"))
        if fmt != EXPORT_FORMAT or doc["encoding"] != "base64":
            raise ValidationError("unknown export format")
        return self._validate_export_v1(doc)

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
                ver = validate_version(p["version"])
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
            validate_version(r["version"])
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
            ranges = validate_ranges(a["ranges"])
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
                validate_version(p["version"])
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
            validate_version(e["version"])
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
            parsed_exposures.append((did, aid, pname, e["version"], opened, fix_by, 1 if is_open else 0))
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
                validate_version(u["version"])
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
            if (caller, key) in idem_keys:
                raise ValidationError("duplicate idempotency key")
            idem_keys.add((caller, key))
            bz = item["body_z"]
            rz = item["response_z"]
            if not isinstance(item["path"], str) or not isinstance(bz, str) or not isinstance(rz, str):
                raise ValidationError("invalid idempotency record")
            try:
                body_canon = zlib.decompress(base64.b64decode(bz.encode("ascii"), validate=True)).decode("utf-8")
                response = zlib.decompress(base64.b64decode(rz.encode("ascii"), validate=True)).decode("utf-8")
            except Exception:
                raise ValidationError("invalid idempotency record")
            if type(item["status"]) is not int or not (100 <= item["status"] <= 599):
                raise ValidationError("invalid idempotency status")
            parsed_idems.append((caller, key, item["path"], "h:" + hash_body(body_canon), item["status"], rz))
        return {
            "highest_day": highest_day,
            "teams": list(team_set),
            "tokens": parsed_tokens,
            "deployments": parsed_deps,
            "releases": parsed_releases,
            "advisories": parsed_advisories,
            "scans": parsed_scans,
            "changes": parsed_changes,
            "exposures": parsed_exposures,
            "plans": parsed_plans,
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
                validate_version(r[1])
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
                ranges = validate_ranges(a[2])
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
                                         opened, fix_by, is_open))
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
            parsed_idems = [(c, k, pth, "h:" + bh, st, rz)
                            for c, k, pth, bh, st, rz in idems]
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("invalid export payload")
        return {
            "highest_day": highest_day,
            "teams": list(team_set),
            "tokens": parsed_tokens,
            "deployments": parsed_deps,
            "releases": parsed_releases,
            "advisories": parsed_advisories,
            "scans": parsed_scans,
            "changes": parsed_changes,
            "exposures": parsed_exposures,
            "plans": parsed_plans,
            "idempotency": parsed_idems,
        }

    def do_import(self, read_body):
        doc = self.read_json(read_body)
        state = self.validate_export_doc(doc)
        c = self.conn
        gc_was = gc.isenabled()
        gc.disable()
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                for table in ("idempotency", "plans", "exposures", "changes", "scans",
                              "advisories", "releases", "deployment_packages",
                              "deployments", "tokens", "teams"):
                    c.execute(f"DELETE FROM {table}")
                for index in ("idx_adv_package", "idx_dp_package", "idx_exp_open",
                              "idx_exp_dep", "uniq_open_exposure"):
                    c.execute(f"DROP INDEX IF EXISTS {index}")
                c.executemany("INSERT INTO teams(team_id) VALUES(?)",
                              [(tid,) for tid in state["teams"]])
                c.executemany("INSERT INTO tokens(token, caller, active) VALUES(?, ?, ?)",
                              state["tokens"])
                dep_rows = []
                dp_rows = []
                for did, tid, crit, windows, last_scan, pkgs in state["deployments"]:
                    dep_rows.append((did, tid, crit, dumps(windows), last_scan))
                    dp_rows.extend(pkgs)
                c.executemany("INSERT INTO deployments(deployment_id, team_id, criticality, windows, last_scan_day) VALUES(?, ?, ?, ?, ?)",
                              dep_rows)
                c.executemany("INSERT INTO deployment_packages(deployment_id, package, version) VALUES(?, ?, ?)",
                              dp_rows)
                c.executemany("INSERT INTO releases(package, version, day) VALUES(?, ?, ?)",
                              state["releases"])
                c.executemany("INSERT INTO advisories(advisory_id, package, ranges, severity, likelihood, published_day, exploited_day) VALUES(?, ?, ?, ?, ?, ?, ?)",
                              [(aid, pname, dumps(ranges), sev, like, pub, exp)
                               for aid, pname, ranges, sev, like, pub, exp in state["advisories"]])
                c.executemany("INSERT INTO scans(deployment_id, day, packages) VALUES(?, ?, ?)",
                              [(did, day, dumps(pkgs)) for did, day, pkgs in state["scans"]])
                c.executemany("INSERT INTO changes(deployment_id, day, criticality, windows) VALUES(?, ?, ?, ?)",
                              [(did, day, crit, None if wins is None else dumps(wins))
                               for did, day, crit, wins in state["changes"]])
                c.executemany("INSERT INTO exposures(id, deployment_id, advisory_id, package, version, opened_day, fix_by, open) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                              [(i + 1, did, aid, pname, ver, opened, fix_by, is_open)
                               for i, (did, aid, pname, ver, opened, fix_by, is_open)
                               in enumerate(state["exposures"])])
                c.executemany("INSERT INTO plans(day, slots, upgrades) VALUES(?, ?, ?)",
                              [(day, slots, dumps(ups)) for day, slots, ups in state["plans"]])
                c.executemany("INSERT INTO idempotency(caller, key, path, body, status, response, body_z, response_z) VALUES(?, ?, ?, '', ?, '', ?, ?)",
                              [(caller, key, path, status, bz, rz)
                               for caller, key, path, bz, status, rz in state["idempotency"]])
                self.set_highest_day(state["highest_day"])
                c.execute("CREATE INDEX IF NOT EXISTS idx_adv_package ON advisories(package)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_dp_package ON deployment_packages(package)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_exp_open ON exposures(open, deployment_id, advisory_id)")
                c.execute("CREATE INDEX IF NOT EXISTS idx_exp_dep ON exposures(open, deployment_id)")
                c.execute("CREATE UNIQUE INDEX IF NOT EXISTS uniq_open_exposure ON exposures(deployment_id, advisory_id) WHERE open = 1")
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
        row = self.conn.execute(
            "SELECT path, body_z, status, response_z FROM idempotency WHERE caller=? AND key=?",
            (caller, key)).fetchone()
        if row is None:
            return None
        rpath, bz, status, rz = row
        if bz.startswith("h:"):
            same = rpath == path and bz == "h:" + hash_body(body_canon)
        else:
            rbody = zlib.decompress(base64.b64decode(bz.encode("ascii"))).decode("utf-8")
            same = rpath == path and rbody == body_canon
        if same:
            response = zlib.decompress(base64.b64decode(rz.encode("ascii"))).decode("utf-8")
            return (status, response)
        return (409, error_text("idempotency_key_reuse", "idempotency key reused"))

    def run_idempotent(self, caller, path, key, body_canon, day, action):
        repeat = self.idem_lookup(caller, key, path, body_canon)
        if repeat is not None:
            return repeat
        c = self.conn
        c.execute("BEGIN IMMEDIATE")
        try:
            repeat = self.idem_lookup(caller, key, path, body_canon)
            if repeat is not None:
                c.execute("ROLLBACK")
                return repeat
            highest = self.get_highest_day()
            if day < highest:
                text = error_text("stale_time", "day is lower than the highest accepted day")
                self.store_idem(caller, key, path, body_canon, 409, text)
                c.execute("COMMIT")
                self.export_cache = None
                return 409, text
            try:
                status, obj, day_accepted = action()
            except ApiError as exc:
                text = error_text(exc.code, exc.message)
                if exc.status not in (401, 403):
                    self.store_idem(caller, key, path, body_canon, exc.status, text)
                    c.execute("COMMIT")
                    self.export_cache = None
                else:
                    c.execute("ROLLBACK")
                return exc.status, text
            text = dumps(obj)
            self.store_idem(caller, key, path, body_canon, status, text)
            if day_accepted is not None:
                self.set_highest_day(day_accepted)
            c.execute("COMMIT")
            self.export_cache = None
            return status, text
        except Exception:
            c.execute("ROLLBACK")
            self._load_caches()
            raise

    def store_idem(self, caller, key, path, body_canon, status, response):
        rz = base64.b64encode(zlib.compress(response.encode("utf-8"), 6)).decode("ascii")
        bh = "h:" + hash_body(body_canon)
        self.conn.execute(
            "INSERT OR REPLACE INTO idempotency(caller, key, path, body, status, response, body_z, response_z) VALUES(?, ?, ?, '', ?, '', ?, ?)",
            (caller, key, path, status, bh, rz))
        self.idem_rows[(caller, key)] = [caller, key, path, bh[2:], status, rz]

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
        require_exact(body, ("package", "version", "day"))
        package = validate_package(body["package"])
        validate_version(body["version"])
        version = body["version"]
        day = validate_day(body["day"])
        path = "/releases"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            if version in self.release_versions.get(package, ()):
                raise ApiError(409, "already_released", "release already exists")
            self.conn.execute("INSERT INTO releases(package, version, day) VALUES(?, ?, ?)", (package, version, day))
            bisect.insort(self.release_cache.setdefault(package, []), (parse_version(version), version))
            self.release_versions.setdefault(package, set()).add(version)
            self.release_index[(package, version)] = len(self.release_list)
            self.release_list.append((package, version, day))
            self.pkg_plan_cache.pop(package, None)
            self.mask_cache.pop(package, None)
            return 201, {"release": {"package": package, "version": version, "day": day}}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def advisory_obj(self, row):
        return {
            "advisory_id": row[0],
            "package": row[1],
            "ranges": json.loads(row[2]),
            "severity": row[3],
            "likelihood": row[4],
            "published_day": row[5],
            "exploited_day": row[6],
        }

    def advisory_obj_cached(self, advisory_id):
        adv = self.adv_by_id.get(advisory_id)
        if adv is None:
            return None
        return {
            "advisory_id": advisory_id,
            "package": adv["package"],
            "ranges": adv["ranges"],
            "severity": adv["severity"],
            "likelihood": adv["likelihood"],
            "published_day": adv["published_day"],
            "exploited_day": adv["exploited_day"],
        }

    def get_advisory_row(self, advisory_id):
        return self.conn.execute(
            "SELECT advisory_id, package, ranges, severity, likelihood, published_day, exploited_day FROM advisories WHERE advisory_id=?",
            (advisory_id,)).fetchone()

    def do_advisories_create(self, caller, headers, read_body):
        body = self.read_json(read_body)
        require_exact(body, ("advisory_id", "package", "ranges", "severity", "likelihood", "day"))
        advisory_id = validate_id(body["advisory_id"])
        package = validate_package(body["package"])
        ranges = validate_ranges(body["ranges"])
        severity = validate_int_range(body["severity"], 0, 100)
        likelihood = validate_int_range(body["likelihood"], 0, 1000)
        day = validate_day(body["day"])
        path = "/advisories"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            if advisory_id in self.adv_by_id:
                raise ApiError(409, "already_exists", "advisory already exists")
            self.conn.execute(
                "INSERT INTO advisories(advisory_id, package, ranges, severity, likelihood, published_day, exploited_day) VALUES(?, ?, ?, ?, ?, ?, NULL)",
                (advisory_id, package, dumps(ranges), severity, likelihood, day))
            adv = {"advisory_id": advisory_id, "package": package, "ranges": ranges,
                   "severity": severity, "likelihood": likelihood,
                   "published_day": day, "exploited_day": None}
            lst = self.pkg_advs.setdefault(package, [])
            parsed_ranges = parse_ranges_parsed(ranges)
            self.adv_by_id[advisory_id] = {
                "id": advisory_id, "package": package, "ranges": ranges,
                "ranges_parsed": parsed_ranges,
                "severity": severity, "likelihood": likelihood, "published_day": day,
                "exploited_day": None, "idx": len(lst)}
            lst.append(advisory_id)
            self.adv_index[advisory_id] = len(self.adv_order)
            self.adv_order.append(advisory_id)
            self.adv_rows[advisory_id] = [advisory_id, package, ranges, severity, likelihood, day, None]
            self.mask_cache.pop(package, None)
            self.pkg_plan_cache.pop(package, None)
            fix = day + fix_by_days(severity)
            a_idx = self.adv_index[advisory_id]
            for did, ver in self.pkg_running.get(package, {}).items():
                if inside_parsed(parse_version(ver), parsed_ranges):
                    cur = self.conn.execute(
                        "INSERT INTO exposures(deployment_id, advisory_id, package, version, opened_day, fix_by, open) VALUES(?, ?, ?, ?, ?, ?, 1)",
                        (did, advisory_id, package, ver, day, fix))
                    eid = cur.lastrowid
                    self.exp_rows[eid] = [self.dep_index[did], a_idx,
                                          self.release_index[(package, ver)], day, fix, 1]
                    self.dep_open.setdefault(did, {})[advisory_id] = [eid, package, ver, day, fix]
                    self.dep_pairs.setdefault(did, {}).setdefault(package, {})[advisory_id] = fix
                    self._row_add((did, advisory_id, package, ver, day, fix, self.team_of_dep[did]))
                    self.summary_cache = None
            return 201, {"advisory": adv}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_advisory_exploited(self, caller, advisory_id, headers, read_body):
        if self.get_advisory_row(advisory_id) is None:
            raise ApiError(404, "not_found", "unknown advisory")
        body = self.read_json(read_body)
        require_exact(body, ("day",))
        day = validate_day(body["day"])
        path = f"/advisories/{advisory_id}/exploited"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            row = self.get_advisory_row(advisory_id)
            if row is None:
                raise ApiError(404, "not_found", "unknown advisory")
            if row[6] is not None:
                raise ApiError(409, "already_exploited", "advisory already flagged exploited")
            self.conn.execute("UPDATE advisories SET exploited_day=? WHERE advisory_id=?", (day, advisory_id))
            adv = self.adv_by_id.get(advisory_id)
            if adv is not None:
                adv["exploited_day"] = day
                self.adv_rows[advisory_id] = [
                    advisory_id, adv["package"], adv["ranges"], adv["severity"],
                    adv["likelihood"], adv["published_day"], day]
                self.summary_cache = None
            return 200, {"advisory": self.advisory_obj_cached(advisory_id)}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_advisory_get(self, advisory_id):
        adv = self.advisory_obj_cached(advisory_id)
        if adv is None:
            raise ApiError(404, "not_found", "unknown advisory")
        return 200, dumps({"advisory": adv})

    def deployment_record(self, deployment_id):
        info = self.dep_info.get(deployment_id)
        if info is None:
            return None
        pkgs = self.dep_pkgs.get(deployment_id, {})
        packages = [{"package": p, "version": pkgs[p]} for p in sorted(pkgs)]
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
        require_exact(body, ("day", "packages"))
        day = validate_day(body["day"])
        packages = body["packages"]
        if not isinstance(packages, list):
            raise ValidationError("packages must be a list")
        parsed = {}
        for item in packages:
            require_exact(item, ("package", "version"))
            pname = validate_package(item["package"])
            validate_version(item["version"])
            if pname in parsed:
                raise ValidationError("duplicate package")
            parsed[pname] = item["version"]
        path = f"/deployments/{deployment_id}/scans"
        body_canon = canonical(body)
        key = self.idem_key(headers)

        def action():
            rel = self.release_versions
            for pname, ver in parsed.items():
                if ver not in rel.get(pname, ()):
                    raise ApiError(409, "unknown_release", "package version not released")
            old_pkgs = self.dep_pkgs.get(deployment_id, {})
            same = parsed == old_pkgs
            didx = self.dep_index[deployment_id]
            pairs = [[p, parsed[p]] for p in sorted(parsed)]
            ridxs = [self.release_index[(p, v)] for p, v in pairs]
            self.conn.execute("INSERT INTO scans(deployment_id, day, packages) VALUES(?, ?, ?)",
                              (deployment_id, day, dumps(pairs)))
            self.scan_rows.append([didx, day, ridxs])
            if not same:
                self.conn.execute("DELETE FROM deployment_packages WHERE deployment_id=?", (deployment_id,))
                self.conn.executemany(
                    "INSERT INTO deployment_packages(deployment_id, package, version) VALUES(?, ?, ?)",
                    [(deployment_id, pname, ver) for pname, ver in parsed.items()])
                running = self.pkg_running
                for pname in old_pkgs:
                    if pname not in parsed:
                        pmap = running.get(pname)
                        if pmap is not None:
                            pmap.pop(deployment_id, None)
                            if not pmap:
                                del running[pname]
                for pname, ver in parsed.items():
                    running.setdefault(pname, {})[deployment_id] = ver
                self.dep_pkgs[deployment_id] = dict(parsed)
                self.refresh_exposures(deployment_id, day)
            self.conn.execute("UPDATE deployments SET last_scan_day=? WHERE deployment_id=?", (day, deployment_id))
            self.dep_last_scan[deployment_id] = day
            return 200, {"deployment": self.deployment_record(deployment_id)}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def refresh_exposures(self, deployment_id, day):
        running = self.dep_pkgs.get(deployment_id, {})
        desired = {}
        for pkg, ver in running.items():
            adv_ids = self.pkg_advs.get(pkg, ())
            if not adv_ids:
                continue
            vt = parse_version(ver)
            for aid in adv_ids:
                adv = self.adv_by_id[aid]
                if inside_parsed(vt, adv["ranges_parsed"]):
                    desired[aid] = (pkg, ver, adv["severity"])
        team = self.team_of_dep[deployment_id]
        didx = self.dep_index[deployment_id]
        adv_index = self.adv_index
        rel_index = self.release_index
        changed = False
        dop = self.dep_open.get(deployment_id)
        pmap = self.dep_pairs.get(deployment_id)
        if dop:
            for aid in list(dop.keys()):
                eid, pkg, ver, opened, fix_by = dop[aid]
                old_row = (deployment_id, aid, pkg, ver, opened, fix_by, team)
                if aid in desired:
                    apkg, aver, sev = desired.pop(aid)
                    if pkg != apkg or ver != aver:
                        self._row_remove(old_row)
                        self.conn.execute("UPDATE exposures SET package=?, version=? WHERE id=?",
                                          (apkg, aver, eid))
                        dop[aid] = [eid, apkg, aver, opened, fix_by]
                        self.exp_rows[eid] = [didx, adv_index[aid],
                                              rel_index[(apkg, aver)], opened, fix_by, 1]
                        new_row = (deployment_id, aid, apkg, aver, opened, fix_by, team)
                        self._row_add(new_row)
                        if pmap is not None:
                            if pkg != apkg:
                                amap = pmap.get(pkg)
                                if amap is not None:
                                    amap.pop(aid, None)
                                    if not amap:
                                        pmap.pop(pkg, None)
                            pmap.setdefault(apkg, {})[aid] = fix_by
                            if not pmap:
                                self.dep_pairs.pop(deployment_id, None)
                                pmap = None
                        changed = True
                    else:
                        if pmap is not None:
                            pmap.setdefault(pkg, {})[aid] = fix_by
                else:
                    self._row_remove(old_row)
                    self.conn.execute("UPDATE exposures SET open=0 WHERE id=?", (eid,))
                    self.exp_rows[eid] = [didx, adv_index[aid],
                                          rel_index[(pkg, ver)], opened, fix_by, 0]
                    del dop[aid]
                    if pmap is not None:
                        amap = pmap.get(pkg)
                        if amap is not None:
                            amap.pop(aid, None)
                            if not amap:
                                pmap.pop(pkg, None)
                        if not pmap:
                            self.dep_pairs.pop(deployment_id, None)
                            pmap = None
                    changed = True
            if not dop:
                self.dep_open.pop(deployment_id, None)
        if desired:
            dop = self.dep_open.setdefault(deployment_id, {})
            if pmap is None:
                pmap = self.dep_pairs.setdefault(deployment_id, {})
            for aid, (pkg, ver, sev) in desired.items():
                new_fix = day + fix_by_days(sev)
                cur = self.conn.execute(
                    "INSERT INTO exposures(deployment_id, advisory_id, package, version, opened_day, fix_by, open) VALUES(?, ?, ?, ?, ?, ?, 1)",
                    (deployment_id, aid, pkg, ver, day, new_fix))
                eid = cur.lastrowid
                dop[aid] = [eid, pkg, ver, day, new_fix]
                pmap.setdefault(pkg, {})[aid] = new_fix
                self._row_add((deployment_id, aid, pkg, ver, day, new_fix, team))
                self.exp_rows[eid] = [didx, adv_index[aid],
                                      rel_index[(pkg, ver)], day, new_fix, 1]
            changed = True
        if changed:
            self.summary_cache = None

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
            self.conn.execute("INSERT INTO changes(deployment_id, day, criticality, windows) VALUES(?, ?, ?, ?)",
                              (deployment_id, day, crit, None if wins is None else dumps(wins)))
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
            self.change_rows.append([self.dep_index[deployment_id], day, crit, wins])
            if crit is not None:
                self.summary_cache = None
            return 200, {"deployment": self.deployment_record(deployment_id)}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def do_deployment_get(self, caller, deployment_id):
        if deployment_id not in self.dep_info:
            raise ApiError(404, "not_found", "unknown deployment")
        kind, team_id = self.caller_kind(caller)
        if kind == "team" and self.team_of_dep[deployment_id] != team_id:
            raise ApiError(404, "not_found", "unknown deployment")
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
        allowed = {"deployment_id", "limit", "after"}
        if set(params.keys()) - allowed:
            raise ValidationError("unknown query parameter")
        for key, vals in params.items():
            if len(vals) != 1:
                raise ValidationError("repeated query parameter")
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
        kind, team_id = self.caller_kind(caller)
        dep_filter = None
        if "deployment_id" in params:
            dep_filter = params["deployment_id"][0]
            if dep_filter not in self.dep_info:
                raise ApiError(404, "not_found", "unknown deployment")
            if kind == "team" and self.team_of_dep[dep_filter] != team_id:
                raise ApiError(404, "not_found", "unknown deployment")
        if dep_filter is not None:
            source = self.exp_by_dep.get(dep_filter, [])
        elif kind == "team":
            source = self.exp_by_team.get(team_id, [])
        else:
            source = self.exp_global
        start_idx = self._after_index(source, None if after_dep is None else (after_dep, after_adv))
        page = source[start_idx:start_idx + limit]
        has_more = start_idx + limit < len(source)
        highest = self.highest_day
        out = []
        for did, aid, pkg, ver, opened, fix_by, _team in page:
            adv = self.adv_by_id.get(aid)
            out.append({
                "deployment_id": did,
                "advisory_id": aid,
                "package": pkg,
                "version": ver,
                "opened_day": opened,
                "fix_by": fix_by,
                "exploited": adv is not None and adv["exploited_day"] is not None,
                "overdue": highest > fix_by,
            })
        return 200, dumps({"exposures": out, "has_more": has_more})

    def do_summary(self):
        cached = self.summary_cache
        if cached is not None:
            return 200, cached
        with self.summary_lock:
            cached = self.summary_cache
            if cached is not None:
                return 200, cached
            day = self.highest_day
            count = 0
            overdue = 0
            exploited_open = 0
            risk = 0
            dep_info = self.dep_info
            adv_by_id = self.adv_by_id
            for did, dop in self.dep_open.items():
                crit = dep_info[did][0]
                for aid, rec in dop.items():
                    fix_by = rec[4]
                    adv = adv_by_id[aid]
                    sev = adv["severity"]
                    exp = adv["exploited_day"]
                    count += 1
                    late = day > fix_by
                    if late:
                        overdue += 1
                    if exp is not None:
                        exploited_open += 1
                    w = crit * sev
                    if exp is not None and exp <= day:
                        w *= 10
                    if late:
                        w *= 5
                    risk += w
            text = dumps({"day": day, "open_exposures": count, "overdue": overdue,
                          "exploited_open": exploited_open, "risk": risk})
            self.summary_cache = text
            return 200, text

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
            up_rows = [[u["deployment_id"], u["package"], u["version"]] for u in upgrades]
            self.conn.execute("INSERT INTO plans(day, slots, upgrades) VALUES(?, ?, ?)",
                              (day, slots, dumps(up_rows)))
            uidx = [[self.dep_index[u[0]], self.release_index[(u[1], u[2])]] for u in up_rows]
            self.plan_rows.append([day, slots, uidx])
            self.plan_days.add(day)
            return 201, {"plan": {"day": day, "slots": slots, "upgrades": upgrades}}, day

        return self.run_idempotent(caller, path, key, body_canon, day, action)

    def _pkg_plan_info(self, pkg):
        info = self.pkg_plan_cache.get(pkg)
        if info is not None:
            return info
        adv_ids = tuple(self.pkg_advs.get(pkg, ()))
        advs_parsed = [self.adv_by_id[aid]["ranges_parsed"] for aid in adv_ids]
        rels = list(self.release_cache.get(pkg, ()))
        masks = []
        for vt, _vs in rels:
            m = 0
            for i, rp in enumerate(advs_parsed):
                if inside_parsed(vt, rp):
                    m |= 1 << i
            masks.append(m)
        ver_index = {}
        for i, (_vt, vs) in enumerate(rels):
            ver_index[vs] = i
        info = {"adv_ids": adv_ids, "rels": rels, "masks": masks,
                "ver_index": ver_index, "options": {}}
        self.pkg_plan_cache[pkg] = info
        return info

    @staticmethod
    def _pair_options(info, running):
        cached = info["options"].get(running)
        if cached is not None:
            return cached
        idx = info["ver_index"].get(running)
        if idx is None:
            info["options"][running] = []
            return []
        rels = info["rels"]
        masks = info["masks"]
        run_mask = masks[idx]
        opts = {}
        for j in range(idx + 1, len(rels)):
            vt, vs = rels[j]
            cmask = masks[j]
            closed = run_mask & ~cmask
            if not closed:
                continue
            new_mask = cmask & ~run_mask
            k = (closed, new_mask)
            prev = opts.get(k)
            if prev is None or vt > prev[0]:
                opts[k] = (vt, vs)
        result = []
        for (closed, new_mask), (vt, vs) in opts.items():
            closed_idx = []
            m = closed
            while m:
                low = m & -m
                closed_idx.append(low.bit_length() - 1)
                m ^= low
            new_idx = []
            m = new_mask
            while m:
                low = m & -m
                new_idx.append(low.bit_length() - 1)
                m ^= low
            result.append((vt, vs, tuple(closed_idx), tuple(new_idx)))
        info["options"][running] = result
        return result

    def compute_plan(self, day, slots):
        if slots <= 0 or not self.dep_open:
            return []
        bit = 1 << (day % 7)
        horizon = 90
        adv_by_id = self.adv_by_id
        dep_info = self.dep_info
        dep_pkgs = self.dep_pkgs
        dep_pairs = self.dep_pairs
        plan_info_cache = self.pkg_plan_cache
        new_factor_cache = {}

        def new_factors(pkg):
            got = new_factor_cache.get(pkg)
            if got is not None:
                return got
            arr = []
            for aid in self.pkg_advs.get(pkg, ()):
                adv = adv_by_id[aid]
                sev = adv["severity"]
                exp = adv["exploited_day"]
                base_new = sev * (10 if exp is not None and exp <= day else 1)
                new_days = fix_by_days(sev) + 1
                new_overdue = max(0, horizon - min(horizon, new_days))
                arr.append(base_new * (horizon + 4 * new_overdue))
            new_factor_cache[pkg] = arr
            return arr

        pair_candidates = []
        for did, info in dep_info.items():
            if not (info[1] & bit):
                continue
            pmap = dep_pairs.get(did)
            if not pmap:
                continue
            crit = info[0]
            dpkgs = dep_pkgs.get(did, {})
            for pkg, amap in pmap.items():
                running = dpkgs.get(pkg)
                if running is None or not amap:
                    continue
                pinfo = plan_info_cache.get(pkg)
                if pinfo is None:
                    pinfo = self._pkg_plan_info(pkg)
                options = self._pair_options(pinfo, running)
                if not options:
                    continue
                adv_ids = pinfo["adv_ids"]
                n_adv = len(adv_ids)
                open_urgency = [0] * n_adv
                open_weight = [0] * n_adv
                for aid, fix_by in amap.items():
                    adv = adv_by_id[aid]
                    idx = adv["idx"]
                    sev = adv["severity"]
                    exp = adv["exploited_day"]
                    base = crit * sev * (10 if exp is not None and exp <= day else 1)
                    w = base * (5 if day > fix_by else 1)
                    days_until_over = fix_by - day + 1
                    if days_until_over < 0:
                        days_until_over = 0
                    if days_until_over > horizon:
                        days_until_over = horizon
                    overdue_days = horizon - days_until_over
                    open_urgency[idx] = base * (horizon + 4 * overdue_days)
                    open_weight[idx] = w
                nf = new_factors(pkg)
                best_score = None
                best = None
                for vt, vs, closed_idx, new_idx in options:
                    closed_urgency = 0
                    closed_weight = 0
                    max_weight = 0
                    min_advisory = None
                    for idx in closed_idx:
                        closed_urgency += open_urgency[idx]
                        w = open_weight[idx]
                        closed_weight += w
                        if w > max_weight:
                            max_weight = w
                        aid = adv_ids[idx]
                        if min_advisory is None or aid < min_advisory:
                            min_advisory = aid
                    closed_count = len(closed_idx)
                    if closed_count == 0:
                        continue
                    new_cost = 0
                    for idx in new_idx:
                        new_cost += nf[idx]
                    new_cost *= crit
                    net = closed_urgency - new_cost
                    score = (net, closed_weight, closed_count, vt)
                    if best_score is None or score > best_score:
                        best_score = score
                        best = (did, pkg, vs, net, max_weight, min_advisory or "")
                if best is not None:
                    pair_candidates.append(best)
        if not pair_candidates:
            return []
        pair_candidates.sort(key=lambda c: (-c[3], -c[4], c[0], c[1], c[5]))
        chosen = pair_candidates[:slots]
        chosen.sort(key=lambda c: (-c[4], c[0], c[1], c[5]))
        return [{"deployment_id": c[0], "package": c[1], "version": c[2]} for c in chosen]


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
                self.send_header("Content-Type", "application/json")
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
