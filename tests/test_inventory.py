"""สินค้า คลัง ล็อต/ซีเรียล การผลิต เติมสินค้า และสินค้าหลายแบบ (ตัวเลขที่คาดไว้คิดด้วยมือ)"""
import datetime
import unittest

from test_erp import Base
from erp.orm import AccessError, UserError

DAY = lambda n: (datetime.date.today() + datetime.timedelta(days=n)).isoformat()


class Inv(Base):
    def product(self, name, **kw):
        return self.save("product.product", {"name": name, "standard_price": 10, **kw})

    def loc(self, usage="internal", role=None):
        return self.call("stock.location", "search_read", order="id", fields=["name"],
                         domain=[["usage", "=", usage], ["role", "=", role]])["records"][0]["id"]

    def count(self, pid, qty, lot=None, loc=None):
        v = {"product_id": pid, "counted": qty, **({"lot_name": lot} if lot else {}), **({"location_id": loc} if loc else {})}
        a = self.save("stock.adjustment", v)
        self.act("stock.adjustment", a, "action_apply")
        return a

    def p(self, pid=None):
        return self.get("product.product", pid or self.prod)

    def order_of(self, model, *lines, confirm=True, **kw):
        """lines = (สินค้า, จำนวน, ราคา)"""
        o = self.save(model, {"partner_id": self.cust if model == "sale.order" else self.vend, **kw, "line_ids": [
            [0, 0, {"product_id": p, "name": "x", "quantity": q, "price_unit": c}] for p, q, c in lines]})
        if confirm:
            self.act(model, o, "action_confirm")
        return o

    def so(self, *lines, **kw):
        return self.order_of("sale.order", *((*l, 100)[:3] for l in lines), **kw)

    def po(self, *lines, **kw):
        return self.order_of("purchase.order", *((*l, 10)[:3] for l in lines), **kw)

    def picks(self, oid, field="sale_id"):
        return [r["id"] for r in self.pickings(field, oid)]

    def pk(self, i):
        return self.get("stock.picking", i)

    def st(self, i):
        d = self.pk(i)
        return d["state"], [m["reserved"] for m in d["move_ids"]]

    def done(self, i, qty=None, lots=None):
        """qty = จำนวนที่ทำจริงทีละบรรทัด, lots = [(สินค้า, เลข, จำนวน, วันหมดอายุ)]"""
        vals = {}
        if qty is not None:
            vals["move_ids"] = [[1, m["id"], {"qty_done": q}] for m, q in zip(self.pk(i)["move_ids"], qty)]
        if lots:
            vals["lot_ids"] = [[0, 0, {"product_id": l[0], "lot_name": l[1], "qty": l[2], "expiry": (*l, None)[3]}] for l in lots]
        if vals:
            self.save("stock.picking", vals, i)
        self.act("stock.picking", i, "action_done")

    def receive(self, pid, *lots, price=10):
        """ซื้อและรับเข้าตามล็อต (เลข, จำนวน, วันหมดอายุ)"""
        o = self.po((pid, sum(l[1] for l in lots), price))
        i = self.picks(o, "purchase_id")[0]
        self.done(i, lots=[(pid, *l) for l in lots])
        return i

    def lots(self, pid):
        """{เลข: คงเหลือ} และยืนยันว่ารวมทุกล็อตเท่ากับยอดสินค้าเสมอ"""
        rs = self.call("stock.lot", "search_read", domain=[["product_id", "=", pid]], fields=["name", "qty"])["records"]
        self.assertAlmostEqual(sum(r["qty"] for r in rs), self.p(pid)["qty_on_hand"], 4, "ผลรวมล็อตไม่เท่ากับยอดสินค้า")
        return {r["name"]: r["qty"] for r in rs}

    def used(self, i):
        return sorted((l["lot_name"], l["qty"]) for l in self.pk(i)["lot_ids"])

    def moves(self, *dom):
        return self.call("stock.move", "search_read", domain=list(dom), order="id",
                         fields=["product_id", "quantity", "qty_done", "state", "unit_cost", "note", "create_date_text"])["records"]

    def company2(self):
        return self.save("res.company", {"name": "บริษัทสอง"})

    def switch(self, c, uid=1):
        self.call("res.users", "switch_company", uid=uid, company_id=c)

    def bad(self, regex, fn, *a, exc=UserError, **kw):
        with self.assertRaisesRegex(exc, regex):
            fn(*a, **kw)


class TestProduct(Inv):
    def test_display_price_unique(self):
        self.assertEqual(self.p()["display_name"], "[T-9] โต๊ะ")
        self.assertEqual(self.p(self.product("ไม่มีรหัส"))["display_name"], "ไม่มีรหัส")
        for f in ("list_price", "standard_price"):
            self.bad("ติดลบ", self.product, "x", **{f: -1})
        self.save("product.product", {"barcode": "885"}, self.prod)
        self.bad("ซ้ำ", self.product, "x", barcode="885")
        self.assertEqual([r[0] for r in self.call("product.product", "name_search", term="885")], [self.prod])
        c = self.call("product.product", "copy", ids=[self.prod])
        self.assertEqual((self.p(c)["code"], self.p(c)["barcode"], self.p(c)["list_price"]), ("", "", 100))
        self.bad("ซ้ำ", self.save, "uom.uom", {"name": "ชิ้น"})
        self.bad("ซ้ำ", lambda: [self.save("product.category", {"name": "ก"}) for _ in "12"])

    def test_type_and_tracking_guards(self):
        s = self.product("บริการ", type="service")
        self.assertEqual((self.p(s)["qty_on_hand"], self.p(s)["qty_forecast"]), (0, 0))
        self.bad("บริการติดตามล็อตไม่ได้", self.save, "product.product", {"tracking": "lot"}, s)
        self.save("product.product", {"tracking": "lot"}, self.prod)
        self.save("product.product", {"tracking": "none"}, self.prod)
        self.stock(1)
        self.save("product.product", {"tracking": "none", "name": "โต๊ะใหม่"}, self.prod)      # ค่าเดิม ไม่ถือว่าเปลี่ยน
        self.bad("เปลี่ยนวิธีติดตามไม่ได้", self.save, "product.product", {"tracking": "lot"}, self.prod)
        self.bad("เปลี่ยนเป็นบริการไม่ได้", self.save, "product.product", {"type": "service"}, self.prod)
        self.bad("อ้างถึง", self.call, "product.product", "unlink", ids=[self.prod])

    def test_views_are_consistent(self):
        info = self.app.run(1, self.app.session_info)["models"]
        self.assertEqual(info["product.product"]["views"]["list"][:3], ["code", "name", "value_ids"])
        cols = [c for col in info["product.product"]["views"]["form"]["cols"] for c in col]
        for f in ("tracking", "min_qty", "max_qty", "supplier_id"):
            self.assertIn(f, cols)
        self.assertEqual(self.act("product.product", self.prod, "view_moves")["domain"], [["product_id", "=", self.prod]])


class TestStock(Inv):
    def test_adjustment(self):
        a = self.count(self.prod, 10)
        d = self.get("stock.adjustment", a)
        self.assertEqual((d["diff"], d["state"], d["display_name"]), (10, "done", "นับสต๊อก โต๊ะ"))
        self.assertEqual(self.get("stock.adjustment", self.count(self.prod, 7.5))["diff"], -2.5)
        self.assertEqual(self.p()["qty_on_hand"], 7.5)
        n = len(self.moves())
        self.assertEqual(self.get("stock.adjustment", self.count(self.prod, 7.5))["diff"], 0)
        self.assertEqual(len(self.moves()), n)         # ไม่ต่างก็ไม่มีความเคลื่อนไหว
        self.assertEqual([(m["qty_done"], m["unit_cost"], len(m["create_date_text"])) for m in self.moves()], [(10, 60, 16), (2.5, 60, 16)])
        self.bad("ปรับยอดไปแล้ว", self.act, "stock.adjustment", a, "action_apply")
        self.bad("ปรับยอดแล้ว", self.save, "stock.adjustment", {"counted": 1}, a)
        for vals in ({"counted": -1}, {"location_id": self.loc("customer")}, {"product_id": self.product("ส", type="service")}):
            self.bad("ไม่ติดลบ", self.save, "stock.adjustment", {"product_id": self.prod, "counted": 1, **vals})
        self.bad("ปรับยอดแล้ว", self.call, "stock.adjustment", "unlink", ids=[a])
        # โค้ดภายในที่ไม่ผ่านชั้น RPC ก็ลบไม่ได้
        self.bad("ลบรายการที่ปรับยอดแล้วไม่ได้", self.app.run, 1, lambda env: env["stock.adjustment"].browse(a).unlink())
        draft = self.save("stock.adjustment", {"product_id": self.prod, "counted": 1})
        self.call("stock.adjustment", "unlink", ids=[draft])
        self.assertEqual(self.call("stock.adjustment", "search_read")["total"], 3)

    def test_adjustment_per_location(self):
        show = self.save("stock.location", {"name": "โชว์รูม"})
        self.count(self.prod, 10)
        self.count(self.prod, 4, loc=show)
        self.assertEqual(self.p()["qty_on_hand"], 14)
        self.count(self.prod, 1, loc=show)
        self.assertEqual(self.p()["qty_on_hand"], 11)

    def test_internal_transfer_and_checks(self):
        show, main = self.save("stock.location", {"name": "โชว์รูม"}), self.loc()
        self.stock(10)
        new = lambda **kw: self.save("stock.picking", {"location_id": main, "location_dest_id": show,
                                                       "move_ids": [[0, 0, {"product_id": self.prod, "quantity": 4}]], **kw})
        self.bad("ต้องต่างกัน", new, location_dest_id=main)
        self.bad("ไม่ตรงกับประเภท", new, location_dest_id=self.loc("customer"))
        self.bad("ไม่ตรงกับประเภท", new, kind="in")
        i = new()
        self.assertEqual((self.pk(i)["state"], self.pk(i)["display_name"]), ("draft", f"ใบร่าง #{i}"))
        for a in ("action_done", "action_assign", "action_unreserve", "action_return"):
            with self.assertRaises(UserError):
                self.act("stock.picking", i, a)
        self.act("stock.picking", i, "action_confirm")
        self.assertRegex(self.pk(i)["display_name"], r"^WH/INT/\d+$")
        self.bad("เฉพาะใบร่าง", self.act, "stock.picking", i, "action_confirm")
        self.assertEqual(self.st(i), ("ready", [4]))
        self.done(i)
        self.assertEqual(self.p()["qty_on_hand"], 10)
        j = new(location_id=show, location_dest_id=main, move_ids=[[0, 0, {"product_id": self.prod, "quantity": 9}]])
        self.act("stock.picking", j, "action_confirm")
        self.assertEqual(self.st(j), ("ready", [4]))   # โชว์รูมมีแค่ที่โอนมา
        # เปลี่ยนคลังต้นทางของใบที่ยืนยันแล้ว ต้องจองใหม่จากคลังใหม่ (หลัก 6 ชิ้น)
        self.save("stock.picking", {"location_id": main, "location_dest_id": show}, j)
        self.assertEqual(self.st(j), ("ready", [6]))
        self.bad("ยกเลิกแทน", self.call, "stock.picking", "unlink", ids=[j])
        self.bad("คืนได้เฉพาะ", self.act, "stock.picking", i, "action_return")
        self.bad("ไม่ได้", self.act, "stock.picking", i, "action_cancel")
        self.bad("เสร็จหรือยกเลิก", self.save, "stock.picking", {"date": DAY(1)}, i)
        d = new()
        self.call("stock.picking", "unlink", ids=[d])
        self.assertEqual(self.moves(["picking_id", "=", d]), [])
        empty = new(move_ids=[])
        self.bad("กรุณาเพิ่มสินค้า", self.act, "stock.picking", empty, "action_confirm")

    def test_default_get(self):
        for kind, src, dst in (("in", "supplier", "internal"), ("out", "internal", "customer")):
            v = self.call("stock.picking", "default_get", defaults={"kind": kind})
            self.assertEqual((v["location_id"][0], v["location_dest_id"][0]), (self.loc(src), self.loc(dst)))
        v = self.call("stock.picking", "default_get")
        self.assertEqual((v["kind"], v["location_id"][0]), ("internal", self.loc()))
        self.assertNotIn("location_dest_id", v)

    def test_move_quantity_guards(self):
        i = self.picks(self.so((self.prod, 5)))[0]
        m = self.pk(i)["move_ids"][0]["id"]
        for vals in ({"quantity": 0}, {"quantity": -1}, {"qty_done": -1}):
            self.bad("มากกว่า 0", self.save, "stock.picking", {"move_ids": [[1, m, vals]]}, i)
        self.bad("บริการไม่มีสต๊อก", self.save, "stock.picking",
                 {"move_ids": [[0, 0, {"product_id": self.product("ส", type="service")}]]}, i)
        self.bad("ใบสั่งขายไม่ได้", self.save, "stock.picking", {"move_ids": [[1, m, {"product_id": self.product("อื่น")}]]}, i)
        for vals in ({"reserved": 5}, {"state": "done"}, {"location_id": 1}, {"unit_cost": 1}):
            self.bad("โดยตรงไม่ได้", self.save, "stock.move", vals, m)

    def test_edit_confirmed_picking_reserves_again(self):
        self.stock(10)
        i = self.picks(self.so((self.prod, 5)))[0]
        m = self.pk(i)["move_ids"][0]["id"]
        self.save("stock.move", {"quantity": 8}, m)
        self.assertEqual(self.st(i), ("ready", [8]))
        self.save("stock.picking", {"move_ids": [[0, 0, {"product_id": self.prod, "quantity": 5}]]}, i)
        self.assertEqual(self.st(i), ("ready", [8, 2]))     # สองบรรทัดสินค้าเดียวกันจองรวมกันไม่เกินที่มี
        self.assertEqual((self.p()["qty_reserved"], self.p()["qty_forecast"]), (10, -3))
        self.done(i)
        self.assertEqual(self.p()["qty_on_hand"], 0)
        back = self.call("stock.picking", "search_read", domain=[["state", "=", "waiting"]], fields=["move_ids"])["records"]
        self.assertEqual([m["quantity"] for m in self.pk(back[0]["id"])["move_ids"]], [3])

    def test_over_reserved_after_count_down(self):
        self.stock(10)
        i = self.picks(self.so((self.prod, 8)))[0]
        self.stock(5)       # ของหาย: ที่จองไว้มากกว่าที่มี
        self.done(i)        # ส่งเท่าที่มีจริง
        self.assertEqual((self.p()["qty_on_hand"], self.pk(i)["move_ids"][0]["qty_done"]), (0, 5))

    def test_unreserve_and_wait(self):
        self.stock(5)
        i = self.picks(self.so((self.prod, 5)))[0]
        self.save("stock.picking", {"move_ids": [[1, self.pk(i)["move_ids"][0]["id"], {"qty_done": 2}]]}, i)
        self.act("stock.picking", i, "action_unreserve")
        self.assertEqual(self.st(i), ("waiting", [0]))
        self.assertEqual(self.pk(i)["move_ids"][0]["qty_done"], 0)
        self.bad("ไม่มีการจอง", self.act, "stock.picking", i, "action_unreserve")
        po = self.picks(self.po((self.prod, 1)), "purchase_id")[0]
        self.assertEqual(self.pk(po)["state"], "ready")
        self.bad("ไม่มีการจอง", self.act, "stock.picking", po, "action_unreserve")
        self.act("stock.picking", i, "action_assign")
        self.assertEqual(self.st(i), ("ready", [5]))

    def test_arrival_reserves_by_date(self):
        late = self.picks(self.so((self.prod, 4), commitment_date=DAY(9)))[0]
        soon = self.picks(self.so((self.prod, 4), commitment_date=DAY(1)))[0]
        self.done(self.picks(self.po((self.prod, 6)), "purchase_id")[0])
        self.assertEqual((self.st(soon), self.st(late)), (("ready", [4]), ("ready", [2])))

    def test_partial_over_two_lines(self):
        b = self.product("เก้าอี้")
        self.stock(5)
        self.count(b, 5)
        so = self.so((self.prod, 5), (b, 5))
        i = self.picks(so)[0]
        self.done(i, [5, 0])        # บรรทัดที่ไม่ส่งยกไปใบใหม่ทั้งบรรทัด
        ps = [self.pk(x) for x in self.picks(so)]
        self.assertEqual([[(m["product_id"][0], m["quantity"], m["qty_done"]) for m in p["move_ids"]] for p in ps],
                         [[(self.prod, 5, 5)], [(b, 5, 0)]])
        self.assertEqual([p["state"] for p in ps], ["done", "ready"])
        self.assertEqual([l["qty_delivered"] for l in self.get("sale.order", so)["line_ids"]], [5, 0])

    def test_return_delivery(self):
        self.stock(5)
        so = self.so((self.prod, 5))
        i = self.picks(so)[0]
        self.done(i)
        r = self.act("stock.picking", i, "action_return")["id"]
        d = self.pk(r)
        self.assertEqual((d["kind"], d["state"], d["origin"], d["sale_id"][0]), ("in", "draft", f"คืนจาก {self.pk(i)['name']}", so))
        self.save("stock.picking", {"move_ids": [[1, d["move_ids"][0]["id"], {"quantity": 2}]]}, r)
        self.act("stock.picking", r, "action_confirm")
        self.done(r)
        self.assertEqual((self.p()["qty_on_hand"], self.p()["standard_price"]), (2, 60))
        self.assertEqual(self.get("sale.order", so)["line_ids"][0]["qty_delivered"], 3)

    def test_average_cost(self):
        self.stock(10)                                   # 10 @ 60
        self.done(self.picks(self.po((self.prod, 30, 80)), "purchase_id")[0], [10])
        self.assertEqual(self.p()["standard_price"], 70)       # (600+800)/20 ใช้จำนวนที่รับจริง
        self.assertEqual(self.moves()[-2]["unit_cost"], 80)

    def test_average_cost_two_lines_same_product(self):
        a = self.product("ก", standard_price=0)
        self.done(self.picks(self.po((a, 10, 100), (a, 10, 200)), "purchase_id")[0])
        self.assertEqual(self.p(a)["qty_on_hand"], 20)
        self.assertEqual(self.p(a)["standard_price"], 150)     # (10*100 + 10*200) / 20

    def test_packages(self):
        self.stock(5)
        i = self.picks(self.so((self.prod, 5)))[0]
        self.save("stock.picking", {"package_ids": [[0, 0, {"weight": 2.5, "carrier": "ปณ."}], [0, 0, {"weight": 0}]]}, i)
        ks = self.pk(i)["package_ids"]
        self.assertEqual(len({k["name"] for k in ks if k["name"]}), 2)
        self.bad("ติดลบ", self.save, "stock.package", {"weight": -1}, ks[0]["id"])
        self.bad("โดยตรงไม่ได้", self.save, "stock.package", {"name": "X"}, ks[0]["id"])
        self.done(i, [3])
        self.assertEqual([len(self.pk(x)["package_ids"]) for x in self.picks(self.pk(i)["sale_id"][0])], [2, 0])
        self.bad("เสร็จหรือยกเลิก", self.save, "stock.package", {"weight": 9}, ks[0]["id"])
        self.bad("เสร็จหรือยกเลิก", self.call, "stock.package", "unlink", ids=[ks[0]["id"]])

    def test_company_scope(self):
        self.stock(10)
        so = self.so((self.prod, 4))
        i, main = self.picks(so)[0], self.loc()
        self.switch(self.company2())
        d = self.p()
        self.assertEqual((d["qty_on_hand"], d["qty_reserved"], d["qty_forecast"]), (0, 0, 0))
        self.assertNotEqual(self.loc(), main)
        self.assertEqual({r["name"] for r in self.call("stock.location", "search_read", fields=["name"])["records"]},
                         {"คลังหลัก", "ลูกค้า", "ผู้ขาย", "ปรับยอด", "การผลิต"})
        self.stock(3)
        self.assertEqual(self.p()["qty_on_hand"], 3)
        self.bad("ไม่มีสิทธิ์", self.act, "stock.picking", i, "action_done", exc=AccessError)
        self.bad("บริษัทอื่น", self.save, "stock.adjustment", {"product_id": self.prod, "counted": 1, "location_id": main})
        self.switch(1)
        d = self.p()
        self.assertEqual((d["qty_on_hand"], d["qty_reserved"], d["qty_forecast"]), (10, 4, 6))

    def test_groups(self):
        self.stock(5)
        i = self.picks(self.so((self.prod, 5)))[0]
        s, w = self.user("seller", grp_sales=True), self.user("keeper", grp_stock=True)
        self.assertEqual(self.call("stock.picking", "form_read", uid=s, ids=[i])["_locked"], "ดูได้อย่างเดียว")
        self.bad("ไม่มีสิทธิ์", self.act, "stock.picking", i, "action_done", uid=s, exc=AccessError)
        self.bad("ไม่มีสิทธิ์", self.save, "stock.adjustment", {"product_id": self.prod, "counted": 99}, uid=s, exc=AccessError)
        self.bad("ไม่มีสิทธิ์", self.save, "stock.lot", {"name": "x", "product_id": self.prod}, uid=s, exc=AccessError)
        self.act("stock.picking", i, "action_done", uid=w)
        self.assertEqual(self.p()["qty_on_hand"], 0)

    def test_done_moves_locked_via_picking(self):
        self.stock(5)
        i = self.picks(self.so((self.prod, 5)))[0]
        self.done(i)
        m = self.pk(i)["move_ids"][0]["id"]
        for vals in ({"qty_done": 1}, {"quantity": 1}):
            self.bad("เสร็จหรือยกเลิก", self.save, "stock.move", vals, m)
        self.bad("เสร็จหรือยกเลิก", self.call, "stock.move", "unlink", ids=[m])
        self.bad("เสร็จหรือยกเลิก", self.save, "stock.move", {"picking_id": i, "product_id": self.prod, "quantity": 5})

    def test_done_move_without_picking_is_immutable(self):
        """ความเคลื่อนไหวจากการนับสต๊อกเป็นประวัติ พนักงานคลังแก้ยอดย้อนหลังผ่าน RPC ไม่ได้"""
        self.stock(10)
        w, m = self.user("keeper", grp_stock=True), self.moves()[0]["id"]
        with self.subTest("write"):
            with self.assertRaises(UserError):
                self.save("stock.move", {"qty_done": 999}, m, uid=w)
        with self.subTest("unlink"):
            with self.assertRaises(UserError):
                self.call("stock.move", "unlink", uid=w, ids=[m])
        self.assertEqual(self.p()["qty_on_hand"], 10)

    def test_move_to_other_picking_follows_document(self):
        """ย้ายบรรทัดไปใบอื่น ต้นทาง ปลายทาง และสถานะต้องเป็นของใบใหม่"""
        self.stock(5)
        show = self.save("stock.location", {"name": "โชว์รูม"})
        new = lambda dst, kind: self.save("stock.picking", {"kind": kind, "location_id": self.loc(), "location_dest_id": dst,
                                                            "move_ids": [[0, 0, {"product_id": self.prod, "quantity": 5}]]})
        a, b = new(self.loc("customer"), "out"), new(show, "internal")
        self.act("stock.picking", a, "action_confirm")
        m = self.pk(a)["move_ids"][0]["id"]
        try:
            self.save("stock.move", {"picking_id": b}, m)
        except UserError:
            return          # ห้ามย้ายเลยก็ถูกต้อง
        r = self.call("stock.move", "form_read", ids=[m])
        self.assertEqual((r["location_dest_id"][0], r["state"]), (show, "draft"))


    def test_move_cannot_leave_its_picking(self):
        """ถอดบรรทัดออกจากใบแล้ว ต้องไม่เหลือการจองค้างที่ไม่มีใบให้ยกเลิก"""
        self.stock(5)
        i = self.picks(self.so((self.prod, 5)))[0]
        try:
            self.save("stock.move", {"picking_id": None}, self.pk(i)["move_ids"][0]["id"], uid=self.user("keeper", grp_stock=True))
        except UserError:
            return
        self.assertEqual(self.p()["qty_reserved"], 0)


class TestTwoSteps(Inv):
    def setUp(self):
        super().setUp()
        self.save("res.company", {"delivery_steps": "two", "receipt_steps": "two"}, 1)

    def test_delivery(self):
        self.stock(10)
        so = self.so((self.prod, 5))
        pick, ship = self.picks(so)
        self.assertEqual([(self.pk(i)["kind"], *self.st(i)) for i in (pick, ship)],
                         [("internal", "ready", [5]), ("out", "waiting", [0])])
        self.bad("ไม่มีสินค้าว่าง", self.act, "stock.picking", ship, "action_done")
        self.assertEqual(self.p()["qty_forecast"], 5)
        self.done(pick, [3])
        self.assertEqual(self.st(ship), ("ready", [3]))
        self.assertEqual(self.get("sale.order", so)["line_ids"][0]["qty_delivered"], 0)   # หยิบแล้วยังไม่ใช่ส่ง
        self.done(ship)
        self.assertEqual((self.p()["qty_on_hand"], self.p()["qty_forecast"]), (7, 5))
        rest_pick, rest_ship = self.picks(so)[2:]
        self.done(rest_pick)
        self.assertEqual(self.st(rest_ship), ("ready", [2]))
        self.done(rest_ship)
        self.assertEqual(self.get("sale.order", so)["line_ids"][0]["qty_delivered"], 5)
        self.assertEqual((self.p()["qty_on_hand"], self.p()["qty_reserved"]), (5, 0))
        # จุดพักสร้างครั้งเดียว
        so2 = self.so((self.prod, 1))
        self.assertEqual(self.pk(self.picks(so2)[0])["location_dest_id"], self.pk(pick)["location_dest_id"])

    def test_receipt(self):
        po = self.po((self.prod, 5, 80))
        so = self.so((self.prod, 2))
        outer, inner = self.picks(po, "purchase_id")
        self.assertEqual([(self.pk(i)["kind"], self.pk(i)["state"]) for i in (outer, inner)], [("in", "ready"), ("internal", "waiting")])
        self.done(outer, [2])
        self.assertEqual(self.get("purchase.order", po)["line_ids"][0]["qty_received"], 2)
        self.assertEqual(self.p()["standard_price"], 80)
        self.assertEqual(self.st(inner), ("ready", [2]))
        self.assertEqual(self.st(self.picks(so)[0])[0], "waiting")      # ยังอยู่จุดรับของ หยิบส่งไม่ได้
        self.done(inner)
        self.assertEqual(self.st(self.picks(so)[0]), ("ready", [2]))
        self.assertEqual(self.p()["qty_on_hand"], 2)
        outer2 = [i for i in self.picks(po, "purchase_id") if self.pk(i)["kind"] == "in"][1]
        self.done(outer2)
        self.assertEqual((self.p()["qty_on_hand"], self.p()["qty_forecast"]), (5, 3))

    def test_cancel(self):
        self.stock(10)
        so, po = self.so((self.prod, 5)), self.po((self.prod, 3))
        for model, o, f in (("sale.order", so, "sale_id"), ("purchase.order", po, "purchase_id")):
            self.act(model, o, "action_cancel")
            self.assertEqual([self.pk(i)["state"] for i in self.picks(o, f)], ["cancel"] * 2)
        self.assertEqual((self.p()["qty_reserved"], self.p()["qty_forecast"]), (0, 10))
        so = self.so((self.prod, 5))
        self.done(self.picks(so)[0], [2])
        self.bad("ยกเลิกไม่ได้", self.act, "sale.order", so, "action_cancel")

    def test_lots(self):
        a = self.product("นม", tracking="lot")
        outer, inner = self.picks(self.po((a, 5)), "purchase_id")
        self.done(outer, lots=[(a, "A", 3, DAY(30)), (a, "B", 2, DAY(10))])
        self.done(inner)
        self.assertEqual(self.used(inner), [("A", 3), ("B", 2)])
        pick, ship = self.picks(self.so((a, 4)))
        self.done(pick)
        self.done(ship)
        self.assertEqual(self.used(ship), [("A", 2), ("B", 2)])       # B หมดอายุก่อน
        self.assertEqual(self.lots(a), {"A": 1, "B": 0})

    def test_expired_lot_not_picked_for_customer(self):
        """หยิบสองขั้นเพื่อส่งลูกค้า ก็ต้องไม่หยิบล็อตหมดอายุ ไม่งั้นขั้นส่งติด"""
        a = self.product("นม", tracking="lot")
        self.count(a, 5, "OLD")
        self.count(a, 5, "NEW")
        old = self.call("stock.lot", "name_search", term="OLD")[0][0]
        self.save("stock.lot", {"expiry": DAY(-1)}, old)
        pick, ship = self.picks(self.so((a, 5)))
        self.done(pick)
        self.assertEqual(self.used(pick), [("NEW", 5)])
        self.done(ship)
        self.assertEqual(self.lots(a), {"OLD": 5, "NEW": 0})


class TestLots(Inv):
    def setUp(self):
        super().setUp()
        self.milk = self.product("นม", tracking="lot")
        self.phone = self.product("มือถือ", tracking="serial")

    def test_receipt_needs_lots(self):
        i = self.picks(self.po((self.milk, 5)), "purchase_id")[0]
        self.assertTrue(self.pk(i)["has_tracking"])
        self.bad(r"ให้ครบ 5 \(ระบุแล้ว 0\)", self.act, "stock.picking", i, "action_done")
        self.bad(r"ให้ครบ 5 \(ระบุแล้ว 4\)", self.done, i, lots=[(self.milk, "A", 4)])
        lid = self.pk(i)["lot_ids"][0]["id"]
        self.save("stock.picking", {"lot_ids": [[1, lid, {"qty": 5, "lot_name": " "}]]}, i)
        self.bad("กรุณาระบุล็อต", self.act, "stock.picking", i, "action_done")
        self.assertEqual(self.pk(i)["state"], "ready")
        self.save("stock.move.lot", {"lot_name": "A", "expiry": DAY(5)}, lid)
        self.act("stock.picking", i, "action_done")
        self.assertEqual(self.lots(self.milk), {"A": 5})
        l = self.get("stock.lot", self.call("stock.lot", "name_search", term="A")[0][0])
        self.assertEqual((l["expiry"], [(t["picking_id"][0], t["qty"], t["done"], t["date"]) for t in l["trace_ids"]]),
                         (DAY(5), [(i, 5, True, DAY(0))]))
        self.bad("เสร็จหรือยกเลิก", self.save, "stock.move.lot", {"qty": 1}, lid)

    def test_lot_line_checks(self):
        i = self.picks(self.po((self.milk, 5), (self.phone, 1)), "purchase_id")[0]
        add = lambda **kw: self.save("stock.picking", {"lot_ids": [[0, 0, {"product_id": self.milk, "lot_name": "A", "qty": 5, **kw}]]}, i)
        self.bad("มากกว่า 0", add, qty=0)
        self.bad("ไม่ได้ติดตามล็อต", add, product_id=self.prod)
        other = self.save("stock.lot", {"name": "P1", "product_id": self.phone})
        self.bad("ของสินค้าอื่น", add, lot_id=other)
        self.bad("มีเลข P1 อยู่แล้ว", self.save, "stock.lot", {"name": "P1", "product_id": self.phone})
        self.save("stock.lot", {"name": "P1", "product_id": self.milk})        # คนละสินค้า เลขซ้ำได้
        self.bad("โดยตรงไม่ได้", self.save, "stock.lot", {"product_id": self.milk}, other)

    def test_serial_rules(self):
        i = self.picks(self.po((self.phone, 2)), "purchase_id")[0]
        self.bad("ต้องมีจำนวน 1", self.done, i, lots=[(self.phone, "S1", 2)])
        self.save("stock.picking", {"lot_ids": [[2, l["id"]] for l in self.pk(i)["lot_ids"]]}, i)
        self.bad("มีอยู่ในคลังแล้ว", self.done, i, lots=[(self.phone, "S1", 1), (self.phone, "S1", 1)])
        self.save("stock.picking", {"lot_ids": [[1, self.pk(i)["lot_ids"][1]["id"], {"lot_name": "S2"}]]}, i)
        self.done(i)
        self.assertEqual(self.lots(self.phone), {"S1": 1, "S2": 1})
        self.bad("มีอยู่ในคลังแล้ว", self.receive, self.phone, ("S1", 1))
        self.assertEqual(self.lots(self.phone), {"S1": 1, "S2": 1})
        out = self.picks(self.so((self.phone, 1)))[0]
        self.done(out, lots=[(self.phone, "S2", 1)])
        self.assertEqual(self.lots(self.phone), {"S1": 1, "S2": 0})
        # รับเครื่องเดิมกลับได้ แต่กลับซ้ำไม่ได้
        r = self.act("stock.picking", out, "action_return")["id"]
        self.act("stock.picking", r, "action_confirm")
        self.done(r)
        self.bad("ครบแล้ว", self.act, "stock.picking", out, "action_return")
        self.assertEqual(self.lots(self.phone), {"S1": 1, "S2": 1})

    def test_fefo_skips_expired(self):
        self.receive(self.milk, ("LATE", 5, DAY(30)), ("NONE", 5), ("SOON", 2, DAY(3)), ("DEAD", 4, DAY(-1)), ("TODAY", 1, DAY(0)))
        i = self.picks(self.so((self.milk, 9)))[0]
        self.done(i)
        self.assertEqual(self.used(i), [("LATE", 5), ("NONE", 1), ("SOON", 2), ("TODAY", 1)])
        self.assertEqual(self.lots(self.milk), {"LATE": 0, "NONE": 4, "SOON": 0, "DEAD": 4, "TODAY": 0})
        i = self.picks(self.so((self.milk, 6)))[0]
        self.bad(r"ให้ครบ 6 \(ระบุแล้ว 4\)", self.act, "stock.picking", i, "action_done")
        # คนเลือกเองได้
        self.done(i, lots=[(self.milk, "DEAD", 4), (self.milk, "NONE", 2)])
        self.assertEqual(self.lots(self.milk)["DEAD"], 0)

    def test_choose_lot_limits(self):
        self.receive(self.milk, ("A", 3), ("B", 3))
        i = self.picks(self.so((self.milk, 4)))[0]
        self.bad("ล็อต A ใน คลังหลัก มี 3 แต่ต้องใช้ 4", self.done, i, lots=[(self.milk, "A", 4)])
        lid = self.pk(i)["lot_ids"][0]["id"]
        self.save("stock.picking", {"lot_ids": [[1, lid, {"lot_name": "ZZ"}]]}, i)
        self.bad("ไม่พบล็อต ZZ", self.act, "stock.picking", i, "action_done")
        # ระบุล็อตเดียวกันสองบรรทัดก็เกินที่มีไม่ได้
        self.save("stock.picking", {"lot_ids": [[1, lid, {"lot_name": "A", "qty": 2}], [0, 0, {"product_id": self.milk, "lot_name": "A", "qty": 2}]]}, i)
        self.bad("มี 1 แต่ต้องใช้ 2", self.act, "stock.picking", i, "action_done")
        self.assertEqual(self.lots(self.milk), {"A": 3, "B": 3})

    def test_partial_and_return(self):
        self.receive(self.milk, ("A", 4, DAY(5)), ("B", 6, DAY(9)))
        so = self.so((self.milk, 8), (self.phone, 1))
        i = self.picks(so)[0]
        # ระบุล็อตของสินค้าที่ไม่ได้ส่งรอบนี้: ต้องไม่ค้างในใบ
        self.save("stock.picking", {"lot_ids": [[0, 0, {"product_id": self.phone, "lot_name": "X"}]]}, i)
        self.done(i, [5, 0])
        self.assertEqual(self.used(i), [("A", 4), ("B", 1)])
        back = self.picks(so)[1]
        self.assertEqual(self.pk(back)["lot_ids"], [])
        self.assertEqual([m["quantity"] for m in self.pk(back)["move_ids"]], [3, 1])
        self.done(back)
        self.assertEqual(self.used(back), [("B", 3)])
        self.assertEqual(self.lots(self.milk), {"A": 0, "B": 2})
        r = self.act("stock.picking", i, "action_return")["id"]
        self.assertEqual(sorted((l["lot_id"][1], l["qty"]) for l in self.pk(r)["lot_ids"]), [("A", 4), ("B", 1)])
        self.act("stock.picking", r, "action_confirm")
        self.done(r)
        self.assertEqual(self.lots(self.milk), {"A": 4, "B": 3})
        tr = self.get("stock.lot", self.call("stock.lot", "name_search", term="A")[0][0])["trace_ids"]
        self.assertEqual([(t["location_id"][1], t["location_dest_id"][1], t["qty"]) for t in tr],
                         [("ผู้ขาย", "คลังหลัก", 4), ("คลังหลัก", "ลูกค้า", 4), ("ลูกค้า", "คลังหลัก", 4)])

    def test_same_product_twice(self):
        i = self.picks(self.po((self.milk, 3), (self.milk, 4)), "purchase_id")[0]
        self.done(i, lots=[(self.milk, "A", 5), (self.milk, "B", 2)])
        self.assertEqual(self.lots(self.milk), {"A": 5, "B": 2})
        o = self.picks(self.so((self.milk, 1), (self.milk, 5)))[0]
        self.done(o)
        self.assertEqual(self.used(o), [("A", 5), ("B", 1)])
        self.assertEqual(self.lots(self.milk), {"A": 0, "B": 1})

    def test_counting(self):
        self.bad("กรุณาระบุล็อต", self.count, self.milk, 5)
        self.count(self.milk, 5, "A")
        self.count(self.milk, 3, "B")
        self.count(self.milk, 2, "A")       # นับเฉพาะล็อต A
        self.assertEqual(self.lots(self.milk), {"A": 2, "B": 3})
        self.bad("ต้องมีจำนวน 1", self.count, self.phone, 2, "S")
        self.count(self.phone, 2, "S1, S2")
        self.assertEqual(self.lots(self.phone), {"S1": 1, "S2": 1})
        self.count(self.phone, 0, "S1")
        self.assertEqual(self.lots(self.phone), {"S1": 0, "S2": 1})

    def test_recount_several_lots_is_idempotent(self):
        self.count(self.milk, 10, "A,B")
        self.count(self.milk, 10, "A,B")    # นับซ้ำได้เท่าเดิม ยอดต้องไม่เพิ่ม
        self.assertEqual(self.p(self.milk)["qty_on_hand"], 10)

    def test_company_scope(self):
        self.receive(self.milk, ("A", 4))
        self.switch(self.company2())
        self.assertEqual(self.lots(self.milk), {"A": 0})
        self.count(self.milk, 1, "A")
        self.assertEqual(self.lots(self.milk), {"A": 1})
        self.switch(1)
        self.assertEqual(self.lots(self.milk), {"A": 4})

    def test_lot_form_traces_documents_without_picking(self):
        """ล็อตที่มาจากการนับ (หรือผลิต/ขายหน้าร้าน) ต้องเปิดดูเส้นทางได้"""
        self.count(self.milk, 5, "A")
        l = self.get("stock.lot", self.call("stock.lot", "name_search", term="A")[0][0])
        self.assertEqual([(t["location_id"][1], t["location_dest_id"][1], t["qty"]) for t in l["trace_ids"]], [("ปรับยอด", "คลังหลัก", 5)])

    def test_done_lot_row_without_picking_is_immutable(self):
        """แถวล็อตจากการนับ/ผลิตไม่มีใบแม่ แต่ก็แก้ผ่าน RPC ไม่ได้ ไม่งั้นยอดล็อตไม่ตรงยอดสินค้า"""
        self.count(self.milk, 5, "A")
        w = self.user("keeper", grp_stock=True)
        r = self.app.conn.execute("SELECT id FROM stock_move_lot WHERE done=1").fetchone()[0]
        with self.subTest("write"):
            with self.assertRaises(UserError):
                self.save("stock.move.lot", {"qty": 50}, r, uid=w)
        with self.subTest("unlink"):
            with self.assertRaises(UserError):
                self.call("stock.move.lot", "unlink", uid=w, ids=[r])
        self.assertEqual(self.lots(self.milk), {"A": 5})


class TestMrp(Inv):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.product("ไม้", standard_price=10), self.product("ขา", standard_price=20)

    def bom(self, pid=None, lines=None, **kw):
        """สูตรมาตรฐาน: ได้ 2 ตัว ใช้ ไม้ 3 + ขา 1 + ค่าแรง 30 -> ตัวละ (30+20+30)/2 = 40"""
        return self.save("mrp.bom", {"product_id": pid or self.prod, "quantity": 2, "extra_cost": 30, "line_ids": [
            [0, 0, {"product_id": p, "quantity": q}] for p, q in (lines if lines is not None else [(self.a, 3), (self.b, 1)])], **kw})

    def mo(self, bom, qty, confirm=True, **kw):
        o = self.save("mrp.production", {"bom_id": bom, "quantity": qty, **kw})
        if confirm:
            self.act("mrp.production", o, "action_confirm")
        return o

    def o(self, i):
        return self.get("mrp.production", i)

    def make(self, i, **vals):
        if vals:
            self.save("mrp.production", vals, i)
        self.act("mrp.production", i, "action_done")

    def test_bom_checks(self):
        b = self.bom()
        d = self.get("mrp.bom", b)
        self.assertEqual((d["cost"], d["display_name"]), (40, "[T-9] โต๊ะ"))
        s = self.product("ส", type="service")
        for vals in ({"quantity": 0}, {"extra_cost": -1}):
            self.bad("ไม่ติดลบ", self.save, "mrp.bom", vals, b)
        self.bad("นับสต๊อก", self.bom, s)
        self.bad("ซ้ำ", self.bom)
        for vals in ({"quantity": 0}, {"product_id": s}):
            self.bad("วัตถุดิบต้องเป็น", self.save, "mrp.bom.line", vals, d["line_ids"][0]["id"])

    def test_bom_loops(self):
        self.bad("สูตรวน", self.bom, lines=[(self.prod, 1)])
        self.bom()                                              # โต๊ะ <- ไม้
        c = self.product("ท่อน")
        w = self.bom(self.a, [(c, 1), (self.b, 1)])              # ไม้ <- ท่อน, ขา (ใช้ขาซ้ำสองทาง ไม่ใช่วง)
        self.bad("สูตรวน", self.bom, c, [(self.prod, 1)])      # ท่อน <- โต๊ะ
        l = self.get("mrp.bom", w)["line_ids"][0]["id"]
        self.bad("สูตรวน", self.save, "mrp.bom.line", {"product_id": self.prod}, l)

    def test_bom_can_be_picked_by_typing(self):
        b = self.bom()
        self.assertEqual(self.call("mrp.bom", "name_search", term="โต๊ะ"), [[b, "[T-9] โต๊ะ"]])

    def test_reserve_and_produce(self):
        b = self.bom()
        self.stock(10)                                          # โต๊ะ 10 @ 60
        self.count(self.a, 14)
        self.count(self.b, 9)
        o = self.mo(b, 10)                                      # ต้องใช้ ไม้ 15 ขา 5
        d = self.o(o)
        self.assertRegex(d["name"], r"^MO/")
        self.assertEqual((d["state"], [(m["quantity"], m["reserved"]) for m in d["move_ids"]]), ("waiting", [(15, 14), (5, 5), (10, 0)]))
        self.assertEqual((self.p()["qty_forecast"], self.p(self.a)["qty_forecast"], self.p(self.b)["qty_reserved"]), (20, -1, 5))
        self.bad("มีให้ใช้ 14 แต่ต้องใช้ 15", self.act, "mrp.production", o, "action_done")
        i = self.picks(self.so((self.b, 6)))[0]                  # ใบขายจองได้แค่ที่เหลือจากการผลิต
        self.assertEqual(self.st(i), ("ready", [4]))
        self.done(self.picks(self.po((self.a, 6, 10)), "purchase_id")[0])       # ของเข้า จองให้ใบผลิตเอง
        self.assertEqual(self.o(o)["state"], "ready")
        w = self.picks(self.so((self.prod, 15)))[0]
        self.assertEqual(self.st(w), ("ready", [10]))
        self.make(o)
        d = self.o(o)
        self.assertEqual((d["state"], d["unit_cost"]), ("done", 40))             # (150+100+150)/10
        self.assertEqual([self.p(x)["qty_on_hand"] for x in (self.prod, self.a, self.b)], [20, 5, 4])
        self.assertEqual(self.p()["standard_price"], 50)                         # (10*60+10*40)/20
        self.assertEqual([m["unit_cost"] for m in self.moves(["production_id", "=", o])], [10, 20, 40])
        for a in ("action_done", "action_cancel", "action_assign", "action_confirm"):
            with self.assertRaises(UserError):
                self.act("mrp.production", o, a)
        self.bad("เสร็จหรือยกเลิก", self.save, "mrp.production", {"lot_name": "x"}, o)

    def test_partial(self):
        b = self.bom()
        self.stock(10)
        self.count(self.a, 9)
        self.count(self.b, 5)
        o = self.mo(b, 10)
        self.assertEqual(self.o(o)["state"], "waiting")
        for q in (11, -1):
            self.bad("ไม่เกินจำนวนในใบ", self.save, "mrp.production", {"qty_producing": q}, o)
        self.make(o, qty_producing=4)                           # ใช้ ไม้ 6 ขา 2
        d = self.o(o)
        self.assertEqual((d["state"], d["quantity"], d["unit_cost"]), ("done", 4, 40))
        self.assertEqual([self.p(x)["qty_on_hand"] for x in (self.prod, self.a, self.b)], [14, 3, 3])
        self.assertEqual(self.p()["standard_price"], 54.29)     # (600+160)/14
        r = self.call("mrp.production", "search_read", fields=["quantity", "state", "qty_producing"])["records"][0]
        self.assertEqual((r["quantity"], r["state"], r["qty_producing"]), (6, "waiting", 0))
        self.assertEqual([(m["quantity"], m["reserved"]) for m in self.o(r["id"])["move_ids"]], [(9, 3), (3, 3), (6, 0)])
        self.count(self.a, 9)
        self.act("mrp.production", r["id"], "action_assign")
        self.assertEqual(self.o(r["id"])["state"], "ready")
        self.make(r["id"])
        self.assertEqual([self.p(x)["qty_on_hand"] for x in (self.prod, self.a, self.b)], [20, 0, 0])

    def test_same_component_twice_and_empty_bom(self):
        o = self.mo(self.bom(lines=[(self.a, 1), (self.a, 2)]), 2)
        self.assertEqual([m["quantity"] for m in self.o(o)["move_ids"]], [3, 2])
        self.bad("ยังไม่มีวัตถุดิบ", self.mo, self.bom(self.a, []), 1)

    def test_draft_and_cancel(self):
        b = self.bom()
        self.count(self.a, 3)
        self.count(self.b, 1)
        self.bad("มากกว่า 0", self.mo, b, 0)
        o = self.mo(b, 2, confirm=False)
        self.assertEqual(self.o(o)["display_name"], f"ใบสั่งผลิตร่าง #{o}")
        for a in ("action_done", "action_assign"):
            self.bad("ยังไม่ยืนยัน", self.act, "mrp.production", o, a)
        self.call("mrp.production", "unlink", ids=[o])
        o = self.mo(b, 2)
        self.assertEqual(self.o(o)["state"], "ready")
        self.bad("แก้ที่นี่ไม่ได้", self.save, "mrp.production", {"quantity": 5}, o)
        self.bad("ยกเลิกแทน", self.call, "mrp.production", "unlink", ids=[o])
        self.act("mrp.production", o, "action_cancel")
        self.assertEqual((self.p(self.a)["qty_reserved"], self.p(self.a)["qty_forecast"], self.p()["qty_forecast"]), (0, 3, 0))
        self.assertEqual({m["state"] for m in self.o(o)["move_ids"]}, {"cancel"})

    def test_serial_finished_and_tracked_parts(self):
        ph, chip = self.product("มือถือ", tracking="serial"), self.product("ชิป", tracking="lot", standard_price=5)
        self.count(chip, 3, "C1")
        self.count(chip, 3, "C2")
        self.save("stock.lot", {"expiry": DAY(3)}, self.call("stock.lot", "name_search", term="C2")[0][0])
        o = self.mo(self.bom(ph, [(chip, 2)], quantity=1, extra_cost=0), 2)     # ใช้ชิป 4
        self.bad(r"ให้ครบ 2 \(ระบุแล้ว 0\)", self.make, o)
        self.bad("ต้องมีจำนวน 1", self.make, o, lot_name="S1")
        self.bad("มีอยู่ในคลังแล้ว", self.make, o, lot_name="S1,S1")
        self.make(o, lot_name="S1, S2,")
        self.assertEqual(self.lots(ph), {"S1": 1, "S2": 1})
        self.assertEqual(self.lots(chip), {"C1": 2, "C2": 0})       # C2 หมดอายุก่อน ใช้หมดก่อน
        self.assertEqual((self.o(o)["unit_cost"], self.p(ph)["standard_price"]), (10, 10))

    def test_split_batch_into_three_lots(self):
        a = self.product("สี", tracking="lot")
        self.count(self.a, 10)
        o = self.mo(self.bom(a, [(self.a, 1)], quantity=1), 10)
        self.make(o, lot_name="L1,L2,L3")
        self.assertEqual(sum(self.lots(a).values()), 10)

    def test_bom_product_change_keeps_order(self):
        """แก้สินค้าในสูตรทีหลัง ใบสั่งผลิตที่ยืนยันแล้วต้องยังเป็นสินค้าเดิม และต้นทุนลงถูกตัว"""
        b, other = self.bom(), self.product("อื่น", standard_price=999)
        self.count(self.a, 3)
        self.count(self.b, 1)
        o = self.mo(b, 2)
        try:
            self.save("mrp.bom", {"product_id": other}, b)
        except UserError:
            pass            # ห้ามแก้ก็ถูกต้อง
        self.make(o)
        self.assertEqual(self.p()["qty_on_hand"], 2)
        self.assertEqual((self.o(o)["product_id"][0], self.p()["standard_price"], self.p(other)["standard_price"]), (self.prod, 40, 999))

    def test_groups_and_company(self):
        b = self.bom()
        w, m = self.user("keeper", grp_stock=True), self.user("maker", grp_mrp=True)
        self.bad("ไม่มีสิทธิ์", self.save, "mrp.production", {"bom_id": b}, uid=w, exc=AccessError)
        self.count(self.a, 3)
        self.count(self.b, 1)
        o = self.save("mrp.production", {"bom_id": b, "quantity": 2}, uid=m)
        self.act("mrp.production", o, "action_confirm", uid=m)
        self.act("mrp.production", o, "action_done", uid=m)
        self.assertEqual(self.p()["qty_on_hand"], 2)
        self.bad("ไม่มีสิทธิ์", self.save, "stock.adjustment", {"product_id": self.a, "counted": 9}, uid=m, exc=AccessError)
        self.switch(self.company2())
        o = self.mo(b, 2)
        self.assertEqual(self.o(o)["state"], "waiting")         # ใช้คลังของบริษัทสอง ซึ่งว่าง
        self.assertEqual(self.call("mrp.production", "search_read")["total"], 1)

    def test_done_production_moves_are_immutable(self):
        b = self.bom()
        self.count(self.a, 3)
        self.count(self.b, 1)
        o = self.mo(b, 2)
        self.make(o)
        m = self.o(o)["move_ids"][-1]["id"]
        with self.assertRaises(UserError):
            self.save("stock.move", {"qty_done": 100}, m, uid=self.user("keeper", grp_stock=True))


class TestReplenish(Inv):
    def run_it(self, uid=1):
        return self.call("product.product", "run_replenish", uid=uid)

    def test_purchase_and_make(self):
        v2 = self.save("res.partner", {"name": "ผู้ขาย ค", "supplier": True})
        P = lambda n, **kw: self.product(n, **{"min_qty": 5, "supplier_id": self.vend, **kw})
        a, b, c = P("ก", max_qty=20, standard_price=7), P("ข"), P("ค", supplier_id=v2)
        P("พอแล้ว")
        self.count(self.call("product.product", "name_search", term="พอแล้ว")[0][0], 5)      # เท่ากับขั้นต่ำ ไม่ต้องสั่ง
        none, made = P("ไร้ผู้ขาย", supplier_id=None), P("ผลิตเอง", max_qty=8)
        self.product("ไม่ตั้งขั้นต่ำ", supplier_id=self.vend)
        self.save("mrp.bom", {"product_id": made, "line_ids": [[0, 0, {"product_id": self.prod, "quantity": 1}]]})
        self.count(a, 3)
        self.assertEqual(self.run_it(), {"purchase": 2, "production": 1, "skipped": ["ไร้ผู้ขาย"]})
        pos = [self.get("purchase.order", r["id"]) for r in self.call("purchase.order", "search_read", order="id")["records"]]
        self.assertEqual(sorted((o["partner_id"][0], l["product_id"][0], l["quantity"], l["price_unit"]) for o in pos for l in o["line_ids"]),
                         [(self.vend, a, 17, 7), (self.vend, b, 5, 10), (v2, c, 5, 10)])
        mo = self.call("mrp.production", "search_read", fields=["product_id", "quantity", "state"])["records"]
        self.assertEqual([(m["product_id"][0], m["quantity"], m["state"]) for m in mo], [(made, 8, "draft")])
        again = {"purchase": 0, "production": 0, "skipped": ["ไร้ผู้ขาย"]}
        self.assertEqual(self.run_it(), again)                  # ยังเป็นร่าง ไม่สั่งซ้ำ
        for o in pos:
            self.act("purchase.order", o["id"], "action_confirm")
        self.act("mrp.production", mo[0]["id"], "action_confirm")
        self.assertEqual(self.run_it(), again)                  # ยืนยันแล้วก็ไม่สั่งซ้ำ
        so = self.so((a, 16))                                    # คาดการณ์เหลือ 4 < 5 -> เติมให้ถึง 20
        self.assertEqual(self.run_it()["purchase"], 1)
        last = self.call("purchase.order", "search_read", order="id desc")["records"][0]["id"]
        self.assertEqual([l["quantity"] for l in self.get("purchase.order", last)["line_ids"]], [16])
        self.assertTrue(so)
        self.assertEqual(self.p(none)["qty_forecast"], 0)

    def test_waiting_approval_counts(self):
        self.save("res.company", {"po_approval_amount": 1}, 1)
        a, u = self.product("ก", min_qty=5, supplier_id=self.vend), self.user("buyer", grp_purchase=True)
        self.assertEqual(self.run_it(u)["purchase"], 1)
        o = self.call("purchase.order", "search_read")["records"][0]["id"]
        self.act("purchase.order", o, "action_confirm", uid=u)
        self.assertEqual(self.get("purchase.order", o)["state"], "to_approve")
        self.assertEqual(self.run_it(u)["purchase"], 0)
        self.assertEqual(self.p(a)["qty_forecast"], 0)

    def test_group_and_company(self):
        self.product("ก", min_qty=5, supplier_id=self.vend)
        self.bad("เฉพาะฝ่ายจัดซื้อ", self.run_it, self.user("keeper", grp_stock=True))
        self.assertEqual(self.run_it()["purchase"], 1)
        self.switch(self.company2())
        self.assertEqual(self.run_it()["purchase"], 1)          # ใบของอีกบริษัทไม่นับ


class TestVariant(Inv):
    def setUp(self):
        super().setUp()
        self.color, self.size = (self.call("product.attribute", "name_search", term=n)[0][0] for n in ("สี", "ขนาด"))
        self.v = {x["name"]: x["id"] for a in (self.color, self.size) for x in self.get("product.attribute", a)["value_ids"]}

    def tpl(self, colors=("แดง", "ดำ"), sizes=("M", "XL"), **kw):
        lines = [[0, 0, {"attribute_id": a, "value_ids": [self.v[x] for x in vs]}] for a, vs in ((self.color, colors), (self.size, sizes)) if vs]
        return self.save("product.template", {"name": "เสื้อ", "list_price": 100, "standard_price": 40, "line_ids": lines, **kw})

    def variants(self, t, active=True):
        return {",".join(v[1] for v in p["value_ids"]): p["id"] for p in self.get("product.template", t)["variant_ids"] if p["active"] or not active}

    def set_line(self, t, n, *names):
        l = self.get("product.template", t)["line_ids"][n]["id"]
        self.save("product.template", {"line_ids": [[1, l, {"value_ids": [self.v[x] for x in names]}]]}, t)

    def test_attribute_values(self):
        self.bad("มีค่า “แดง” อยู่แล้ว", self.save, "product.attribute.value", {"attribute_id": self.color, "name": "แดง"})
        g = self.save("product.attribute.value", {"attribute_id": self.color, "name": "เขียว", "default_extra": 15})
        t = self.tpl(("แดง",), ())
        self.save("product.template", {"line_ids": [[1, self.get("product.template", t)["line_ids"][0]["id"], {"value_ids": [self.v["แดง"], g]}]]}, t)
        self.assertEqual({n: self.p(i)["list_price"] for n, i in self.variants(t).items()}, {"แดง": 100, "เขียว": 115})
        self.bad("ลบไม่ได้", self.call, "product.attribute.value", "unlink", ids=[g])
        free = self.save("product.attribute.value", {"attribute_id": self.color, "name": "ฟ้า"})
        self.call("product.attribute.value", "unlink", ids=[free])
        self.save("product.attribute.value", {"code": "GRN"}, g)
        self.save("product.attribute.value", {"name": "มรกต"}, g)
        self.assertEqual(self.p(self.variants(t)["มรกต"])["variant_name"], "เสื้อ (มรกต)")
        e = next(x for x in self.get("product.template", t)["extra_ids"] if x["value_id"][0] == g)
        self.assertEqual(e["attribute_id"][0], self.color)
        self.save("product.template.extra", {"price_extra": 20}, e["id"])       # แก้บรรทัดตรง ๆ ก็ต้องอัปเดตราคา
        self.assertEqual(self.p(self.variants(t)["มรกต"])["list_price"], 120)

    def test_exclusions(self):
        t = self.tpl(exclude_ids=[[0, 0, {"value_ids": [self.v["แดง"], self.v["XL"]]}]])
        self.assertEqual(set(self.variants(t)), {"แดง,M", "ดำ,M", "ดำ,XL"})
        self.assertEqual(self.get("product.template", t)["variant_count"], 3)
        x = self.get("product.template", t)["exclude_ids"][0]["id"]
        for vals in ([self.v["แดง"]], [self.v["แดง"], self.v["ดำ"]], [self.v["แดง"], self.v["ดำ"], self.v["M"]]):
            self.bad("คุณสมบัติต่างกัน", self.save, "product.template.exclusion", {"value_ids": vals}, x)
        self.count(self.variants(t)["ดำ,XL"], 2)
        self.bad("ยังมีสต๊อก", self.save, "product.template.exclusion", {"value_ids": [self.v["ดำ"], self.v["XL"]]}, x)
        self.call("product.template.exclusion", "unlink", ids=[x])
        self.assertEqual(len(self.variants(t)), 4)
        self.bad("อย่างน้อยหนึ่งแบบ", self.tpl, ("แดง",), ("XL",), exclude_ids=[[0, 0, {"value_ids": [self.v["แดง"], self.v["XL"]]}]])

    def test_deleting_value_does_not_widen_exclusion(self):
        """ลบค่าที่เหลืออยู่แต่ในข้อห้าม ต้องไม่ทำให้ข้อห้าม (เขียว+XL) กลายเป็นห้าม XL ทุกสี"""
        g = self.save("product.attribute.value", {"attribute_id": self.color, "name": "เขียว"})
        t = self.tpl(exclude_ids=[[0, 0, {"value_ids": [g, self.v["XL"]]}]])
        self.assertEqual(len(self.variants(t)), 4)
        try:
            self.call("product.attribute.value", "unlink", ids=[g])
        except UserError:
            return          # ห้ามลบก็ถูกต้อง
        self.save("product.template", {"list_price": 110}, t)
        self.assertEqual(set(self.variants(t)), {"แดง,M", "แดง,XL", "ดำ,M", "ดำ,XL"})

    def test_tracking_from_template(self):
        t = self.tpl(("แดง", "ดำ"), (), tracking="lot")
        v = self.variants(t)
        self.assertEqual({self.p(i)["tracking"] for i in v.values()}, {"lot"})
        self.bad("แก้ที่นี่ไม่ได้", self.save, "product.product", {"tracking": "none"}, v["แดง"])
        self.save("product.template", {"tracking": "serial"}, t)
        self.assertEqual({self.p(i)["tracking"] for i in v.values()}, {"serial"})
        self.count(v["แดง"], 1, "S1")
        self.bad("เปลี่ยนวิธีติดตามไม่ได้", self.save, "product.template", {"tracking": "none"}, t)
        self.assertEqual(self.p(v["ดำ"])["tracking"], "serial")
        self.bad("บริการติดตามล็อตไม่ได้", self.tpl, type="service", tracking="lot")

    def test_archive_or_delete(self):
        t = self.tpl(("แดง", "ดำ", "ขาว"), ())
        v = self.variants(t)
        self.so((v["ดำ"], 1), confirm=False)                    # อยู่ในใบเสนอราคา: ลบไม่ได้ แต่ไม่มีของค้าง
        self.set_line(t, 0, "แดง")
        self.assertEqual(self.variants(t, False), {"แดง": v["แดง"], "ดำ": v["ดำ"]})
        self.assertEqual(self.variants(t), {"แดง": v["แดง"]})
        self.set_line(t, 0, "แดง")                             # ซิงก์ซ้ำ ตัวที่เก็บแล้วอยู่เหมือนเดิม
        self.assertEqual(self.variants(t), {"แดง": v["แดง"]})
        self.save("product.template", {"active": False}, t)
        self.assertEqual(self.variants(t), {})
        self.save("product.template", {"active": True}, t)
        self.assertEqual(self.variants(t), {"แดง": v["แดง"]})
        self.bad("อ้างถึง", self.call, "product.template", "unlink", ids=[t])
        t2 = self.tpl(("แดง", "ดำ"), ())
        self.so((self.variants(t2)["ดำ"], 1))                   # มีใบส่งค้าง
        self.bad("ใบรับ/ส่งค้าง", self.set_line, t2, 0, "แดง")

    def test_drop_checks_stock_of_every_company(self):
        t = self.tpl(("แดง", "ดำ"), ())
        v = self.variants(t)
        self.switch(self.company2())
        self.count(v["ดำ"], 5)
        self.switch(1)
        with self.assertRaises(UserError):
            self.set_line(t, 0, "แดง")

    def test_sync_details(self):
        t = self.tpl(("แดง", "ดำ"), ())
        v = self.variants(t)
        self.count(v["แดง"], 3)
        self.count(v["ดำ"], 4)
        d = self.get("product.template", t)
        self.assertEqual((d["qty_on_hand"], d["variant_count"]), (7, 2))
        self.save("product.template", {"code_prefix": "TS"}, t)
        self.assertEqual({self.p(i)["code"] for i in v.values()}, {"TS-RED", "TS-BLK"})
        self.save("product.product", {"code": "OWN", "standard_price": 44}, v["ดำ"])
        self.save("product.template", {"name": "เสื้อใหม่", "standard_price": 1}, t)
        d = self.p(v["ดำ"])
        self.assertEqual((d["code"], d["standard_price"], d["variant_name"]), ("OWN", 44, "เสื้อใหม่ (ดำ)"))
        self.assertEqual(self.act("product.template", t, "view_variants")["domain"], [["template_id", "=", t]])
        self.assertEqual(self.call("product.template.line", "onchange", field="attribute_id", vals={}), {"value_ids": []})
        self.assertEqual(self.call("product.template.line", "onchange", field="value_ids", vals={}), {})
        self.bad("มีแม่แบบอยู่แล้ว", self.act, "product.product", v["ดำ"], "action_make_template")
        # สำเนาแบบย่อยเป็นสินค้าเดี่ยว ไม่ผูกแม่แบบ
        c = self.p(self.call("product.product", "copy", ids=[v["ดำ"]]))
        self.assertEqual((c["template_id"], c["value_ids"], c["display_name"]), (None, [], "เสื้อใหม่"))
        self.bad("ไม่มีสิทธิ์", self.save, "product.template", {"name": "x"}, t, uid=self.user("acc", grp_account=True), exc=AccessError)


class TestDemo(Inv):
    demo = True

    def test_demo_quantities(self):
        rs = self.call("product.product", "search_read", fields=["code", "qty_on_hand", "qty_reserved", "list_price"], limit=100)["records"]
        q = {r["code"]: r for r in rs}
        # ยอดยกมา - ส่งขาย + รับซื้อ
        self.assertEqual({c: q[c]["qty_on_hand"] for c in ("DESK-01", "CHAIR-01", "SHELF-01", "LAMP-01", "MON-27", "MAT-WOOD", "MAT-LEG")},
                         {"DESK-01": 12 - 5, "CHAIR-01": 30 - 15 + 10, "SHELF-01": 4 - 1, "LAMP-01": 50 - 16, "MON-27": 8 - 2 + 6,
                          "MAT-WOOD": 10, "MAT-LEG": 40})
        self.assertEqual(q["MON-27"]["qty_reserved"], 2)
        self.assertEqual((q["TS-RED-XL"]["list_price"], q["TS-RED-M"]["list_price"]), (280, 250))
        self.assertEqual(sum(r["qty_on_hand"] for r in rs if (r["code"] or "").startswith("TS-")), 108)      # 10+11+...+17
        b = self.call("mrp.bom", "search_read", fields=["cost"])["records"]
        self.assertEqual([x["cost"] for x in b], [1800 + 4 * 350 + 900])


if __name__ == "__main__":
    unittest.main()
