"""โหลดโมดูล, ชั้น RPC และเว็บเซิร์ฟเวอร์"""
import base64
import importlib.util
import hashlib
import json
import mimetypes
import re
import secrets
import sqlite3
import sys
import threading
import time
import traceback
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

from .mail import deliver
from .orm import AccessError, Env, Many2one, Model, Registry, UserError, connect

ROOT = Path(__file__).resolve().parent.parent
SESSION_DAYS = 7


def load_modules(folder=ROOT / "addons"):
    """อ่านทุกไฟล์ใน addons/ แล้วเรียงตาม depends"""
    mods = {}
    for p in sorted(Path(folder).glob("*.py")):
        name = "addons." + p.stem
        spec = importlib.util.spec_from_file_location(name, p)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        mods[p.stem] = mod
    done, order = set(), []

    def visit(n, trail=()):
        if n in done:
            return
        if n in trail or n not in mods:
            raise RuntimeError(f"depends ผิด: {' > '.join([*trail, n])}")
        for d in mods[n].MANIFEST.get("depends", []):
            visit(d, (*trail, n))
        done.add(n)
        order.append(mods[n])

    for n in mods:
        visit(n)
    return order


class App:
    READ = {"search_read", "read_group", "name_search", "form_read", "default_get", "onchange", "messages", "files"}

    def __init__(self, db_path, demo=True):
        self.lock = threading.RLock()
        self.failures, self.hits, self.ran, self.retry = {}, {}, set(), {}
        self.reg = Registry()
        mods = load_modules()
        for m in mods:
            self.reg.add_module(m)
        self.reg.setup()
        self.conn = connect(str(db_path))
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.reg.migrate(self.conn)
                self.conn.execute("CREATE TABLE IF NOT EXISTS http_session (token TEXT PRIMARY KEY, uid INTEGER, expires REAL)")
                self.conn.execute("CREATE TABLE IF NOT EXISTS module_data (module TEXT, kind TEXT, PRIMARY KEY(module, kind))")
                env = Env(self.reg, self.conn, None, True)
                # ข้อมูลตัวอย่างใส่เฉพาะตอนสร้างฐานข้อมูลครั้งแรก ไม่ปนกับข้อมูลจริงภายหลัง
                demo = demo and not env.sql("SELECT 1 FROM module_data LIMIT 1")
                for kind in ("data", "demo") if demo else ("data",):
                    for m in mods:
                        key = (m.__name__, kind)
                        fn = getattr(m, "load_" + kind, None)
                        if fn and not env.sql("SELECT 1 FROM module_data WHERE module=? AND kind=?", key):
                            fn(env)
                            self.conn.execute("INSERT INTO module_data VALUES (?,?)", key)
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    # ------------------------------------------------ transaction
    def run(self, uid, fn):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                res = fn(Env(self.reg, self.conn, uid))
                self.conn.execute("COMMIT")
                return res
            except sqlite3.IntegrityError as e:
                self.conn.execute("ROLLBACK")
                if "UNIQUE" in str(e):
                    t, col = str(e).split(": ")[-1].split(".")
                    m = next((c for c in self.reg.models.values() if c._table == t), None)
                    raise UserError(f"“{m._fields[col].string if m else col}” ซ้ำกับรายการที่มีอยู่")
                raise UserError("ทำไม่ได้ เพราะมีข้อมูลอื่นอ้างถึงรายการนี้อยู่ หรืออ้างถึงรายการที่ไม่มี")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

    # ------------------------------------------------ auth
    @staticmethod
    def _hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def login(self, login, password):
        login = str(login or "").strip().lower()
        n, until = self.failures.get(login, (0, 0))
        if until > time.time():
            raise UserError("ลองผิดหลายครั้งเกินไป กรุณารอสักครู่")

        def go(env):
            u = env.sudo()["res.users"].search([("login", "=", login)], limit=1)
            if not (u and u.check_password(str(password or ""))):
                return None
            tok = secrets.token_urlsafe(32)
            env.sql("DELETE FROM http_session WHERE expires<?", (time.time(),))
            env.sql("INSERT INTO http_session VALUES (?,?,?)",
                    (self._hash(tok), u.id, time.time() + SESSION_DAYS * 86400))
            return tok
        tok = self.run(None, go)
        if not tok:
            if len(self.failures) > 1000:       # ทิ้งเฉพาะชื่อที่ไม่ได้ถูกล็อกอยู่
                self.failures = {k: v for k, v in self.failures.items() if v[1] > time.time()}
            n += 1
            self.failures[login] = (n, time.time() + 30 if n >= 5 else 0)
            raise UserError("ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")
        self.failures.pop(login, None)
        return tok

    def logout(self, tok):
        self.run(None, lambda e: e.sql("DELETE FROM http_session WHERE token=?", (self._hash(tok),)))

    def uid_for(self, tok):
        if not tok:
            return None

        def go(env):
            r = env.sql("SELECT uid FROM http_session WHERE token=? AND expires>?", (self._hash(tok), time.time()))
            return r[0][0] if r and env.sudo()["res.users"].browse(r[0][0]).active else None
        return self.run(None, go)

    def throttle(self, who, name, limit=120, window=60):
        """จำกัดจำนวนครั้งต่อนาทีของคำขอที่ไม่ต้องเข้าสู่ระบบ"""
        now = time.time()
        with self.lock:
            if len(self.hits) > 1000:
                self.hits = {k: v for k, v in self.hits.items() if v and v[-1] > now - window}
            recent = [t for t in self.hits.get((who, name), []) if t > now - window]
            if len(recent) >= (10 if name == "order" else limit):
                raise UserError("ส่งคำขอถี่เกินไป กรุณารอสักครู่")
            self.hits[(who, name)] = [*recent, now]

    # ------------------------------------------------ mail
    def send_mail(self):
        """ส่งอีเมลในคิวหนึ่งฉบับ ไม่ถือ lock ระหว่างคุยกับเซิร์ฟเวอร์อีเมล คืน False เมื่อคิวว่าง"""
        job = self.run(None, lambda env: env.sudo()["mail.outbox"]._take())
        if not job:
            return False
        error = deliver(job)
        self.run(None, lambda env: env.sudo()["mail.outbox"].browse(job["id"])._finish(error))
        return True

    def mail_loop(self, stop, every=5):
        """งานเบื้องหลัง: ส่งอีเมลในคิว และงานรายวันของแต่ละโมดูล"""
        while not stop.wait(every):
            try:
                self.daily()
                while self.send_mail():
                    pass
            except Exception:
                traceback.print_exc()

    def daily(self):
        """รันฟังก์ชันใน CRON ของทุกโมดูล บริษัทละครั้งต่อวัน แต่ละงานต้องรันซ้ำได้โดยไม่เกิดข้อมูลซ้ำ"""
        today = Env.today()
        self.ran = {k for k in self.ran if k[0] == today}
        for c in self.run(None, lambda env: env.sudo()["res.company"].search([]).ids):
            for fn in self.reg.cron:
                key = (today, c, fn.__module__, fn.__name__)
                if key in self.ran or time.monotonic() < self.retry.get(key[1:], 0):
                    continue
                try:        # งานหนึ่งพลาดต้องไม่ลากงานอื่น
                    self.run(None, lambda env: fn(Env(self.reg, self.conn, None, True, env.cache, c)))
                    self.ran.add(key)
                except Exception:       # ลองใหม่อีกครั้งใน 10 นาที
                    self.retry[key[1:]] = time.monotonic() + 600
                    traceback.print_exc()

    # ------------------------------------------------ rpc
    def session_info(self, env):
        models = {}
        for name, cls in self.reg.models.items():
            rec = env[name]
            if cls._abstract or not rec._can("r"):
                continue
            models[name] = {
                "description": cls._description, "log": cls._log, "views": cls.views(),
                "fields": {n: f.meta(env) for n, f in cls._fields.items()},
                "can": {m: rec._can(m) for m in "crwd"},
            }
        menus = []
        # โมเดลที่ผู้ดูแลเปิดให้เพิ่มจากสิทธิ์ตั้งต้น
        extra = set(env.acl["custom"]) | {n for (g, n), m in env.acl["override"].items()
                                          if "r" in m and g not in self.reg.models[n]._access and env.has_group(g)}
        for app in self.reg.menus:
            if any(env.has_group(g) for g in app["groups"]) or any(i.get("model") in extra for i in app["items"]):
                items = [i for i in app["items"] if (i["page"] and any(env.has_group(g) for g in app["groups"])
                                                     if i.get("page") else i["model"] in models)]
                items = [i for i in items if not i.get("groups") or any(env.has_group(g) for g in i["groups"])]
                if items:
                    menus.append({**app, "items": items})
        menus.sort(key=lambda a: a.get("sequence", 50))
        c = env.company
        return {"user": {"id": env.uid, "name": env.user.name, "admin": env.user.grp_admin}, "models": models,
                "companies": [[x.id, x.name] for x in env.user.allowed_companies()],
                "menus": menus, "company": {k: v for k, v in c.read()[0].items()}, "today": env.today(),
                "modules": self.reg.modules}

    def _clean(self, rec, vals, creating):
        """ค่าจากหน้าเว็บ: ห้ามฟิลด์ที่ระบบเป็นเจ้าของ และตรวจซ้ำในบรรทัดรายการ"""
        if not isinstance(vals, dict):
            raise UserError("รูปแบบข้อมูลไม่ถูกต้อง")
        links = {}
        for k, v in vals.items():
            f = rec._fields.get(k)
            if f is None:
                raise UserError(f"ไม่พบฟิลด์ {k}")
            if f.readonly or (f.create_only and not creating):
                raise UserError(f"แก้ไข “{f.string}” โดยตรงไม่ได้")
            if f.type == "many2one" and v and "company_id" in self.reg.models[f.comodel]._fields:
                target = rec.env.sudo()[f.comodel].browse(f.to_db(rec.env, v)).exists()
                if target and target.company_id != rec.env.company:
                    raise UserError(f"“{f.string}” เป็นของบริษัทอื่น")
            if f.type in ("many2one", "many2many"):
                links[k] = v
            if f.type == "one2many":
                co = rec.env[f.comodel]
                for c in v or []:
                    if not (isinstance(c, list) and len(c) >= 2 and c[0] in (0, 1, 2)):
                        raise UserError("รูปแบบรายการย่อยไม่ถูกต้อง")
                    if c[0]:
                        child = co.sudo().browse(int(c[1])).exists()
                        why = child and child._locked()
                        if why:
                            raise UserError(why)
                        if c[0] == 1 and child:
                            self._check_fixed(child, c[2])
                    if c[0] in (0, 1):
                        self._clean(co.browse(c[1] if c[0] else ()), c[2], c[0] == 0)
        self._check_refs(rec, links)

    @staticmethod
    def _check_refs(rec, vals):
        """ห้ามอ้างถึงข้อมูลที่ผู้ใช้มองไม่เห็น ยกเว้นค่าเดิมในเอกสารและค่าตั้งต้นที่ระบบให้"""
        for k, v in vals.items():
            f = rec._fields.get(k)
            if f is None or f.type not in ("many2one", "many2many") or not v:
                continue
            ids = [Many2one.to_db(f, rec.env, x) for x in (v if f.type == "many2many" else [v])]
            target = rec.env.sudo()[f.comodel].browse([i for i in ids if i]).exists()
            hidden = set(target.ids) - set(rec.env[f.comodel].browse(target.ids)._visible().ids)
            if hidden and len(rec.ids) == 1 and rec.sudo().exists():
                hidden -= set(getattr(rec.sudo(), k).ids)
            if hidden and f.default is not None:
                d = f.default(rec.env.sudo()) if callable(f.default) else f.default
                hidden -= {d.id if isinstance(d, Model) else d}
            if hidden:
                raise AccessError(f"คุณไม่มีสิทธิ์ใช้ข้อมูลที่เลือกใน “{f.string}”")

    @staticmethod
    def _check_fixed(rec, vals):
        fixed = rec._readonly_fields() & set(vals)
        if fixed:
            raise UserError("แก้ที่นี่ไม่ได้: " + ", ".join(rec._fields[n].string for n in sorted(fixed)))

    def _check_lock(self, rec):
        for r in rec:
            doc = getattr(r, r._parent) if r._parent else r
            why = r._locked() or (doc and doc.sudo()._locked())
            if why:
                raise UserError(why)

    def call(self, uid, model, method, args):
        return self.run(uid, lambda env: self._call(env, model, method, dict(args or {})))

    def _call(self, env, model, method, a):
        rec = env[model]
        ids = a.pop("ids", None) or []
        if not all(type(i) is int and 0 < i < 2 ** 63 for i in ids):
            raise UserError("รหัสรายการไม่ถูกต้อง")
        if rec._abstract and method in self.READ | {"save", "unlink", "copy", "comment", "attach", "detach"}:
            raise UserError("เรียกใช้ไม่ได้")
        recs = rec.browse(ids)

        if method == "search_read":
            dom = a.get("domain") or []
            found = rec.search(dom, a.get("order"), min(max(int(a.get("limit") or 80), 1), 10000), a.get("offset") or 0)
            return {"records": found.read(a.get("fields") or ["id"]), "total": rec.search_count(dom)}
        if method == "read_group":
            return rec.read_group(a.get("domain") or [], a["groupby"], a.get("sums") or [])
        if method == "name_search":
            return rec.name_search(a.get("term"), a.get("domain"), min(max(int(a.get("limit") or 8), 1), 100))
        if method == "form_read":
            return recs.form_read()
        if method == "default_get":
            rec.check_access("c")
            given = a.get("defaults") or {}
            self._check_refs(rec, given)
            vals = rec.default_get(given)
            vals.update(rec.sudo()._onchange(vals, None) or {})
            return self._labels(rec, vals)
        if method == "onchange":
            rec.check_access("r")
            self._check_refs(rec, a["vals"])
            return self._labels(rec, rec.sudo()._onchange(a["vals"], a["field"]) or {})
        if method == "save":
            vals = a["vals"]
            self._clean(recs, vals, not recs)
            if recs:
                recs.ensure_one().check_access("w")
                self._check_lock(recs)
                self._check_fixed(recs, vals)
                recs.write(vals)
            else:
                recs = rec.create(vals)
            recs.check_access("r")
            if recs._parent:
                self._check_lock(recs)
                getattr(recs, recs._parent).sudo()._child_changed()
            return recs.id
        if method == "unlink":
            recs.check_access("d")
            self._check_lock(recs)
            parents = [p for p in (getattr(r, r._parent) for r in recs) if p] if rec._parent else []
            recs.unlink()
            for p in parents:
                p.sudo()._child_changed()
            return True
        if method == "copy":
            if rec._parent:
                raise UserError("ทำสำเนาบรรทัดรายการโดยตรงไม่ได้")
            recs.check_access("r")
            return recs.copy().id
        if method in ("messages", "comment"):
            recs.ensure_one().check_access("r")
            recs._row()
            if method == "comment":
                body = str(a.get("body") or "").strip()
                if not body:
                    raise UserError("กรุณาพิมพ์ข้อความ")
                recs.message_post(body[:5000])
            return env.sudo()["mail.message"].search(
                [("model", "=", model), ("res_id", "=", recs.id)], limit=100).read()

        if method in ("files", "attach", "detach"):
            recs.ensure_one().check_access("r" if method == "files" else "w")
            recs._row()
            if method == "detach" or (method == "attach" and not recs._attach_locked):
                self._check_lock(recs)
            box = env.sudo()["ir.attachment"]
            if method == "attach":
                box.add(recs, a.get("name"), a.get("data"))
            if method == "detach":
                box.browse(int(a["file"])).remove(recs)
            return box.of(recs)

        fn = getattr(type(rec), method, None) if not method.startswith("_") else None
        mode = next((vars(k)[method]._rpc_access for k in type(rec).__mro__
                     if method in vars(k) and hasattr(vars(k)[method], "_rpc_access")), None)
        if fn is None or mode is None:
            raise UserError(f"ไม่มีคำสั่ง {method}")
        if not ids and method.startswith(("action_", "view_")):      # คำสั่งของเอกสารต้องระบุเอกสาร
            raise UserError("กรุณาเลือกรายการ")
        recs.check_access(mode)
        return getattr(recs.sudo(), method)(**a)

    def download(self, uid, i):
        def go(env):
            f = env.sudo()["ir.attachment"].browse(i)
            f._owner()
            return f.name, base64.b64decode(f._row()["data"])
        return self.run(uid, go)

    @staticmethod
    def _labels(rec, vals):
        out = {}
        for k, v in vals.items():
            f = rec._fields.get(k)
            if f is not None and f.type == "many2one" and v:
                i = v[0] if isinstance(v, (list, tuple)) else v
                v = [i, rec.env.sudo()[f.comodel].browse(i).display_name]
            out[k] = v
        return out


# ---------------------------------------------------------------- http
def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "JustCRM"
        sys_version = ""

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8", headers=()):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:")
            self.send_header("Cache-Control", "no-store")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self):
            # กัน DNS rebinding: รับเฉพาะชื่อเครื่องตัวเอง
            host = re.sub(r":\d+$", "", self.headers.get("Host", ""))
            return host in self.server.allowed_hosts

        def _token(self):
            c = SimpleCookie(self.headers.get("Cookie", ""))
            return c["erp_session"].value if "erp_session" in c else None

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "host not allowed"})
            path = urlsplit(self.path).path
            if path.startswith("/file/"):
                return self._file(path[6:])
            root = (ROOT / "static").resolve()
            f = (root / {"/": "index.html", "/shop": "shop.html"}.get(path, path.lstrip("/"))).resolve()
            if not f.is_relative_to(root) or not f.is_file():
                return self._send(404, {"error": "not found"})
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if f.suffix == ".js":
                ctype = "text/javascript"
            self._send(200, f.read_bytes(), ctype + ("; charset=utf-8" if "svg" not in ctype else ""))

        def _file(self, key):
            """ไฟล์แนบ ส่งเป็นไฟล์ดาวน์โหลดเสมอ ไม่ให้เบราว์เซอร์เปิดรันในเว็บนี้"""
            uid = app.uid_for(self._token())
            if uid is None:
                return self._send(401, {"error": "กรุณาเข้าสู่ระบบ"})
            try:
                name, data = app.download(uid, int(key) if re.fullmatch(r"[0-9]{1,15}", key) else 0)
            except UserError as e:
                return self._send(404, {"error": str(e)})
            self._send(200, data, "application/octet-stream", [("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name, safe=""))])

        def _public(self, name, body):
            """หน้าร้านสาธารณะ ไม่ต้องเข้าสู่ระบบ เรียกได้เฉพาะฟังก์ชันที่โมดูลประกาศใน PUBLIC"""
            fn = app.reg.public.get(name)
            if fn is None:
                return self._send(404, {"error": "not found"})
            app.throttle(self.client_address[0], name)
            self._send(200, {"result": app.run(None, lambda env: fn(env.sudo(), body))})

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            if size < 0 or size > (15_000_000 if self.path == "/api/call" else 5_000_000):      # /api/call รับไฟล์แนบด้วย
                self.close_connection = True
                return self._send(413, {"error": "ข้อมูลใหญ่เกินไป"})
            raw = self.rfile.read(size)
            if not self._host_ok() or "application/json" not in self.headers.get("Content-Type", ""):
                return self._send(403, {"error": "คำขอไม่ถูกต้อง"})
            try:
                body = json.loads(raw or b"{}")
                self._route(urlsplit(self.path).path, body)
            except AccessError as e:
                self._send(403, {"error": str(e)})
            except UserError as e:
                self._send(400, {"error": str(e)})
            except (KeyError, TypeError, ValueError, AttributeError, IndexError, ArithmeticError, RecursionError):
                traceback.print_exc()
                self._send(400, {"error": "คำขอไม่ถูกต้อง"})
            except (ConnectionError, BrokenPipeError):
                pass
            except Exception:
                traceback.print_exc()
                self._send(500, {"error": "เกิดข้อผิดพลาดในระบบ ดูรายละเอียดในหน้าต่างเซิร์ฟเวอร์"})

        def _route(self, path, b):
            cookie = "erp_session={}; Path=/; HttpOnly; SameSite=Strict; Max-Age={}"
            if path == "/api/login":
                tok = app.login(b.get("login"), b.get("password"))
                return self._send(200, {"result": True},
                                  headers=[("Set-Cookie", cookie.format(tok, SESSION_DAYS * 86400))])
            if path.startswith("/shop/api/"):
                return self._public(path[len("/shop/api/"):], b)
            tok = self._token()
            uid = app.uid_for(tok)
            if uid is None:
                return self._send(401, {"error": "กรุณาเข้าสู่ระบบ"})
            if path == "/api/logout":
                app.logout(tok)
                return self._send(200, {"result": True}, headers=[("Set-Cookie", cookie.format("", 0))])
            if path == "/api/session":
                return self._send(200, {"result": app.run(uid, app.session_info)})
            if path == "/api/call":
                return self._send(200, {"result": app.call(uid, b["model"], b["method"], b.get("args"))})
            self._send(404, {"error": "not found"})

    return Handler


def serve(app, host="127.0.0.1", port=8069, extra_hosts=()):
    srv = ThreadingHTTPServer((host, port), make_handler(app))
    srv.daemon_threads = True
    srv.allowed_hosts = {"localhost", "127.0.0.1", *extra_hosts}
    return srv
