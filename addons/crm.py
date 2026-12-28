"""CRM: ไปป์ไลน์โอกาสขาย ลากการ์ดข้ามขั้นตอน และสร้างใบเสนอราคา"""
from addons.base import CompanyDoc, day
from addons.sale import linked
from erp.orm import (Boolean, Char, Date, Float, Integer, Many2many, Many2one, Model, Money, Selection, Text, UserError, action)

MANIFEST = {"name": "CRM", "depends": ["sale"]}


class Stage(Model):
    _name, _description, _order = "crm.stage", "ขั้นตอนการขาย", "sequence, id"
    _access = {"sales": "crwd"}
    name = Char("ชื่อ", required=True)
    sequence = Integer("ลำดับ", default=10)
    probability = Float("โอกาสสำเร็จ %")
    is_won = Boolean("ปิดการขายได้")

    @classmethod
    def views(cls):
        return {"list": ["sequence", "name", "probability", "is_won"],
                "form": {"title": "name", "cols": [["sequence", "probability"], ["is_won"]]}}


class Tag(Model):
    _name, _description, _order, _access = "crm.tag", "ป้ายกำกับการขาย", "name", {"sales": "crwd"}
    name = Char("ชื่อ", required=True, unique=True)

    @classmethod
    def views(cls):
        return {"list": ["name"], "form": {"title": "name", "cols": [[], []]}}


class Lead(CompanyDoc):
    _name, _description, _order = "crm.lead", "โอกาสขาย", "priority desc, id desc"
    _access, _log = {"sales": "crwd"}, True
    name = Char("หัวข้อ", required=True)
    partner_id = Many2one("res.partner", "ลูกค้า")
    contact = Char("ผู้ติดต่อ")
    phone = Char("โทรศัพท์")
    email = Char("อีเมล")
    expected_revenue = Money("มูลค่าคาดหวัง", track=True)
    stage_id = Many2one("crm.stage", "ขั้นตอน", required=True, track=True, default=lambda e: e["crm.stage"].search([], limit=1))
    probability = Float("โอกาสสำเร็จ %", compute=lambda l: l.stage_id.probability if l.active else 0,
                        depends=["stage_id.probability", "active"])
    user_id = Many2one("res.users", "ผู้รับผิดชอบ", default=lambda e: e.uid, ondelete="set null", track=True)
    priority = Selection([("0", "ปกติ"), ("1", "สำคัญ"), ("2", "สำคัญมาก")], "ความสำคัญ", default="0")
    tag_ids = Many2many("crm.tag", "ป้ายกำกับ")
    date_deadline = Date("คาดว่าจะปิด")
    lost_reason = Char("เหตุผลที่เสียโอกาส")
    note = Text("บันทึก")
    active = Boolean("ใช้งาน", default=True, readonly=True)
    order_count = Float(compute=lambda l: l.env["sale.order"].search_count([("lead_id", "=", l.id)]))

    @action
    def action_won(self):
        s = self.env["crm.stage"].search([("is_won", "=", True)], limit=1)
        if not s:
            raise UserError("ยังไม่มีขั้นตอน “ปิดการขายได้”")
        self.write({"stage_id": s.id, "active": True})

    @action
    def action_lost(self):
        self.write({"active": False})
        self.message_post("เสียโอกาส" + (f": {self.lost_reason}" if self.lost_reason else ""), kind="log")

    @action
    def action_restore(self):
        self.write({"active": True})

    @action
    def action_quote(self):
        if not self.partner_id:
            raise UserError("กรุณาเลือกลูกค้าก่อน")
        o = self.env["sale.order"].create({"partner_id": self.partner_id.id, "lead_id": self.id, "user_id": self.user_id.id})
        return {"type": "form", "model": "sale.order", "id": o.id}

    @action(access="r")
    def view_orders(self):
        return linked(self, "sale.order", [("lead_id", "=", self.id)], self.name)

    @classmethod
    def views(cls):
        return {"list": ["name", "partner_id", "user_id", "expected_revenue", "probability", "stage_id", "date_deadline"],
                "search": ["name", "partner_id", "contact", "tag_ids"],
                "filters": [["ของฉัน", [["user_id", "=", "@uid"]]], ["เสียโอกาส", [["active", "=", False]]]],
                "groupby": ["stage_id", "user_id", "partner_id"], "measure": "expected_revenue",
                "kanban": {"title": "name", "fields": ["partner_id", "expected_revenue", "tag_ids", "date_deadline", "user_id"],
                           "group": "stage_id", "drag": True, "quick": "name"},
                "form": {"title": "name", "status": "stage_id",
                         "smart": [{"name": "view_orders", "label": "ใบเสนอราคา", "field": "order_count"}],
                         "buttons": [{"name": "action_quote", "label": "สร้างใบเสนอราคา", "primary": 1, "when": [["active", "=", True]]},
                                     {"name": "action_won", "label": "ปิดการขายได้", "when": [["active", "=", True]]},
                                     {"name": "action_lost", "label": "เสียโอกาส", "when": [["active", "=", True]]},
                                     {"name": "action_restore", "label": "นำกลับมา", "when": [["active", "=", False]]}],
                         "cols": [["partner_id", "contact", "phone", "email", "tag_ids"],
                                  ["expected_revenue", "probability", "user_id", "priority", "date_deadline", "lost_reason"]],
                         "tabs": [{"label": "บันทึก", "fields": ["note"]}]}}


class SaleLead(Model):
    _inherit = "sale.order"
    lead_id = Many2one("crm.lead", "โอกาสขาย", readonly=True, copy=False, ondelete="set null")


def load_data(env):
    for i, (n, p, w) in enumerate([("ใหม่", 10, 0), ("คุณสมบัติผ่าน", 30, 0), ("เสนอราคา", 60, 0), ("ปิดการขายได้", 100, 1)]):
        env["crm.stage"].create({"name": n, "sequence": i, "probability": p, "is_won": w})


def load_demo(env):
    tags = [env["crm.tag"].create({"name": n}).id for n in ("ออกแบบ", "งานโครงการ")]
    st, cs = env["crm.stage"].search([]), env["res.partner"].search([("customer", "=", True)])
    user = env["res.users"].search([("login", "=", "sales")]).id
    for i, (n, rev, s, pr) in enumerate([
            ("ตกแต่งสาขาใหม่ 2 ชั้น", 185000, 0, "1"), ("เปลี่ยนเก้าอี้ห้องประชุม", 54000, 0, "0"),
            ("ชุดโต๊ะเคาน์เตอร์ต้อนรับ", 72000, 1, "0"), ("ห้องทำงานทีมออกแบบ", 128000, 1, "2"),
            ("ปรับปรุงห้องพัก 40 ห้อง", 640000, 2, "2"), ("จอมอนิเตอร์ห้องตรวจ", 41400, 3, "0")]):
        env["crm.lead"].create({"name": n, "expected_revenue": rev, "stage_id": st[s].id, "priority": pr, "tag_ids": [tags[i % 2]], "user_id": user,
                                "partner_id": cs[i % len(cs)].id, "date_deadline": day(10 + i * 6)})


MENUS = [{"id": "crm", "name": "CRM", "icon": "target", "color": "#2c6e9b", "groups": ["sales"], "sequence": 10,
          "items": [{"name": "ไปป์ไลน์", "model": "crm.lead", "views": ["kanban", "list", "graph"]},
                    {"name": "ขั้นตอน", "model": "crm.stage"}, {"name": "ป้ายกำกับ", "model": "crm.tag"}]}]
