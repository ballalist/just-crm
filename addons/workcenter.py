"""ศูนย์งานและขั้นตอนผลิต: จับเวลาจริง แล้วรวมค่าเดินงานเข้าต้นทุนสินค้า"""
import datetime

from addons.account import ensure_accounts, post_entry
from erp.orm import Boolean, Char, Datetime, Float, Integer, Many2one, Model, Money, One2many, Selection, UserError, action, money

MANIFEST = {"name": "ศูนย์งานผลิต", "depends": ["replenish"]}
ACC = {"mrp": "crwd", "stock": "r"}


class WorkCenter(Model):
    _name, _description, _order, _access = "mrp.workcenter", "ศูนย์งาน", "name", ACC
    name = Char("ชื่อ", required=True, unique=True)
    cost_hour = Money("ค่าใช้จ่ายต่อชั่วโมง", help="ค่าแรง ค่าไฟ และค่าเครื่องจักร")
    hours_day = Float("กำลังการทำงานต่อวัน (ชั่วโมง)", default=8)
    load = Float("งานค้าง (ชั่วโมง)", compute=lambda w: round(sum(o.expected for o in w.env["mrp.workorder"].search(
        [("workcenter_id", "=", w.id), ("state", "in", ["pending", "progress"])])) / 60, 2))
    active = Boolean("ใช้งาน", default=True)

    def _check(self):
        if self.cost_hour < 0 or not 0 < self.hours_day <= 24:
            raise UserError("ค่าใช้จ่ายต้องไม่ติดลบ และกำลังการทำงานอยู่ระหว่าง 0 ถึง 24 ชั่วโมง")

    @classmethod
    def views(cls):
        return {"list": ["name", "cost_hour", "hours_day", "load"], "filters": [["ปิดใช้งาน", [["active", "=", False]]]],
                "form": {"title": "name", "cols": [["cost_hour", "hours_day"], ["load", "active"]]}}


class Operation(Model):
    _name, _description, _order, _access, _parent = "mrp.operation", "ขั้นตอนผลิต", "sequence, id", ACC, "bom_id"
    bom_id = Many2one("mrp.bom", required=True, ondelete="cascade")
    sequence = Integer("ลำดับ", default=10)
    name = Char("ขั้นตอน", required=True)
    workcenter_id = Many2one("mrp.workcenter", "ศูนย์งาน", required=True)
    minutes = Float("นาทีต่อสูตร", default=10)

    def _check(self):
        if self.minutes <= 0:
            raise UserError("เวลาของขั้นตอนต้องมากกว่า 0")


class BomOperations(Model):
    _inherit = "mrp.bom"
    operation_ids = One2many("mrp.operation", "bom_id", "ขั้นตอนผลิต")

    def _work_cost(self):
        return super()._work_cost() + sum(o.minutes / 60 * o.workcenter_id.cost_hour for o in self.operation_ids)

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["tabs"].append({"label": "ขั้นตอนผลิต", "field": "operation_ids", "cols": ["sequence", "name", "workcenter_id", "minutes"]})
        return v


class WorkOrder(Model):
    _name, _description, _order, _parent = "mrp.workorder", "งานในศูนย์งาน", "production_id desc, sequence, id", "production_id"
    _access = {"mrp": "rw", "stock": "r"}
    production_id = Many2one("mrp.production", "ใบสั่งผลิต", required=True, readonly=True, ondelete="cascade")
    sequence = Integer("ลำดับ", readonly=True)
    name = Char("ขั้นตอน", required=True, readonly=True)
    workcenter_id = Many2one("mrp.workcenter", "ศูนย์งาน", required=True, readonly=True)
    expected = Float("นาทีที่คาด", readonly=True)
    minutes = Float("นาทีจริง", help="กดเริ่ม/หยุดให้ระบบจับเวลา หรือกรอกเอง เว้น 0 = ใช้เวลาที่คาด")
    started = Datetime("เริ่มเมื่อ", readonly=True)
    state = Selection([("pending", "รอทำ"), ("progress", "กำลังทำ"), ("done", "เสร็จ"), ("cancel", "ยกเลิก")], "สถานะ", default="pending", readonly=True)

    def _locked(self):
        return "งานนี้เสร็จหรือยกเลิกแล้ว แก้ไขไม่ได้" if self.state in ("done", "cancel") else self.production_id._locked()

    def _check(self):
        if self.minutes < 0:
            raise UserError("เวลาติดลบไม่ได้")

    @action
    def action_start(self):
        if self.state != "pending" or self.production_id.state not in ("waiting", "ready"):
            raise UserError("เริ่มงานนี้ไม่ได้")
        self.write({"state": "progress", "started": self.env.now()})

    def _stop(self, state):
        if self.state != "progress":
            raise UserError("งานนี้ไม่ได้กำลังทำ")
        spent = (datetime.datetime.fromisoformat(self.env.now()) - datetime.datetime.fromisoformat(self.started)).total_seconds() / 60
        self.write({"state": state, "minutes": self.minutes + round(max(spent, 0), 2), "started": None})

    @action
    def action_pause(self):
        self._stop("pending")

    @action
    def action_finish(self):
        self._stop("done")

    @classmethod
    def views(cls):
        return {"list": ["production_id", "sequence", "name", "workcenter_id", "expected", "minutes", "state"], "search": ["name", "production_id", "workcenter_id"], "no_copy": True,
                "filters": [["รอทำ", [["state", "in", ["pending", "progress"]]]]], "groupby": ["workcenter_id", "state"], "measure": "expected",
                "kanban": {"title": "name", "fields": ["production_id", "workcenter_id", "expected"], "group": "state"},
                "form": {"title": "name", "status": "state", "status_values": ["pending", "progress", "done"], "buttons": [
                    {"name": "action_start", "label": "เริ่ม", "primary": 1, "when": [["state", "=", "pending"]]},
                    {"name": "action_finish", "label": "เสร็จ", "primary": 1, "when": [["state", "=", "progress"]]},
                    {"name": "action_pause", "label": "พัก", "when": [["state", "=", "progress"]]}],
                    "cols": [["production_id", "workcenter_id"], ["expected", "minutes", "started"]]}}


class ProductionWork(Model):
    _inherit = "mrp.production"
    workorder_ids = One2many("mrp.workorder", "production_id", "งานในศูนย์งาน", readonly=True, copy=False)

    @action
    def action_confirm(self):
        super().action_confirm()
        for o in self.bom_id.operation_ids:
            self.env["mrp.workorder"].create({"production_id": self.id, "sequence": o.sequence, "name": o.name, "workcenter_id": o.workcenter_id.id,
                                              "expected": o.minutes * self.quantity / self.bom_id.quantity})

    def _labour(self, made):
        """ขั้นตอนที่เสร็จแล้วทำครบทั้งใบ จึงแบ่งตามจำนวนที่ผลิต ขั้นที่ยังไม่เสร็จคิดเวลาจริงทั้งหมดเข้ารอบนี้ ไม่ได้จับเวลา = ใช้เวลาที่คาด"""
        part = made / self.quantity
        return super()._labour(made) + sum(((w.minutes * (part if w.state == "done" else 1)) or w.expected * part) / 60 * w.workcenter_id.cost_hour
                                           for w in self.workorder_ids)

    def _split(self, new):
        """ขั้นตอนที่ทำครบทั้งใบแล้วไม่ต้องทำซ้ำ ยกเวลาส่วนที่เหลือไปใบใหม่"""
        super()._split(new)
        todo = list(new.workorder_ids)
        for w in self.workorder_ids.filtered(lambda w: w.state == "done"):
            n = next((x for x in todo if (x.sequence, x.name, x.workcenter_id) == (w.sequence, w.name, w.workcenter_id)), None)
            if n:
                todo.remove(n)
                rest = round(w.minutes * new.quantity / (self.quantity + new.quantity), 2)
                n.write({"state": "done", "minutes": rest})
                w.write({"minutes": w.minutes - rest})

    @action
    def action_done(self):
        for w in self.workorder_ids:
            if w.state == "progress":
                w._stop("pending")
        super().action_done()
        if self.env.company.valuation == "perpetual":       # ค่าแรงที่เข้าต้นทุนสินค้า ออกจากค่าใช้จ่ายเข้างานระหว่างทำ ให้งานระหว่างทำเหลือศูนย์
            value = lambda ms: sum(money(m.qty_done * m.unit_cost) for m in ms)
            v, acc = money(value(self.move_ids.filtered(lambda m: m.finished)) - value(self.parts)), self.env["account.account"]
            if v:
                post_entry(self.env, self.env.today(), f"ค่าแรงและโสหุ้ย {self.name}", [(acc.by_tag("wip"), v), (acc.by_tag("absorbed"), -v)],
                           "การผลิต")
        self.workorder_ids.write({"state": "done"})

    @action
    def action_cancel(self):
        super().action_cancel()
        self.workorder_ids.filtered(lambda w: w.state != "done").write({"state": "cancel", "started": None})

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["tabs"].append({"label": "งานในศูนย์งาน", "field": "workorder_ids", "cols": ["sequence", "name", "workcenter_id", "expected", "minutes", "state"]})
        return v


def load_data(env):
    ensure_accounts(env, [("5190", "ค่าแรงและโสหุ้ยที่เข้าต้นทุนสินค้า", "expense", "absorbed")])


MENUS = [{"extend": "mrp", "items": [{"name": "งานในศูนย์งาน", "model": "mrp.workorder", "views": ["list", "kanban", "graph"]}, {"name": "ศูนย์งาน", "model": "mrp.workcenter"}]}]
