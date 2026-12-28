"""บันทึกเวลาทำงานในโครงการ และวางบิลลูกค้าตามชั่วโมง"""
from erp.orm import Boolean, Char, Date, Float, Many2one, Model, Money, One2many, UserError, action

MANIFEST = {"name": "บันทึกเวลาโครงการ", "depends": ["project", "sale"]}
ACC = {"project": "crwd", "account": "r"}


class Timesheet(Model):
    _name, _description, _order, _access = "project.timesheet", "บันทึกเวลา", "date desc, id desc", ACC
    project_id = Many2one("project.project", "โครงการ", required=True, ondelete="restrict", default=lambda e: e["project.project"].search([], limit=1))
    task_id = Many2one("project.task", "งาน", ondelete="set null")
    user_id = Many2one("res.users", "ผู้ทำงาน", required=True, default=lambda e: e.uid)
    date = Date("วันที่", required=True, default=lambda e: e.today())
    name = Char("ทำอะไร", required=True)
    hours = Float("ชั่วโมง", required=True)
    billable = Boolean("เก็บเงินลูกค้า", default=True)
    invoice_line_id = Many2one("account.invoice.line", readonly=True, copy=False, ondelete="set null")
    billed = Boolean("วางบิลแล้ว", compute=lambda t: bool(t.invoice_line_id) and t.invoice_line_id.move_id._still_billed(),
                     depends=["invoice_line_id.move_id.state", "invoice_line_id.move_id.refund_ids.state"])

    def _locked(self):
        return "เวลานี้วางบิลแล้ว แก้ไขไม่ได้" if self.billed else None

    def _check(self):
        if not 0 < self.hours <= 24:
            raise UserError("ชั่วโมงต้องมากกว่า 0 และไม่เกิน 24")
        if self.task_id and self.task_id.project_id != self.project_id:
            raise UserError("งานที่เลือกไม่ได้อยู่ในโครงการนี้")

    @classmethod
    def views(cls):
        return {"list": ["date", "user_id", "project_id", "task_id", "name", "hours", "billable", "billed"], "search": ["name", "project_id", "task_id", "user_id"],
                "filters": [["ของฉัน", [["user_id", "=", "@uid"]]], ["รอวางบิล", [["billable", "=", True], ["billed", "=", False]]]],
                "groupby": ["project_id", "user_id", "date:month"], "measure": "hours", "calendar": {"start": "date"},
                "form": {"title": "name", "cols": [["project_id", "task_id", "user_id"], ["date", "hours", "billable", "billed"]]}}


class ProjectBilling(Model):
    _inherit = "project.project"
    rate_hour = Money("ค่าบริการต่อชั่วโมง")
    product_id = Many2one("product.product", "บริการที่ใช้วางบิล", domain=[["type", "=", "service"]], default=lambda e: e["product.product"].search([("type", "=", "service")], "id", 1))
    timesheet_ids = One2many("project.timesheet", "project_id", copy=False)
    hours_total = Float("ชั่วโมงรวม", compute=lambda p: sum(t.hours for t in p.timesheet_ids), depends=["timesheet_ids.hours"])
    hours_open = Float("ชั่วโมงรอวางบิล", compute=lambda p: sum(t.hours for t in p.timesheet_ids if t.billable and not t.billed),
                       depends=["timesheet_ids.hours", "timesheet_ids.billable", "timesheet_ids.billed"])

    def _check(self):
        super()._check()
        if self.rate_hour < 0:
            raise UserError("ค่าบริการติดลบไม่ได้")

    @action(access="r")
    def view_timesheets(self):
        return {"type": "list", "model": "project.timesheet", "name": f"เวลา {self.name}", "domain": [["project_id", "=", self.id]], "defaults": {"project_id": self.id}}

    @action
    def action_bill_hours(self):
        """สร้างใบแจ้งหนี้ร่างจากเวลาที่ยังไม่วางบิล รวมบรรทัดตามผู้ทำงาน"""
        if not self.partner_id or self.rate_hour <= 0 or not self.product_id:
            raise UserError("กรุณากำหนดลูกค้า ค่าบริการต่อชั่วโมง และบริการที่ใช้วางบิลของโครงการ")
        by = {}
        for t in self.timesheet_ids:
            if t.billable and not t.billed:
                by.setdefault(t.user_id, []).append(t)
        if not by:
            raise UserError("ไม่มีเวลาที่รอวางบิล")
        M, p = self.env["account.move"], self.product_id
        vals = {"move_type": "out_invoice", "partner_id": self.partner_id.id, "origin": self.name, "date": self.env.today()}
        m = M.create({**vals, **M._onchange(vals, "partner_id")})
        for u, ts in by.items():
            days = sorted(t.date for t in ts)
            l = self.env["account.invoice.line"].create({
                "move_id": m.id, "product_id": p.id, "tax_id": p.sale_tax_id.id, "quantity": sum(t.hours for t in ts), "price_unit": self.rate_hour,
                "name": f"{p.name} {self.name} โดย {u.name} ({days[0]} ถึง {days[-1]})"})
            for t in ts:
                t.invoice_line_id.move_id.write({"replaced": True})
                t.write({"invoice_line_id": l.id})
        if self.env.as_user()["account.move"]._can("r"):
            return {"type": "form", "model": "account.move", "id": m.id}

    @classmethod
    def views(cls):
        v = super().views()
        f = v["form"]
        f["cols"][0] += ["rate_hour", "product_id"]
        f["cols"][1] += ["hours_total", "hours_open"]
        f["smart"].append({"name": "view_timesheets", "label": "ชั่วโมง", "field": "hours_total"})
        f["buttons"] = [{"name": "action_bill_hours", "label": "วางบิลตามเวลา", "primary": 1, "when": [["hours_open", ">", 0]]}]
        return v


class TaskTime(Model):
    _inherit = "project.task"
    timesheet_ids = One2many("project.timesheet", "task_id", copy=False)
    hours_logged = Float("ชั่วโมงที่บันทึก", compute=lambda t: sum(x.hours for x in t.timesheet_ids), depends=["timesheet_ids.hours"])

    def _check(self):
        super()._check()
        if any(x.project_id != self.project_id for x in self.timesheet_ids):
            raise UserError("งานนี้มีเวลาที่บันทึกไว้กับโครงการเดิม ย้ายโครงการไม่ได้")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].append("hours_logged")
        v["form"]["tabs"].append({"label": "เวลา", "field": "timesheet_ids", "cols": ["date", "user_id", "name", "hours", "billable", "billed"]})
        return v


MENUS = [{"extend": "project", "items": [{"name": "บันทึกเวลา", "model": "project.timesheet", "views": ["list", "calendar", "graph"]}]}]
