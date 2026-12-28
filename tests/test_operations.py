"""สินทรัพย์ ปรับมูลค่าเงินตรา สัญญาวางบิล เวลาโครงการ ศูนย์งาน ซ่อมบำรุง ศูนย์ช่วยเหลือ แคมเปญ และงานรายวัน"""
import contextlib
import io
import unittest
from unittest import mock

from test_accounting import Acc
from test_business import Biz, day
from erp.orm import AccessError, Env, UserError


def on(date):
    return mock.patch.object(Env, "today", staticmethod(lambda: date))


class Ops(Biz):
    def service(self, name="ค่าดูแลระบบ", price=1000):
        return self.save("product.product", {"name": name, "type": "service", "list_price": price})


class TestAssets(Ops):
    def asset(self, cost=36501, start="2025-01-01", years=5, **kw):
        a = self.save("account.asset", {"name": "เครื่องพิมพ์", "cost": cost, "date_start": start, "years": years, **kw})
        self.act("account.asset", a, "action_confirm")
        return a

    def dep(self, date):
        r = self.save("account.asset.run", {"date": date})
        self.act("account.asset.run", r, "action_post")
        return r

    def test_depreciation_by_days(self):
        """36,500 / 1,826 วัน (2025-2029 มี 2028 อธิกสุรทิน) x 365 = 7,296.00"""
        a = self.asset()
        self.assertTrue(self.get("account.asset", a)["code"].startswith("FA/2025/"))
        self.dep("2025-12-31")
        x = self.get("account.asset", a)
        self.assertEqual((x["depreciated"], x["book_value"]), (7296.0, 29205.0))
        self.assertEqual((self.accounts()["5600"], self.accounts()["1290"]), (7296, -7296))
        self.bad("แก้ที่นี่ไม่ได้", self.save, "account.asset", {"cost": 9}, a)
        for d in ("2025-12-31", "2025-06-30"):
            self.bad("หรือหลังจากนี้", self.dep, d)
        self.dep("2035-12-31")
        self.assertEqual(self.get("account.asset", a)["book_value"], 1)     # เหลือมูลค่าซาก
        self.bad("ไม่มีค่าเสื่อม", self.dep, "2036-12-31")
        self.balanced()

    def test_runs_are_undone_newest_first(self):
        a = self.asset()
        r1, r2 = self.dep("2025-06-30"), self.dep("2025-12-31")
        self.bad("งวดหลัง", self.act, "account.asset.run", r1, "action_cancel")
        self.act("account.asset.run", r2, "action_cancel")
        self.act("account.asset.run", r1, "action_cancel")
        for m, t in (("action_cancel", "เฉพาะรอบ"), ("action_post", "ไปแล้ว")):
            self.bad(t, self.act, "account.asset.run", r1, m)
        self.assertFalse(any(self.accounts().values()))
        self.assertEqual(self.get("account.asset", a)["depreciated"], 0)
        self.bad("แก้ไขไม่ได้", self.save, "account.asset.run", {"date": "2020-01-01"}, r1)
        self.bad("เฉพาะร่าง", self.app.run, 1, lambda e: e.sudo()["account.asset.run"].browse(r1).unlink())
        self.call("account.asset.run", "unlink", ids=[self.save("account.asset.run", {})])

    def test_disposal(self):
        """ขาย 30,000 สิ้นปีแรก: มูลค่าตามบัญชี 29,205 กำไร 795"""
        a = self.asset()
        self.bad("กรอกวันที่", self.act, "account.asset", a, "action_dispose")
        self.dep("2025-06-30")
        self.save("account.asset", {"sold_date": "2025-05-01", "sold_price": 30000}, a)
        self.bad("ไม่ก่อน", self.act, "account.asset", a, "action_dispose")
        self.save("account.asset", {"sold_date": "2025-12-31", "journal_id": None}, a)
        self.bad("รับเงิน", self.act, "account.asset", a, "action_dispose")
        self.save("account.asset", {"journal_id": self.rows("account.journal", [("type", "=", "cash")])[0]["id"]}, a)
        self.act("account.asset", a, "action_dispose")
        acc = self.accounts()
        self.assertEqual((acc["1210"], acc.get("1290", 0), acc["5970"], acc["1020"], acc["5600"]), (-36501, 0, -795, 30000, 7296))
        self.assertEqual(self.get("account.asset", a)["book_value"], 0)
        self.bad("แก้ไขไม่ได้", self.save, "account.asset", {"note": "x"}, a)
        self.bad("ใช้งานอยู่", self.act, "account.asset", a, "action_dispose")
        run = self.rows("account.asset.run")[0]["id"]
        self.bad("จำหน่ายไปแล้ว", self.act, "account.asset.run", run, "action_cancel")
        self.act("account.asset", a, "action_undo_dispose")
        self.bad("ยังไม่ได้จำหน่าย", self.act, "account.asset", a, "action_undo_dispose")
        self.act("account.asset.run", run, "action_cancel")
        self.assertFalse(any(self.accounts().values()))
        self.balanced()

    def test_opening_and_checks(self):
        a = self.asset(opening=7296, start="2024-02-29")
        self.assertEqual(self.get("account.asset", a)["book_value"], 29205)
        self.dep("2029-02-28")
        self.assertEqual(self.get("account.asset", a)["book_value"], 1)
        self.bad("เปิดใช้งานไปแล้ว", self.act, "account.asset", a, "action_confirm")
        self.bad("ตัดจำหน่ายแทน", self.call, "account.asset", "unlink", ids=[a])
        self.bad("มูลค่าซาก", self.asset, 1)
        self.bad("ยกมา", self.asset, 100, opening=100)
        self.bad("ไกลเกินไป", self.asset, start="9950-01-01")
        self.call("account.asset", "unlink", ids=[self.save("account.asset", {"name": "ร่าง", "cost": 9})])


class TestRevaluation(Acc):
    def reval(self, date, act="action_post"):
        r = self.save("account.revaluation", {"date": date})
        self.act("account.revaluation", r, act)
        return r

    def test_open_documents_at_a_date(self):
        """ลูกหนี้ 100 USD ที่ 35 รับแล้ว 40 -> ค้าง 60 = 2,100 ใหม่ 36 = 2,160 กำไร 60; เจ้าหนี้ 50 USD ที่ 35 -> ขาดทุน 50"""
        c = self.currency(("2026-01-01", 35), ("2026-01-31", 36), ("2026-02-10", 40))
        i = self.inv((1, 100), currency_id=c, date="2026-01-05")
        b = self.inv((1, 50), currency_id=c, date="2026-01-05", typ="in_invoice")
        pay = lambda m, amt, d, way="in", p=None: self.act("account.payment", self.save("account.payment", {
            "direction": way, "partner_id": p or self.cust, "move_id": m, "amount": amt, "currency_id": c, "date": d}), "action_post")
        pay(i, 40, "2026-01-20")
        pay(i, 60, "2026-02-10")                                  # หลังวันปรับ ไม่นับ
        r = self.reval("2026-01-31")
        x = self.get("account.revaluation", r)
        self.assertEqual([(l["amount"], l["book"], l["now"], l["gain"]) for l in x["line_ids"]], [(60, 2100, 2160, 60), (50, 1750, 1800, -50)])
        self.assertEqual(x["total"], 10)
        e = self.get("account.move", x["entry_id"][0])
        self.assertEqual((e["date"], self.get("account.move", x["back_id"][0])["date"]), ("2026-01-31", "2026-02-01"))
        self.err("ปรับมูลค่า", self.act, "account.move", e["id"], "action_draft")
        self.err("ไปแล้ว", self.reval, "2026-01-31")
        self.err("ไปแล้ว", self.act, "account.revaluation", r, "action_compute")
        self.err("แก้ไขไม่ได้", self.save, "account.revaluation", {"date": "2026-03-01"}, r)
        self.err("เฉพาะร่าง", self.app.run, 1, lambda env: env.sudo()["account.revaluation"].browse(r).unlink())
        before = self.gl("1130")
        self.act("account.revaluation", r, "action_cancel")
        self.err("ลงบัญชีแล้ว", self.act, "account.revaluation", r, "action_cancel")
        self.assertEqual(self.gl("1130"), before)
        self.balanced()

    def test_settled_before_the_date_but_recorded_later(self):
        """เงินล่วงหน้า 20 ม.ค. จับคู่วันนี้ = ไม่มียอดค้าง; ชำระ 40 ที่ยกเลิกวันนี้ = ยังค้าง 60 ณ สิ้นเดือน"""
        c = self.currency(("2026-01-01", 35), ("2026-01-31", 36))
        p = self.save("account.payment", {"direction": "in", "partner_id": self.cust, "amount": 100, "currency_id": c, "date": "2026-01-20"})
        i = self.inv((1, 100), currency_id=c, date="2026-01-05")
        for m in ("action_post", "action_allocate"):
            self.act("account.payment", p, m)
        self.err("ไม่มีเอกสาร", self.reval, "2026-01-31")
        i = self.inv((1, 100), currency_id=c, date="2026-01-06")
        q = self.save("account.payment", {"direction": "in", "partner_id": self.cust, "move_id": i, "amount": 40, "currency_id": c, "date": "2026-01-20"})
        for m in ("action_post", "action_cancel"):
            self.act("account.payment", q, m)
        r = self.reval("2026-01-31")
        self.assertEqual([(l["amount"], l["gain"]) for l in self.get("account.revaluation", r)["line_ids"]], [(60, 60)])
        self.save("res.company", {"lock_date": "2026-01-31"}, 1)
        self.err("ปิดงวด", self.act, "account.revaluation", r, "action_cancel")
        self.err("ไกลเกินไป", self.reval, "9999-12-31")

    def test_nothing_to_do(self):
        self.err("ไม่มีเอกสาร", self.reval, "2026-01-31")
        c = self.currency(("2026-01-01", 35))
        self.inv((1, 100), currency_id=c, date="2026-01-05")
        self.err("ไม่เปลี่ยน", self.reval, "2026-01-31")
        self.call("account.revaluation", "unlink", ids=[self.reval("2026-01-31", "action_compute")])

    def test_credit_note_and_advance(self):
        c = self.currency(("2026-01-01", 35), ("2026-01-31", 36))
        i = self.inv((1, 100), currency_id=c, date="2026-01-05")
        p = self.save("account.payment", {"direction": "in", "partner_id": self.cust, "amount": 30, "currency_id": c, "date": "2026-01-06"})
        self.act("account.payment", p, "action_post")
        with on("2026-01-10"):
            self.act("account.payment", p, "action_allocate")
            n = self.act("account.move", i, "action_reverse")["id"]
            l = self.get("account.move", n)["invoice_line_ids"][0]["id"]
            self.save("account.move", {"date": "2026-01-10", "invoice_line_ids": [[1, l, {"price_unit": 20}]]}, n)
            self.act("account.move", n, "action_post")
        x = self.get("account.revaluation", self.reval("2026-01-31", "action_compute"))
        self.assertEqual([(l["amount"], l["book"], l["gain"]) for l in x["line_ids"]], [(50, 1750, 50)])


class TestSubscription(Ops):
    def sub(self, start="2026-01-31", go=True, **kw):
        p = self.service()
        s = self.save("sale.subscription", {"partner_id": self.cust, "date_start": start, **kw, "line_ids": [
            [0, 0, {"product_id": p, "name": "รายเดือน", "quantity": 1, "price_unit": 1000, "tax_id": self.get("product.product", p)["sale_tax_id"][0]}]]})
        if go:
            self.act("sale.subscription", s, "action_start")
        return s

    def bills(self, s):
        return self.rows("account.move", [("subscription_id", "=", s)], ["date", "ref", "amount_total", "state"], order="id")

    def test_month_ends_do_not_drift(self):
        s = self.sub()
        for _ in range(3):
            self.act("sale.subscription", s, "action_invoice")
        b = self.bills(s)
        self.assertEqual([x["date"] for x in b], ["2026-01-31", "2026-02-28", "2026-03-31"])
        self.assertEqual((b[1]["ref"], b[1]["amount_total"], b[1]["state"]), ("งวด 2026-02-28 ถึง 2026-03-30", 1070, "draft"))
        self.assertEqual(self.get("sale.subscription", s)["next_date"], "2026-04-30")
        self.assertEqual(self.get("sale.subscription", s)["invoice_count"], 3)
        self.bad("แก้ที่นี่ไม่ได้", self.save, "sale.subscription", {"date_start": "2026-02-01"}, s)
        self.assertEqual(self.call("sale.subscription", "view_invoices", ids=[s])["domain"], [["subscription_id", "=", s]])

    def test_daily_job_bills_what_is_due_once(self):
        a = self.sub(auto_post=True)
        b = self.sub(date_end="2026-02-28")
        future, draft = self.sub(day(400)), self.sub(go=False)
        with on("2026-03-15"):
            self.app.daily()
            self.app.daily()
            self.app.ran.clear()        # เหมือนเปิดเซิร์ฟเวอร์ใหม่ในวันเดียวกัน
            self.app.daily()
        self.assertEqual([len(self.bills(x)) for x in (a, b, future, draft)], [2, 2, 0, 0])
        self.assertEqual({x["state"] for x in self.bills(a)}, {"posted"})
        self.assertEqual((self.get("sale.subscription", b)["state"], self.get("sale.subscription", a)["monthly"]), ("closed", 1000))

    def test_failed_bill_is_reported_and_rolled_back(self):
        a = self.sub(auto_post=True)
        b = self.sub()
        self.save("res.company", {"lock_date": "2026-01-31"}, 1)
        with on("2026-01-31"):
            self.app.daily()
        self.assertEqual((len(self.bills(a)), len(self.bills(b))), (0, 1))
        self.assertTrue(any("ปิดงวด" in m["body"] for m in self.call("sale.subscription", "messages", ids=[a])))

    def test_missing_period_can_be_billed_again(self):
        S = "sale.subscription"
        s = self.sub()
        self.act(S, s, "action_invoice")
        old = self.act(S, s, "action_invoice")["id"]
        self.bad("มีบิลอยู่แล้ว", self.act, S, s, "action_rebill")
        self.call("account.move", "unlink", ids=[self.bills(s)[0]["id"]])
        self.act("account.move", old, "action_cancel")
        self.assertEqual(self.get(S, s)["missing"], 2)
        self.act(S, s, "action_rebill")
        self.act(S, s, "action_rebill")
        self.assertEqual([b["date"] for b in self.bills(s)], ["2026-02-28", "2026-01-31", "2026-02-28"])
        self.assertEqual((self.get(S, s)["missing"], self.get(S, s)["rounds"]), (0, 2))
        self.bad("เก็บเงินซ้ำ", self.act, "account.move", old, "action_draft")

    def test_sales_cannot_turn_on_posting(self):
        u = self.user("seller", grp_sales=True)
        self.bad("สิทธิ์บัญชี", self.save, "sale.subscription", {"partner_id": self.cust, "auto_post": True}, uid=u)
        self.bad("แก้ที่นี่ไม่ได้", self.save, "sale.subscription", {"auto_post": True}, self.sub(), uid=u)

    def test_broken_or_empty_contract_does_not_stop_others(self):
        a, b, c = self.sub(), self.sub(), self.sub()
        self.save("sale.subscription", {"line_ids": [[2, self.get("sale.subscription", b)["line_ids"][0]["id"]]]}, b)
        real = self.app.reg.models["sale.subscription"]._bill

        def bill(rec):
            if rec.id == a:
                raise ValueError("x")
            return real(rec)
        with on("2026-01-31"), mock.patch.object(self.app.reg.models["sale.subscription"], "_bill", bill), contextlib.redirect_stderr(io.StringIO()):
            self.app.daily()
        self.assertEqual([len(self.bills(x)) for x in (a, b, c)], [0, 0, 1])
        self.assertTrue(any("ภายในระบบ" in m["body"] for m in self.call("sale.subscription", "messages", ids=[a])))
        self.bad("3650", self.save, "res.partner", {"payment_days": 9999}, self.cust)

    def test_states_and_checks(self):
        S = "sale.subscription"
        s = self.sub(unit="year", date_end="2026-12-31")
        self.assertEqual(self.get(S, s)["monthly"], 83.33)
        self.bad("เริ่มไปแล้ว", self.act, S, s, "action_start")
        self.act(S, s, "action_invoice")
        self.bad("ไม่ได้ใช้งาน", self.act, S, s, "action_invoice")
        self.bad("ใช้งานอยู่", self.act, S, s, "action_close")
        self.bad("แก้ไขไม่ได้", self.save, S, {"note": "x"}, s)
        self.bad("ปิดสัญญาแทน", self.app.run, 1, lambda e: e.sudo()[S].browse(s).unlink())
        self.bad("1 ถึง 120", self.sub, every=0)
        self.bad("ไม่ก่อน", self.sub, date_end="2025-01-01")
        self.bad("ไกลเกินไป", self.act, S, self.sub("9999-12-31"), "action_invoice")
        self.bad("เพิ่มรายการ", self.act, S, self.save(S, {"partner_id": self.cust}), "action_start")
        self.bad("เฉพาะบริการ", self.save, S, {"partner_id": self.cust, "line_ids": [[0, 0, {"product_id": self.prod, "name": "x", "price_unit": 1}]]})
        t = self.sub()
        self.act(S, t, "action_close")
        u = self.sub(date_end="2026-02-10")
        self.save(S, {"date_end": "2026-01-31"}, u)
        self.app.conn.execute("UPDATE sale_subscription SET date_end='2026-01-31', date_start='2026-02-05', next_date='2026-02-05' WHERE id=?", (u,))
        self.bad("ครบตามอายุ", self.act, S, u, "action_invoice")
        self.call(S, "unlink", ids=[self.sub(go=False)])
        d = self.call(S + ".line", "onchange", vals={"product_id": self.service(price=50), "quantity": 2}, field="product_id")
        self.assertEqual((d["price_unit"], d["price_subtotal"]), (50, 100))


class TestTimesheet(Ops):
    def setUp(self):
        super().setUp()
        self.p = self.save("project.project", {"name": "เว็บ", "partner_id": self.cust, "product_id": self.service("พัฒนา"), "rate_hour": 800})
        self.t = self.save("project.task", {"name": "หน้าแรก", "project_id": self.p})
        self.dev = self.user("dev", grp_project=True)

    def log(self, hours=2, uid=None, **kw):
        return self.save("project.timesheet", {"project_id": self.p, "task_id": self.t, "name": "ทำงาน", "hours": hours, **kw}, uid=uid or self.dev)

    def test_billing_hours(self):
        a = self.log(2)
        self.log(3.5)
        self.log(1, uid=1)
        self.log(4, billable=False)
        P, T = "project.project", "project.timesheet"
        self.assertEqual((self.get(P, self.p)["hours_total"], self.get(P, self.p)["hours_open"], self.get("project.task", self.t)["hours_logged"]), (10.5, 6.5, 10.5))
        m = self.act(P, self.p, "action_bill_hours")["id"]
        inv = self.get("account.move", m)
        self.assertEqual((sorted(l["quantity"] for l in inv["invoice_line_ids"]), inv["amount_untaxed"]), ([1, 5.5], 5200))
        self.bad("วางบิลแล้ว", self.save, T, {"hours": 9}, a)
        self.bad("ไม่มีเวลา", self.act, P, self.p, "action_bill_hours")
        self.act("account.move", m, "action_cancel")            # ยกเลิกบิลแล้ววางใหม่ได้
        self.assertEqual(self.get(P, self.p)["hours_open"], 6.5)
        self.assertIsNone(self.act(P, self.p, "action_bill_hours", uid=self.dev))
        self.bad("เก็บเงินซ้ำ", self.act, "account.move", m, "action_draft")
        self.assertEqual(self.get(P, self.p)["hours_open"], 0)
        self.assertEqual(self.call(P, "view_timesheets", ids=[self.p])["defaults"], {"project_id": self.p})

    def test_billed_time_is_locked_through_the_task_too(self):
        a = self.log(2)
        self.act("project.project", self.p, "action_bill_hours")
        for cmd in ([1, a, {"hours": 9}], [2, a]):
            self.bad("วางบิลแล้ว", self.save, "project.task", {"timesheet_ids": [cmd]}, self.t, uid=self.dev)
        self.bad("ไม่พบ", self.save, "project.task", {"timesheet_ids": [[2, 9999]]}, self.t)

    def test_credited_hours_can_be_billed_again(self):
        self.log(2)
        P = "project.project"
        m = self.act(P, self.p, "action_bill_hours")["id"]
        self.act("account.move", m, "action_post")
        cn = self.act("account.move", m, "action_reverse")["id"]
        self.assertEqual(self.get(P, self.p)["hours_open"], 0)
        self.act("account.move", cn, "action_post")
        self.assertEqual(self.get(P, self.p)["hours_open"], 2)
        self.act(P, self.p, "action_bill_hours")
        self.bad("เก็บเงินซ้ำ", self.act, "account.move", cn, "action_draft")

    def test_checks(self):
        q = self.save("project.project", {"name": "อื่น"})
        self.bad("ไม่เกิน 24", self.log, 25)
        self.bad("ไม่ได้อยู่ในโครงการ", self.log, project_id=q)
        self.log()
        self.bad("ย้ายโครงการไม่ได้", self.save, "project.task", {"project_id": q}, self.t)
        self.bad("กำหนดลูกค้า", self.act, "project.project", q, "action_bill_hours")
        self.bad("ติดลบ", self.save, "project.project", {"rate_hour": -1}, q)


class TestRepeatDay(Ops):
    def test_month_end_task_returns_to_the_31st(self):
        done = self.rows("project.stage", [("is_done", "=", True)])[0]["id"]
        p = self.save("project.project", {"name": "ก"})
        t = self.save("project.task", {"name": "ปิดบัญชี", "project_id": p, "repeat": "month", "date_deadline": "2026-01-31"})
        seen = []
        for _ in range(3):
            self.save("project.task", {"stage_id": done}, t)
            t = self.get("project.task", t)["next_id"][0]
            seen.append(self.get("project.task", t)["date_deadline"])
        self.assertEqual(seen, ["2026-02-28", "2026-03-31", "2026-04-30"])
        self.save("project.task", {"date_deadline": "2026-04-10"}, t)       # ผู้ใช้เลื่อนเอง ยึดวันใหม่
        self.save("project.task", {"stage_id": done}, t)
        self.assertEqual(self.get("project.task", self.get("project.task", t)["next_id"][0])["date_deadline"], "2026-05-10")


class TestWorkCenter(Ops):
    def setUp(self):
        super().setUp()
        self.mat = self.product("ไม้", standard_price=50)
        self.put(self.mat, 100)
        self.w = self.save("mrp.workcenter", {"name": "ตัด", "cost_hour": 120})
        self.b = self.save("mrp.bom", {"product_id": self.prod, "extra_cost": 10, "line_ids": [[0, 0, {"product_id": self.mat, "quantity": 2}]],
                                       "operation_ids": [[0, 0, {"name": "ตัดไม้", "workcenter_id": self.w, "minutes": 30, "sequence": 1}],
                                                         [0, 0, {"name": "ประกอบ", "workcenter_id": self.w, "minutes": 15, "sequence": 2}]]})

    def mo(self, q=4):
        o = self.save("mrp.production", {"bom_id": self.b, "quantity": q})
        self.act("mrp.production", o, "action_confirm")
        return o, [w["id"] for w in self.get("mrp.production", o)["workorder_ids"]]

    def test_cost_from_time(self):
        """ต่อหน่วย: วัสดุ 100 + 10 + 45 นาที x 2 = 200"""
        self.assertEqual(self.get("mrp.bom", self.b)["cost"], 200)
        o, (x, y) = self.mo()
        self.assertEqual((self.get("mrp.workorder", x)["expected"], self.get("mrp.workcenter", self.w)["load"]), (120, 3))
        W = "mrp.workorder"
        at = lambda t: mock.patch.object(Env, "now", staticmethod(lambda: t))
        with at("2026-01-01 08:00:00"):
            self.act(W, x, "action_start")
            self.bad("เริ่มงานนี้ไม่ได้", self.act, W, x, "action_start")
        with at("2026-01-01 09:00:00"):
            self.act(W, x, "action_pause")
            self.bad("ไม่ได้กำลังทำ", self.act, W, x, "action_finish")
            self.act(W, x, "action_start")
        with at("2026-01-01 11:00:00"):
            self.act(W, x, "action_finish")
        self.assertEqual(self.get(W, x)["minutes"], 180)
        self.bad("แก้ไขไม่ได้", self.save, W, {"minutes": 1}, x)
        self.bad("ติดลบ", self.save, W, {"minutes": -1}, y)
        with at("2026-01-01 12:00:00"):
            self.act(W, y, "action_start")
        with at("2026-01-01 12:30:00"):                 # ปิดใบทั้งที่ยังจับเวลาอยู่
            self.act("mrp.production", o, "action_done")
        self.assertEqual(self.get(W, y)["minutes"], 30)
        # วัสดุ 400 + 40 + (180 + 30)/60 x 120 = 860 / 4
        self.assertEqual(self.get("mrp.production", o)["unit_cost"], 215)

    def test_finished_step_is_not_paid_or_done_twice(self):
        """ทั้งใบ 4 หน่วย 800: ขั้นแรกทำครบ 120 นาทีแล้วแบ่งผลิต 1 + 3"""
        o, (x, y) = self.mo()
        W = "mrp.workorder"
        with mock.patch.object(Env, "now", staticmethod(lambda: "2026-01-01 08:00:00")):
            self.act(W, x, "action_start")
        with mock.patch.object(Env, "now", staticmethod(lambda: "2026-01-01 10:00:00")):
            self.act(W, x, "action_finish")
        self.save("mrp.bom", {"operation_ids": [[0, 0, {"name": "เพิ่มทีหลัง", "workcenter_id": self.w, "minutes": 1, "sequence": 9}]]}, self.b)
        self.save("mrp.production", {"qty_producing": 1}, o)
        self.act("mrp.production", o, "action_done")
        rest = self.rows("mrp.production", [("state", "=", "ready")])[0]["id"]
        ws = self.get("mrp.production", rest)["workorder_ids"]
        self.assertEqual([(w["state"], w["minutes"]) for w in ws], [("done", 90), ("pending", 0), ("pending", 0)])
        self.act("mrp.production", rest, "action_done")
        a, b = (self.get("mrp.production", i)["unit_cost"] for i in (o, rest))
        self.assertEqual((a, b), (200, 202))        # +1 นาที x 2 บาทต่อหน่วย

    def test_work_in_progress_returns_to_zero(self):
        self.save("res.company", {"valuation": "perpetual"}, 1)
        o, _ = self.mo()
        self.act("mrp.production", o, "action_done")
        a = self.accounts()
        self.assertEqual((a.get("1145", 0), a["5190"], a["1140"]), (0, -400, 400))
        self.balanced()

    def test_step_removed_from_the_recipe(self):
        o, (x, y) = self.mo()
        self.act("mrp.workorder", x, "action_start")
        self.act("mrp.workorder", x, "action_finish")
        self.save("mrp.bom", {"operation_ids": [[2, self.get("mrp.bom", self.b)["operation_ids"][0]["id"]]]}, self.b)
        self.save("mrp.production", {"qty_producing": 1}, o)
        self.act("mrp.production", o, "action_done")
        rest = self.rows("mrp.production", [("state", "=", "ready")])[0]["id"]
        self.assertEqual([w["state"] for w in self.get("mrp.production", rest)["workorder_ids"]], ["pending"])

    def test_partial_and_cancel(self):
        o, _ = self.mo()
        self.save("mrp.production", {"qty_producing": 1}, o)
        self.act("mrp.production", o, "action_done")
        self.assertEqual(self.get("mrp.production", o)["unit_cost"], 200)
        rest = self.rows("mrp.production", [("state", "=", "ready")])[0]["id"]
        ws = self.get("mrp.production", rest)["workorder_ids"]
        self.assertEqual([w["expected"] for w in ws], [90, 45])
        self.act("mrp.production", rest, "action_cancel")
        self.assertEqual({w["state"] for w in self.get("mrp.production", rest)["workorder_ids"]}, {"cancel"})
        self.bad("ไม่ติดลบ", self.save, "mrp.workcenter", {"cost_hour": -1}, self.w)
        self.bad("มากกว่า 0", self.save, "mrp.bom", {"operation_ids": [[0, 0, {"name": "x", "workcenter_id": self.w, "minutes": 0}]]}, self.b)


class TestMaintenance(Ops):
    def test_plan_and_history(self):
        E, R = "maintenance.equipment", "maintenance.request"
        tech = self.user("tech", grp_maintenance=True)
        e = self.save(E, {"name": "รถยก", "every_days": 30, "technician_id": tech})
        self.assertEqual(self.get(E, e)["next_date"], day(30))
        self.save(E, {"next_date": day(0)}, e)
        self.app.daily()
        self.app.ran.clear()
        self.app.daily()
        r, = self.rows(R, fields=["kind", "technician_id"])
        self.assertEqual((r["kind"], r["technician_id"][0]), ("plan", tech))
        done = self.rows("maintenance.stage", [("is_done", "=", True)])[0]["id"]
        first = self.rows("maintenance.stage")[0]["id"]
        self.save(R, {"cost": 250, "stage_id": done}, r["id"], uid=tech)
        x = self.get(E, e)
        self.assertEqual((x["next_date"], x["cost_total"], x["open_count"], self.get(R, r["id"])["date_done"]), (day(30), 250, 0, day(0)))
        self.save(R, {"stage_id": first}, r["id"], uid=tech)
        self.assertEqual(self.get(R, r["id"])["date_done"], "")
        self.bad("0 ถึง 3660", self.save, E, {"every_days": -1}, e)
        self.bad("ติดลบ", self.save, R, {"cost": -1}, r["id"])

    def test_plan_entered_as_already_done(self):
        E, R, G = "maintenance.equipment", "maintenance.request", "maintenance.stage"
        e = self.save(E, {"name": "x", "every_days": 30, "next_date": day(0)})
        done = self.rows(G, [("is_done", "=", True)])[0]["id"]
        r = self.save(R, {"name": "ทำแล้ว", "kind": "plan", "equipment_id": e, "stage_id": done})
        self.assertEqual((self.get(R, r)["date_done"], self.get(E, e)["next_date"]), (day(0), day(30)))
        self.save(G, {"is_done": False}, done)
        self.assertEqual(self.get(R, r)["date_done"], "")
        self.save(G, {"is_done": True, "name": "เสร็จ"}, done)
        self.assertEqual(self.get(R, r)["date_done"], day(0))
        self.save(G, {"name": "เสร็จแล้ว"}, done)

    def test_anyone_can_report_but_sees_only_own(self):
        a, b = self.user("a"), self.user("b")
        r = self.save("maintenance.request", {"name": "ไฟดับ"}, uid=a)
        self.assertTrue(self.get("maintenance.request", r)["code"])
        self.assertEqual([self.total("maintenance.request", uid=u) for u in (a, b)], [1, 0])
        with self.assertRaises(AccessError):
            self.save("maintenance.request", {"cost": 5}, r, uid=a)


class TestHelpdesk(Ops):
    def test_deadline_and_closing(self):
        T = "helpdesk.ticket"
        t = self.save(T, {"name": "เสีย", "partner_id": self.cust, "date": day(-1)})
        self.assertEqual(self.get(T, t)["deadline"], day(4))
        self.save(T, {"priority": "2"}, t)
        self.assertEqual(self.get(T, t)["deadline"], day(-1))
        self.save("helpdesk.team", {"days_urgent": 1}, self.get(T, t)["team_id"][0])
        self.assertEqual(self.get(T, t)["deadline"], day(0))
        done = self.rows("helpdesk.stage", [("is_done", "=", True)])[0]["id"]
        self.save(T, {"stage_id": done}, t)
        self.assertEqual((self.get(T, t)["date_done"], self.get(T, t)["on_time"]), (day(0), True))
        self.save(T, {"stage_id": self.rows("helpdesk.stage")[0]["id"]}, t)
        self.assertEqual((self.get(T, t)["date_done"], self.get(T, t)["on_time"]), ("", False))
        x = self.save(T, {"name": "ปิดเลย", "stage_id": done})
        self.assertEqual((self.get(T, x)["date_done"], self.get(T, x)["on_time"]), (day(0), True))
        self.save("helpdesk.stage", {"is_done": False}, done)
        self.assertEqual(self.get(T, x)["date_done"], "")
        self.bad("ไกลเกินไป", self.save, T, {"date": "9999-12-31"}, x)
        self.save("helpdesk.stage", {"name": "ปิด"}, done)
        self.bad("0 ถึง 365", self.save, "helpdesk.team", {"days_high": 999}, self.get(T, t)["team_id"][0])

    def test_reply_by_mail(self):
        T = "helpdesk.ticket"
        agent = self.user("agent", grp_helpdesk=True)
        t = self.save(T, {"name": "ถาม", "email": "c@example.com"}, uid=agent)
        self.bad("พิมพ์ข้อความ", self.act, T, t, "action_reply", uid=agent)
        self.save(T, {"reply": "ได้ครับ"}, t, uid=agent)
        self.bad("ตั้งค่าอีเมล", self.act, T, t, "action_reply", uid=agent)
        self.mail_on()
        self.act(T, t, "action_reply", uid=agent)
        x = self.get(T, t)
        self.assertEqual((x["reply"], x["user_id"][0]), ("", agent))
        m = self.rows("mail.outbox", fields=["to", "body", "subject"])[0]
        self.assertEqual(m["to"], "c@example.com")
        self.assertIn("ได้ครับ", m["body"])
        self.act(T, t, "action_take")
        self.assertEqual(self.get(T, t)["user_id"][0], 1)

    def test_every_company_has_a_team(self):
        self.switch(self.second_company())
        self.assertEqual(self.total("helpdesk.team"), 1)
        self.save("helpdesk.ticket", {"name": "x"})


class TestCampaign(Ops):
    def test_recipients_and_sending(self):
        tag = self.save("res.partner.category", {"name": "VIP"})
        add = lambda n, m, **k: self.save("res.partner", {"name": n, "email": m, **k})
        add("หนึ่ง", "a@example.com", tag_ids=[tag])
        add("ซ้ำ", "A@example.com")
        add("เลิกรับ", "b@example.com", no_mail=True)
        add("เลิกรับ 2", "B@example.com")
        add("ผิด", "ไม่ใช่อีเมล")
        add("ผู้ขาย", "s@example.com", customer=False, supplier=True)
        C = "marketing.campaign"
        c = self.save(C, {"name": "ปีใหม่", "subject": "ถึง {name}", "body": "สวัสดี {name}"})
        reach = lambda: self.get(C, c)["reach"]
        self.assertEqual(reach(), 1)
        self.save(C, {"audience": "all"}, c)
        self.assertEqual(reach(), 2)
        self.save(C, {"tag_ids": [tag]}, c)
        self.assertEqual(reach(), 1)
        self.bad("ตั้งค่าอีเมล", self.act, C, c, "action_send")
        self.mail_on()
        self.act(C, c, "action_send")
        x = self.get(C, c)
        self.assertEqual((x["reach"], x["line_ids"][0]["email"], x["line_ids"][0]["status"]), (1, "a@example.com", "รอส่ง"))
        m = self.rows("mail.outbox", fields=["subject", "body"])[0]
        self.assertEqual(m["subject"], "ถึง หนึ่ง")
        self.assertIn("ยกเลิก", m["body"])
        with mock.patch("erp.app.deliver", lambda job: "ปลายทางปฏิเสธ"):
            self.assertTrue(self.app.send_mail())
        self.assertEqual(self.get(C, c)["line_ids"][0]["status"], "ส่งไม่สำเร็จ: ปลายทางปฏิเสธ")
        self.bad("ส่งไปแล้ว", self.act, C, c, "action_send")
        self.bad("แก้ไขไม่ได้", self.save, C, {"body": "x"}, c)
        self.bad("ส่งแล้วไม่ได้", self.app.run, 1, lambda e: e.sudo()[C].browse(c).unlink())
        self.call("mail.outbox", "unlink", ids=[self.rows("mail.outbox")[0]["id"]])
        self.assertEqual(self.get(C, c)["line_ids"][0]["status"], "ลบจากคิวแล้ว")
        d = self.save(C, {"name": "ว่าง", "subject": "x", "body": "x", "tag_ids": [self.save("res.partner.category", {"name": "ไม่มีใคร"})]})
        self.bad("ไม่มีผู้รับ", self.act, C, d, "action_send")
        self.call(C, "unlink", ids=[d])


    def test_opting_out_while_queued(self):
        self.mail_on()
        a = self.save("res.partner", {"name": "ก", "email": " a@example.com "})
        self.save("res.partner", {"name": "ข", "email": "b@example.com"})
        c = self.save("marketing.campaign", {"name": "x", "subject": "x", "body": "x"})
        self.act("marketing.campaign", c, "action_send")
        self.save("res.partner", {"no_mail": True}, a)
        sent = []
        with mock.patch("erp.app.deliver", lambda job: sent.append(job["to"])):
            while self.app.send_mail():
                pass
        self.assertEqual(sent, ["b@example.com"])
        self.assertEqual([l["status"] for l in self.get("marketing.campaign", c)["line_ids"]], ["ส่งไม่สำเร็จ: ผู้รับขอเลิกรับอีเมลข่าวสาร", "ส่งแล้ว"])


class TestDaily(Ops):
    def test_failed_job_is_tried_again_later(self):
        n = []

        def flaky(env):
            n.append(1)
            if len(n) == 1:
                raise RuntimeError("x")
        self.app.reg.cron[:] = [flaky]
        with contextlib.redirect_stderr(io.StringIO()):
            self.app.daily()
        self.app.daily()
        self.assertEqual(len(n), 1)
        with mock.patch("erp.app.time.monotonic", lambda: 1e12):
            self.app.daily()
            self.app.daily()
        self.assertEqual(len(n), 2)

    def test_one_broken_job_does_not_stop_others(self):
        seen = []

        def bad(env):
            raise RuntimeError("x")

        def good(env):
            seen.append((env.company.id, env["res.company"].sudo().env.company.id, env.as_user().company.id))
        c = self.second_company()
        self.app.reg.cron[:] = [bad, good]
        with contextlib.redirect_stderr(io.StringIO()):
            self.app.daily()
        self.assertEqual(seen, [(1, 1, 1), (c, c, c)])

    def test_stock_entries_cannot_be_reopened(self):
        self.save("res.company", {"valuation": "perpetual"}, 1)
        self.stock(5)
        e = self.rows("account.move", [("move_type", "=", "entry")])[0]["id"]
        for m in ("action_draft", "action_reverse"):
            self.bad("ความเคลื่อนไหวของสินค้า", self.act, "account.move", e, m)


if __name__ == "__main__":
    unittest.main()
