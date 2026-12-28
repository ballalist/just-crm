"""สัญญาวางบิลซ้ำ: ออกใบแจ้งหนี้ให้เองทุกเดือน/ปีเมื่อถึงกำหนด"""
import calendar
import datetime
import traceback

from addons.account import check_line, line_amounts, onchange_line
from addons.base import CompanyDoc, add_sequences
from erp.orm import Boolean, Char, Date, Float, Integer, Many2one, Model, Money, One2many, Selection, Text, UserError, action

MANIFEST = {"name": "สัญญาวางบิลซ้ำ", "depends": ["sale"]}
ACC = {"sales": "crwd", "account": "crwd"}


class Subscription(CompanyDoc):
    _name, _description, _order, _access, _log = "sale.subscription", "สัญญาวางบิลซ้ำ", "id desc", ACC, True
    name = Char("เลขที่", readonly=True, copy=False)
    partner_id = Many2one("res.partner", "ลูกค้า", required=True, domain=[["customer", "=", True]])
    date_start = Date("เริ่มวางบิล", required=True, default=lambda e: e.today())
    date_end = Date("สิ้นสุด", help="เว้นว่าง = ต่อเนื่องจนกว่าจะปิดสัญญา")
    every = Integer("ทุกๆ", default=1)
    unit = Selection([("month", "เดือน"), ("year", "ปี")], "หน่วย", default="month", required=True)
    auto_post = Boolean("ลงบัญชีใบแจ้งหนี้ให้เลย", copy=False, help="ไม่เลือก = สร้างเป็นร่างให้ตรวจก่อน ตั้งได้เฉพาะผู้มีสิทธิ์บัญชี")
    user_id = Many2one("res.users", "ผู้ดูแล", default=lambda e: e.uid, ondelete="set null")
    line_ids = One2many("sale.subscription.line", "sub_id", "รายการ")
    rounds = Integer("ออกบิลแล้ว (งวด)", readonly=True, copy=False)
    next_date = Date("วางบิลครั้งถัดไป", compute=lambda s: s._date_of(s.rounds), depends=["date_start", "every", "unit", "rounds"])
    amount_untaxed = Money("ก่อนภาษี", compute=lambda s: sum(l.price_subtotal for l in s.line_ids), depends=["line_ids.price_subtotal"])
    amount_tax = Money("ภาษีมูลค่าเพิ่ม", compute=lambda s: sum(l.price_tax for l in s.line_ids), depends=["line_ids.price_tax"])
    amount_total = Money("รวมต่องวด", compute=lambda s: s.amount_untaxed + s.amount_tax, depends=["amount_untaxed", "amount_tax"])
    monthly = Money("เฉลี่ยต่อเดือน (ก่อนภาษี)", compute=lambda s: s.amount_untaxed / (s.every * (12 if s.unit == "year" else 1)) if s.state == "running" else 0,
                    depends=["amount_untaxed", "every", "unit", "state"])
    invoice_count = Float(compute=lambda s: s.env["account.move"].search_count([("subscription_id", "=", s.id)]))
    note = Text("เงื่อนไข")
    state = Selection([("draft", "ร่าง"), ("running", "ใช้งาน"), ("closed", "ปิดแล้ว")], "สถานะ", default="draft", readonly=True, track=True, copy=False)

    missing = Float("งวดที่บิลถูกยกเลิก/ลบ", compute=lambda s: len(s._gaps()))

    def _gaps(self):
        """งวดที่ผ่านไปแล้วแต่ไม่มีบิลเหลืออยู่"""
        have = {m.sub_round for m in self.env["account.move"].search([("subscription_id", "=", self.id), ("state", "!=", "cancel")])}
        return [n for n in range(self.rounds) if n + 1 not in have]

    def create(self, vals):
        if vals.get("auto_post") and not self.env.has_group("account"):
            raise UserError("เฉพาะผู้มีสิทธิ์บัญชีตั้งให้ลงบัญชีอัตโนมัติได้")
        rec = super().create(vals)
        rec.write({"name": self.env["ir.sequence"].next("SUB", rec.date_start)})
        return rec

    def _date_of(self, n):
        """วันวางบิลงวดที่ n นับจากวันเริ่ม จึงไม่เลื่อนเมื่อผ่านเดือนที่สั้น"""
        d = datetime.date.fromisoformat(self.date_start)
        m = d.month - 1 + n * self.every * (12 if self.unit == "year" else 1)
        y, m = d.year + m // 12, m % 12 + 1
        if y > 9999:
            raise UserError("วันวางบิลไกลเกินไป")
        return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1])).isoformat()

    def _check(self):
        if not 1 <= self.every <= 120:
            raise UserError("รอบวางบิลต้องอยู่ระหว่าง 1 ถึง 120")
        if self.date_end and self.date_end < self.date_start:
            raise UserError("วันสิ้นสุดต้องไม่ก่อนวันเริ่ม")

    def _locked(self):
        return "สัญญานี้ปิดแล้ว แก้ไขไม่ได้" if self.state == "closed" else None

    def _readonly_fields(self):
        return ({"date_start", "every", "unit", "partner_id"} if self.rounds else set()) | (set() if self.env.has_group("account") else {"auto_post"})

    def unlink(self):
        if any(s.state != "draft" for s in self):
            raise UserError("ลบได้เฉพาะร่าง ให้ปิดสัญญาแทน")
        return super().unlink()

    @action
    def action_start(self):
        if self.state != "draft":
            raise UserError("สัญญานี้เริ่มไปแล้ว")
        if self.amount_total <= 0:
            raise UserError("กรุณาเพิ่มรายการที่จะวางบิล")
        self.write({"state": "running"})

    @action
    def action_close(self):
        if self.state != "running":
            raise UserError("ปิดได้เฉพาะสัญญาที่ใช้งานอยู่")
        self.write({"state": "closed"})

    @action
    def action_invoice(self):
        """ออกบิลงวดถัดไปทันที แม้ยังไม่ถึงกำหนด"""
        if self.state != "running":
            raise UserError("สัญญานี้ไม่ได้ใช้งานอยู่")
        if self.date_end and self.next_date > self.date_end:
            raise UserError("ออกบิลครบตามอายุสัญญาแล้ว")
        return {"type": "form", "model": "account.move", "id": self._bill().id}

    @action
    def action_rebill(self):
        """ออกบิลใหม่ให้งวดแรกที่บิลเดิมถูกยกเลิกหรือลบ"""
        gaps = self._gaps()
        if not gaps:
            raise UserError("ทุกงวดที่ผ่านมามีบิลอยู่แล้ว")
        self.env["account.move"].search([("subscription_id", "=", self.id), ("sub_round", "=", gaps[0] + 1)]).write({"replaced": True})
        return {"type": "form", "model": "account.move", "id": self._make(gaps[0]).id}

    def _bill(self):
        m = self._make(self.rounds)
        self.write({"rounds": self.rounds + 1})
        if self.date_end and self.next_date > self.date_end:
            self.write({"state": "closed"})
        return m

    def _make(self, n):
        if self.amount_total <= 0:
            raise UserError("สัญญานี้ไม่มีรายการที่จะวางบิล")
        M, date = self.env["account.move"], self._date_of(n)
        vals = {"move_type": "out_invoice", "partner_id": self.partner_id.id, "origin": self.name, "subscription_id": self.id, "sub_round": n + 1, "date": date,
                "ref": f"งวด {date} ถึง {(datetime.date.fromisoformat(self._date_of(n + 1)) - datetime.timedelta(days=1)).isoformat()}",
                "invoice_line_ids": [{"product_id": l.product_id.id, "name": l.name, "quantity": l.quantity, "price_unit": l.price_unit,
                                      "discount": l.discount, "tax_id": l.tax_id.id} for l in self.line_ids]}
        m = M.create({**vals, **M._onchange(vals, "partner_id")})
        if self.auto_post:
            m.action_post()
        self.message_post(f"ออกใบแจ้งหนี้งวด {date}", kind="log")
        return m

    @action(access="r")
    def view_invoices(self):
        return {"type": "list", "model": "account.move", "name": f"ใบแจ้งหนี้ {self.name}", "domain": [["subscription_id", "=", self.id]]}

    @classmethod
    def views(cls):
        run = [["state", "=", "running"]]
        return {"list": ["name", "partner_id", "next_date", "amount_total", "monthly", "state"], "search": ["name", "partner_id"],
                "groupby": ["partner_id", "state", "user_id"], "measure": "monthly", "filters": [["ใช้งานอยู่", run], ["ถึงกำหนด", [*run, ["next_date", "<=", "@today"]]]],
                "calendar": {"start": "next_date"},
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "running", "closed"],
                         "smart": [{"name": "view_invoices", "label": "ใบแจ้งหนี้", "field": "invoice_count", "groups_model": "account.move"}], "buttons": [
                    {"name": "action_start", "label": "เริ่มสัญญา", "primary": 1, "confirm": "เริ่มสัญญา? ระบบจะออกบิลให้เองทุกงวดที่ถึงกำหนด รวมงวดย้อนหลังนับจากวันเริ่มวางบิล", "when": [["state", "=", "draft"]]},
                    {"name": "action_invoice", "label": "ออกบิลงวดถัดไป", "primary": 1, "when": run},
                    {"name": "action_rebill", "label": "ออกบิลงวดที่ขาด", "confirm": "ออกบิลใหม่แทนใบที่ถูกยกเลิกหรือลบ?", "when": [["missing", ">", 0]]},
                    {"name": "action_close", "label": "ปิดสัญญา", "confirm": "ปิดสัญญานี้? จะไม่ออกบิลอีก", "when": run}],
                    "cols": [["partner_id", "every", "unit", "auto_post", "user_id"], ["date_start", "date_end", "next_date", "rounds", ["missing", [["missing", ">", 0]]], "monthly"]],
                    "tabs": [{"label": "รายการ", "field": "line_ids", "cols": ["product_id", "name", "quantity", "price_unit", "discount", "tax_id", "price_subtotal"]},
                             {"label": "เงื่อนไข", "fields": ["note"]}],
                    "totals": ["amount_untaxed", "amount_tax", "amount_total"]}}


class SubscriptionLine(Model):
    _name, _description, _order, _access, _parent = "sale.subscription.line", "รายการวางบิลซ้ำ", "id", ACC, "sub_id"
    sub_id = Many2one("sale.subscription", required=True, ondelete="cascade")
    product_id = Many2one("product.product", "สินค้า/บริการ", required=True, domain=[["sale_ok", "=", True], ["type", "=", "service"]],
                          help="เฉพาะบริการ สินค้าที่ต้องส่งของให้ใช้ใบสั่งขาย")
    name = Char("รายละเอียด", required=True)
    quantity = Float("จำนวน", default=1)
    price_unit = Money("ราคา/หน่วย")
    discount = Float("ส่วนลด %")
    tax_id = Many2one("account.tax", "ภาษี", domain=[["use", "=", "sale"]])
    price_subtotal = Money("จำนวนเงิน", compute=lambda l: line_amounts(l.quantity, l.price_unit, l.discount, l.tax_id)[0],
                           depends=["quantity", "price_unit", "discount", "tax_id"])
    price_tax = Money("ภาษี", compute=lambda l: line_amounts(l.quantity, l.price_unit, l.discount, l.tax_id)[1],
                      depends=["quantity", "price_unit", "discount", "tax_id"])

    def _check(self):
        check_line(self, self.quantity)
        if self.product_id.type != "service":
            raise UserError("สัญญาวางบิลซ้ำใช้ได้เฉพาะบริการ")

    def _onchange(self, vals, field):
        return onchange_line(self.env, vals, field, "sale")


class InvoiceSubscription(Model):
    _inherit = "account.move"
    subscription_id = Many2one("sale.subscription", "สัญญา", readonly=True, copy=False, ondelete="set null")
    sub_round = Integer(readonly=True, copy=False)


def bill_due(env):
    """งานรายวัน: ออกบิลทุกงวดที่ถึงกำหนด สัญญาหนึ่งพลาดไม่กระทบสัญญาอื่น"""
    for s in env["sale.subscription"].search([("state", "=", "running"), ("company_id", "=", env.company.id)], "id"):
        for _ in range(120):
            if s.state != "running" or s.next_date > env.today() or (s.date_end and s.next_date > s.date_end):
                break
            env.sql("SAVEPOINT bill")
            try:
                s._bill()
            except Exception as e:
                env.sql("ROLLBACK TO bill")
                env.cache.clear()
                if not isinstance(e, UserError):
                    traceback.print_exc()
                s.message_post(f"ออกบิลอัตโนมัติไม่สำเร็จ: {e if isinstance(e, UserError) else 'ข้อผิดพลาดภายในระบบ'}", kind="log")
                break
            finally:
                env.sql("RELEASE bill")


CRON = [bill_due]


def load_data(env):
    add_sequences(env, [("SUB", "สัญญาวางบิลซ้ำ", "SUB/{year}/", 4)])


_items = [{"name": "สัญญาวางบิลซ้ำ", "model": "sale.subscription", "views": ["list", "calendar", "graph"]}]
MENUS = [{"extend": "sale", "items": _items}, {"extend": "account", "items": _items}]
