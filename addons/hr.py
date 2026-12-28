"""บุคคล: พนักงาน แผนก และการลา พนักงานทั่วไปเห็นเฉพาะใบลาของตัวเอง"""
import datetime

from erp.orm import (Boolean, Char, Date, Float, Many2one, Model, Selection, UserError, action)

MANIFEST = {"name": "บุคคล", "depends": ["base"]}


def weekdays(a, b):
    """จำนวนวันจันทร์ถึงศุกร์ในช่วง (รับ date สองตัว)"""
    return sum((a + datetime.timedelta(days=i)).weekday() < 5 for i in range((b - a).days + 1))


class Department(Model):
    _name, _description, _order, _access = "hr.department", "แผนก", "name", {"hr": "crwd"}
    name = Char("ชื่อ", required=True, unique=True)
    manager_id = Many2one("hr.employee", "หัวหน้าแผนก", ondelete="set null", help="อนุมัติการลาของคนในแผนก")

    @classmethod
    def views(cls):
        return {"list": ["name", "manager_id"], "form": {"title": "name", "cols": [["manager_id"], []]}}


class CompanyLeave(Model):
    _inherit = "res.company"
    leave_steps = Selection([("one", "ขั้นเดียว (หัวหน้าหรือฝ่ายบุคคล)"), ("two", "สองขั้น (หัวหน้า แล้วฝ่ายบุคคล)")], "การอนุมัติลา",
                            default="one", required=True)

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][0].append("leave_steps")
        return v


class Employee(Model):
    _name, _description, _order, _access, _log = "hr.employee", "พนักงาน", "name", {"hr": "crwd"}, True
    name = Char("ชื่อ", required=True)
    job = Char("ตำแหน่ง")
    department_id = Many2one("hr.department", "แผนก")
    user_id = Many2one("res.users", "บัญชีผู้ใช้", ondelete="set null", unique=True, copy=False, track=True, help="ผู้ดูแลระบบเท่านั้นที่เปลี่ยนได้ เพราะกำหนดว่าใครเห็นสลิปและอนุมัติของใคร")
    phone = Char("โทรศัพท์")
    email = Char("อีเมล")
    date_start = Date("วันเริ่มงาน")
    active = Boolean("ใช้งาน", default=True)

    def create(self, vals):
        if vals.get("user_id") and not self.env.has_group("admin"):
            raise UserError("เฉพาะผู้ดูแลระบบผูกบัญชีผู้ใช้กับพนักงานได้")
        return super().create(vals)

    def _readonly_fields(self):
        return super()._readonly_fields() | (set() if self.env.has_group("admin") else {"user_id"})

    def mine(self):
        """พนักงานของผู้ใช้ปัจจุบัน"""
        return self.env.sudo()["hr.employee"].search([("user_id", "=", self.env.uid)], limit=1)

    def _under_me(self):
        """ผู้ใช้ปัจจุบันเป็นหัวหน้าแผนกของพนักงานคนนี้ (หัวหน้าอนุมัติของตัวเองไม่ได้)"""
        boss = self.department_id.manager_id.user_id
        return bool(boss) and boss.id == self.env.uid and self.user_id != boss

    @classmethod
    def views(cls):
        return {"list": ["name", "job", "department_id", "phone", "email"], "search": ["name", "job", "department_id"],
                "groupby": ["department_id"], "filters": [["พ้นสภาพ", [["active", "=", False]]]],
                "kanban": {"title": "name", "fields": ["job", "department_id", "phone"]},
                "form": {"title": "name", "cols": [["job", "department_id", "user_id"],
                                                   ["phone", "email", "date_start", "active"]]}}


class Leave(Model):
    _name, _description, _order = "hr.leave", "การลา", "date_from desc, id desc"
    _access, _log, _rec_name = {"*": "crwd"}, True, "id"
    employee_id = Many2one("hr.employee", "พนักงาน", required=True,
                           default=lambda e: e["hr.employee"].mine())
    type = Selection([("annual", "ลาพักร้อน"), ("sick", "ลาป่วย"), ("personal", "ลากิจ"), ("unpaid", "ลาไม่รับค่าจ้าง")],
                     "ประเภท", required=True, default="annual")
    date_from = Date("ตั้งแต่", required=True, default=lambda e: e.today())
    date_to = Date("ถึง", required=True, default=lambda e: e.today())
    days = Float("จำนวนวัน (จ–ศ)", compute=lambda l: l._days(), depends=["date_from", "date_to"])
    reason = Char("เหตุผล")
    state = Selection([("draft", "ร่าง"), ("wait", "รออนุมัติ"), ("wait2", "รอฝ่ายบุคคล"), ("approved", "อนุมัติ"), ("refused", "ไม่อนุมัติ")],
                      "สถานะ", default="draft", readonly=True, track=True, copy=False)

    can_decide = Boolean(compute=lambda l: l._may_decide())

    def _is_manager(self):
        return self.employee_id._under_me()

    def _may_decide(self):
        """ขั้นแรก: หัวหน้าหรือฝ่ายบุคคล ขั้นสอง: ฝ่ายบุคคลเท่านั้น"""
        hr = self.env.has_group("hr")
        return (self.state == "wait" and (hr or self._is_manager())) or (self.state == "wait2" and hr)

    def _display(self):
        return f"{self.employee_id.name} – {dict(type(self).type.options)[self.type]}"

    def _rule(self):
        return [] if self.env.has_group("hr") else [
            "|", ("employee_id.user_id", "=", self.env.uid), ("employee_id.department_id.manager_id.user_id", "=", self.env.uid)]

    def _locked(self):
        return None if self.state == "draft" else "ใบลานี้ส่งขออนุมัติแล้ว แก้ไขไม่ได้"

    def _days(self):
        return weekdays(*(datetime.date.fromisoformat(d) for d in (self.date_from, self.date_to)))

    def _check(self):
        for l in self:
            if l.date_to < l.date_from:
                raise UserError("วันสิ้นสุดต้องไม่ก่อนวันเริ่ม")
            if (datetime.date.fromisoformat(l.date_to) - datetime.date.fromisoformat(l.date_from)).days > 366:
                raise UserError("ช่วงลายาวเกิน 1 ปี")
            if l.env["hr.leave"].sudo().search_count([
                    ("id", "!=", l.id), ("employee_id", "=", l.employee_id.id), ("state", "!=", "refused"),
                    ("date_from", "<=", l.date_to), ("date_to", ">=", l.date_from)]):
                raise UserError("ช่วงวันนี้ซ้อนกับใบลาอื่น")

    @action
    def action_submit(self):
        if self.state != "draft":
            raise UserError("ส่งไปแล้ว")
        if self.days <= 0:
            raise UserError("ช่วงที่เลือกไม่มีวันทำงาน")
        self.write({"state": "wait"})

    def _decide(self, state):
        if self.state not in ("wait", "wait2"):
            raise UserError("ใบนี้ไม่ได้รออนุมัติ")
        if not self._may_decide():
            raise UserError("เฉพาะหัวหน้าแผนกหรือฝ่ายบุคคลอนุมัติได้")
        self.write({"state": state})

    @action
    def action_approve(self):
        two = self.env.company.leave_steps == "two" and self.state == "wait"
        self._decide("wait2" if two else "approved")

    @action
    def action_refuse(self):
        self._decide("refused")

    @classmethod
    def views(cls):
        return {"list": ["employee_id", "type", "date_from", "date_to", "days", "state"], "search": ["reason"],
                "filters": [["รออนุมัติ", [["state", "in", ["wait", "wait2"]]]]], "groupby": ["employee_id", "type", "state"], "measure": "days",
                "calendar": {"start": "date_from", "stop": "date_to"},
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "wait", "approved"],
                         "buttons": [{"name": "action_submit", "label": "ส่งขออนุมัติ", "primary": 1, "when": [["state", "=", "draft"]]},
                                     {"name": "action_approve", "label": "อนุมัติ", "primary": 1, "when": [["can_decide", "=", True]]},
                                     {"name": "action_refuse", "label": "ไม่อนุมัติ", "when": [["can_decide", "=", True]]}],
                         "cols": [["employee_id", "type", "reason"], ["date_from", "date_to", "days"]]}}


def load_demo(env):
    d = {n: env["hr.department"].create({"name": n}).id for n in ("ขาย", "คลังสินค้า", "บัญชี")}
    E = env["hr.employee"]
    s = E.create({"name": "พนักงานขาย (สาธิต)", "job": "ผู้แทนขาย", "department_id": d["ขาย"],
                  "user_id": env["res.users"].search([("login", "=", "sales")]).id})
    E.create({"name": "พนักงานคลัง (สาธิต)", "job": "เจ้าหน้าที่คลัง", "department_id": d["คลังสินค้า"]})
    E.create({"name": "พนักงานบัญชี (สาธิต)", "job": "นักบัญชี", "department_id": d["บัญชี"]})
    t = datetime.date.today()
    mon = t + datetime.timedelta(days=14 - t.weekday())
    env["hr.leave"].create({"employee_id": s.id, "date_from": mon.isoformat(), "reason": "ธุระครอบครัว",
                            "date_to": (mon + datetime.timedelta(days=1)).isoformat()}).action_submit()


MENUS = [{"id": "hr", "name": "บุคคล", "icon": "badge", "color": "#a14d83", "groups": ["*"], "sequence": 50,
          "items": [{"name": "พนักงาน", "model": "hr.employee", "views": ["kanban", "list"]},
                    {"name": "การลา", "model": "hr.leave", "views": ["list", "calendar", "graph"]}, {"name": "แผนก", "model": "hr.department"}]}]
