"""กันบั๊กที่เคยเจอกลับมา: การคืนสินค้า รับ/ส่งสองขั้น ผลต่างราคาซื้อ และการอ้างข้อมูลที่ไม่มีสิทธิ์"""
import sys
import unittest

from test_accounting import Acc
from test_erp import AccessError, UserError
from test_inventory import Inv


class TestReturns(Inv):
    def deliver(self, q=5):
        i = self.picks(self.so((self.prod, q)))[0]
        self.done(i)
        return i

    def test_return_quantity_is_capped(self):
        self.stock(10)
        i = self.deliver()
        r = self.act("stock.picking", i, "action_return")["id"]
        self.bad("ครบแล้ว", self.act, "stock.picking", i, "action_return")
        self.save("stock.picking", {"move_ids": [[1, self.pk(r)["move_ids"][0]["id"], {"quantity": 6}]]}, r)
        self.act("stock.picking", r, "action_confirm")
        self.bad("เกินจำนวน", self.act, "stock.picking", r, "action_done")
        self.save("stock.picking", {"move_ids": [[1, self.pk(r)["move_ids"][0]["id"], {"quantity": 3}]]}, r)
        self.act("stock.picking", r, "action_done")
        self.assertEqual(self.p()["qty_on_hand"], 8)
        r = self.act("stock.picking", i, "action_return")["id"]
        self.assertEqual(self.pk(r)["move_ids"][0]["quantity"], 2)
        self.bad("คืนได้เฉพาะ", self.act, "stock.picking", r, "action_return")

    def test_two_step_returns_use_main_stock(self):
        self.save("res.company", {"delivery_steps": "two", "receipt_steps": "two"}, 1)
        a, b = self.picks(self.po((self.prod, 5, 60)), "purchase_id")
        self.done(a)
        self.done(b)
        a, b = self.picks(self.so((self.prod, 2)))
        self.done(a)
        self.done(b)
        r = self.act("stock.picking", b, "action_return")["id"]
        self.assertEqual(self.pk(r)["location_dest_id"][1], "คลังหลัก")
        self.act("stock.picking", r, "action_confirm")
        self.done(r)
        self.assertEqual(self.st(self.picks(self.so((self.prod, 5)))[0]), ("ready", [5]))

    def test_partly_reserved_delivery_is_topped_up_first(self):
        self.stock(3)
        old, new = self.picks(self.so((self.prod, 10)))[0], self.picks(self.so((self.prod, 7)))[0]
        self.assertEqual((self.st(old), self.st(new)), (("ready", [3]), ("waiting", [0])))
        self.done(self.picks(self.po((self.prod, 7)), "purchase_id")[0])
        self.assertEqual((self.st(old), self.st(new)), (("ready", [10]), ("waiting", [0])))

    def test_empty_document_cannot_be_done(self):
        i = self.save("stock.picking", {"kind": "in", "move_ids": [[0, 0, {"product_id": self.prod, "quantity": 1}]]})
        self.act("stock.picking", i, "action_confirm")
        self.save("stock.picking", {"move_ids": [[2, self.pk(i)["move_ids"][0]["id"]]]}, i)
        self.bad("ไม่มีสินค้า", self.act, "stock.picking", i, "action_done")

    def test_counting_several_lots_with_new_total(self):
        t = self.product("นม", tracking="lot")
        self.count(t, 10, "A,B")
        self.bad("นับทีละล็อต", self.count, t, 12, "A,B")
        self.count(t, 7, "A")
        self.assertEqual(self.lots(t), {"A": 7, "B": 5})


class TestMoney(Acc):
    def test_bill_price_difference(self):
        """รับ 10 x 80 แต่บิล 90: รอวางบิลเป็น 0 ส่วนต่าง 100 ลงผลต่างราคาซื้อ"""
        self.save("res.company", {"valuation": "perpetual"}, 1)
        po = self.order(10, 80, "purchase.order")
        self.act("purchase.order", po, "action_confirm")
        self.act("stock.picking", self.pickings("purchase_id", po)[0]["id"], "action_done")
        b = self.act("purchase.order", po, "action_invoice")["id"]
        self.save("account.move", {"invoice_line_ids": [[1, self.get("account.move", b)["invoice_line_ids"][0]["id"], {"price_unit": 90}]]}, b)
        self.act("account.move", b, "action_post")
        self.assertEqual((self.gl("1140"), self.gl("2120"), self.gl("5120"), self.gl("2110")), (800, 0, 100, -963))
        self.balanced()

    def test_unquoted_thousands_are_refused(self):
        s = self.save("bank.statement", {"csv_text": "2026-01-05,ฝากเงิน,1,234.50"})
        self.err("บรรทัดที่ 1", self.act, "bank.statement", s, "action_import")

    def test_pos_entry_is_protected(self):
        self.stock(5)
        self.call("pos.session", "open_session")
        self.call("pos.session", "sell", lines=[{"product_id": self.prod, "quantity": 1}], cash=107)
        self.call("pos.session", "close", counted=107)
        e = self.find("pos.session", [], ["entry_id"])[0]["entry_id"][0]
        for a in ("action_draft", "action_reverse"):
            self.err("ปิดกะ", self.act, "account.move", e, a)

    def test_pos_exact_cash_uses_server_total(self):
        """10 x 99.30 + 7% = 1,062.51 (ปัดรายบรรทัด) ไม่กรอกเงิน = รับพอดี"""
        p = self.save("product.product", {"name": "กาแฟ", "type": "service", "list_price": 99.3})
        self.call("pos.session", "open_session")
        r = self.call("pos.session", "sell", lines=[{"product_id": p, "quantity": 10}], cash=None, bank=None)
        self.assertEqual((r["total"], r["change"]), (1062.51, 0))

    def test_group_totals_are_in_baht(self):
        c = self.currency(("2020-01-01", 35))
        self.inv((1, 1000), post=False)
        self.inv((1, 100), post=False, currency_id=c)
        g = self.call("account.move", "read_group", groupby="state", sums=["amount_total", "amount_base"])
        self.assertEqual(g[0]["sums"], {"amount_total": 4500, "amount_base": 4500})

    def test_reference_keeps_existing_hidden_value(self):
        """แก้เอกสารที่มีค่าซ่อนอยู่เดิมได้ แต่เลือกค่าซ่อนใหม่ไม่ได้"""
        g = self.save("res.groups", {"name": "จำกัด"})
        self.save("ir.rule", {"group_id": g, "model": "res.partner", "domain": '[["supplier","=",false]]'})
        u = self.user("seller", grp_sales=True, group_ids=[g])
        both = self.save("res.partner", {"name": "ลับ", "customer": True, "supplier": True})
        so = self.save("sale.order", {"partner_id": both})
        self.save("sale.order", {"partner_id": both, "client_ref": "x"}, so, uid=u)
        self.err("ไม่มีสิทธิ์", self.save, "sale.order", {"partner_id": self.vend}, so, uid=u, exc=AccessError)

    def test_empty_rule_is_refused(self):
        g = self.save("res.groups", {"name": "จำกัด"})
        with self.assertRaises(UserError):
            self.save("ir.rule", {"group_id": g, "model": "res.partner", "domain": "[]"})

    def test_upgrade_fills_posted_tax(self):
        """เอกสารที่ลงบัญชีก่อนมีช่องภาษีเป็นบาท ต้องยังอยู่ในรายงานภาษีหลังอัปเกรด"""
        self.inv((1, 100, self.vat_s))

        def go(env):
            env = env.sudo()
            env.sql("UPDATE account_move SET tax_base=0")
            env.cache.clear()
            env.sql("DELETE FROM ir_sequence WHERE code IN ('WHT','PACK')")
            sys.modules["addons.finance"].load_data(env)
            return env["account.move"].search([])._visible().ids
        self.assertEqual(len(self.app.run(1, go)), 1)
        self.assertEqual(self.rep("vat")[0]["total"], ["รวมภาษีขาย", 100, 7])


if __name__ == "__main__":
    unittest.main()
