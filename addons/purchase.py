"""จัดซื้อ: ขอใบเสนอราคา → ใบสั่งซื้อ → รับสินค้า → บิลผู้ขาย (วางบิลได้ตามจำนวนที่รับจริง)"""
from addons.account import CurrencyDoc, check_line, document_text, line_amounts, onchange_line
from addons.base import add_sequences, day
from addons.sale import INV_STATUS, cancel_related, invoice_status, linked, signed_done, signed_invoiced
from erp.orm import (Boolean, Char, Date, Float, Many2one, Model, Money, One2many, Selection, Text, UserError, action)

MANIFEST = {"name": "จัดซื้อ", "depends": ["sale"]}
ACC = {"purchase": "crwd", "account": "r", "stock": "r"}


class PurchaseOrder(CurrencyDoc):
    _name, _description, _order = "purchase.order", "ใบสั่งซื้อ", "id desc"
    _access, _log = ACC, True
    _name_fields = ("name", "vendor_ref")
    name = Char("เลขที่", readonly=True, copy=False)
    partner_id = Many2one("res.partner", "ผู้ขาย", required=True, track=True, domain=[["supplier", "=", True]])
    vendor_ref = Char("อ้างอิงผู้ขาย")
    date = Date("วันที่", required=True, default=lambda e: e.today(), copy=False)
    date_planned = Date("กำหนดรับ", copy=False)
    user_id = Many2one("res.users", "ผู้จัดซื้อ", default=lambda e: e.uid, ondelete="set null")
    state = Selection([("draft", "ขอใบเสนอราคา"), ("to_approve", "รออนุมัติ"), ("confirmed", "ใบสั่งซื้อ"), ("cancel", "ยกเลิก")], "สถานะ",
                      default="draft", readonly=True, track=True, copy=False)
    line_ids = One2many("purchase.order.line", "order_id", "รายการ")
    amount_untaxed = Money("ก่อนภาษี", compute=lambda o: sum(l.price_subtotal for l in o.line_ids), depends=["line_ids.price_subtotal"])
    amount_tax = Money("ภาษีมูลค่าเพิ่ม", compute=lambda o: sum(l.price_tax for l in o.line_ids), depends=["line_ids.price_tax"])
    amount_total = Money("รวมทั้งสิ้น", compute=lambda o: o.amount_untaxed + o.amount_tax, depends=["amount_untaxed", "amount_tax"])
    amount_base = Money("ยอดเงินบาท", compute=lambda o: o.amount_total * o.currency_rate, depends=["amount_total", "currency_rate"])
    invoice_status = Selection(INV_STATUS, "การวางบิล", compute=invoice_status,
                               depends=["state", "line_ids.qty_to_invoice", "line_ids.qty_invoiced"])
    picking_count = Float(compute=lambda o: o.env["stock.picking"].search_count([("purchase_id", "=", o.id)]))
    invoice_count = Float(compute=lambda o: o.env["account.move"].search_count([("purchase_id", "=", o.id)]))
    note = Text("หมายเหตุ")

    def create(self, vals):
        rec = super().create(vals)
        rec.write({"name": self.env["ir.sequence"].next("PO", rec.date)})
        return rec

    def _locked(self):
        return None if self.state == "draft" else "ใบนี้ยืนยันหรือยกเลิกแล้ว แก้ไขไม่ได้"

    def unlink(self):
        if any(o.state == "confirmed" for o in self):
            raise UserError("กรุณายกเลิกใบก่อนลบ")
        return super().unlink()

    @action
    def action_confirm(self):
        if self.state != "draft":
            raise UserError("ใบนี้ยืนยันหรือยกเลิกไปแล้ว")
        if not self.line_ids:
            raise UserError("กรุณาเพิ่มรายการสินค้า")
        self.write({"date": self.date})     # ใช้อัตราแลกเปลี่ยนล่าสุดก่อนเทียบวงเงินอนุมัติ
        if self._approval_allowed():
            self._approve()
        else:
            self.write({"state": "to_approve"})

    def _approval_allowed(self):
        limit = self.env.company.po_approval_amount
        return not limit or self.amount_base < limit or self.env.has_group("purchase_manager")

    @action
    def action_approve(self):
        if self.state != "to_approve":
            raise UserError("ใบนี้ไม่ได้รออนุมัติ")
        if not self._approval_allowed():
            raise UserError("ยอดถึงวงเงินที่ต้องให้ผู้จัดการจัดซื้ออนุมัติ")
        self._approve()

    def _approve(self):
        self.write({"state": "confirmed"})
        goods = self.line_ids.filtered(lambda l: l.product_id.type == "goods")
        if goods:
            self.env["stock.picking"].create_chain({
                "kind": "in", "partner_id": self.partner_id.id, "origin": self.name, "purchase_id": self.id,
                "date": self.date_planned or self.env.today(),
                "move_ids": [{"product_id": l.product_id.id, "quantity": l.quantity, "purchase_line_id": l.id}
                             for l in goods]}, "input")

    @action
    def action_cancel(self):
        if self.state == "cancel":
            raise UserError("ยกเลิกไปแล้ว")
        cancel_related(self, "purchase_id")
        self.write({"state": "cancel"})

    @action
    def action_draft(self):
        if self.state != "cancel":
            raise UserError("ทำได้เฉพาะใบที่ยกเลิก")
        self.write({"state": "draft"})

    @action
    def action_email(self):
        title = "ใบสั่งซื้อ" if self.state == "confirmed" else "ขอใบเสนอราคา"
        self.env["mail.outbox"].queue(self, self.partner_id.email, f"{title} {self.name}", document_text(self, title, self.line_ids))

    @action
    def action_invoice(self):
        lines = self.line_ids.filtered(lambda l: l.qty_to_invoice > 0)
        if self.state != "confirmed" or not lines:
            raise UserError("ยังไม่มีรายการที่รับแล้วและรอวางบิล")
        M = self.env["account.move"]
        vals = {"move_type": "in_invoice", "partner_id": self.partner_id.id, "origin": self.name, "purchase_id": self.id,
                "date": self.env.today(), "currency_id": self.currency_id.id, "ref": self.vendor_ref, "invoice_line_ids": [
                    {"product_id": l.product_id.id, "name": l.name, "quantity": l.qty_to_invoice, "discount": l.discount,
                     "price_unit": l.price_unit, "tax_id": l.tax_id.id, "purchase_line_id": l.id} for l in lines]}
        m = M.create({**vals, **M._onchange(vals, "partner_id")})
        self.message_post("สร้างบิลผู้ขายร่าง", kind="log")
        return {"type": "form", "model": "account.move", "id": m.id}

    @action(access="r")
    def view_pickings(self):
        return linked(self, "stock.picking", [("purchase_id", "=", self.id)], f"ใบรับของ {self.name}")

    @action(access="r")
    def view_invoices(self):
        return linked(self, "account.move", [("purchase_id", "=", self.id)], f"บิล {self.name}")

    @classmethod
    def views(cls):
        return {"list": ["name", "date", "partner_id", "user_id", "amount_total", "invoice_status", "state"],
                "search": ["name", "partner_id", "vendor_ref"],
                "filters": [["ขอใบเสนอราคา", [["state", "=", "draft"]]], ["รออนุมัติ", [["state", "=", "to_approve"]]], ["ใบสั่งซื้อ", [["state", "=", "confirmed"]]],
                            ["รอวางบิล", [["invoice_status", "=", "to_invoice"]]]],
                "groupby": ["partner_id", "state", "date:month"], "measure": "amount_base",
                "form": {"title": "name", "status": "state", "status_values": ["draft", "to_approve", "confirmed"], "print": [],
                         "smart": [{"name": "view_pickings", "label": "ใบรับของ", "field": "picking_count"},
                                   {"name": "view_invoices", "label": "บิลผู้ขาย", "field": "invoice_count"}],
                         "buttons": [
                             {"name": "action_confirm", "label": "ยืนยันสั่งซื้อ", "primary": 1, "when": [["state", "=", "draft"]]},
                             {"name": "action_approve", "label": "อนุมัติ", "primary": 1, "when": [["state", "=", "to_approve"]]},
                             {"name": "action_invoice", "label": "สร้างบิล", "primary": 1, "when": [["invoice_status", "=", "to_invoice"]]},
                             {"name": "action_email", "label": "ส่งอีเมล", "when": [["state", "!=", "cancel"]]},
                             {"name": "action_draft", "label": "กลับเป็นร่าง", "when": [["state", "=", "cancel"]]},
                             {"name": "action_cancel", "label": "ยกเลิก", "confirm": "ยกเลิกใบนี้พร้อมใบรับของและบิลร่าง?",
                              "when": [["state", "!=", "cancel"]]}],
                         "cols": [["partner_id", "vendor_ref", "user_id", "currency_id"], ["date", "date_planned", "invoice_status"]],
                         "tabs": [{"label": "รายการ", "field": "line_ids", "cols": [
                             "product_id", "name", "quantity", ["qty_received", [["state", "=", "confirmed"]]],
                             ["qty_invoiced", [["state", "=", "confirmed"]]], "price_unit", "discount", "tax_id", "price_subtotal"]},
                                  {"label": "หมายเหตุ", "fields": ["note"]}],
                         "totals": ["amount_untaxed", "amount_tax", "amount_total"]}}


class CompanyApproval(Model):
    _inherit = "res.company"
    po_approval_amount = Money("วงเงินที่ต้องอนุมัติซื้อ", help="ยอดตั้งแต่จำนวนนี้ต้องให้ผู้จัดการจัดซื้ออนุมัติ 0 = ไม่ใช้")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][0].append("po_approval_amount")
        return v


class UserApproval(Model):
    _inherit = "res.users"
    grp_purchase_manager = Boolean("ผู้จัดการจัดซื้อ")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].append("grp_purchase_manager")
        return v


class PurchaseLine(Model):
    _name, _description, _order = "purchase.order.line", "รายการซื้อ", "id"
    _access, _parent = ACC, "order_id"
    order_id = Many2one("purchase.order", required=True, ondelete="cascade")
    product_id = Many2one("product.product", "สินค้า", required=True, domain=[["purchase_ok", "=", True]])
    name = Char("รายละเอียด", required=True)
    quantity = Float("จำนวน", default=1)
    price_unit = Money("ราคา/หน่วย")
    discount = Float("ส่วนลด %")
    tax_id = Many2one("account.tax", "ภาษี", domain=[["use", "=", "purchase"]])
    price_subtotal = Money("จำนวนเงิน", compute=lambda l: line_amounts(l.quantity, l.price_unit, l.discount, l.tax_id)[0],
                           depends=["quantity", "price_unit", "discount", "tax_id"])
    price_tax = Money("ภาษี", compute=lambda l: line_amounts(l.quantity, l.price_unit, l.discount, l.tax_id)[1],
                      depends=["quantity", "price_unit", "discount", "tax_id"])
    move_ids = One2many("stock.move", "purchase_line_id", readonly=True, copy=False)
    invoice_line_ids = One2many("account.invoice.line", "purchase_line_id", readonly=True, copy=False)
    qty_received = Float("รับแล้ว", compute=lambda l: signed_done(l, "internal"), depends=["move_ids.state", "move_ids.qty_done"])
    qty_invoiced = Float("วางบิลแล้ว", compute=signed_invoiced, depends=["invoice_line_ids.quantity", "invoice_line_ids.move_id.state"])
    qty_to_invoice = Float("รอวางบิล", compute=lambda l: l._to_invoice(),
                           depends=["quantity", "qty_received", "qty_invoiced", "order_id.state"])

    def _unit_cost(self):
        """ต้นทุนบาทต่อหน่วย รวมภาษีซื้อส่วนที่ขอคืนไม่ได้"""
        lost = sum(cost for _, _, cost in self.tax_id.split(self.price_tax))
        return (self.price_subtotal + lost) / self.quantity * self.order_id.currency_rate

    def _to_invoice(self):
        if self.order_id.state != "confirmed":
            return 0
        base = self.quantity if self.product_id.type == "service" else self.qty_received
        return max(base - self.qty_invoiced, 0)

    def _check(self):
        check_line(self, self.quantity)

    def _onchange(self, vals, field):
        return onchange_line(self.env, vals, field, "purchase")


class PickingPurchase(Model):
    _inherit = "stock.picking"
    purchase_id = Many2one("purchase.order", "ใบสั่งซื้อ", readonly=True)

    def action_return(self):
        res = super().action_return()
        self.browse(res["id"]).write({"purchase_id": self.purchase_id.id})
        return res


class MovePurchase(Model):
    _inherit = "stock.move"
    purchase_line_id = Many2one("purchase.order.line", readonly=True, ondelete="set null")

    def _check(self):
        super()._check()
        for m in self:
            if m.purchase_line_id and m.purchase_line_id.product_id != m.product_id:
                raise UserError("เปลี่ยนสินค้าในใบที่มาจากใบสั่งซื้อไม่ได้")

    def _incoming_cost(self):
        return self.purchase_line_id._unit_cost() if self.purchase_line_id else super()._incoming_cost()


class InvoicePurchase(Model):
    _inherit = "account.move"
    purchase_id = Many2one("purchase.order", "ใบสั่งซื้อ", readonly=True, copy=False, ondelete="set null")

    def action_reverse(self):
        res = super().action_reverse()
        if self.purchase_id:
            self.browse(res["id"]).write({"purchase_id": self.purchase_id.id})
        return res


class InvoiceLinePurchase(Model):
    _inherit = "account.invoice.line"
    purchase_line_id = Many2one("purchase.order.line", readonly=True, ondelete="set null")


def load_data(env):
    add_sequences(env, [("PO", "ใบสั่งซื้อ", "PO/{year}/", 5)])


def load_demo(env):
    vendors = env["res.partner"].search([("supplier", "=", True)])
    for i, (d, code, qty, price) in enumerate([(-60, "CHAIR-01", 10, 2550), (-20, "MON-27", 6, 4850), (-2, "SHELF-01", 10, 1780)]):
        p = env["product.product"].search([("code", "=", code)])
        o = env["purchase.order"].create({"partner_id": vendors[i % 2].id, "date": day(d), "date_planned": day(d + 7), "line_ids": [
            {"product_id": p.id, "name": p.name, "quantity": qty, "price_unit": price, "tax_id": p.purchase_tax_id.id}]})
        if i == 2:
            continue
        o.action_confirm()
        env["stock.picking"].search([("purchase_id", "=", o.id)]).action_done()
        b = env["account.move"].browse(o.action_invoice()["id"])
        b.write({"date": day(d + 7), "due_date": day(d + 37)})
        b.action_post()


MENUS = [{"id": "purchase", "name": "จัดซื้อ", "icon": "truck", "color": "#6b5b95", "groups": ["purchase"], "sequence": 30,
          "items": [{"name": "ใบสั่งซื้อ", "model": "purchase.order", "views": ["list", "graph"]},
                    {"name": "ผู้ขาย", "model": "res.partner", "views": ["kanban", "list"], "domain": [["supplier", "=", True]],
                     "defaults": {"supplier": True, "customer": False}},
                    {"name": "สินค้า", "model": "product.product", "views": ["kanban", "list"], "domain": [["purchase_ok", "=", True]]}]}]
