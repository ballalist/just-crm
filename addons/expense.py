"""เบิกค่าใช้จ่าย: พนักงานยื่น → หัวหน้าหรือฝ่ายบุคคลอนุมัติ → บัญชีลงรายการและจ่ายคืน"""
from addons.account import ensure_accounts, post_entry, undo_entry
from addons.base import CompanyDoc, add_sequences
from erp.orm import Boolean, Char, Date, Many2one, Model, Money, One2many, Selection, Text, UserError, action

MANIFEST = {"name": "เบิกค่าใช้จ่าย", "depends": ["hr", "finance"]}
ACC = {"*": "crwd"}


class Category(Model):
    _name, _description, _order, _access = "expense.category", "ประเภทค่าใช้จ่าย", "name", {"*": "r", "account": "crwd"}
    name = Char("ชื่อ", required=True, unique=True)
    account_id = Many2one("account.account", "ลงบัญชีที่", required=True, domain=[["type", "=", "expense"]])
    active = Boolean("ใช้งาน", default=True)

    @classmethod
    def views(cls):
        return {"list": ["name", "account_id"], "filters": [["ปิดใช้งาน", [["active", "=", False]]]],
                "form": {"title": "name", "cols": [["account_id"], ["active"]]}}


class EmployeeForAccount(Model):
    _inherit = "hr.employee"
    _access = {"account": "r"}


class Claim(CompanyDoc):
    _name, _description, _order, _access, _log = "expense.claim", "ใบเบิกค่าใช้จ่าย", "id desc", ACC, True
    _name_fields = ("name", "title")
    name = Char("เลขที่", readonly=True, copy=False)
    title = Char("เรื่อง", required=True)
    employee_id = Many2one("hr.employee", "ผู้เบิก", required=True, default=lambda e: e["hr.employee"].mine())
    date = Date("วันที่", required=True, default=lambda e: e.today(), copy=False)
    line_ids = One2many("expense.line", "claim_id", "รายการ")
    amount_total = Money("รวม", compute=lambda c: sum(l.amount for l in c.line_ids), depends=["line_ids.amount"])
    reason = Char("เหตุผลที่ไม่อนุมัติ", copy=False)
    journal_id = Many2one("account.journal", "จ่ายจาก", domain=[["type", "=", "cash"]], copy=False, default=lambda e: e["account.journal"].of("cash"))
    entry_id = Many2one("account.move", "รายการบัญชี", readonly=True, copy=False)
    pay_entry_id = Many2one("account.move", "รายการจ่ายคืน", readonly=True, copy=False)
    note = Text("หมายเหตุ")
    state = Selection([("draft", "ร่าง"), ("wait", "รออนุมัติ"), ("approved", "อนุมัติ"), ("posted", "ลงบัญชีแล้ว"), ("paid", "จ่ายคืนแล้ว"), ("refused", "ไม่อนุมัติ")],
                      "สถานะ", default="draft", readonly=True, track=True, copy=False)
    can_decide = Boolean(compute=lambda c: c.state == "wait" and c._may_decide())
    can_book = Boolean(compute=lambda c: c.env.has_group("account"))

    def _display(self):
        return f"{self.name} {self.title}".strip()

    def _rule(self):
        if self.env.has_group("hr") or self.env.has_group("account"):
            return []
        return ["|", ("employee_id.user_id", "=", self.env.uid), ("employee_id.department_id.manager_id.user_id", "=", self.env.uid)]

    def _locked(self):
        return None if self.state in ("draft", "refused") or self._book_only() else "ใบเบิกนี้ส่งแล้ว แก้ไขไม่ได้"

    def _book_only(self):
        """อนุมัติแล้วแต่ยังไม่จ่าย ฝ่ายบัญชีเลือกได้เฉพาะช่องทางจ่ายคืน"""
        return self.state in ("approved", "posted") and self.env.has_group("account")

    def _readonly_fields(self):
        return set(self._fields) - {"journal_id"} if self._book_only() else set()

    def _may_decide(self):
        """คนยื่นอนุมัติของตัวเองไม่ได้ ยกเว้นผู้ดูแลระบบ"""
        own = self.employee_id.user_id.id == self.env.uid
        return self.env.has_group("admin") or (self.env.has_group("hr") and not own) or self.employee_id._under_me()

    def unlink(self):
        if any(c.name for c in self):
            raise UserError("ลบใบเบิกที่ออกเลขที่แล้วไม่ได้")
        return super().unlink()

    def _need(self, state):
        if self.state != state:
            raise UserError("ทำขั้นตอนนี้ไม่ได้ในสถานะปัจจุบัน")

    def _need_account(self):
        if not self.env.has_group("account"):
            raise UserError("เฉพาะฝ่ายบัญชีทำขั้นตอนนี้ได้")

    @action
    def action_submit(self):
        if self.state not in ("draft", "refused"):
            raise UserError("ส่งไปแล้ว")
        if self.amount_total <= 0:
            raise UserError("กรุณาเพิ่มรายการค่าใช้จ่าย")
        self.write({"state": "wait", "reason": None, "name": self.name or self.env["ir.sequence"].next("EXP", self.date)})

    def _decide(self, state):
        self._need("wait")
        if not self._may_decide():
            raise UserError("เฉพาะหัวหน้าแผนกหรือฝ่ายบุคคลอนุมัติได้ และอนุมัติของตัวเองไม่ได้")
        self.write({"state": state})

    @action
    def action_approve(self):
        self._decide("approved")

    @action
    def action_refuse(self):
        """ส่งคืนให้ผู้เบิกแก้ ฝ่ายบัญชีส่งคืนได้จนกว่าจะลงบัญชี"""
        if self.state == "approved":
            self._need_account()
            return self.write({"state": "refused"})
        self._decide("refused")

    @action
    def action_post(self):
        self._need("approved")
        self._need_account()
        by = {}
        for l in self.line_ids:
            by[l.category_id.account_id] = by.get(l.category_id.account_id, 0) + l.amount
        rows = [*by.items(), (self.env["account.account"].by_tag("staff_due"), -self.amount_total)]
        e = post_entry(self.env, self.date, f"{self.name} {self.employee_id.name}", rows, "ใบเบิกค่าใช้จ่าย ให้แก้ที่ใบเบิก")
        self.write({"state": "posted", "entry_id": e.id})

    @action
    def action_pay(self):
        self._need("posted")
        self._need_account()
        if self.journal_id.type != "cash":
            raise UserError("กรุณาเลือกช่องทางที่จ่ายคืน")
        rows = [(self.journal_id.account_id, -self.amount_total), (self.env["account.account"].by_tag("staff_due"), self.amount_total)]
        e = post_entry(self.env, self.env.today(), f"จ่ายคืน {self.name}", rows, "ใบเบิกค่าใช้จ่าย ให้แก้ที่ใบเบิก", self.journal_id)
        self.write({"state": "paid", "pay_entry_id": e.id})

    @action
    def action_undo(self):
        """ย้อนหนึ่งขั้นของฝ่ายบัญชี"""
        self._need_account()
        if self.state == "paid":
            undo_entry(self.pay_entry_id, f"ยกเลิกจ่ายคืน {self.name}")
            self.write({"state": "posted", "pay_entry_id": None})
        elif self.state == "posted":
            undo_entry(self.entry_id, f"ยกเลิก {self.name}")
            self.write({"state": "approved", "entry_id": None})
        else:
            raise UserError("ใบนี้ยังไม่ได้ลงบัญชี")

    @classmethod
    def views(cls):
        book = ["can_book", "=", True]
        return {"list": ["name", "title", "employee_id", "date", "amount_total", "state"], "search": ["name", "title", "employee_id"],
                "filters": [["รออนุมัติ", [["state", "=", "wait"]]], ["รอลงบัญชี", [["state", "=", "approved"]]], ["รอจ่ายคืน", [["state", "=", "posted"]]]],
                "groupby": ["employee_id", "state", "date:month"], "measure": "amount_total",
                "form": {"title": "title", "status": "state", "status_values": ["draft", "wait", "approved", "posted", "paid"], "buttons": [
                    {"name": "action_submit", "label": "ส่งขออนุมัติ", "primary": 1, "when": [["state", "in", ["draft", "refused"]]]},
                    {"name": "action_approve", "label": "อนุมัติ", "primary": 1, "when": [["can_decide", "=", True]]},
                    {"name": "action_refuse", "label": "ไม่อนุมัติ", "when": [["can_decide", "=", True]]},
                    {"name": "action_refuse", "label": "ส่งคืนให้แก้", "when": [["state", "=", "approved"], book]},
                    {"name": "action_post", "label": "ลงบัญชี", "primary": 1, "when": [["state", "=", "approved"], book]},
                    {"name": "action_pay", "label": "บันทึกจ่ายคืน", "primary": 1, "when": [["state", "=", "posted"], book]},
                    {"name": "action_undo", "label": "ย้อนขั้นตอน", "confirm": "กลับรายการบัญชีล่าสุดของใบนี้?", "when": [["state", "in", ["posted", "paid"]], book]}],
                    "cols": [["name", "employee_id", "date"], ["amount_total", ["journal_id", [book]], ["entry_id", [["entry_id", "!=", None]]], ["pay_entry_id", [["pay_entry_id", "!=", None]]]]],
                    "tabs": [{"label": "รายการ", "field": "line_ids", "cols": ["date", "category_id", "name", "amount"]}, {"label": "หมายเหตุ", "fields": ["note"]}]}}


class Line(Model):
    _name, _description, _order, _access, _parent = "expense.line", "รายการเบิก", "date, id", ACC, "claim_id"
    claim_id = Many2one("expense.claim", required=True, ondelete="cascade")

    def _locked(self):
        return None if self.claim_id.state in ("draft", "refused") else "ใบเบิกนี้ส่งแล้ว แก้ไขไม่ได้"
    date = Date("วันที่จ่าย", required=True, default=lambda e: e.today())
    category_id = Many2one("expense.category", "ประเภท", required=True)
    name = Char("รายละเอียด", required=True)
    amount = Money("จำนวนเงิน", help="ยอดรวมตามใบเสร็จ ถ้าต้องการขอคืนภาษีซื้อให้บันทึกเป็นบิลผู้ขายแทน")

    def _check(self):
        if self.amount <= 0:
            raise UserError("จำนวนเงินต้องมากกว่า 0")


def load_data(env):
    add_sequences(env, [("EXP", "ใบเบิกค่าใช้จ่าย", "EXP/{year}/", 5)])
    ensure_accounts(env, [("2190", "เงินค้างจ่ายพนักงาน (ใบเบิก)", "liability", "staff_due"), ("5500", "ค่าเดินทาง", "expense", "travel"),
                          ("5900", "ค่าใช้จ่ายอื่น", "expense", "misc_cost")])
    acc = env["account.account"]
    for n, t in (("ค่าเดินทาง", "travel"), ("ค่าที่พัก", "travel"), ("ค่ารับรอง", "misc_cost"), ("อุปกรณ์และอื่นๆ", "misc_cost")):
        env["expense.category"].create({"name": n, "account_id": acc.by_tag(t).id})


MENUS = [{"extend": "hr", "items": [{"name": "เบิกค่าใช้จ่าย", "model": "expense.claim", "views": ["list", "graph"]}]},
         {"extend": "account", "items": [{"name": "ใบเบิกพนักงาน", "model": "expense.claim", "domain": [["state", "in", ["approved", "posted", "paid"]]]},
                                         {"name": "ประเภทค่าใช้จ่าย", "model": "expense.category"}]}]
