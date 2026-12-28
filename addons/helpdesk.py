"""ศูนย์ช่วยเหลือ: รับเรื่องลูกค้า มอบหมาย กำหนดเวลาตอบ และตอบทางอีเมล"""
import datetime

from addons.base import CompanyDoc, add_sequences, day
from erp.orm import Boolean, Char, Date, Integer, Many2one, Model, Selection, Text, UserError, action

MANIFEST = {"name": "ศูนย์ช่วยเหลือ", "depends": ["base"]}
ACC = {"helpdesk": "crwd"}


class UserHelpdesk(Model):
    _inherit = "res.users"
    grp_helpdesk = Boolean("ศูนย์ช่วยเหลือ")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].append("grp_helpdesk")
        return v


class Stage(Model):
    _name, _description, _order, _access = "helpdesk.stage", "ขั้นตอนรับเรื่อง", "sequence, id", ACC
    name = Char("ชื่อ", required=True)
    sequence = Integer("ลำดับ", default=10)
    is_done = Boolean("ถือว่าปิดเรื่อง")

    def write(self, vals):
        res = super().write(vals)
        if "is_done" in vals:
            self.env.sudo()["helpdesk.ticket"].search([("stage_id", "in", self.ids)])._sync_done()
        return res

    @classmethod
    def views(cls):
        return {"list": ["sequence", "name", "is_done"], "form": {"title": "name", "cols": [["sequence"], ["is_done"]]}}


class Team(CompanyDoc):
    _name, _description, _order, _access = "helpdesk.team", "ทีม", "id", ACC
    name = Char("ชื่อ", required=True)
    days_normal = Integer("ปกติ: ปิดภายใน (วัน)", default=5)
    days_high = Integer("ด่วน: ปิดภายใน (วัน)", default=2)
    days_urgent = Integer("ด่วนมาก: ปิดภายใน (วัน)", default=0, help="0 = ภายในวันเดียวกัน")

    def _check(self):
        if not all(0 <= x <= 365 for x in (self.days_normal, self.days_high, self.days_urgent)):
            raise UserError("จำนวนวันต้องอยู่ระหว่าง 0 ถึง 365")

    @classmethod
    def views(cls):
        return {"list": ["name", "days_normal", "days_high", "days_urgent"], "form": {"title": "name", "cols": [["days_normal", "days_high"], ["days_urgent"]]}}


class CompanyHelpdesk(Model):
    _inherit = "res.company"

    def _setup(self):
        super()._setup()
        self.env["helpdesk.team"].create({"name": "บริการลูกค้า", "company_id": self.id})


class Ticket(CompanyDoc):
    _name, _description, _order, _access, _log = "helpdesk.ticket", "เรื่องแจ้ง", "priority desc, id desc", ACC, True
    _name_fields = ("name", "code", "email")
    code = Char("เลขที่", readonly=True, copy=False)
    name = Char("เรื่อง", required=True)
    partner_id = Many2one("res.partner", "ลูกค้า")
    email = Char("อีเมลผู้แจ้ง", help="เว้นว่าง = ใช้อีเมลของลูกค้า")
    team_id = Many2one("helpdesk.team", "ทีม", required=True, default=lambda e: e["helpdesk.team"].search([("company_id", "=", e.company.id)], limit=1))
    user_id = Many2one("res.users", "ผู้รับผิดชอบ", ondelete="set null", track=True)
    stage_id = Many2one("helpdesk.stage", "ขั้นตอน", required=True, track=True, copy=False, default=lambda e: e["helpdesk.stage"].search([], limit=1))
    priority = Selection([("0", "ปกติ"), ("1", "ด่วน"), ("2", "ด่วนมาก")], "ความสำคัญ", default="0", required=True, track=True)
    date = Date("วันที่แจ้ง", required=True, default=lambda e: e.today(), copy=False)
    deadline = Date("ต้องปิดภายใน", compute=lambda t: t._deadline(), depends=["date", "priority", "team_id.days_normal", "team_id.days_high", "team_id.days_urgent"])
    date_done = Date("ปิดเมื่อ", readonly=True, copy=False)
    on_time = Boolean("ปิดทันเวลา", compute=lambda t: bool(t.date_done) and t.date_done <= t.deadline, depends=["date_done", "deadline"])
    description = Text("รายละเอียด")
    reply = Text("ข้อความตอบลูกค้า", copy=False)
    solution = Text("วิธีแก้")

    def _deadline(self):
        n = getattr(self.team_id, {"1": "days_high", "2": "days_urgent"}.get(self.priority, "days_normal"))
        try:
            return (datetime.date.fromisoformat(self.date) + datetime.timedelta(days=n)).isoformat()
        except OverflowError:
            raise UserError("วันที่แจ้งไกลเกินไป")

    def _display(self):
        return f"{self.code} {self.name}".strip()

    def create(self, vals):
        rec = super().create(vals)
        rec.write({"code": self.env["ir.sequence"].next("TK", rec.date)})
        return rec

    def write(self, vals):
        res = super().write(vals)
        self._sync_done()
        return res

    def _sync_done(self):
        """วันที่ปิดตามขั้นตอนปัจจุบัน เรียกเมื่อสร้าง ย้ายขั้นตอน หรือเปลี่ยนความหมายของขั้นตอน"""
        for r in self:
            if r.stage_id.is_done and not r.date_done:
                super(Ticket, r).write({"date_done": self.env.today()})
            elif r.date_done and not r.stage_id.is_done:
                super(Ticket, r).write({"date_done": None})

    @action
    def action_take(self):
        self.write({"user_id": self.env.uid})

    @action
    def action_reply(self):
        if not self.reply.strip():
            raise UserError("กรุณาพิมพ์ข้อความตอบลูกค้าในแท็บ “ตอบลูกค้า”")
        self.env["mail.outbox"].queue(self, self.email or self.partner_id.email, f"[{self.code}] {self.name}",
                                      f"เรียน {self.partner_id.name or 'ผู้แจ้ง'}\n\n{self.reply}\n\n{self.env.company.name}")
        self.message_post(f"ตอบลูกค้า:\n{self.reply}")
        self.write({"reply": None, "user_id": self.user_id.id or self.env.uid})

    @classmethod
    def views(cls):
        opened = ["stage_id.is_done", "=", False]
        return {"list": ["code", "name", "partner_id", "user_id", "priority", "deadline", "stage_id"], "search": ["code", "name", "partner_id", "email"],
                "filters": [["ยังไม่ปิด", [opened]], ["ของฉัน", [["user_id", "=", "@uid"]]], ["ยังไม่มีผู้รับ", [["user_id", "=", None], opened]],
                            ["เลยกำหนด", [["deadline", "<", "@today"], opened]]],
                "groupby": ["stage_id", "user_id", "team_id", "partner_id", "on_time", "date:month"], "calendar": {"start": "deadline"},
                "kanban": {"title": "name", "fields": ["partner_id", "deadline", "user_id"], "group": "stage_id", "drag": True},
                "form": {"title": "name", "status": "stage_id", "buttons": [
                    {"name": "action_take", "label": "รับเรื่องนี้", "primary": 1, "when": [["user_id", "=", None]]},
                    {"name": "action_reply", "label": "ส่งคำตอบทางอีเมล", "when": [["reply", "!=", ""]]}],
                    "cols": [["code", "partner_id", "email", "team_id", "user_id"], ["priority", "date", "deadline", "date_done"]],
                    "tabs": [{"label": "รายละเอียด", "fields": ["description", "solution"]}, {"label": "ตอบลูกค้า", "fields": ["reply"]}]}}


def load_data(env):
    add_sequences(env, [("TK", "เรื่องแจ้ง", "TK/{year}/", 5)])
    for i, (n, d) in enumerate([("ใหม่", 0), ("กำลังดำเนินการ", 0), ("รอลูกค้า", 0), ("ปิดแล้ว", 1)]):
        env["helpdesk.stage"].create({"name": n, "sequence": i, "is_done": d})
    for c in env["res.company"].search([]):
        env["helpdesk.team"].create({"name": "บริการลูกค้า", "company_id": c.id})


def load_demo(env):
    P = env["res.partner"].search([("customer", "=", True)], "id")
    for i, (n, pr, d) in enumerate((("เก้าอี้โยกไปมา", "1", -1), ("ขอใบกำกับภาษีใหม่", "0", -2), ("สอบถามการรับประกัน", "0", 0))):
        env["helpdesk.ticket"].create({"name": n, "partner_id": P[i].id, "priority": pr, "date": day(d)})


MENUS = [{"id": "helpdesk", "name": "ศูนย์ช่วยเหลือ", "icon": "chat", "color": "#356f8c", "groups": ["helpdesk"], "sequence": 25,
          "items": [{"name": "เรื่องแจ้ง", "model": "helpdesk.ticket", "views": ["kanban", "list", "calendar", "graph"]},
                    {"name": "ทีม", "model": "helpdesk.team"}, {"name": "ขั้นตอน", "model": "helpdesk.stage"}]}]
