"""สรรหาพนักงาน: ตำแหน่งที่เปิดรับ ผู้สมัคร และรับเข้าเป็นพนักงาน"""
from addons.base import day
from erp.orm import Boolean, Char, Date, Float, Integer, Many2one, Model, Money, Selection, Text, UserError, action

MANIFEST = {"name": "สรรหาพนักงาน", "depends": ["hr"]}
ACC = {"hr": "crwd"}


class Job(Model):
    _name, _description, _order, _access = "hr.job", "ตำแหน่งที่เปิดรับ", "name", ACC
    name = Char("ตำแหน่ง", required=True)
    department_id = Many2one("hr.department", "แผนก", ondelete="set null")
    openings = Integer("รับกี่คน", default=1)
    hired = Float("รับแล้ว", compute=lambda j: j.env["hr.applicant"].search_count([("job_id", "=", j.id), ("employee_id", "!=", None), ("active", "in", [True, False])]))
    waiting = Float("กำลังพิจารณา", compute=lambda j: j.env["hr.applicant"].search_count([("job_id", "=", j.id), ("employee_id", "=", None)]))
    description = Text("รายละเอียดงาน")
    active = Boolean("เปิดรับ", default=True)

    def _check(self):
        if self.openings < 0:
            raise UserError("จำนวนที่รับติดลบไม่ได้")

    @action(access="r")
    def view_applicants(self):
        return {"type": "list", "model": "hr.applicant", "name": self.name, "views": ["kanban", "list"], "domain": [["job_id", "=", self.id]], "defaults": {"job_id": self.id}}

    @classmethod
    def views(cls):
        return {"list": ["name", "department_id", "openings", "hired", "waiting"], "filters": [["ปิดรับแล้ว", [["active", "=", False]]]],
                "form": {"title": "name", "smart": [{"name": "view_applicants", "label": "ผู้สมัคร", "field": "waiting"}],
                         "cols": [["department_id", "openings"], ["hired", "active"]], "tabs": [{"label": "รายละเอียด", "fields": ["description"]}]}}


class Stage(Model):
    _name, _description, _order, _access = "hr.applicant.stage", "ขั้นตอนสมัคร", "sequence, id", ACC
    name = Char("ชื่อ", required=True)
    sequence = Integer("ลำดับ", default=10)
    is_hired = Boolean("รับเข้าทำงาน")

    @classmethod
    def views(cls):
        return {"list": ["sequence", "name", "is_hired"], "form": {"title": "name", "cols": [["sequence"], ["is_hired"]]}}


class Applicant(Model):
    _name, _description, _order, _access, _log = "hr.applicant", "ผู้สมัคร", "priority desc, id desc", ACC, True
    _name_fields = ("name", "email", "phone")
    name = Char("ชื่อ", required=True)
    job_id = Many2one("hr.job", "ตำแหน่ง", required=True)
    email = Char("อีเมล")
    phone = Char("โทรศัพท์")
    source = Char("รู้จักงานจาก")
    stage_id = Many2one("hr.applicant.stage", "ขั้นตอน", required=True, track=True, copy=False, default=lambda e: e["hr.applicant.stage"].search([], limit=1))
    priority = Selection([("0", "ปกติ"), ("1", "น่าสนใจ"), ("2", "โดดเด่น")], "ประเมิน", default="0")
    user_id = Many2one("res.users", "ผู้ดูแล", default=lambda e: e.uid, ondelete="set null")
    date_interview = Date("นัดสัมภาษณ์", track=True)
    salary = Money("เงินเดือนที่ขอ")
    note = Text("บันทึก")
    employee_id = Many2one("hr.employee", "พนักงาน", readonly=True, copy=False, ondelete="set null")
    active = Boolean("กำลังพิจารณา", default=True, readonly=True, copy=False)

    @action
    def action_hire(self):
        if self.employee_id:
            raise UserError("รับเข้าทำงานไปแล้ว")
        e = self.env["hr.employee"].create({"name": self.name, "job": self.job_id.name, "department_id": self.job_id.department_id.id,
                                            "email": self.email, "phone": self.phone, "date_start": self.env.today()})
        s = self.env["hr.applicant.stage"].search([("is_hired", "=", True)], limit=1)
        self.write({"employee_id": e.id, "active": True, **({"stage_id": s.id} if s else {})})
        return {"type": "form", "model": "hr.employee", "id": e.id}

    @action
    def action_refuse(self):
        if self.employee_id:
            raise UserError("รับเข้าทำงานไปแล้ว")
        self.write({"active": False})
        self.message_post("ไม่ผ่านการพิจารณา", kind="log")

    @action
    def action_restore(self):
        self.write({"active": True})

    @classmethod
    def views(cls):
        wait = [["active", "=", True], ["employee_id", "=", None]]
        return {"list": ["name", "job_id", "phone", "email", "stage_id", "date_interview"], "search": ["name", "job_id", "email", "phone"],
                "filters": [["ไม่ผ่าน", [["active", "=", False]]]], "groupby": ["job_id", "stage_id", "source"], "calendar": {"start": "date_interview"},
                "kanban": {"title": "name", "fields": ["job_id", "phone", "date_interview"], "group": "stage_id", "drag": True},
                "form": {"title": "name", "status": "stage_id", "buttons": [
                    {"name": "action_hire", "label": "รับเข้าทำงาน", "primary": 1, "confirm": "สร้างข้อมูลพนักงานจากผู้สมัครนี้?", "when": wait},
                    {"name": "action_refuse", "label": "ไม่ผ่าน", "when": wait}, {"name": "action_restore", "label": "นำกลับมา", "when": [["active", "=", False]]}],
                    "cols": [["job_id", "email", "phone", "source", "salary"], ["priority", "user_id", "date_interview", ["employee_id", [["employee_id", "!=", None]]]]],
                    "tabs": [{"label": "บันทึก", "fields": ["note"]}]}}


def load_data(env):
    for i, (n, h) in enumerate([("สมัครใหม่", 0), ("คัดเลือกเบื้องต้น", 0), ("สัมภาษณ์", 0), ("เสนองาน", 0), ("รับเข้าทำงาน", 1)]):
        env["hr.applicant.stage"].create({"name": n, "sequence": i, "is_hired": h})


def load_demo(env):
    j = env["hr.job"].create({"name": "เจ้าหน้าที่คลังสินค้า", "department_id": env["hr.department"].search([("name", "=", "คลังสินค้า")]).id})
    env["hr.applicant"].create({"name": "ผู้สมัคร (สาธิต)", "job_id": j.id, "date_interview": day(3)})


MENUS = [{"extend": "hr", "items": [{"name": "ผู้สมัคร", "model": "hr.applicant", "views": ["kanban", "list", "calendar", "graph"]}, {"name": "ตำแหน่งงาน", "model": "hr.job"},
                                    {"name": "ขั้นตอนสมัคร", "model": "hr.applicant.stage"}]}]
