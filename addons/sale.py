"""ขาย: ใบเสนอราคา → ใบสั่งขาย → ใบส่งสินค้า → ใบแจ้งหนี้"""
import random

from addons.account import CurrencyDoc, check_line, document_text, line_amounts, onchange_line
from addons.base import add_sequences, day
from erp.orm import (Char, Date, Float, Many2one, Model, Money, One2many, Selection, Text, UserError, action)

MANIFEST = {"name": "ขาย", "depends": ["stock", "account"]}
ACC = {"sales": "crwd", "account": "r", "stock": "r"}


def signed_done(line, usage):
    """จำนวนที่ส่ง/รับจริงสุทธิ หลังหักของคืน"""
    return sum((1 if m.location_dest_id.usage == usage else -1) * m.qty_done for m in line.move_ids if m.state == "done")


def signed_invoiced(line):
    return sum((-1 if i.move_id.move_type.endswith("refund") else 1) * i.quantity
               for i in line.invoice_line_ids if i.move_id.state != "cancel")


def invoice_status(o):
    if o.state != "confirmed":
        return "no"
    if any(l.qty_to_invoice > 0 for l in o.line_ids):
        return "to_invoice"
    return "invoiced" if any(l.qty_invoiced for l in o.line_ids) else "no"


def linked(rec, model, domain, name):
    ids = rec.env[model].search(domain).ids
    if len(ids) == 1:
        return {"type": "form", "model": model, "id": ids[0]}
    return {"type": "list", "model": model, "name": name, "domain": [["id", "in", list(ids)]]}


def cancel_related(order, link):
    order.ensure_one()
    picks = order.env["stock.picking"].search([(link, "=", order.id)])
    moves = order.env["account.move"].search([(link, "=", order.id)])
    if any(p.state == "done" for p in picks) or any(m.state == "posted" for m in moves):
        raise UserError("มีการรับ/ส่งสินค้าหรือลงบัญชีแล้ว ยกเลิกไม่ได้ ให้คืนสินค้าและออกใบลดหนี้แทน")
    for d in list(picks) + list(moves):
        if d.state != "cancel":
            d.action_cancel()


INV_STATUS = [("no", "ยังไม่ต้องออกบิล"), ("to_invoice", "รอออกบิล"), ("invoiced", "ออกบิลครบ")]


class SaleOrder(CurrencyDoc):
    _name, _description, _order = "sale.order", "ใบสั่งขาย", "id desc"
    _access, _log = ACC, True
    _name_fields = ("name", "client_ref")
    name = Char("เลขที่", readonly=True, copy=False)
    partner_id = Many2one("res.partner", "ลูกค้า", required=True, track=True, domain=[["customer", "=", True]])
    date = Date("วันที่", required=True, default=lambda e: e.today(), copy=False)
    validity_date = Date("ยืนราคาถึง", copy=False)
    commitment_date = Date("กำหนดส่ง", copy=False)
    client_ref = Char("เลขที่ PO ลูกค้า")
    user_id = Many2one("res.users", "พนักงานขาย", default=lambda e: e.uid, ondelete="set null")
    state = Selection([("draft", "ใบเสนอราคา"), ("sent", "ส่งให้ลูกค้าแล้ว"), ("confirmed", "ใบสั่งขาย"), ("cancel", "ยกเลิก")],
                      "สถานะ", default="draft", readonly=True, track=True, copy=False)
    line_ids = One2many("sale.order.line", "order_id", "รายการ")
    amount_untaxed = Money("ก่อนภาษี", compute=lambda o: sum(l.price_subtotal for l in o.line_ids), depends=["line_ids.price_subtotal"])
    amount_tax = Money("ภาษีมูลค่าเพิ่ม", compute=lambda o: sum(l.price_tax for l in o.line_ids), depends=["line_ids.price_tax"])
    amount_total = Money("รวมทั้งสิ้น", compute=lambda o: o.amount_untaxed + o.amount_tax, depends=["amount_untaxed", "amount_tax"])
    amount_base = Money("ยอดเงินบาท", compute=lambda o: o.amount_total * o.currency_rate, depends=["amount_total", "currency_rate"])
    invoice_status = Selection(INV_STATUS, "การออกบิล", compute=invoice_status,
                               depends=["state", "line_ids.qty_to_invoice", "line_ids.qty_invoiced"])
    picking_count = Float(compute=lambda o: o.env["stock.picking"].search_count([("sale_id", "=", o.id)]))
    invoice_count = Float(compute=lambda o: o.env["account.move"].search_count([("sale_id", "=", o.id)]))
    note = Text("เงื่อนไขและหมายเหตุ")

    def create(self, vals):
        rec = super().create(vals)
        rec.write({"name": self.env["ir.sequence"].next("SO", rec.date)})
        return rec

    def _locked(self):
        return "ใบนี้ยืนยันหรือยกเลิกแล้ว แก้ไขไม่ได้" if self.state in ("confirmed", "cancel") else None

    def unlink(self):
        if any(o.state in ("sent", "confirmed") for o in self):
            raise UserError("กรุณายกเลิกใบก่อนลบ")
        return super().unlink()

    @action
    def action_send(self):
        """บันทึกว่าส่งแล้วด้วยช่องทางอื่น"""
        if self.state != "draft":
            raise UserError("ใบนี้ไม่ใช่ร่าง")
        self.write({"state": "sent"})

    @action
    def action_confirm(self):
        if self.state not in ("draft", "sent"):
            raise UserError("ใบนี้ยืนยันหรือยกเลิกไปแล้ว")
        if not self.line_ids:
            raise UserError("กรุณาเพิ่มรายการสินค้า")
        self.write({"state": "confirmed"})
        goods = self.line_ids.filtered(lambda l: l.product_id.type == "goods")
        if goods:
            self.env["stock.picking"].create_chain({
                "kind": "out", "partner_id": self.partner_id.id, "origin": self.name, "sale_id": self.id,
                "date": self.commitment_date or self.env.today(),
                "move_ids": [{"product_id": l.product_id.id, "quantity": l.quantity, "sale_line_id": l.id}
                             for l in goods]}, "output")

    @action
    def action_cancel(self):
        if self.state == "cancel":
            raise UserError("ยกเลิกไปแล้ว")
        cancel_related(self, "sale_id")
        self.write({"state": "cancel"})

    @action
    def action_draft(self):
        if self.state != "cancel":
            raise UserError("ทำได้เฉพาะใบที่ยกเลิก")
        self.write({"state": "draft"})

    @action
    def action_email(self):
        title = "ใบสั่งขาย" if self.state == "confirmed" else "ใบเสนอราคา"
        self.env["mail.outbox"].queue(self, self.partner_id.email, f"{title} {self.name}", document_text(self, title, self.line_ids))
        if self.state == "draft":
            self.write({"state": "sent"})

    @action
    def action_invoice(self):
        lines = self.line_ids.filtered(lambda l: l.qty_to_invoice > 0)
        if self.state != "confirmed" or not lines:
            raise UserError("ไม่มีรายการที่ต้องออกใบแจ้งหนี้")
        M = self.env["account.move"]
        vals = {"move_type": "out_invoice", "partner_id": self.partner_id.id, "origin": self.name, "sale_id": self.id,
                "date": self.env.today(), "currency_id": self.currency_id.id, "ref": self.client_ref, "invoice_line_ids": [
                    {"product_id": l.product_id.id, "name": l.name, "quantity": l.qty_to_invoice, "discount": l.discount,
                     "price_unit": l.price_unit, "tax_id": l.tax_id.id, "sale_line_id": l.id} for l in lines]}
        m = M.create({**vals, **M._onchange(vals, "partner_id")})
        self.message_post("ออกใบแจ้งหนี้ร่าง", kind="log")
        return {"type": "form", "model": "account.move", "id": m.id}

    @action(access="r")
    def view_pickings(self):
        return linked(self, "stock.picking", [("sale_id", "=", self.id)], f"ใบส่งของ {self.name}")

    @action(access="r")
    def view_invoices(self):
        return linked(self, "account.move", [("sale_id", "=", self.id)], f"ใบแจ้งหนี้ {self.name}")

    @classmethod
    def views(cls):
        return {"list": ["name", "date", "partner_id", "user_id", "amount_total", "invoice_status", "state"],
                "search": ["name", "partner_id", "client_ref"],
                "filters": [["ของฉัน", [["user_id", "=", "@uid"]]], ["ใบเสนอราคา", [["state", "in", ["draft", "sent"]]]],
                            ["ใบสั่งขาย", [["state", "=", "confirmed"]]], ["รอออกบิล", [["invoice_status", "=", "to_invoice"]]]],
                "groupby": ["partner_id", "user_id", "state", "date:month"], "measure": "amount_base",
                "kanban": {"title": "name", "fields": ["partner_id", "date", "amount_total"], "group": "state"},
                "form": {"title": "name", "status": "state", "status_values": ["draft", "sent", "confirmed"], "print": [],
                         "smart": [{"name": "view_pickings", "label": "ใบส่งของ", "field": "picking_count"},
                                   {"name": "view_invoices", "label": "ใบแจ้งหนี้", "field": "invoice_count"}],
                         "buttons": [
                             {"name": "action_confirm", "label": "ยืนยันการขาย", "primary": 1, "when": [["state", "in", ["draft", "sent"]]]},
                             {"name": "action_send", "label": "ทำเครื่องหมายว่าส่งแล้ว", "when": [["state", "=", "draft"]]},
                             {"name": "action_invoice", "label": "ออกใบแจ้งหนี้", "primary": 1, "when": [["invoice_status", "=", "to_invoice"]]},
                             {"name": "action_email", "label": "ส่งอีเมล", "when": [["state", "!=", "cancel"]]},
                             {"name": "action_draft", "label": "กลับเป็นร่าง", "when": [["state", "=", "cancel"]]},
                             {"name": "action_cancel", "label": "ยกเลิก", "confirm": "ยกเลิกใบนี้พร้อมใบส่งของและบิลร่าง?",
                              "when": [["state", "!=", "cancel"]]}],
                         "cols": [["partner_id", "client_ref", "user_id", "currency_id"], ["date", "validity_date", "commitment_date", "invoice_status"]],
                         "tabs": [{"label": "รายการ", "field": "line_ids", "cols": [
                             "product_id", "name", "quantity", ["qty_delivered", [["state", "=", "confirmed"]]],
                             ["qty_invoiced", [["state", "=", "confirmed"]]], "price_unit", "discount", "tax_id", "price_subtotal"]},
                                  {"label": "เงื่อนไข", "fields": ["note"]}],
                         "totals": ["amount_untaxed", "amount_tax", "amount_total"]}}


class SaleLine(Model):
    _name, _description, _order = "sale.order.line", "รายการขาย", "id"
    _access, _parent = ACC, "order_id"
    order_id = Many2one("sale.order", required=True, ondelete="cascade")
    product_id = Many2one("product.product", "สินค้า", required=True, domain=[["sale_ok", "=", True]])
    name = Char("รายละเอียด", required=True)
    quantity = Float("จำนวน", default=1)
    price_unit = Money("ราคา/หน่วย")
    discount = Float("ส่วนลด %")
    tax_id = Many2one("account.tax", "ภาษี", domain=[["use", "=", "sale"]])
    price_subtotal = Money("จำนวนเงิน", compute=lambda l: line_amounts(l.quantity, l.price_unit, l.discount, l.tax_id)[0],
                           depends=["quantity", "price_unit", "discount", "tax_id"])
    price_tax = Money("ภาษี", compute=lambda l: line_amounts(l.quantity, l.price_unit, l.discount, l.tax_id)[1],
                      depends=["quantity", "price_unit", "discount", "tax_id"])
    move_ids = One2many("stock.move", "sale_line_id", readonly=True, copy=False)
    invoice_line_ids = One2many("account.invoice.line", "sale_line_id", readonly=True, copy=False)
    qty_delivered = Float("ส่งแล้ว", compute=lambda l: signed_done(l, "customer"), depends=["move_ids.state", "move_ids.qty_done"])
    qty_invoiced = Float("ออกบิลแล้ว", compute=signed_invoiced, depends=["invoice_line_ids.quantity", "invoice_line_ids.move_id.state"])
    qty_to_invoice = Float("รอออกบิล", compute=lambda l: max(l.quantity - l.qty_invoiced, 0) if l.order_id.state == "confirmed" else 0,
                           depends=["quantity", "qty_invoiced", "order_id.state"])

    def _check(self):
        check_line(self, self.quantity)

    def _onchange(self, vals, field):
        return onchange_line(self.env, vals, field, "sale")


class PickingSale(Model):
    _inherit = "stock.picking"
    sale_id = Many2one("sale.order", "ใบสั่งขาย", readonly=True)

    def action_return(self):
        res = super().action_return()
        self.browse(res["id"]).write({"sale_id": self.sale_id.id})
        return res


class MoveSale(Model):
    _inherit = "stock.move"
    sale_line_id = Many2one("sale.order.line", readonly=True, ondelete="set null")

    def _check(self):
        super()._check()
        for m in self:
            if m.sale_line_id and m.sale_line_id.product_id != m.product_id:
                raise UserError("เปลี่ยนสินค้าในใบที่มาจากใบสั่งขายไม่ได้")


class InvoiceSale(Model):
    _inherit = "account.move"
    sale_id = Many2one("sale.order", "ใบสั่งขาย", readonly=True, copy=False, ondelete="set null")

    def action_reverse(self):
        res = super().action_reverse()
        if self.sale_id:
            self.browse(res["id"]).write({"sale_id": self.sale_id.id})
        return res


class InvoiceLineSale(Model):
    _inherit = "account.invoice.line"
    sale_line_id = Many2one("sale.order.line", readonly=True, ondelete="set null")


class PartnerSale(Model):
    _inherit = "res.partner"
    sale_total = Money("ยอดขาย", compute=lambda p: p.env.sql(
        "SELECT COALESCE(SUM(amount_base),0) FROM sale_order WHERE state='confirmed' AND partner_id=? AND company_id=?", [p.id, p.env.company.id])[0][0])

    @action(access="r")
    def view_sales(self):
        return {"type": "list", "model": "sale.order", "name": f"การขาย {self.name}", "domain": [["partner_id", "=", self.id]]}

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["smart"].append({"name": "view_sales", "label": "ยอดขาย", "field": "sale_total", "groups_model": "sale.order"})
        return v


def load_data(env):
    add_sequences(env, [("SO", "ใบเสนอราคา/ใบสั่งขาย", "SO/{year}/", 5)])


def load_demo(env):
    """สร้างผ่านขั้นตอนจริงของระบบ จึงมีใบส่งของ บัญชี และสต๊อกครบ"""
    rnd = random.Random(7)
    customers = list(env["res.partner"].search([("customer", "=", True)]))
    products = {p.code: p for p in env["product.product"].search([])}
    user = env["res.users"].search([("login", "=", "sales")]).id
    plan = [(-150, "DESK-01", 2), (-128, "LAMP-01", 6), (-112, "CHAIR-01", 4), (-90, "MON-27", 2), (-71, "CHAIR-01", 6),
            (-55, "LAMP-01", 10), (-40, "DESK-01", 3), (-26, "SHELF-01", 1), (-12, "CHAIR-01", 5), (-5, "MON-27", 2),
            (-3, "DESK-01", 2), (-1, "SHELF-01", 3)]
    for i, (d, code, qty) in enumerate(plan):
        items = [(products[code], qty)] + ([(products["SRV-INS"], rnd.randint(1, 4))] if i % 2 else [])
        o = env["sale.order"].create({
            "partner_id": customers[i % len(customers)].id, "date": day(d), "validity_date": day(d + 30), "user_id": user,
            "line_ids": [{"product_id": p.id, "name": p.name, "quantity": q, "price_unit": p.list_price,
                          "tax_id": p.sale_tax_id.id} for p, q in items]})
        if i == 11:
            continue
        if i == 10:
            o.action_send()
            continue
        o.action_confirm()
        if i == 9:
            continue
        env["stock.picking"].search([("sale_id", "=", o.id)]).action_done()
        inv = env["account.move"].browse(o.action_invoice()["id"])
        inv.write({"date": day(d), "due_date": day(d + 30)})
        if i == 8:
            continue
        inv.action_post()
        if i < 6:
            v = inv.action_register_payment()["defaults"]
            env["account.payment"].create({**v, "date": day(d + 10)}).action_post()


MENUS = [{"id": "sale", "name": "ขาย", "icon": "cart", "color": "#b4454f", "groups": ["sales"], "sequence": 20,
          "items": [{"name": "ใบเสนอราคา", "model": "sale.order", "views": ["list", "kanban", "graph"],
                     "domain": [["state", "in", ["draft", "sent", "cancel"]]]},
                    {"name": "ใบสั่งขาย", "model": "sale.order", "views": ["list", "graph"], "domain": [["state", "=", "confirmed"]]},
                    {"name": "ลูกค้า", "model": "res.partner", "views": ["kanban", "list"], "domain": [["customer", "=", True]],
                     "defaults": {"customer": True}},
                    {"name": "สินค้า", "model": "product.product", "views": ["kanban", "list"], "domain": [["sale_ok", "=", True]]}]}]
