"""ORM ขนาดเล็กที่ใช้แนวคิดเดียวกับ Odoo: ประกาศโมเดลเป็นคลาส แล้วได้ตาราง, API และหน้าจอ

- recordset + env, one2many commands, domain, record rule, สิทธิ์ตามกลุ่ม
- computed field แบบ stored คำนวณใหม่อัตโนมัติจาก `depends` (รวม path เช่น line_ids.price_subtotal)
- `_inherit` ให้โมดูลหนึ่งต่อเติมโมเดลของอีกโมดูลได้โดยไม่แก้ไฟล์เดิม
"""
import datetime
import math
import sqlite3
from decimal import Decimal, ROUND_HALF_UP


class UserError(Exception):
    """ข้อผิดพลาดที่แสดงให้ผู้ใช้เห็นได้"""


class AccessError(UserError):
    pass


def money(x):
    return float(Decimal(str(x or 0)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def action(fn=None, access="w"):
    """ทำให้เมธอดเรียกจากหน้าเว็บได้ โดยตรวจสิทธิ์ `access` ก่อน"""
    def wrap(f):
        f._rpc_access = access
        return f
    return wrap(fn) if fn else wrap


# ---------------------------------------------------------------- fields
class Field:
    type, sql, empty = "char", "TEXT", None

    def __init__(self, string="", required=False, readonly=False, default=None, compute=None,
                 depends=(), track=False, unique=False, copy=True, create_only=False, help=""):
        self.string, self.required, self.default = string, required, default
        self.compute, self.depends = compute, tuple(depends)
        self.readonly = readonly or compute is not None
        self.store = compute is None or bool(depends)
        self.track, self.unique, self.copy = track, unique, copy and compute is None
        self.create_only, self.help = create_only, help
        self.secret = False

    def __set_name__(self, owner, name):
        self.name = name
        self.string = self.string or name

    def __get__(self, rec, owner=None):
        if rec is None:
            return self
        if not rec.ids:
            return self.to_py(rec, None)
        rec.ensure_one()
        if not self.store:
            return self.to_py(rec, self.compute(rec.sudo()))
        return self.to_py(rec, rec._row()[self.name])

    def __set__(self, rec, value):
        rec.write({self.name: value})

    def to_db(self, env, v):
        if v is None or v is False or v == "":
            return None
        if not isinstance(v, (str, int, float)):
            raise UserError(f"ค่าของ “{self.string}” ไม่ถูกต้อง")
        return str(v)

    def to_py(self, rec, v):
        return self.empty if v is None else v

    def meta(self, env):
        return {"type": self.type, "string": self.string, "required": self.required,
                "readonly": self.readonly, "store": self.store, "createOnly": self.create_only,
                "help": self.help}


class Char(Field):
    empty = ""


class Text(Char):
    type = "text"


class Secret(Char):
    """เขียนได้อย่างเดียว ไม่ถูกส่งกลับไปหน้าเว็บ"""
    type = "password"

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.secret = True


class Boolean(Field):
    type, sql, empty = "boolean", "INTEGER", False

    def to_db(self, env, v):
        return 1 if v else 0

    def to_py(self, rec, v):
        return bool(v)


class Integer(Field):
    type, sql, empty = "integer", "INTEGER", 0

    def to_db(self, env, v):
        try:
            v = int(v or 0)
        except (TypeError, ValueError, OverflowError):
            raise UserError(f"“{self.string}” ต้องเป็นจำนวนเต็ม")
        if abs(v) >= 2 ** 63:
            raise UserError(f"“{self.string}” อยู่นอกช่วงที่รองรับ")
        return v


class Float(Field):
    type, sql, empty, digits = "float", "REAL", 0.0, 4

    def to_db(self, env, v):
        try:
            v = float(v or 0)
        except (TypeError, ValueError, OverflowError):
            raise UserError(f"“{self.string}” ต้องเป็นตัวเลข")
        if not math.isfinite(v) or abs(v) > 1e13:
            raise UserError(f"“{self.string}” อยู่นอกช่วงที่รองรับ")
        return money(v) if self.digits == 2 else round(v, self.digits)


class Money(Float):
    type, digits = "money", 2


class Rate(Float):
    digits = 6


class Date(Field):
    type, empty = "date", ""

    def to_db(self, env, v):
        if not v:
            return None
        try:
            return datetime.date.fromisoformat(str(v)[:10]).isoformat()
        except ValueError:
            raise UserError(f"“{self.string}” ไม่ใช่วันที่ที่ถูกต้อง")


class Datetime(Field):
    type, empty = "datetime", ""

    def to_db(self, env, v):
        if not v:
            return None
        try:
            d = datetime.datetime.fromisoformat(str(v))
            if d.tzinfo:        # เก็บเป็นเวลาของเครื่องเสมอ
                d = d.astimezone().replace(tzinfo=None)
            return d.isoformat(sep=" ", timespec="seconds")
        except (ValueError, OverflowError, OSError):
            raise UserError(f"“{self.string}” ไม่ใช่วันเวลาที่ถูกต้อง")


class Selection(Field):
    type, empty = "selection", ""

    def __init__(self, options, string="", **k):
        super().__init__(string, **k)
        self.options = options

    def to_db(self, env, v):
        if not v:
            return None
        if v not in dict(self.options):
            raise UserError(f"ค่า “{v}” ใช้กับ “{self.string}” ไม่ได้")
        return v

    def meta(self, env):
        return {**super().meta(env), "options": self.options}


class Many2one(Field):
    type, sql = "many2one", "INTEGER"

    def __init__(self, comodel, string="", ondelete="restrict", domain=(), **k):
        super().__init__(string, **k)
        self.comodel, self.ondelete, self.domain = comodel, ondelete, list(domain)

    def to_db(self, env, v):
        if isinstance(v, Model):
            v = v.id
        if isinstance(v, (list, tuple)):
            v = v[0] if v else None
        if not v:
            return None
        try:
            v = int(v)
            if not 0 < v < 2 ** 63:
                raise ValueError
            return v
        except (TypeError, ValueError, OverflowError):
            raise UserError(f"ค่าของ “{self.string}” ไม่ถูกต้อง")

    def to_py(self, rec, v):
        if isinstance(v, Model):
            return v
        return rec.env[self.comodel].browse(v)

    def meta(self, env):
        return {**super().meta(env), "comodel": self.comodel, "domain": self.domain}


class One2many(Field):
    type = "one2many"

    def __init__(self, comodel, inverse, string="", **k):
        super().__init__(string, **k)
        self.comodel, self.inverse, self.store = comodel, inverse, False

    def __get__(self, rec, owner=None):
        if rec is None:
            return self
        co = rec.env[self.comodel]
        if not rec.ids:
            return co
        q = ",".join("?" * len(rec.ids))
        rows = rec.env.sql(f'SELECT id FROM "{co._table}" WHERE "{self.inverse}" IN ({q}) '
                           f"ORDER BY {co._order_sql(co._order)}", rec.ids)
        return co.browse([r[0] for r in rows])

    def meta(self, env):
        return {**super().meta(env), "comodel": self.comodel, "inverse": self.inverse}


class Many2many(Field):
    """เก็บในตารางเชื่อม เขียนค่าด้วยรายการ id ทั้งชุด (แทนที่ของเดิม)"""
    type = "many2many"

    def __init__(self, comodel, string="", domain_by=None, **k):
        super().__init__(string, **k)
        # domain_by=(ฟิลด์ของ comodel, ฟิลด์ในแถวเดียวกัน) กรองตัวเลือกตามค่าที่กรอกอยู่
        self.comodel, self.store, self.domain_by = comodel, False, domain_by

    def rel(self, model):
        return f"rel_{model._table}_{self.name}"

    def __get__(self, rec, owner=None):
        if rec is None:
            return self
        co = rec.env[self.comodel]
        if not rec.ids:
            return co
        q = ",".join("?" * len(rec.ids))
        rows = rec.env.sql(f'SELECT id FROM "{co._table}" WHERE id IN (SELECT dst FROM "{self.rel(rec)}" WHERE src IN ({q})) '
                           f"ORDER BY {co._order_sql(co._order)}", rec.ids)
        return co.browse([r[0] for r in rows])

    def save(self, rec, value):
        try:
            ids = {int(v[0] if isinstance(v, (list, tuple)) else v) for v in value or []}
            if any(not 0 < i < 2 ** 63 for i in ids):
                raise ValueError
        except (TypeError, ValueError, IndexError, OverflowError):
            raise UserError(f"ค่าของ “{self.string}” ไม่ถูกต้อง")
        rec.env.sql(f'DELETE FROM "{self.rel(rec)}" WHERE src=?', [rec.id])
        for i in sorted(ids):
            rec.env.sql(f'INSERT INTO "{self.rel(rec)}" VALUES (?,?)', [rec.id, i])

    def meta(self, env):
        return {**super().meta(env), "comodel": self.comodel, "domain": [], "domainBy": self.domain_by}


# ---------------------------------------------------------------- env
class Env:
    def __init__(self, registry, conn, uid=None, su=False, cache=None, company_id=None):
        self.registry, self.conn, self.uid, self.su, self.company_id = registry, conn, uid, su, company_id
        self.cache = {} if cache is None else cache

    def __getitem__(self, name):
        cls = self.registry.models.get(name)
        if cls is None:
            raise UserError(f"ไม่พบโมเดล {name}")
        return cls(self, ())

    def sql(self, query, params=()):
        return self.conn.execute(query, tuple(params)).fetchall()

    def sudo(self):
        return self if self.su else Env(self.registry, self.conn, self.uid, True, self.cache, self.company_id)

    def as_user(self):
        """สิทธิ์ของผู้ใช้จริง ใช้ในคำสั่งที่รันแบบ sudo"""
        return Env(self.registry, self.conn, self.uid, False, self.cache, self.company_id)

    @property
    def user(self):
        return self.sudo()["res.users"].browse(self.uid)

    @property
    def company(self):
        """บริษัทที่ผู้ใช้กำลังทำงานอยู่ หรือที่งานอัตโนมัติกำลังทำให้"""
        if self.company_id:
            return self.sudo()["res.company"].browse(self.company_id)
        c = self.user.current_company_id if self.uid else None
        return c or self.sudo()["res.company"].search([], "id", 1)

    @property
    def acl(self):
        """สิทธิ์ที่ผู้ดูแลตั้งจากหน้าจอ: override, custom, rules"""
        key = ("acl", self.uid)
        if key not in self.cache:
            self.cache[key] = self.sudo()["ir.access"]._acl()
        return self.cache[key]

    def has_group(self, group):
        """กลุ่มของผู้ใช้จริง ไม่สนใจ sudo"""
        if self.uid is None:
            return self.su
        u = self.user
        if not u or not u.active:
            return False
        return group == "*" or u.grp_admin or bool(getattr(u, "grp_" + group, False))

    @staticmethod
    def today():
        return datetime.date.today().isoformat()

    @staticmethod
    def now():
        return datetime.datetime.now().isoformat(sep=" ", timespec="seconds")


# ---------------------------------------------------------------- model
OPS = {"=", "!=", "<", ">", "<=", ">=", "in", "not in", "ilike"}


class Model:
    _name = _inherit = None
    _description = ""
    _order = "id desc"
    _rec_name = "name"
    _name_fields = ("name",)
    _attach_locked = True       # แนบไฟล์เพิ่มในเอกสารที่ล็อกแล้วได้ (ลบไม่ได้)
    _abstract = False
    _access = {}            # {'sales': 'crwd', '*': 'r'}
    _parent = None          # ชื่อ many2one ไปยังเอกสารแม่ (สำหรับบรรทัดรายการ)
    _in_base = ()           # ช่องเงินที่เป็นบาทอยู่แล้วในเอกสารหลายสกุลเงิน
    _log = False            # บันทึกประวัติในเอกสาร

    def __init__(self, env, ids=()):
        self.env, self.ids = env, tuple(ids)

    # recordset basics
    def browse(self, ids):
        if ids is None or ids is False:
            ids = ()
        elif isinstance(ids, int):
            ids = (ids,)
        return type(self)(self.env, ids)

    @property
    def id(self):
        return self.ids[0] if self.ids else None

    def __iter__(self):
        return (self.browse(i) for i in self.ids)

    def __len__(self):
        return len(self.ids)

    def __bool__(self):
        return bool(self.ids)

    def __eq__(self, o):
        return isinstance(o, Model) and o._name == self._name and set(o.ids) == set(self.ids)

    def __hash__(self):
        return hash((self._name, self.ids))

    def __add__(self, o):
        return self.browse(list(dict.fromkeys(self.ids + o.ids)))

    def __getitem__(self, i):
        return self.browse(self.ids[i])

    def __repr__(self):
        return f"{self._name}{self.ids}"

    def ensure_one(self):
        if len(self.ids) != 1:
            raise UserError(f"ต้องเลือก {self._description or self._name} หนึ่งรายการ")
        return self

    def sudo(self):
        return type(self)(self.env.sudo(), self.ids)

    def filtered(self, f):
        return self.browse([r.id for r in self if f(r)])

    def exists(self):
        if not self.ids:
            return self
        q = ",".join("?" * len(self.ids))
        found = {r[0] for r in self.env.sql(f'SELECT id FROM "{self._table}" WHERE id IN ({q})', self.ids)}
        return self.browse([i for i in self.ids if i in found])

    def _row(self):
        key = (self._name, self.id)
        row = self.env.cache.get(key)
        if row is None:
            self._load()
            row = self.env.cache.get(key)
            if row is None:
                raise UserError(f"ไม่พบ {self._description or self._name} (อาจถูกลบไปแล้ว)")
        return row

    def _load(self):
        ids = [i for i in self.ids if (self._name, i) not in self.env.cache]
        for n in range(0, len(ids), 500):
            part = ids[n:n + 500]
            cur = self.env.conn.execute(
                f'SELECT * FROM "{self._table}" WHERE id IN ({",".join("?" * len(part))})', part)
            cols = [c[0] for c in cur.description]
            for r in cur.fetchall():
                self.env.cache[(self._name, r[0])] = dict(zip(cols, r))

    def _invalidate(self):
        for i in self.ids:
            self.env.cache.pop((self._name, i), None)

    # access
    def _can(self, mode):
        if self.env.su:
            return True
        if self.env.has_group("admin"):
            return any(mode in modes for modes in self._access.values())
        acl = self.env.acl
        modes = {**self._access, **{g: m for (g, n), m in acl["override"].items() if n == self._name}}
        return mode in acl["custom"].get(self._name, "") or any(mode in m and self.env.has_group(g) for g, m in modes.items())

    def check_access(self, mode):
        if not self._can(mode):
            word = {"r": "ดู", "c": "สร้าง", "w": "แก้ไข", "d": "ลบ"}[mode]
            raise AccessError(f"คุณไม่มีสิทธิ์{word}ข้อมูล “{self._description or self._name}”")
        if self.ids and not self.env.su and self._restrict()[0]:
            if set(self._visible().ids) != set(self.ids):
                raise AccessError("คุณไม่มีสิทธิ์เข้าถึงรายการนี้")

    def _visible(self):
        """เฉพาะแถวที่ผู้ใช้มีสิทธิ์อ่าน คงลำดับเดิม"""
        if self.env.su:
            return self
        if not self.ids or not self._can("r"):
            return self.browse(())
        w, p = self._restrict()
        q = f'SELECT id FROM "{self._table}" WHERE id IN ({",".join("?" * len(self.ids))})' + (f" AND {w}" if w else "")
        ok = {r[0] for r in self.env.sql(q, [*self.ids, *p])}
        return self.browse([i for i in self.ids if i in ok])

    def _restrict(self):
        """กฎเป็น SQL บรรทัดรายการได้กฎของเอกสารแม่ด้วย ประเมินแบบ sudo ไม่ให้ติดสิทธิ์ของโมเดลปลายทาง"""
        out, params = [], []
        rules = self._rules()
        if rules:
            w, params = self.sudo()._where(rules)
            out.append(f"({w})")
        if self._parent:
            co = self.env[self._fields[self._parent].comodel]
            w, p = co._restrict()
            if w:
                col = f'"{self._table}"."{self._parent}"'
                out.append(f'({col} IS NULL OR {col} IN (SELECT id FROM "{co._table}" WHERE {w}))')
                params = params + p
        return " AND ".join(out), params

    def _rule(self):
        """domain ที่จำกัดแถวข้อมูลสำหรับผู้ใช้ปัจจุบัน"""
        return []

    def _rules(self):
        """กฎทั้งหมด: ของโมเดล + บริษัทปัจจุบัน + กฎที่ผู้ดูแลตั้ง"""
        rules = list(self._rule())
        if "company_id" in self._fields:
            rules.append(("company_id", "=", self.env.company.id))
        if not self.env.has_group("admin"):
            rules += self.env.acl["rules"].get(self._name, [])
        return rules

    def _locked(self):
        """ข้อความเหตุผลถ้าเอกสารแก้ไขไม่ได้แล้ว"""
        return None

    def _readonly_fields(self):
        """ฟิลด์ที่ผู้ใช้แก้ไม่ได้เฉพาะรายการนี้"""
        return set()

    def _child_changed(self):
        """เรียกเมื่อบรรทัดรายการถูกแก้โดยตรง ไม่ผ่านเอกสารแม่"""

    def _check(self):
        """ตรวจความถูกต้องหลัง create/write"""

    # domain -> SQL
    def _where(self, domain):
        stack, params = [], []
        items = list(domain or [])
        out = []

        def term(pos):
            if pos >= len(items):
                raise UserError("domain ไม่ถูกต้อง")
            t = items[pos]
            if t in ("&", "|"):
                a, pos = term(pos + 1)
                b, pos = term(pos)
                return f"({a} {'AND' if t == '&' else 'OR'} {b})", pos
            if t == "!":
                a, pos = term(pos + 1)
                return f"(NOT {a})", pos
            sql, p = self._leaf(*t)
            params.extend(p)
            return sql, pos + 1

        pos = 0
        while pos < len(items):
            s, pos = term(pos)
            out.append(s)
        return " AND ".join(out) or "1=1", params

    def _leaf(self, path, op, value):
        if op not in OPS:
            raise UserError(f"ตัวดำเนินการ {op} ใช้ไม่ได้")
        head, _, rest = path.partition(".")
        t = f'"{self._table}"'
        if head == "id":
            col, f = f"{t}.id", None
        else:
            f = self._fields.get(head)
            if f is None or f.secret:
                raise UserError(f"ไม่พบฟิลด์ {path}")
            if f.type in ("one2many", "many2many") or rest or (f.type == "many2one" and op == "ilike"):
                co = self.env[f.comodel]
                co.check_access("r")
                sub, p = co._leaf(rest or (co._rec_name if op == "ilike" else "id"), op, value)
                w, wp = ("", []) if self.env.su else co._restrict()
                if w:
                    sub, p = f"({sub}) AND {w}", p + wp
                if f.type == "many2many":
                    return (f'{t}.id IN (SELECT src FROM "{f.rel(self)}" WHERE dst IN '
                            f'(SELECT id FROM "{co._table}" WHERE {sub}))'), p
                if f.type == "one2many":
                    return f'{t}.id IN (SELECT "{f.inverse}" FROM "{co._table}" WHERE {sub})', p
                return f'{t}."{head}" IN (SELECT id FROM "{co._table}" WHERE {sub})', p
            if not f.store:
                raise UserError(f"ค้นหาด้วย “{f.string}” ไม่ได้")
            col = f'{t}."{head}"'

        def conv(v):
            v = {"@today": self.env.today(), "@year": self.env.today()[:4] + "-01-01", "@uid": self.env.uid}.get(v, v) if isinstance(v, str) else v
            if isinstance(v, Model):
                v = v.id
            if f is not None and f.type == "boolean":
                return 1 if v else 0
            if isinstance(v, (list, dict, tuple)):
                raise UserError("ค่าค้นหาไม่ถูกต้อง")
            return v

        if op in ("in", "not in"):
            vals = [conv(v) for v in value]
            if not vals:
                return ("1=0" if op == "in" else "1=1"), []
            sql = f"{col} {op.upper()} ({','.join('?' * len(vals))})"
            return (f"({col} IS NULL OR {sql})" if op == "not in" else sql), vals
        value = conv(value)
        if op == "ilike":
            s = str(value or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            return f"{col} LIKE ? ESCAPE '\\'", [f"%{s}%"]
        if value is None or (value is False and not (f is not None and f.type == "boolean")):
            return f"{col} IS {'NOT ' if op == '!=' else ''}NULL", []
        if op == "!=":
            return f"({col} IS NULL OR {col} != ?)", [value]
        return f"{col} {op} ?", [value]

    def _order_sql(self, order):
        out = []
        for part in (order or self._order).split(","):
            bits = part.split()
            name, desc = bits[0], len(bits) > 1 and bits[1].lower() == "desc"
            col = f'"{self._table}".id'
            if name != "id":
                f = self._fields.get(name)
                if f is None or not f.store or f.secret:
                    raise UserError(f"เรียงตาม {name} ไม่ได้")
                col = f'"{self._table}"."{name}"'
                if f.type == "many2one":
                    co = self.env.registry.models[f.comodel]
                    key = "sequence" if "sequence" in co._fields else co._rec_name
                    col = f'(SELECT o."{key}" FROM "{co._table}" o WHERE o.id={col})'
            out.append(col + (" DESC" if desc else ""))
        return ", ".join(out)

    def _full_domain(self, domain):
        domain = list(domain or [])
        if "active" in self._fields and not any(isinstance(t, (list, tuple)) and t[0] == "active" for t in domain):
            domain.append(("active", "=", True))
        return domain

    def _query(self, domain):
        self.browse(()).check_access("r")
        w, p = self._where(self._full_domain(domain))
        rw, rp = ("", []) if self.env.su else self._restrict()
        if rw:
            w, p = f"({w}) AND {rw}", p + rp
        return w, p

    def search(self, domain=(), order=None, limit=None, offset=0):
        w, p = self._query(domain)
        q = f'SELECT "{self._table}".id FROM "{self._table}" WHERE {w} ORDER BY {self._order_sql(order)}'
        if limit is not None:
            q += f" LIMIT {int(limit)} OFFSET {int(offset or 0)}"
        return self.browse([r[0] for r in self.env.sql(q, p)])

    def search_count(self, domain=()):
        w, p = self._query(domain)
        return self.env.sql(f'SELECT COUNT(*) FROM "{self._table}" WHERE {w}', p)[0][0]

    def read_group(self, domain, groupby, sums=()):
        name, _, gran = groupby.partition(":")
        f = self._fields.get(name)
        if f is None or not f.store or f.secret:
            raise UserError(f"จัดกลุ่มตาม {groupby} ไม่ได้")
        col = f'"{self._table}"."{name}"'
        expr = f"substr({col},1,7)" if gran == "month" else col
        for s in sums:
            if s not in self._fields or not self._fields[s].store or not isinstance(self._fields[s], (Float, Integer)):
                raise UserError(f"รวมยอด {s} ไม่ได้")
        w, p = self._query(domain)
        # เอกสารหลายสกุลเงินรวมเป็นบาทเสมอ
        rate = f'*"{self._table}".currency_rate' if "currency_rate" in self._fields else ""
        sel = "".join(f', ROUND(COALESCE(SUM("{self._table}"."{s}"{rate if s not in self._in_base else ""}),0),4)' for s in sums)
        rows = self.env.sql(f'SELECT {expr}, COUNT(*){sel} FROM "{self._table}" WHERE {w} GROUP BY 1 ORDER BY 1', p)
        out = []
        for r in rows:
            v = r[0]
            if v is None:
                label, dom = "ไม่ระบุ", [[name, "=", False]]
            elif gran == "month":
                y, m = map(int, v.split("-"))
                end = datetime.date(y + m // 12, m % 12 + 1, 1).isoformat()
                label, dom = v, [[name, ">=", v + "-01"], [name, "<", end]]
            else:
                dom = [[name, "=", v]]
                label = v
                if f.type == "many2one":
                    label = self.env.sudo()[f.comodel].browse(v).display_name
                elif f.type == "selection":
                    label = dict(f.options).get(v, v)
                elif f.type == "boolean":
                    label, dom = ("ใช่" if v else "ไม่ใช่"), [[name, "=", bool(v)]]
            out.append({"value": v, "label": label, "count": r[1], "domain": dom,
                        "sums": {s: r[2 + i] for i, s in enumerate(sums)}})
        if f.type == "many2one" and "sequence" in self.env.registry.models[f.comodel]._fields:
            co = self.env.sudo()[f.comodel]
            out.sort(key=lambda g: (g["value"] is not None, co.browse(g["value"]).sequence if g["value"] else 0))
        return out

    # reading
    @property
    def display_name(self):
        return self._display() if self.ids else ""

    def _display(self):
        return str(getattr(self, self._rec_name) or f"#{self.id}")

    def name_search(self, term="", domain=(), limit=8):
        dom = list(domain or [])
        term = (term or "").strip()
        if term:
            fs = list(self._name_fields)
            dom += ["|"] * (len(fs) - 1) + [(f, "ilike", term) for f in fs]
        return [[r.id, r.display_name] for r in self.search(dom, limit=limit)]

    def read(self, names=None):
        self.check_access("r")
        self._load()
        names = [n for n in (names or self._fields) if n in self._fields and not self._fields[n].secret]
        out = []
        for r in self:
            d = {"id": r.id, "display_name": r.display_name}
            for n in names:
                f = self._fields[n]
                v = getattr(r, n)
                if f.type == "many2one":
                    v = [v.id, v.sudo().display_name] if v else None
                elif f.type == "one2many":
                    v = list(v.ids)
                elif f.type == "many2many":
                    v = [[r.id, r.sudo().display_name] for r in v]
                d[n] = v
            out.append(d)
        return out

    def form_read(self):
        """เอกสารหนึ่งใบ พร้อมบรรทัดรายการแบบเต็ม"""
        self.ensure_one()
        d = self.read()[0]
        for n, f in self._fields.items():
            if f.type == "one2many":
                co = getattr(self, n)
                d[n] = co._visible().read() if co._can("r") else []
        d["_readonly"] = sorted(self._readonly_fields())
        d["_locked"] = self._locked() or (None if self._can("w") else "ดูได้อย่างเดียว")
        return d

    def default_get(self, extra=None):
        vals = {}
        for n, f in self._fields.items():
            if f.default is not None and f.compute is None:
                v = f.default(self.env.sudo()) if callable(f.default) else f.default
                vals[n] = v.id if isinstance(v, Model) else v
        vals.update(extra or {})
        return vals

    # writing
    def _prepare(self, vals):
        cols, o2m = {}, {}
        for k, v in vals.items():
            f = self._fields.get(k)
            if f is None:
                raise UserError(f"ไม่พบฟิลด์ {k} ใน {self._name}")
            if f.type in ("one2many", "many2many"):
                o2m[k] = v or []
            elif f.compute is not None:
                raise UserError(f"“{f.string}” เป็นค่าที่ระบบคำนวณ")
            else:
                cols[k] = f.to_db(self.env, v)
        return cols, o2m

    def _check_required(self, cols):
        missing = [f.string for n, f in self._fields.items()
                   if f.required and n in cols and cols[n] is None]
        if missing:
            raise UserError("กรุณากรอก: " + ", ".join(missing))

    def create(self, vals):
        self.browse(()).check_access("c")
        cols, o2m = self._prepare(self.default_get(vals))
        for n, f in self._fields.items():
            if f.store and f.compute is None:
                cols.setdefault(n, f.to_db(self.env, None))
        self._check_required(cols)
        names = ["create_uid", "create_date", *cols]
        cur = self.env.conn.execute(
            f'INSERT INTO "{self._table}" ({",".join(chr(34) + n + chr(34) for n in names)}) '
            f'VALUES ({",".join("?" * len(names))})', [self.env.uid, self.env.now(), *cols.values()])
        rec = self.browse(cur.lastrowid)
        rec._apply_o2m(o2m)
        todo = {(self._name, n): set(rec.ids) for n, f in self._fields.items() if f.compute and f.store}
        rec._affected(list(cols), todo)
        self.env.registry.recompute(self.env, todo)
        rec._check()
        if self._log:
            rec.message_post(f"สร้าง{self._description}", kind="log")
        return rec

    def write(self, vals):
        if not self.ids:
            return True
        self.check_access("w")
        cols, o2m = self._prepare(vals)
        self._check_required(cols)
        tracked = [n for n in cols if self._fields[n].track] if self._log else []
        before = {r.id: {n: r._label(n) for n in tracked} for r in self} if tracked else {}
        if cols:
            todo = self._affected(list(cols), {})
            q = ",".join("?" * len(self.ids))
            sets = ",".join(f'"{n}"=?' for n in cols)
            self.env.conn.execute(f'UPDATE "{self._table}" SET {sets} WHERE id IN ({q})',
                                  [*cols.values(), *self.ids])
            self._invalidate()
            self._affected(list(cols), todo)
            self.env.registry.recompute(self.env, todo)
        for r in self:
            r._apply_o2m(o2m)
            r._check()
            diffs = [f"{self._fields[n].string}: {before[r.id][n] or '—'} → {r._label(n) or '—'}"
                     for n in tracked if before[r.id][n] != r._label(n)]
            if diffs:
                r.message_post("\n".join(diffs), kind="log")
        return True

    def _label(self, n):
        f, v = self._fields[n], getattr(self, n)
        if f.type == "many2one":
            return v.sudo().display_name
        if f.type == "selection":
            return dict(f.options).get(v, "")
        if f.type == "money":
            return f"{v:,.2f}"
        return str(v)

    def _apply_o2m(self, o2m):
        for n, cmds in o2m.items():
            f = self._fields[n]
            if f.type == "many2many":
                f.save(self, cmds)
                continue
            co = self.env[f.comodel]
            for c in cmds:
                if isinstance(c, dict):
                    c = [0, 0, c]
                if c[0] == 0:
                    co.create({**c[2], f.inverse: self.id})
                    continue
                child = co.browse(int(c[1]))
                if getattr(child, f.inverse).id != self.id:
                    raise UserError("รายการย่อยไม่ได้อยู่ในเอกสารนี้")
                if c[0] == 1:
                    child.write({k: v for k, v in c[2].items() if k != f.inverse})
                elif c[0] == 2:
                    child.unlink()

    def unlink(self):
        if not self.ids:
            return True
        self.check_access("d")
        for f in self._fields.values():
            if f.type == "one2many":
                inv = self.env.registry.models[f.comodel]._fields[f.inverse]
                if inv.ondelete == "cascade":
                    getattr(self, f.name).sudo().unlink()
        todo = self._affected([n for n, f in self._fields.items() if f.store], {})
        todo = {k: ids - set(self.ids) if k[0] == self._name else ids for k, ids in todo.items()}
        q = ",".join("?" * len(self.ids))
        self.env.conn.execute(f'DELETE FROM "{self._table}" WHERE id IN ({q})', self.ids)
        for t in ("mail_message", "ir_attachment"):
            self.env.conn.execute(f"DELETE FROM {t} WHERE model=? AND res_id IN ({q})", [self._name, *self.ids])
        # ON DELETE SET NULL เปลี่ยนแถวอื่นได้ จึงล้าง cache ทั้งหมด
        self.env.cache.clear()
        self.env.registry.recompute(self.env, todo)
        return True

    def copy(self, extra=None):
        self.ensure_one()
        vals = {}
        for n, f in self._fields.items():
            if not f.copy:
                continue
            if f.type == "one2many":
                inv = self.env.registry.models[f.comodel]._fields[f.inverse]
                if inv.ondelete == "cascade":
                    vals[n] = [r._copy_vals(f.inverse) for r in getattr(self, n)]
            elif f.type == "many2many":
                vals[n] = list(getattr(self, n).ids)
            else:
                vals[n] = self._row()[n]
        return self.create({**vals, **(extra or {})})

    def _copy_vals(self, skip):
        vals = {n: self._row()[n] for n, f in self._fields.items() if f.copy and f.store and n != skip}
        vals.update({n: list(getattr(self, n).ids) for n, f in self._fields.items() if f.copy and f.type == "many2many"})
        return vals

    def _affected(self, names, todo):
        """stored compute ที่ต้องคำนวณใหม่เมื่อฟิลด์ `names` ของ record เหล่านี้เปลี่ยน"""
        reg = self.env.registry
        for n in names:
            for tmodel, tfield, path in reg.triggers.get((self._name, n), ()):
                ids = set(self.ids)
                for hop_model, hop in reversed(path):
                    if not ids:
                        break
                    f = reg.models[hop_model]._fields[hop]
                    q = ",".join("?" * len(ids))
                    if f.type == "one2many":
                        t = reg.models[f.comodel]._table
                        rows = self.env.sql(f'SELECT "{f.inverse}" FROM "{t}" WHERE id IN ({q})', ids)
                    else:
                        t = reg.models[hop_model]._table
                        rows = self.env.sql(f'SELECT id FROM "{t}" WHERE "{hop}" IN ({q})', ids)
                    ids = {r[0] for r in rows if r[0]}
                if ids:
                    todo.setdefault((tmodel, tfield), set()).update(ids)
        return todo

    def message_post(self, body, kind="comment"):
        for r in self:
            self.env.sudo()["mail.message"].create(
                {"model": self._name, "res_id": r.id, "body": body, "kind": kind,
                 "author_id": self.env.uid, "date": self.env.now()})

    def _onchange(self, vals, field):
        """รับค่าบนฟอร์มที่ยังไม่บันทึก คืนค่าที่ควรเปลี่ยนตาม"""
        return {}

    @classmethod
    def views(cls):
        return {}


# ---------------------------------------------------------------- registry
class Registry:
    def __init__(self):
        self.models, self.triggers, self.menus, self.modules, self.public, self.cron = {}, {}, [], [], {}, []

    def add_module(self, mod):
        self.modules.append(mod.MANIFEST)
        for cls in list(vars(mod).values()):
            if not (isinstance(cls, type) and issubclass(cls, Model) and cls.__module__ == mod.__name__):
                continue
            if cls._name is None and cls._inherit:
                base = self.models[cls._inherit]
                new = type(cls.__name__, (cls, base), {"_name": cls._inherit})
                new._access = {**base._access, **cls.__dict__.get("_access", {})}
                self.models[cls._inherit] = new
            elif cls._name:
                self.models[cls._name] = cls
        self.public.update(getattr(mod, "PUBLIC", {}))
        self.cron += getattr(mod, "CRON", [])
        for m in getattr(mod, "MENUS", []):
            if "extend" in m:       # เพิ่มเมนูย่อยในแอปของโมดูลอื่น
                app = next(a for a in self.menus if a["id"] == m["extend"])
                app["items"] = app["items"] + m["items"]
            else:
                self.menus.append(m)

    def setup(self):
        for name, cls in self.models.items():
            cls._table = name.replace(".", "_")
            cls._fields = {}
            for k in reversed(cls.__mro__):
                for n, f in vars(k).items():
                    if isinstance(f, Field):
                        cls._fields[n] = f
        for name, cls in self.models.items():
            for f in cls._fields.values():
                if f.compute and f.store:
                    for dep in f.depends:
                        self._add_trigger(name, f.name, dep)

    def _add_trigger(self, target, tfield, dep):
        model, path = target, []
        for part in dep.split("."):
            f = self.models[model]._fields[part]
            self.triggers.setdefault((model, part), []).append((target, tfield, tuple(path)))
            if f.type in ("many2one", "one2many"):
                path.append((model, part))
                model = f.comodel
                if f.type == "one2many":
                    self.triggers.setdefault((model, f.inverse), []).append((target, tfield, tuple(path)))

    def recompute(self, env, todo):
        env = env.sudo()
        steps = 0
        while todo:
            steps += 1
            if steps > 10000:
                raise RuntimeError("computed field อ้างกันเป็นวง")
            (model, fname) = next(iter(todo))
            ids = todo.pop((model, fname))
            changed = []
            f = self.models[model]._fields[fname]
            for rec in env[model].browse(sorted(ids)).exists():
                new = f.to_db(env, f.compute(rec))
                if new != rec._row()[fname]:
                    env.conn.execute(f'UPDATE "{rec._table}" SET "{fname}"=? WHERE id=?', (new, rec.id))
                    rec._invalidate()
                    changed.append(rec.id)
            if changed:
                env[model].browse(changed)._affected([fname], todo)

    def migrate(self, conn):
        """สร้างตาราง/คอลัมน์ที่ยังไม่มี (ไม่ลบของเดิม)"""
        added = []
        for cls in self.models.values():
            if cls._abstract:
                continue
            conn.execute(f'CREATE TABLE IF NOT EXISTS "{cls._table}" '
                         "(id INTEGER PRIMARY KEY AUTOINCREMENT, create_uid INTEGER, create_date TEXT)")
            have = {r[1] for r in conn.execute(f'PRAGMA table_info("{cls._table}")')}
            fresh = have == {"id", "create_uid", "create_date"}
            for n, f in cls._fields.items():
                if f.type == "many2many":
                    conn.execute(f'CREATE TABLE IF NOT EXISTS "{f.rel(cls)}" ('
                                 f'src INTEGER NOT NULL REFERENCES "{cls._table}"(id) ON DELETE CASCADE, '
                                 f'dst INTEGER NOT NULL REFERENCES "{self.models[f.comodel]._table}"(id) ON DELETE CASCADE, '
                                 "PRIMARY KEY (src, dst))")
                if not f.store:
                    continue
                if n not in have:
                    ref = ""
                    if f.type == "many2one":
                        od = {"restrict": "RESTRICT", "cascade": "CASCADE", "set null": "SET NULL"}[f.ondelete]
                        ref = f' REFERENCES "{self.models[f.comodel]._table}"(id) ON DELETE {od}'
                    conn.execute(f'ALTER TABLE "{cls._table}" ADD COLUMN "{n}" {f.sql}{ref}')
                    if not fresh:
                        added.append((cls._name, n))
                if f.type == "many2one":
                    conn.execute(f'CREATE INDEX IF NOT EXISTS "ix_{cls._table}_{n}" ON "{cls._table}"("{n}")')
                if f.unique:
                    conn.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS "ux_{cls._table}_{n}" ON "{cls._table}"("{n}")')
        env = Env(self, conn, None, True)
        for model, n in added:
            f = self.models[model]._fields[n]
            ids = [r[0] for r in conn.execute(f'SELECT id FROM "{self.models[model]._table}"')]
            if f.compute:
                self.recompute(env, {(model, n): set(ids)})
            elif f.default is not None or f.sql != "TEXT" and f.type != "many2one":
                v = f.default(env) if callable(f.default) else f.default
                conn.execute(f'UPDATE "{self.models[model]._table}" SET "{n}"=?', (f.to_db(env, v),))


def connect(path):
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn
