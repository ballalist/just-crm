"""ซ่อมบำรุง: ทะเบียนอุปกรณ์ แจ้งซ่อม และบำรุงรักษาตามรอบ"""
from addons.base import CompanyDoc, add_sequences, day
from erp.orm import Boolean, Char, Date, Float, Integer, Many2one, Model, Money, One2many, Selection, Text, UserError

MANIFEST = {"name": "ซ่อมบำรุง", "depends": ["base"]}
ACC = {"maintenance": "crwd"}


class UserMaintenance(Model):
    _inherit = "res.users"
    grp_maintenance = Boolean("ซ่อมบำรุง")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].append("grp_maintenance")
        return v


class Stage(Model):
    _name, _description, _order, _access = "maintenance.stage", "ขั้นตอนซ่อม", "sequence, id", {"maintenance": "crwd", "*": "r"}
    name = Char("ชื่อ", required=True)
    sequence = Integer("ลำดับ", default=10)
    is_done = Boolean("ถือว่าเสร็จ")

    def write(self, vals):
        res = super().write(vals)
        if "is_done" in vals:
            self.env.sudo()["maintenance.request"].search([("stage_id", "in", self.ids)])._sync_done()
        return res

    @classmethod
    def views(cls):
        return {"list": ["sequence", "name", "is_done"], "form": {"title": "name", "cols": [["sequence"], ["is_done"]]}}


class Equipment(CompanyDoc):
    _name, _description, _order, _access, _log = "maintenance.equipment", "อุปกรณ์", "name", {"maintenance": "crwd", "*": "r"}, True
    _name_fields = ("name", "serial")
    name = Char("ชื่อ", required=True)
    category = Char("หมวด")
    serial = Char("หมายเลขเครื่อง")
    location = Char("ตั้งอยู่ที่")
    user_id = Many2one("res.users", "ผู้ใช้งาน", ondelete="set null")
    technician_id = Many2one("res.users", "ช่างผู้ดูแล", ondelete="set null")
    vendor_id = Many2one("res.partner", "ผู้ขาย/ศูนย์บริการ", ondelete="set null")
    warranty = Date("ประกันถึง")
    every_days = Integer("บำรุงรักษาทุก (วัน)", help="0 = ไม่มีรอบ ระบบจะเปิดใบให้เมื่อถึงกำหนด")
    next_date = Date("บำรุงรักษาครั้งถัดไป", track=True)
    request_ids = One2many("maintenance.request", "equipment_id", "ใบซ่อม", readonly=True, copy=False)
    open_count = Float("ใบที่ยังไม่เสร็จ", compute=lambda e: len(e.request_ids.filtered(lambda r: not r.stage_id.is_done)))
    cost_total = Money("ค่าซ่อมสะสม", compute=lambda e: sum(r.cost for r in e.request_ids))
    active = Boolean("ใช้งาน", default=True)
    note = Text("บันทึก")

    def _check(self):
        if not 0 <= self.every_days <= 3660:
            raise UserError("รอบบำรุงรักษาต้องอยู่ระหว่าง 0 ถึง 3660 วัน")
        if self.every_days and not self.next_date:
            self.write({"next_date": day(self.every_days)})

    @classmethod
    def views(cls):
        return {"list": ["name", "category", "serial", "location", "technician_id", "next_date"], "search": ["name", "category", "serial", "location"],
                "filters": [["เลิกใช้แล้ว", [["active", "=", False]]]], "groupby": ["category", "location", "technician_id"], "calendar": {"start": "next_date"},
                "form": {"title": "name", "cols": [["category", "serial", "location", "user_id", "vendor_id", "warranty"],
                                                   ["technician_id", "every_days", "next_date", "open_count", "cost_total", "active"]],
                         "tabs": [{"label": "ประวัติซ่อม", "field": "request_ids", "cols": ["name", "kind", "date", "stage_id", "hours", "cost"]}, {"label": "บันทึก", "fields": ["note"]}]}}


class Request(CompanyDoc):
    """ทุกคนแจ้งซ่อมได้ แต่เห็นและแก้เฉพาะใบของตัวเอง"""
    _name, _description, _order, _log = "maintenance.request", "ใบแจ้งซ่อม", "priority desc, id desc", True
    _access = {"maintenance": "crwd", "*": "cr"}
    _name_fields = ("name", "code")
    code = Char("เลขที่", readonly=True, copy=False)
    name = Char("อาการ/เรื่อง", required=True)
    equipment_id = Many2one("maintenance.equipment", "อุปกรณ์")
    kind = Selection([("fix", "ซ่อม"), ("plan", "บำรุงรักษาตามรอบ")], "ประเภท", default="fix", required=True)
    stage_id = Many2one("maintenance.stage", "ขั้นตอน", required=True, track=True, copy=False, default=lambda e: e["maintenance.stage"].search([], limit=1))
    requester_id = Many2one("res.users", "ผู้แจ้ง", readonly=True, copy=False, default=lambda e: e.uid, ondelete="set null")
    technician_id = Many2one("res.users", "ช่าง", ondelete="set null", track=True)
    priority = Selection([("0", "ปกติ"), ("1", "ด่วน"), ("2", "เครื่องหยุด")], "ความสำคัญ", default="0")
    date = Date("วันที่แจ้ง", required=True, default=lambda e: e.today(), copy=False)
    date_plan = Date("นัดซ่อม")
    date_done = Date("เสร็จเมื่อ", readonly=True, copy=False)
    hours = Float("ชั่วโมงที่ใช้")
    cost = Money("ค่าใช้จ่าย")
    description = Text("รายละเอียด")

    def create(self, vals):
        rec = super().create(vals)
        more = {"code": self.env["ir.sequence"].next("MR", rec.date)}
        if not rec.technician_id and rec.equipment_id.technician_id:
            more["technician_id"] = rec.equipment_id.technician_id.id
        rec.sudo().write(more)
        return rec

    def _rule(self):
        return [] if self.env.has_group("maintenance") else [("requester_id", "=", self.env.uid)]

    def _check(self):
        if self.hours < 0 or self.cost < 0:
            raise UserError("ชั่วโมงและค่าใช้จ่ายติดลบไม่ได้")

    def write(self, vals):
        res = super().write(vals)
        self._sync_done()
        return res

    def _sync_done(self):
        """วันที่ปิดตามขั้นตอนปัจจุบัน เรียกเมื่อสร้าง ย้ายขั้นตอน หรือเปลี่ยนความหมายของขั้นตอน"""
        for r in self:
            if r.stage_id.is_done and not r.date_done:
                super(Request, r).write({"date_done": self.env.today()})
                e = r.equipment_id
                if r.kind == "plan" and e.every_days:       # รอบถัดไปนับจากวันที่ทำเสร็จจริง
                    e.write({"next_date": day(e.every_days)})
            elif r.date_done and not r.stage_id.is_done:
                super(Request, r).write({"date_done": None})

    @classmethod
    def views(cls):
        return {"list": ["code", "name", "equipment_id", "kind", "technician_id", "date", "date_plan", "stage_id"], "search": ["code", "name", "equipment_id"],
                "filters": [["ยังไม่เสร็จ", [["stage_id.is_done", "=", False]]], ["งานของฉัน", [["technician_id", "=", "@uid"]]]],
                "groupby": ["equipment_id", "technician_id", "stage_id", "date:month"], "measure": "cost", "calendar": {"start": "date_plan"},
                "kanban": {"title": "name", "fields": ["equipment_id", "technician_id", "date_plan"], "group": "stage_id", "drag": True},
                "form": {"title": "name", "status": "stage_id", "cols": [["code", "equipment_id", "kind", "priority", "requester_id"],
                                                                         ["technician_id", "date", "date_plan", "date_done", "hours", "cost"]],
                         "tabs": [{"label": "รายละเอียด", "fields": ["description"]}]}}


def plan_due(env):
    """งานรายวัน: เปิดใบบำรุงรักษาเมื่อถึงรอบ ถ้ายังไม่มีใบเดิมค้างอยู่"""
    R = env["maintenance.request"]
    for e in env["maintenance.equipment"].search([("every_days", ">", 0), ("next_date", "<=", env.today()), ("company_id", "=", env.company.id)]):
        if not R.search_count([("equipment_id", "=", e.id), ("kind", "=", "plan"), ("stage_id.is_done", "=", False)]):
            R.create({"name": f"บำรุงรักษา {e.name}", "equipment_id": e.id, "kind": "plan", "date_plan": e.next_date})


CRON = [plan_due]


def load_data(env):
    add_sequences(env, [("MR", "ใบแจ้งซ่อม", "MR/{year}/", 4)])
    for i, (n, d) in enumerate([("แจ้งใหม่", 0), ("กำลังซ่อม", 0), ("รออะไหล่", 0), ("เสร็จแล้ว", 1)]):
        env["maintenance.stage"].create({"name": n, "sequence": i, "is_done": d})


def load_demo(env):
    e = env["maintenance.equipment"].create({"name": "รถยกคลังสินค้า", "category": "ยานพาหนะ", "location": "คลังหลัก", "every_days": 90, "next_date": day(12)})
    env["maintenance.request"].create({"name": "เบรกมีเสียงดัง", "equipment_id": e.id, "priority": "1", "date_plan": day(1)})


MENUS = [{"id": "maintenance", "name": "ซ่อมบำรุง", "icon": "wrench", "color": "#6b5b3e", "groups": ["*"], "sequence": 56,
          "items": [{"name": "ใบแจ้งซ่อม", "model": "maintenance.request", "views": ["kanban", "list", "calendar", "graph"]},
                    {"name": "อุปกรณ์", "model": "maintenance.equipment", "views": ["list", "calendar"]},
                    {"name": "ขั้นตอน", "model": "maintenance.stage", "groups": ["maintenance"]}]}]
