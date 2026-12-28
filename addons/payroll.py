"""เงินเดือน: สัญญาจ้าง รอบเงินเดือน ประกันสังคม ภาษีหัก ณ ที่จ่าย สลิป และลงบัญชี
อัตราทุกตัวอยู่ในตารางที่แก้จากหน้าจอได้ เพราะกฎหมายเปลี่ยนตามปี"""
import calendar
import datetime

from addons.account import ensure_accounts, post_entry, undo_entry
from addons.base import CompanyDoc
from addons.hr import weekdays
from erp.orm import (Boolean, Char, Date, Datetime, Float, Integer, Many2one, Model, Money, One2many, Selection, Text, UserError, action, money)

MANIFEST = {"name": "เงินเดือน", "depends": ["attendance", "finance"]}
ACC = {"payroll": "crwd"}
OPEN = "9999-12-31"


def month_range(day):
    d = datetime.date.fromisoformat(day)
    return d.replace(day=1), d.replace(day=calendar.monthrange(d.year, d.month)[1])


class UserPayroll(Model):
    _inherit = "res.users"
    grp_payroll = Boolean("เงินเดือน")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].append("grp_payroll")
        return v


class EmployeePayroll(Model):
    _inherit = "hr.employee"
    _access = {"payroll": "r"}


class SsoRate(Model):
    _name, _description, _order, _access, _rec_name = "payroll.sso", "อัตราประกันสังคม", "date desc", ACC, "date"
    date = Date("ใช้ตั้งแต่", required=True, unique=True)
    rate = Float("ลูกจ้าง %", default=5)
    rate_employer = Float("นายจ้าง %", default=5)
    wage_min = Money("ฐานค่าจ้างต่ำสุด", default=1650)
    wage_max = Money("ฐานค่าจ้างสูงสุด", default=17500)

    def _check(self):
        if not 0 <= self.rate <= 100 or not 0 <= self.rate_employer <= 100 or not 0 <= self.wage_min <= self.wage_max:
            raise UserError("อัตราต้องอยู่ระหว่าง 0 ถึง 100 และฐานต่ำสุดต้องไม่เกินฐานสูงสุด")

    def amounts(self, wage, date):
        """(ลูกจ้าง, นายจ้าง) ปัดเป็นบาท เศษตั้งแต่ 50 สตางค์ปัดขึ้น"""
        r = self.search([("date", "<=", date)], "date desc", 1)
        if not r or wage <= 0:
            return 0, 0
        base = min(max(wage, r.wage_min), r.wage_max)
        return tuple(int(money(base * x / 100) + 0.5) for x in (r.rate, r.rate_employer))

    @classmethod
    def views(cls):
        c = ["date", "rate", "rate_employer", "wage_min", "wage_max"]
        return {"list": c, "search": ["date"], "form": {"title": "display_name", "cols": [c[:3], c[3:]]}}


class TaxBracket(Model):
    _name, _description, _order, _access, _rec_name = "payroll.bracket", "ขั้นภาษีเงินได้", "above", ACC, "above"
    above = Money("เงินได้สุทธิส่วนที่เกิน", unique=True)
    rate = Float("อัตรา %")

    def _check(self):
        if self.above < 0 or not 0 <= self.rate <= 100:
            raise UserError("ขั้นภาษีต้องไม่ติดลบ และอัตราอยู่ระหว่าง 0 ถึง 100")

    def tax_on(self, net):
        rows = [(b.above, b.rate) for b in self.search([], "above")] + [(float("inf"), 0)]
        return money(sum((min(net, rows[i + 1][0]) - a) * r / 100 for i, (a, r) in enumerate(rows[:-1]) if net > a))

    @classmethod
    def views(cls):
        return {"list": ["above", "rate"], "search": ["above"], "form": {"title": "display_name", "cols": [["above"], ["rate"]]}}


class CompanyPayroll(Model):
    _inherit = "res.company"
    pit_expense_rate = Float("หักค่าใช้จ่ายเงินเดือน %", default=50)
    pit_expense_max = Money("หักค่าใช้จ่ายไม่เกิน", default=100000)
    pit_personal = Money("ลดหย่อนส่วนตัว", default=60000)

    def _check(self):
        super()._check()
        if not 0 <= self.pit_expense_rate <= 100 or min(self.pit_expense_max, self.pit_personal) < 0:
            raise UserError("ค่าลดหย่อนเงินเดือนไม่ถูกต้อง")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["tabs"].append({"label": "ภาษีเงินเดือน", "fields": ["pit_expense_rate", "pit_expense_max", "pit_personal"]})
        return v


class Contract(CompanyDoc):
    _name, _description, _order, _access, _log = "hr.contract", "สัญญาจ้าง", "date_start desc, id desc", ACC, True
    _rec_name = "employee_id"
    employee_id = Many2one("hr.employee", "พนักงาน", required=True, create_only=True)
    date_start = Date("เริ่ม", required=True, default=lambda e: e.today())
    date_end = Date("สิ้นสุด", track=True, help="เว้นว่าง = ยังจ้างอยู่ เปลี่ยนเงินเดือนให้ปิดสัญญาเดิมแล้วเปิดใบใหม่")
    wage = Money("เงินเดือน", required=True, track=True)
    allowance = Money("เงินประจำตำแหน่ง/อื่นๆ ทุกเดือน", track=True, help="จ่ายเท่ากันทุกเดือน นับเป็นค่าจ้าง")
    sso = Boolean("ส่งประกันสังคม", default=True)
    taxed = Boolean("หักภาษี ณ ที่จ่าย", default=True)
    deduction = Money("ลดหย่อนอื่นต่อปี", help="ตามแบบ ล.ย.01 เช่น คู่สมรส บุตร ประกันชีวิต ไม่รวมส่วนตัวและประกันสังคม")
    bank_account = Char("เลขบัญชีรับเงินเดือน")
    citizen_id = Char("เลขประจำตัวประชาชน")
    opening_year = Integer("ยอดยกมาของปี ค.ศ.", help="ใช้เมื่อเริ่มใช้ระบบกลางปี")
    opening_income = Money("เงินได้ที่จ่ายไปแล้ว")
    opening_tax = Money("ภาษีที่หักไปแล้ว")
    opening_sso = Money("ประกันสังคมที่หักไปแล้ว")
    note = Text("บันทึก")

    def _display(self):
        return f"{self.employee_id.name} ({self.date_start})"

    def _check(self):
        if self.wage < 0 or min(self.allowance, self.deduction, self.opening_income, self.opening_tax, self.opening_sso) < 0:
            raise UserError("จำนวนเงินติดลบไม่ได้")
        if self.date_end and self.date_end < self.date_start:
            raise UserError("วันสิ้นสุดต้องไม่ก่อนวันเริ่ม")
        if self.citizen_id and not (self.citizen_id.isdigit() and len(self.citizen_id) == 13):
            raise UserError("เลขประจำตัวประชาชนต้องเป็นตัวเลข 13 หลัก")
        if self.search_count([("id", "!=", self.id), ("employee_id", "=", self.employee_id.id), ("company_id", "=", self.company_id.id),
                              ("date_start", "<=", self.date_end or OPEN),
                              "|", ("date_end", "=", None), ("date_end", ">=", self.date_start)]):
            raise UserError("พนักงานคนนี้มีสัญญาอื่นในช่วงเวลาเดียวกัน")

    @classmethod
    def views(cls):
        return {"list": ["employee_id", "date_start", "date_end", "wage", "allowance"], "search": ["employee_id"], "no_copy": True, "groupby": ["employee_id"],
                "filters": [["ยังจ้างอยู่", ["|", ["date_end", "=", None], ["date_end", ">=", "@today"]]]],
                "form": {"title": "display_name", "cols": [["employee_id", "wage", "allowance", "sso", "taxed", "deduction"],
                                                           ["date_start", "date_end", "citizen_id", "bank_account"]],
                         "tabs": [{"label": "ยอดยกมา", "fields": ["opening_year", "opening_income", "opening_tax", "opening_sso"]},
                                  {"label": "บันทึก", "fields": ["note"]}]}}


class Run(CompanyDoc):
    _name, _description, _order, _access, _log = "payroll.run", "รอบเงินเดือน", "date_to desc, id desc", ACC, True
    name = Char("รอบ", readonly=True)
    date_from = Date("ตั้งแต่", required=True, create_only=True, default=lambda e: month_range(e.today())[0].isoformat(), copy=False,
                     help="เลือกวันใดก็ได้ในเดือนที่จะจ่าย")
    date_to = Date("ถึง", compute=lambda r: month_range(r.date_from)[1].isoformat(), depends=["date_from"])
    date_pay = Date("วันที่จ่าย", required=True, default=lambda e: month_range(e.today())[1].isoformat(), copy=False)
    journal_id = Many2one("account.journal", "จ่ายจาก", required=True, domain=[["type", "=", "cash"]], default=lambda e: e["account.journal"].of("cash"))
    slip_ids = One2many("payroll.slip", "run_id", "สลิป", readonly=True, copy=False)
    filled_at = Datetime(readonly=True, copy=False)
    gross = Money("รวมเงินได้", compute=lambda r: sum(s.gross for s in r.slip_ids), depends=["slip_ids.gross"])
    sso = Money("ประกันสังคมลูกจ้าง", compute=lambda r: sum(s.sso for s in r.slip_ids), depends=["slip_ids.sso"])
    sso_employer = Money("ประกันสังคมนายจ้าง", compute=lambda r: sum(s.sso_employer for s in r.slip_ids), depends=["slip_ids.sso_employer"])
    tax = Money("ภาษีหัก ณ ที่จ่าย", compute=lambda r: sum(s.tax for s in r.slip_ids), depends=["slip_ids.tax"])
    net = Money("รวมจ่ายสุทธิ", compute=lambda r: sum(s.net for s in r.slip_ids), depends=["slip_ids.net"])
    entry_id = Many2one("account.move", "รายการบัญชี", readonly=True, copy=False)
    pay_entry_id = Many2one("account.move", "รายการจ่ายเงิน", readonly=True, copy=False)
    sso_entry_id = Many2one("account.move", "นำส่งประกันสังคม", readonly=True, copy=False)
    tax_entry_id = Many2one("account.move", "นำส่งภาษี", readonly=True, copy=False)
    state = Selection([("draft", "ร่าง"), ("done", "ยืนยันแล้ว"), ("paid", "จ่ายแล้ว")], "สถานะ", default="draft", readonly=True, track=True, copy=False)

    def create(self, vals):
        if vals.get("date_from"):
            vals = {**vals, "date_from": month_range(Run.date_from.to_db(self.env, vals["date_from"]))[0].isoformat()}
        rec = super().create(vals)
        rec.write({"name": f"เงินเดือน {rec.date_from[:7]}"})
        return rec

    def _onchange(self, vals, field):
        return {"date_pay": month_range(vals["date_from"])[1].isoformat()} if field == "date_from" and vals.get("date_from") else {}

    def _locked(self):
        return None if self.state == "draft" else "รอบนี้ยืนยันแล้ว แก้ไขไม่ได้"

    def _check(self):
        if self.journal_id.type != "cash":
            raise UserError("ต้องจ่ายจากสมุดเงินสดหรือธนาคาร")
        if self.date_pay < self.date_from:
            raise UserError("วันที่จ่ายต้องไม่ก่อนเดือนที่จ่าย")
        if self.date_pay[:4] != self.date_from[:4]:
            raise UserError("วันที่จ่ายต้องอยู่ในปีเดียวกับเดือนที่จ่าย เพราะภาษีคิดตามปีที่จ่ายเงิน")
        if self.search_count([("id", "!=", self.id), ("date_from", "=", self.date_from), ("company_id", "=", self.company_id.id)]):
            raise UserError(f"มีรอบเงินเดือน {self.date_from[:7]} อยู่แล้ว")

    def unlink(self):
        if any(r.state != "draft" or r.entry_id for r in self):
            raise UserError("ลบรอบที่เคยยืนยันแล้วไม่ได้")
        return super().unlink()

    @action
    def action_fill(self):
        """สร้างสลิปให้ทุกคนที่มีสัญญาในเดือนนี้ และคำนวณสลิปเดิมใหม่"""
        self._need("draft")
        found = self._contracts()
        self.slip_ids.filtered(lambda s: s.contract_id not in found).unlink()
        have = {s.contract_id.id for s in self.slip_ids}
        for c in found:
            if c.id not in have:
                self.env["payroll.slip"].create({"run_id": self.id, "contract_id": c.id})
        for s in self.slip_ids:
            s._fetch()
        if not self.slip_ids:
            raise UserError("ไม่มีพนักงานที่มีสัญญาจ้างในเดือนนี้ เพิ่มได้ที่ เงินเดือน > สัญญาจ้าง")
        self.write({"filled_at": self.env.now()})

    def _contracts(self):
        return self.env["hr.contract"].search([("date_start", "<=", self.date_to), ("company_id", "=", self.company_id.id),
                                                "|", ("date_end", "=", None), ("date_end", ">=", self.date_from)], "date_start, id")

    def _check_fresh(self):
        """ข้อมูลต้นทางเปลี่ยนหลังคำนวณ ต้องให้ผู้ใช้เห็นยอดใหม่ก่อนยืนยัน"""
        old, found = {s.id: (s.gross, s.days) for s in self.slip_ids}, self._contracts()
        have = {s.contract_id.id for s in self.slip_ids}
        changed = [s.employee_id.name for s in self.slip_ids if s.contract_id not in found]
        changed += [c.employee_id.name for c in found if c.id not in have and c._row()["create_date"] >= self.filled_at]
        if not changed:
            for s in self.slip_ids:
                s._fetch()
            changed = [s.employee_id.name for s in self.slip_ids if old[s.id] != (s.gross, s.days)]
        if changed:
            raise UserError(f"สัญญา วันลา หรือโอทีเปลี่ยนไปหลังคำนวณ ({', '.join(changed[:5])}) กด “ดึงพนักงานและคำนวณ” แล้วตรวจยอดใหม่ก่อนยืนยัน")
        left = [c.employee_id.name for c in found if c.id not in have]
        if left:
            self.message_post(f"ยืนยันโดยไม่มีสลิปของ {', '.join(left)}", kind="log")

    def _need(self, state):
        if self.state != state:
            raise UserError("ทำขั้นตอนนี้ไม่ได้ในสถานะปัจจุบัน")

    @action
    def action_done(self):
        self._need("draft")
        if not self.slip_ids:
            raise UserError("ยังไม่มีสลิป กด “ดึงพนักงานและคำนวณ” ก่อน")
        year = [("company_id", "=", self.company_id.id), ("date_from", ">=", self.date_from[:4] + "-01-01"), ("date_from", "<=", self.date_from[:4] + "-12-31")]
        if self.search_count([*year, ("date_from", "<", self.date_from), ("state", "=", "draft")]):
            raise UserError("ต้องยืนยันรอบของเดือนก่อนหน้าก่อน เพราะภาษีคิดสะสมทั้งปี")
        if self.search_count([*year, ("date_from", ">", self.date_from), ("state", "!=", "draft")]):
            raise UserError("มีรอบของเดือนหลังจากนี้ยืนยันไปแล้ว")
        self._check_fresh()
        for s in self.slip_ids:
            if s.net < 0:
                raise UserError(f"{s.employee_id.name}: รายการหักมากกว่าเงินได้")
        acc, other = self.env["account.account"], sum(s.other_deduct for s in self.slip_ids)
        rows = [(acc.by_tag("salary"), self.gross), (acc.by_tag("sso_cost"), self.sso_employer), (acc.by_tag("sso_due"), -self.sso - self.sso_employer),
                (acc.by_tag("pit_due"), -self.tax), (acc.by_tag("payroll_other"), -other), (acc.by_tag("wage_due"), -self.net)]
        if self.gross <= 0:
            raise UserError("ไม่มียอดเงินได้ให้ลงบัญชี")
        e = post_entry(self.env, self.date_to, self.name, rows, "รอบเงินเดือน ให้เปิดกลับที่ เงินเดือน > รอบเงินเดือน")
        self.write({"state": "done", "entry_id": e.id})

    @action
    def action_reopen(self):
        self._need("done")
        if self.search_count([("company_id", "=", self.company_id.id), ("date_from", ">", self.date_from), ("date_from", "<=", self.date_from[:4] + "-12-31"),
                              ("state", "!=", "draft")]):
            raise UserError("มีรอบของเดือนหลังจากนี้ยืนยันไปแล้ว")
        undo_entry(self.entry_id, f"เปิดกลับ {self.name}")
        self.write({"state": "draft"})

    def _settle(self, tag, amount, field, label, date):
        """จ่ายหนี้สินเงินเดือนออกจากบัญชีเงิน"""
        if getattr(self, field):
            raise UserError("บันทึกไปแล้ว")
        if amount <= 0:
            raise UserError("ไม่มียอดต้องจ่าย")
        e = post_entry(self.env, date, f"{label} {self.name}", [(self.journal_id.account_id, -amount), (self.env["account.account"].by_tag(tag), amount)],
                       "รอบเงินเดือน", self.journal_id)
        self.write({field: e.id})

    @action
    def action_pay(self):
        self._need("done")
        self._settle("wage_due", self.net, "pay_entry_id", "จ่าย", self.date_pay)
        self.write({"state": "paid"})

    @action
    def action_remit_sso(self):
        self._need("paid")
        self._settle("sso_due", self.sso + self.sso_employer, "sso_entry_id", "นำส่งประกันสังคม", self.env.today())

    @action
    def action_remit_tax(self):
        self._need("paid")
        self._settle("pit_due", self.tax, "tax_entry_id", "นำส่ง ภ.ง.ด.1", self.env.today())

    @action
    def action_undo_pay(self):
        self._need("paid")
        for f in ("tax_entry_id", "sso_entry_id", "pay_entry_id"):
            e = getattr(self, f)
            if e:
                undo_entry(e, f"ยกเลิก {e.ref}")
                self.write({f: None})
        self.write({"state": "done"})

    def _child_changed(self):
        for s in self.slip_ids:
            s._recalc()

    @action(access="r")
    def view_slips(self):
        return {"type": "list", "model": "payroll.slip", "name": self.name, "domain": [["run_id", "=", self.id]]}

    @classmethod
    def views(cls):
        draft, paid = [["state", "=", "draft"]], [["state", "=", "paid"]]
        return {"list": ["name", "date_pay", "gross", "sso", "tax", "net", "state"], "search": ["name"], "no_copy": True, "measure": "net",
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "done", "paid"],
                         "smart": [{"name": "view_slips", "label": "จ่ายสุทธิ", "field": "net"}], "buttons": [
                    {"name": "action_fill", "label": "ดึงพนักงานและคำนวณ", "primary": 1, "when": draft},
                    {"name": "action_done", "label": "ยืนยันและลงบัญชี", "when": [*draft, ["net", ">", 0]],
                     "confirm": "ยืนยันรอบนี้? พนักงานจะเห็นสลิปของตัวเอง"},
                    {"name": "action_pay", "label": "บันทึกการจ่ายเงินเดือน", "primary": 1, "when": [["state", "=", "done"]]},
                    {"name": "action_remit_sso", "label": "บันทึกนำส่งประกันสังคม", "when": [*paid, ["sso", ">", 0], ["sso_entry_id", "=", None]]},
                    {"name": "action_remit_tax", "label": "บันทึกนำส่ง ภ.ง.ด.1", "when": [*paid, ["tax", ">", 0], ["tax_entry_id", "=", None]]},
                    {"name": "action_undo_pay", "label": "ยกเลิกการจ่ายและนำส่ง", "confirm": "กลับรายการจ่ายเงินและนำส่งของรอบนี้?", "when": paid},
                    {"name": "action_reopen", "label": "เปิดกลับ", "confirm": "กลับรายการบัญชีและเปิดรอบนี้มาแก้ไข?", "when": [["state", "=", "done"]]}],
                    "cols": [["date_from", "date_to", "date_pay", "journal_id"], ["gross", "sso", "sso_employer", "tax", "net"]],
                    "tabs": [{"label": "สลิป", "field": "slip_ids", "cols": ["name", "wage", "allowance", "ot_pay", "bonus", "leave_deduct", "sso", "tax", "other_deduct", "net"]},
                             {"label": "รายการบัญชี", "fields": ["entry_id", "pay_entry_id", "sso_entry_id", "tax_entry_id"], "when": [["state", "!=", "draft"]]}]}}


class Slip(Model):
    _name, _description, _order, _parent = "payroll.slip", "สลิปเงินเดือน", "date_from desc, id", "run_id"
    _access, _rec_name = {"payroll": "rwd", "*": "r"}, "id"
    _name_fields = ("employee_id",)
    run_id = Many2one("payroll.run", "รอบ", required=True, readonly=True, ondelete="cascade")
    contract_id = Many2one("hr.contract", "สัญญา", required=True, readonly=True)
    employee_id = Many2one("hr.employee", "พนักงาน", compute=lambda s: s.contract_id.employee_id.id, depends=["contract_id"])
    date_from = Date("เดือน", compute=lambda s: s.run_id.date_from, depends=["run_id"])
    name = Char("พนักงาน", compute=lambda s: s.employee_id.name)
    wage_full = Money("เงินเดือนเต็ม", readonly=True)
    days = Float("วันที่จ้างในเดือน", readonly=True)
    wage = Money("เงินเดือน", readonly=True)
    allowance = Money("เงินประจำ", readonly=True)
    leave_days = Float("ลาไม่รับค่าจ้าง (วัน)", readonly=True)
    leave_deduct = Money("หักวันลา", readonly=True)
    ot_hours = Float("โอทีที่อนุมัติ (ชั่วโมง)", readonly=True)
    ot_pay = Money("ค่าล่วงเวลา", readonly=True)
    line_ids = One2many("payroll.slip.line", "slip_id", "รายการเพิ่ม/หัก")
    bonus = Money("โบนัส/เงินพิเศษ", readonly=True)
    exempt = Money("เงินได้ไม่เสียภาษี", readonly=True)
    other_deduct = Money("หักอื่น", readonly=True)
    taxable = Money("เงินได้ที่เสียภาษี", readonly=True)
    gross = Money("รวมเงินได้", readonly=True)
    sso_base = Money(readonly=True)
    sso = Money("ประกันสังคม", readonly=True)
    sso_employer = Money("ประกันสังคมนายจ้าง", readonly=True)
    tax = Money("ภาษีหัก ณ ที่จ่าย", readonly=True)
    tax_once = Money(readonly=True)         # ส่วนที่มาจากเงินพิเศษเดือนนี้
    net = Money("จ่ายสุทธิ", readonly=True)
    ytd_income = Money("เงินได้สะสมทั้งปี", readonly=True)
    ytd_sso = Money("ประกันสังคมสะสม", readonly=True)
    ytd_tax = Money("ภาษีสะสม", readonly=True)
    state = Selection(Run.state.options, "สถานะ", compute=lambda s: s.run_id.state, depends=["run_id.state"])

    def _display(self):
        return f"{self.employee_id.name} {self.date_from[:7]}"

    def _rule(self):
        return [] if self.env.has_group("payroll") else [("employee_id.user_id", "=", self.env.uid), ("state", "!=", "draft")]

    def _locked(self):
        return self.run_id._locked()

    def _child_changed(self):
        self._recalc()

    def _fetch(self):
        """ดึงโอทีและวันลาที่อนุมัติแล้วของเดือน แล้วคำนวณใหม่"""
        c, (first, last) = self.contract_id, month_range(self.date_from)
        a = max(first, datetime.date.fromisoformat(c.date_start))
        b = min(last, datetime.date.fromisoformat(c.date_end or OPEN))
        leave, ot = self._absent(a, b), self._overtime(a, b)
        # อนุมัติย้อนหลังหลังยืนยันเดือนนั้นไปแล้ว: ยกส่วนที่ยังไม่ได้คิดมาเดือนนี้ (ย้อนไม่เกิน 1 ปี ใส่ในสลิปแรกของคน)
        me = ("employee_id", "=", self.employee_id.id)
        old = self.search([me, ("run_id.company_id", "=", self.run_id.company_id.id), ("state", "!=", "draft"),
                           ("date_from", "<", self.date_from), ("date_from", ">=", first.replace(year=first.year - 1).isoformat())])
        if old and not self.search_count([me, ("run_id", "=", self.run_id.id), ("id", "<", self.id)]):
            months = [month_range(d) for d in sorted({s.date_from for s in old})]
            leave += max(sum(self._absent(*m) for m in months) - sum(s.leave_days for s in old), 0)
            ot += max(sum(self._overtime(*m) for m in months) - sum(s.ot_hours for s in old), 0)
        self.write({"days": (b - a).days + 1, "leave_days": leave, "ot_hours": ot, "wage_full": c.wage})
        self._recalc()

    def _absent(self, a, b):
        """วันลาไม่รับค่าจ้างที่อนุมัติแล้วในช่วงวันที่"""
        return sum(weekdays(max(a, datetime.date.fromisoformat(l.date_from)), min(b, datetime.date.fromisoformat(l.date_to))) for l in self.env["hr.leave"].search([
            ("employee_id", "=", self.employee_id.id), ("type", "=", "unpaid"), ("state", "=", "approved"),
            ("date_from", "<=", b.isoformat()), ("date_to", ">=", a.isoformat())]))

    def _overtime(self, a, b):
        """ชั่วโมงโอทีที่อนุมัติแล้ว ถ้าทำงานหลายบริษัทพร้อมกัน นับให้บริษัทที่ทำสัญญาก่อน"""
        me, a, b = ("employee_id", "=", self.employee_id.id), a.isoformat(), b.isoformat()
        others = self.env["hr.contract"].search([me, ("company_id", "!=", self.run_id.company_id.id), ("id", "<", self.contract_id.id)])
        return sum(x.ot_hours for x in self.env["hr.attendance"].search([me, ("ot_state", "=", "approved"), ("date", ">=", a), ("date", "<=", b)])
                   if not any(k.date_start <= x.date <= (k.date_end or OPEN) for k in others))

    def _annual_tax(self, income, sso):
        """ภาษีทั้งปีจากเงินได้และประกันสังคมทั้งปี"""
        c, k = self.env.company, self.contract_id
        net = income - min(income * c.pit_expense_rate / 100, c.pit_expense_max) - c.pit_personal - k.deduction - sso
        return self.env["payroll.bracket"].tax_on(max(net, 0)) if k.taxed else 0

    def _recalc(self):
        c, days_in_month = self.contract_id, month_range(self.date_from)[1].day
        share = self.days / days_in_month
        wage, allowance = money(c.wage * share), money(c.allowance * share)
        hour = c.wage / 30 / 8
        for l in self.line_ids:
            if l.kind == "ot":
                l.write({"amount": hour * l.times * l.hours})
        total = lambda k: sum(l.amount for l in self.line_ids if l.kind == k)
        leave = min(money(c.wage / 30 * self.leave_days), wage)
        ot = money(hour * 1.5 * self.ot_hours) + total("ot")
        bonus, exempt, other = total("bonus"), total("exempt"), total("deduct")
        regular, once = wage + allowance - leave, ot + bonus

        # เงินได้ก่อนหน้านี้ในปี: เดือนก่อนๆ และสลิปอื่นของเดือนเดียวกัน (เปลี่ยนสัญญากลางเดือน)
        year, me = self.date_from[:4], ("employee_id", "=", self.employee_id.id)
        mine = ("run_id.company_id", "=", self.run_id.company_id.id)
        old = self.search([me, mine, ("state", "!=", "draft"), ("date_from", ">=", year + "-01-01"), ("date_from", "<", self.date_from)])
        same = self.search([me, ("run_id", "=", self.run_id.id), ("id", "<", self.id)])
        contracts = self.env["hr.contract"].search([me, ("company_id", "=", self.run_id.company_id.id)])
        opening = contracts.filtered(lambda k: k.opening_year == int(year))
        income = sum(s.taxable for s in old + same) + sum(k.opening_income for k in opening)
        sso_paid = sum(s.sso for s in old + same) + sum(k.opening_sso for k in opening)
        tax_before = sum(s.tax for s in old) + sum(k.opening_tax for k in opening)

        S = self.env["payroll.sso"]
        base = regular if c.sso else 0
        prior = sum(s.sso_base for s in same)
        sso, employer = (x - sum(getattr(s, f) for s in same) for x, f in zip(S.amounts(base + prior, self.date_from), ("sso", "sso_employer"))) if c.sso else (0, 0)

        # ภาษี: ประมาณเงินได้ทั้งปีจากเดือนที่เหลือ เฉลี่ยส่วนที่ยังไม่หัก ส่วนเงินพิเศษหักส่วนต่างทั้งก้อน
        end = min(max(k.date_end or OPEN for k in contracts), year + "-12-31")
        ahead = max(int(end[5:7]) - int(self.date_from[5:7]), 0)
        full = c.wage + c.allowance
        annual = income + regular + full * ahead
        annual_sso = sso_paid + sso + (S.amounts(full, self.date_from)[0] * ahead if c.sso else 0)
        whole = self._annual_tax(annual, annual_sso)
        tax_once = money(self._annual_tax(annual + once, annual_sso) - whole)
        due = (whole - tax_before - sum(s.tax_once for s in same)) / (ahead + 1) - sum(s.tax - s.tax_once for s in same)
        tax = money(max(due + tax_once, 0))      # หักเกินไปแล้วเดือนก่อนๆ ให้หักกลบกับภาษีเงินพิเศษ
        tax_once = min(tax_once, tax)

        taxable = money(regular + once)
        gross = money(taxable + exempt)
        self.write({"wage": wage, "allowance": allowance, "leave_deduct": leave, "ot_pay": ot, "bonus": bonus, "exempt": exempt, "other_deduct": other,
                    "taxable": taxable, "gross": gross, "sso_base": base, "sso": sso, "sso_employer": employer, "tax": tax, "tax_once": tax_once,
                    "net": gross - sso - tax - other, "ytd_income": income + taxable, "ytd_sso": sso_paid + sso,
                    "ytd_tax": tax_before + sum(s.tax for s in same) + tax})

    @classmethod
    def views(cls):
        return {"list": ["employee_id", "date_from", "taxable", "sso", "tax", "net", "state"], "search": ["employee_id"], "no_copy": True, "measure": "net",
                "groupby": ["employee_id", "date_from:month"], "filters": [["ปีนี้", [["date_from", ">=", "@year"]]]],
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "done", "paid"], "print": [["state", "!=", "draft"]],
                         "cols": [["employee_id", "wage", "allowance", "ot_hours", "ot_pay", "bonus", "exempt", "gross"],
                                  ["days", "leave_days", "leave_deduct", "sso", "tax", "other_deduct", "net"]],
                         "tabs": [{"label": "รายการเพิ่ม/หัก", "field": "line_ids", "cols": ["kind", "name", "hours", "times", "amount"]},
                                  {"label": "ยอดสะสมทั้งปี", "fields": ["ytd_income", "ytd_sso", "ytd_tax"]}]}}


class SlipLine(Model):
    _name, _description, _order, _parent = "payroll.slip.line", "รายการเพิ่ม/หัก", "id", "slip_id"
    _access = {"payroll": "crwd", "*": "r"}
    slip_id = Many2one("payroll.slip", required=True, ondelete="cascade")
    kind = Selection([("bonus", "โบนัส/คอมมิชชัน/เงินพิเศษ"), ("ot", "โอที (คิดจากชั่วโมง)"), ("exempt", "เงินได้ไม่เสียภาษี"), ("deduct", "หัก")],
                     "ประเภท", required=True, default="bonus")
    name = Char("รายละเอียด", required=True)
    hours = Float("ชั่วโมงโอที")
    times = Float("เท่า", default=1.5)
    amount = Money("จำนวนเงิน", help="โอทีระบบคำนวณให้")

    def _check(self):
        if self.amount < 0 or self.hours < 0 or not 0 < self.times <= 10:
            raise UserError("จำนวนเงิน ชั่วโมง และจำนวนเท่าต้องไม่ติดลบ")


def load_data(env):
    ensure_accounts(env, [
        ("5200", "เงินเดือนและค่าจ้าง", "expense", "salary"), ("5210", "เงินสมทบประกันสังคม", "expense", "sso_cost"),
        ("2150", "ประกันสังคมค้างนำส่ง", "liability", "sso_due"), ("2160", "ภาษีเงินเดือนค้างนำส่ง (ภ.ง.ด.1)", "liability", "pit_due"),
        ("2170", "เงินหักพนักงานรอจ่ายต่อ", "liability", "payroll_other"), ("2180", "เงินเดือนค้างจ่าย", "liability", "wage_due")])
    for d, top in (("2000-01-01", 15000), ("2026-01-01", 17500), ("2029-01-01", 20000), ("2032-01-01", 23000)):
        env["payroll.sso"].create({"date": d, "wage_max": top})
    for above, rate in ((150000, 5), (300000, 10), (500000, 15), (750000, 20), (1000000, 25), (2000000, 30), (5000000, 35)):
        env["payroll.bracket"].create({"above": above, "rate": rate})


def load_demo(env):
    start = env.today()[:4] + "-01-01"
    for name, wage in (("พนักงานขาย (สาธิต)", 28000), ("พนักงานคลัง (สาธิต)", 15000), ("พนักงานบัญชี (สาธิต)", 45000)):
        env["hr.contract"].create({"employee_id": env["hr.employee"].search([("name", "=", name)]).id, "date_start": start, "wage": wage})


MENUS = [{"id": "payroll", "name": "เงินเดือน", "icon": "wallet", "color": "#4d6b2f", "groups": ["payroll"], "sequence": 52,
          "items": [{"name": "รอบเงินเดือน", "model": "payroll.run"}, {"name": "สลิป", "model": "payroll.slip", "views": ["list", "graph"]},
                    {"name": "สัญญาจ้าง", "model": "hr.contract"}, {"name": "อัตราประกันสังคม", "model": "payroll.sso"},
                    {"name": "ขั้นภาษี", "model": "payroll.bracket"}]},
         {"extend": "hr", "items": [{"name": "สลิปของฉัน", "model": "payroll.slip"}]}]
