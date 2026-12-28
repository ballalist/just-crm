"""ทดสอบบัญชี การเงิน และสกุลเงิน: ตัวเลขที่คาดหวังคำนวณด้วยมือจากหลักการ ไม่ได้คัดลอกจากผลลัพธ์"""
import datetime
import sys
import unittest

from test_erp import Base
from addons.account import undo_entry
from erp.orm import AccessError, UserError

AR, AP, BANK, VAT_IN, VAT_OUT = "1130", "2110", "1020", "1150", "2130"
STOCK, GRNI, COGS, DIFF, FX = "1140", "2120", "5000", "5110", "4900"
WHT_IN, WHT_OUT, SALES, EXP = "1160", "2140", "4100", "5100"


def D(n):
    return (datetime.date.today() + datetime.timedelta(days=n)).isoformat()


class Acc(Base):
    """ตัวช่วยสำหรับเทสต์บัญชี"""

    def setUp(self):
        super().setUp()
        self.vat_s, self.vat_p, self.vat_inc = [r["id"] for r in self.find("account.tax", [], ["name"], "id")][:3]

    def find(self, model, domain, fields=("id",), order=None, uid=1):
        return self.call(model, "search_read", uid=uid, domain=domain, fields=list(fields), order=order, limit=1000)["records"]

    def acc(self, code):
        return self.find("account.account", [["code", "=", code]])[0]["id"]

    def gl(self, code):
        """ยอดสุทธิ เดบิต - เครดิต ของบัญชีในบริษัทปัจจุบัน"""
        ls = self.find("account.move.line", [["account_id.code", "=", code], ["move_id.state", "=", "posted"]], ["debit", "credit"])
        return round(sum(l["debit"] - l["credit"] for l in ls), 2)

    def entry_gl(self, move):
        """{รหัสบัญชี: เดบิต - เครดิต} ของเอกสารหนึ่งใบ"""
        out = {}
        for l in self.get("account.move", move)["line_ids"]:
            c = l["account_id"][1].split()[0]
            out[c] = round(out.get(c, 0) + l["debit"] - l["credit"], 2)
        return out

    def err(self, text, fn, *a, exc=UserError, **k):
        with self.assertRaises(exc) as c:
            fn(*a, **k)
        self.assertIn(text, str(c.exception))

    def tax(self, name="ภาษี", rate=7, use="sale", **kw):
        return self.save("account.tax", {"name": name, "rate": rate, "use": use, **kw})

    def inv(self, *lines, typ="out_invoice", post=True, **kw):
        """lines = (จำนวน, ราคา, ภาษี) หรือ dict"""
        rows = [l if isinstance(l, dict) else {"quantity": l[0], "price_unit": l[1], "tax_id": l[2] if len(l) > 2 else None} for l in lines]
        partner = self.cust if typ.startswith("out") else self.vend
        i = self.save("account.move", {"move_type": typ, "partner_id": partner, "invoice_line_ids": [
            [0, 0, {"name": "รายการ", **r}] for r in rows], **kw})
        if post:
            self.act("account.move", i, "action_post")
        return i

    def pay(self, move=None, amount=None, post=True, **kw):
        d = self.act("account.move", move, "action_register_payment")["defaults"] if move else {}
        if amount is not None:
            d["amount"] = amount
        p = self.save("account.payment", {**d, **kw})
        if post:
            self.act("account.payment", p, "action_post")
        return p

    def currency(self, *rates, name="USD"):
        """rates = (วันที่, อัตรา)"""
        c = self.find("res.currency", [["name", "=", name]])[0]["id"]
        self.save("res.currency", {"rate_ids": [[0, 0, {"date": d, "rate": r}] for d, r in rates]}, c)
        return c

    def rep(self, kind, start="2000-01-01", end="2099-12-31", uid=1):
        return self.call("account.report", "get", uid=uid, kind=kind, start=start, end=end)["sections"]

    def company2(self):
        """สร้างบริษัทที่สองแล้วสลับผู้ดูแลไปทำงานที่นั่น"""
        c = self.save("res.company", {"name": "บริษัทสอง"})
        self.call("res.users", "switch_company", company_id=c)
        return c


# ================================================================ สกุลเงิน
class TestCurrency(Acc):
    def test_rate_lookup(self):
        c = self.currency((D(-10), 35), (D(-5), 36.123456))
        on = lambda d: self.app.run(1, lambda e: e["res.currency"].browse(c).rate_on(d))
        self.assertEqual([on(D(-10)), on(D(-6)), on(D(-5)), on(None)], [35, 35, 36.123456, 36.123456])
        self.err("ยังไม่มีอัตราแลกเปลี่ยน USD", on, D(-11))
        self.assertEqual(self.app.run(1, lambda e: e["res.currency"].rate_on(D(0))), 1)

    def test_rate_validation(self):
        c = self.currency((D(-10), 35))
        for bad in (0, -1):
            self.err("มากกว่า 0", self.save, "res.currency.rate", {"currency_id": c, "date": D(0), "rate": bad})
        self.err("อยู่แล้ว", self.save, "res.currency.rate", {"currency_id": c, "date": D(-10), "rate": 36})
        self.err("ซ้ำ", self.save, "res.currency", {"name": "USD"})
        eur = self.find("res.currency", [["name", "=", "EUR"]])[0]["id"]
        self.save("res.currency.rate", {"currency_id": eur, "date": D(-10), "rate": 38})   # คนละสกุล วันเดียวกันได้

    def test_only_accountants_edit_rates(self):
        c, u = self.currency((D(-1), 35)), self.user("s", grp_sales=True)
        self.assertEqual(len(self.find("res.currency.rate", [], uid=u)), 1)
        self.err("ไม่มีสิทธิ์", self.save, "res.currency.rate", {"currency_id": c, "date": D(0), "rate": 1}, uid=u, exc=AccessError)

    def test_invoice_uses_rate_of_document_date(self):
        c = self.currency((D(-10), 35), (D(-5), 36))
        i = self.inv((1, 100, self.vat_s), currency_id=c, date=D(-7))
        m = self.get("account.move", i)
        self.assertEqual((m["currency_rate"], m["amount_total"], m["amount_base"], m["amount_text"]), (35, 107, 3745, ""))
        self.assertEqual(self.entry_gl(i), {AR: 3745, SALES: -3500, VAT_OUT: -245})

    def test_draft_picks_up_new_rate_when_posted(self):
        c = self.currency((D(-10), 35))
        i = self.inv((1, 100), currency_id=c, date=D(-3), post=False)
        self.save("res.currency.rate", {"currency_id": c, "date": D(-4), "rate": 36})
        self.act("account.move", i, "action_post")
        self.assertEqual(self.entry_gl(i), {AR: 3600, SALES: -3600})

    def test_customer_pays_at_higher_rate_is_gain(self):
        c = self.currency((D(-10), 35), (D(-5), 36))
        i = self.inv((1, 100), currency_id=c, date=D(-7))
        p = self.pay(i, date=D(-2))
        e = self.get("account.payment", p)["entry_id"][0]
        self.assertEqual(self.entry_gl(e), {BANK: 3600, AR: -3500, FX: -100})
        self.assertEqual((self.gl(AR), self.get("account.move", i)["payment_state"]), (0, "paid"))
        self.act("account.payment", p, "action_cancel")
        self.assertEqual((self.gl(AR), self.gl(FX), self.gl(BANK)), (3500, 0, 0))
        self.balanced()

    def test_vendor_paid_at_higher_rate_is_loss(self):
        c = self.currency((D(-10), 35), (D(-5), 36))
        i = self.inv((1, 100), typ="in_invoice", currency_id=c, date=D(-7))
        self.pay(i, date=D(-2))
        self.assertEqual((self.gl(AP), self.gl(BANK), self.gl(FX)), (0, -3600, 100))
        self.balanced()

    def test_many_partial_payments_leave_zero(self):
        c = self.currency((D(-10), 33.333333), (D(-5), 34.777777), (D(-3), 32.111111))
        i = self.inv((1, 33.33, self.vat_s), (3, 11.11, self.vat_s), (7, 0.37), currency_id=c, date=D(-7))
        for n, a in enumerate((10.01, 20.02, 7.77, 0.01, 13.13)):
            self.pay(i, a, date=D(-5 + n))
        self.pay(i, date=D(0))
        self.assertEqual(self.gl(AR), 0)
        self.assertEqual(self.get("account.move", i)["amount_residual"], 0)
        self.balanced()

    def test_withholding_in_foreign_currency_and_cancel(self):
        c = self.currency((D(-10), 35), (D(-5), 36))
        i = self.inv((1, 100, self.vat_p), typ="in_invoice", currency_id=c, date=D(-7))    # 107 USD = 3745
        p = self.pay(i, wht_type="service", date=D(-2))
        r = self.get("account.payment", p)
        self.assertEqual((r["wht_base"], r["wht_amount"], r["amount_cash"]), (100, 3, 104))
        # จ่าย 104 x 36 = 3744, หัก 3 x 36 = 108, เจ้าหนี้ 107 x 35 = 3745, ขาดทุน 107
        self.assertEqual(self.entry_gl(r["entry_id"][0]), {BANK: -3744, AP: 3745, WHT_OUT: -108, FX: 107})
        self.assertRegex(r["wht_no"], r"^WHT/\d{4}/00001$")
        self.assertEqual(self.rep("wht")[0]["total"], ["รวม", "", 3600, 108])
        self.act("account.payment", p, "action_cancel")
        self.assertEqual([self.gl(x) for x in (BANK, AP, WHT_OUT, FX)], [0, -3745, 0, 0])
        self.assertEqual(self.get("account.move", i)["amount_residual"], 107)
        self.assertEqual(self.rep("wht")[0]["rows"], [])

    def test_credit_note_uses_original_rate(self):
        c = self.currency((D(-10), 35), (D(-5), 36))
        i = self.inv((1, 100), currency_id=c, date=D(-7))
        cn = self.act("account.move", i, "action_reverse")["id"]
        self.act("account.move", cn, "action_post")
        self.assertEqual(self.get("account.move", cn)["currency_rate"], 35)
        self.assertEqual((self.gl(AR), self.gl(FX), self.gl(SALES)), (0, 0, 0))
        self.assertEqual(self.get("account.move", i)["payment_state"], "reversed")

    def test_payment_plus_credit_note_leaves_zero(self):
        """ลดหนี้บางส่วนแล้วชำระที่เหลือ ลูกหนี้เป็นบาทต้องเหลือ 0 พอดี"""
        # ลดหนี้ 1.02 + ภาษี 0.07: ขาย 34.00 + ภาษี 2.33 = 36.33 แต่ 1.09 x 33.335 = 36.34
        c = self.currency((D(-10), 33.335))
        i = self.inv((1, 30.30, self.vat_s), currency_id=c, date=D(-7))
        cn = self.act("account.move", i, "action_reverse")["id"]
        l = self.get("account.move", cn)["invoice_line_ids"][0]["id"]
        self.save("account.move", {"invoice_line_ids": [[1, l, {"price_unit": 1.02}]]}, cn)
        self.act("account.move", cn, "action_post")
        self.assertEqual(self.entry_gl(cn), {AR: -36.33, SALES: 34, VAT_OUT: 2.33})
        self.pay(i, date=D(-1))
        self.assertEqual(self.get("account.move", i)["amount_residual"], 0)
        self.assertEqual(self.gl(AR), 0)

    def test_two_partial_credit_notes_leave_zero(self):
        """10.10 x 33.335 = 336.6835 -> 336.68 สามใบ = 1010.04 แต่ใบเดิม 30.30 x 33.335 = 1010.05"""
        c = self.currency((D(-10), 33.335))
        i = self.inv((3, 10.10), currency_id=c, date=D(-7))
        self.assertEqual(self.gl(AR), 1010.05)
        for _ in range(3):
            cn = self.act("account.move", i, "action_reverse")["id"]
            l = self.get("account.move", cn)["invoice_line_ids"][0]["id"]
            self.save("account.move", {"invoice_line_ids": [[1, l, {"quantity": 1}]]}, cn)
            self.act("account.move", cn, "action_post")
        self.assertEqual(self.get("account.move", i)["payment_state"], "reversed")
        self.assertEqual(self.gl(AR), 0)

    def test_refund_after_partial_payment(self):
        """จ่ายแล้ว 40 ลดหนี้เต็ม 100: หักใบเดิม 60 คืนเงิน 40"""
        c = self.currency((D(-10), 35), (D(-3), 36))
        i = self.inv((1, 100), currency_id=c, date=D(-7))
        self.pay(i, 40, date=D(-6))
        cn = self.act("account.move", i, "action_reverse")["id"]
        self.act("account.move", cn, "action_post")
        m = self.get("account.move", cn)
        self.assertEqual((m["applied_amount"], m["amount_residual"]), (60, 40))
        self.assertEqual(self.get("account.move", i)["payment_state"], "paid")
        d = self.act("account.move", cn, "action_register_payment")["defaults"]
        self.assertEqual(d["direction"], "out")
        self.pay(cn, date=D(-2))
        self.assertEqual((self.gl(AR), self.gl(FX), self.gl(BANK)), (0, 40, 1400 - 1440))
        self.balanced()

    def test_advance_allocated_at_other_rate(self):
        c = self.currency((D(-10), 35), (D(-5), 36))
        p = self.pay(direction="in", partner_id=self.cust, amount=100, currency_id=c, date=D(-8))
        i = self.inv((1, 60), currency_id=c, date=D(-4))
        self.act("account.payment", p, "action_allocate")
        # รับ 60 x 35 = 2100 ตัดหนี้ 60 x 36 = 2160 ขาดทุน 60, เหลือล่วงหน้า 40 x 35 = 1400
        self.assertEqual((self.gl(AR), self.gl(FX)), (-1400, 60))
        self.assertEqual(self.get("account.payment", p)["amount_free"], 40)
        self.act("account.payment", p, "action_unallocate")
        self.assertEqual((self.gl(AR), self.gl(FX)), (2160 - 3500, 0))
        self.assertEqual(self.get("account.move", i)["amount_residual"], 60)
        self.assertEqual(self.get("account.payment", p)["amount_free"], 100)
        self.balanced()

    def test_vendor_advance_allocated_at_other_rate(self):
        c = self.currency((D(-10), 35), (D(-5), 36))
        p = self.pay(direction="out", partner_id=self.vend, amount=60, currency_id=c, date=D(-8))
        self.inv((1, 60), typ="in_invoice", currency_id=c, date=D(-4))
        self.act("account.payment", p, "action_allocate")
        self.assertEqual((self.gl(AP), self.gl(FX)), (0, -60))      # จ่ายถูกกว่า = กำไร
        self.balanced()

    def test_advance_split_over_invoices_leaves_zero(self):
        """เงินล่วงหน้า 30.30 ตัดครบสามใบ ใบละ 10.10 อัตราเดียวกัน ลูกหนี้บาทต้องเหลือ 0"""
        c = self.currency((D(-10), 33.335))
        p = self.pay(direction="in", partner_id=self.cust, amount=30.30, currency_id=c, date=D(-8))
        for _ in range(3):
            self.inv((1, 10.10), currency_id=c, date=D(-7))
        self.act("account.payment", p, "action_allocate")
        self.assertEqual(self.get("account.payment", p)["amount_free"], 0)
        self.assertEqual(self.gl(AR), 0)

    def test_payment_currency_must_match(self):
        c = self.currency((D(-10), 35))
        i = self.inv((1, 100), currency_id=c, date=D(-7))
        p = self.pay(i, currency_id=None, post=False)
        self.err("สกุลเงินไม่ตรง", self.act, "account.payment", p, "action_post")

    def test_allocation_ignores_other_currency(self):
        c = self.currency((D(-10), 35))
        self.inv((1, 100), currency_id=c, date=D(-7))
        p = self.pay(direction="in", partner_id=self.cust, amount=100)
        self.err("ไม่พบบิลค้าง", self.act, "account.payment", p, "action_allocate")

    def test_credit_note_currency_cannot_change(self):
        """ใบลดหนี้ของใบบาทเปลี่ยนเป็น USD แล้วหัก 1:1 กับยอดบาทไม่ได้"""
        c = self.currency((D(-10), 35))
        i = self.inv((1, 100))
        cn = self.act("account.move", i, "action_reverse")["id"]
        with self.assertRaises(UserError):
            self.save("account.move", {"currency_id": c}, cn)
            self.act("account.move", cn, "action_post")

    def test_chatter_shows_payment_currency(self):
        c = self.currency((D(-10), 35))
        i = self.inv((1, 100), currency_id=c, date=D(-7))
        self.pay(i)
        log = [m["body"] for m in self.call("account.move", "messages", ids=[i]) if m["body"].startswith("ชำระ")][0]
        self.assertIn("100.00", log)
        self.assertNotIn("บาท", log)

    def test_onchange_converts_price(self):
        c = self.currency((D(-10), 40))
        v = self.call("account.invoice.line", "onchange", field="product_id", vals={
            "product_id": self.prod, "quantity": 2, "_parent": {"currency_id": [c, "USD"], "date": D(0), "move_type": "out_invoice"}})
        self.assertEqual((v["price_unit"], v["price_subtotal"], v["price_tax"]), (2.5, 5, 0.35))
        v = self.call("account.invoice.line", "onchange", field="product_id", vals={
            "product_id": self.prod, "_parent": {"move_type": "in_invoice"}})
        self.assertEqual((v["price_unit"], v["price_subtotal"], v["price_tax"], v["tax_id"][0]), (60, 60, 4.2, self.vat_p))


# ================================================================ ใบแจ้งหนี้และภาษี
class TestInvoice(Acc):
    def test_baht_text(self):
        from addons.account import baht_text
        for n, want in ((0, "ศูนย์บาทถ้วน"), (1, "หนึ่งบาทถ้วน"), (11, "สิบเอ็ดบาทถ้วน"), (21, "ยี่สิบเอ็ดบาทถ้วน"), (101, "หนึ่งร้อยเอ็ดบาทถ้วน"),
                        (0.25, "ศูนย์บาทยี่สิบห้าสตางค์"), (2_000_000, "สองล้านบาทถ้วน"),
                        (1_234_567.89, "หนึ่งล้านสองแสนสามหมื่นสี่พันห้าร้อยหกสิบเจ็ดบาทแปดสิบเก้าสตางค์")):
            self.assertEqual(baht_text(n), want)

    def test_line_validation(self):
        for vals, msg in (({"quantity": 0}, "จำนวนต้องมากกว่า 0"), ({"price_unit": -1}, "ติดลบไม่ได้"),
                          ({"discount": 101}, "ส่วนลด"), ({"discount": -1}, "ส่วนลด")):
            self.err(msg, self.inv, {"price_unit": 10, **vals}, post=False)

    def test_discount_and_rounding(self):
        # 3 x 33.33 x 0.9 = 89.991 -> 89.99, ภาษี 6.2993 -> 6.30
        i = self.inv({"quantity": 3, "price_unit": 33.33, "discount": 10, "tax_id": self.vat_s})
        m = self.get("account.move", i)
        self.assertEqual((m["amount_untaxed"], m["amount_tax"], m["amount_total"]), (89.99, 6.3, 96.29))
        # ราคารวมภาษี 100 -> ฐาน 93.46 ภาษี 6.54
        m = self.get("account.move", self.inv((1, 100, self.vat_inc)))
        self.assertEqual((m["amount_untaxed"], m["amount_tax"], m["amount_total"]), (93.46, 6.54, 100))

    def test_default_accounts(self):
        s = self.save("product.product", {"name": "ติดตั้ง", "type": "service", "list_price": 50})
        self.assertEqual(self.entry_gl(self.inv({"product_id": s, "price_unit": 50}, (1, 10))), {AR: 60, "4200": -50, SALES: -10})
        self.assertEqual(self.entry_gl(self.inv({"product_id": s, "price_unit": 50}, typ="in_invoice")), {EXP: 50, AP: -50})

    def test_due_date_from_partner_terms(self):
        v = self.call("account.move", "onchange", field="partner_id", vals={"partner_id": [self.cust, "x"], "date": "2026-01-31"})
        self.assertEqual(v, {"due_date": "2026-03-02"})
        self.assertEqual(self.call("account.move", "onchange", field="ref", vals={"ref": "x"}), {})
        i = self.inv((1, 10), date=D(-3))
        self.assertEqual(self.get("account.move", i)["due_date"], D(-3))

    def test_post_guards(self):
        i = self.save("account.move", {"move_type": "out_invoice", "invoice_line_ids": [[0, 0, {"name": "x", "price_unit": 1}]]})
        self.assertIn("ร่าง #", self.get("account.move", i)["display_name"])
        self.err("เลือกคู่ค้า", self.act, "account.move", i, "action_post")
        self.err("ยอดรวมมากกว่า 0", self.inv)
        self.err("ยอดรวมมากกว่า 0", self.inv, (1, 0))
        i = self.inv((1, 10))
        self.err("เฉพาะเอกสารร่าง", self.act, "account.move", i, "action_post")
        self.err("แก้ไขไม่ได้", self.save, "account.move", {"ref": "x"}, i)
        self.err("เป็นร่างอยู่แล้ว", self.act, "account.move", self.inv((1, 10), post=False), "action_draft")

    def test_cancel_and_delete(self):
        i = self.inv((1, 10), post=False)
        self.err("ไม่มียอดค้าง", self.act, "account.move", i, "action_register_payment")
        self.act("account.move", i, "action_cancel")
        m = self.get("account.move", i)
        self.assertEqual((m["state"], m["amount_residual"]), ("cancel", 0))
        self.assertFalse(m["payment_state"])
        self.act("account.move", i, "action_draft")
        self.assertTrue(self.call("account.move", "unlink", ids=[i]))
        j = self.inv((1, 10))
        self.err("เฉพาะร่าง", self.act, "account.move", j, "action_cancel")
        self.err("แก้ไขไม่ได้", self.call, "account.move", "unlink", ids=[j])
        self.act("account.move", j, "action_draft")
        self.err("ออกเลขที่แล้ว", self.call, "account.move", "unlink", ids=[j])

    def test_year_of_number(self):
        i = self.inv((1, 10), date="2025-06-01")
        self.assertEqual(self.get("account.move", i)["name"], "INV/2025/00001")
        self.act("account.move", i, "action_draft")
        self.save("account.move", {"date": "2026-06-01"}, i)
        self.err("ย้ายวันที่ไปปีอื่นไม่ได้", self.act, "account.move", i, "action_post")
        self.save("account.move", {"date": "2025-07-01"}, i)
        self.act("account.move", i, "action_post")
        self.assertEqual(self.get("account.move", i)["name"], "INV/2025/00001")

    def test_repost_with_yearless_sequence(self):
        """ผู้ดูแลตั้งคำนำหน้าไม่มีปีได้ การลงบัญชีใหม่ในปีเดิมต้องไม่ถูกห้าม"""
        s = self.find("ir.sequence", [["code", "=", "INV"]])[0]["id"]
        self.save("ir.sequence", {"prefix": "INV-"}, s)
        i = self.inv((1, 10))
        self.act("account.move", i, "action_draft")
        self.act("account.move", i, "action_post")
        self.assertEqual(self.get("account.move", i)["name"], "INV-00001")

    def test_lock_date(self):
        i = self.inv((1, 100), date=D(-5))
        p = self.pay(i, 40, date=D(-5))
        draft = self.pay(i, 10, date=D(-5), post=False)
        self.save("res.company", {"lock_date": D(-5)}, 1)
        self.err("ปิดงวด", self.inv, (1, 1), date=D(-5))
        self.err("ปิดงวด", self.act, "account.payment", draft, "action_post")
        self.err("ปิดงวด", self.act, "account.move", self.get("account.payment", p)["entry_id"][0], "action_draft")
        self.assertEqual(self.get("account.payment", draft)["state"], "draft")
        self.inv((1, 1), date=D(-4))
        self.act("account.payment", p, "action_cancel")     # กลับรายการลงวันนี้ จึงทำได้
        self.assertEqual(self.get("account.move", i)["amount_residual"], 100)
        self.err("ปิดงวด", self.act, "account.move", i, "action_draft")

    def test_credit_note_limits_and_links(self):
        i = self.inv((2, 100, self.vat_s))
        cn = self.act("account.move", i, "action_reverse")["id"]
        l = self.get("account.move", cn)["invoice_line_ids"][0]["id"]
        self.save("account.move", {"invoice_line_ids": [[1, l, {"quantity": 1}]]}, cn)
        self.act("account.move", cn, "action_post")
        self.assertEqual(self.entry_gl(cn), {AR: -107, SALES: 100, VAT_OUT: 7})
        m = self.get("account.move", i)
        self.assertEqual((m["amount_residual"], m["payment_state"]), (107, "partial"))
        self.err("กลับรายการเอกสารนี้ไม่ได้", self.act, "account.move", cn, "action_reverse")
        full = self.act("account.move", i, "action_reverse")["id"]      # 107 + 214 เกินใบเดิม
        self.err("เกินยอดเอกสารเดิม", self.act, "account.move", full, "action_post")
        self.err("ต้องยกเลิกก่อน", self.act, "account.move", i, "action_draft")
        self.act("account.move", cn, "action_draft")        # ดึงใบลดหนี้กลับ ยอดค้างต้องคืน
        self.assertEqual(self.get("account.move", i)["amount_residual"], 214)
        self.assertEqual(self.gl(AR), 214)

    def test_vendor_credit_note(self):
        i = self.inv((1, 100, self.vat_p), typ="in_invoice")
        self.pay(i)
        cn = self.act("account.move", i, "action_reverse")["id"]
        self.act("account.move", cn, "action_post")
        self.assertEqual(self.entry_gl(cn), {AP: 107, EXP: -100, VAT_IN: -7})
        self.assertEqual(self.get("account.move", cn)["amount_residual"], 107)
        self.pay(cn)        # ผู้ขายคืนเงิน
        self.assertEqual((self.gl(AP), self.gl(BANK), self.gl(EXP), self.gl(VAT_IN)), (0, 0, 0, 0))
        self.assertEqual(self.get("account.move", cn)["payment_state"], "paid")

    def test_credit_note_of_cancelled_invoice(self):
        """ใบลดหนี้ร่างที่ใบเดิมถูกยกเลิกไปแล้ว ลงบัญชีไม่ได้ เพราะไม่มีหนี้ให้ลด"""
        i = self.inv((1, 100))
        cn = self.act("account.move", i, "action_reverse")["id"]
        self.act("account.move", i, "action_draft")
        self.act("account.move", i, "action_cancel")
        with self.assertRaises(UserError):
            self.act("account.move", cn, "action_post")

    def test_reverse_entry(self):
        e = self.save("account.move", {"line_ids": [[0, 0, {"account_id": self.acc("5300"), "debit": 70}],
                                                    [0, 0, {"account_id": self.acc(BANK), "credit": 70}]]})
        self.act("account.move", e, "action_post")
        m = self.get("account.move", e)
        self.assertEqual((m["amount_total"], m["amount_residual"]), (70, 0))
        self.assertFalse(m["payment_state"])
        r = self.act("account.move", e, "action_reverse")["id"]
        self.act("account.move", r, "action_post")
        self.assertEqual((self.gl("5300"), self.gl(BANK)), (0, 0))
        self.assertEqual(self.entry_gl(r), {"5300": -70, BANK: 70})
        for bad in ({"debit": 1, "credit": 1}, {"debit": -1}):
            self.err("เดบิตหรือเครดิต", self.save, "account.move", {"line_ids": [[0, 0, {"account_id": self.acc(BANK), **bad}]]})
        self.err("มากกว่า 0", self.act, "account.move", self.save("account.move", {}), "action_post")

    def test_email(self):
        i = self.inv((2, 100, self.vat_s))
        self.err("ไม่มีอีเมล", self.act, "account.move", i, "action_email")
        self.save("res.partner", {"email": "a@example.com"}, self.cust)
        self.save("res.company", {"smtp_host": "localhost", "email": "me@example.com"}, 1)
        self.act("account.move", i, "action_email")
        m = self.find("mail.outbox", [], ["to", "subject", "body"])[0]
        self.assertEqual((m["to"], m["subject"]), ("a@example.com", "ใบแจ้งหนี้ " + self.get("account.move", i)["name"]))
        for s in ("รายการ  2 x 100.00 = 200.00", "ภาษี 14.00", "รวมทั้งสิ้น 214.00 บาท", "ยอดค้างชำระ 214.00"):
            self.assertIn(s, m["body"])
        self.err("ส่งอีเมลได้เฉพาะ", self.act, "account.move", self.inv((1, 1), typ="in_invoice"), "action_email")


class TestTaxes(Acc):
    def test_validation(self):
        self.err("0 ถึง 100", self.tax, rate=101)
        self.err("0 ถึง 100", self.tax, use="purchase", claimable=-1)
        self.err("ภาษีซื้อเท่านั้น", self.tax, claimable=50)
        a = self.tax("ก", 5)
        g = self.tax("กลุ่ม", 0, child_ids=[a])
        self.err("ภาษีย่อยต้องเป็น", self.tax, "ซ้อน", child_ids=[g])
        self.err("ภาษีย่อยต้องเป็น", self.tax, "ข้าม", use="purchase", child_ids=[a])
        self.err("กลุ่มอื่นอยู่", self.save, "account.tax", {"child_ids": [self.vat_s]}, a)

    def test_child_use_cannot_diverge_from_group(self):
        a = self.tax("ก", 5)
        self.tax("กลุ่ม", 0, child_ids=[a])
        with self.assertRaises(UserError):
            self.save("account.tax", {"use": "purchase"}, a)

    def test_group_tax_with_accounts(self):
        other = self.save("account.account", {"code": "2135", "name": "ภาษีท้องถิ่น", "type": "liability"})
        a, b = self.tax("ก", 7), self.tax("ข", 1, account_id=other)
        g = self.tax("กลุ่ม", 0, child_ids=[a, b])
        i = self.inv((1, 33.33, g))         # 8% = 2.6664 -> 2.67; ก = 2.67*7/8 = 2.336 -> 2.34, ข = 0.33
        self.assertEqual(self.entry_gl(i), {AR: 36, SALES: -33.33, VAT_OUT: -2.34, "2135": -0.33})
        self.assertEqual(self.entry_gl(self.inv((1, 50, self.tax("ศูนย์", 0)))), {AR: 50, SALES: -50})

    def test_partly_claimable(self):
        t = self.tax("ครึ่ง", 7, "purchase", claimable=50)
        i = self.inv((1, 100, t), typ="in_invoice")
        self.assertEqual(self.entry_gl(i), {EXP: 103.5, VAT_IN: 3.5, AP: -107})
        s = self.rep("vat")
        self.assertEqual(s[1]["total"], ["รวมภาษีซื้อ", 100, 3.5])
        self.assertEqual(s[2]["total"][2], -3.5)
        cn = self.act("account.move", i, "action_reverse")["id"]
        self.act("account.move", cn, "action_post")
        self.assertEqual([self.gl(x) for x in (EXP, VAT_IN, AP)], [0, 0, 0])

    def test_vat_report_survives_tax_edit(self):
        """แก้ตั้งค่าภาษีภายหลัง รายงานภาษีของใบที่ลงบัญชีแล้วต้องยังตรงกับบัญชี 1150"""
        t = self.tax("ซื้อ", 7, "purchase")
        self.inv((1, 100, t), typ="in_invoice")
        try:
            self.save("account.tax", {"claimable": 0}, t)
        except UserError:
            pass        # จะห้ามแก้ภาษีที่ใช้ไปแล้วก็ถือว่าถูก
        self.assertEqual(self.rep("vat")[1]["total"][2], self.gl(VAT_IN))


# ================================================================ การชำระ
class TestPayments(Acc):
    def test_validation(self):
        i = self.inv((1, 100, self.vat_s))
        self.err("มากกว่า 0", self.pay, i, 0)
        self.err("ฐานหัก", self.pay, i, wht_type="service", wht_base=0)
        self.err("ฐานหัก", self.pay, i, wht_type="service", wht_base=108)
        self.err("เกินยอดค้าง", self.pay, i, 107.01)
        self.err("คู่ค้าไม่ตรง", self.pay, i, partner_id=self.vend)
        self.err("รับ/จ่ายไม่ตรง", self.pay, i, direction="out")
        j = self.find("account.journal", [["type", "=", "general"]])[0]["id"]
        self.err("เงินสดหรือธนาคาร", self.pay, i, journal_id=j)
        self.err("เกินยอดค้าง", self.pay, direction="in", partner_id=self.cust, move_id=self.inv((1, 5), post=False), amount=5)
        p = self.pay(i, 7)
        self.err("ลงบัญชีแล้ว", self.act, "account.payment", p, "action_post")
        self.err("แก้ไขไม่ได้", self.save, "account.payment", {"amount": 1}, p)
        self.assertEqual(self.gl(BANK), 7)

    def test_withholding_both_ways(self):
        i = self.inv((1, 1000, self.vat_s))
        p = self.get("account.payment", self.pay(i, wht_type="service"))
        self.assertEqual(self.entry_gl(p["entry_id"][0]), {BANK: 1040, WHT_IN: 30, AR: -1070})
        self.assertEqual((p["wht_no"], p["amount_cash"]), ("", 1040))
        self.assertEqual(self.get("account.move", i)["payment_state"], "paid")
        self.save("res.partner", {"kind": "person"}, self.vend)
        b = self.inv((1, 2000), typ="in_invoice")
        q = self.get("account.payment", self.pay(b, wht_type="rent"))
        self.assertEqual(self.entry_gl(q["entry_id"][0]), {BANK: -1900, WHT_OUT: -100, AP: 2000})
        out, inn = self.rep("wht")
        self.assertEqual((out["rows"][0][1:], inn["rows"][0][1:]), (["ภ.ง.ด.3", 2000, 100], ["ภ.ง.ด.53", 1000, 30]))
        self.assertIn(q["wht_no"], out["rows"][0][0])
        self.assertEqual((out["total"][3], inn["total"][3]), (-self.gl(WHT_OUT), self.gl(WHT_IN)))
        # ชำระครึ่งหนึ่ง ฐานหักต้องเป็นสัดส่วนของยอดก่อนภาษี
        k = self.inv((1, 1000, self.vat_s))
        self.pay(k, 535)
        self.assertEqual(self.act("account.move", k, "action_register_payment")["defaults"]["wht_base"], 500)

    def test_cancel_and_delete(self):
        i = self.inv((1, 100))
        p = self.pay(i, 60)
        entry = self.get("account.payment", p)["entry_id"][0]
        for a in ("action_draft", "action_reverse"):
            self.err("ยกเลิกที่เอกสารชำระ", self.act, "account.move", entry, a)
        self.act("account.payment", p, "action_cancel")
        self.assertEqual((self.gl(AR), self.gl(BANK)), (100, 0))
        self.err("ยกเลิกไปแล้ว", self.act, "account.payment", p, "action_cancel")
        d = self.pay(i, 1, post=False)
        self.assertIn("ร่าง", self.get("account.payment", d)["display_name"])
        self.act("account.payment", d, "action_cancel")
        self.assertEqual(self.get("account.payment", d)["state"], "cancel")
        self.assertFalse(self.get("account.payment", d)["entry_id"])
        self.assertTrue(self.call("account.payment", "unlink", ids=[self.pay(i, 1, post=False)]))
        self.err("ออกเลขที่แล้ว", lambda: self.app.run(1, lambda e: e["account.payment"].browse(p).unlink()))

    def test_allocate_oldest_due_first(self):
        late = self.inv((1, 100), date=D(-20), due_date=D(20))
        old = self.inv((1, 100), date=D(-10), due_date=D(-5))
        mid = self.inv((1, 100), date=D(-15), due_date=D(5))
        p = self.pay(direction="in", partner_id=self.cust, amount=150)
        self.assertEqual((self.gl(AR), self.get("account.payment", p)["amount_free"]), (150, 150))
        self.act("account.payment", p, "action_allocate")
        res = lambda: [self.get("account.move", x)["amount_residual"] for x in (old, mid, late)]
        self.assertEqual(res(), [0, 50, 100])
        self.assertEqual([self.get("account.move", x)["payment_state"] for x in (old, mid, late)], ["paid", "partial", "not_paid"])
        self.assertEqual(self.gl(AR), 150)      # จับคู่แล้วยอดรวมไม่เปลี่ยน
        self.err("ไม่มียอดเหลือ", self.act, "account.payment", p, "action_allocate")
        self.err("จับคู่กับบิลอยู่", self.act, "account.payment", p, "action_cancel")
        self.err("ต้องยกเลิกก่อน", self.act, "account.move", old, "action_draft")
        self.act("account.payment", p, "action_unallocate")
        self.assertEqual(res(), [100, 100, 100])
        self.err("ยังไม่ได้จับคู่", self.act, "account.payment", p, "action_unallocate")
        self.act("account.payment", p, "action_cancel")
        self.assertEqual(self.gl(AR), 300)

    def fx_entry(self):
        c = self.currency((D(-10), 35), (D(-5), 36))
        p = self.pay(direction="in", partner_id=self.cust, amount=60, currency_id=c, date=D(-8))
        self.inv((1, 60), currency_id=c, date=D(-4))
        self.act("account.payment", p, "action_allocate")
        self.assertEqual(self.gl(AR), 0)
        return self.find("account.allocation", [], ["entry_id"])[0]["entry_id"][0]

    def test_fx_entry_of_allocation_cannot_be_reset(self):
        """รายการผลต่างอัตราแลกเปลี่ยนเป็นของการจับคู่ ดึงกลับเองแล้วลูกหนี้จะไม่เป็น 0"""
        self.err("", self.act, "account.move", self.fx_entry(), "action_draft")

    def test_fx_entry_of_allocation_cannot_be_reversed(self):
        self.err("", self.act, "account.move", self.fx_entry(), "action_reverse")


# ================================================================ รายงาน
class TestReports(Acc):
    def test_pnl_balance_trial(self):
        self.inv((1, 1000, self.vat_s), date="2026-03-10")
        self.inv((1, 400, self.vat_p), typ="in_invoice", date="2026-04-10")
        self.inv((1, 50), date="2025-12-31")
        inc, exp, net = self.rep("pnl", "2026-01-01", "2026-12-31")
        self.assertEqual((inc["total"][1], exp["total"][1], net["total"][1]), (1000, 400, 600))
        self.assertEqual(inc["rows"], [["4100 รายได้จากการขาย", 1000]])
        self.assertEqual(self.rep("pnl", "2026-03-11", "2026-04-09")[2]["total"][1], 0)
        a, l, e, t = self.rep("balance", "2026-01-01", "2026-12-31")
        # ลูกหนี้ 1070+50, ภาษีซื้อ 28; เจ้าหนี้ 428, ภาษีขาย 70; กำไรสะสม 650
        self.assertEqual([s["total"][1] for s in (a, l, e, t)], [1148, 498, 650, 1148])
        tr = self.rep("trial", "2026-01-01", "2026-12-31")[0]
        self.assertEqual(tr["total"], ["รวม", 1120 + 28 + 400, 428 + 70 + 1050])
        self.err("ไม่เกินวันสิ้นสุด", self.rep, "pnl", "2026-02-01", "2026-01-01")
        self.err("ไม่รู้จักรายงาน", self.rep, "x")

    def test_vat_agrees_with_ledger(self):
        c = self.currency((D(-10), 33.335))
        self.inv((1, 100, self.vat_s))
        self.inv((1, 10.10, self.vat_s), currency_id=c, date=D(-2))     # ฐาน 336.68, ภาษี 0.71 x 33.335 = 23.67
        i = self.inv((1, 200, self.vat_p), typ="in_invoice")
        cn = self.act("account.move", i, "action_reverse")["id"]
        l = self.get("account.move", cn)["invoice_line_ids"][0]["id"]
        self.save("account.move", {"invoice_line_ids": [[1, l, {"price_unit": 50}]]}, cn)
        self.act("account.move", cn, "action_post")
        out, inn, net = self.rep("vat")
        self.assertEqual((out["total"][1:], inn["total"][1:]), ([436.68, 30.67], [150, 10.5]))
        self.assertEqual((out["total"][2], inn["total"][2]), (-self.gl(VAT_OUT), self.gl(VAT_IN)))
        self.assertEqual(net["total"][2], 20.17)

    def test_aged_buckets(self):
        for days, amt in ((0, 1), (1, 10), (30, 100), (31, 1000), (60, 2000), (61, 5000)):
            self.inv((1, amt), date=D(-90), due_date=D(-days))
        b = self.inv((1, 300), typ="in_invoice", date=D(-90), due_date=D(5))
        self.pay(b, 100)
        ar, ap = self.rep("aged")
        self.assertEqual(ar["rows"], [["ลูกค้า ก", 1, 110, 3000, 5000, 8111]])
        self.assertEqual(ar["total"][5], self.gl(AR))
        self.assertEqual((ap["rows"], ap["total"][5]), ([["ผู้ขาย ข", 200, 0, 0, 0, 200]], -self.gl(AP)))

    def test_aged_total_includes_open_credit(self):
        """ใบลดหนี้ที่ยังไม่คืนเงิน 100 และเงินรับล่วงหน้า 30 ทำให้ลูกหนี้ในบัญชีเป็น -130 รายงานต้องตรงกัน"""
        i = self.inv((1, 100))
        self.pay(i)
        self.act("account.move", self.act("account.move", i, "action_reverse")["id"], "action_post")
        self.pay(direction="in", partner_id=self.cust, amount=30)
        self.assertEqual(self.gl(AR), -130)
        self.assertEqual(self.rep("aged")[0]["total"][5], -130)

    def test_aged_keeps_same_named_partners_apart(self):
        twin = self.save("res.partner", {"name": "ลูกค้า ก", "customer": True})
        self.inv((1, 10))
        self.inv((1, 20), partner_id=twin)
        self.assertEqual(sorted(r[5] for r in self.rep("aged")[0]["rows"]), [10, 20])

    def test_views_and_labels(self):
        views = {m: v["views"] for m, v in self.app.run(1, self.app.session_info)["models"].items()}
        for m in ("account.move", "account.payment", "account.tax", "account.journal", "bank.statement", "res.currency"):
            rec = self.app.reg.models[m]
            self.assertLessEqual(set(views[m]["list"]), set(rec._fields))
            for b in views[m]["form"].get("buttons", []):       # ทุกปุ่มต้องเรียกได้จริงผ่าน RPC
                self.assertTrue(hasattr(getattr(rec, b["name"]), "_rpc_access") or b["name"] == "action_reverse", b)
        i = self.inv((1, 10))
        n = self.get("account.move", i)["name"]
        l = self.find("account.move.line", [["account_id.code", "=", AR]], ["debit"])[0]
        self.assertEqual(l["display_name"], f"{n} ลูกค้า ก 10.00")


# ================================================================ กระทบยอดธนาคาร
class TestStatement(Acc):
    def st(self, *lines, **kw):
        return self.save("bank.statement", {"line_ids": [[0, 0, {"date": d, "name": n, "amount": a, **x}] for d, n, a, *r in lines
                                                         for x in [r[0] if r else {}]], **kw})

    def lines(self, s):
        return self.get("bank.statement", s)["line_ids"]

    def test_import(self):
        s = self.save("bank.statement", {"balance_start": 100, "csv_text":
                                         'วันที่,รายละเอียด,จำนวน\n2026-01-05,"โอน, เข้า","1,234.50"\n\n2026-01-06, ,-25\n'})
        self.act("bank.statement", s, "action_import")
        b = self.get("bank.statement", s)
        self.assertEqual([(l["date"], l["name"], l["amount"]) for l in b["line_ids"]],
                         [("2026-01-05", "โอน, เข้า", 1234.5), ("2026-01-06", "-", -25)])
        self.assertEqual((b["computed_end"], b["csv_text"]), (1309.5, ""))

    def test_import_errors(self):
        for text, msg in (("", "ไม่พบรายการ"), ("หัว,ตาราง,x", "ไม่พบรายการ"),
                          ("2026-01-05,a,1\n05/01/2026,b,2", "บรรทัดที่ 2"), ("2026-01-05,a,1\n2026-01-06,b", "บรรทัดที่ 2"),
                          ("2026-01-05,a,1\n2026-01-06,b,x", "บรรทัดที่ 2"), ("2026-01-05,a,0", "ไม่เป็น 0"), ("2026-01-05,a,nan", "นอกช่วง")):
            with self.subTest(text):
                s = self.save("bank.statement", {"csv_text": text})
                self.err(msg, self.act, "bank.statement", s, "action_import")
                self.assertEqual(self.lines(s), [])

    def test_import_does_not_drop_bad_first_row(self):
        """แถวแรกมีวันที่ถูกต้อง จึงไม่ใช่หัวตาราง ถ้ายอดอ่านไม่ได้ต้องแจ้ง ไม่ใช่ข้ามเงียบ ๆ"""
        s = self.save("bank.statement", {"csv_text": "2026-01-05,ฝากเงิน,1O0\n2026-01-06,ค่าธรรมเนียม,-25"})
        with self.assertRaises(UserError):
            self.act("bank.statement", s, "action_import")

    def test_match_book_done_reopen(self):
        near = self.pay(self.inv((1, 100)), date=D(-3))
        far = self.pay(self.inv((1, 100)), date=D(-9))
        self.pay(self.inv((1, 77)), date=D(-20))
        out = self.pay(self.inv((1, 40), typ="in_invoice"), date=D(-1))
        s = self.st((D(-2), "รับ", 100), (D(-2), "จ่าย", -40), (D(-2), "ห่างเกินไป", 77), (D(0), "ค่าธรรมเนียม", -25), balance_start=10)
        self.act("bank.statement", s, "action_match")
        ls = {l["name"]: l for l in self.lines(s)}
        bank = lambda p: next(l["id"] for l in self.get("account.move", self.get("account.payment", p)["entry_id"][0])["line_ids"]
                              if l["account_id"][1].startswith(BANK))
        self.assertEqual((ls["รับ"]["aml_id"][0], ls["จ่าย"]["aml_id"][0]), (bank(near), bank(out)))
        self.assertIsNone(ls["ห่างเกินไป"]["aml_id"])
        self.err("เหลือ 2 รายการ", self.act, "bank.statement", s, "action_done")
        fee, other = self.acc("5950"), self.acc("5900")
        self.save("bank.statement", {"line_ids": [[1, ls["ค่าธรรมเนียม"]["id"], {"account_id": fee}],
                                                  [1, ls["ห่างเกินไป"]["id"], {"account_id": other}]]}, s)
        self.act("bank.statement", s, "action_match")       # กดซ้ำได้ ไม่เปลี่ยนที่จับคู่ไว้
        self.assertEqual({l["name"]: l["aml_id"] and l["aml_id"][0] for l in self.lines(s)}["รับ"], bank(near))
        self.save("bank.statement", {"balance_end": 100}, s)
        self.err("ยอดยกไปไม่ตรง", self.act, "bank.statement", s, "action_done")
        self.assertEqual(self.gl("5950"), 0)
        self.save("bank.statement", {"balance_end": 10 + 100 - 40 + 77 - 25}, s)
        self.act("bank.statement", s, "action_done")
        self.assertEqual((self.gl("5950"), self.gl("5900")), (25, -77))
        self.assertEqual(self.gl(BANK), 100 + 100 + 77 - 40 + 77 - 25)
        self.assertTrue(all(l["aml_id"] for l in self.lines(s)))
        # ล็อกทุกทาง
        entry = self.get("account.payment", near)["entry_id"][0]
        self.err("กระทบยอดธนาคารแล้ว", self.act, "account.payment", near, "action_cancel")
        self.err("กระทบยอดธนาคารแล้ว", self.act, "account.move", entry, "action_draft")
        self.err("กระทบยอดธนาคารแล้ว", self.app.run, 1, lambda e: undo_entry(e["account.move"].browse(entry), "x"))
        for a in ("action_done", "action_match", "action_import"):
            self.err("ใบนี้กระทบยอดแล้ว", self.act, "bank.statement", s, a)
        self.err("แก้ไขไม่ได้", self.save, "bank.statement", {"balance_end": 0}, s)
        self.err("แก้ไขไม่ได้", self.save, "bank.statement.line", {"amount": 5}, ls["รับ"]["id"])
        self.err("เปิดกลับก่อน", lambda: self.app.run(1, lambda e: e["bank.statement"].browse(s).unlink()))
        self.act("bank.statement", s, "action_reopen")
        self.err("ยังไม่ได้กระทบยอด", self.act, "bank.statement", s, "action_reopen")
        n = len(self.find("account.move", []))
        self.act("bank.statement", s, "action_done")        # ยืนยันซ้ำต้องไม่ลงค่าธรรมเนียมซ้ำ
        self.assertEqual((len(self.find("account.move", [])), self.gl("5950")), (n, 25))
        self.act("bank.statement", s, "action_reopen")
        self.act("account.payment", near, "action_cancel")
        self.assertTrue(self.call("bank.statement", "unlink", ids=[s]))
        self.assertEqual(self.get("account.payment", far)["state"], "posted")
        self.balanced()

    def test_manual_match_validation(self):
        p = self.pay(self.inv((1, 100)))
        ls = self.get("account.move", self.get("account.payment", p)["entry_id"][0])["line_ids"]
        bank, ar = (next(l["id"] for l in ls if l["account_id"][1].startswith(c)) for c in (BANK, AR))
        self.err("ไม่ใช่รายการ", self.st, (D(0), "x", -100, {"aml_id": ar}))
        self.err("ไม่ตรงกับรายการธนาคาร", self.st, (D(0), "x", 99, {"aml_id": bank}))
        self.err("ไม่เป็น 0", self.st, (D(0), "x", 0))
        s = self.st((D(0), "x", 100, {"aml_id": bank}), balance_end=100)
        self.err("ซ้ำ", self.st, (D(0), "y", 100, {"aml_id": bank}))
        self.act("bank.statement", s, "action_done")
        self.assertTrue(self.find("account.move.line", [["id", "=", bank]], ["reconciled"])[0]["reconciled"])
        self.err("ยังไม่มีรายการ", self.act, "bank.statement", self.st(), "action_done")
        j = self.find("account.journal", [["type", "=", "sale"]])[0]["id"]
        self.err("เงินสด/ธนาคาร", self.st, journal_id=j)

    def test_match_to_entry_reset_to_draft(self):
        e = self.save("account.move", {"line_ids": [[0, 0, {"account_id": self.acc(BANK), "debit": 9}],
                                                    [0, 0, {"account_id": self.acc("3100"), "credit": 9}]]})
        self.act("account.move", e, "action_post")
        s = self.st((D(0), "ทุน", 9), balance_end=9)
        self.act("bank.statement", s, "action_match")
        self.act("account.move", e, "action_draft")
        self.err("ไม่ใช่รายการที่ลงบัญชีแล้ว", self.act, "bank.statement", s, "action_done")


# ================================================================ บัญชีสินค้าคงเหลือแบบต่อเนื่อง
class TestValuation(Acc):
    def setUp(self):
        super().setUp()
        self.save("res.company", {"valuation": "perpetual"}, 1)

    def receive(self, qty, price, **kw):
        po = self.order(qty=qty, price=price, model="purchase.order", **kw)
        self.act("purchase.order", po, "action_confirm")
        self.act("stock.picking", self.pickings("purchase_id", po)[0]["id"], "action_done")
        return po

    def bill(self, po):
        b = self.act("purchase.order", po, "action_invoice")["id"]
        self.act("account.move", b, "action_post")
        return b

    def back(self, picking, qty):
        r = self.act("stock.picking", picking, "action_return")["id"]
        self.save("stock.picking", {"move_ids": [[1, self.get("stock.picking", r)["move_ids"][0]["id"], {"quantity": qty}]]}, r)
        self.act("stock.picking", r, "action_confirm")
        self.act("stock.picking", r, "action_done")

    def check_stock_value(self):
        p = self.get("product.product", self.prod)
        self.assertEqual(self.gl(STOCK), round(p["qty_on_hand"] * p["standard_price"], 2))

    def test_receipt_bill_delivery_invoice(self):
        self.stock(10)                                  # 10 x 60
        self.assertEqual((self.gl(STOCK), self.gl(DIFF)), (600, -600))
        po = self.receive(10, 80)
        self.assertEqual((self.gl(STOCK), self.gl(GRNI)), (1400, -800))
        b = self.bill(po)
        self.assertEqual(self.entry_gl(b), {GRNI: 800, VAT_IN: 56, AP: -856})
        self.assertEqual((self.gl(GRNI), self.gl(EXP)), (0, 0))
        self.check_stock_value()                        # 20 x 70
        so = self.order(qty=5)
        self.act("sale.order", so, "action_confirm")
        pick = self.pickings("sale_id", so)[0]["id"]
        self.act("stock.picking", pick, "action_done")
        self.assertEqual((self.gl(STOCK), self.gl(COGS)), (1050, 350))
        self.check_stock_value()
        self.back(pick, 2)                              # ลูกค้าคืน 2
        self.assertEqual((self.gl(STOCK), self.gl(COGS)), (1190, 210))
        self.check_stock_value()
        self.stock(16)                                  # นับได้ 16 จาก 17
        self.assertEqual((self.gl(STOCK), self.gl(DIFF)), (1120, -530))
        self.check_stock_value()
        self.stock(16)                                  # ไม่มีผลต่าง ไม่มีรายการใหม่
        self.assertEqual(self.gl(STOCK), 1120)
        self.balanced()

    def test_bill_without_purchase_and_service(self):
        self.assertEqual(self.entry_gl(self.inv({"product_id": self.prod, "price_unit": 10}, typ="in_invoice")), {EXP: 10, AP: -10})

    def test_periodic_posts_nothing(self):
        self.save("res.company", {"valuation": "periodic"}, 1)
        po = self.receive(1, 80)
        self.assertEqual(self.find("account.move", []), [])
        self.assertEqual(self.entry_gl(self.bill(po)), {EXP: 80, VAT_IN: 5.6, AP: -85.6})

    def test_return_to_vendor_keeps_value(self):
        self.stock(10)
        po = self.receive(10, 80)
        self.back(self.pickings("purchase_id", po)[0]["id"], 10)
        self.assertEqual(self.gl(GRNI), 0)
        self.check_stock_value()        # ของเดิม 10 ชิ้นทุน 60 = 600 ทั้งบัญชีและราคาถัวเฉลี่ย

    def test_nonclaimable_tax_clears_grni(self):
        """ภาษีซื้อที่ขอคืนไม่ได้เป็นต้นทุน/ค่าใช้จ่าย ต้องไม่ค้างในบัญชีรับของรอวางบิล"""
        t = self.tax("ขอคืนไม่ได้", 7, "purchase", claimable=0)
        self.bill(self.receive(10, 100, tax_id=t))
        self.assertEqual(self.gl(AP), -1070)
        self.assertEqual(self.gl(GRNI), 0)

    def test_grni_clears_with_unround_unit_cost(self):
        """3 x 33.33 ลด 1% = 98.99 ต้นทุนต่อหน่วย 32.9967 ปัดเป็น 33.00 แต่บัญชีต้องล้างกันพอดี"""
        self.bill(self.receive(3, 33.33, discount=1))
        self.assertEqual(self.gl(AP), -round(98.99 + 6.93, 2))
        self.assertEqual(self.gl(GRNI), 0)

    def test_foreign_unit_cost_rounding_clears_grni(self):
        """1,000 x 0.01 USD x 33.335 = 333.35 บาท ปัดต่อหน่วยก่อนจะได้ 330.00"""
        c = self.currency((D(-10), 33.335))
        po = self.save("purchase.order", {"partner_id": self.vend, "currency_id": c, "line_ids": [
            [0, 0, {"product_id": self.prod, "name": "x", "quantity": 1000, "price_unit": 0.01}]]})
        self.act("purchase.order", po, "action_confirm")
        self.act("stock.picking", self.pickings("purchase_id", po)[0]["id"], "action_done")
        self.bill(po)
        self.assertEqual((self.gl(AP), self.gl(GRNI)), (-333.35, 0))

    def test_foreign_purchase_same_rate(self):
        c = self.currency((D(-10), 35))
        po = self.save("purchase.order", {"partner_id": self.vend, "currency_id": c, "line_ids": [
            [0, 0, {"product_id": self.prod, "name": "x", "quantity": 4, "price_unit": 2}]]})
        self.act("purchase.order", po, "action_confirm")
        self.act("stock.picking", self.pickings("purchase_id", po)[0]["id"], "action_done")
        self.assertEqual((self.gl(STOCK), self.gl(GRNI)), (280, -280))
        self.bill(po)
        self.assertEqual((self.gl(GRNI), self.gl(AP)), (0, -280))
        self.check_stock_value()


# ================================================================ สิทธิ์และข้อมูลตั้งต้น
class TestGuards(Acc):
    def test_groups(self):
        i, u = self.inv((1, 100)), self.user("seller", grp_sales=True)
        self.assertEqual(len(self.find("account.move", [], uid=u)), 1)
        for fn in (lambda: self.act("account.move", i, "action_draft", uid=u), lambda: self.rep("pnl", uid=u),
                   lambda: self.save("account.payment", {"partner_id": self.cust, "amount": 1}, uid=u),
                   lambda: self.find("bank.statement", [], uid=u), lambda: self.find("account.allocation", [], uid=u)):
            self.assertRaises(AccessError, fn)
        a = self.user("acct", grp_account=True)
        self.assertEqual(self.rep("pnl", uid=a)[0]["total"][1], 100)
        w = self.user("ware", grp_stock=True)
        self.assertRaises(AccessError, self.find, "account.move", [], uid=w)

    def test_readonly_fields_over_rpc(self):
        i = self.inv((1, 100), post=False)
        for f, v in (("state", "posted"), ("name", "X"), ("amount_residual", 0), ("applied_amount", 5), ("reversed_id", 1),
                     ("payment_ids", []), ("move_type", "entry"), ("company_id", 1), ("currency_rate", 2)):
            with self.subTest(f):
                self.err("โดยตรงไม่ได้", self.save, "account.move", {f: v}, i)
        for f, v in (("state", "posted"), ("settled_base", 1), ("wht_no", "X"), ("entry_id", i), ("amount_free", 1)):
            with self.subTest(f):
                self.err("โดยตรงไม่ได้", self.save, "account.payment", {"partner_id": self.cust, "amount": 1, f: v})
        self.err("โดยตรงไม่ได้", self.save, "account.move", {"line_ids": [[0, 0, {"account_id": self.acc(AR), "reconciled": True}]]})
        self.err("โดยตรงไม่ได้", self.save, "account.allocation", {"payment_id": 1, "move_id": i, "amount": 1})
        self.err("โดยตรงไม่ได้", self.save, "account.account", {"tag": "x"}, self.acc(BANK))
        self.err("ไม่มีคำสั่ง", self.act, "account.move", i, "_entry_lines")
        self.err("โดยตรงไม่ได้", self.save, "bank.statement", {"state": "done"})
        # เพิ่มหรือลบบรรทัดในเอกสารที่ลงบัญชีแล้วไม่ได้
        self.act("account.move", i, "action_post")
        l = self.get("account.move", i)["line_ids"][0]["id"]
        self.err("แก้ไขไม่ได้", self.save, "account.move.line", {"move_id": i, "account_id": self.acc(AR), "debit": 1})
        self.err("แก้ไขไม่ได้", self.call, "account.move.line", "unlink", ids=[l])

    def test_accounts_and_journals(self):
        self.err("ลบบัญชีที่ระบบใช้", self.call, "account.account", "unlink", ids=[self.acc(AR)])
        self.assertTrue(self.call("account.account", "unlink", ids=[self.acc("5400")]))
        self.err("ต้องกำหนดบัญชีเงิน", self.save, "account.journal", {"name": "x", "type": "cash"})
        self.err("ผังบัญชีไม่มีบัญชีสำหรับ zzz", lambda: self.app.run(1, lambda e: e["account.account"].by_tag("zzz")))
        self.assertEqual(self.get("account.account", self.acc(AR))["display_name"], "1130 ลูกหนี้การค้า")

    def test_second_company_is_separate(self):
        i = self.inv((1, 100))
        p = self.pay(i, 30)
        aml = self.find("account.move.line", [["account_id.code", "=", BANK]])[0]["id"]
        self.company2()
        self.assertEqual({j["name"] for j in self.find("account.journal", [], ["name"])}, {"ขาย", "ซื้อ", "ธนาคาร", "เงินสด", "ทั่วไป"})
        for k in ("pnl", "balance", "trial"):
            self.assertEqual(self.rep(k)[0]["rows"], [])
        self.assertEqual((self.rep("aged")[0]["rows"], self.rep("vat")[0]["rows"]), ([], []))
        self.assertEqual(self.find("account.move", []), [])
        for m, x, a in (("account.move", i, "action_draft"), ("account.payment", p, "action_cancel")):
            self.assertRaises(AccessError, self.act, m, x, a)
        self.err("บริษัทอื่น", self.save, "account.payment", {"partner_id": self.cust, "amount": 1, "move_id": i})
        with self.assertRaises(UserError):
            self.save("bank.statement", {"line_ids": [[0, 0, {"name": "x", "amount": 30, "aml_id": aml}]]})
        # เงินล่วงหน้าของบริษัทสองไม่ไปตัดบิลบริษัทแรก
        q = self.pay(direction="in", partner_id=self.cust, amount=5)
        self.err("ไม่พบบิลค้าง", self.act, "account.payment", q, "action_allocate")
        self.assertEqual(self.get("account.move", self.inv((1, 7)))["name"][-5:], "00001")
        self.balanced()

    def test_finance_accounts_avoid_used_codes(self):
        """อัปเกรดฐานเดิมที่ผู้ใช้สร้างรหัส 1145 เป็นอย่างอื่นไว้แล้ว"""
        mod = sys.modules["addons.finance"]

        def go(env):
            env = env.sudo()
            A = env["account.account"]
            env.sql("DELETE FROM ir_sequence WHERE code IN ('WHT','PACK')")
            for t in ("stock", "wip", "wht_in", "grni", "wht_out", "fx", "cogs", "stock_diff", "price_diff", "bank_fee", "cash_diff"):
                A.by_tag(t).write({"tag": None})
            A.search([("code", "=", "1145")]).write({"type": "expense"})
            A.search([("code", "=", "1160")]).write({"code": "1161"})
            before = A.search_count()
            mod.load_data(env)
            return before, A.search_count(), {t: A.by_tag(t).code for t in ("stock", "wip", "wht_in", "grni")}
        before, after, codes = self.app.run(1, go)
        self.assertEqual(codes, {"stock": "1140", "wip": "11459", "wht_in": "1160", "grni": "2120"})
        self.assertEqual(after - before, 2)


class TestDemoData(Acc):
    demo = True

    def test_opening_capital(self):
        self.assertEqual(self.gl("3100"), -500000)
        self.balanced()


if __name__ == "__main__":
    unittest.main()
