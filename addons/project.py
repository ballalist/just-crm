"""โครงการและงาน"""
import calendar
import datetime

from addons.base import day
from erp.orm import Boolean, Char, Date, Float, Integer, Many2one, Model, One2many, Selection, Text, UserError, action

MANIFEST = {"name": "โครงการ", "depends": ["base"]}
ACC = {"project": "crwd"}


class Project(Model):
    _name, _description, _order, _access = "project.project", "โครงการ", "name", ACC
    name = Char("ชื่อโครงการ", required=True)
    partner_id = Many2one("res.partner", "ลูกค้า")
    user_id = Many2one("res.users", "ผู้จัดการ", default=lambda e: e.uid, ondelete="set null")
    date_end = Date("กำหนดเสร็จ")
    task_count = Float("งานที่ยังไม่เสร็จ", compute=lambda p: p.env["project.task"].search_count(
        [("project_id", "=", p.id), ("stage_id.is_done", "=", False)]))
    active = Boolean("ใช้งาน", default=True)

    @action(access="r")
    def view_tasks(self):
        return {"type": "list", "model": "project.task", "name": self.name, "views": ["kanban", "list"],
                "domain": [["project_id", "=", self.id]], "defaults": {"project_id": self.id}}

    @classmethod
    def views(cls):
        return {"list": ["name", "partner_id", "user_id", "date_end", "task_count"],
                "kanban": {"title": "name", "fields": ["partner_id", "date_end", "task_count"]},
                "filters": [["เก็บเข้าคลังแล้ว", [["active", "=", False]]]],
                "form": {"title": "name", "smart": [{"name": "view_tasks", "label": "งานค้าง", "field": "task_count"}],
                         "cols": [["partner_id", "user_id"], ["date_end", "active"]]}}


class TaskStage(Model):
    _name, _description, _order, _access = "project.stage", "ขั้นตอนงาน", "sequence, id", ACC
    name = Char("ชื่อ", required=True)
    sequence = Integer("ลำดับ", default=10)
    is_done = Boolean("ถือว่าเสร็จ")

    @classmethod
    def views(cls):
        return {"list": ["sequence", "name", "is_done"], "form": {"title": "name", "cols": [["sequence"], ["is_done"]]}}


class Task(Model):
    _name, _description, _order = "project.task", "งาน", "priority desc, id"
    _access, _log = ACC, True
    name = Char("ชื่องาน", required=True)
    project_id = Many2one("project.project", "โครงการ", required=True, ondelete="cascade",
                          default=lambda e: e["project.project"].search([], limit=1))
    stage_id = Many2one("project.stage", "ขั้นตอน", required=True, track=True, default=lambda e: e["project.stage"].search([], limit=1))
    user_id = Many2one("res.users", "ผู้รับผิดชอบ", ondelete="set null", track=True)
    priority = Selection([("0", "ปกติ"), ("1", "ด่วน")], "ความสำคัญ", default="0")
    date_deadline = Date("กำหนดส่ง", track=True)
    hours = Float("ชั่วโมงที่ใช้")
    description = Text("รายละเอียด")
    parent_id = Many2one("project.task", "งานหลัก", ondelete="cascade")
    child_ids = One2many("project.task", "parent_id", "งานย่อย", copy=False)
    child_count = Float("งานย่อย", compute=lambda t: len(t.child_ids))
    child_open = Float("งานย่อยที่ยังไม่เสร็จ", compute=lambda t: len(t.child_ids.filtered(lambda c: not c.stage_id.is_done)))
    repeat = Selection([("day", "ทุกวัน"), ("week", "ทุกสัปดาห์"), ("month", "ทุกเดือน")], "ทำซ้ำ", help="เมื่อเสร็จจะสร้างงานรอบถัดไปให้")
    repeat_day = Integer(readonly=True)      # วันที่ตั้งต้นของงานรายเดือน ไม่ให้เลื่อนจาก 31 เป็น 28 ถาวร
    next_id = Many2one("project.task", "รอบถัดไป", readonly=True, copy=False, ondelete="set null")

    def _check(self):
        for t in self:
            seen, p = {t.id}, t.parent_id
            while p:
                if p.id in seen:
                    raise UserError("งานหลักวนกลับมาที่งานเดิม")
                seen.add(p.id)
                p = p.parent_id
            if t.parent_id and t.parent_id.project_id != t.project_id:
                raise UserError("งานย่อยต้องอยู่ในโครงการเดียวกับงานหลัก")

    def write(self, vals):
        res = super().write(vals)
        if "project_id" in vals:
            for t in self:
                t.child_ids.write({"project_id": t.project_id.id})
        if "stage_id" in vals:
            for t in self:
                if t.repeat and t.stage_id.is_done and not t.next_id:
                    t._next_round()
        return res

    def _next_round(self):
        d = datetime.date.fromisoformat(self.date_deadline or self.env.today())
        if self.repeat == "month":
            y, m = d.year + d.month // 12, d.month % 12 + 1
            last = calendar.monthrange(d.year, d.month)[1]
            keep = self.repeat_day if self.repeat_day > d.day == last else d.day      # ผู้ใช้เลื่อนวันเองให้ยึดวันใหม่
            d = d.replace(year=y, month=m, day=min(keep, calendar.monthrange(y, m)[1]))
        else:
            d += datetime.timedelta(days=7 if self.repeat == "week" else 1)
            keep = 0
        first = self.env["project.stage"].search([], limit=1)
        new = self.copy({"date_deadline": d.isoformat(), "stage_id": first.id, "hours": 0, "repeat_day": keep})
        self.write({"next_id": new.id})
        self.message_post(f"สร้างงานรอบถัดไป กำหนดส่ง {d.isoformat()}", kind="log")

    @action(access="r")
    def view_children(self):
        return {"type": "list", "model": "project.task", "name": f"งานย่อย {self.name}", "domain": [["parent_id", "=", self.id]],
                "defaults": {"parent_id": self.id, "project_id": self.project_id.id}}

    @classmethod
    def views(cls):
        return {"list": ["name", "project_id", "user_id", "date_deadline", "stage_id"], "search": ["name", "project_id"],
                "filters": [["ของฉัน", [["user_id", "=", "@uid"]]],
                            ["เลยกำหนด", [["date_deadline", "<", "@today"], ["stage_id.is_done", "=", False]]]],
                "groupby": ["project_id", "stage_id", "user_id"], "measure": "hours",
                "kanban": {"title": "name", "fields": ["project_id", "date_deadline", "user_id"], "group": "stage_id",
                           "drag": True, "quick": "name"},
                "form": {"title": "name", "status": "stage_id", "smart": [{"name": "view_children", "label": "งานย่อย", "field": "child_count"}],
                         "cols": [["project_id", "parent_id", "user_id", "priority"], ["date_deadline", "repeat", "hours", "child_open"]],
                         "tabs": [{"label": "รายละเอียด", "fields": ["description"]}]}}


def load_data(env):
    for i, (n, d) in enumerate([("ต้องทำ", 0), ("กำลังทำ", 0), ("รอตรวจ", 0), ("เสร็จแล้ว", 1)]):
        env["project.stage"].create({"name": n, "sequence": i, "is_done": d})


def load_demo(env):
    p = env["project.project"].create({"name": "ปรับปรุงร้านกาแฟดอยหมอก", "date_end": day(45),
                                       "partner_id": env["res.partner"].search([("name", "ilike", "ดอยหมอก")]).id})
    st = env["project.stage"].search([])
    for n, s, d in (("วัดพื้นที่หน้างาน", 3, -5), ("ออกแบบผังที่นั่ง", 1, 4), ("เลือกวัสดุโต๊ะ", 0, 9), ("นัดวันติดตั้ง", 0, 20)):
        env["project.task"].create({"name": n, "project_id": p.id, "stage_id": st[s].id, "date_deadline": day(d)})


MENUS = [{"id": "project", "name": "โครงการ", "icon": "check", "color": "#8a7a1f", "groups": ["project"], "sequence": 45,
          "items": [{"name": "งาน", "model": "project.task", "views": ["kanban", "list", "graph"]},
                    {"name": "โครงการ", "model": "project.project", "views": ["kanban", "list"]},
                    {"name": "ขั้นตอน", "model": "project.stage"}]}]
