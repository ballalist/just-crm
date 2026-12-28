"""บัญชี: ผังบัญชี ใบแจ้งหนี้ ใบลดหนี้ รับ/จ่ายชำระ สมุดรายวันแบบบัญชีคู่ และงบการเงิน"""
import datetime
from decimal import Decimal

from addons.base import CompanyDoc, add_sequences
from erp.orm import (Boolean, Char, Date, Float, Many2many, Many2one, Model, Money, One2many, Rate, Selection, Text, UserError,
                     action, money)

MANIFEST = {"name": "บัญชี", "depends": ["product", "currency"]}
READ = {"account": "crwd", "sales": "r", "purchase": "r"}


def line_amounts(qty, price, discount=0, tax=None):
    """(ก่อนภาษี, ภาษี) ปัดเศษรายบรรทัด รองรับราคารวมภาษี"""
    D = lambda x: Decimal(str(x or 0))
    gross = D(qty) * D(price) * (100 - D(discount)) / 100
    if not tax:
        return money(gross), 0.0
    rate = D(tax.total_rate) / 100
    if tax.price_include:
        total = money(gross)
        base = money(D(total) / (1 + rate))
        return base, money(total - base)
    base = money(gross)
    return base, money(D(base) * rate)


def check_line(line, qty):
    if qty <= 0:
        raise UserError("จำนวนต้องมากกว่า 0")
    if line.price_unit < 0:
        raise UserError("ราคาต่อหน่วยติดลบไม่ได้")
    if not 0 <= line.discount <= 100:
        raise UserError("ส่วนลดต้องอยู่ระหว่าง 0 ถึง 100%")


def onchange_line(env, vals, field, use):
    """ใช้ร่วมกันโดยบรรทัดขาย ซื้อ และใบแจ้งหนี้"""
    pid = lambda v: v[0] if isinstance(v, list) else v
    out = {}
    if field == "product_id" and vals.get("product_id"):
        p = env["product.product"].browse(pid(vals["product_id"]))
        tax = p.sale_tax_id if use == "sale" else p.purchase_tax_id
        parent = vals.get("_parent") or {}
        rate = env["res.currency"].browse(pid(parent.get("currency_id"))).rate_on(parent.get("date"))
        price = p.list_price if use == "sale" else p.standard_price
        out = {"name": p.full_name, "price_unit": money(price / rate), "tax_id": tax.id}
    v = {**vals, **out}
    tax = env["account.tax"].browse(pid(v.get("tax_id")))
    qty = v.get("quantity", 1)
    out["price_subtotal"], out["price_tax"] = line_amounts(qty, v.get("price_unit"), v.get("discount"), tax)
    return out


ONES = ["", "หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า"]
UNITS = ["", "สิบ", "ร้อย", "พัน", "หมื่น", "แสน"]


def _read(n):
    if n >= 1_000_000:
        return _read(n // 1_000_000) + "ล้าน" + (_read(n % 1_000_000) if n % 1_000_000 else "")
    s, out = str(n), ""
    for i, ch in enumerate(s):
        d, pos = int(ch), len(s) - i - 1
        if not d:
            continue
        if pos == 1 and d <= 2:
            out += ("ยี่" if d == 2 else "") + "สิบ"
        elif pos == 0 and d == 1 and len(s) > 1:
            out += "เอ็ด"
        else:
            out += ONES[d] + UNITS[pos]
    return out


def baht_text(x):
    satang = int(round(money(abs(x)) * 100))
    b, s = divmod(satang, 100)
    return (_read(b) or "ศูนย์") + "บาท" + (_read(s) + "สตางค์" if s else "ถ้วน")


def document_text(doc, title, lines, extra=()):
    """เนื้อหาอีเมลของเอกสาร"""
    cur = doc.currency_id.name or "บาท"
    rows = [f"- {l.name}  {l.quantity:g} x {l.price_unit:,.2f} = {l.price_subtotal:,.2f}" for l in lines]
    return "\n".join([f"เรียน {doc.partner_id.name}", "", f"{title} เลขที่ {doc.name} วันที่ {doc.date}", "", *rows, "",
                      f"ก่อนภาษี {doc.amount_untaxed:,.2f}", f"ภาษี {doc.amount_tax:,.2f}", f"รวมทั้งสิ้น {doc.amount_total:,.2f} {cur}",
                      *(f"{k} {v}" for k, v in extra if v), "", doc.env.company.name, doc.env.company.phone])


class Account(Model):
    _name, _description, _order = "account.account", "ผังบัญชี", "code"
    _name_fields = ("code", "name")
    _access = {"account": "crwd", "sales": "r", "purchase": "r"}
    code = Char("รหัส", required=True, unique=True)
    name = Char("ชื่อบัญชี", required=True)
    type = Selection([("asset", "สินทรัพย์"), ("liability", "หนี้สิน"), ("equity", "ทุน"),
                      ("income", "รายได้"), ("expense", "ค่าใช้จ่าย")], "ประเภท", required=True)
    tag = Char("บทบาทในระบบ", readonly=True, copy=False, help="บัญชีที่ระบบใช้ลงรายการอัตโนมัติ")

    def _display(self):
        return f"{self.code} {self.name}"

    def by_tag(self, tag):
        a = self.env.sudo()["account.account"].search([("tag", "=", tag)], limit=1)
        if not a:
            raise UserError(f"ผังบัญชีไม่มีบัญชีสำหรับ {tag}")
        return a

    def unlink(self):
        if any(a.tag for a in self):
            raise UserError("ลบบัญชีที่ระบบใช้ลงรายการอัตโนมัติไม่ได้")
        return super().unlink()

    @classmethod
    def views(cls):
        return {"list": ["code", "name", "type"], "search": ["code", "name"], "groupby": ["type"],
                "form": {"title": "name", "cols": [["code", "type"], ["tag"]]}}


class Tax(Model):
    _name, _description, _order = "account.tax", "ภาษี", "id"
    _access = {"*": "r", "account": "crwd"}
    name = Char("ชื่อ", required=True)
    rate = Float("อัตรา (%)")
    use = Selection([("sale", "ขาย"), ("purchase", "ซื้อ")], "ใช้กับ", required=True, default="sale")
    price_include = Boolean("ราคารวมภาษีแล้ว")
    account_id = Many2one("account.account", "บัญชีภาษี", help="เว้นว่าง = ภาษีซื้อ/ภาษีขายตามปกติ")
    claimable = Float("ขอคืนได้ (%)", default=100, help="ส่วนที่ขอคืนไม่ได้จะรวมเป็นค่าใช้จ่ายของรายการนั้น")
    child_ids = Many2many("account.tax", "ประกอบด้วยภาษี", help="ภาษีแบบกลุ่ม อัตรารวมเท่ากับผลบวกของภาษีย่อย")

    @property
    def total_rate(self):
        return sum(t.rate for t in self.child_ids) if self.child_ids else self.rate

    def split(self, amount):
        """แยกยอดภาษีเป็น [(ภาษี, ยอดลงบัญชีภาษี, ยอดที่เป็นค่าใช้จ่าย)] เศษปัดอยู่ที่ตัวสุดท้าย"""
        if not self or not amount:
            return []
        parts, left = [], amount
        every = list(self.child_ids) or [self]
        taxes = [t for t in every if t.rate] or every[:1]      # อัตราอาจถูกแก้เป็น 0 หลังออกเอกสาร
        total = sum(t.rate for t in taxes)
        for i, t in enumerate(taxes):
            v = left if i == len(taxes) - 1 else money(amount * t.rate / total)
            left = money(left - v)
            keep = money(v * t.claimable / 100)
            parts.append((t, keep, money(v - keep)))
        return parts

    def _check(self):
        if not 0 <= self.rate <= 100 or not 0 <= self.claimable <= 100:
            raise UserError("อัตราภาษีและส่วนที่ขอคืนได้ต้องอยู่ระหว่าง 0 ถึง 100")
        if self.use == "sale" and self.claimable != 100:
            raise UserError("สัดส่วนขอคืนใช้กับภาษีซื้อเท่านั้น")
        if any(t.child_ids or t.use != self.use or t == self for t in self.child_ids):
            raise UserError("ภาษีย่อยต้องเป็นภาษีเดี่ยวและใช้กับฝั่งเดียวกัน")
        if self.child_ids and self.search_count([("child_ids", "=", self.id)]):
            raise UserError("ภาษีนี้เป็นภาษีย่อยของกลุ่มอื่นอยู่")
        if self.search_count([("child_ids", "=", self.id), ("use", "!=", self.use)]):
            raise UserError("ภาษีนี้อยู่ในกลุ่มของอีกฝั่ง เปลี่ยนประเภทไม่ได้")

    @classmethod
    def views(cls):
        return {"list": ["name", "rate", "use", "price_include"],
                "form": {"title": "name", "cols": [["rate", "use", "child_ids"], ["price_include", "account_id", "claimable"]]}}


class Journal(CompanyDoc):
    _name, _description, _order = "account.journal", "สมุดรายวัน", "id"
    _access = {"*": "r", "account": "crwd"}
    name = Char("ชื่อ", required=True)
    type = Selection([("sale", "ขาย"), ("purchase", "ซื้อ"), ("cash", "เงินสด/ธนาคาร"), ("general", "ทั่วไป")],
                     "ประเภท", required=True)
    account_id = Many2one("account.account", "บัญชีเงิน", domain=[["type", "=", "asset"]])

    def of(self, *types):
        """สมุดรายวันแรกของบริษัทปัจจุบัน"""
        return self.env.sudo()["account.journal"].search([("type", "in", types), ("company_id", "=", self.env.company.id)], "id", 1)

    def _check(self):
        if self.type == "cash" and not self.account_id:
            raise UserError("สมุดเงินสด/ธนาคารต้องกำหนดบัญชีเงิน")

    @classmethod
    def views(cls):
        return {"list": ["name", "type", "account_id"], "form": {"title": "name", "cols": [["type"], ["account_id"]]}}


class ProductTax(Model):
    _inherit = "product.product"
    sale_tax_id = Many2one("account.tax", "ภาษีขาย", domain=[["use", "=", "sale"]],
                           default=lambda e: e["account.tax"].search([("use", "=", "sale")], limit=1))
    purchase_tax_id = Many2one("account.tax", "ภาษีซื้อ", domain=[["use", "=", "purchase"]],
                               default=lambda e: e["account.tax"].search([("use", "=", "purchase")], limit=1))

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1][2:2] = ["sale_tax_id", "purchase_tax_id"]
        return v


TYPES = [("out_invoice", "ใบแจ้งหนี้"), ("in_invoice", "บิลผู้ขาย"), ("out_refund", "ใบลดหนี้ลูกค้า"),
         ("in_refund", "ใบลดหนี้ผู้ขาย"), ("entry", "รายการบัญชี")]


def _residual(m):
    if m.state != "posted" or m.move_type == "entry":
        return 0
    paid = sum(p.amount for p in m.payment_ids if p.state == "posted")
    refunds = sum(r.applied_amount for r in m.refund_ids if r.state == "posted")
    return money(m.amount_total - paid - refunds - m.applied_amount - sum(a.amount for a in m.allocation_ids))


def _payment_state(m):
    if m.state != "posted" or m.move_type == "entry":
        return None
    if m.amount_residual <= 0:
        paid = bool(m.allocation_ids) or any(p.state == "posted" for p in m.payment_ids)
        refunded = any(r.state == "posted" and r.applied_amount for r in m.refund_ids)
        return "reversed" if refunded and not paid else "paid"
    return "partial" if m.amount_residual < m.amount_total else "not_paid"


class CurrencyDoc(CompanyDoc):
    """เอกสารที่ออกเป็นสกุลเงินอื่นได้ สกุลหลักของระบบคือบาท (เว้นว่าง)"""
    _in_base = ("amount_base", "applied_base", "tax_base", "settled_base")
    currency_id = Many2one("res.currency", "สกุลเงิน", help="เว้นว่าง = บาท")
    currency_rate = Rate("อัตราแลกเปลี่ยน", compute=lambda d: d._rate(), depends=["currency_id", "date"])

    def _rate(self):
        return self.currency_id.rate_on(self.date)


class Move(CurrencyDoc):
    _name, _description, _order = "account.move", "เอกสารบัญชี", "date desc, id desc"
    _access, _log = READ, True
    _name_fields = ("name", "ref")
    name = Char("เลขที่", readonly=True, copy=False)
    move_type = Selection(TYPES, "ประเภท", required=True, create_only=True, default="entry")
    state = Selection([("draft", "ร่าง"), ("posted", "ลงบัญชีแล้ว"), ("cancel", "ยกเลิก")], "สถานะ",
                      default="draft", readonly=True, track=True, copy=False)
    partner_id = Many2one("res.partner", "คู่ค้า", track=True)
    date = Date("วันที่เอกสาร", required=True, default=lambda e: e.today(), copy=False)
    due_date = Date("ครบกำหนด", copy=False)
    ref = Char("อ้างอิง")
    origin = Char("ที่มา", readonly=True, copy=False)
    journal_id = Many2one("account.journal", "สมุดรายวัน", readonly=True)
    invoice_line_ids = One2many("account.invoice.line", "move_id", "รายการ")
    line_ids = One2many("account.move.line", "move_id", "รายการบัญชี")
    payment_ids = One2many("account.payment", "move_id", "การชำระ", readonly=True, copy=False)
    reversed_id = Many2one("account.move", "ลดหนี้จาก", readonly=True, copy=False)
    refund_ids = One2many("account.move", "reversed_id", "ใบลดหนี้", readonly=True, copy=False)
    applied_amount = Money("หักกับใบเดิม", readonly=True, copy=False)
    applied_base = Money("หักกับใบเดิม (บาท)", readonly=True, copy=False)
    tax_base = Money("ภาษีที่ลงบัญชี (บาท)", readonly=True, copy=False)
    amount_untaxed = Money("ก่อนภาษี", compute=lambda m: sum(l.price_subtotal for l in m.invoice_line_ids),
                           depends=["invoice_line_ids.price_subtotal"])
    amount_tax = Money("ภาษีมูลค่าเพิ่ม", compute=lambda m: sum(l.price_tax for l in m.invoice_line_ids),
                       depends=["invoice_line_ids.price_tax"])
    amount_total = Money("รวมทั้งสิ้น", compute=lambda m: m.amount_untaxed + m.amount_tax if m.move_type != "entry"
                         else sum(l.debit for l in m.line_ids),
                         depends=["amount_untaxed", "amount_tax", "line_ids.debit", "move_type"])
    amount_residual = Money("ค้างชำระ", compute=_residual, depends=[
        "amount_total", "state", "applied_amount", "payment_ids.amount", "payment_ids.state",
        "refund_ids.applied_amount", "refund_ids.state", "allocation_ids.amount"])
    payment_state = Selection([("not_paid", "ยังไม่ชำระ"), ("partial", "ชำระบางส่วน"), ("paid", "ชำระแล้ว"), ("reversed", "ลดหนี้เต็มจำนวน")],
                              "การชำระ", compute=_payment_state, depends=[
                                  "amount_residual", "amount_total", "state", "payment_ids.state", "refund_ids.applied_amount", "refund_ids.state",
                                  "allocation_ids.amount"])
    amount_base = Money("ยอดเงินบาท", compute=lambda m: m.amount_total * m.currency_rate, depends=["amount_total", "currency_rate"])
    allocation_ids = One2many("account.allocation", "move_id", "หักจากเงินที่ชำระไว้", readonly=True, copy=False)
    amount_text = Char("จำนวนเงิน (ตัวอักษร)", compute=lambda m: "" if m.currency_id else baht_text(m.amount_total))
    note = Text("หมายเหตุ")
    replaced = Boolean(readonly=True, copy=False)       # งานในใบนี้ย้ายไปวางบิลในใบอื่นแล้ว
    source = Char("ระบบสร้างจาก", readonly=True, copy=False)

    def _rate(self):        # ใบลดหนี้ใช้อัตราเดียวกับใบเดิม
        return self.reversed_id.currency_rate if self.reversed_id else super()._rate()

    def _party_base(self):
        """ยอดบาทของลูกหนี้/เจ้าหนี้ที่ยังไม่ถูกตัด"""
        party = self.env["account.account"].by_tag("receivable" if self.move_type.startswith("out_") else "payable")
        total = abs(sum(l.debit - l.credit for l in self.line_ids if l.account_id == party))
        used = sum(p.settled_base or p.amount for p in self.payment_ids if p.state == "posted")
        used += sum(a.settled_base for a in self.allocation_ids)
        used += sum(r.applied_base or r.applied_amount for r in self.refund_ids if r.state == "posted")
        return money(total - used - (self.applied_base or self.applied_amount))

    def _settle_base(self, amount):
        return self._party_base() if amount == self.amount_residual else money(amount * self.currency_rate)

    def _display(self):
        return self.name or f"{dict(TYPES).get(self.move_type)} ร่าง #{self.id}"

    def _locked(self):
        return None if self.state == "draft" else "เอกสารนี้ลงบัญชีหรือยกเลิกแล้ว แก้ไขไม่ได้"

    def create(self, vals):
        rec = super().create(vals)
        kind = {"out_invoice": "sale", "out_refund": "sale", "in_invoice": "purchase", "in_refund": "purchase"}
        if not rec.journal_id:
            j = self.env["account.journal"].of(kind.get(rec.move_type, "general"))
            rec.write({"journal_id": j.id})
        return rec

    def _onchange(self, vals, field):
        pid = vals.get("partner_id")
        if field in (None, "partner_id", "date") and pid and vals.get("date"):
            p = self.env["res.partner"].browse(pid[0] if isinstance(pid, list) else pid)
            d = datetime.date.fromisoformat(vals["date"]) + datetime.timedelta(days=p.payment_days)
            return {"due_date": d.isoformat()}
        return {}

    def unlink(self):
        if any(m.name for m in self):
            raise UserError("ลบเอกสารที่ออกเลขที่แล้วไม่ได้ ให้ใช้ใบลดหนี้หรือกลับรายการแทน")
        return super().unlink()

    def _claimable_tax(self):
        """ภาษีเป็นบาทของเอกสารที่ลงบัญชีก่อนระบบเก็บยอดนี้ (ใช้ตอนอัปเกรด)"""
        return money(self.currency_rate * sum(keep for l in self.invoice_line_ids for _, keep, _ in l.tax_id.split(l.price_tax)))

    def _made_by(self):
        """เอกสารที่สร้างรายการบัญชีนี้ (ต้องแก้ที่ต้นทาง) โมดูลอื่นต่อเติมได้"""
        if self.env["account.payment"].search_count([("entry_id", "=", self.id)]):
            return "การรับ/จ่ายชำระ ให้ยกเลิกที่เอกสารชำระ"
        if self.env["account.allocation"].search_count([("entry_id", "=", self.id)]):
            return "การจับคู่เงินที่ชำระไว้ ให้ยกเลิกการจับคู่ที่เอกสารชำระ"
        return self.source

    def _still_billed(self):
        """ใบนี้ยังมีผลเรียกเก็บอยู่ไหม: ยกเลิกหรือลดหนี้เต็มจำนวนแล้ว = ไม่"""
        back = sum(r.amount_total for r in self.refund_ids if r.state == "posted")
        return self.state != "cancel" and not (self.state == "posted" and back >= self.amount_total)

    def _check_source(self):
        why = self._made_by()
        if why:
            raise UserError(f"รายการนี้มาจาก{why}")

    def _reverse_entry(self):
        return self.create({"move_type": "entry", "ref": f"กลับรายการ {self.name}", "line_ids": [
            {"account_id": l.account_id.id, "name": l.name, "debit": l.credit, "credit": l.debit} for l in self.line_ids]})

    def _adjust_rows(self, rows, sign):
        """โมดูลอื่นปรับยอดบาทต่อบัญชีก่อนลงบัญชีใบแจ้งหนี้"""

    def _check_period(self):
        lock = self.env.company.lock_date
        if lock and self.date <= lock:
            raise UserError(f"ปิดงวดบัญชีถึง {lock} แล้ว")

    def _entry_lines(self):
        """บัญชีคู่ของใบแจ้งหนี้: จำนวนบวก = เดบิต"""
        acc = self.env["account.account"]
        out = self.move_type.startswith("out_")
        sign = (-1 if out else 1) * (-1 if self.move_type.endswith("refund") else 1)
        by, taxes = {}, set()
        for l in self.invoice_line_ids:
            by[l.account_id.id] = by.get(l.account_id.id, 0) + l.price_subtotal
            for t, keep, cost in l.tax_id.split(l.price_tax):
                a = (t.account_id or acc.by_tag("tax_out" if out else "tax_in")).id
                taxes.add(a)
                by[a] = by.get(a, 0) + keep
                by[l.account_id.id] += cost
        party = acc.by_tag("receivable" if out else "payable").id
        rows = {a: money(sign * v * self.currency_rate) for a, v in by.items()}
        self.write({"tax_base": abs(sum(rows[a] for a in taxes))})
        self._adjust_rows(rows, sign)
        inv = self.reversed_id
        if inv and self.applied_amount == self.amount_total == inv.amount_residual:
            fx = acc.by_tag("fx").id if inv.currency_id else 0     # เศษสตางค์ของใบลดหนี้งวดสุดท้าย
            if fx:
                rows[fx] = money(rows.get(fx, 0) + sign * inv._party_base() - sum(rows.values()))
        rows = [r for r in rows.items() if r[1]]
        rows.append((party, -money(sum(v for _, v in rows))))
        return [{"account_id": a, "name": self.ref or self.origin or "", "debit": max(v, 0), "credit": max(-v, 0)}
                for a, v in rows]

    @action
    def action_post(self):
        for m in self:
            if m.state != "draft":
                raise UserError("ลงบัญชีได้เฉพาะเอกสารร่าง")
            m._check_period()
            if m.move_type != "entry":
                if not m.partner_id:
                    raise UserError("กรุณาเลือกคู่ค้า")
                if not m.invoice_line_ids or m.amount_total <= 0:
                    raise UserError("ต้องมีรายการและยอดรวมมากกว่า 0")
                m.line_ids.unlink()
                m.write({"date": m.date})       # ใช้อัตราแลกเปลี่ยนล่าสุดของวันที่เอกสาร
                if m.reversed_id:
                    inv = m.reversed_id
                    if inv.state != "posted":
                        raise UserError("เอกสารเดิมไม่ได้ลงบัญชีอยู่ ออกใบลดหนี้ไม่ได้")
                    if (inv.currency_id, inv.partner_id) != (m.currency_id, m.partner_id):
                        raise UserError("คู่ค้าและสกุลเงินของใบลดหนี้ต้องตรงกับเอกสารเดิม")
                    done = sum(r.amount_total for r in m.reversed_id.refund_ids if r.state == "posted")
                    if money(done + m.amount_total) > m.reversed_id.amount_total:
                        raise UserError("ยอดลดหนี้รวมเกินยอดเอกสารเดิม")
                    m.write({"applied_amount": min(m.amount_total, max(inv.amount_residual, 0))})
                m.write({"line_ids": m._entry_lines(), "due_date": m.due_date or m.date})
                if m.reversed_id:
                    whole = m.applied_amount == inv.amount_residual
                    m.write({"applied_base": inv._party_base() if whole else m._party_base() + m.applied_amount
                             if m.applied_amount == m.amount_total else money(m.applied_amount * m.currency_rate)})
            d, c = money(sum(l.debit for l in m.line_ids)), money(sum(l.credit for l in m.line_ids))
            if not m.line_ids or d != c or d == 0:
                raise UserError(f"เดบิต ({d:,.2f}) กับเครดิต ({c:,.2f}) ต้องเท่ากันและมากกว่า 0")
            code = {"entry": "MISC", "out_invoice": "INV", "in_invoice": "BILL", "out_refund": "CN",
                    "in_refund": "DN"}[m.move_type]
            seq = m.env.sudo()["ir.sequence"].search([("code", "=", code)], limit=1)
            if m.name and "{year}" in seq.prefix and m.date[:4] not in m.name:
                raise UserError(f"เลขที่ {m.name} ออกไปแล้ว จึงย้ายวันที่ไปปีอื่นไม่ได้")
            m.write({"state": "posted", "name": m.name or m.env["ir.sequence"].next(code, m.date)})

    @action
    def action_draft(self):
        """ดึงกลับมาแก้ เลขที่เดิมยังอยู่ ต้องไม่มีการชำระหรือใบลดหนี้ผูกอยู่"""
        if self.state == "draft":
            raise UserError("เอกสารนี้เป็นร่างอยู่แล้ว")
        if self.replaced or self.reversed_id.replaced:
            raise UserError("งานในใบนี้วางบิลใหม่ในใบอื่นไปแล้ว เปิดกลับจะเก็บเงินซ้ำ")
        if self.state == "posted":
            self._check_period()
        if any(l.reconciled for l in self.line_ids):
            raise UserError("รายการนี้กระทบยอดธนาคารแล้ว ต้องยกเลิกการกระทบยอดก่อน")
        if (self.allocation_ids or any(p.state == "posted" for p in self.payment_ids) or any(r.state == "posted" for r in self.refund_ids)):
            raise UserError("มีการชำระหรือใบลดหนี้ที่ลงบัญชีแล้ว ต้องยกเลิกก่อน")
        self._check_source()
        self.write({"state": "draft", "applied_amount": 0, "applied_base": 0, "tax_base": 0})
        if self.move_type != "entry":
            self.line_ids.unlink()

    @action
    def action_cancel(self):
        if self.state != "draft":
            raise UserError("ยกเลิกได้เฉพาะร่าง เอกสารที่ลงบัญชีแล้วให้ใช้ใบลดหนี้/กลับรายการ")
        self.write({"state": "cancel"})

    @action
    def action_reverse(self):
        if self.state != "posted" or self.move_type.endswith("refund"):
            raise UserError("กลับรายการเอกสารนี้ไม่ได้")
        if self.move_type == "entry":
            self._check_source()
            new = self._reverse_entry()
        else:
            new = self.create({
                "move_type": self.move_type.replace("invoice", "refund"), "partner_id": self.partner_id.id,
                "ref": f"ลดหนี้ {self.name}", "origin": self.name, "reversed_id": self.id, "currency_id": self.currency_id.id,
                "invoice_line_ids": [l._copy_vals("move_id") for l in self.invoice_line_ids]})
        return {"type": "form", "model": "account.move", "id": new.id}

    @action
    def action_register_payment(self):
        if self.state != "posted" or self.amount_residual <= 0:
            raise UserError("เอกสารนี้ไม่มียอดค้างชำระ")
        j = self.env["account.journal"].of("cash")
        inbound = self.move_type in ("out_invoice", "in_refund")
        return {"type": "form", "model": "account.payment", "defaults": {
            "direction": "in" if inbound else "out", "partner_id": self.partner_id.id, "move_id": self.id,
            "amount": self.amount_residual, "journal_id": j.id, "currency_id": self.currency_id.id,
            "wht_base": money(self.amount_untaxed * self.amount_residual / self.amount_total)}}

    @action
    def action_email(self):
        if self.state != "posted" or not self.move_type.startswith("out_"):
            raise UserError("ส่งอีเมลได้เฉพาะใบแจ้งหนี้หรือใบลดหนี้ที่ลงบัญชีแล้ว")
        kind = dict(TYPES)[self.move_type]
        self.env["mail.outbox"].queue(self, self.partner_id.email, f"{kind} {self.name}", document_text(
            self, kind, self.invoice_line_ids, [("ครบกำหนด", self.due_date), ("ยอดค้างชำระ", f"{self.amount_residual:,.2f}")]))

    @classmethod
    def views(cls):
        inv, ent = ["move_type", "!=", "entry"], ["move_type", "=", "entry"]
        posted = ["state", "=", "posted"]
        return {
            "list": ["name", "partner_id", "date", "due_date", "amount_total", "amount_residual", "payment_state", "state"],
            "search": ["name", "partner_id", "ref", "origin"],
            "filters": [["ร่าง", [["state", "=", "draft"]]], ["ค้างชำระ", [["amount_residual", ">", 0]]],
                        ["เกินกำหนด", [["amount_residual", ">", 0], ["due_date", "<", "@today"]]]],
            "groupby": ["partner_id", "state", "payment_state", "date:month"], "measure": "amount_base",
            "form": {"title": "display_name", "status": "state", "status_values": ["draft", "posted"], "print": [inv],
                     "buttons": [
                         {"name": "action_post", "label": "ลงบัญชี", "primary": 1, "when": [["state", "=", "draft"]]},
                         {"name": "action_register_payment", "label": "บันทึกการชำระ", "primary": 1,
                          "when": [posted, ["amount_residual", ">", 0]]},
                         {"name": "action_reverse", "label": "ออกใบลดหนี้",
                          "when": [posted, ["move_type", "in", ["out_invoice", "in_invoice"]]]},
                         {"name": "action_reverse", "label": "กลับรายการ", "when": [posted, ent]},
                         {"name": "action_email", "label": "ส่งอีเมล", "when": [posted, ["move_type", "in", ["out_invoice", "out_refund"]]]},
                         {"name": "action_draft", "label": "กลับเป็นร่าง", "confirm": "ดึงเอกสารกลับมาแก้ไข? เลขที่เดิมจะยังอยู่",
                          "when": [["state", "in", ["posted", "cancel"]]]},
                         {"name": "action_cancel", "label": "ยกเลิก", "when": [["state", "=", "draft"]]}],
                     "cols": [[["partner_id", [inv]], "ref", ["origin", [["origin", "!=", ""]]],
                               ["reversed_id", [["reversed_id", "!=", None]]]],
                              ["date", ["due_date", [inv]], "journal_id", ["currency_id", [inv]], ["currency_rate", [["currency_id", "!=", None]]],
                               ["payment_state", [inv, posted]]]],
                     "tabs": [{"label": "รายการ", "field": "invoice_line_ids", "when": [inv],
                               "cols": ["product_id", "name", "account_id", "quantity", "price_unit", "discount",
                                        "tax_id", "price_subtotal"]},
                              {"label": "รายการบัญชี", "field": "line_ids", "edit_when": [ent],
                               "cols": ["account_id", "name", "debit", "credit"]},
                              {"label": "การชำระ", "field": "payment_ids", "when": [inv],
                               "cols": ["name", "date", "journal_id", "amount", "wht_amount", "state"]},
                              {"label": "หักจากเงินที่ชำระไว้", "field": "allocation_ids", "when": [inv, posted], "cols": ["payment_id", "date", "amount"]},
                              {"label": "หมายเหตุ", "fields": ["note"]}],
                     "totals": ["amount_untaxed", "amount_tax", "amount_total", ["amount_residual", [posted]]],
                     "totals_when": [inv]}}


class InvoiceLine(Model):
    _name, _description, _order = "account.invoice.line", "รายการใบแจ้งหนี้", "id"
    _access, _parent = READ, "move_id"
    move_id = Many2one("account.move", required=True, ondelete="cascade")
    product_id = Many2one("product.product", "สินค้า")
    name = Char("รายละเอียด", required=True)
    account_id = Many2one("account.account", "บัญชี")
    quantity = Float("จำนวน", default=1)
    price_unit = Money("ราคา/หน่วย")
    discount = Float("ส่วนลด %")
    tax_id = Many2one("account.tax", "ภาษี")
    price_subtotal = Money("จำนวนเงิน", compute=lambda l: line_amounts(l.quantity, l.price_unit, l.discount, l.tax_id)[0],
                           depends=["quantity", "price_unit", "discount", "tax_id"])
    price_tax = Money("ภาษี", compute=lambda l: line_amounts(l.quantity, l.price_unit, l.discount, l.tax_id)[1],
                      depends=["quantity", "price_unit", "discount", "tax_id"])

    def create(self, vals):
        rec = super().create(vals)
        if not rec.account_id:
            if rec.move_id.move_type.startswith("out_"):
                tag = "service_income" if rec.product_id.type == "service" else "income"
            else:
                tag = "expense"
            rec.write({"account_id": self.env["account.account"].by_tag(rec._account_tag(tag)).id})
        return rec

    def _account_tag(self, tag):
        return tag

    def _check(self):
        check_line(self, self.quantity)

    def _onchange(self, vals, field):
        kind = str(vals.get("_parent", {}).get("move_type", "out"))
        return onchange_line(self.env, vals, field, "sale" if kind.startswith("out") else "purchase")


class MoveLine(Model):
    _name, _description, _order = "account.move.line", "รายการบัญชี", "id"
    _access, _parent = READ, "move_id"
    move_id = Many2one("account.move", "เอกสาร", required=True, ondelete="cascade")
    account_id = Many2one("account.account", "บัญชี", required=True)
    name = Char("คำอธิบาย")
    debit = Money("เดบิต")
    credit = Money("เครดิต")
    reconciled = Boolean("กระทบยอดแล้ว", readonly=True, copy=False)

    def _check(self):
        if self.debit < 0 or self.credit < 0 or (self.debit and self.credit):
            raise UserError("แต่ละบรรทัดต้องเป็นเดบิตหรือเครดิตอย่างใดอย่างหนึ่ง และไม่ติดลบ")

    @classmethod
    def views(cls):
        return {"list": ["move_id", "account_id", "name", "debit", "credit"], "search": ["name", "move_id", "account_id"],
                "groupby": ["account_id"], "measure": "debit", "readonly": True}


# อัตราหัก ณ ที่จ่ายที่ใช้บ่อย
WHT = [("service", "ค่าบริการ/จ้างทำของ", 3), ("rent", "ค่าเช่า", 5), ("ads", "ค่าโฆษณา", 2), ("transport", "ค่าขนส่ง", 1)]
WHT_RATE = {k: r for k, _, r in WHT}


class Payment(CurrencyDoc):
    _name, _description, _order = "account.payment", "การชำระเงิน", "date desc, id desc"
    _access, _log = READ, True
    name = Char("เลขที่", readonly=True, copy=False)
    direction = Selection([("in", "รับเงิน"), ("out", "จ่ายเงิน")], "ประเภท", required=True, default="in")
    partner_id = Many2one("res.partner", "คู่ค้า", required=True)
    move_id = Many2one("account.move", "ชำระเอกสาร", create_only=True, copy=False)
    date = Date("วันที่", required=True, default=lambda e: e.today())
    amount = Money("จำนวนเงิน", required=True)
    journal_id = Many2one("account.journal", "ช่องทาง", required=True, domain=[["type", "=", "cash"]],
                          default=lambda e: e["account.journal"].of("cash"))
    wht_type = Selection([(k, f"{n} {r}%") for k, n, r in WHT], "หัก ณ ที่จ่าย")
    wht_base = Money("ฐานคำนวณหัก ณ ที่จ่าย", help="ยอดก่อนภาษีมูลค่าเพิ่ม")
    wht_amount = Money("ภาษีหัก ณ ที่จ่าย", compute=lambda p: p.wht_base * WHT_RATE.get(p.wht_type, 0) / 100, depends=["wht_base", "wht_type"])
    amount_cash = Money("เงินที่รับ/จ่ายจริง", compute=lambda p: p.amount - p.wht_amount, depends=["amount", "wht_amount"])
    wht_no = Char("เลขที่หนังสือรับรอง", readonly=True, copy=False)
    settled_base = Money("ตัดหนี้ (บาท)", readonly=True, copy=False)
    cancel_date = Date(readonly=True, copy=False)
    allocation_ids = One2many("account.allocation", "payment_id", "จับคู่กับบิล", readonly=True, copy=False)
    amount_free = Money("ยังไม่ได้จับคู่", compute=lambda p: p.amount - sum(a.amount for a in p.allocation_ids)
                        if p.state == "posted" and not p.move_id else 0, depends=["amount", "state", "allocation_ids.amount"])
    ref = Char("อ้างอิง")
    state = Selection([("draft", "ร่าง"), ("posted", "ลงบัญชีแล้ว"), ("cancel", "ยกเลิก")], "สถานะ", default="draft",
                      readonly=True, track=True, copy=False)
    entry_id = Many2one("account.move", "รายการบัญชี", readonly=True, copy=False)

    def _display(self):
        return self.name or f"การชำระร่าง #{self.id}"

    def _locked(self):
        return None if self.state == "draft" else "การชำระนี้ลงบัญชีหรือยกเลิกแล้ว แก้ไขไม่ได้"

    def _check(self):
        if self.amount <= 0:
            raise UserError("จำนวนเงินต้องมากกว่า 0")
        if self.wht_type and not 0 < self.wht_base <= self.amount:
            raise UserError("ฐานหัก ณ ที่จ่ายต้องมากกว่า 0 และไม่เกินจำนวนเงิน")

    def unlink(self):
        if any(p.name for p in self):
            raise UserError("ลบการชำระที่ออกเลขที่แล้วไม่ได้")
        return super().unlink()

    @action
    def action_post(self):
        if self.state != "draft":
            raise UserError("การชำระนี้ลงบัญชีแล้ว")
        if self.journal_id.type != "cash":
            raise UserError("ช่องทางต้องเป็นเงินสดหรือธนาคาร")
        m, acc = self.move_id, self.env["account.account"]
        party = acc.by_tag("receivable" if self.direction == "in" else "payable")
        if m:
            if m.partner_id != self.partner_id:
                raise UserError("คู่ค้าไม่ตรงกับเอกสารที่ชำระ")
            if (m.move_type in ("out_invoice", "in_refund")) != (self.direction == "in"):
                raise UserError("ประเภทรับ/จ่ายไม่ตรงกับเอกสาร")
            if m.currency_id != self.currency_id:
                raise UserError("สกุลเงินไม่ตรงกับเอกสารที่ชำระ")
            if self.amount > m.amount_residual:
                raise UserError(f"จำนวนเงินเกินยอดค้างชำระ ({m.amount_residual:,.2f})")
            party = acc.by_tag("receivable" if m.move_type.startswith("out_") else "payable")
        self.write({"date": self.date})
        base = money(self.amount * self.currency_rate)
        settled, wht = m._settle_base(self.amount) if m else base, money(self.wht_amount * self.currency_rate)
        rows = [(self.journal_id.account_id, money(base - wht)), (party, -settled)]
        if wht:
            rows.append((acc.by_tag("wht_in" if self.direction == "in" else "wht_out"), wht))
        if base != settled:
            rows.append((acc.by_tag("fx"), money(settled - base)))
        sign = 1 if self.direction == "in" else -1
        name = self.env["ir.sequence"].next("PAY", self.date)
        entry = self.env["account.move"].create({
            "move_type": "entry", "date": self.date, "partner_id": self.partner_id.id,
            "journal_id": self.journal_id.id, "ref": f"{name} {m.name}".strip(),
            "line_ids": signed_lines([(a, sign * v) for a, v in rows], name)})
        entry.action_post()
        self.write({"state": "posted", "name": name, "entry_id": entry.id, "settled_base": settled})
        if wht and self.direction == "out":
            self.write({"wht_no": self.env["ir.sequence"].next("WHT", self.date)})
        if m:
            m.message_post(f"ชำระ {self.amount:,.2f} {self.currency_id.name or 'บาท'} ({name})", kind="log")
            return {"type": "form", "model": "account.move", "id": m.id}

    @action
    def action_cancel(self):
        if self.state == "cancel":
            raise UserError("ยกเลิกไปแล้ว")
        if self.allocation_ids:
            raise UserError("การชำระนี้จับคู่กับบิลอยู่ ต้องยกเลิกการจับคู่ก่อน")
        if any(l.reconciled for l in self.entry_id.line_ids):
            raise UserError("การชำระนี้กระทบยอดธนาคารแล้ว ต้องยกเลิกการกระทบยอดก่อน")
        if self.state == "posted":
            rev = self.env["account.move"].create({
                "move_type": "entry", "partner_id": self.partner_id.id, "ref": f"ยกเลิก {self.name}",
                "journal_id": self.journal_id.id, "line_ids": [
                    {"account_id": l.account_id.id, "name": l.name, "debit": l.credit, "credit": l.debit}
                    for l in self.entry_id.line_ids]})
            rev.action_post()
        self.write({"state": "cancel", "cancel_date": self.env.today()})

    @action
    def action_allocate(self):
        """จับคู่เงินที่ชำระไว้กับบิลค้างของคู่ค้า เริ่มจากใบที่ครบกำหนดก่อน"""
        if self.amount_free <= 0:
            raise UserError("ไม่มียอดเหลือให้จับคู่")
        found = self.env["account.move"].search([
            ("partner_id", "=", self.partner_id.id), ("move_type", "=", "out_invoice" if self.direction == "in" else "in_invoice"), ("amount_residual", ">", 0),
            ("currency_id", "=", self.currency_id.id), ("company_id", "=", self.company_id.id)], "due_date, id")
        if not found:
            raise UserError("ไม่พบบิลค้างชำระของคู่ค้านี้")
        for m in found:
            if self.amount_free > 0:
                self.env["account.allocation"].create(
                    {"payment_id": self.id, "move_id": m.id, "amount": min(self.amount_free, m.amount_residual)})

    @action
    def action_unallocate(self):
        if not self.allocation_ids:
            raise UserError("ยังไม่ได้จับคู่กับบิลใด")
        self.allocation_ids.unlink()

    @classmethod
    def views(cls):
        return {"list": ["name", "direction", "partner_id", "date", "journal_id", "amount", "amount_free", "state"],
                "search": ["name", "partner_id", "ref"], "groupby": ["partner_id", "journal_id", "date:month"],
                "measure": "amount",
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "posted"],
                         "buttons": [{"name": "action_post", "label": "ยืนยันการชำระ", "primary": 1,
                                      "when": [["state", "=", "draft"]]},
                                     {"name": "action_cancel", "label": "ยกเลิก", "confirm": "ยกเลิกการชำระนี้?",
                                      "when": [["state", "!=", "cancel"]]},
                                     {"name": "action_allocate", "label": "จับคู่กับบิลค้าง", "primary": 1, "when": [["amount_free", ">", 0]]},
                                     {"name": "action_unallocate", "label": "ยกเลิกการจับคู่", "when": [["state", "=", "posted"], ["move_id", "=", None]]}],
                         "print": [["wht_no", "!=", ""], ["state", "=", "posted"]],
                         "cols": [["direction", "partner_id", "amount", "currency_id", "move_id", ["amount_free", [["amount_free", ">", 0]]]],
                                  ["date", "journal_id", "ref", "entry_id", "wht_type", "wht_base", "wht_amount", "amount_cash",
                                   ["wht_no", [["wht_no", "!=", ""]]]]],
                         "tabs": [{"label": "จับคู่กับบิล", "field": "allocation_ids", "when": [["state", "=", "posted"], ["move_id", "=", None]],
                                   "cols": ["move_id", "date", "amount"]}]}}


class Allocation(Model):
    """ตัดเงินที่รับ/จ่ายไว้ล่วงหน้ากับบิลหลายใบ"""
    _name, _description, _order, _access = "account.allocation", "จับคู่การชำระ", "id", {"account": "r"}
    _parent, _rec_name = "payment_id", "id"
    payment_id = Many2one("account.payment", "การชำระ", required=True, readonly=True)
    move_id = Many2one("account.move", "บิล", required=True, readonly=True)
    date = Date("วันที่", required=True, readonly=True, default=lambda e: e.today())
    amount = Money("จำนวนเงิน", readonly=True)
    settled_base = Money("ตัดหนี้ (บาท)", readonly=True)
    pay_base = Money("ใช้เงินที่ชำระไว้ (บาท)", readonly=True)
    entry_id = Many2one("account.move", "ผลต่างอัตราแลกเปลี่ยน", readonly=True)

    def create(self, vals):
        m = self.env["account.move"].browse(vals["move_id"])
        settled = m._settle_base(vals["amount"])
        p = self.env["account.payment"].browse(vals["payment_id"])
        used = (money(p.settled_base - sum(a.pay_base for a in p.allocation_ids)) if vals["amount"] == p.amount_free
                else money(vals["amount"] * p.currency_rate))      # งวดสุดท้ายเก็บเศษ
        rec = super().create({**vals, "settled_base": settled, "pay_base": used})
        fx = money(used - settled)
        if fx:
            rec._post_fx(fx if rec.payment_id.direction == "in" else -fx)
        return rec

    def _post_fx(self, v):
        acc = self.env["account.account"]
        party = acc.by_tag("receivable" if self.payment_id.direction == "in" else "payable")
        e = self.env["account.move"].create({"move_type": "entry", "partner_id": self.payment_id.partner_id.id,
                                             "ref": f"อัตราแลกเปลี่ยน {self.move_id.name}",
                                             "line_ids": signed_lines([(party, v), (acc.by_tag("fx"), -v)], self.move_id.name)})
        e.action_post()
        self.write({"entry_id": e.id})

    def unlink(self):
        for a in self:
            if a.entry_id:
                a.entry_id._reverse_entry().action_post()
        return super().unlink()


def signed_lines(rows, name):
    """[(บัญชี, ยอด)] ยอดบวก = เดบิต"""
    return [{"account_id": a.id, "name": name, "debit": max(v, 0), "credit": max(-v, 0)} for a, v in rows if v]


def post_entry(env, date, name, rows, source, journal=None, partner=None):
    """ลงรายการบัญชีที่ระบบสร้าง แก้ได้เฉพาะที่เอกสารต้นทาง"""
    e = env["account.move"].create({"move_type": "entry", "date": date, "ref": name, "journal_id": journal and journal.id, "source": source,
                                    "partner_id": partner and partner.id, "line_ids": signed_lines([(a, money(v)) for a, v in rows], name)})
    e.action_post()
    return e


def undo_entry(entry, name):
    """กลับรายการที่ระบบสร้าง ลงวันที่เดิม ถ้างวดนั้นปิดแล้วลงวันนี้"""
    if any(l.reconciled for l in entry.line_ids):
        raise UserError("รายการนี้กระทบยอดธนาคารแล้ว ต้องยกเลิกการกระทบยอดก่อน")
    lock = entry.env.company.lock_date
    rev = entry._reverse_entry()
    rev.write({"ref": name, "source": entry.source, "journal_id": entry.journal_id.id, "partner_id": entry.partner_id.id,
               "date": entry.env.today() if lock and entry.date <= lock else entry.date})
    rev.action_post()
    return rev


def ensure_accounts(env, rows):
    """บัญชีที่โมดูลต้องใช้ [(รหัส, ชื่อ, ประเภท, บทบาท)] ใช้บัญชีเดิมถ้ารหัสและประเภทตรงกัน"""
    A = env["account.account"]
    for code, name, typ, tag in rows:
        a = A.search([("code", "=", code)])
        if a and a.type == typ and not a.tag:
            a.write({"tag": tag})
            continue
        while A.search([("code", "=", code)]):      # ผู้ใช้อาจใช้รหัสนี้ไปแล้ว
            code += "9"
        A.create({"code": code, "name": name, "type": typ, "tag": tag})


class CompanyAccounts(Model):
    _inherit = "res.company"

    def _setup(self):
        super()._setup()
        first = self.search([], "id", 1)
        for j in self.env.sudo()["account.journal"].search([("company_id", "=", first.id)], "id"):
            self.env["account.journal"].create({**j._copy_vals("company_id"), "company_id": self.id})


class Report(Model):
    _name, _description, _abstract = "account.report", "รายงานบัญชี", True
    _access = {"account": "r"}

    def _balances(self, start, end):
        w, p = "m.state='posted' AND m.company_id=? AND m.date<=?", [self.env.company.id, end]
        if start:
            w, p = w + " AND m.date>=?", p + [start]
        return self.env.sql(
            "SELECT a.id, a.code, a.name, a.type, SUM(l.debit), SUM(l.credit) FROM account_move_line l "
            "JOIN account_move m ON m.id=l.move_id JOIN account_account a ON a.id=l.account_id "
            f"WHERE {w} GROUP BY a.id ORDER BY a.code", p)

    @action(access="r")
    def get(self, kind, start, end):
        start, end = (datetime.date.fromisoformat(d).isoformat() for d in (start, end))
        if start > end:
            raise UserError("วันเริ่มต้นต้องไม่เกินวันสิ้นสุด")

        def section(rows, typ, sign):
            items = [[f"{r[1]} {r[2]}", money(sign * (r[4] - r[5]))] for r in rows if r[3] == typ]
            items = [i for i in items if i[1]]
            return items, money(sum(i[1] for i in items))

        if kind == "pnl":
            rows = self._balances(start, end)
            inc, ti = section(rows, "income", -1)
            exp, te = section(rows, "expense", 1)
            return {"cols": ["", "บาท"], "sections": [
                {"title": "รายได้", "rows": inc, "total": ["รวมรายได้", ti]},
                {"title": "ค่าใช้จ่าย", "rows": exp, "total": ["รวมค่าใช้จ่าย", te]},
                {"title": "", "rows": [], "total": ["กำไร (ขาดทุน) สุทธิ", money(ti - te)]}]}
        if kind == "balance":
            rows = self._balances(None, end)
            a, ta = section(rows, "asset", 1)
            l, tl = section(rows, "liability", -1)
            e, te = section(rows, "equity", -1)
            net = money(section(rows, "income", -1)[1] - section(rows, "expense", 1)[1])
            e.append(["กำไร (ขาดทุน) สะสมที่ยังไม่ปิดบัญชี", net])
            return {"cols": ["", "บาท"], "sections": [
                {"title": "สินทรัพย์", "rows": a, "total": ["รวมสินทรัพย์", ta]},
                {"title": "หนี้สิน", "rows": l, "total": ["รวมหนี้สิน", tl]},
                {"title": "ส่วนของผู้ถือหุ้น", "rows": e, "total": ["รวมส่วนของผู้ถือหุ้น", money(te + net)]},
                {"title": "", "rows": [], "total": ["รวมหนี้สินและส่วนของผู้ถือหุ้น", money(tl + te + net)]}]}
        if kind == "trial":
            rows = [[f"{r[1]} {r[2]}", money(max(r[4] - r[5], 0)), money(max(r[5] - r[4], 0))]
                    for r in self._balances(None, end)]
            rows = [r for r in rows if r[1] or r[2]]
            return {"cols": ["บัญชี", "เดบิต", "เครดิต"], "sections": [
                {"title": "", "rows": rows, "total": ["รวม", *(money(sum(r[i] for r in rows)) for i in (1, 2))]}]}
        if kind == "vat":
            out, mine = [], ("company_id", "=", self.env.company.id)
            for title, inv, ref in (("ภาษีขาย", "out_invoice", "out_refund"), ("ภาษีซื้อ", "in_invoice", "in_refund")):
                ms = self.env["account.move"].search([("state", "=", "posted"), ("move_type", "in", [inv, ref]),
                                                      ("date", ">=", start), ("date", "<=", end), mine], "date, id")
                s = lambda m: -1 if m.move_type == ref else 1
                rows = [[f"{m.date}  {m.name}  {m.partner_id.name}", money(s(m) * m.currency_rate * m.amount_untaxed),
                         money(s(m) * m.tax_base)] for m in ms]
                if inv == "out_invoice":
                    rows += self._extra_sales_vat(start, end)
                out.append({"title": title, "rows": rows,
                            "total": ["รวม" + title, *(money(sum(r[i] for r in rows)) for i in (1, 2))]})
            net = money(out[0]["total"][2] - out[1]["total"][2])
            out.append({"title": "", "rows": [], "total": ["ภาษีที่ต้องชำระ (ขอคืน)", "", net]})
            return {"cols": ["เอกสาร", "มูลค่า", "ภาษี"], "sections": out}
        if kind == "aged":
            out = []
            today = datetime.date.fromisoformat(self.env.today())
            mine = ("company_id", "=", self.env.company.id)
            for title, typ, ref, way in (("ลูกหนี้", "out_invoice", "out_refund", "in"), ("เจ้าหนี้", "in_invoice", "in_refund", "out")):
                by = {}         # ใบลดหนี้และเงินที่ชำระไว้ซึ่งยังไม่ถูกใช้แสดงเป็นยอดติดลบ
                for p in self.env["account.payment"].search([("direction", "=", way), ("amount_free", ">", 0), mine]):
                    by.setdefault(p.partner_id.id, [0, 0, 0, 0])[0] -= p.settled_base - sum(a.pay_base for a in p.allocation_ids)
                for m in self.env["account.move"].search([("move_type", "in", [typ, ref]), ("amount_residual", ">", 0), mine]):
                    late = (today - datetime.date.fromisoformat(m.due_date)).days
                    i = 0 if late <= 0 else 1 if late <= 30 else 2 if late <= 60 else 3
                    by.setdefault(m.partner_id.id, [0, 0, 0, 0])[i] += m._party_base() * (-1 if m.move_type == ref else 1)
                name = lambda i: self.env["res.partner"].browse(i).name
                rows = [[name(i), *map(money, v), money(sum(v))] for i, v in sorted(by.items(), key=lambda x: (name(x[0]), x[0]))]
                out.append({"title": title, "rows": rows,
                            "total": ["รวม" + title, *(money(sum(r[i] for r in rows)) for i in range(1, 6))]})
            return {"cols": ["คู่ค้า", "ยังไม่ครบกำหนด", "1–30 วัน", "31–60 วัน", "เกิน 60 วัน", "รวม"], "sections": out}
        if kind == "wht":
            out = []
            for title, d in (("หักจากผู้ขาย (ต้องนำส่ง)", "out"), ("ถูกลูกค้าหัก (ใช้เป็นเครดิตภาษี)", "in")):
                ps = self.env["account.payment"].search([("state", "=", "posted"), ("direction", "=", d), ("wht_amount", ">", 0), (
                    "date", ">=", start), ("date", "<=", end), ("company_id", "=", self.env.company.id)], "date, id")
                form = lambda p: "ภ.ง.ด.3" if p.partner_id.kind == "person" else "ภ.ง.ด.53"
                rows = [[f"{p.date}  {p.wht_no or p.name}  {p.partner_id.name}", form(p), money(p.wht_base * p.currency_rate),
                         money(p.wht_amount * p.currency_rate)] for p in ps]
                out.append({"title": title, "rows": rows, "total": ["รวม", "", *(money(sum(r[i] for r in rows)) for i in (2, 3))]})
            return {"cols": ["เอกสาร", "แบบ", "ฐานภาษี", "ภาษีที่หัก"], "sections": out}
        raise UserError("ไม่รู้จักรายงานนี้")

    def _extra_sales_vat(self, start, end):
        """โมดูลอื่นเพิ่มแถวภาษีขายที่ไม่ได้มาจากใบแจ้งหนี้"""
        return []


def load_data(env):
    add_sequences(env, [("INV", "ใบแจ้งหนี้", "INV/{year}/", 5), ("BILL", "บิลผู้ขาย", "BILL/{year}/", 5),
                        ("CN", "ใบลดหนี้ลูกค้า", "CN/{year}/", 5), ("DN", "ใบลดหนี้ผู้ขาย", "DN/{year}/", 5),
                        ("MISC", "รายการบัญชี", "JV/{year}/", 5), ("PAY", "การชำระ", "PAY/{year}/", 5)])
    ids = {}
    for code, name, typ, tag in [
            ("1010", "เงินสด", "asset", ""), ("1020", "เงินฝากธนาคาร", "asset", ""),
            ("1130", "ลูกหนี้การค้า", "asset", "receivable"), ("1140", "สินค้าคงเหลือ", "asset", ""),
            ("1150", "ภาษีซื้อ", "asset", "tax_in"), ("1210", "อุปกรณ์สำนักงาน", "asset", ""),
            ("2110", "เจ้าหนี้การค้า", "liability", "payable"), ("2130", "ภาษีขาย", "liability", "tax_out"),
            ("3100", "ทุนจดทะเบียน", "equity", ""), ("3200", "กำไรสะสม", "equity", ""),
            ("4100", "รายได้จากการขาย", "income", "income"), ("4200", "รายได้ค่าบริการ", "income", "service_income"),
            ("5100", "ซื้อสินค้า", "expense", "expense"), ("5200", "เงินเดือนและค่าจ้าง", "expense", ""),
            ("5300", "ค่าเช่า", "expense", ""), ("5400", "ค่าสาธารณูปโภค", "expense", ""),
            ("5900", "ค่าใช้จ่ายอื่น", "expense", "")]:
        ids[code] = env["account.account"].create({"code": code, "name": name, "type": typ, "tag": tag}).id
    for n, u in (("VAT 7% ขาย", "sale"), ("VAT 7% ซื้อ", "purchase")):
        env["account.tax"].create({"name": n, "rate": 7, "use": u})
    env["account.tax"].create({"name": "ราคารวม VAT 7%", "rate": 7, "use": "sale", "price_include": True})
    J = env["account.journal"]
    for n, t, a in (("ขาย", "sale", None), ("ซื้อ", "purchase", None), ("ธนาคาร", "cash", "1020"),
                    ("เงินสด", "cash", "1010"), ("ทั่วไป", "general", None)):
        J.create({"name": n, "type": t, "account_id": ids.get(a)})


def load_demo(env):
    acc = lambda c: env["account.account"].search([("code", "=", c)]).id
    env["account.move"].create({"ref": "ทุนเริ่มต้น", "date": env.today()[:4] + "-01-01", "line_ids": [
        {"account_id": acc("1020"), "debit": 500000}, {"account_id": acc("3100"), "credit": 500000}]}).action_post()


def _inv(name, typ, **kw):
    return {"name": name, "model": "account.move", "domain": [["move_type", "=", typ]], "defaults": {"move_type": typ},
            "views": ["list", "graph"], **kw}


MENUS = [{"id": "account", "name": "บัญชี", "icon": "invoice", "color": "#2f7d5b", "groups": ["account"], "sequence": 40,
          "items": [_inv("ใบแจ้งหนี้", "out_invoice"), _inv("ใบลดหนี้", "out_refund"),
                    _inv("บิลผู้ขาย", "in_invoice"), _inv("ใบลดหนี้ผู้ขาย", "in_refund"),
                    {"name": "การชำระ", "model": "account.payment", "views": ["list", "graph"]},
                    _inv("รายการบัญชี", "entry", views=["list"],
                         list=["name", "date", "ref", "journal_id", "amount_total", "state"]),
                    {"name": "รายงาน", "page": "reports"},
                    {"name": "ผังบัญชี", "model": "account.account"}, {"name": "ภาษี", "model": "account.tax"},
                    {"name": "สมุดรายวัน", "model": "account.journal"}]}]
