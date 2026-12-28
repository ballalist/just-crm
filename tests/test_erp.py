"""รัน: python -m unittest discover -s tests"""
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from erp.app import App, serve  # noqa: E402
from erp.orm import AccessError, Env, UserError  # noqa: E402


class Base(unittest.TestCase):
    demo = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "t.db"
        self.app = App(self.path, demo=self.demo)
        self.cust = self.save("res.partner", {"name": "ลูกค้า ก", "customer": True})
        self.vend = self.save("res.partner", {"name": "ผู้ขาย ข", "supplier": True})
        self.prod = self.save("product.product", {"name": "โต๊ะ", "code": "T-9", "list_price": 100, "standard_price": 60})

    def tearDown(self):
        self.app.conn.close()
        self.tmp.cleanup()

    def call(self, model, method, uid=1, **a):
        return self.app.call(uid, model, method, a)

    def save(self, model, vals, id=None, uid=1):
        return self.call(model, "save", uid=uid, ids=[id] if id else [], vals=vals)

    def get(self, model, id):
        return self.call(model, "form_read", ids=[id])

    def act(self, model, id, name, uid=1):
        return self.call(model, name, uid=uid, ids=[id])

    def stock(self, qty):
        a = self.save("stock.adjustment", {"product_id": self.prod, "counted": qty})
        self.act("stock.adjustment", a, "action_apply")

    def order(self, qty=5, price=100, model="sale.order", **kw):
        tax = self.get("product.product", self.prod)["sale_tax_id" if model == "sale.order" else "purchase_tax_id"][0]
        return self.save(model, {"partner_id": self.cust if model == "sale.order" else self.vend, "line_ids": [[0, 0, {
            "product_id": self.prod, "name": "โต๊ะ", "quantity": qty, "price_unit": price, "tax_id": tax, **kw}]]})

    def pickings(self, field, oid):
        return self.call("stock.picking", "search_read", domain=[[field, "=", oid]], fields=["state", "move_ids"], order="id")["records"]

    def balanced(self):
        t = self.call("account.report", "get", kind="trial", start="2000-01-01", end="2099-12-31")["sections"][0]["total"]
        self.assertEqual(t[1], t[2])
        b = self.call("account.report", "get", kind="balance", start="2000-01-01", end="2099-12-31")["sections"]
        self.assertEqual(b[0]["total"][1], b[3]["total"][1])

    def user(self, login, **groups):
        return self.save("res.users", {"name": login, "login": login, "password": "test-" + login, **groups})


class TestFlow(Base):
    def test_sale_to_payment(self):
        self.stock(10)
        so = self.order(discount=10)
        o = self.get("sale.order", so)
        self.assertEqual((o["amount_untaxed"], o["amount_tax"], o["amount_total"]), (450, 31.5, 481.5))
        self.act("sale.order", so, "action_confirm")
        with self.assertRaises(UserError):
            self.save("sale.order", {"client_ref": "x"}, so)
        with self.assertRaises(UserError):      # แก้บรรทัดโดยตรงก็ต้องถูกล็อก
            self.save("sale.order.line", {"quantity": 1}, o["line_ids"][0]["id"])
        p = self.pickings("sale_id", so)[0]
        # ส่ง 3 จาก 5 -> เกิดใบค้างส่ง 2
        self.save("stock.picking", {"move_ids": [[1, p["move_ids"][0], {"qty_done": 3}]]}, p["id"])
        self.act("stock.picking", p["id"], "action_done")
        ps = self.pickings("sale_id", so)
        self.assertEqual([x["state"] for x in ps], ["done", "ready"])
        self.assertEqual(self.get("stock.picking", ps[1]["id"])["move_ids"][0]["quantity"], 2)
        self.assertEqual(self.get("product.product", self.prod)["qty_on_hand"], 7)
        self.act("stock.picking", ps[1]["id"], "action_done")
        self.assertEqual(self.get("sale.order", so)["line_ids"][0]["qty_delivered"], 5)

        inv = self.act("sale.order", so, "action_invoice")["id"]
        with self.assertRaises(UserError):      # ออกบิลซ้ำไม่ได้
            self.act("sale.order", so, "action_invoice")
        self.act("account.move", inv, "action_post")
        m = self.get("account.move", inv)
        self.assertEqual((m["amount_residual"], m["payment_state"]), (481.5, "not_paid"))
        self.assertEqual(m["amount_text"], "สี่ร้อยแปดสิบเอ็ดบาทห้าสิบสตางค์")
        d = self.act("account.move", inv, "action_register_payment")["defaults"]
        p1 = self.save("account.payment", {**d, "amount": 200})
        self.act("account.payment", p1, "action_post")
        self.assertEqual(self.get("account.move", inv)["payment_state"], "partial")
        over = self.save("account.payment", {**d, "amount": 400})
        with self.assertRaises(UserError):
            self.act("account.payment", over, "action_post")
        self.save("account.payment", {"amount": 281.5}, over)
        self.act("account.payment", over, "action_post")
        self.assertEqual(self.get("account.move", inv)["payment_state"], "paid")
        self.act("account.payment", p1, "action_cancel")
        self.assertEqual(self.get("account.move", inv)["amount_residual"], 200)
        self.balanced()

    def test_credit_note(self):
        self.stock(10)
        so = self.order()
        self.act("sale.order", so, "action_confirm")
        inv = self.act("sale.order", so, "action_invoice")["id"]
        self.act("account.move", inv, "action_post")
        cn = self.act("account.move", inv, "action_reverse")["id"]
        self.act("account.move", cn, "action_post")
        self.assertEqual(self.get("account.move", inv)["amount_residual"], 0)
        self.assertEqual(self.get("account.move", cn)["amount_residual"], 0)
        self.assertEqual(self.get("account.move", inv)["payment_state"], "reversed")
        self.assertEqual(self.get("sale.order", so)["invoice_status"], "to_invoice")
        again = self.act("account.move", inv, "action_reverse")["id"]
        with self.assertRaises(UserError):      # ลดหนี้เกินยอดเดิมไม่ได้
            self.act("account.move", again, "action_post")
        self.balanced()

    def test_purchase_cost_and_return(self):
        self.stock(10)
        po = self.order(qty=10, price=80, model="purchase.order")
        self.act("purchase.order", po, "action_confirm")
        with self.assertRaises(UserError):      # ยังไม่รับของ วางบิลไม่ได้
            self.act("purchase.order", po, "action_invoice")
        pid = self.pickings("purchase_id", po)[0]["id"]
        self.act("stock.picking", pid, "action_done")
        p = self.get("product.product", self.prod)
        self.assertEqual((p["qty_on_hand"], p["standard_price"]), (20, 70))
        ret = self.act("stock.picking", pid, "action_return")["id"]
        r = self.get("stock.picking", ret)
        self.save("stock.picking", {"move_ids": [[1, r["move_ids"][0]["id"], {"quantity": 4}]]}, ret)
        self.act("stock.picking", ret, "action_confirm")
        self.act("stock.picking", ret, "action_done")
        self.assertEqual(self.get("purchase.order", po)["line_ids"][0]["qty_received"], 6)
        bill = self.act("purchase.order", po, "action_invoice")["id"]
        self.assertEqual(self.get("account.move", bill)["amount_untaxed"], 480)
        self.act("account.move", bill, "action_post")
        self.balanced()

    def test_no_negative_stock(self):
        so = self.order()
        self.act("sale.order", so, "action_confirm")
        p = self.pickings("sale_id", so)[0]["id"]
        with self.assertRaises(UserError):
            self.act("stock.picking", p, "action_done")
        self.assertEqual(self.get("stock.picking", p)["state"], "waiting")    # transaction ย้อนกลับ
        self.assertEqual(self.get("stock.picking", p)["move_ids"][0]["qty_done"], 0)

    def test_reservation(self):
        self.stock(10)
        ids = []
        for q in (7, 7, 2):
            so = self.order(qty=q)
            self.act("sale.order", so, "action_confirm")
            ids.append(self.pickings("sale_id", so)[0]["id"])
        st = lambda i: (lambda p: (p["state"], p["move_ids"][0]["reserved"]))(self.get("stock.picking", i))
        self.assertEqual([st(i) for i in ids], [("ready", 7), ("ready", 3), ("waiting", 0)])
        m = self.get("stock.picking", ids[1])["move_ids"][0]["id"]
        self.save("stock.picking", {"move_ids": [[1, m, {"qty_done": 5}]]}, ids[1])
        with self.assertRaises(UserError):      # แย่งของที่ใบแรกจองไม่ได้
            self.act("stock.picking", ids[1], "action_done")
        self.act("stock.picking", ids[0], "action_unreserve")
        self.act("stock.picking", ids[1], "action_done")
        self.assertEqual(self.get("product.product", self.prod)["qty_on_hand"], 5)
        self.act("stock.picking", ids[0], "action_cancel")
        self.act("stock.picking", ids[2], "action_assign")
        self.assertEqual(st(ids[2]), ("ready", 2))
        self.act("stock.picking", ids[2], "action_cancel")
        self.assertEqual(self.get("product.product", self.prod)["qty_reserved"], 2)    # ใบค้างส่งของใบที่สอง

    def test_receipt_feeds_waiting_delivery(self):
        so = self.order(qty=4)
        self.act("sale.order", so, "action_confirm")
        po = self.order(qty=4, model="purchase.order")
        self.act("purchase.order", po, "action_confirm")
        self.act("stock.picking", self.pickings("purchase_id", po)[0]["id"], "action_done")
        self.assertEqual(self.pickings("sale_id", so)[0]["state"], "ready")

    def test_purchase_approval(self):
        self.save("res.company", {"po_approval_amount": 1000}, 1)
        u, boss = self.user("buyer", grp_purchase=True), self.user("boss", grp_purchase=True, grp_purchase_manager=True)
        small, big = self.order(qty=1, model="purchase.order"), self.order(qty=50, model="purchase.order")
        self.act("purchase.order", small, "action_confirm", uid=u)
        self.assertEqual(self.get("purchase.order", small)["state"], "confirmed")
        self.act("purchase.order", big, "action_confirm", uid=u)
        self.assertEqual(self.get("purchase.order", big)["state"], "to_approve")
        self.assertFalse(self.pickings("purchase_id", big))
        with self.assertRaises(UserError):
            self.act("purchase.order", big, "action_approve", uid=u)
        self.act("purchase.order", big, "action_approve", uid=boss)
        self.assertEqual(len(self.pickings("purchase_id", big)), 1)

    def test_reset_to_draft(self):
        so = self.order()
        self.act("sale.order", so, "action_confirm")
        inv = self.act("sale.order", so, "action_invoice")["id"]
        self.act("account.move", inv, "action_post")
        name = self.get("account.move", inv)["name"]
        self.act("account.move", inv, "action_draft")
        self.save("account.move", {"ref": "แก้แล้ว"}, inv)
        self.act("account.move", inv, "action_post")
        m = self.get("account.move", inv)
        self.assertEqual((m["name"], m["amount_residual"], len(m["line_ids"])), (name, 535, 3))
        d = self.act("account.move", inv, "action_register_payment")["defaults"]
        self.act("account.payment", self.save("account.payment", d), "action_post")
        with self.assertRaises(UserError):
            self.act("account.move", inv, "action_draft")
        self.balanced()

    def test_cancel(self):
        self.stock(10)
        so = self.order()
        self.act("sale.order", so, "action_confirm")
        self.act("sale.order", so, "action_cancel")
        self.assertEqual(self.pickings("sale_id", so)[0]["state"], "cancel")
        self.assertEqual(self.get("product.product", self.prod)["qty_forecast"], 10)
        so2 = self.order()
        self.act("sale.order", so2, "action_confirm")
        self.act("stock.picking", self.pickings("sale_id", so2)[0]["id"], "action_done")
        with self.assertRaises(UserError):
            self.act("sale.order", so2, "action_cancel")

    def test_journal_entry(self):
        a = [r["id"] for r in self.call("account.account", "search_read", fields=["code"])["records"]]
        e = self.save("account.move", {"move_type": "entry", "line_ids": [
            [0, 0, {"account_id": a[0], "debit": 100}], [0, 0, {"account_id": a[8], "credit": 90}]]})
        with self.assertRaises(UserError):
            self.act("account.move", e, "action_post")
        l = self.get("account.move", e)["line_ids"][1]["id"]
        self.save("account.move", {"line_ids": [[1, l, {"credit": 100}]]}, e)
        self.save("res.company", {"lock_date": "2099-01-01"}, 1)
        with self.assertRaises(UserError):      # ปิดงวดแล้ว
            self.act("account.move", e, "action_post")
        self.save("res.company", {"lock_date": None}, 1)
        self.act("account.move", e, "action_post")
        with self.assertRaises(UserError):
            self.call("account.move", "unlink", ids=[e])
        self.balanced()

    def test_tax_included(self):
        t = self.save("account.tax", {"name": "รวม", "rate": 7, "use": "sale", "price_include": True})
        o = self.get("sale.order", self.order(qty=1, price=107, tax_id=t))
        self.assertEqual((o["amount_untaxed"], o["amount_tax"], o["amount_total"]), (100, 7, 107))


class TestVariants(Base):
    def setUp(self):
        super().setUp()
        self.attr = {}
        for a in self.call("product.attribute", "search_read", fields=["name"])["records"]:
            vals = self.get("product.attribute", a["id"])["value_ids"]
            self.attr[a["name"]] = (a["id"], {v["name"]: v["id"] for v in vals})

    def line(self, attr, *vals):
        i, v = self.attr[attr]
        return [0, 0, {"attribute_id": i, "value_ids": [v[x] for x in vals]}]

    def template(self, *lines, **kw):
        return self.save("product.template", {"name": "เสื้อ", "list_price": 100, "standard_price": 40, "line_ids": list(lines), **kw})

    def variants(self, t, active=True):
        return {", ".join(v[1] for v in p["value_ids"]): p for p in self.get("product.template", t)["variant_ids"]
                if p["active"] or not active}

    def put_stock(self, pid, n):
        self.act("stock.adjustment", self.save("stock.adjustment", {"product_id": pid, "counted": n}), "action_apply")

    def test_combinations_price_code(self):
        t = self.template(self.line("สี", "แดง", "ดำ"), self.line("ขนาด", "M", "XL"), code_prefix="TS")
        self.assertEqual(sorted(p["code"] for p in self.variants(t).values()), ["TS-BLK-M", "TS-BLK-XL", "TS-RED-M", "TS-RED-XL"])
        ex = next(e["id"] for e in self.get("product.template", t)["extra_ids"] if e["value_id"][1] == "XL")
        self.save("product.template", {"list_price": 200, "extra_ids": [[1, ex, {"price_extra": 30}]]}, t)
        self.assertEqual(sorted(p["list_price"] for p in self.variants(t).values()), [200, 200, 230, 230])
        p = next(p for p in self.variants(t).values() if p["code"] == "TS-RED-XL")
        green = self.save("product.attribute.value", {"attribute_id": self.attr["สี"][0], "name": "เขียว"})
        t2 = self.template([0, 0, {"attribute_id": self.attr["สี"][0], "value_ids": [green]}], self.line("ขนาด", "M"))
        self.assertEqual(list(self.variants(t2)), ["เขียว, M"])
        self.assertEqual(p["display_name"], "[TS-RED-XL] เสื้อ (แดง, XL)")
        self.assertEqual([r[0] for r in self.call("product.product", "name_search", term="เสื้อ แดง XL")], [p["id"]])
        o = self.call("sale.order.line", "onchange", field="product_id", vals={"product_id": p["id"], "quantity": 2})
        self.assertEqual((o["name"], o["price_unit"], o["price_subtotal"]), ("เสื้อ (แดง, XL)", 230, 460))

    def test_single_value_keeps_product(self):
        t = self.template(self.line("สี", "แดง", "ดำ"))
        before = {p["id"] for p in self.variants(t).values()}
        self.save("product.template", {"line_ids": [self.line("ขนาด", "M")]}, t)
        self.assertEqual({p["id"] for p in self.variants(t).values()}, before)
        l = next(x["id"] for x in self.get("product.template", t)["line_ids"] if x["attribute_id"][1] == "ขนาด")
        self.save("product.template", {"line_ids": [[2, l]]}, t)
        self.assertEqual({p["id"] for p in self.variants(t).values()}, before)

    def test_remove_value(self):
        t = self.template(self.line("สี", "แดง", "ดำ", "ขาว"))
        v = self.variants(t)
        lid = self.get("product.template", t)["line_ids"][0]["id"]
        only = lambda *n: self.save("product.template", {"line_ids": [[1, lid, {"value_ids": [self.attr["สี"][1][x] for x in n]}]]}, t)
        only("แดง", "ดำ")                      # ขาว ไม่เคยใช้ -> ลบ
        self.assertEqual(set(self.variants(t, False)), {"แดง", "ดำ"})
        self.put_stock(v["ดำ"]["id"], 5)
        with self.assertRaisesRegex(UserError, "ยังมีสต๊อก"):
            only("แดง")
        self.put_stock(v["ดำ"]["id"], 0)
        only("แดง")                             # ดำ มีประวัติ -> เก็บเข้าคลัง
        self.assertEqual(set(self.variants(t)), {"แดง"})
        self.assertEqual(set(self.variants(t, False)), {"แดง", "ดำ"})
        only("แดง", "ดำ")                      # เอากลับมา ได้ตัวเดิม
        self.assertEqual(self.variants(t)["ดำ"]["id"], v["ดำ"]["id"])

    def test_guards(self):
        t = self.template(self.line("สี", "แดง", "ดำ"))
        p = self.variants(t)["แดง"]["id"]
        for vals in ({"list_price": 1}, {"name": "x"}):
            with self.assertRaises(UserError):
                self.save("product.product", vals, p)
        self.save("product.product", {"barcode": "885", "standard_price": 55}, p)
        with self.assertRaises(UserError):
            self.call("product.product", "unlink", ids=[p])
        with self.assertRaises(UserError):
            self.call("product.attribute.value", "unlink", ids=[self.attr["สี"][1]["แดง"]])
        with self.assertRaises(UserError):
            self.template(self.line("สี", "แดง"), self.line("สี", "ดำ"))
        with self.assertRaises(UserError):
            self.template([0, 0, {"attribute_id": self.attr["สี"][0], "value_ids": [self.attr["ขนาด"][1]["M"]]}])
        with self.assertRaises(UserError):
            self.template([0, 0, {"attribute_id": self.attr["สี"][0], "value_ids": []}])
        big = [self.save("product.attribute", {"name": f"a{i}", "value_ids": [[0, 0, {"name": str(n)}] for n in range(9)]}) for i in range(3)]
        lines = [[0, 0, {"attribute_id": a, "value_ids": [v["id"] for v in self.get("product.attribute", a)["value_ids"]]}] for a in big]
        with self.assertRaisesRegex(UserError, "729"):
            self.template(*lines)

    def test_rename_copy_delete_and_direct_line(self):
        t = self.template(self.line("สี", "แดง", "ดำ"))
        self.save("product.attribute.value", {"name": "แดงเลือดหมู"}, self.attr["สี"][1]["แดง"])
        self.assertIn("เสื้อ (แดงเลือดหมู)", [p["variant_name"] for p in self.variants(t).values()])
        c = self.call("product.template", "copy", ids=[t])
        self.assertEqual(len(self.variants(c)), 2)
        lid = self.get("product.template", c)["line_ids"][0]["id"]
        self.save("product.template.line", {"value_ids": [self.attr["สี"][1]["ขาว"]]}, lid)
        self.assertEqual(set(self.variants(c)), {"ขาว"})
        self.call("product.template", "unlink", ids=[c])
        self.assertEqual(self.call("product.product", "search_read", domain=[["template_id", "=", c]])["total"], 0)

    def test_convert_existing_product(self):
        self.stock(5)
        t = self.act("product.product", self.prod, "action_make_template")["id"]
        self.save("product.template", {"line_ids": [self.line("สี", "แดง")]}, t)
        l = self.get("product.template", t)["line_ids"][0]["id"]
        self.save("product.template", {"line_ids": [[1, l, {"value_ids": [self.attr["สี"][1][x] for x in ("แดง", "ดำ")]}]]}, t)
        v = self.variants(t)
        self.assertEqual((v["แดง"]["id"], v["แดง"]["qty_on_hand"], v["ดำ"]["qty_on_hand"]), (self.prod, 5, 0))

    def test_stock_is_per_variant(self):
        t = self.template(self.line("สี", "แดง", "ดำ"))
        v = self.variants(t)
        self.put_stock(v["แดง"]["id"], 3)
        self.prod = v["ดำ"]["id"]
        so = self.order(qty=1)
        self.act("sale.order", so, "action_confirm")
        self.assertEqual(self.pickings("sale_id", so)[0]["state"], "waiting")
        self.assertEqual(self.get("product.template", t)["qty_on_hand"], 3)


class TestOrm(Base):
    def test_recompute_on_line_delete_and_copy(self):
        so = self.order()
        lid = self.get("sale.order", so)["line_ids"][0]["id"]
        copy = self.call("sale.order", "copy", ids=[so])
        self.assertEqual(self.get("sale.order", copy)["amount_total"], 535)
        self.save("sale.order", {"line_ids": [[2, lid]]}, so)
        self.assertEqual(self.get("sale.order", so)["amount_total"], 0)
        with self.assertRaises(UserError):      # แก้บรรทัดของเอกสารอื่นผ่านใบนี้ไม่ได้
            other = self.get("sale.order", copy)["line_ids"][0]["id"]
            self.save("sale.order", {"line_ids": [[1, other, {"quantity": 9}]]}, so)

    def test_domain(self):
        s = lambda d, m="res.partner": self.call(m, "search_read", domain=d)["total"]
        self.assertEqual(s(["|", ["name", "ilike", "ลูกค้า"], ["name", "ilike", "ผู้ขาย"]]), 2)
        self.assertEqual(s([["name", "ilike", "%"]]), 0)
        self.order()
        self.assertEqual(s([["partner_id.name", "ilike", "ก"]], "sale.order"), 1)
        for bad in ([["nope", "=", 1]], [["name", "; DROP", 1]], [["password", "ilike", "a"]]):
            with self.assertRaises(UserError):
                s(bad, "res.users")
        with self.assertRaises(UserError):
            self.call("res.partner", "search_read", order="id; DROP TABLE res_partner")

    def test_many2many(self):
        a, b = (self.save("crm.tag", {"name": n}) for n in "ab")
        l = self.save("crm.lead", {"name": "x", "tag_ids": [a, b]})
        self.assertEqual(self.get("crm.lead", l)["tag_ids"], [[a, "a"], [b, "b"]])
        s = lambda d: self.call("crm.lead", "search_read", domain=d)["total"]
        self.assertEqual((s([["tag_ids", "ilike", "a"]]), s([["tag_ids", "in", [b]]])), (1, 1))
        c = self.call("crm.lead", "copy", ids=[l])
        self.save("crm.lead", {"tag_ids": [b]}, l)
        self.assertEqual(s([["tag_ids", "=", a]]), 1)
        self.call("crm.tag", "unlink", ids=[a])
        self.assertEqual(self.get("crm.lead", c)["tag_ids"], [[b, "b"]])

    def test_unique_and_restrict(self):
        with self.assertRaisesRegex(UserError, "ซ้ำ"):
            self.save("product.product", {"name": "x", "code": "T-9"})
        self.order()
        with self.assertRaisesRegex(UserError, "อ้างถึง"):
            self.call("res.partner", "unlink", ids=[self.cust])

    def test_data_survives_restart(self):
        so = self.order()
        self.app.conn.close()
        self.app = App(self.path, demo=True)    # ลืมปิด demo ก็ต้องไม่ใส่ข้อมูลตัวอย่างทับ
        self.assertEqual(self.get("sale.order", so)["amount_total"], 535)
        self.assertEqual(self.call("res.users", "search_read")["total"], 1)


class TestSecurity(Base):
    def test_groups(self):
        u = self.user("seller", grp_sales=True)
        self.save("crm.lead", {"name": "ดีล"}, uid=u)
        for model, vals in (("purchase.order", {}), ("account.move", {}), ("res.users", {"name": "x"})):
            with self.assertRaises(AccessError):
                self.save(model, vals, uid=u)
        with self.assertRaises(AccessError):
            self.save("res.users", {"grp_admin": True}, u, uid=u)
        with self.assertRaises(AccessError):
            self.call("account.report", "get", uid=u, kind="pnl", start="2026-01-01", end="2026-12-31")
        # ยืนยันขายได้ แม้ไม่มีสิทธิ์สร้างใบส่งของเอง
        so = self.order()
        self.act("sale.order", so, "action_confirm", uid=u)
        self.assertEqual(len(self.pickings("sale_id", so)), 1)

    def test_protected_fields_and_methods(self):
        so = self.order()
        for vals in ({"state": "confirmed"}, {"amount_total": 1}, {"name": "X"}):
            with self.assertRaises(UserError):
                self.save("sale.order", vals, so)
        for m in ("write", "sudo", "message_post", "_check", "create", "next"):
            with self.assertRaises(UserError):
                self.call("sale.order", m, ids=[so])
        self.assertNotIn("password", self.call("res.users", "search_read", fields=["login", "password"])["records"][0])

    def test_leave_rule(self):
        a, b = self.user("aaa"), self.user("bbb")
        e = self.save("hr.employee", {"name": "เอ", "user_id": a})
        self.save("hr.employee", {"name": "บี", "user_id": b})
        l = self.call("hr.leave", "save", uid=a, vals={"employee_id": e, "date_from": "2026-06-01", "date_to": "2026-06-07"})
        self.assertEqual(self.get("hr.leave", l)["days"], 5)
        self.assertEqual(self.call("hr.leave", "search_read", uid=b)["total"], 0)
        with self.assertRaises(AccessError):
            self.call("hr.leave", "form_read", uid=b, ids=[l])
        with self.assertRaises(AccessError):    # ลาแทนคนอื่นไม่ได้
            self.save("hr.leave", {"employee_id": e, "date_from": "2026-07-01", "date_to": "2026-07-01"}, uid=b)
        self.act("hr.leave", l, "action_submit", uid=a)
        with self.assertRaises(UserError):
            self.act("hr.leave", l, "action_approve", uid=a)
        self.act("hr.leave", l, "action_approve")

    def test_last_admin(self):
        with self.assertRaises(UserError):
            self.save("res.users", {"grp_admin": False}, 1)


class TestHttp(Base):
    demo = True

    def setUp(self):
        super().setUp()
        self.srv = serve(self.app, port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, path, body=None, cookie="", **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port)
        h = {"Content-Type": "application/json", "Cookie": cookie, **headers}
        c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def test_http(self):
        self.assertEqual(self.req("/api/session", {})[0].status, 401)
        self.assertEqual(self.req("/api/login", {"login": "admin", "password": "no"})[0].status, 400)
        r, _ = self.req("/api/login", {"login": "admin", "password": "admin"})
        ck = r.getheader("Set-Cookie").split(";")[0]
        self.assertIn("HttpOnly", r.getheader("Set-Cookie"))
        r, d = self.req("/api/session", {}, ck)
        self.assertEqual(r.status, 200)
        info = json.loads(d)["result"]
        # ทุกหน้าที่ประกาศไว้ต้องเปิดได้ และทุกชื่อฟิลด์ใน view ต้องมีจริง
        for name, m in info["models"].items():
            v, f = m["views"], m["fields"]
            names = lambda xs: [x[0] if isinstance(x, list) else x for x in xs]
            used = v.get("list", []) + v.get("search", []) + [g.split(":")[0] for g in v.get("groupby", [])]
            form = v.get("form", {})
            for c in form.get("cols", []):
                used += names(c)
            for t in form.get("tabs", []):
                used += names(t.get("fields", []))
                if "field" in t:
                    used.append(t["field"])
                    child = info["models"][f[t["field"]]["comodel"]]["fields"]
                    self.assertFalse(set(names(t["cols"])) - set(child), (name, t["label"]))
            self.assertFalse(set(used) - set(f), name)
            for b in form.get("buttons", []) + form.get("smart", []):
                self.assertTrue(hasattr(self.app.reg.models[name], b["name"]), (name, b["name"]))
            for d_ in [x[1] for x in v.get("filters", [])] + [[]]:
                r, d = self.req("/api/call", {"model": name, "method": "search_read", "args": {"domain": d_, "fields": v.get("list")}}, ck)
                self.assertEqual(r.status, 200, (name, d_, d))
            if m["can"]["c"] and form:
                r, d = self.req("/api/call", {"model": name, "method": "default_get"}, ck)
                self.assertEqual(r.status, 200, (name, d))
        self.assertEqual(self.req("/api/logout", {}, ck)[0].status, 200)
        self.assertEqual(self.req("/api/session", {}, ck)[0].status, 401)

    def test_http_hardening(self):
        self.assertEqual(self.req("/")[0].status, 200)
        for p in ("/../run.py", "/..%2frun.py", "/../data/erp.db"):
            self.assertEqual(self.req(p)[0].status, 404)
        self.assertEqual(self.req("/", Host="evil.example")[0].status, 403)
        r, _ = self.req("/api/login", {"login": "admin", "password": "admin"}, **{"Content-Type": "text/plain"})
        self.assertEqual(r.status, 403)
        for _ in range(5):
            self.req("/api/login", {"login": "admin", "password": "bad"})
        self.assertEqual(self.req("/api/login", {"login": "admin", "password": "admin"})[0].status, 400)

    def test_demo_books_balance(self):
        self.balanced()


if __name__ == "__main__":
    unittest.main()
