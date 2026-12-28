"""ขาย ซื้อ CRM หน้าร้าน ร้านออนไลน์ บุคคล โครงการ ภาพรวม
ตัวเลขที่คาดหวังคิดด้วยมือ (คอมเมนต์บอกที่มา) ไม่ได้ลอกจากผลลัพธ์"""
import contextlib
import datetime
import http.client
import io
import json
import threading
import unittest

from test_erp import Base
from erp.app import serve
from erp.orm import AccessError, UserError

TODAY = datetime.date.today()


def day(n):
    return (TODAY + datetime.timedelta(days=n)).isoformat()


class Biz(Base):
    def rows(self, model, domain=(), fields=("id",), uid=1, **a):
        return self.call(model, "search_read", uid=uid, domain=[list(d) if isinstance(d, tuple) else d for d in domain],
                         fields=list(fields), **a)["records"]

    def total(self, model, domain=(), uid=1):
        return self.call(model, "search_read", uid=uid, domain=list(domain))["total"]

    def bad(self, text, fn, *a, **k):
        """ต้องถูกปฏิเสธด้วยข้อความที่บอกเหตุผลถูกเรื่อง"""
        with self.assertRaisesRegex(UserError, text):
            fn(*a, **k)

    def accounts(self):
        """{รหัสบัญชี: เดบิตสุทธิ} ของบริษัทปัจจุบัน"""
        t = self.call("account.report", "get", kind="trial", start="2000-01-01", end="2099-12-31")["sections"][0]["rows"]
        return {r[0].split()[0]: round(r[1] - r[2], 2) for r in t}

    def put(self, product, qty, **kw):
        self.act("stock.adjustment", self.save("stock.adjustment", {"product_id": product, "counted": qty, **kw}), "action_apply")

    def on_hand(self, product=None):
        return self.get("product.product", product or self.prod)["qty_on_hand"]

    def product(self, name, price=100, **kw):
        return self.save("product.product", {"name": name, "list_price": price, **kw})

    def lines(self, model, oid):
        return self.get(model, oid)["line_ids"]

    def confirmed(self, model="sale.order", **kw):
        o = self.order(model=model, **kw)
        self.act(model, o, "action_confirm")
        return o

    def deliver(self, field, oid):
        p = self.pickings(field, oid)[-1]["id"]
        self.act("stock.picking", p, "action_done")
        return p

    def second_company(self):
        c = self.save("res.company", {"name": "บริษัทสอง"})
        return c

    def switch(self, c, uid=1):
        self.call("res.users", "switch_company", uid=uid, company_id=c)

    def usd(self, *rates):
        c = self.rows("res.currency", [("name", "=", "USD")])[0]["id"]
        self.save("res.currency", {"rate_ids": [[0, 0, {"date": day(d), "rate": r}] for d, r in rates]}, c)
        return c

    def mail_on(self):
        self.save("res.company", {"smtp_host": "smtp.invalid", "email": "me@example.com"}, 1)

    def state(self, model, i):
        return self.get(model, i)["state"]


# ---------------------------------------------------------------- ขาย
class TestSale(Biz):
    def test_partial_invoices_and_deleting_a_draft(self):
        so = self.confirmed(qty=5)
        self.assertEqual(self.get("sale.order", so)["invoice_status"], "to_invoice")
        a = self.act("sale.order", so, "action_invoice")["id"]
        self.assertEqual(self.get("sale.order", so)["invoice_status"], "invoiced")
        l = self.get("account.move", a)["invoice_line_ids"][0]["id"]
        self.save("account.move", {"invoice_line_ids": [[1, l, {"quantity": 2}]]}, a)
        o = self.get("sale.order", so)
        self.assertEqual((o["line_ids"][0]["qty_invoiced"], o["line_ids"][0]["qty_to_invoice"], o["invoice_status"]), (2, 3, "to_invoice"))
        self.act("account.move", a, "action_post")
        b = self.act("sale.order", so, "action_invoice")["id"]
        self.assertEqual(self.get("account.move", b)["amount_total"], 321)       # 3 x 100 + 7%
        self.call("account.move", "unlink", ids=[b])
        self.assertEqual(self.lines("sale.order", so)[0]["qty_to_invoice"], 3)
        c = self.act("sale.order", so, "action_invoice")["id"]
        self.act("account.move", c, "action_cancel")                             # บิลที่ยกเลิกไม่นับ
        self.assertEqual(self.lines("sale.order", so)[0]["qty_to_invoice"], 3)
        self.assertEqual(self.accounts(), {"1130": 214, "2130": -14, "4100": -200})

    def test_partial_credit_note_reopens_quantity(self):
        so = self.confirmed(qty=5)
        inv = self.act("sale.order", so, "action_invoice")["id"]
        self.act("account.move", inv, "action_post")
        cn = self.act("account.move", inv, "action_reverse")["id"]
        l = self.get("account.move", cn)["invoice_line_ids"][0]["id"]
        self.save("account.move", {"invoice_line_ids": [[1, l, {"quantity": 2}]]}, cn)
        self.act("account.move", cn, "action_post")
        ln = self.lines("sale.order", so)[0]
        self.assertEqual((ln["qty_invoiced"], ln["qty_to_invoice"]), (3, 2))
        self.assertEqual(self.get("account.move", inv)["amount_residual"], 321)   # 535 - 214
        self.assertEqual(self.get("account.move", cn)["sale_id"][0], so)
        self.assertEqual(self.get("sale.order", so)["invoice_count"], 2)
        v = self.act("sale.order", so, "view_invoices")
        self.assertEqual((v["type"], sorted(v["domain"][0][2])), ("list", sorted([inv, cn])))
        self.balanced()

    def test_reverse_of_plain_invoice_has_no_order(self):
        inv = self.save("account.move", {"move_type": "out_invoice", "partner_id": self.cust, "invoice_line_ids": [
            [0, 0, {"product_id": self.prod, "name": "x", "quantity": 1, "price_unit": 10}]]})
        self.act("account.move", inv, "action_post")
        cn = self.get("account.move", self.act("account.move", inv, "action_reverse")["id"])
        self.assertEqual((cn["sale_id"], cn["purchase_id"], cn["amount_total"]), (None, None, 10))

    def test_return_from_customer(self):
        self.stock(10)
        so = self.confirmed(qty=5)
        p = self.deliver("sale_id", so)
        r = self.act("stock.picking", p, "action_return")["id"]
        m = self.get("stock.picking", r)
        self.assertEqual((m["sale_id"][0], m["kind"]), (so, "in"))
        self.save("stock.picking", {"move_ids": [[1, m["move_ids"][0]["id"], {"quantity": 2}]]}, r)
        self.act("stock.picking", r, "action_confirm")
        self.act("stock.picking", r, "action_done")
        self.assertEqual((self.lines("sale.order", so)[0]["qty_delivered"], self.on_hand()), (3, 7))
        self.assertEqual(self.act("sale.order", so, "view_pickings")["type"], "list")

    def test_cannot_return_more_than_was_delivered(self):
        self.stock(5)
        so = self.confirmed(qty=5)
        p = self.deliver("sale_id", so)
        with self.assertRaises(UserError):
            for _ in range(2):
                r = self.act("stock.picking", p, "action_return")["id"]
                self.act("stock.picking", r, "action_confirm")
                self.act("stock.picking", r, "action_done")
        self.assertEqual((self.lines("sale.order", so)[0]["qty_delivered"], self.on_hand()), (0, 5))

    def test_service_only_order(self):
        s = self.product("ติดตั้ง", 500, type="service")
        self.prod = s
        so = self.confirmed(qty=2, price=500)
        o = self.get("sale.order", so)
        self.assertEqual((o["picking_count"], o["invoice_status"], o["amount_total"]), (0, "to_invoice", 1070))
        inv = self.act("sale.order", so, "action_invoice")
        self.act("account.move", inv["id"], "action_post")
        self.assertEqual(self.accounts(), {"1130": 1070, "2130": -70, "4200": -1000})
        v = self.act("sale.order", so, "view_invoices")
        self.assertEqual(v, {"type": "form", "model": "account.move", "id": inv["id"]})

    def test_foreign_currency_order_to_payment(self):
        usd = self.usd((-10, 35), (0, 36))
        so = self.order(qty=1, price=100)
        self.save("sale.order", {"currency_id": usd, "date": day(-5)}, so)
        o = self.get("sale.order", so)
        self.assertEqual((o["amount_total"], o["currency_rate"], o["amount_base"]), (107, 35, 3745))    # 107 x 35
        ln = self.call("sale.order.line", "onchange", field="product_id",
                       vals={"product_id": self.prod, "quantity": 2, "_parent": {"currency_id": [usd, "USD"], "date": day(-5)}})
        self.assertEqual((ln["price_unit"], ln["price_subtotal"], ln["price_tax"]), (2.86, 5.72, 0.4))  # 100/35
        self.act("sale.order", so, "action_confirm")
        self.assertEqual(self.get("res.partner", self.cust)["sale_total"], 3745)
        inv = self.act("sale.order", so, "action_invoice")["id"]
        self.save("account.move", {"date": day(-5)}, inv)
        self.act("account.move", inv, "action_post")
        self.assertEqual(self.get("account.move", inv)["currency_id"][1], "USD")
        self.assertEqual(self.accounts(), {"1130": 3745, "2130": -245, "4100": -3500})
        d = self.act("account.move", inv, "action_register_payment")["defaults"]
        self.act("account.payment", self.save("account.payment", d), "action_post")
        # รับ 107 USD ที่ 36 = 3,852 กำไรอัตราแลกเปลี่ยน 107
        self.assertEqual(self.accounts(), {"1020": 3852, "2130": -245, "4100": -3500, "4900": -107})

    def test_currency_without_rate(self):
        usd = self.usd((0, 35))
        so = self.order()
        self.bad("อัตราแลกเปลี่ยน", self.save, "sale.order", {"currency_id": usd, "date": day(-1)}, so)
        self.assertEqual(self.get("sale.order", so)["currency_id"], None)

    def test_email_queue(self):
        so = self.order()
        self.bad("ไม่มีอีเมล", self.act, "sale.order", so, "action_email")
        self.save("res.partner", {"email": "buyer@example.com"}, self.cust)
        self.bad("ยังไม่ได้ตั้งค่า", self.act, "sale.order", so, "action_email")
        self.assertEqual(self.state("sale.order", so), "draft")
        self.mail_on()
        self.act("sale.order", so, "action_email")
        self.assertEqual(self.state("sale.order", so), "sent")
        self.act("sale.order", so, "action_confirm")
        self.act("sale.order", so, "action_email")
        self.assertEqual(self.state("sale.order", so), "confirmed")
        name = self.get("sale.order", so)["name"]
        ms = self.rows("mail.outbox", fields=["to", "subject", "body", "state"], order="id")
        self.assertEqual([(m["to"], m["subject"], m["state"]) for m in ms],
                         [("buyer@example.com", f"ใบเสนอราคา {name}", "queued"), ("buyer@example.com", f"ใบสั่งขาย {name}", "queued")])
        self.assertIn("รวมทั้งสิ้น 535.00 บาท", ms[0]["body"])
        self.assertIn("5 x 100.00 = 500.00", ms[0]["body"])

    def test_state_guards(self):
        so = self.order()
        self.bad("ยกเลิก", self.act, "sale.order", so, "action_draft")
        self.bad("ไม่มีรายการ", self.act, "sale.order", so, "action_invoice")
        self.act("sale.order", so, "action_send")
        self.assertEqual(self.state("sale.order", so), "sent")
        self.bad("ไม่ใช่ร่าง", self.act, "sale.order", so, "action_send")
        self.bad("ยกเลิกใบก่อนลบ", self.call, "sale.order", "unlink", ids=[so])
        self.act("sale.order", so, "action_confirm")
        self.bad("ยืนยันหรือยกเลิก", self.act, "sale.order", so, "action_confirm")
        inv = self.act("sale.order", so, "action_invoice")["id"]
        self.act("sale.order", so, "action_cancel")
        self.assertEqual((self.state("account.move", inv), self.pickings("sale_id", so)[0]["state"]), ("cancel", "cancel"))
        self.assertEqual(self.get("sale.order", so)["invoice_status"], "no")
        self.bad("ยกเลิกไปแล้ว", self.act, "sale.order", so, "action_cancel")
        self.act("sale.order", so, "action_draft")
        self.save("sale.order", {"client_ref": "PO-1"}, so)
        self.act("sale.order", so, "action_confirm")
        self.act("sale.order", so, "action_cancel")      # ใบส่งของรอบแรกยกเลิกอยู่แล้ว ข้ามไป
        self.assertEqual([p["state"] for p in self.pickings("sale_id", so)], ["cancel", "cancel"])
        empty = self.save("sale.order", {"partner_id": self.cust})
        self.bad("เพิ่มรายการ", self.act, "sale.order", empty, "action_confirm")
        self.assertTrue(self.call("sale.order", "unlink", ids=[empty]))
        self.assertEqual(self.total("sale.order", [["id", "=", empty]]), 0)

    def test_posted_invoice_blocks_cancel(self):
        so = self.confirmed()
        self.act("account.move", self.act("sale.order", so, "action_invoice")["id"], "action_post")
        self.bad("ลงบัญชีแล้ว", self.act, "sale.order", so, "action_cancel")
        self.assertEqual(self.state("sale.order", so), "confirmed")

    def test_cancel_without_id_touches_nothing(self):
        """เรียก RPC โดยไม่ระบุเลขที่ ต้องไม่ยกเลิกเอกสารที่ไม่เกี่ยวข้อง"""
        po = self.confirmed("purchase.order")
        pick = self.pickings("purchase_id", po)[0]["id"]
        bill = self.save("account.move", {"move_type": "in_invoice", "partner_id": self.vend})
        u = self.user("seller", grp_sales=True)
        with contextlib.suppress(UserError):
            self.call("sale.order", "action_cancel", uid=u)
        self.assertEqual((self.state("stock.picking", pick), self.state("account.move", bill)), ("ready", "draft"))

    def test_purchase_cancel_without_id_touches_nothing(self):
        """เหมือนกันฝั่งซื้อ และต้องไม่ข้ามไปถึงเอกสารของบริษัทอื่น"""
        so = self.confirmed()
        pick = self.pickings("sale_id", so)[0]["id"]
        u = self.user("buyer2", grp_purchase=True, current_company_id=self.second_company())
        with contextlib.suppress(UserError):
            self.call("purchase.order", "action_cancel", uid=u)
        self.assertEqual(self.state("stock.picking", pick), "waiting")

    def test_line_validation_and_direct_child_writes(self):
        for kw in ({"qty": 0}, {"qty": -1}, {"price": -5}, {"discount": 101}, {"discount": -1}):
            with self.assertRaises(UserError):
                self.order(**kw)
        a, b = self.order(qty=5), self.order(qty=1)
        l = self.lines("sale.order", a)[0]["id"]
        self.save("sale.order.line", {"quantity": 3}, l)
        self.assertEqual(self.get("sale.order", a)["amount_total"], 321)
        self.save("sale.order.line", {"order_id": b}, l)         # ย้ายบรรทัด ยอดทั้งสองใบต้องเปลี่ยน
        self.assertEqual([self.get("sale.order", i)["amount_total"] for i in (a, b)], [0, 428])
        self.act("sale.order", b, "action_confirm")
        self.bad("แก้ไขไม่ได้", self.save, "sale.order.line", {"order_id": b, "product_id": self.prod, "name": "แทรก"})
        self.bad("แก้ไขไม่ได้", self.call, "sale.order.line", "unlink", ids=[l])
        self.bad("โดยตรงไม่ได้", self.save, "sale.order.line", {"qty_invoiced": 9}, l)
        self.assertEqual(self.get("sale.order", b)["amount_total"], 428)

    def test_product_of_linked_move_is_fixed(self):
        other = self.product("อื่น")
        for model, field in (("sale.order", "sale_id"), ("purchase.order", "purchase_id")):
            m = self.pickings(field, self.confirmed(model))[0]["move_ids"][0]
            self.bad("เปลี่ยนสินค้า", self.save, "stock.move", {"product_id": other}, m)

    def test_company_isolation(self):
        so = self.order()
        l = self.lines("sale.order", so)[0]["id"]
        lead = self.save("crm.lead", {"name": "ดีลบริษัทหนึ่ง"})
        c2 = self.second_company()
        self.switch(c2)
        for model, i in (("sale.order", so), ("sale.order.line", l), ("crm.lead", lead)):
            self.assertEqual(self.total(model), 0)
            with self.assertRaises(AccessError):
                self.get(model, i)
        for act in ("action_confirm", "action_cancel", "view_invoices"):
            with self.assertRaises(AccessError):
                self.act("sale.order", so, act)
        self.bad("บริษัทอื่น", self.save, "sale.order.line", {"order_id": so, "product_id": self.prod, "name": "แทรก"})
        mine = self.confirmed()
        self.assertEqual(self.get("sale.order", mine)["company_id"][0], c2)
        self.assertEqual(self.get("res.partner", self.cust)["sale_total"], 535)
        self.switch(1)
        self.assertEqual([r["id"] for r in self.rows("sale.order")], [so])
        self.assertEqual(self.get("res.partner", self.cust)["sale_total"], 0)      # ของบริษัทหนึ่งยังเป็นร่าง

    def test_partner_smart_button(self):
        self.assertEqual(self.act("res.partner", self.cust, "view_sales")["domain"], [["partner_id", "=", self.cust]])

    def test_users_without_group(self):
        so, po = self.order(), self.order(model="purchase.order")
        u = self.user("nobody")
        for model, i in (("sale.order", so), ("purchase.order", po)):
            for fn in (lambda: self.call(model, "form_read", uid=u, ids=[i]), lambda: self.act(model, i, "action_confirm", uid=u),
                       lambda: self.call(model, "copy", uid=u, ids=[i]), lambda: self.call(model, "unlink", uid=u, ids=[i]),
                       lambda: self.total(model, uid=u), lambda: self.act(model, i, "view_invoices", uid=u)):
                with self.assertRaises(AccessError):
                    fn()
        acc = self.user("acc", grp_account=True)                # ดูได้อย่างเดียว
        self.assertEqual(self.total("sale.order", uid=acc), 1)
        with self.assertRaises(AccessError):
            self.act("sale.order", so, "action_confirm", uid=acc)


# ---------------------------------------------------------------- ซื้อ
class TestPurchase(Biz):
    def test_partial_receipt_and_bills(self):
        po = self.confirmed("purchase.order", qty=10, price=60)
        p = self.pickings("purchase_id", po)[0]
        self.save("stock.picking", {"move_ids": [[1, p["move_ids"][0], {"qty_done": 4}]]}, p["id"])
        self.act("stock.picking", p["id"], "action_done")
        b1 = self.act("purchase.order", po, "action_invoice")["id"]
        self.assertEqual(self.get("account.move", b1)["amount_total"], 256.8)       # 4 x 60 x 1.07
        self.assertEqual(self.get("purchase.order", po)["invoice_status"], "invoiced")
        self.bad("รอวางบิล", self.act, "purchase.order", po, "action_invoice")
        self.act("account.move", b1, "action_post")
        self.deliver("purchase_id", po)                          # ใบค้างรับ 6
        b2 = self.act("purchase.order", po, "action_invoice")["id"]
        self.assertEqual(self.get("account.move", b2)["amount_untaxed"], 360)
        self.act("account.move", b2, "action_post")
        self.assertEqual(self.accounts(), {"1150": 42, "2110": -642, "5100": 600})
        dn = self.act("account.move", b1, "action_reverse")["id"]
        self.assertEqual(self.get("account.move", dn)["purchase_id"][0], po)
        self.act("account.move", dn, "action_post")
        self.assertEqual(self.lines("purchase.order", po)[0]["qty_to_invoice"], 4)
        self.assertEqual(self.accounts(), {"1150": 25.2, "2110": -385.2, "5100": 360})
        self.assertEqual(len(self.act("purchase.order", po, "view_invoices")["domain"][0][2]), 3)
        self.assertEqual(len(self.act("purchase.order", po, "view_pickings")["domain"][0][2]), 2)
        o = self.get("purchase.order", po)
        self.assertEqual((o["picking_count"], o["invoice_count"]), (2, 3))

    def test_service_is_billed_without_receipt(self):
        self.prod = self.product("ค่าขนส่ง", type="service")
        po = self.confirmed("purchase.order", qty=2, price=50)
        self.assertEqual(self.pickings("purchase_id", po), [])
        b = self.act("purchase.order", po, "action_invoice")["id"]
        self.assertEqual(self.get("account.move", b)["amount_total"], 107)

    def test_foreign_currency_cost_and_approval(self):
        usd = self.usd((0, 35))
        self.save("res.company", {"po_approval_amount": 3000}, 1)
        u, boss = self.user("buyer", grp_purchase=True), self.user("boss", grp_purchase=True, grp_purchase_manager=True)
        po = self.order(qty=10, price=10, model="purchase.order")
        self.save("purchase.order", {"currency_id": usd}, po)
        self.assertEqual(self.get("purchase.order", po)["amount_base"], 3745)
        self.act("purchase.order", po, "action_confirm", uid=u)  # 107 USD = 3,745 บาท เกิน 3,000
        self.assertEqual(self.state("purchase.order", po), "to_approve")
        self.bad("แก้ไขไม่ได้", self.save, "purchase.order.line", {"price_unit": 1}, self.lines("purchase.order", po)[0]["id"], uid=u)
        self.act("purchase.order", po, "action_approve", uid=boss)
        self.bad("ไม่ได้รออนุมัติ", self.act, "purchase.order", po, "action_approve", uid=boss)
        self.deliver("purchase_id", po)
        self.assertEqual(self.get("product.product", self.prod)["standard_price"], 350)      # 10 USD x 35

    def test_approval_boundary(self):
        self.save("res.company", {"po_approval_amount": 107}, 1)
        u = self.user("buyer", grp_purchase=True)
        exact, below = (self.order(qty=1, price=p, model="purchase.order") for p in (100, 99))
        for i, want in ((exact, "to_approve"), (below, "confirmed")):
            self.act("purchase.order", i, "action_confirm", uid=u)
            self.assertEqual(self.state("purchase.order", i), want)
        self.act("purchase.order", exact, "action_cancel", uid=u)
        self.act("purchase.order", exact, "action_draft", uid=u)
        self.assertEqual(self.state("purchase.order", exact), "draft")

    def test_average_cost_with_same_product_on_two_lines(self):
        tax = self.get("product.product", self.prod)["purchase_tax_id"][0]
        ln = lambda price: [0, 0, {"product_id": self.prod, "name": "x", "quantity": 10, "price_unit": price, "tax_id": tax}]
        po = self.save("purchase.order", {"partner_id": self.vend, "line_ids": [ln(100), ln(200)]})
        self.act("purchase.order", po, "action_confirm")
        self.deliver("purchase_id", po)
        # (10 x 100 + 10 x 200) / 20
        self.assertEqual(self.get("product.product", self.prod)["standard_price"], 150)

    def test_guards_and_email(self):
        po = self.order(model="purchase.order")
        self.bad("ยกเลิก", self.act, "purchase.order", po, "action_draft")
        self.save("res.partner", {"email": "v@example.com"}, self.vend)
        self.mail_on()
        self.act("purchase.order", po, "action_email")
        self.assertEqual(self.state("purchase.order", po), "draft")
        self.act("purchase.order", po, "action_confirm")
        self.act("purchase.order", po, "action_email")
        self.assertEqual([m["subject"].split()[0] for m in self.rows("mail.outbox", fields=["subject"], order="id")], ["ขอใบเสนอราคา", "ใบสั่งซื้อ"])
        self.bad("ยืนยันหรือยกเลิก", self.act, "purchase.order", po, "action_confirm")
        with self.assertRaises(UserError):
            self.call("purchase.order", "unlink", ids=[po])
        self.bad("ยกเลิกใบก่อนลบ", self.app.run, 1, lambda e: e["purchase.order"].browse(po).unlink())
        self.act("purchase.order", po, "action_cancel")
        self.assertEqual(self.pickings("purchase_id", po)[0]["state"], "cancel")
        self.bad("ยกเลิกไปแล้ว", self.act, "purchase.order", po, "action_cancel")
        empty = self.save("purchase.order", {"partner_id": self.vend})
        self.bad("เพิ่มรายการ", self.act, "purchase.order", empty, "action_confirm")
        self.assertTrue(self.call("purchase.order", "unlink", ids=[empty]))

    def test_onchange_uses_cost_and_purchase_tax(self):
        o = self.call("purchase.order.line", "onchange", field="product_id", vals={"product_id": self.prod, "quantity": 3})
        self.assertEqual((o["price_unit"], o["price_subtotal"], o["price_tax"]), (60, 180, 12.6))
        self.assertIn("ซื้อ", o["tax_id"][1])

    def test_company_isolation(self):
        po = self.order(model="purchase.order")
        self.switch(self.second_company())
        self.assertEqual(self.total("purchase.order"), 0)
        with self.assertRaises(AccessError):
            self.act("purchase.order", po, "action_confirm")


# ---------------------------------------------------------------- CRM
class TestCrm(Biz):
    def stage(self, name):
        return self.rows("crm.stage", [("name", "=", name)])[0]["id"]

    def test_won_lost_restore(self):
        l = self.save("crm.lead", {"name": "ดีล", "expected_revenue": 1000})
        d = self.get("crm.lead", l)
        self.assertEqual((d["stage_id"][1], d["probability"]), ("ใหม่", 10))
        self.save("crm.lead", {"lost_reason": "แพง"}, l)
        self.act("crm.lead", l, "action_lost")
        self.assertEqual((self.get("crm.lead", l)["probability"], self.total("crm.lead")), (0, 0))
        self.assertEqual(self.total("crm.lead", [["active", "=", False]]), 1)
        self.assertIn("เสียโอกาส: แพง", [m["body"] for m in self.call("crm.lead", "messages", ids=[l])])
        self.act("crm.lead", l, "action_restore")
        self.assertEqual((self.get("crm.lead", l)["probability"], self.total("crm.lead")), (10, 1))
        self.act("crm.lead", l, "action_won")
        d = self.get("crm.lead", l)
        self.assertEqual((d["stage_id"][1], d["probability"], d["active"]), ("ปิดการขายได้", 100, True))
        self.bad("โดยตรงไม่ได้", self.save, "crm.lead", {"active": False}, l)

    def test_won_needs_a_won_stage(self):
        l = self.save("crm.lead", {"name": "ดีล"})
        self.save("crm.stage", {"is_won": False}, self.stage("ปิดการขายได้"))
        self.bad("ยังไม่มีขั้นตอน", self.act, "crm.lead", l, "action_won")

    def test_stage_probability_flows_to_leads(self):
        l = self.save("crm.lead", {"name": "ดีล"})
        self.save("crm.stage", {"probability": 25}, self.stage("ใหม่"))
        self.assertEqual(self.get("crm.lead", l)["probability"], 25)

    def test_quote(self):
        u = self.user("seller", grp_sales=True)
        l = self.save("crm.lead", {"name": "ดีล"}, uid=u)
        self.bad("เลือกลูกค้า", self.act, "crm.lead", l, "action_quote")
        self.save("crm.lead", {"partner_id": self.cust}, l)
        r = self.act("crm.lead", l, "action_quote")
        o = self.get("sale.order", r["id"])
        self.assertEqual((o["partner_id"][0], o["user_id"][0], o["lead_id"][0], o["state"]), (self.cust, u, l, "draft"))
        self.assertEqual(self.act("crm.lead", l, "view_orders"), {"type": "form", "model": "sale.order", "id": o["id"]})
        self.act("crm.lead", l, "action_quote")
        self.assertEqual((self.get("crm.lead", l)["order_count"], self.act("crm.lead", l, "view_orders")["type"]), (2, "list"))

    def test_kanban(self):
        won = self.stage("ปิดการขายได้")
        a = self.save("crm.lead", {"name": "ก", "expected_revenue": 100})
        self.save("crm.lead", {"name": "ข", "expected_revenue": 250, "stage_id": won})
        g = lambda: [(x["label"], x["count"], x["sums"]["expected_revenue"]) for x in
                     self.call("crm.lead", "read_group", domain=[], groupby="stage_id", sums=["expected_revenue"])]
        self.assertEqual(g(), [("ใหม่", 1, 100), ("ปิดการขายได้", 1, 250)])
        self.save("crm.lead", {"stage_id": won}, a)              # ลากการ์ด
        self.assertEqual(g(), [("ปิดการขายได้", 2, 350)])
        info = self.app.run(1, self.app.session_info)["models"]
        k = info["crm.lead"]["views"]["kanban"]
        self.assertEqual((k["group"], k["drag"], k["quick"]), ("stage_id", True, "name"))
        self.assertLessEqual(set(k["fields"]), set(info["crm.lead"]["fields"]))


# ---------------------------------------------------------------- หน้าร้าน
class TestPos(Biz):
    def setUp(self):
        super().setUp()
        self.stock(10)
        self.u = self.user("cashier", grp_pos=True)

    def pos(self, method, uid=None, **a):
        return self.call("pos.session", method, uid=uid or self.u, **a)

    def item(self, qty=1, product=None, **kw):
        return {"product_id": product or self.prod, "quantity": qty, **kw}

    def lots(self, product):
        return {r["name"]: r["qty"] for r in self.rows("stock.lot", [("product_id", "=", product)], ["name", "qty"])}

    def test_full_shift(self):
        incl_tax = self.rows("account.tax", [("price_include", "=", True)])[0]["id"]
        incl = self.product("ราคารวม", 107, sale_tax_id=incl_tax, code="IN", barcode="885")
        srv = self.product("ห่อของขวัญ", 50, type="service")
        self.put(incl, 3)
        self.assertIsNone(self.pos("current"))
        self.assertEqual(self.pos("open_session", opening=1000)["expected"], 1000)
        got = {p["id"]: p for p in self.pos("products")}
        self.assertEqual([got[i]["price"] for i in (self.prod, incl, srv)], [107, 107, 53.5])
        self.assertEqual([got[i]["stock"] for i in (self.prod, incl, srv)], [10, 3, None])
        self.assertEqual([p["id"] for p in self.pos("products", term="885")], [incl])
        # ราคาที่ส่งมาจากหน้าเว็บต้องไม่ถูกใช้
        a = self.pos("sell", lines=[self.item(2, price_unit=1, tax_id=None)], cash=200, bank=100)
        self.assertEqual((a["total"], a["change"]), (214, 86))
        b = self.pos("sell", lines=[self.item(1, incl)], cash=107, partner_id=self.cust)
        self.assertEqual((b["total"], b["change"]), (107, 0))
        self.pos("sell", lines=[self.item(1, srv)], cash=60)
        self.assertEqual((self.on_hand(), self.on_hand(incl)), (8, 2))
        o = self.get("pos.order", a["id"])
        self.assertEqual((o["amount_untaxed"], o["amount_tax"], o["cash"], o["bank"], o["received"]), (200, 14, 114, 100, 200))
        o = self.get("pos.order", b["id"])
        self.assertEqual((o["amount_untaxed"], o["amount_tax"], o["partner_id"][0]), (100, 7, self.cust))
        cur = self.pos("current")
        # เงินสด 114 + 107 + 53.50 = 274.50
        self.assertEqual((cur["total"], cur["expected"], len(cur["orders"])), (374.5, 1274.5, 3))
        self.assertEqual(self.accounts(), {})                    # ยังไม่ลงบัญชีจนกว่าจะปิดกะ
        r = self.pos("close", counted=1270)
        self.assertEqual((r["total"], r["expected"], r["diff"]), (374.5, 1274.5, -4.5))
        self.assertEqual(self.accounts(), {"1010": 270, "1020": 100, "2130": -24.5, "4100": -300, "4200": -50, "5960": 4.5})
        self.balanced()
        vat = self.call("account.report", "get", kind="vat", start=day(0), end=day(0))["sections"][0]
        self.assertEqual((len(vat["rows"]), vat["total"][1:]), (1, [350, 24.5]))
        self.assertIn(r["name"], vat["rows"][0][0])
        self.assertEqual(self.call("account.report", "get", kind="vat", start=day(1), end=day(1))["sections"][0]["total"][1:], [0, 0])
        self.assertIsNone(self.pos("current"))
        s = self.rows("pos.session", fields=["state", "entry_id"])[0]
        self.assertEqual((s["state"], self.get("account.move", s["entry_id"][0])["state"]), ("closed", "posted"))

    def test_cash_over(self):
        self.pos("open_session", opening="100")
        self.pos("sell", lines=[self.item(1)], cash=107)
        self.assertEqual(self.pos("close", counted="212")["diff"], 5)
        self.assertEqual(self.accounts(), {"1010": 112, "2130": -7, "4100": -100, "5960": -5})

    def test_empty_session(self):
        self.pos("open_session", opening=500)
        self.assertEqual(self.pos("close", counted=500), {"name": "SHIFT/00001", "total": 0, "expected": 500, "diff": 0})
        self.assertEqual(self.rows("pos.session", fields=["entry_id"])[0]["entry_id"], None)
        self.pos("open_session")
        self.pos("close", counted=20)                            # ไม่มีขายแต่เงินเกิน ยังต้องลงบัญชี
        self.assertEqual(self.accounts(), {"1010": 20, "5960": -20})

    def test_payment_rules(self):
        self.pos("open_session")
        one = [self.item(1)]
        self.bad("ขาดอีก 7.00", self.pos, "sell", lines=one, cash=100)
        self.bad("ขาดอีก 107.00", self.pos, "sell", lines=one)
        for kw in ({"cash": -1, "bank": 107}, {"cash": 107, "bank": -1}, {"bank": 108}):
            self.bad("ยอดรับเงิน", self.pos, "sell", lines=one, **kw)
        for v in ("abc", float("nan"), float("inf"), [5], {"a": 1}):
            with self.assertRaises(UserError):
                self.pos("sell", lines=one, cash=v)
        self.assertEqual((self.on_hand(), self.total("pos.order")), (10, 0))        # ไม่เหลือเศษจากการขายที่ล้มเหลว
        self.assertEqual(self.pos("sell", lines=one, bank=107)["change"], 0)
        self.assertEqual(self.pos("sell", lines=[self.item(1, discount=100)])["total"], 0)
        self.assertEqual(self.pos("sell", lines=[self.item(1, discount=10)], cash=100)["change"], 3.7)     # 96.30

    def test_malformed_cart(self):
        self.pos("open_session")
        off, old = self.product("เลิกขาย", sale_ok=False), self.product("เก่า", active=False)
        self.bad("ตะกร้า", self.pos, "sell", lines=[])
        for pid in (off, old, 99999):
            self.bad("ขายไม่ได้", self.pos, "sell", lines=[self.item(1, pid)], cash=999)
        for q in (0, -1, float("nan"), float("inf"), "x", 0.00001, None):
            with self.assertRaises(UserError):
                self.pos("sell", lines=[self.item(q)], cash=999)
        for d in (-1, 101, "x"):
            with self.assertRaises(UserError):
                self.pos("sell", lines=[self.item(1, discount=d)], cash=999)
        for lines in ("abc", [1], [{}], [{"product_id": None}], {"product_id": 1}):
            # คำขอผิดรูปแบบ HTTP ตอบ 400
            with self.assertRaises((UserError, TypeError, KeyError, ValueError)):
                self.pos("sell", lines=lines, cash=999)
        with self.assertRaises(UserError):
            self.pos("sell", lines=[self.item(1)], cash=999, partner_id=99999)
        self.assertEqual((self.on_hand(), self.total("pos.order")), (10, 0))
        self.assertEqual(self.pos("sell", lines=[{"product_id": str(self.prod), "quantity": "2"}], cash="214")["total"], 214)

    def test_duplicate_products_and_reservations(self):
        self.pos("open_session")
        self.confirmed(qty=4)                                    # จองไว้ 4 เหลือขายได้ 6
        self.assertEqual(self.pos("products")[0]["stock"], 6)
        self.bad("เหลือขายได้ 6", self.pos, "sell", lines=[self.item(4), self.item(3)], cash=9999)
        self.assertEqual(self.pos("sell", lines=[self.item(4), self.item(2)], cash=642)["total"], 642)
        self.assertEqual(self.on_hand(), 4)
        self.bad("เหลือขายได้ 0", self.pos, "sell", lines=[self.item(1)], cash=9999)

    def test_refund(self):
        self.pos("open_session", opening=500)
        a = self.pos("sell", lines=[self.item(3)], cash=300, bank=21)
        so = self.confirmed(qty=10)                              # จองได้ 7
        r = self.pos("refund", order_id=a["id"])
        self.assertEqual((r["total"], self.on_hand()), (-321, 10))
        self.assertEqual(self.get("stock.picking", self.pickings("sale_id", so)[0]["id"])["state"], "ready")
        o = self.get("pos.order", r["id"])
        self.assertEqual((o["cash"], o["bank"], o["amount_tax"], o["refund_of_id"][0]), (-300, -21, -21, a["id"]))
        for i in (a["id"], r["id"], 99999):                      # คืนซ้ำ คืนใบคืน ใบที่ไม่มี
            self.bad("คืนใบนี้ไม่ได้", self.pos, "refund", order_id=i)
        cur = self.pos("current")
        self.assertEqual((cur["expected"], cur["total"]), (500, 0))
        self.assertEqual([(x["refunded"], x["refund"]) for x in cur["orders"]], [(False, True), (True, False)])
        self.pos("close", counted=500)
        self.assertEqual(self.accounts(), {})

    def test_refund_wakes_waiting_delivery(self):
        self.pos("open_session")
        a = self.pos("sell", lines=[self.item(10)], cash=1070)
        so = self.confirmed(qty=2)
        self.assertEqual(self.pickings("sale_id", so)[0]["state"], "waiting")
        self.pos("refund", order_id=a["id"])
        self.assertEqual(self.pickings("sale_id", so)[0]["state"], "ready")

    def test_refund_in_later_shift(self):
        self.pos("open_session")
        a = self.pos("sell", lines=[self.item(1)], cash=107)
        self.pos("close", counted=107)
        self.pos("open_session", opening=200)
        self.pos("refund", order_id=a["id"])
        self.assertEqual(self.pos("close", counted=93)["diff"], 0)
        self.assertEqual(self.accounts(), {})                    # กะสองกลับรายการกะแรกพอดี
        vat = self.call("account.report", "get", kind="vat", start=day(0), end=day(0))["sections"][0]
        self.assertEqual([r[1:] for r in vat["rows"]], [[100, 7], [-100, -7]])

    def test_refund_repays_original_amount_after_tax_change(self):
        """แก้อัตราภาษีระหว่างนั้น เงินและยอดใบคืนต้องเท่าใบเดิม และต้องปิดกะได้"""
        self.pos("open_session")
        a = self.pos("sell", lines=[self.item(1)], cash=107)
        tax = self.get("product.product", self.prod)["sale_tax_id"][0]
        self.save("account.tax", {"rate": 10}, tax)
        self.assertEqual(self.pos("refund", order_id=a["id"])["total"], -107)
        self.assertEqual(self.pos("close", counted=0)["diff"], 0)

    def test_can_close_after_tax_rate_is_changed(self):
        """แก้อัตราภาษีเป็น 0 หลังขาย ยอดภาษีที่เก็บไปแล้วยังต้องลงบัญชี และปิดกะได้"""
        self.pos("open_session")
        self.pos("sell", lines=[self.item(1)], cash=107)
        self.save("account.tax", {"rate": 0}, self.get("product.product", self.prod)["sale_tax_id"][0])
        self.pos("close", counted=107)
        self.assertEqual(self.accounts(), {"1010": 107, "2130": -7, "4100": -100})

    def test_out_of_range_ids_do_not_crash(self):
        """ตัวเลขใหญ่เกินต้องได้ข้อผิดพลาดแบบคำขอผิด (400) ไม่ใช่ OverflowError ที่กลายเป็น 500"""
        self.pos("open_session")
        for i in (float("inf"), 10 ** 30):
            for fn in (lambda: self.pos("sell", lines=[self.item(1, i)], cash=107), lambda: self.pos("refund", order_id=i)):
                with self.subTest(i=i), self.assertRaises((UserError, ValueError, TypeError)):
                    fn()

    def lot_product(self, name="นม"):
        return self.product(name, tracking="lot")

    def test_refund_returns_same_lots(self):
        p = self.lot_product()
        for lot, q, exp in (("B", 5, 60), ("A", 3, 30)):
            self.put(p, q, lot_name=lot)
            self.save("stock.lot", {"expiry": day(exp)}, self.rows("stock.lot", [("name", "=", lot)])[0]["id"])
        self.pos("open_session")
        a = self.pos("sell", lines=[self.item(2, p), self.item(2, p)], cash=428)
        self.assertEqual(self.lots(p), {"A": 0, "B": 4})         # หมดอายุก่อนออกก่อน: A 3 + B 1
        self.pos("refund", order_id=a["id"])
        self.assertEqual(self.lots(p), {"A": 3, "B": 5})

    def test_refund_lots_with_same_receipt_number_in_other_company(self):
        """เลขใบเสร็จนับแยกบริษัท จึงซ้ำกันได้ ต้องไม่หยิบล็อตของอีกบริษัท"""
        p = self.lot_product()
        self.put(p, 5, lot_name="A")
        self.pos("open_session", uid=1)
        a = self.pos("sell", uid=1, lines=[self.item(2, p)], cash=214)
        self.switch(self.second_company())
        self.put(p, 5, lot_name="B")
        self.pos("open_session", uid=1)
        b = self.pos("sell", uid=1, lines=[self.item(3, p)], cash=321)
        self.assertEqual(a["name"], b["name"])
        self.switch(1)
        self.pos("refund", uid=1, order_id=a["id"])
        self.assertEqual(self.lots(p), {"A": 5, "B": 0})

    def test_two_users_and_session_rules(self):
        self.bad("ยังไม่ได้เปิดกะ", self.pos, "sell", lines=[self.item(1)], cash=107)
        self.bad("ยังไม่ได้เปิดกะ", self.pos, "products")
        for v in (-1, "x", float("nan")):
            with self.assertRaises(UserError):
                self.pos("open_session", opening=v)
        v = self.user("cashier2", grp_pos=True)
        s1, s2 = self.pos("open_session", opening=1), self.pos("open_session", uid=v, opening=2)
        self.assertNotEqual(s1["id"], s2["id"])
        self.bad("เปิดอยู่แล้ว", self.pos, "open_session")
        a = self.pos("sell", lines=[self.item(1)], cash=107)
        self.assertEqual((self.pos("current")["expected"], self.pos("current", uid=v)["expected"]), (108, 2))
        self.pos("refund", uid=v, order_id=a["id"])              # คืนที่เครื่องอื่นได้ เงินออกจากลิ้นชักของคนคืน
        self.assertEqual((self.pos("current")["expected"], self.pos("current", uid=v)["expected"]), (108, -105))
        for x in (-1, "x", float("nan")):
            with self.assertRaises(UserError):
                self.pos("close", counted=x)
        self.pos("close", counted=108)
        self.assertEqual(self.pos("current", uid=v)["id"], s2["id"])       # ปิดกะตัวเองไม่กระทบกะคนอื่น

    def test_access(self):
        n, acc = self.user("nobody"), self.user("acc", grp_account=True)
        with self.assertRaises(AccessError):
            self.pos("current", uid=n)
        self.bad("เฉพาะพนักงาน", self.pos, "open_session", uid=acc)
        self.pos("open_session")
        a = self.pos("sell", lines=[self.item(1)], cash=107)
        line = self.get("pos.order", a["id"])["line_ids"][0]["id"]
        for model, vals, i in (("pos.order", {"cash": 0}, a["id"]), ("pos.order.line", {"quantity": 9}, line), ("pos.session", {"opening": 9}, 1)):
            with self.assertRaises(UserError):
                self.save(model, vals, i, uid=self.u)
            with self.assertRaises(AccessError):
                self.call(model, "unlink", uid=self.u, ids=[i])
        with self.assertRaises(AccessError):
            self.total("account.move", uid=self.u)

    def test_other_company_order(self):
        self.pos("open_session", uid=1)
        a = self.pos("sell", uid=1, lines=[self.item(1)], cash=107)
        self.switch(self.second_company())
        self.assertIsNone(self.pos("current", uid=1))
        self.pos("open_session", uid=1)
        self.bad("คืนใบนี้ไม่ได้", self.pos, "refund", uid=1, order_id=a["id"])
        self.bad("เหลือขายได้ 0", self.pos, "sell", uid=1, lines=[self.item(1)], cash=107)      # สต๊อกอยู่บริษัทหนึ่ง
        self.put(self.prod, 1)
        self.pos("sell", uid=1, lines=[self.item(1)], cash=107)
        self.pos("close", uid=1, counted=107)
        self.assertEqual(self.accounts(), {"1010": 107, "2130": -7, "4100": -100})
        self.switch(1)
        self.assertEqual(self.accounts(), {})

    def test_perpetual_cost_of_sale(self):
        self.save("res.company", {"valuation": "perpetual"}, 1)
        self.pos("open_session")
        a = self.pos("sell", lines=[self.item(2)], cash=214)
        self.assertEqual(self.accounts(), {"1140": -120, "5000": 120})      # 2 x ต้นทุน 60
        self.pos("refund", order_id=a["id"])
        self.assertEqual(self.accounts(), {})


# ---------------------------------------------------------------- ร้านออนไลน์
class TestShop(Biz):
    good = {"name": "สมชาย", "phone": "081-234-5678", "email": "Som@Example.com", "address": "1 ถนนหลัก"}

    def setUp(self):
        super().setUp()
        self.save("product.product", {"published": True, "description": "ไม้แท้"}, self.prod)

    def shop(self, name, body):
        return self.app.run(None, lambda e: self.app.reg.public[name](e.sudo(), body))

    def buy(self, *items, **kw):
        return self.shop("order", {**self.good, "items": list(items) or [{"id": self.prod, "quantity": 2}], **kw})

    def test_only_published_and_no_leak(self):
        self.product("ลับ")
        for kw in ({"sale_ok": False}, {"active": False}):
            self.product("ไม่ขาย", published=True, **kw)
        srv = self.product("บริการ", 50, type="service", published=True)
        r = self.shop("products", {})
        self.assertEqual({p["id"] for p in r["products"]}, {self.prod, srv})
        for p in r["products"]:
            self.assertEqual(set(p), {"id", "name", "category", "description", "price", "net", "rate", "include", "unit", "available"})
        got = {p["id"]: p for p in r["products"]}
        self.assertEqual((got[self.prod]["price"], got[self.prod]["available"], got[self.prod]["description"]), (107, False, "ไม้แท้"))
        self.assertEqual((got[srv]["price"], got[srv]["available"]), (53.5, True))
        self.assertNotIn("standard_price", json.dumps(r))
        self.stock(1)
        self.assertEqual([p["available"] for p in self.shop("products", {"term": " โต๊ะ "})["products"]], [True])
        self.confirmed(qty=1)                                    # ถูกจองหมด
        self.assertFalse(self.shop("products", {"term": "โต๊ะ"})["products"][0]["available"])
        self.assertEqual(self.shop("products", {"term": "%"})["products"], [])

    def test_order_creates_draft_quotation(self):
        r = self.buy({"id": self.prod, "quantity": 2, "price": 1, "price_unit": 1})
        self.assertEqual(r["total"], 214)
        self.assertEqual(set(r), {"name", "total"})
        o = self.rows("sale.order", [("web", "=", True)], ["name", "state", "web_contact", "partner_id", "user_id", "note", "company_id"])[0]
        self.assertEqual((o["name"], o["state"], o["user_id"], o["web_contact"], o["note"]),
                         (r["name"], "draft", None, "สมชาย 081-234-5678", "ส่งที่: 1 ถนนหลัก"))
        p = self.get("res.partner", o["partner_id"][0])
        self.assertEqual((p["name"], p["email"], p["street"], p["kind"], p["customer"]), ("สมชาย", "som@example.com", "1 ถนนหลัก", "person", True))
        self.assertIn("ลูกค้าสั่งซื้อจากร้านออนไลน์", [m["body"] for m in self.call("sale.order", "messages", ids=[o["id"]])])
        self.act("sale.order", o["id"], "action_confirm")

    def test_never_modifies_existing_partner(self):
        self.save("res.partner", {"email": "som@example.com", "phone": "02", "street": "เดิม"}, self.cust)
        before = self.get("res.partner", self.cust)
        n = self.total("res.partner")
        self.buy()
        after = self.get("res.partner", self.cust)
        self.assertEqual({k: v for k, v in before.items()}, after)
        self.assertEqual((self.total("res.partner"), self.rows("sale.order", fields=["partner_id"])[0]["partner_id"][0]), (n, self.cust))
        self.buy(email="")                                       # ไม่มีอีเมล = ลูกค้าใหม่เสมอ
        self.assertEqual(self.total("res.partner"), n + 1)

    def test_validation(self):
        it = {"id": self.prod, "quantity": 1}
        for kw in ({"name": ""}, {"name": None}, {"phone": "12"}, {"phone": "abcdefghij"}, {"address": "  "}, {"phone": ["x"]}):
            self.bad("กรอกชื่อ", self.buy, it, **kw)
        for e in ("x", "a@b", "a b@c.d", "a@b.c,d@e.f", 5):
            self.bad("อีเมลไม่ถูกต้อง", self.buy, it, email=e)
        for items in (None, [], {}, "abc", 5, [it] * 51):
            self.bad("ตะกร้า", self.buy, items=items)
        hidden = self.product("ลับ")
        for i in (hidden, 999, None, "1", -1):
            self.bad("ไม่ได้ขายแล้ว", self.buy, {"id": i, "quantity": 1})
        for q in (0, -1, 1000, 1.5, "1", None, True, float("nan"), [1]):
            self.bad("จำนวนต้อง", self.buy, {"id": self.prod, "quantity": q})
        self.assertEqual(self.total("sale.order"), 0)
        self.buy(*[it] * 50, name="ก" * 500)
        self.assertEqual(self.get("sale.order", self.rows("sale.order")[0]["id"])["amount_total"], 5350)

    def test_every_searchable_product_can_be_ordered(self):
        """สินค้าที่ค้นเจอในร้านต้องสั่งได้ แม้มีสินค้าเกิน 200 รายการ"""
        def fill(env):
            P = env.sudo()["product.product"]
            for i in range(200):
                P.create({"name": f"A{i:03}", "published": True, "type": "service"})
            return P.create({"name": "Zlast", "published": True, "type": "service", "list_price": 10}).id
        last = self.app.run(None, fill)
        self.assertEqual([p["id"] for p in self.shop("products", {"term": "Zlast"})["products"]], [last])
        self.assertEqual(self.buy({"id": last, "quantity": 1})["total"], 10.7)

    def test_http_any_json_never_500(self):
        srv = serve(self.app, port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def post(name, raw):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
            c.request("POST", "/shop/api/" + name, raw.encode(), {"Content-Type": "application/json"})
            r = c.getresponse()
            data = json.loads(r.read())
            c.close()
            return r.status, data
        it = {"id": self.prod, "quantity": 1}
        with contextlib.redirect_stderr(io.StringIO()):
            for raw in ("[]", "null", "1", '"x"', "{", "true"):
                for n in ("products", "order"):
                    self.assertEqual(post(n, raw)[0], 400, (n, raw))
            self.app.hits.clear()
            for bad in ([1], ["x"], [None], [[]], [{"id": [], "quantity": 1}], [{"id": {}, "quantity": 1}], [{}]):
                self.app.hits.clear()
                self.assertEqual(post("order", json.dumps({**self.good, "items": bad}))[0], 400, bad)
            for t in (1, 1.5, True, [], {}, ["x"], "'", "\\", "ก" * 5000):
                self.assertEqual(post("products", json.dumps({"term": t}))[0], 200, t)
            self.assertEqual(post("nope", "{}")[0], 404)
            with self.subTest("ซ้อนลึก"):
                self.assertEqual(post("products", "[" * 100000)[0], 400)
            self.app.hits.clear()
            codes = [post("order", json.dumps({**self.good, "items": [it]}))[0] for _ in range(11)]
        self.assertEqual(codes, [200] * 10 + [400])
        self.assertEqual(self.total("sale.order"), 10)


# ---------------------------------------------------------------- บุคคล
class TestHr(Biz):
    def setUp(self):
        super().setUp()
        self.hr, self.boss, self.worker, self.other = (self.user(n, **g) for n, g in (
            ("hrr", {"grp_hr": True}), ("bosss", {}), ("worker", {}), ("other", {})))
        self.dep = self.save("hr.department", {"name": "ขาย"})
        e = lambda n, u, d: self.save("hr.employee", {"name": n, "user_id": u, "department_id": d})
        self.e_boss, self.e_worker = e("หัวหน้า", self.boss, self.dep), e("ลูกน้อง", self.worker, self.dep)
        self.e_other, self.e_hr = e("คนอื่น", self.other, None), e("บุคคล", self.hr, None)
        self.save("hr.department", {"manager_id": self.e_boss}, self.dep)

    def leave(self, uid, a="2026-06-01", b="2026-06-02", submit=True, **kw):       # 1 มิ.ย. 2026 = วันจันทร์
        i = self.save("hr.leave", {"date_from": a, "date_to": b, **kw}, uid=uid)
        if submit:
            self.act("hr.leave", i, "action_submit", uid=uid)
        return i

    def test_one_step(self):
        a = self.leave(self.worker)
        self.assertEqual(self.get("hr.leave", a)["employee_id"][0], self.e_worker)       # ค่าเริ่มต้น = ตัวเอง
        self.bad("เฉพาะหัวหน้า", self.act, "hr.leave", a, "action_approve", uid=self.worker)
        with self.assertRaises(AccessError):
            self.act("hr.leave", a, "action_approve", uid=self.other)
        self.assertTrue(self.call("hr.leave", "form_read", uid=self.boss, ids=[a])["can_decide"])
        self.assertFalse(self.call("hr.leave", "form_read", uid=self.worker, ids=[a])["can_decide"])
        self.act("hr.leave", a, "action_approve", uid=self.boss)
        self.assertEqual(self.state("hr.leave", a), "approved")
        for m in ("action_approve", "action_refuse"):
            self.bad("ไม่ได้รออนุมัติ", self.act, "hr.leave", a, m, uid=self.hr)
        self.bad("ส่งไปแล้ว", self.act, "hr.leave", a, "action_submit", uid=self.worker)
        self.bad("แก้ไขไม่ได้", self.save, "hr.leave", {"reason": "x"}, a, uid=self.worker)
        b = self.leave(self.worker, "2026-06-08", "2026-06-08")
        self.act("hr.leave", b, "action_refuse", uid=self.hr)
        self.assertEqual(self.state("hr.leave", b), "refused")

    def test_two_steps(self):
        self.save("res.company", {"leave_steps": "two"}, 1)
        a = self.leave(self.worker)
        self.act("hr.leave", a, "action_approve", uid=self.boss)
        self.assertEqual(self.state("hr.leave", a), "wait2")
        for m in ("action_approve", "action_refuse"):
            self.bad("เฉพาะหัวหน้า", self.act, "hr.leave", a, m, uid=self.boss)
        self.act("hr.leave", a, "action_approve", uid=self.hr)
        self.assertEqual(self.state("hr.leave", a), "approved")

    def test_manager_cannot_approve_own_leave(self):
        a = self.leave(self.boss)
        for m in ("action_approve", "action_refuse"):
            self.bad("เฉพาะหัวหน้า", self.act, "hr.leave", a, m, uid=self.boss)
        self.act("hr.leave", a, "action_approve", uid=self.hr)
        self.assertEqual(self.state("hr.leave", a), "approved")

    def test_visibility(self):
        for u, d in ((self.worker, "2026-06-01"), (self.boss, "2026-06-02"), (self.other, "2026-06-03")):
            self.leave(u, d, d, submit=False)
        see = lambda u: {r["employee_id"][0] for r in self.rows("hr.leave", fields=["employee_id"], uid=u)}
        self.assertEqual([see(u) for u in (self.worker, self.boss, self.other, self.hr)], [
            {self.e_worker}, {self.e_boss, self.e_worker}, {self.e_other}, {self.e_boss, self.e_worker, self.e_other}])
        with self.assertRaises(AccessError):
            self.total("hr.employee", uid=self.worker)
        mine = self.rows("hr.leave", uid=self.worker)[0]["id"]
        with self.assertRaises(AccessError):                     # โอนใบลาให้คนอื่นไม่ได้
            self.save("hr.leave", {"employee_id": self.e_other}, mine, uid=self.worker)
        self.bad("กรอก", self.leave, self.user("noemp"))

    def test_overlap_and_dates(self):
        a = self.leave(self.worker, "2026-06-01", "2026-06-05")
        for x, y in (("2026-06-05", "2026-06-09"), ("2026-05-25", "2026-06-01"), ("2026-06-02", "2026-06-03"), ("2026-05-01", "2026-06-30")):
            self.bad("ซ้อน", self.leave, self.worker, x, y)
        self.leave(self.worker, "2026-06-08", "2026-06-08")
        self.leave(self.other, "2026-06-01", "2026-06-05")       # คนละคนไม่เกี่ยวกัน
        self.act("hr.leave", a, "action_refuse", uid=self.boss)
        self.leave(self.worker, "2026-06-01", "2026-06-05")      # ใบที่ไม่อนุมัติไม่กันวัน
        self.bad("ไม่ก่อนวันเริ่ม", self.leave, self.worker, "2026-07-02", "2026-07-01")
        self.bad("เกิน 1 ปี", self.leave, self.worker, "2027-01-01", "2028-01-03")
        self.bad("ไม่มีวันทำงาน", self.leave, self.worker, "2026-07-04", "2026-07-05")
        w = self.leave(self.worker, "2026-07-10", "2026-07-13")  # ศุกร์-จันทร์
        g = self.get("hr.leave", w)
        self.assertEqual((g["days"], g["display_name"]), (2, "ลูกน้อง – ลาพักร้อน"))

    def test_department_name_unique_and_views(self):
        self.bad("ซ้ำ", self.save, "hr.department", {"name": "ขาย"})
        self.bad("ซ้ำ", self.save, "hr.employee", {"name": "x", "user_id": self.worker})
        self.assertIn("hr.leave", self.app.run(self.worker, self.app.session_info)["models"])
        self.assertNotIn("hr.employee", self.app.run(self.worker, self.app.session_info)["models"])


# ---------------------------------------------------------------- โครงการ
class TestProject(Biz):
    def setUp(self):
        super().setUp()
        self.p1, self.p2 = (self.save("project.project", {"name": n}) for n in ("หนึ่ง", "สอง"))
        self.stages = [r["id"] for r in self.rows("project.stage", order="sequence")]

    def task(self, name="งาน", **kw):
        return self.save("project.task", {"name": name, "project_id": self.p1, **kw})

    def done(self, t):
        self.save("project.task", {"stage_id": self.stages[-1]}, t)
        n = self.get("project.task", t)["next_id"]
        return n and n[0]

    def test_subtasks(self):
        a = self.task("ก")
        b = self.task("ข", parent_id=a)
        c = self.task("ค", parent_id=b)
        for parent in (a, b, c):
            self.bad("วนกลับ", self.save, "project.task", {"parent_id": parent}, a)
        self.bad("โครงการเดียวกับ", self.save, "project.task", {"name": "ง", "project_id": self.p2, "parent_id": a})
        self.bad("โครงการเดียวกับ", self.save, "project.task", {"project_id": self.p2}, b)
        self.save("project.task", {"project_id": self.p2}, a)    # ย้ายงานหลัก งานย่อยทุกชั้นตามไปด้วย
        self.assertEqual({self.get("project.task", t)["project_id"][0] for t in (a, b, c)}, {self.p2})
        g = self.get("project.task", a)
        self.assertEqual((g["child_count"], g["child_open"]), (1, 1))
        self.done(b)
        self.assertEqual(self.get("project.task", a)["child_open"], 0)
        v = self.act("project.task", a, "view_children")
        self.assertEqual((v["domain"], v["defaults"]), ([["parent_id", "=", a]], {"parent_id": a, "project_id": self.p2}))
        self.call("project.task", "unlink", ids=[a])
        self.assertEqual(self.total("project.task"), 0)

    def test_project_counts(self):
        t = self.task()
        self.task()
        self.assertEqual(self.get("project.project", self.p1)["task_count"], 2)
        self.done(t)
        self.assertEqual(self.get("project.project", self.p1)["task_count"], 1)
        v = self.act("project.project", self.p1, "view_tasks")
        self.assertEqual((v["domain"], v["defaults"]), ([["project_id", "=", self.p1]], {"project_id": self.p1}))

    def test_repeat_dates(self):
        for rep, d, want in (("day", "2026-12-31", "2027-01-01"), ("week", "2028-02-25", "2028-03-03"), ("month", "2026-01-31", "2026-02-28"),
                             ("month", "2028-01-31", "2028-02-29"), ("month", "2026-12-15", "2027-01-15"), ("month", "2026-11-30", "2026-12-30"),
                             ("month", "2026-03-31", "2026-04-30")):
            n = self.done(self.task(repeat=rep, date_deadline=d, hours=5, priority="1"))
            g = self.get("project.task", n)
            self.assertEqual((g["date_deadline"], g["hours"], g["stage_id"][0], g["repeat"], g["priority"]), (want, 0, self.stages[0], rep, "1"), (rep, d))
        self.assertEqual(self.get("project.task", self.done(self.task(repeat="day")))["date_deadline"], day(1))    # ไม่มีกำหนด นับจากวันนี้

    def test_repeat_created_once(self):
        t = self.task(repeat="week", date_deadline="2026-06-01")
        n = self.done(t)
        self.save("project.task", {"stage_id": self.stages[0]}, t)
        self.assertEqual(self.done(t), n)
        self.assertEqual(self.total("project.task"), 2)
        self.assertIn("สร้างงานรอบถัดไป กำหนดส่ง 2026-06-08", [m["body"] for m in self.call("project.task", "messages", ids=[t])])
        self.assertIsNone(self.done(self.task()))                # งานไม่ทำซ้ำ
        self.assertEqual(self.total("project.task"), 3)

    def test_access(self):
        t, u = self.task(), self.user("nobody")
        with self.assertRaises(AccessError):
            self.save("project.task", {"name": "x"}, t, uid=u)
        with self.assertRaises(AccessError):
            self.act("project.project", self.p1, "view_tasks", uid=u)


# ---------------------------------------------------------------- ภาพรวม
class TestDashboard(Biz):
    def data(self, uid=1):
        d = self.call("board.dashboard", "data", uid=uid)
        return {t["label"]: t["value"] for t in d["tiles"]}, d

    def test_figures(self):
        usd = self.usd((0, 35))
        self.save("product.product", {"min_qty": 4}, self.prod)
        self.stock(3)
        self.confirmed(qty=2)                                    # 214 บาท
        so = self.order(qty=1)
        self.save("sale.order", {"currency_id": usd}, so)        # 107 USD = 3,745 บาท
        self.act("sale.order", so, "action_confirm")
        self.order(qty=3)                                        # ร่าง 321
        self.act("sale.order", self.order(qty=1), "action_send")          # ส่งแล้ว 107
        self.act("account.move", self.act("sale.order", so, "action_invoice")["id"], "action_post")
        t, d = self.data()
        self.assertEqual(t, {"ยอดขายเดือนนี้": 3959, "ใบเสนอราคาที่รอปิด": 428, "ลูกหนี้ค้างรับ": 3745, "เจ้าหนี้ค้างจ่าย": 0, "ใบส่งของที่รอส่ง": 2})
        self.assertEqual((len(d["sales"]), d["sales"][-1], d["sales"][0][1]), (6, [day(0)[:7], 3959], 0))
        self.assertEqual(len({m for m, _ in d["sales"]}), 6)
        self.assertEqual(d["top"], [["โต๊ะ", 3700]])             # 200 + 100 x 35 ก่อนภาษี
        self.assertEqual(d["low"], [{"id": self.prod, "name": "[T-9] โต๊ะ", "qty": 3, "min": 4}])
        for tile in d["tiles"]:                                  # กดไทล์แล้วต้องเปิดรายการได้
            self.total(tile["model"], tile["domain"])

    def test_groups(self):
        want = {"sales": ({"ยอดขายเดือนนี้", "ใบเสนอราคาที่รอปิด"}, {"tiles", "sales", "top"}),
                "account": ({"ลูกหนี้ค้างรับ", "เจ้าหนี้ค้างจ่าย"}, {"tiles"}),
                "stock": ({"ใบส่งของที่รอส่ง"}, {"tiles", "low", "can_replenish"}),
                "purchase": (set(), {"tiles", "low", "can_replenish"})}
        for g, (tiles, keys) in want.items():
            t, d = self.data(self.user("u_" + g, **{"grp_" + g: True}))
            self.assertEqual((set(t), set(d)), (tiles, keys), g)
            if "low" in keys:
                self.assertEqual(d["can_replenish"], g == "purchase")
        with self.assertRaises(AccessError):
            self.data(self.user("nobody"))

    def test_per_company(self):
        self.stock(3)
        self.confirmed(qty=2)
        self.save("product.product", {"min_qty": 1}, self.prod)
        self.assertEqual(self.data()[1]["low"], [])
        self.switch(self.second_company())
        t, d = self.data()
        self.assertEqual(set(t.values()), {0})
        self.assertEqual((d["top"], d["low"][0]["qty"]), ([], 0))


# ---------------------------------------------------------------- ข้อมูลตัวอย่าง
class TestDemo(Biz):
    demo = True

    def test_demo(self):
        self.balanced()
        self.assertEqual(self.total("sale.order"), 12)
        self.assertEqual([self.total("sale.order", [["state", "=", s]]) for s in ("confirmed", "sent", "draft")], [10, 1, 1])
        self.assertEqual(self.total("purchase.order", [["state", "=", "confirmed"]]), 2)
        self.assertEqual(self.total("crm.lead"), 6)
        self.assertEqual(self.total("hr.leave", [["state", "=", "wait"]]), 1)
        self.assertEqual(self.total("project.task"), 4)
        self.assertEqual(self.total("product.product", [["published", "=", True], ["sale_ok", "=", False]]), 0)
        shown = self.app.run(None, lambda e: self.app.reg.public["products"](e.sudo(), {}))["products"]
        self.assertGreaterEqual(len(shown), 6)


if __name__ == "__main__":
    unittest.main()
