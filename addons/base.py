"""แกนกลาง: บริษัท ผู้ใช้ ผู้ติดต่อ เลขที่เอกสาร ประวัติเอกสาร"""
import base64
import datetime
import hashlib
import hmac
import json
import os
import re

from erp.orm import (AccessError, Boolean, Char, Date, Datetime, Integer, Many2many, Many2one, Model, One2many, Secret, Selection, Text,
                     UserError, action)

MANIFEST = {"name": "ระบบพื้นฐาน", "depends": []}

GROUPS = [("sales", "งานขาย / CRM"), ("purchase", "จัดซื้อ"), ("stock", "คลังสินค้า"),
          ("account", "บัญชี"), ("project", "โครงการ"), ("hr", "บุคคล")]


class CompanyDoc(Model):
    """เอกสารที่แยกตามบริษัท ผู้ใช้เห็นเฉพาะของบริษัทที่กำลังทำงานอยู่ (กฎอยู่ใน orm._rules)"""
    company_id = Many2one("res.company", "บริษัท", readonly=True, copy=False, default=lambda e: e.company)


class Company(Model):
    _name, _description, _order = "res.company", "บริษัท", "id"
    _access = {"*": "r", "admin": "crw"}
    name = Char("ชื่อบริษัท", required=True)
    vat = Char("เลขประจำตัวผู้เสียภาษี")
    branch = Char("สาขา", default="สำนักงานใหญ่")
    address = Text("ที่อยู่")
    phone = Char("โทรศัพท์")
    email = Char("อีเมล")
    lock_date = Date("ปิดงวดบัญชีถึงวันที่", help="ลงบัญชีในหรือก่อนวันที่นี้ไม่ได้")
    smtp_host = Char("เซิร์ฟเวอร์อีเมล (SMTP)", copy=False)
    smtp_port = Integer("พอร์ต SMTP", default=587)
    smtp_security = Selection([("starttls", "STARTTLS"), ("ssl", "SSL/TLS"), ("none", "ไม่เข้ารหัส")], "การเข้ารหัส", default="starttls")
    smtp_user = Char("ชื่อผู้ใช้ SMTP", copy=False)
    smtp_password = Secret("รหัสผ่าน SMTP", copy=False)

    def create(self, vals):
        rec = super().create(vals)
        if self.search_count() > 1:     # บริษัทแรกใช้ข้อมูลตั้งต้นจาก load_data ของแต่ละโมดูล
            rec._setup()
        return rec

    def _setup(self):
        """แต่ละโมดูลสร้างข้อมูลที่บริษัทใหม่ต้องมี เช่น คลังและสมุดรายวัน"""

    def _check(self):
        if not 1 <= self.smtp_port <= 65535:
            raise UserError("พอร์ต SMTP ไม่ถูกต้อง")

    @classmethod
    def views(cls):
        return {"list": ["name", "vat", "phone"],
                "form": {"title": "name", "cols": [["vat", "branch", "lock_date"], ["phone", "email", "address"]],
                         "tabs": [{"label": "อีเมล", "fields": ["smtp_host", "smtp_port", "smtp_security", "smtp_user", "smtp_password"]}]}}


class Users(Model):
    _name, _description, _order = "res.users", "ผู้ใช้", "name"
    _access = {"*": "r", "admin": "crwd"}
    name = Char("ชื่อ", required=True)
    login = Char("ชื่อเข้าใช้", required=True, unique=True)
    password = Secret("รหัสผ่าน", required=True, copy=False, help="เว้นว่างไว้ถ้าไม่ต้องการเปลี่ยน")
    active = Boolean("ใช้งาน", default=True)
    grp_admin = Boolean("ผู้ดูแลระบบ")
    grp_sales = Boolean("งานขาย / CRM")
    grp_purchase = Boolean("จัดซื้อ")
    grp_stock = Boolean("คลังสินค้า")
    grp_account = Boolean("บัญชี")
    grp_project = Boolean("โครงการ")
    grp_hr = Boolean("บุคคล")
    group_ids = Many2many("res.groups", "กลุ่มที่กำหนดเอง")
    current_company_id = Many2one("res.company", "บริษัทที่ใช้งานอยู่", default=lambda e: e.company)
    company_ids = Many2many("res.company", "เข้าได้หลายบริษัท")

    def allowed_companies(self):
        C = self.env.sudo()["res.company"]
        return C.search([]) if self.grp_admin else C.browse(sorted({*self.sudo().company_ids.ids, *self.env.company.ids}))

    @action(access="r")
    def switch_company(self, company_id):
        """เปลี่ยนบริษัทที่ผู้ใช้ปัจจุบันทำงานอยู่ บริษัทเดิมยังเข้าได้"""
        u = self.env.user
        if company_id not in u.allowed_companies().ids:
            raise UserError("คุณไม่มีสิทธิ์เข้าบริษัทนี้")
        u.write({"company_ids": sorted({*u.company_ids.ids, *u.current_company_id.ids}), "current_company_id": company_id})

    @staticmethod
    def _hash(pw, salt=None):
        salt = salt or os.urandom(16)
        return salt.hex() + "$" + hashlib.scrypt(pw.encode(), salt=salt, n=16384, r=8, p=1).hex()

    def _prepare(self, vals):
        vals = dict(vals)
        if "login" in vals:
            vals["login"] = str(vals["login"] or "").strip().lower()
        if vals.get("password"):
            if len(str(vals["password"])) < 5:
                raise UserError("รหัสผ่านต้องยาวอย่างน้อย 5 ตัวอักษร")
            vals["password"] = self._hash(str(vals["password"]))
        elif self.ids:
            vals.pop("password", None)
        return super()._prepare(vals)

    def write(self, vals):
        res = super().write(vals)
        if vals.get("password") or "active" in vals:
            for u in self:      # เปลี่ยนรหัสแล้วให้เครื่องอื่นหลุดจากระบบ
                self.env.sql("DELETE FROM http_session WHERE uid=?", (u.id,))
        return res

    def _check(self):
        if not self.env.sudo()["res.users"].search_count([("grp_admin", "=", True)]):
            raise UserError("ต้องมีผู้ดูแลระบบที่ใช้งานอยู่อย่างน้อยหนึ่งคน")

    def unlink(self):
        if self.env.uid in self.ids:
            raise UserError("ลบผู้ใช้ของตัวเองไม่ได้")
        for u in self:
            self.env.sql("DELETE FROM http_session WHERE uid=?", (u.id,))
        res = super().unlink()
        self._check()
        return res

    def check_password(self, pw):
        stored = self._row()["password"]
        return hmac.compare_digest(stored, self._hash(pw, bytes.fromhex(stored.split("$")[0])))

    @classmethod
    def views(cls):
        return {"list": ["name", "login", "grp_admin", "active"], "search": ["name", "login"],
                "filters": [["ปิดใช้งาน", [["active", "=", False]]]], "no_copy": True,
                "form": {"title": "name", "cols": [["login", "password", "active"],
                                                   ["grp_admin", *["grp_" + g for g, _ in GROUPS]]],
                         "tabs": [{"label": "บริษัทและสิทธิ์เพิ่ม", "fields": ["current_company_id", "company_ids", "group_ids"]}]}}


class ModelName(Selection):
    """เลือกจากรายชื่อโมเดลที่โหลดอยู่จริง"""
    def __init__(self, string="", **k):
        super().__init__([], string, **k)

    def to_db(self, env, v):
        if v and v not in env.registry.models:
            raise UserError(f"ไม่พบโมเดล {v}")
        return v or None

    def meta(self, env):
        return {**super().meta(env), "options": sorted(
            ([n, f"{c._description} ({n})"] for n, c in env.registry.models.items() if c._description), key=lambda x: x[1])}


class Groups(Model):
    _name, _description, _order, _access = "res.groups", "กลุ่มที่กำหนดเอง", "name", {"admin": "crwd"}
    name = Char("ชื่อกลุ่ม", required=True, unique=True)
    access_ids = One2many("ir.access", "group_id", "สิทธิ์")
    rule_ids = One2many("ir.rule", "group_id", "ข้อจำกัด")

    @classmethod
    def views(cls):
        return {"list": ["name"], "form": {"title": "name", "cols": [[], []], "tabs": [
            {"label": "สิทธิ์ที่ได้เพิ่ม", "field": "access_ids", "cols": ["model", "can_read", "can_create", "can_write", "can_delete"]},
            {"label": "เห็นเฉพาะข้อมูลที่ตรงเงื่อนไข", "field": "rule_ids", "cols": ["model", "domain"]}]}}


class Access(Model):
    """มี group_id = เพิ่มสิทธิ์ให้กลุ่มที่กำหนดเอง, มี builtin = แทนที่สิทธิ์เดิมของกลุ่มในระบบ"""
    _name, _description, _order, _access = "ir.access", "สิทธิ์การเข้าถึง", "id", {"admin": "crwd"}
    _rec_name = "model"
    group_id = Many2one("res.groups", "กลุ่มที่กำหนดเอง", ondelete="cascade")
    builtin = Selection([*GROUPS, ("purchase_manager", "ผู้จัดการจัดซื้อ"), ("pos", "ขายหน้าร้าน"), ("mrp", "การผลิต"), ("payroll", "เงินเดือน"),
                         ("helpdesk", "ศูนย์ช่วยเหลือ"), ("maintenance", "ซ่อมบำรุง"), ("*", "ผู้ใช้ทุกคน")],
                        "กลุ่มในระบบ", help="แทนที่สิทธิ์เดิมของกลุ่มนี้สำหรับข้อมูลที่เลือก")
    model = ModelName("ข้อมูล", required=True)
    can_read = Boolean("ดู", default=True)
    can_create = Boolean("สร้าง")
    can_write = Boolean("แก้ไข/สั่งงาน")
    can_delete = Boolean("ลบ")

    def _check(self):
        for a in self:
            if bool(a.group_id) == bool(a.builtin):
                raise UserError("ให้เลือกกลุ่มในระบบ หรือกลุ่มที่กำหนดเอง อย่างใดอย่างหนึ่ง")
            if a.model in ("res.users", "res.groups", "ir.access", "ir.rule", "mail.outbox") and (a.can_create or a.can_write or a.can_delete):
                raise UserError("ข้อมูลผู้ใช้และสิทธิ์แก้ได้เฉพาะผู้ดูแลระบบ")

    def _modes(self):
        return "".join(m for m, on in zip("rcwd", (self.can_read, self.can_create, self.can_write, self.can_delete)) if on)

    def _acl(self):
        groups = self.env.user.group_ids.ids if self.env.uid else ()
        out = {"override": {}, "custom": {}, "rules": {}}
        for a in self.search([("builtin", "!=", None)]):
            out["override"][(a.builtin, a.model)] = a._modes()
        for a in self.search([("group_id", "in", groups)]):
            out["custom"][a.model] = out["custom"].get(a.model, "") + a._modes()
        for r in self.env["ir.rule"].search([("group_id", "in", groups)]):
            out["rules"].setdefault(r.model, []).extend(r._parsed())
        return out

    @classmethod
    def views(cls):
        return {"list": ["builtin", "group_id", "model", "can_read", "can_create", "can_write", "can_delete"], "groupby": ["builtin", "model"], "search": ["model", "builtin", "group_id"],
                "form": {"cols": [["builtin", "group_id", "model"], ["can_read", "can_create", "can_write", "can_delete"]]}}


class Rule(Model):
    _name, _description, _order, _access, _rec_name = "ir.rule", "ข้อจำกัดข้อมูล", "id", {"admin": "crwd"}, "model"
    group_id = Many2one("res.groups", "กลุ่ม", required=True, ondelete="cascade")
    model = ModelName("ข้อมูล", required=True)
    domain = Char("เงื่อนไข", required=True, help='เช่น [["user_id","=","@uid"]] เห็นเฉพาะของตัวเอง')

    def _parsed(self):
        return [tuple(t) if isinstance(t, list) else t for t in json.loads(self.domain)]

    def _check(self):
        for r in self:
            try:
                if not r._parsed():
                    raise ValueError
                r.env.sudo()[r.model]._where(r._parsed())       # ต้องครบในตัวเอง
                r.env.sudo()[r.model].search_count(r._parsed())
            except Exception:
                raise UserError('เงื่อนไขไม่ถูกต้อง ตัวอย่าง [["user_id","=","@uid"]]')


class Outbox(Model):
    """คิวอีเมล ส่งโดย App.mail_loop นอก transaction"""
    _name, _description, _order, _access = "mail.outbox", "อีเมลขาออก", "id desc", {"admin": "rd"}
    _rec_name = "subject"
    to = Char("ถึง", required=True)
    subject = Char("หัวเรื่อง", required=True)
    body = Text("เนื้อหา")
    company_id = Many2one("res.company", "บริษัท", readonly=True, default=lambda e: e.company)
    state = Selection([("queued", "รอส่ง"), ("sending", "กำลังส่ง"), ("sent", "ส่งแล้ว"), ("failed", "ส่งไม่สำเร็จ")], "สถานะ",
                      default="queued", readonly=True)
    error = Char("ข้อผิดพลาด", readonly=True)
    model = Char(readonly=True)
    res_id = Integer(readonly=True)

    def queue(self, rec, to, subject, body):
        if not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", to or ""):
            raise UserError("ผู้รับไม่มีอีเมล หรืออีเมลไม่ถูกต้อง")
        c = self.env.company
        if not c.smtp_host or not c.email:
            raise UserError("ยังไม่ได้ตั้งค่าอีเมล ให้ผู้ดูแลกรอกอีเมลบริษัทและ SMTP ที่ ตั้งค่า > บริษัท")
        self.env.sudo()["mail.outbox"].create({"to": to, "subject": subject, "body": body, "model": rec._name, "res_id": rec.id})
        rec.message_post(f"เข้าคิวส่งอีเมลถึง {to}", kind="log")

    def _skip(self):
        """เหตุผลที่ไม่ควรส่งฉบับนี้แล้ว ตรวจก่อนส่งจริง โมดูลอื่นต่อเติมได้"""
        return None

    def _take(self):
        while m := self.search([("state", "=", "queued")], "id", 1):
            why = m._skip()
            if not why:
                break
            m._finish(why)
        if not m:
            return None
        m.write({"state": "sending"})
        c = m.company_id
        return {"id": m.id, "to": m.to, "subject": m.subject, "body": m.body, "sender": c.email, "name": c.name, "host": c.smtp_host,
                "port": c.smtp_port, "security": c.smtp_security, "user": c.smtp_user, "password": c._row()["smtp_password"]}

    def _finish(self, error):
        self.write({"state": "failed" if error else "sent", "error": error})
        if self.model:
            self.env[self.model].browse(self.res_id).message_post(
                f"ส่งอีเมลถึง {self.to} ไม่สำเร็จ: {error}" if error else f"ส่งอีเมลถึง {self.to} แล้ว", kind="log")

    @action(access="r")
    def action_retry(self):
        if self.state not in ("failed", "sending"):
            raise UserError("ส่งซ้ำได้เฉพาะฉบับที่ส่งไม่สำเร็จ")
        self.write({"state": "queued", "error": None})

    @classmethod
    def views(cls):
        return {"list": ["to", "subject", "state", "error"], "filters": [["ส่งไม่สำเร็จ", [["state", "=", "failed"]]]], "no_copy": True,
                "form": {"title": "display_name", "status": "state", "status_values": ["queued", "sent"], "buttons": [
                    {"name": "action_retry", "label": "ส่งอีกครั้ง", "when": [["state", "in", ["failed", "sending"]]]}],
                    "cols": [["to", "error"], []], "tabs": [{"label": "เนื้อหา", "fields": ["body"]}]}}


class PartnerTag(Model):
    _name, _description, _order = "res.partner.category", "ป้ายกำกับผู้ติดต่อ", "name"
    _access = {"*": "r", "sales": "crwd", "purchase": "crwd", "account": "crwd"}
    name = Char("ชื่อ", required=True, unique=True)

    @classmethod
    def views(cls):
        return {"list": ["name"], "form": {"title": "name", "cols": [[], []]}}


class Partner(Model):
    _name, _description, _order = "res.partner", "ผู้ติดต่อ", "name"
    _name_fields = ("name", "vat", "email", "phone")
    _access = {"*": "r", "sales": "crwd", "purchase": "crwd", "account": "crwd"}
    _log = True
    name = Char("ชื่อ", required=True)
    kind = Selection([("company", "นิติบุคคล"), ("person", "บุคคลธรรมดา")], "ประเภท", default="company")
    customer = Boolean("เป็นลูกค้า", default=True)
    supplier = Boolean("เป็นผู้ขาย")
    vat = Char("เลขประจำตัวผู้เสียภาษี")
    branch = Char("สาขา")
    email = Char("อีเมล", track=True)
    phone = Char("โทรศัพท์", track=True)
    street = Char("ที่อยู่")
    city = Char("จังหวัด")
    zip = Char("รหัสไปรษณีย์")
    payment_days = Integer("เครดิต (วัน)", default=30)
    tag_ids = Many2many("res.partner.category", "ป้ายกำกับ")
    note = Text("บันทึก")
    active = Boolean("ใช้งาน", default=True)

    def _check(self):
        for p in self:
            if p.vat and not (p.vat.isdigit() and len(p.vat) == 13):
                raise UserError("เลขประจำตัวผู้เสียภาษีต้องเป็นตัวเลข 13 หลัก")
            if p.payment_days < 0:
                raise UserError("จำนวนวันเครดิตติดลบไม่ได้")
            if p.payment_days > 3650:
                raise UserError("จำนวนวันเครดิตต้องไม่เกิน 3650 วัน")

    @classmethod
    def views(cls):
        return {"list": ["name", "phone", "email", "city", "customer", "supplier"],
                "search": ["name", "email", "phone", "vat", "city", "tag_ids"],
                "filters": [["ลูกค้า", [["customer", "=", True]]], ["ผู้ขาย", [["supplier", "=", True]]],
                            ["เก็บเข้าคลังแล้ว", [["active", "=", False]]]],
                "groupby": ["kind", "city"],
                "kanban": {"title": "name", "fields": ["city", "phone", "email"]},
                "form": {"title": "name", "smart": [],
                         "cols": [["kind", "tag_ids", "vat", "branch", "customer", "supplier", "payment_days"],
                                  ["phone", "email", "street", "city", "zip", "active"]],
                         "tabs": [{"label": "บันทึก", "fields": ["note"]}]}}


class Sequence(Model):
    _name, _description, _order = "ir.sequence", "เลขที่เอกสาร", "code"
    _access = {"admin": "rw"}
    code = Char("รหัส", required=True, unique=True, readonly=True)
    name = Char("ชื่อ", required=True)
    prefix = Char("คำนำหน้า", help="ใช้ {year} แทนปี ค.ศ. เลขจะเริ่มใหม่ทุกปี")
    padding = Integer("จำนวนหลัก", default=5)

    def _check(self):
        if not 1 <= self.padding <= 12:
            raise UserError("จำนวนหลักต้องอยู่ระหว่าง 1 ถึง 12")

    def next(self, code, date=None):
        seq = self.env.sudo()["ir.sequence"].search([("code", "=", code)], limit=1)
        if not seq:
            raise UserError(f"ไม่พบชุดเลขที่เอกสาร {code}")
        year = int((date or self.env.today())[:4]) if "{year}" in seq.prefix else 0
        comp = self.env.company.id
        c = self.env.sudo()["ir.sequence.counter"].search([("sequence_id", "=", seq.id), ("year", "=", year), ("of_company", "=", comp)])
        if not c:
            c = c.create({"sequence_id": seq.id, "year": year, "of_company": comp})
        n = c.value + 1
        c.write({"value": n})
        return seq.prefix.replace("{year}", str(year)) + str(n).zfill(seq.padding)

    @classmethod
    def views(cls):
        return {"list": ["code", "name", "prefix", "padding"],
                "form": {"title": "name", "cols": [["code", "prefix"], ["padding"]]}}


class SequenceCounter(Model):
    _name = "ir.sequence.counter"
    _rec_name = "year"
    sequence_id = Many2one("ir.sequence", required=True, ondelete="cascade")
    year = Integer()
    value = Integer()
    of_company = Integer(default=lambda e: e.company.id)


class Message(Model):
    _name, _description = "mail.message", "ข้อความ"
    _rec_name = "body"
    model = Char()
    res_id = Integer()
    kind = Selection([("comment", "ความเห็น"), ("log", "ระบบ")])
    body = Text(required=True)
    author_id = Many2one("res.users", "ผู้เขียน", ondelete="set null")
    date = Datetime()


class Attachment(Model):
    """ไฟล์แนบของเอกสารใดก็ได้ อ่านผ่านสิทธิ์ของเอกสารนั้นเท่านั้น จึงไม่เปิดให้โมเดลนี้ตรงๆ"""
    _name, _description = "ir.attachment", "ไฟล์แนบ"
    name = Char(required=True)
    model = Char(required=True)
    res_id = Integer()
    size = Integer()
    data = Secret(required=True)
    author_id = Many2one("res.users", ondelete="set null", default=lambda e: e.uid)

    def of(self, rec):
        return [{"id": r[0], "name": r[1], "size": r[2], "mine": r[3] == self.env.uid or self.env.has_group("admin")} for r in self.env.sql(
            "SELECT id, name, size, author_id FROM ir_attachment WHERE model=? AND res_id=? ORDER BY id", [rec._name, rec.id])]

    def add(self, rec, name, data):
        name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "_", str(name or "")).strip()[-150:]
        try:
            size = len(base64.b64decode(data, validate=True))
        except (TypeError, ValueError):
            raise UserError("ไฟล์ไม่ถูกต้อง")
        if not name or not size:
            raise UserError("ไฟล์ว่างหรือไม่มีชื่อ")
        if len(self.of(rec)) >= 50:
            raise UserError("แนบได้ไม่เกิน 50 ไฟล์ต่อเอกสาร")
        self.create({"name": name, "model": rec._name, "res_id": rec.id, "size": size, "data": data})
        if rec._log:
            rec.message_post(f"แนบไฟล์ {name}", kind="log")

    def _owner(self):
        """เอกสารเจ้าของไฟล์ ตรวจสิทธิ์อ่านด้วยผู้ใช้จริง"""
        self._row()
        rec = self.env.as_user()[self.model].browse(self.res_id)
        rec.check_access("r")
        return rec

    def remove(self, rec):
        self._row()
        if (self.model, self.res_id) != (rec._name, rec.id):
            raise UserError("ไฟล์นี้ไม่ได้อยู่ในเอกสารนี้")
        if self.author_id.id != self.env.uid and not self.env.has_group("admin"):
            raise AccessError("ลบได้เฉพาะผู้ที่แนบไฟล์หรือผู้ดูแลระบบ")
        if rec._log:
            rec.message_post(f"ลบไฟล์ {self.name}", kind="log")
        self.unlink()


def add_sequences(env, rows):
    for code, name, prefix, pad in rows:
        env["ir.sequence"].create({"code": code, "name": name, "prefix": prefix, "padding": pad})


def day(n):
    return (datetime.date.today() + datetime.timedelta(days=n)).isoformat()


def load_data(env):
    env["res.company"].create({"name": "บริษัทของฉัน จำกัด"})
    env["res.users"].create({"name": "ผู้ดูแลระบบ", "login": "admin", "password": "admin", "grp_admin": True})


def load_demo(env):
    env.company.write({"name": "ครบ เทรดดิ้ง จำกัด", "vat": "0105500000001", "phone": "02-000-0000",
                       "email": "hello@example.com", "address": "1 ถนนตัวอย่าง แขวงตัวอย่าง กรุงเทพฯ 10000"})
    env["res.users"].create({"name": "พนักงานขาย (สาธิต)", "login": "sales", "password": "sales", "grp_sales": True})
    P = env["res.partner"]
    for name, city, cust, supp in [
            ("ร้านกาแฟดอยหมอก", "เชียงใหม่", 1, 0), ("สยามออฟฟิศ ซัพพลาย", "กรุงเทพฯ", 1, 0),
            ("โรงแรมริมเล", "ภูเก็ต", 1, 0), ("คลินิกยิ้มใส", "ขอนแก่น", 1, 0), ("สตูดิโอบ้านไม้", "นนทบุรี", 1, 0),
            ("โรงงานเฟอร์นิเจอร์ไทยทำ", "สมุทรปราการ", 0, 1), ("เทคพาร์ท อิมพอร์ต", "กรุงเทพฯ", 0, 1)]:
        i = P.search_count() + 1
        P.create({"name": name, "city": city, "customer": cust, "supplier": supp,
                  "phone": f"02-000-00{i:02d}", "email": f"contact{i}@example.com", "vat": f"01055000001{i:02d}"})


MENUS = [
    {"id": "contacts", "name": "ผู้ติดต่อ", "icon": "users", "color": "#3b7a9e", "groups": ["*"], "sequence": 60,
     "items": [{"name": "ผู้ติดต่อ", "model": "res.partner", "views": ["kanban", "list"]},
               {"name": "ป้ายกำกับ", "model": "res.partner.category"}]},
    {"id": "settings", "name": "ตั้งค่า", "icon": "gear", "color": "#5c6670", "groups": ["admin"], "sequence": 99,
     "items": [{"name": "ผู้ใช้", "model": "res.users"}, {"name": "บริษัท", "model": "res.company"},
               {"name": "กลุ่ม", "model": "res.groups"}, {"name": "สิทธิ์", "model": "ir.access"},
               {"name": "อีเมลขาออก", "model": "mail.outbox"}, {"name": "เลขที่เอกสาร", "model": "ir.sequence"}, {"name": "โมดูล", "page": "modules"}]},
]
