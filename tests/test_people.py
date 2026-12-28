"""เงินเดือน ลงเวลา เบิกค่าใช้จ่าย สรรหา ไฟล์แนบ งานรายวัน ปฏิทิน ตัวเลขคาดหวังคิดด้วยมือ"""
import base64
import datetime
import unittest
from unittest import mock

from test_business import Biz, day
from erp.orm import AccessError, Env, UserError


class Staff(Biz):
    def setUp(self):
        super().setUp()
        self.boss, self.worker = self.user("boss"), self.user("worker")
        self.hr, self.pay, self.acct = self.user("hr1", grp_hr=True), self.user("pay1", grp_payroll=True), self.user("acc1", grp_account=True)
        dep = self.save("hr.department", {"name": "ขาย"})
        self.e_boss = self.save("hr.employee", {"name": "หัวหน้า", "user_id": self.boss, "department_id": dep})
        self.e_worker = self.save("hr.employee", {"name": "ลูกน้อง", "user_id": self.worker, "department_id": dep})
        self.save("hr.department", {"manager_id": self.e_boss}, dep)

    def state(self, model, i, field="state"):
        return self.get(model, i)[field]

    def contract(self, wage=30000, start="2026-01-01", emp=None, **kw):
        return self.save("hr.contract", {"employee_id": emp or self.e_worker, "wage": wage, "date_start": start, **kw})

    def run_(self, month="2026-01", done=False, fill=True):
        r = self.save("payroll.run", {"date_from": month + "-15", "date_pay": month + "-28"})
        if fill:
            self.act("payroll.run", r, "action_fill")
        if done:
            self.act("payroll.run", r, "action_done")
        return r

    def slip(self, r, i=0):
        return self.get("payroll.slip", self.rows("payroll.slip", [("run_id", "=", r)], order="id")[i]["id"])


class TestPayroll(Staff):
    def test_monthly_tax_and_sso(self):
        """30,000 x 12 = 360,000 - 100,000 - 60,000 - 10,500 = 189,500 -> 39,500 x 5% = 1,975 ต่อปี = 164.58 ต่อเดือน"""
        self.contract()
        s = self.slip(self.run_())
        self.assertEqual((s["gross"], s["sso"], s["sso_employer"], s["tax"], s["net"]), (30000, 875, 875, 164.58, 28960.42))

    def test_whole_year_adds_up(self):
        self.contract()
        for m in range(1, 13):
            r = self.run_(f"2026-{m:02d}", done=True)
        s = self.slip(r)
        self.assertEqual((s["ytd_income"], s["ytd_sso"], s["ytd_tax"]), (360000, 10500, 1975))

    def test_sso_limits_and_rounding(self):
        S = self.app.reg.models["payroll.sso"](Env(self.app.reg, self.app.conn, 1))
        for wage, date, want in ((1000, "2026-05-01", 83), (12345, "2026-05-01", 617), (12350, "2026-05-01", 618), (99999, "2025-12-31", 750),
                                 (99999, "2029-01-01", 1000), (99999, "2032-06-01", 1150), (0, "2026-01-01", 0), (9000, "1999-01-01", 0)):
            self.assertEqual(S.amounts(wage, date)[0], want, (wage, date))

    def test_brackets(self):
        B = self.app.reg.models["payroll.bracket"](Env(self.app.reg, self.app.conn, 1))
        for net, want in ((150000, 0), (300000, 7500), (500000, 27500), (750000, 65000), (1000000, 115000), (2000000, 365000), (5000000, 1265000), (6000000, 1615000)):
            self.assertEqual(B.tax_on(net), want)

    def test_bonus_is_taxed_at_the_margin_once(self):
        """โบนัส 200,000 ในเดือน 1: สุทธิ 189,500 -> 389,500; ภาษี 1,975 -> 16,450 ส่วนต่าง 14,475 หักทันที"""
        self.contract()
        r = self.run_()
        i = self.slip(r)["id"]
        self.save("payroll.slip", {"line_ids": [[0, 0, {"kind": "bonus", "name": "โบนัส", "amount": 200000}]]}, i)
        s = self.slip(r)
        self.assertEqual((s["gross"], s["sso"], s["tax"]), (230000, 875, 14639.58))
        self.act("payroll.run", r, "action_done")
        self.assertEqual(self.slip(self.run_("2026-02"))["tax"], 164.58)

    def test_part_month_leave_and_overtime(self):
        """เริ่ม 17 ม.ค. = 15/31 วัน; ลาไม่รับค่าจ้าง 2 วันทำงาน; โอที 3 ชม. x 1.5"""
        self.contract(31000, "2026-01-17")
        with mock.patch.object(Env, "today", staticmethod(lambda: "2026-01-20")):
            v = self.save("hr.leave", {"employee_id": self.e_worker, "type": "unpaid", "date_from": "2026-01-22", "date_to": "2026-01-25"})
        self.act("hr.leave", v, "action_submit")
        self.act("hr.leave", v, "action_approve")
        a = self.save("hr.attendance", {"employee_id": self.e_worker, "check_in": "2026-01-20 08:00:00", "check_out": "2026-01-20 20:00:00", "ot_hours": 3})
        self.act("hr.attendance", a, "action_request")
        r = self.run_(fill=True)
        self.assertEqual(self.slip(r)["ot_hours"], 0)       # ยังไม่อนุมัติ
        self.act("hr.attendance", a, "action_approve")
        self.act("payroll.run", r, "action_fill")
        s = self.slip(r)
        self.assertEqual((s["wage"], s["leave_days"], s["leave_deduct"], s["ot_pay"]), (15000, 2, 2066.67, 581.25))
        self.assertEqual(s["gross"], 13514.58)

    def test_manual_lines(self):
        """โอทีวันหยุด 8 ชม. x 3 เท่า x 125 = 3,000; เบี้ยเลี้ยงไม่เสียภาษี 500; หักเงินยืม 1,000"""
        self.contract(allowance=2000)
        r = self.run_()
        i = self.slip(r)["id"]
        line = lambda k, **kw: [0, 0, {"kind": k, "name": k, **kw}]
        self.save("payroll.slip", {"line_ids": [line("ot", hours=8, times=3), line("exempt", amount=500), line("deduct", amount=1000)]}, i)
        s = self.slip(r)
        self.assertEqual((s["ot_pay"], s["taxable"], s["gross"], s["other_deduct"]), (3000, 35000, 35500, 1000))
        self.assertEqual(s["net"], round(35500 - 875 - s["tax"] - 1000, 2))
        self.save("payroll.slip.line", {"amount": 0}, s["line_ids"][2]["id"])      # แก้บรรทัดตรงๆ ก็คิดใหม่
        self.assertEqual(self.slip(r)["other_deduct"], 0)
        self.bad("ติดลบ", self.save, "payroll.slip.line", {"amount": -1}, s["line_ids"][1]["id"])
        self.call("payroll.slip", "unlink", ids=[i])
        self.assertEqual(self.get("payroll.run", r)["net"], 0)

    def test_deductions_and_exemptions(self):
        self.contract(deduction=39500)
        self.assertEqual(self.slip(self.run_())["tax"], 0)

    def test_untaxed_and_uninsured(self):
        self.contract(100000, taxed=False, sso=False)
        s = self.slip(self.run_())
        self.assertEqual((s["tax"], s["sso"], s["sso_employer"], s["net"]), (0, 0, 0, 100000))

    def test_opening_balances(self):
        """เริ่มใช้ ก.ค.: จ่ายไปแล้ว 180,000 หักภาษีแล้ว 987.48 -> เหลือ (1,975 - 987.48) / 6"""
        self.contract(opening_year=2026, opening_income=180000, opening_tax=987.48, opening_sso=5250)
        s = self.slip(self.run_("2026-07"))
        self.assertEqual((s["tax"], s["ytd_income"], s["ytd_sso"]), (164.59, 210000, 6125))

    def test_contract_change_inside_a_month(self):
        """เม.ย. 15 วัน x 30,000 และ 15 วัน x 60,000: ประกันสังคมรวมไม่เกิน 875"""
        self.contract(date_end="2026-04-15")
        self.contract(60000, "2026-04-16")
        r = self.run_("2026-04")
        a, b = self.slip(r, 0), self.slip(r, 1)
        self.assertEqual((a["wage"], b["wage"], a["sso"] + b["sso"]), (15000, 30000, 875))
        self.assertGreater(b["tax"], a["tax"])
        self.act("payroll.run", r, "action_done")
        # รวมทั้งปี 45,000 + 60,000 x 8 = 525,000 - 100,000 - 60,000 - 7,875 = 357,125 -> 13,212.50
        for m in range(5, 13):
            r = self.run_(f"2026-{m:02d}", done=True)
        self.assertEqual(self.slip(r)["ytd_tax"], 13212.5)

    def test_booking_paying_and_undoing(self):
        self.contract()
        r = self.run_()
        R = "payroll.run"
        self.bad("สถานะปัจจุบัน", self.act, R, r, "action_pay")
        self.act(R, r, "action_done")
        self.assertEqual({k: v for k, v in self.accounts().items() if v},
                         {"5200": 30000, "5210": 875, "2150": -1750, "2160": -164.58, "2180": -28960.42})
        for m in ("action_draft", "action_reverse"):
            self.bad("รอบเงินเดือน", self.act, "account.move", self.get(R, r)["entry_id"][0], m)
        self.bad("แก้ไขไม่ได้", self.save, "payroll.slip", {"line_ids": []}, self.slip(r)["id"])
        self.bad("ลบรอบ", self.app.run, 1, lambda e: e.sudo()[R].browse(r).unlink())
        self.act(R, r, "action_reopen")
        self.assertFalse(any(self.accounts().values()))
        self.bad("ลบรอบ", self.call, R, "unlink", ids=[r])
        for m in ("action_done", "action_pay", "action_remit_sso", "action_remit_tax"):
            self.act(R, r, m)
        self.bad("ไปแล้ว", self.act, R, r, "action_remit_tax")
        self.bad("สถานะปัจจุบัน", self.act, R, r, "action_reopen")
        a = self.accounts()
        self.assertEqual((a["2150"] if "2150" in a else 0, a.get("2180", 0), a["1020"]), (0, 0, -30875))
        self.balanced()
        self.act(R, r, "action_undo_pay")
        self.assertEqual((self.state(R, r), self.accounts()["2180"]), ("done", -28960.42))
        self.balanced()

    def test_order_of_months(self):
        self.contract()
        a, b = self.run_("2026-01"), self.run_("2026-02")
        self.bad("ก่อนหน้า", self.act, "payroll.run", b, "action_done")
        self.act("payroll.run", a, "action_done")
        self.act("payroll.run", b, "action_done")
        self.bad("หลังจากนี้", self.act, "payroll.run", a, "action_reopen")
        self.bad("อยู่แล้ว", self.run_, "2026-02")
        self.act("payroll.run", b, "action_reopen")
        self.act("payroll.run", a, "action_reopen")
        self.act("payroll.run", a, "action_done")

    def test_older_month_after_newer(self):
        self.contract()
        b = self.run_("2026-02", done=True)
        a = self.run_("2026-01")
        self.bad("หลังจากนี้", self.act, "payroll.run", a, "action_done")
        for m in ("action_pay", "action_remit_sso", "action_undo_pay"):
            self.act("payroll.run", b, m)
        self.assertIsNone(self.get("payroll.run", b)["sso_entry_id"])       # ยกเลิกการจ่ายถอยการนำส่งด้วย
        self.act("payroll.run", b, "action_reopen")
        self.assertFalse(any(self.accounts().values()))

    def test_refusals(self):
        r = self.run_(fill=False)
        self.bad("ไม่มีพนักงาน", self.act, "payroll.run", r, "action_fill")
        self.contract()
        self.bad("ยังไม่มีสลิป", self.act, "payroll.run", r, "action_done")
        self.act("payroll.run", r, "action_fill")
        i = self.slip(r)["id"]
        self.save("payroll.slip", {"line_ids": [[0, 0, {"kind": "deduct", "name": "x", "amount": 99999}]]}, i)
        self.bad("หักมากกว่า", self.act, "payroll.run", r, "action_done")
        self.save("payroll.run", {"date_pay": "2026-01-30"}, r)
        for v, t in (({"date_pay": "2025-12-31"}, "ไม่ก่อน"), ({"date_pay": "2027-01-05"}, "ปีเดียวกับ"),
                     ({"journal_id": self.rows("account.journal", [("type", "=", "sale")])[0]["id"]}, "เงินสด")):
            self.bad(t, self.save, "payroll.run", v, r)
        self.call("payroll.run", "unlink", ids=[r])
        e = self.save("hr.employee", {"name": "ศูนย์"})
        self.app.conn.execute("DELETE FROM hr_contract")
        self.contract(0, emp=e)
        self.bad("ไม่มียอด", self.act, "payroll.run", self.run_("2026-03"), "action_done")
        for v, t in (({"wage": -1}, "ติดลบ"), ({"date_end": "2025-01-01"}, "ไม่ก่อน"), ({"citizen_id": "12"}, "13 หลัก"), ({}, "สัญญาอื่น")):
            self.bad(t, self.save, "hr.contract", {"employee_id": e, "wage": 1, "date_start": "2026-02-01", **v})
        self.bad("ฐานต่ำสุด", self.save, "payroll.sso", {"date": "2040-01-01", "wage_min": 5, "wage_max": 1})
        self.bad("ขั้นภาษี", self.save, "payroll.bracket", {"above": 9, "rate": 101})
        self.bad("ลดหย่อน", self.save, "res.company", {"pit_personal": -1}, 1)

    def test_nothing_to_remit(self):
        self.contract(10000, sso=False)
        r = self.run_(done=True)
        self.act("payroll.run", r, "action_pay")
        self.bad("ไม่มียอด", self.act, "payroll.run", r, "action_remit_sso")

    def test_input_changes_after_filling_must_be_reviewed(self):
        c = self.contract(31000)
        r = self.run_()
        self.save("hr.contract", {"date_end": "2026-01-10"}, c)
        self.bad("ลูกน้อง", self.act, "payroll.run", r, "action_done")
        self.assertEqual(self.slip(r)["wage"], 31000)          # ยังไม่เปลี่ยนจนกว่าจะกดคำนวณ
        self.contract(62000, "2026-01-11")
        self.bad("กด “ดึง", self.act, "payroll.run", r, "action_done")
        self.act("payroll.run", r, "action_fill")
        self.act("payroll.run", r, "action_done")
        self.assertEqual(self.get("payroll.run", r)["gross"], 10000 + 42000)

    def test_slips_follow_contracts(self):
        c = self.contract()
        self.contract(emp=self.e_boss)
        r = self.run_()
        self.save("hr.contract", {"date_start": "2026-03-01"}, c)
        self.bad("ลูกน้อง", self.act, "payroll.run", r, "action_done")
        self.act("payroll.run", r, "action_fill")
        self.assertEqual([s["employee_id"][0] for s in self.rows("payroll.slip", fields=["employee_id"])], [self.e_boss])
        self.bad("โดยตรงไม่ได้", self.save, "hr.contract", {"employee_id": self.e_boss}, c)

    def test_left_out_on_purpose_is_logged(self):
        self.contract()
        self.contract(emp=self.e_boss)
        r = self.run_()
        self.call("payroll.slip", "unlink", ids=[self.slip(r, 0)["id"]])
        self.app.conn.execute("UPDATE hr_contract SET create_date='2025-01-01 00:00:00'")
        self.act("payroll.run", r, "action_done")
        self.assertTrue(any("ไม่มีสลิปของ ลูกน้อง" in m["body"] for m in self.call("payroll.run", "messages", ids=[r])))

    def test_bonus_after_too_much_tax_was_withheld(self):
        """60,000 ม.ค.-มิ.ย. แล้วเลิกจ้าง หักเกินไปแล้ว เงินพิเศษเดือนสุดท้ายต้องไม่ถูกหักเพิ่ม"""
        c = self.contract(60000)
        for m in range(1, 6):
            self.run_(f"2026-{m:02d}", done=True)
        self.save("hr.contract", {"date_end": "2026-06-30"}, c)
        r = self.run_("2026-06")
        self.save("payroll.slip", {"line_ids": [[0, 0, {"kind": "bonus", "name": "x", "amount": 50000}]]}, self.slip(r)["id"])
        s = self.slip(r)
        self.assertEqual((s["tax"], s["tax_once"]), (0, 0))

    def late(self):
        """โอที 8 ชม. วันที่ 20 ม.ค. ขอไว้แต่ยังไม่อนุมัติ"""
        a = self.save("hr.attendance", {"employee_id": self.e_worker, "check_in": "2026-01-20 08:00", "check_out": "2026-01-20 20:00", "ot_hours": 8})
        self.act("hr.attendance", a, "action_request")
        return a

    def test_late_approval_is_carried_once(self):
        self.contract()
        a = self.late()
        v = self.save("hr.leave", {"employee_id": self.e_worker, "type": "unpaid", "date_from": "2026-01-29", "date_to": "2026-02-02"})
        self.act("hr.leave", v, "action_submit")
        self.run_("2026-01", done=True)
        self.act("hr.attendance", a, "action_approve")
        self.act("hr.leave", v, "action_approve")
        s = self.slip(self.run_("2026-02", done=True))
        self.assertEqual((s["ot_hours"], s["leave_days"]), (8, 3))      # ลา พฤ ศ ของ ม.ค. และ จ ของ ก.พ.
        s = self.slip(self.run_("2026-03"))
        self.assertEqual((s["ot_hours"], s["leave_days"]), (0, 0))

    def test_overtime_is_paid_by_one_company(self):
        self.contract()
        self.act("hr.attendance", self.late(), "action_approve")
        first = self.slip(self.run_())["ot_hours"]
        self.switch(self.second_company())
        self.contract(24000)
        self.assertEqual((first, self.slip(self.run_())["ot_hours"]), (8, 0))

    def test_only_admin_links_accounts(self):
        E = "hr.employee"
        self.bad("แก้ที่นี่ไม่ได้", self.save, E, {"user_id": self.hr}, self.e_boss, uid=self.hr)
        self.bad("ผู้ดูแลระบบ", self.save, E, {"name": "x", "user_id": self.hr}, uid=self.hr)
        self.save(E, {"job": "ก"}, self.e_boss, uid=self.hr)
        self.assertIsNone(self.get(E, self.call(E, "copy", ids=[self.e_boss]))["user_id"])

    def test_month_default_and_onchange(self):
        d = self.call("payroll.run", "onchange", vals={"date_from": "2028-02-10"}, field="date_from")
        self.assertEqual(d, {"date_pay": "2028-02-29"})
        self.assertEqual(self.call("payroll.run", "view_slips", ids=[self.run_(fill=False)])["model"], "payroll.slip")

    def test_who_sees_what(self):
        self.contract()
        self.contract(50000, emp=self.e_boss)
        r = self.run_()
        see = lambda u: self.total("payroll.slip", uid=u)
        self.assertEqual([see(u) for u in (self.worker, self.boss, self.hr, self.acct, self.pay)], [0, 0, 0, 0, 2])
        self.act("payroll.run", r, "action_done", uid=self.pay)
        self.assertEqual([see(u) for u in (self.worker, self.boss, self.hr, self.acct, self.pay)], [1, 1, 0, 0, 2])
        mine = self.rows("payroll.slip", uid=self.worker, fields=["net", "employee_id"])[0]
        self.assertEqual(mine["employee_id"][0], self.e_worker)
        theirs = next(x["id"] for x in self.rows("payroll.slip") if x["id"] != mine["id"])
        with self.assertRaises(AccessError):
            self.call("payroll.slip", "form_read", uid=self.worker, ids=[theirs])
        for m in ("hr.contract", "payroll.run"):
            with self.assertRaises(AccessError):
                self.rows(m, uid=self.hr)
        with self.assertRaises(AccessError):
            self.act("payroll.run", r, "action_reopen", uid=self.worker)
        self.assertEqual(self.total("hr.leave", uid=self.pay), 0)
        self.assertIn("สลิปของฉัน", [i["name"] for a in self.app.run(self.worker, self.app.session_info)["menus"] for i in a["items"]])


class TestAttendance(Staff):
    def test_punching(self):
        A = "hr.attendance"
        self.assertIsNone(self.call(A, "status", uid=self.hr))
        self.bad("ยังไม่ผูก", self.call, A, "punch", uid=self.hr)
        at = lambda t: mock.patch.object(Env, "now", staticmethod(lambda: t))
        with at("2026-03-02 08:00:00"):
            self.assertEqual(self.call(A, "punch", uid=self.worker), {"since": "2026-03-02 08:00:00"})
            self.bad("เพิ่งลงเวลา", self.call, A, "punch", uid=self.worker)
        with at("2026-03-02 08:00:59"):
            self.bad("เพิ่งลงเวลา", self.call, A, "punch", uid=self.worker)
        with at("2026-03-02 17:30:00"):
            self.assertEqual(self.call(A, "punch", uid=self.worker), {"since": ""})
        a = self.rows(A, fields=["hours", "date"])[0]
        self.assertEqual((a["hours"], a["date"]), (9.5, "2026-03-02"))
        with at("2026-03-03 08:00:00"):
            self.call(A, "punch", uid=self.worker)
        with at("2026-03-05 08:00:00"):
            self.bad("ยังไม่ได้ลงเวลาออก", self.call, A, "punch", uid=self.worker)

    def test_overtime_approval(self):
        A = "hr.attendance"
        a = self.save(A, {"employee_id": self.e_worker, "check_in": "2026-03-02T08:00", "check_out": "2026-03-02T19:00"})
        self.assertEqual(self.get(A, a)["check_in"], "2026-03-02 08:00:00")
        self.bad("กรอกชั่วโมง", self.act, A, a, "action_request", uid=self.worker)
        self.bad("แก้ที่นี่ไม่ได้", self.save, A, {"check_in": "2026-03-02 06:00"}, a, uid=self.worker)
        self.save(A, {"ot_hours": 2}, a, uid=self.worker)
        self.bad("ไม่ได้รออนุมัติ", self.act, A, a, "action_approve")
        self.act(A, a, "action_request", uid=self.worker)
        self.bad("ไปแล้ว", self.act, A, a, "action_request", uid=self.worker)
        self.bad("อนุมัติของตัวเอง", self.act, A, a, "action_approve", uid=self.worker)
        self.bad("ส่งขอโอทีแล้ว", self.save, A, {"ot_hours": 9}, a, uid=self.worker)
        self.act(A, a, "action_approve", uid=self.boss)
        self.bad("ส่งขอโอทีแล้ว", self.save, A, {"ot_hours": 9}, a, uid=self.worker)
        b = self.save(A, {"employee_id": self.e_boss, "check_in": "2026-03-02 08:00", "check_out": "2026-03-02 19:00", "ot_hours": 1})
        self.act(A, b, "action_request")
        self.bad("อนุมัติของตัวเอง", self.act, A, b, "action_refuse", uid=self.boss)
        self.act(A, b, "action_refuse", uid=self.hr)
        self.assertEqual(self.state(A, b, "ot_state"), "refused")
        self.assertEqual([self.total(A, uid=u) for u in (self.worker, self.boss, self.pay, self.user("x"))], [1, 2, 0, 0])

    def test_bad_times(self):
        mk = lambda a, b, **k: self.save("hr.attendance", {"employee_id": self.e_worker, "check_in": a, "check_out": b, **k})
        mk("2026-03-02 08:00", "2026-03-02 17:00")
        self.bad("24 ชั่วโมง", mk, "2026-03-04 08:00", "2026-03-04 07:00")
        self.bad("24 ชั่วโมง", mk, "2026-03-04 08:00", "2026-03-06 07:00")
        self.bad("ไม่เกินชั่วโมง", mk, "2026-03-04 08:00", "2026-03-04 09:00", ot_hours=2)
        self.bad("ซ้อน", mk, "2026-03-02 16:00", "2026-03-02 18:00")
        self.bad("ซ้อน", mk, "2026-03-01 16:00", None)
        self.bad("วันเวลา", mk, "เมื่อวาน", None)
        mk("2026-03-02 17:00", None)


class TestExpense(Staff):
    def claim(self, amount=500, uid=None, **kw):
        c = self.rows("expense.category", [("name", "=", "ค่าเดินทาง")])[0]["id"]
        return self.save("expense.claim", {"title": "ไปพบลูกค้า", "line_ids": [[0, 0, {"category_id": c, "name": "แท็กซี่", "amount": amount}]], **kw}, uid=uid or self.worker)

    def test_full_path(self):
        C = "expense.claim"
        c = self.claim()
        self.assertEqual(self.get(C, c)["employee_id"][0], self.e_worker)
        self.act(C, c, "action_submit", uid=self.worker)
        self.bad("ไปแล้ว", self.act, C, c, "action_submit", uid=self.worker)
        self.bad("แก้ไขไม่ได้", self.save, C, {"title": "x"}, c, uid=self.worker)
        self.bad("ของตัวเอง", self.act, C, c, "action_approve", uid=self.worker)
        self.bad("สถานะปัจจุบัน", self.act, C, c, "action_post", uid=self.acct)
        self.act(C, c, "action_approve", uid=self.boss)
        self.bad("ฝ่ายบัญชี", self.act, C, c, "action_post", uid=self.worker)
        self.bad("ยังไม่ได้ลงบัญชี", self.act, C, c, "action_undo", uid=self.acct)
        self.act(C, c, "action_post", uid=self.acct)
        self.assertEqual((self.accounts()["5500"], self.accounts()["2190"]), (500, -500))
        self.act(C, c, "action_pay", uid=self.acct)
        self.assertEqual((self.accounts().get("2190", 0), self.accounts()["1020"]), (0, -500))
        self.act(C, c, "action_undo", uid=self.acct)
        self.assertEqual((self.state(C, c), self.accounts()["2190"]), ("posted", -500))
        self.act(C, c, "action_undo", uid=self.acct)
        self.assertEqual((self.state(C, c), any(self.accounts().values())), ("approved", False))
        self.bad("ออกเลขที่", self.app.run, 1, lambda e: e.sudo()[C].browse(c).unlink())
        self.balanced()

    def test_refused_claim_can_be_fixed(self):
        C = "expense.claim"
        c = self.claim()
        self.act(C, c, "action_submit", uid=self.worker)
        self.act(C, c, "action_refuse", uid=self.hr)
        self.save(C, {"title": "แก้แล้ว"}, c, uid=self.worker)
        self.act(C, c, "action_submit", uid=self.worker)
        self.assertEqual(self.state(C, c), "wait")

    def test_pay_needs_a_cash_journal(self):
        C = "expense.claim"
        c = self.claim(uid=1, employee_id=self.e_worker, journal_id=None)
        for m in ("action_submit", "action_approve", "action_post"):
            self.act(C, c, m)
        self.bad("เลือกช่องทาง", self.act, C, c, "action_pay")
        x = self.get(C, c)
        self.bad("แก้ที่นี่ไม่ได้", self.save, C, {"title": "x"}, c, uid=self.acct)
        self.bad("แก้ไขไม่ได้", self.save, C, {"line_ids": [[2, x["line_ids"][0]["id"]]]}, c, uid=self.acct)
        self.bad("แก้ไขไม่ได้", self.save, "expense.line", {"amount": 1}, x["line_ids"][0]["id"], uid=self.acct)
        self.save(C, {"journal_id": self.rows("account.journal", [("type", "=", "cash")])[0]["id"]}, c, uid=self.acct)
        self.act(C, c, "action_pay", uid=self.acct)

    def test_sent_back_after_approval(self):
        C = "expense.claim"
        c = self.claim()
        self.act(C, c, "action_submit", uid=self.worker)
        self.act(C, c, "action_approve", uid=self.boss)
        self.bad("ฝ่ายบัญชี", self.act, C, c, "action_refuse", uid=self.worker)
        self.act(C, c, "action_refuse", uid=self.acct)
        self.save(C, {"date": "2026-01-01"}, c, uid=self.worker)

    def test_receipts_stay_on_a_sent_claim(self):
        C = "expense.claim"
        c = self.claim()
        f = self.call(C, "attach", uid=self.worker, ids=[c], name="r.pdf", data="aGk=")[0]["id"]
        self.act(C, c, "action_submit", uid=self.worker)
        self.bad("แก้ไขไม่ได้", self.call, C, "detach", uid=self.worker, ids=[c], file=f)
        self.assertEqual(len(self.call(C, "attach", uid=self.worker, ids=[c], name="b.pdf", data="aGk=")), 2)

    def test_privacy_and_checks(self):
        a, b = self.claim(), self.claim(uid=self.boss)
        self.assertEqual([self.total("expense.claim", uid=u) for u in (self.worker, self.boss, self.hr, self.acct)], [1, 2, 2, 2])
        self.bad("มากกว่า 0", self.claim, 0)
        e = self.save("expense.claim", {"title": "ว่าง"}, uid=self.worker)
        self.bad("เพิ่มรายการ", self.act, "expense.claim", e, "action_submit", uid=self.worker)
        self.call("expense.claim", "unlink", uid=self.worker, ids=[e])


class TestRecruit(Staff):
    def test_hire(self):
        j = self.save("hr.job", {"name": "ช่าง", "openings": 2})
        a, b = (self.save("hr.applicant", {"name": n, "job_id": j, "email": "a@b.co"}) for n in "กข")
        e = self.act("hr.applicant", a, "action_hire")["id"]
        self.assertEqual((self.get("hr.employee", e)["job"], self.get("hr.applicant", a)["stage_id"][1]), ("ช่าง", "รับเข้าทำงาน"))
        for m in ("action_hire", "action_refuse"):
            self.bad("ไปแล้ว", self.act, "hr.applicant", a, m)
        self.act("hr.applicant", b, "action_refuse")
        self.assertEqual((self.get("hr.job", j)["hired"], self.get("hr.job", j)["waiting"]), (1, 0))
        self.act("hr.applicant", b, "action_restore")
        self.assertEqual(self.get("hr.job", j)["waiting"], 1)
        self.assertEqual(self.call("hr.job", "view_applicants", ids=[j])["defaults"], {"job_id": j})
        self.bad("ติดลบ", self.save, "hr.job", {"openings": -1}, j)
        with self.assertRaises(AccessError):
            self.rows("hr.applicant", uid=self.worker)


class TestFiles(Staff):
    def test_attach_read_remove(self):
        data = base64.b64encode(b"hello").decode()
        c = self.save("hr.contract", {"employee_id": self.e_worker, "wage": 1})
        f = self.call("hr.contract", "attach", uid=self.pay, ids=[c], name="../สัญญา:1.pdf", data=data)
        self.assertEqual((f[0]["name"], f[0]["size"], f[0]["mine"]), (".._สัญญา_1.pdf", 5, True))
        self.assertEqual(self.app.download(self.pay, f[0]["id"]), (".._สัญญา_1.pdf", b"hello"))
        with self.assertRaises(AccessError):
            self.app.download(self.worker, f[0]["id"])
        with self.assertRaises(AccessError):
            self.call("hr.contract", "files", uid=self.worker, ids=[c])
        with self.assertRaises(AccessError):
            self.rows("ir.attachment")
        self.bad("ไม่พบ", self.app.download, 1, 999)
        other = self.user("pay2", grp_payroll=True)
        with self.assertRaises(AccessError):
            self.call("hr.contract", "detach", uid=other, ids=[c], file=f[0]["id"])
        self.bad("ไม่ได้อยู่ใน", self.call, "hr.contract", "detach", ids=[self.contract(emp=self.e_boss)], file=f[0]["id"])
        self.assertEqual(self.call("hr.contract", "detach", uid=self.pay, ids=[c], file=f[0]["id"]), [])

    def test_bad_files_and_limits(self):
        up = lambda n, d: self.call("res.partner", "attach", ids=[self.cust], name=n, data=d)
        self.bad("ไม่ถูกต้อง", up, "a", "***")
        self.bad("ไม่ถูกต้อง", up, "a", None)
        self.bad("ว่าง", up, "a", "")
        self.bad("ว่าง", up, " ", "aGk=")
        for i in range(50):
            up(f"{i}.txt", "aGk=")
        self.bad("50 ไฟล์", up, "x", "aGk=")
        self.call("res.partner", "unlink", ids=[self.cust])
        self.assertEqual(self.app.conn.execute("SELECT COUNT(*) FROM ir_attachment").fetchone()[0], 0)

    def test_models_without_history(self):
        t = self.save("res.partner.category", {"name": "ก"})
        f = self.call("res.partner.category", "attach", ids=[t], name="a", data="aGk=")
        self.assertEqual(self.call("res.partner.category", "detach", ids=[t], file=f[0]["id"]), [])


class TestMeeting(Staff):
    def test_privacy_and_owner(self):
        E = "calendar.event"
        a = self.save(E, {"name": "ลับ", "private": True, "user_ids": [self.boss]}, uid=self.worker)
        self.save(E, {"name": "เปิด"}, uid=self.worker)
        self.assertEqual([self.total(E, uid=u) for u in (self.worker, self.boss, self.hr)], [2, 2, 1])
        self.bad("ผู้นัดหมาย", self.save, E, {"name": "x"}, a, uid=self.boss)
        self.bad("หลังเวลาเริ่ม", self.save, E, {"start": "2026-01-01 10:00", "stop": "2026-01-01 09:00"}, a, uid=self.worker)
        self.save(E, {"start": "2026-01-01 10:00", "stop": "2026-01-03 09:00"}, a, uid=self.worker)
        x = self.call(E, "form_read", uid=self.worker, ids=[a])
        self.assertEqual((x["date"], x["date_stop"]), ("2026-01-01", "2026-01-03"))
        self.save(E, {"stop": "2026-01-02 00:00"}, a, uid=self.worker)      # จบเที่ยงคืน = ยังเป็นวันก่อนหน้า
        self.assertEqual(self.call(E, "form_read", uid=self.worker, ids=[a])["date_stop"], "2026-01-01")
        b = self.rows(E, [("name", "=", "เปิด")])[0]["id"]
        self.bad("ผู้นัดหมาย", self.call, E, "attach", uid=self.boss, ids=[b], name="x", data="aGk=")

    def test_owner_deleted(self):
        E, u = "calendar.event", self.user("gone")
        a = self.save(E, {"name": "ลับ", "private": True}, uid=u)
        self.assertEqual(self.total(E), 0)
        self.app.run(1, lambda e: e["res.users"].browse(u).unlink())
        self.assertEqual((self.total(E), self.total(E, uid=self.boss)), (1, 0))
        self.call(E, "unlink", ids=[a])

    def test_time_with_a_zone_is_stored_as_local(self):
        a = self.save("calendar.event", {"name": "x", "start": "2026-01-01T03:00:00Z", "stop": "2026-01-02T03:00:00.5+00:00"})
        local = lambda s: datetime.datetime.fromisoformat(s).astimezone().replace(tzinfo=None).isoformat(sep=" ")
        self.assertEqual(self.get("calendar.event", a)["start"], local("2026-01-01T03:00:00+00:00"))
        self.bad("วันเวลา", self.save, "calendar.event", {"start": "0001-01-01T00:00:00+14:00"}, a)


if __name__ == "__main__":
    unittest.main()
