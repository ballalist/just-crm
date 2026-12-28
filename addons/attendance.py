"""ลงเวลาทำงาน: กดเข้า/ออกจากหน้าแรก ขอโอที และหัวหน้าอนุมัติ"""
import datetime

from erp.orm import Boolean, Char, Date, Datetime, Float, Many2one, Model, Selection, UserError, action

MANIFEST = {"name": "ลงเวลา", "depends": ["hr"]}


class Attendance(Model):
    _name, _description, _order = "hr.attendance", "ลงเวลา", "check_in desc, id desc"
    _access, _log, _rec_name = {"*": "rw", "hr": "crwd"}, True, "id"
    employee_id = Many2one("hr.employee", "พนักงาน", required=True, default=lambda e: e["hr.employee"].mine())
    check_in = Datetime("เข้า", required=True, default=lambda e: e.now(), track=True)
    check_out = Datetime("ออก", track=True)
    date = Date("วันที่", compute=lambda a: a.check_in[:10], depends=["check_in"])
    hours = Float("ชั่วโมง", compute=lambda a: a._hours(), depends=["check_in", "check_out"])
    ot_hours = Float("ขอโอที (ชั่วโมง)", track=True, help="ไม่รวมอยู่ในเงินเดือนจนกว่าจะอนุมัติ")
    ot_state = Selection([("none", "ไม่มี"), ("wait", "รออนุมัติ"), ("approved", "อนุมัติ"), ("refused", "ไม่อนุมัติ")], "โอที",
                         default="none", readonly=True, track=True, copy=False)
    note = Char("หมายเหตุ")
    can_decide = Boolean(compute=lambda a: a.ot_state == "wait" and a._may_decide())

    def _display(self):
        return f"{self.employee_id.name} {self.check_in[:16]}"

    def _hours(self):
        if not self.check_out:
            return 0
        a, b = (datetime.datetime.fromisoformat(x) for x in (self.check_in, self.check_out))
        return round((b - a).total_seconds() / 3600, 2)

    def _may_decide(self):
        return (self.env.has_group("hr") and self.employee_id.user_id.id != self.env.uid) or self.env.has_group("admin") or self.employee_id._under_me()

    def _rule(self):
        return [] if self.env.has_group("hr") else [
            "|", ("employee_id.user_id", "=", self.env.uid), ("employee_id.department_id.manager_id.user_id", "=", self.env.uid)]

    def _locked(self):
        return "รายการนี้ส่งขอโอทีแล้ว แก้ไขไม่ได้" if self.ot_state != "none" else None

    def _readonly_fields(self):
        """พนักงานแก้เวลาของตัวเองไม่ได้ ต้องให้ฝ่ายบุคคลแก้"""
        return set() if self.env.has_group("hr") else {"employee_id", "check_in", "check_out"}

    def _check(self):
        if self.check_out and not 0 < self.hours <= 24:
            raise UserError("เวลาออกต้องหลังเวลาเข้า และไม่เกิน 24 ชั่วโมง")
        if not 0 <= self.ot_hours <= 24 or (self.check_out and self.ot_hours > self.hours):
            raise UserError("โอทีต้องไม่ติดลบและไม่เกินชั่วโมงที่ทำงาน")
        far = "9999"
        if self.env["hr.attendance"].sudo().search_count([
                ("id", "!=", self.id), ("employee_id", "=", self.employee_id.id), ("check_in", "<", self.check_out or far),
                "|", ("check_out", "=", None), ("check_out", ">", self.check_in)]):
            raise UserError("ช่วงเวลานี้ซ้อนกับรายการอื่นของพนักงานคนเดียวกัน")

    def _open(self):
        return self.search([("employee_id", "=", self.env["hr.employee"].mine().id), ("check_out", "=", None)], limit=1)

    @action(access="r")
    def status(self):
        """สถานะปุ่มลงเวลาในหน้าแรก: None = ไม่มีข้อมูลพนักงาน"""
        if not self.env["hr.employee"].mine():
            return None
        return {"since": self._open().check_in}

    @action(access="r")
    def punch(self):
        me = self.env["hr.employee"].mine()
        if not me:
            raise UserError("บัญชีของคุณยังไม่ผูกกับพนักงาน ให้ผู้ดูแลระบบเลือกบัญชีผู้ใช้ในหน้าพนักงาน")
        now, a = self.env.now(), self._open()
        if not a:
            self.create({"employee_id": me.id, "check_in": now})
        elif (datetime.datetime.fromisoformat(now) - datetime.datetime.fromisoformat(a.check_in)).total_seconds() < 60:
            raise UserError("เพิ่งลงเวลาเข้า กรุณารอสักครู่")
        elif (datetime.datetime.fromisoformat(now) - datetime.datetime.fromisoformat(a.check_in)).days:
            raise UserError(f"ยังไม่ได้ลงเวลาออกของ {a.check_in[:16]} ให้ฝ่ายบุคคลแก้เวลาก่อน")
        else:
            a.write({"check_out": now})
        return self.status()

    @action
    def action_request(self):
        if self.ot_state != "none":
            raise UserError("ขอโอทีไปแล้ว")
        if not self.check_out or self.ot_hours <= 0:
            raise UserError("ต้องลงเวลาออก และกรอกชั่วโมงโอทีก่อน")
        self.write({"ot_state": "wait"})

    def _decide(self, state):
        if self.ot_state != "wait":
            raise UserError("รายการนี้ไม่ได้รออนุมัติ")
        if not self._may_decide():
            raise UserError("เฉพาะหัวหน้าแผนกหรือฝ่ายบุคคลอนุมัติได้ และอนุมัติของตัวเองไม่ได้")
        self.write({"ot_state": state})

    @action
    def action_approve(self):
        self._decide("approved")

    @action
    def action_refuse(self):
        self._decide("refused")

    @classmethod
    def views(cls):
        return {"list": ["employee_id", "check_in", "check_out", "hours", "ot_hours", "ot_state"], "search": ["employee_id"], "no_copy": True,
                "filters": [["รออนุมัติโอที", [["ot_state", "=", "wait"]]], ["วันนี้", [["date", "=", "@today"]]]],
                "groupby": ["employee_id", "date:month"], "measure": "hours", "calendar": {"start": "date"},
                "form": {"title": "display_name", "buttons": [
                    {"name": "action_request", "label": "ขอโอที", "primary": 1, "when": [["ot_state", "=", "none"], ["ot_hours", ">", 0]]},
                    {"name": "action_approve", "label": "อนุมัติโอที", "primary": 1, "when": [["can_decide", "=", True]]},
                    {"name": "action_refuse", "label": "ไม่อนุมัติ", "when": [["can_decide", "=", True]]}],
                    "cols": [["employee_id", "check_in", "check_out", "hours"], ["ot_hours", "ot_state", "note"]]}}


MENUS = [{"extend": "hr", "items": [{"name": "ลงเวลา", "model": "hr.attendance", "views": ["list", "calendar", "graph"]}]}]
