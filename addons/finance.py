"""การเงินเพิ่มเติม: กระทบยอดธนาคาร และบัญชีสินค้าคงเหลือแบบต่อเนื่อง (perpetual)"""
import csv
import datetime
import io

from addons.account import ensure_accounts, post_entry, signed_lines
from addons.base import CompanyDoc, add_sequences
from erp.orm import (Char, Date, Many2one, Model, Money, One2many, Selection, Text, UserError, action, money)

MANIFEST = {"name": "การเงินและธนาคาร", "depends": ["purchase"]}
ACC = {"account": "crwd"}


class Statement(CompanyDoc):
    _name, _description, _order, _access, _log = "bank.statement", "กระทบยอดธนาคาร", "date desc, id desc", ACC, True
    name = Char("ชื่อ", required=True, default=lambda e: f"รายการเดินบัญชี {e.today()[:7]}")
    journal_id = Many2one("account.journal", "บัญชีธนาคาร", required=True, domain=[["type", "=", "cash"]],
                          default=lambda e: e["account.journal"].of("cash"))
    date = Date("ณ วันที่", required=True, default=lambda e: e.today())
    balance_start = Money("ยอดยกมา")
    balance_end = Money("ยอดยกไปตามธนาคาร")
    line_ids = One2many("bank.statement.line", "statement_id", "รายการ", copy=False)
    computed_end = Money("ยอดยกไปคำนวณได้", compute=lambda s: s.balance_start + sum(l.amount for l in s.line_ids),
                         depends=["balance_start", "line_ids.amount"])
    csv_text = Text("วางรายการจากธนาคาร (CSV)", copy=False, help="บรรทัดละ วันที่,รายละเอียด,จำนวนเงิน เช่น 2026-12-28,ค่าธรรมเนียม,-25 (เงินออกติดลบ)")
    state = Selection([("draft", "กำลังทำ"), ("done", "กระทบยอดแล้ว")], "สถานะ", default="draft", readonly=True, track=True, copy=False)

    def _locked(self):
        return "กระทบยอดแล้ว แก้ไขไม่ได้" if self.state == "done" else None

    def _check(self):
        if self.journal_id.type != "cash":
            raise UserError("ต้องเลือกสมุดเงินสด/ธนาคาร")

    def unlink(self):
        if any(s.state == "done" for s in self):
            raise UserError("ลบใบที่กระทบยอดแล้วไม่ได้ ให้เปิดกลับก่อน")
        return super().unlink()

    @action
    def action_import(self):
        self._need_draft()
        rows = [r for r in csv.reader(io.StringIO(self.csv_text.strip())) if any(c.strip() for c in r)]
        lines = []
        for i, r in enumerate(rows):
            try:
                if any(c.strip() for c in r[3:]):       # มักเกิดจากจำนวนเงินมีจุลภาคแต่ไม่ได้ใส่เครื่องหมายคำพูด
                    raise ValueError
                day = datetime.date.fromisoformat(r[0].strip()).isoformat()
                lines.append({"date": day, "name": r[1].strip() or "-", "amount": float(r[2].replace(",", ""))})
            except (ValueError, IndexError):
                if i or any(c.isdigit() for c in r[0]):       # บรรทัดแรกอาจเป็นหัวตาราง
                    raise UserError(f"บรรทัดที่ {i + 1} อ่านไม่ได้ ต้องเป็น วันที่ (ปปปป-ดด-วว),รายละเอียด,จำนวนเงิน")
        if not lines:
            raise UserError("ไม่พบรายการให้นำเข้า")
        self.write({"line_ids": lines, "csv_text": None})

    def _need_draft(self):
        if self.state != "draft":
            raise UserError("ใบนี้กระทบยอดแล้ว")

    @action
    def action_match(self):
        """จับคู่อัตโนมัติเมื่อยอดตรงกันและวันที่ห่างไม่เกิน 10 วัน เลือกวันที่ใกล้ที่สุด"""
        self._need_draft()
        gap = lambda a, b: abs((datetime.date.fromisoformat(a) - datetime.date.fromisoformat(b)).days)
        free = list(self.env["account.move.line"].search([
            ("account_id", "=", self.journal_id.account_id.id), ("reconciled", "=", False),
            ("move_id.state", "=", "posted"), ("move_id.company_id", "=", self.company_id.id)]))
        used = {l.aml_id.id for l in self.line_ids}
        n = 0
        for l in self.line_ids:
            if l.aml_id or l.account_id:
                continue
            fit = [a for a in free if a.id not in used and money(a.debit - a.credit) == l.amount and gap(a.move_id.date, l.date) <= 10]
            if fit:
                best = min(fit, key=lambda a: (gap(a.move_id.date, l.date), a.id))
                used.add(best.id)
                l.write({"aml_id": best.id})
                n += 1
        self.message_post(f"จับคู่อัตโนมัติ {n} รายการ", kind="log")

    @action
    def action_done(self):
        self._need_draft()
        if not self.line_ids:
            raise UserError("ยังไม่มีรายการ")
        left = [l for l in self.line_ids if not l.aml_id and not l.account_id]
        if left:
            raise UserError(f"เหลือ {len(left)} รายการที่ยังไม่จับคู่ ให้เลือกรายการบัญชี หรือบัญชีที่จะลง")
        if self.computed_end != self.balance_end:
            raise UserError(f"ยอดยกไปไม่ตรง: คำนวณได้ {self.computed_end:,.2f} แต่ธนาคารแจ้ง {self.balance_end:,.2f}")
        for l in self.line_ids:
            if not l.aml_id:
                l._book()
            l._check()
            l.aml_id.write({"reconciled": True})
        self.write({"state": "done"})

    @action
    def action_reopen(self):
        if self.state != "done":
            raise UserError("ใบนี้ยังไม่ได้กระทบยอด")
        for l in self.line_ids:
            l.aml_id.write({"reconciled": False})
        self.write({"state": "draft"})

    @classmethod
    def views(cls):
        draft = [["state", "=", "draft"]]
        return {"list": ["name", "journal_id", "date", "balance_start", "balance_end", "state"], "no_copy": True,
                "form": {"title": "name", "status": "state", "status_values": ["draft", "done"], "buttons": [
                    {"name": "action_done", "label": "ยืนยันการกระทบยอด", "primary": 1, "when": draft},
                    {"name": "action_match", "label": "จับคู่อัตโนมัติ", "when": draft},
                    {"name": "action_import", "label": "นำเข้า CSV", "when": [*draft, ["csv_text", "!=", ""]]},
                    {"name": "action_reopen", "label": "เปิดกลับ", "confirm": "เปิดใบกระทบยอดกลับมาแก้ไข?", "when": [["state", "=", "done"]]}],
                    "cols": [["journal_id", "date"], ["balance_start", "balance_end", "computed_end"]],
                    "tabs": [{"label": "รายการ", "field": "line_ids", "cols": ["date", "name", "amount", "aml_id", "account_id"]},
                             {"label": "นำเข้า CSV", "fields": ["csv_text"], "when": draft}]}}


class StatementLine(Model):
    _name, _description, _order, _access, _parent = "bank.statement.line", "รายการเดินบัญชี", "date, id", ACC, "statement_id"
    statement_id = Many2one("bank.statement", required=True, ondelete="cascade")
    date = Date("วันที่", required=True, default=lambda e: e.today())
    name = Char("รายละเอียด", required=True)
    amount = Money("จำนวนเงิน", help="เงินเข้าเป็นบวก เงินออกติดลบ")
    aml_id = Many2one("account.move.line", "ตรงกับรายการบัญชี", unique=True,
                      domain=[["reconciled", "=", False], ["account_id.type", "=", "asset"], ["move_id.state", "=", "posted"]])
    account_id = Many2one("account.account", "หรือลงบัญชีใหม่ที่", help="เช่น ค่าธรรมเนียม ดอกเบี้ย ระบบจะลงบัญชีให้เมื่อยืนยัน")

    def _check(self):
        for l in self:
            a = l.aml_id
            if not l.amount:
                raise UserError("จำนวนเงินต้องไม่เป็น 0")
            if a and (a.account_id != l.statement_id.journal_id.account_id or a.move_id.state != "posted"
                      or a.move_id.company_id != l.statement_id.company_id):
                raise UserError(f"“{a.display_name}” ไม่ใช่รายการที่ลงบัญชีแล้วของธนาคารนี้")
            if a and money(a.debit - a.credit) != l.amount:
                raise UserError(f"ยอดของ “{a.display_name}” ไม่ตรงกับรายการธนาคาร {l.amount:,.2f}")

    def _book(self):
        j = self.statement_id.journal_id
        e = self.env["account.move"].create({"move_type": "entry", "date": self.date, "ref": self.name, "journal_id": j.id,
                                             "line_ids": signed_lines([(j.account_id, self.amount), (self.account_id, -self.amount)], self.name)})
        e.action_post()
        self.write({"aml_id": e.line_ids[0].id})


class MoveLineLabel(Model):
    _inherit = "account.move.line"

    def _display(self):
        return f"{self.move_id.name or 'ร่าง'} {self.move_id.partner_id.name} {self.debit - self.credit:,.2f}".replace("  ", " ")


# ------------------------------------------------ บัญชีสินค้าคงเหลือแบบต่อเนื่อง
class CompanyValuation(Model):
    _inherit = "res.company"
    valuation = Selection([("periodic", "สิ้นงวด (ปรับยอดเอง)"), ("perpetual", "ต่อเนื่อง (ลงบัญชีทุกครั้งที่ของเคลื่อนไหว)")],
                          "บัญชีสินค้าคงเหลือ", default="periodic", required=True,
                          help="เปลี่ยนแล้วมีผลกับการเคลื่อนไหวหลังจากนี้ ควรปรับยอดสินค้าคงเหลือให้ตรงก่อน")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][0].append("valuation")
        return v


# บัญชีคู่ของสินค้าคงเหลือ แยกตามประเภทปลายทาง/ต้นทาง
COUNTER = {"supplier": "grni", "customer": "cogs", "inventory": "stock_diff", "production": "wip"}


class MoveValuation(Model):
    _inherit = "stock.move"

    def _on_done(self):
        super()._on_done()
        if self.env.company.valuation != "perpetual":
            return
        acc, by = self.env["account.account"], {}

        def add(tag, v):
            by[tag] = by.get(tag, 0) + v
        for m in self:
            a, b = (COUNTER.get(l.usage, "stock") for l in (m.location_id, m.location_dest_id))
            v = money(m.qty_done * m.unit_cost)
            if a != b:
                add(b, v)
                add(a, -v)
            cost = m._incoming_cost() if b == "grni" else None
            if cost is not None:        # คืนผู้ขาย: ของออกตามต้นทุนเฉลี่ย แต่ล้างรอวางบิลตามราคาซื้อ
                diff = money(m.qty_done * cost) - v
                add("grni", diff)
                add("price_diff", -diff)
        rows = [(acc.by_tag(t), money(v)) for t, v in by.items() if money(v)]
        if rows:
            ref = self[0].picking_id.name or self[0].note or "ปรับสต๊อก"
            post_entry(self.env, self.env.today(), f"สินค้า {ref}", rows, "ความเคลื่อนไหวของสินค้า ให้คืนสินค้าหรือปรับสต๊อกแทน")


class BillLineValuation(Model):
    _inherit = "account.invoice.line"

    def _account_tag(self, tag):
        """บิลของสินค้าที่รับเข้าแล้ว ล้างบัญชีรับของรอวางบิลแทนการลงซื้อสินค้า"""
        if tag == "expense" and self.purchase_line_id and self.product_id.type == "goods" and self.env.company.valuation == "perpetual":
            return "grni"
        return super()._account_tag(tag)


class BillVariance(Model):
    _inherit = "account.move"

    def _adjust_rows(self, rows, sign):
        """ราคาในบิลต่างจากต้นทุนที่รับเข้า: ล้างรอวางบิลตามที่รับไว้ ส่วนต่างลงผลต่างราคาซื้อ"""
        super()._adjust_rows(rows, sign)
        acc = self.env["account.account"]
        lines = [l for l in self.invoice_line_ids if l.purchase_line_id and l.account_id.tag == "grni"]
        if not lines:
            return
        grni, var = lines[0].account_id.id, acc.by_tag("price_diff").id
        others = sum(l.price_subtotal for l in self.invoice_line_ids if l not in lines and l.account_id.id == grni)
        want = money(sign * (sum(money(l.quantity * l.purchase_line_id._unit_cost()) for l in lines) + others * self.currency_rate))
        rows[var] = money(rows.get(var, 0) + rows[grni] - want)
        rows[grni] = want


def load_data(env):
    for m in env["account.move"].search([("state", "=", "posted"), ("move_type", "!=", "entry")]):
        m.write({"tax_base": m._claimable_tax()})
    add_sequences(env, [("WHT", "หนังสือรับรองหัก ณ ที่จ่าย", "WHT/{year}/", 5), ("PACK", "แพ็กเกจ", "PACK/", 5)])
    ensure_accounts(env, [
        ("1140", "สินค้าคงเหลือ", "asset", "stock"), ("1145", "งานระหว่างทำ", "asset", "wip"),
        ("1160", "ภาษีถูกหัก ณ ที่จ่าย", "asset", "wht_in"), ("2120", "รับสินค้ารอวางบิล", "liability", "grni"),
        ("2140", "ภาษีหัก ณ ที่จ่ายค้างนำส่ง", "liability", "wht_out"), ("4900", "กำไร(ขาดทุน)จากอัตราแลกเปลี่ยน", "income", "fx"),
        ("5000", "ต้นทุนขาย", "expense", "cogs"), ("5110", "ผลต่างจากการนับสินค้า", "expense", "stock_diff"), ("5120", "ผลต่างราคาซื้อ", "expense", "price_diff"),
        ("5950", "ค่าธรรมเนียมธนาคาร", "expense", "bank_fee"), ("5960", "เงินสดขาด/เกิน", "expense", "cash_diff")])


MENUS = [{"extend": "account", "items": [{"name": "กระทบยอดธนาคาร", "model": "bank.statement"}, {"name": "สกุลเงิน", "model": "res.currency"}]}]
