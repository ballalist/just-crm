"""เทสต์แกนกลาง: erp/orm.py erp/app.py erp/mail.py addons/base.py run.py tools/"""
import contextlib
import http.client
import io
import json
import os
import runpy
import smtplib
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import date
from email import message_from_bytes, policy
from pathlib import Path
from unittest import mock

from test_erp import Base

import erp.app as appmod
from erp import mail as mailmod
from erp.app import App, load_modules, serve
from erp.orm import AccessError, Env, UserError, action, money

ROOT = Path(__file__).resolve().parent.parent
YEAR = str(date.today().year)


class Core(Base):
    def env(self, uid=None, su=True):
        return Env(self.app.reg, self.app.conn, uid, su)

    def total(self, model, domain=(), uid=1):
        return self.call(model, "search_read", uid=uid, domain=list(domain))["total"]

    def group(self, access=(), rules=(), name="g"):
        """access: (model, 'rcwd') rules: (model, domain)"""
        flag = {"r": "can_read", "c": "can_create", "w": "can_write", "d": "can_delete"}
        return self.save("res.groups", {
            "name": name,
            "access_ids": [[0, 0, {"model": m, **{f: k in modes for k, f in flag.items()}}] for m, modes in access],
            "rule_ids": [[0, 0, {"model": m, "domain": json.dumps(d)}] for m, d in rules]})

    def builtin(self, group, model, modes):
        return self.save("ir.access", {"builtin": group, "model": model, "can_read": "r" in modes, "can_create": "c" in modes,
                                       "can_write": "w" in modes, "can_delete": "d" in modes})

    def info(self, uid):
        return self.app.run(uid, self.app.session_info)

    def denied(self, *a, **k):
        with self.assertRaises(AccessError, msg=(a, k)):
            self.call(*a, **k)

    def refused(self, pattern, *a, **k):
        with self.assertRaisesRegex(UserError, pattern):
            self.call(*a, **k)


# ---------------------------------------------------------------- สิทธิ์
class TestPermissions(Core):
    def test_builtin_row_replaces_modes(self):
        u = self.user("seller", grp_sales=True)
        lead = self.save("crm.lead", {"name": "x"}, uid=u)
        self.builtin("sales", "crm.lead", "r")
        self.assertEqual(self.total("crm.lead", uid=u), 1)
        self.denied("crm.lead", "save", uid=u, vals={"name": "y"})
        self.denied("crm.lead", "save", uid=u, ids=[lead], vals={"name": "y"})
        self.denied("crm.lead", "unlink", uid=u, ids=[lead])
        self.denied("crm.lead", "action_won", uid=u, ids=[lead])
        self.assertEqual(self.info(u)["models"]["crm.lead"]["can"], {"c": False, "r": True, "w": False, "d": False})
        self.save("crm.lead", {"name": "admin ไม่ถูกจำกัด"}, lead)
        self.assertTrue(self.info(1)["models"]["crm.lead"]["can"]["d"])

    def test_builtin_row_removes_everything_and_menus_follow(self):
        u = self.user("seller", grp_sales=True)
        items = lambda: [i.get("model") for a in self.info(u)["menus"] for i in a["items"]]
        self.assertIn("crm.lead", items())
        self.builtin("sales", "crm.lead", "")
        self.assertNotIn("crm.lead", items())
        self.assertNotIn("crm.lead", self.info(u)["models"])
        for m, a in (("search_read", {}), ("read_group", {"groupby": "stage_id"}), ("name_search", {}), ("default_get", {}),
                     ("onchange", {"vals": {}, "field": "name"}), ("save", {"vals": {"name": "x"}})):
            self.denied("crm.lead", m, uid=u, **a)

    def test_builtin_everyone(self):
        u = self.user("plain")
        self.assertEqual(self.total("res.partner", uid=u), 2)
        self.builtin("*", "res.partner", "")
        self.denied("res.partner", "search_read", uid=u)
        self.assertEqual(self.total("res.partner"), 2)

    def test_builtin_row_gives_group_new_model(self):
        """สิทธิ์เดิมของกลุ่มคือ "ไม่มี" แทนที่ด้วย "ดู" ก็ต้องดูได้"""
        u = self.user("stocker", grp_stock=True)
        self.denied("crm.lead", "search_read", uid=u)
        self.builtin("stock", "crm.lead", "r")
        self.assertEqual(self.total("crm.lead", uid=u), 0)

    def test_custom_group_adds_access(self):
        u = self.user("plain")
        lead = self.save("crm.lead", {"name": "x"})
        self.denied("crm.lead", "search_read", uid=u)
        g = self.group([("crm.lead", "r")])
        g2 = self.group([("crm.lead", "w")], name="g2")
        self.save("res.users", {"group_ids": [g]}, u)
        self.assertEqual(self.total("crm.lead", uid=u), 1)
        self.denied("crm.lead", "save", uid=u, ids=[lead], vals={"name": "y"})
        crm = [a for a in self.info(u)["menus"] if a["id"] == "crm"]
        self.assertEqual([i["model"] for i in crm[0]["items"]], ["crm.lead"])
        self.save("res.users", {"group_ids": [g, g2]}, u)
        self.save("crm.lead", {"name": "y"}, lead, uid=u)
        self.denied("crm.lead", "save", uid=u, vals={"name": "z"})
        self.denied("crm.lead", "unlink", uid=u, ids=[lead])
        self.save("res.users", {"group_ids": []}, u)
        self.denied("crm.lead", "search_read", uid=u)

    def test_menus_are_never_empty(self):
        """แอปที่ไม่เหลือเมนูย่อยให้เปิดต้องไม่แสดง"""
        u = self.user("plain")
        self.builtin("*", "res.partner", "")
        self.builtin("*", "res.partner.category", "")
        self.assertEqual([a["id"] for a in self.info(u)["menus"] if not a["items"]], [])

    def test_access_row_validation(self):
        g = self.group()
        for vals in ({"model": "crm.lead"}, {"model": "crm.lead", "group_id": g, "builtin": "sales"},
                     {"model": "nope", "group_id": g}, {"group_id": g},
                     *({"model": m, "group_id": g, k: True} for m in ("res.users", "res.groups", "ir.access", "ir.rule", "mail.outbox")
                       for k in ("can_create", "can_write", "can_delete"))):
            with self.assertRaises(UserError, msg=vals):
                self.save("ir.access", vals)
        self.assertEqual(self.total("ir.access"), 0)
        for d in ("", "x", "[1]", '[["nope","=",1]]', '[["password","=","a"]]'):
            with self.assertRaises(UserError, msg=d):
                self.save("ir.rule", {"group_id": g, "model": "res.users", "domain": d})

    def test_rule_with_missing_operand_is_refused(self):
        """โมเดลที่มี active: เงื่อนไข active ที่ search เติมให้ ไปเป็นตัวถูกดำเนินการของ "|" ที่ขาดอยู่ ตอนตรวจ"""
        g = self.group()
        for model in ("sale.order", "crm.lead"):
            with self.subTest(model), self.assertRaises(UserError):
                self.save("ir.rule", {"group_id": g, "model": model, "domain": '["|",["user_id","=","@uid"]]'})

    def test_incomplete_rule_does_not_weaken_the_next_one(self):
        g = self.group(rules=[("crm.lead", [["user_id", "=", "@uid"]])])
        hid = self.save("crm.lead", {"name": "ลับ", "user_id": 1})
        rid = self.call("ir.rule", "search_read")["records"][0]["id"]
        try:
            self.save("ir.rule", {"domain": '["|",["id","!=",0]]'}, rid)
        except UserError:
            return
        self.save("ir.rule", {"group_id": g, "model": "crm.lead", "domain": '[["user_id","=","@uid"]]'})
        u = self.user("seller", grp_sales=True, group_ids=[g])
        self.assertNotIn(hid, [r["id"] for r in self.call("crm.lead", "search_read", uid=u)["records"]])

    def test_only_admin_manages_access(self):
        u = self.user("seller", grp_sales=True)
        g = self.group()
        for m, v in (("ir.access", {"group_id": g, "model": "crm.lead"}), ("ir.rule", {"group_id": g, "model": "crm.lead", "domain": "[]"}),
                     ("res.groups", {"name": "z"}), ("res.company", {"name": "z"})):
            self.denied(m, "save", uid=u, vals=v)
        for m in ("ir.access", "ir.rule", "res.groups", "mail.outbox", "ir.sequence", "ir.sequence.counter", "mail.message"):
            self.denied(m, "search_read", uid=u)
        self.denied("res.users", "save", uid=u, ids=[u], vals={"group_ids": [g]})

    def _rule_setup(self, model="crm.lead"):
        g = self.group(rules=[(model, [["user_id", "=", "@uid"]])])
        return self.user("seller", grp_sales=True, group_ids=[g])

    def test_rule_on_every_route(self):
        u = self._rule_setup()
        mine = self.save("crm.lead", {"name": "ของฉัน", "user_id": u})
        hid = self.save("crm.lead", {"name": "ลับ", "user_id": 1})
        rows = self.call("crm.lead", "search_read", uid=u, fields=["name"])
        self.assertEqual((rows["total"], [r["id"] for r in rows["records"]]), (1, [mine]))
        self.assertEqual(sum(g["count"] for g in self.call("crm.lead", "read_group", uid=u, groupby="stage_id")), 1)
        self.assertEqual(self.call("crm.lead", "name_search", uid=u, term="ลับ"), [])
        self.assertEqual(self.total("crm.lead", ["|", ["id", "=", hid], ["id", "!=", 0]], uid=u), 1)
        for m, a in (("form_read", {}), ("save", {"vals": {"name": "แฮก"}}), ("unlink", {}), ("copy", {}), ("messages", {}),
                     ("comment", {"body": "x"}), ("action_won", {}), ("action_lost", {}), ("view_orders", {})):
            self.denied("crm.lead", m, uid=u, ids=[hid], **a)
            self.denied("crm.lead", m, uid=u, ids=[mine, hid], **a) if m not in ("form_read", "save", "messages", "comment") else None
        self.assertEqual(self.get("crm.lead", hid)["name"], "ลับ")
        self.denied("crm.lead", "save", uid=u, vals={"name": "ให้คนอื่น", "user_id": 1})     # สร้างนอกขอบเขตไม่ได้
        self.denied("crm.lead", "save", uid=u, ids=[mine], vals={"user_id": 1})
        self.assertEqual(self.get("crm.lead", mine)["user_id"][0], u)
        self.act("crm.lead", mine, "action_lost", uid=u)        # เก็บเข้าคลังแล้วยังเข้าถึงได้
        self.call("crm.lead", "form_read", uid=u, ids=[mine])
        self.assertEqual(self.total("crm.lead"), 1)
        g = self.call("res.groups", "search_read")["records"][0]["id"]
        self.save("res.users", {"group_ids": [g]}, 1)
        self.assertEqual(self.total("crm.lead", [["active", "in", [True, False]]]), 2)      # ผู้ดูแลไม่ถูกจำกัด

    def test_rules_of_a_group_are_combined(self):
        u = self._rule_setup()
        g = self.call("res.groups", "search_read")["records"][0]["id"]
        self.save("ir.rule", {"group_id": g, "model": "crm.lead", "domain": '[["expected_revenue","<",100]]'})
        for n, v in (("ก", 50), ("ข", 500)):
            self.save("crm.lead", {"name": n, "user_id": u, "expected_revenue": v})
        self.assertEqual(self.total("crm.lead", uid=u), 1)

    def test_rule_dotted_domain_does_not_leak(self):
        u = self._rule_setup()
        hid = self.save("crm.lead", {"name": "ลับ", "user_id": 1, "partner_id": self.cust})
        so = self.act("crm.lead", hid, "action_quote")["id"]
        self.assertEqual(self.total("sale.order", [["id", "=", so]], uid=u), 1)
        self.assertEqual(self.total("sale.order", [["lead_id.name", "ilike", "ลับ"]], uid=u), 0)

    def test_default_get_label_does_not_leak(self):
        """พนักงานทั่วไปไม่มีสิทธิ์ดู hr.employee แต่ขอค่าตั้งต้นใบลาได้"""
        u = self.user("plain")
        e = self.save("hr.employee", {"name": "เงินเดือนลับ"})
        self.denied("hr.employee", "search_read", uid=u)
        try:
            out = self.call("hr.leave", "default_get", uid=u, defaults={"employee_id": e})
        except AccessError:
            return
        self.assertNotIn("เงินเดือนลับ", json.dumps(out, ensure_ascii=False))

    def test_rule_reference_and_onchange_do_not_leak(self):
        g = self.group(rules=[("product.product", [["list_price", "<", 1000]])])
        u = self.user("seller", grp_sales=True, group_ids=[g])
        hid = self.save("product.product", {"name": "สินค้าลับ", "list_price": 5000})
        self.denied("product.product", "form_read", uid=u, ids=[hid])
        try:
            out = self.call("sale.order.line", "onchange", uid=u, vals={"product_id": hid, "quantity": 1}, field="product_id")
        except AccessError:
            return
        self.assertNotIn("สินค้าลับ", json.dumps(out, ensure_ascii=False))

    def test_save_cannot_reference_hidden_row(self):
        g = self.group(rules=[("res.partner", [["supplier", "=", False]])])
        u = self.user("seller", grp_sales=True, group_ids=[g])
        self.denied("res.partner", "form_read", uid=u, ids=[self.vend])
        try:
            so = self.save("sale.order", {"partner_id": self.vend}, uid=u)
        except UserError:
            return
        d = self.call("sale.order", "form_read", uid=u, ids=[so])
        self.assertNotIn("ผู้ขาย ข", json.dumps(d, ensure_ascii=False))

    def test_rule_on_parent_covers_lines_read(self):
        u = self._rule_setup("sale.order")
        so = self.order()
        self.denied("sale.order", "form_read", uid=u, ids=[so])
        self.assertEqual(self.total("sale.order.line", uid=u), 0)

    def test_rule_on_parent_covers_lines_write(self):
        u = self._rule_setup("sale.order")
        so = self.order()
        lid = self.get("sale.order", so)["line_ids"][0]["id"]
        with contextlib.suppress(AccessError):
            self.save("sale.order.line", {"price_unit": 1}, lid, uid=u)
        with contextlib.suppress(AccessError):
            self.save("sale.order.line", {"order_id": so, "product_id": self.prod, "name": "แทรก"}, uid=u)
        o = self.get("sale.order", so)
        self.assertEqual((o["amount_untaxed"], len(o["line_ids"])), (500, 1))

    def test_rule_on_lines_does_not_break_parent_form(self):
        """บรรทัดที่ถูกซ่อนต้องหายไป ไม่ใช่ทำให้เปิดเอกสารแม่ไม่ได้"""
        g = self.group(rules=[("sale.order.line", [["price_unit", "<", 1000]])])
        u = self.user("seller", grp_sales=True, group_ids=[g])
        so = self.order()
        self.save("sale.order", {"line_ids": [[0, 0, {"product_id": self.prod, "name": "แพง", "price_unit": 5000}]]}, so)
        d = self.call("sale.order", "form_read", uid=u, ids=[so])
        self.assertEqual([l["price_unit"] for l in d["line_ids"]], [100])

    def test_dotted_domain_needs_model_access(self):
        u = self.user("plain")
        self.denied("hr.leave", "search_read", uid=u, domain=[["employee_id.phone", "ilike", "0"]])
        self.denied("hr.leave", "read_group", uid=u, domain=[["employee_id", "ilike", "x"]], groupby="state")

    def test_child_model_without_access_is_empty(self):
        so = self.order()
        self.builtin("account", "sale.order.line", "")
        u = self.user("acc", grp_account=True)
        d = self.call("sale.order", "form_read", uid=u, ids=[so])
        self.assertEqual((d["line_ids"], d["_locked"]), ([], "ดูได้อย่างเดียว"))

    def test_dashboard_follows_removed_access(self):
        so = self.order()
        self.act("sale.order", so, "action_confirm")
        u = self.user("seller", grp_sales=True)
        self.builtin("sales", "sale.order", "")
        self.denied("sale.order", "search_read", uid=u)
        try:
            out = self.call("board.dashboard", "data", uid=u)
        except AccessError:
            return
        self.assertNotIn(535, [t["value"] for t in out["tiles"]])

    def test_inactive_user_has_no_group(self):
        u = self.user("gone", grp_sales=True)
        self.save("res.users", {"active": False}, u)
        e = self.env(u, False)
        self.assertFalse(e.has_group("sales") or e.has_group("*"))
        self.assertFalse(self.env(None, False).has_group("*"))
        self.assertTrue(self.env().has_group("admin"))
        self.denied("res.partner", "search_read", uid=u)


# ---------------------------------------------------------------- RPC
class TestRpc(Core):
    def test_bad_requests(self):
        so = self.order()
        self.refused("รหัสรายการ", "sale.order", "form_read", ids=["1"])
        self.refused("รหัสรายการ", "sale.order", "form_read", ids=[True])
        self.refused("ไม่พบโมเดล", "nope", "search_read")
        self.refused("รูปแบบข้อมูล", "sale.order", "save", vals=[1])
        self.refused("ไม่พบฟิลด์", "sale.order", "save", vals={"zz": 1})
        for bad in ([5], [[0]], [[7, 0, {}]], [{"name": "x"}]):
            self.refused("รายการย่อย", "sale.order", "save", ids=[so], vals={"line_ids": bad})
        self.refused("โดยตรงไม่ได้", "sale.order", "save", ids=[so], vals={"line_ids": [[0, 0, {"price_subtotal": 1}]]})
        self.refused("โดยตรงไม่ได้", "account.move", "save", ids=[self.save("account.move", {"move_type": "entry"})], vals={"move_type": "in_invoice"})
        for m in ("search_read", "save", "unlink", "copy", "comment", "messages", "form_read"):
            self.refused("เรียกใช้ไม่ได้", "account.report", m)
        self.refused("หนึ่งรายการ", "sale.order", "form_read", ids=[])
        self.refused("ไม่พบ", "res.partner", "messages", ids=[9999])

    def test_comment_and_messages(self):
        self.refused("พิมพ์ข้อความ", "res.partner", "comment", ids=[self.cust], body="  ")
        msgs = self.call("res.partner", "comment", ids=[self.cust], body="ก" * 6000)
        self.assertEqual((len(msgs[0]["body"]), msgs[0]["kind"], msgs[0]["author_id"][0]), (5000, "comment", 1))
        self.save("res.partner", {"phone": "081"}, self.cust)
        self.assertIn("— → 081", self.call("res.partner", "messages", ids=[self.cust])[0]["body"])

    def test_readonly_and_line_routes(self):
        so = self.order()
        lid = self.get("sale.order", so)["line_ids"][0]["id"]
        self.save("sale.order.line", {"quantity": 2}, lid)
        self.assertEqual(self.get("sale.order", so)["amount_untaxed"], 200)
        self.refused("ทำสำเนาบรรทัด", "sale.order.line", "copy", ids=[lid])
        self.call("sale.order.line", "unlink", ids=[lid])
        self.assertEqual(self.get("sale.order", so)["amount_untaxed"], 0)
        with mock.patch.object(self.app.reg.models["res.partner"], "_readonly_fields", lambda s: {"phone"}):
            self.refused("แก้ที่นี่ไม่ได้: โทรศัพท์", "res.partner", "save", ids=[self.cust], vals={"phone": "1"})
            self.assertEqual(self.get("res.partner", self.cust)["_readonly"], ["phone"])

    def test_locked_parent_blocks_line_routes(self):
        so = self.order()
        lid = self.get("sale.order", so)["line_ids"][0]["id"]
        self.act("sale.order", so, "action_confirm")
        self.refused("ยืนยัน", "sale.order.line", "unlink", ids=[lid])
        self.refused("ยืนยัน", "sale.order.line", "save", vals={"order_id": so, "product_id": self.prod, "name": "แทรก"})
        self.refused("ยืนยัน", "sale.order", "unlink", ids=[so])
        draft = self.order()
        other = self.get("sale.order", draft)["line_ids"][0]["id"]
        self.refused("ยืนยัน", "sale.order.line", "save", ids=[other], vals={"order_id": so})      # ย้ายบรรทัดเข้าใบที่ล็อก
        self.assertEqual(len(self.get("sale.order", so)["line_ids"]), 1)

    def test_default_get_and_onchange_labels(self):
        d = self.call("sale.order", "default_get", defaults={"partner_id": self.cust, "x_unknown": 1})
        self.assertEqual((d["partner_id"], d["state"]), ([self.cust, "ลูกค้า ก"], "draft"))
        o = self.call("sale.order.line", "onchange", vals={"product_id": [self.prod, "โต๊ะ"], "quantity": 1}, field="product_id")
        self.assertEqual((o["price_unit"], o["tax_id"][1]), (100, "VAT 7% ขาย"))
        self.assertEqual(self.app._labels(self.env()["sale.order"], {"partner_id": [self.cust, "ปลอม"]})["partner_id"][1], "ลูกค้า ก")

    def test_limits(self):
        for i in range(12):
            self.save("res.partner", {"name": f"p{i}"})
        self.assertEqual(len(self.call("res.partner", "name_search")), 8)
        r = self.call("res.partner", "search_read", limit=5, offset=10, order="id")
        self.assertEqual((len(r["records"]), r["total"]), (4, 14))

    def test_negative_limit_does_not_lift_the_cap(self):
        self.app.conn.executemany("INSERT INTO res_partner (name, active) VALUES (?,1)", [(f"x{i}",) for i in range(120)])
        self.assertLessEqual(len(self.call("res.partner", "name_search", limit=-1)), 100)

    def test_every_field_can_be_sorted_and_grouped(self):
        for name, cls in self.app.reg.models.items():
            rec = self.env()[name]
            for n, f in ({} if cls._abstract else cls._fields).items():
                if f.store and not f.secret:
                    rec.search([], n + " desc", 1)
                    rec.read_group([], n)
                    rec.search([(n, "=", None)])

    def test_rollback_on_error(self):
        n = self.total("res.partner")

        def go(env):
            env["res.partner"].create({"name": "ชั่วคราว"})
            raise ZeroDivisionError
        with self.assertRaises(ZeroDivisionError):
            self.app.run(1, go)
        self.assertFalse(self.app.conn.in_transaction)
        self.assertEqual(self.total("res.partner"), n)
        with self.assertRaises(UserError):      # บรรทัดเสียทำให้ทั้งใบไม่ถูกบันทึก
            self.save("sale.order", {"partner_id": self.cust, "line_ids": [[0, 0, {"product_id": self.prod}]]})
        self.assertEqual(self.total("sale.order"), 0)
        self.refused("อ้างถึง", "sale.order", "save", vals={"partner_id": 9999})
        self.refused("“ชื่อเข้าใช้” ซ้ำ", "res.users", "save", vals={"name": "a", "login": " ADMIN ", "password": "12345"})

    def test_commit_already_ended(self):
        def go(env):
            env.conn.execute("COMMIT")
            raise UserError("x")
        with self.assertRaisesRegex(UserError, "^x$"):
            self.app.run(1, go)


# ---------------------------------------------------------------- ผู้ใช้และบริษัท
class TestUsers(Core):
    def test_password_rules(self):
        self.refused("5 ตัว", "res.users", "save", vals={"name": "a", "login": "a", "password": "1234"})
        self.refused("กรุณากรอก", "res.users", "save", vals={"name": "a", "login": "a"})
        u = self.user("abc")
        tok = self.app.login(" ABC ", "test-abc")
        self.assertEqual(self.app.uid_for(tok), u)
        self.save("res.users", {"name": "เปลี่ยนชื่อ", "password": ""}, u)
        self.assertEqual(self.app.uid_for(tok), u)
        self.save("res.users", {"password": "another"}, u)
        self.assertIsNone(self.app.uid_for(tok))
        tok = self.app.login("abc", "another")
        self.save("res.users", {"active": False}, u)
        self.assertIsNone(self.app.uid_for(tok))
        with self.assertRaises(UserError):
            self.app.login("abc", "another")
        self.refused("กรุณากรอก", "res.users", "copy", ids=[u])

    def test_secret_is_never_read(self):
        self.save("res.company", {"smtp_password": "ความลับมาก", "smtp_user": "u"}, 1)
        out = [self.get("res.company", 1), self.get("res.users", 1), self.info(1), self.call("res.company", "messages", ids=[1]),
               self.call("res.company", "search_read", fields=["name", "smtp_password"]), self.call("res.company", "default_get"),
               self.call("res.users", "search_read", fields=["password"])]
        text = json.dumps(out, ensure_ascii=False, default=str)
        self.assertNotIn("ความลับมาก", text)
        self.assertNotIn(self.env()["res.users"].browse(1)._row()["password"], text)
        for m, a in (("search_read", {"domain": [["smtp_password", "ilike", "ค"]]}), ("search_read", {"order": "smtp_password"}),
                     ("read_group", {"groupby": "smtp_password"}), ("name_search", {"domain": [["smtp_password", "!=", False]]})):
            self.refused(".", "res.company", m, **a)
        with self.assertRaises(UserError):
            self.call("res.users", "search_read", domain=[["current_company_id.smtp_password", "=", "x"]])

    def test_delete_user(self):
        u = self.user("abc")
        tok = self.app.login("abc", "test-abc")
        self.refused("ตัวเอง", "res.users", "unlink", ids=[1])
        self.call("res.users", "unlink", ids=[u])
        self.assertIsNone(self.app.uid_for(tok))
        boss = self.user("boss", grp_admin=True)
        self.call("res.users", "unlink", uid=boss, ids=[1])
        with self.assertRaisesRegex(UserError, "ผู้ดูแลระบบ"):       # คนสุดท้ายลบไม่ได้แม้เรียกจากระบบ
            self.app.run(None, lambda e: e.sudo()["res.users"].browse(boss).unlink())
        self.refused("ผู้ดูแลระบบ", "res.users", "save", uid=boss, ids=[boss], vals={"active": False})

    def test_sequence(self):
        nxt = lambda *a: self.app.run(1, lambda e: e["ir.sequence"].next(*a))
        self.app.run(None, lambda e: e.sudo()["ir.sequence"].create({"code": "T1", "name": "t", "prefix": "T{year}-", "padding": 3}))
        self.app.run(None, lambda e: e.sudo()["ir.sequence"].create({"code": "T2", "name": "t", "prefix": "", "padding": 2}))
        self.assertEqual([nxt("T1"), nxt("T1"), nxt("T1", "2020-05-01"), nxt("T2")], [f"T{YEAR}-001", f"T{YEAR}-002", "T2020-001", "01"])
        with self.assertRaisesRegex(UserError, "ไม่พบชุดเลขที่"):
            nxt("nope")
        sid = self.call("ir.sequence", "search_read", domain=[["code", "=", "T1"]])["records"][0]["id"]
        for pad in (0, 13):
            self.refused("1 ถึง 12", "ir.sequence", "save", ids=[sid], vals={"padding": pad})
        self.refused("โดยตรง", "ir.sequence", "save", ids=[sid], vals={"code": "Z"})

    def test_partner_validation(self):
        for v in ({"vat": "123"}, {"vat": "1" * 12 + "x"}, {"payment_days": -1}):
            with self.assertRaises(UserError):
                self.save("res.partner", v, self.cust)
        self.save("res.partner", {"vat": "1" * 13, "payment_days": 0}, self.cust)
        self.refused("พอร์ต", "res.company", "save", ids=[1], vals={"smtp_port": 70000})


class TestCompanies(Core):
    def setUp(self):
        super().setUp()
        self.b = self.save("res.company", {"name": "บริษัท ข"})
        self.u = self.user("two", grp_sales=True, grp_stock=True, grp_account=True)

    def switch(self, uid, company):
        return self.call("res.users", "switch_company", uid=uid, company_id=company)

    def test_switch(self):
        self.refused("ไม่มีสิทธิ์เข้าบริษัท", "res.users", "switch_company", uid=self.u, company_id=self.b)
        self.refused("ไม่มีสิทธิ์เข้าบริษัท", "res.users", "switch_company", company_id=999)
        self.assertEqual([c[0] for c in self.info(self.u)["companies"]], [1])
        self.save("res.users", {"company_ids": [self.b]}, self.u)
        self.switch(self.u, self.b)
        i = self.info(self.u)
        self.assertEqual((i["company"]["id"], [c[0] for c in i["companies"]]), (self.b, [1, self.b]))
        self.switch(self.u, 1)      # กลับบริษัทเดิมได้
        self.assertEqual(self.info(self.u)["company"]["id"], 1)

    def test_documents_hidden_from_other_company(self):
        so = self.order()
        lid = self.get("sale.order", so)["line_ids"][0]["id"]
        self.act("sale.order", so, "action_confirm")
        pick = self.pickings("sale_id", so)[0]
        self.save("res.users", {"company_ids": [self.b]}, self.u)
        self.switch(self.u, self.b)
        self.switch(1, self.b)
        for uid in (self.u, 1):     # ผู้ดูแลก็เห็นทีละบริษัท
            for model, id in (("sale.order", so), ("sale.order.line", lid), ("stock.picking", pick["id"]), ("stock.move", pick["move_ids"][0])):
                self.assertEqual(self.total(model, uid=uid), 0, model)
                self.assertEqual(self.call(model, "read_group", uid=uid, groupby="state" if "state" in
                                           self.app.reg.models[model]._fields else "product_id"), [])
                for m, a in (("form_read", {}), ("messages", {}), ("comment", {"body": "x"}), ("unlink", {}), ("save", {"vals": {}})):
                    self.denied(model, m, uid=uid, ids=[id], **a)
            self.denied("sale.order", "copy", uid=uid, ids=[so])
            self.denied("sale.order", "action_cancel", uid=uid, ids=[so])
            self.refused("บริษัทอื่น", "sale.order.line", "save", uid=uid, vals={"order_id": so, "product_id": self.prod, "name": "x"})
        self.refused("โดยตรง", "sale.order", "save", vals={"partner_id": self.cust, "company_id": 1})

    def test_numbers_count_per_company(self):
        n1 = self.get("sale.order", self.order())["name"]
        self.switch(1, self.b)
        o = self.get("sale.order", self.order())
        self.assertEqual((o["name"], o["company_id"][0]), (n1, self.b))
        self.assertNotEqual(self.get("sale.order", self.order())["name"], n1)

    def _company_kit(self, cid):
        kit = {}
        for m, k in (("stock.location", "usage"), ("account.journal", "type")):
            kit[m] = sorted(self.app.conn.execute(f'SELECT {k} FROM {m.replace(".", "_")} WHERE company_id=?', (cid,)).fetchall())
        return kit

    def test_new_company_is_ready(self):
        first = self._company_kit(1)
        self.assertTrue(first["stock.location"] and first["account.journal"])
        self.assertEqual(self._company_kit(self.b), first)

    def test_company_created_while_working_in_another(self):
        self.switch(1, self.b)
        c = self.save("res.company", {"name": "บริษัท ค"})
        self.assertEqual(self._company_kit(c), self._company_kit(1))

    def test_cannot_reference_line_of_other_company(self):
        """bank.statement.line.aml_id ชี้ไป account.move.line ซึ่งแยกบริษัทผ่านเอกสารแม่"""
        journal = lambda: self.call("account.journal", "search_read", domain=[["type", "=", "cash"]], fields=["account_id"], order="id")["records"][0]
        acc = journal()["account_id"][0]
        mv = self.save("account.move", {"move_type": "entry", "line_ids": [
            [0, 0, {"account_id": acc, "debit": 5, "name": "x"}], [0, 0, {"account_id": acc, "credit": 5, "name": "x"}]]})
        self.act("account.move", mv, "action_post")
        aml = self.get("account.move", mv)["line_ids"][0]["id"]
        make = lambda: self.save("bank.statement", {"journal_id": journal()["id"], "line_ids": [[0, 0, {"name": "x", "amount": 5, "aml_id": aml}]]})
        self.call("bank.statement", "unlink", ids=[make()])     # ในบริษัทเดียวกันใช้ได้
        self.switch(1, self.b)
        with self.assertRaises(UserError):
            make()

    def test_shared_record_does_not_leak_other_company(self):
        """stock.lot ใช้ร่วมทุกบริษัท แต่เส้นทางของล็อตเป็นของแต่ละบริษัท"""
        self.save("product.product", {"tracking": "lot"}, self.prod)
        lot = self.app.run(1, lambda e: e.sudo()["stock.lot"].create({"name": "L1", "product_id": self.prod}).id)
        pk = self.save("stock.picking", {"kind": "in", "partner_id": self.vend, "move_ids": [[0, 0, {"product_id": self.prod, "quantity": 1}]]})
        self.save("stock.picking", {"lot_ids": [[0, 0, {"product_id": self.prod, "lot_id": lot, "qty": 1}]]}, pk)
        self.act("stock.picking", pk, "action_confirm")
        self.act("stock.picking", pk, "action_done")
        self.assertEqual(len(self.get("stock.lot", lot)["trace_ids"]), 1)
        name = self.get("stock.picking", pk)["name"]
        self.switch(1, self.b)
        self.assertEqual(self.total("stock.move.lot"), 0)
        with self.subTest("dotted domain"):
            self.assertEqual(self.total("stock.lot", [["trace_ids.picking_id.name", "=", name]]), 0)
        with self.subTest("form_read"):
            self.assertEqual(self.get("stock.lot", lot)["trace_ids"], [])

    def test_public_uses_first_company(self):
        self.assertEqual(self.env().company.id, 1)


# ---------------------------------------------------------------- อีเมล
class FakeSmtp(socketserver.StreamRequestHandler):
    def handle(self):
        srv, say = self.server, lambda s: self.wfile.write(s.encode() + b"\r\n")
        say("220 fake")
        while line := self.rfile.readline():
            cmd = line.decode("latin1").strip()
            srv.seen.append(cmd)
            up = cmd.upper()
            if up.startswith("EHLO"):
                say("250-fake")
                say("250 AUTH PLAIN")
            elif up.startswith("AUTH"):
                say("235 ok" if srv.auth else "535 bad login")
            elif up.startswith("RCPT"):
                say("250 ok" if srv.rcpt else "550 no such user")
            elif up == "DATA":
                say("354 go")
                data = b""
                while not data.endswith(b"\r\n.\r\n"):
                    data += self.rfile.readline()
                srv.mails.append(data)
                say("250 ok")
            elif up == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")


class TestMail(Core):
    def setUp(self):
        super().setUp()
        self.smtp = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeSmtp)
        self.smtp.daemon_threads = True
        self.smtp.seen, self.smtp.mails, self.smtp.auth, self.smtp.rcpt = [], [], True, True
        threading.Thread(target=self.smtp.serve_forever, daemon=True).start()
        self.save("res.partner", {"email": "to@example.com"}, self.cust)

    def tearDown(self):
        self.smtp.shutdown()
        self.smtp.server_close()
        super().tearDown()

    def setup_smtp(self, **kw):
        self.save("res.company", {"name": "ครบ", "email": "me@example.com", "smtp_host": "127.0.0.1", "smtp_security": "none",
                                  "smtp_port": self.smtp.server_address[1], "smtp_user": "u", "smtp_password": "hunter22", **kw}, 1)

    def queue(self, to="to@example.com", subject="หัวเรื่อง", body="เนื้อหา"):
        self.app.run(1, lambda e: e["mail.outbox"].queue(e["res.partner"].browse(self.cust), to, subject, body))
        return self.last()

    def last(self):
        return self.call("mail.outbox", "search_read", fields=["state", "error", "to", "subject"], limit=1)["records"][0]

    def job(self, **kw):
        return {"id": 1, "to": "to@example.com", "subject": "s", "body": "b", "sender": "me@example.com", "name": "ครบ", "host": "127.0.0.1",
                "port": self.smtp.server_address[1], "security": "none", "user": None, "password": None, **kw}

    def test_queue_validation(self):
        with self.assertRaisesRegex(UserError, "ยังไม่ได้ตั้งค่าอีเมล"):
            self.queue()
        self.setup_smtp()
        for bad in (None, "", "x", "a@b", "a b@c.de", "a@b.c,d@e.fg", "a@b.co\nBcc: x@y.zz", "<a@b.co>", "a@b.co\n"):
            with self.assertRaisesRegex(UserError, "ผู้รับไม่มีอีเมล", msg=bad):
                self.queue(bad)
        self.assertEqual(self.total("mail.outbox"), 0)
        self.assertFalse(self.app.send_mail())
        u = self.user("plain")
        self.denied("mail.outbox", "search_read", uid=u)
        self.denied("mail.outbox", "save", vals={"to": "x@y.zz", "subject": "s"})      # สร้างตรงจากหน้าเว็บไม่ได้แม้ผู้ดูแล

    def test_send_success(self):
        self.setup_smtp()
        so = self.order()
        self.act("sale.order", so, "action_email")
        self.assertEqual(self.last()["state"], "queued")
        self.assertTrue(self.app.send_mail())
        self.assertFalse(self.app.send_mail())
        self.assertEqual((self.last()["state"], self.last()["error"]), ("sent", ""))
        m = message_from_bytes(self.smtp.mails[0], policy=policy.default)
        self.assertEqual((m["To"], str(m["From"])), ("to@example.com", "ครบ <me@example.com>"))
        name = self.get("sale.order", so)["name"]
        self.assertIn(name, m["Subject"])
        self.assertIn(name, m.get_content())
        self.assertIn("แล้ว", self.call("sale.order", "messages", ids=[so])[0]["body"])
        self.assertTrue(any(c.startswith("AUTH") for c in self.smtp.seen))

    def test_failure_and_retry(self):
        self.setup_smtp()
        self.smtp.auth = False
        mid = self.queue()["id"]
        self.refused("ส่งซ้ำได้เฉพาะ", "mail.outbox", "action_retry", ids=[mid])
        self.assertTrue(self.app.send_mail())
        m = self.last()
        self.assertEqual(m["state"], "failed")
        self.assertIn("SMTPAuthenticationError", m["error"])
        self.assertNotIn("hunter22", json.dumps([self.get("mail.outbox", mid), self.call("res.partner", "messages", ids=[self.cust])]))
        self.assertIn("ไม่สำเร็จ", self.call("res.partner", "messages", ids=[self.cust])[0]["body"])
        self.smtp.auth = True
        self.act("mail.outbox", mid, "action_retry")
        self.assertEqual((self.last()["state"], self.last()["error"]), ("queued", ""))
        self.app.send_mail()
        self.assertEqual(self.last()["state"], "sent")

    def test_mail_without_document(self):
        self.setup_smtp()
        self.app.run(None, lambda e: e.sudo()["mail.outbox"].create({"to": "a@b.co", "subject": "s"}))
        self.app.send_mail()
        self.assertEqual(self.last()["state"], "sent")

    def test_header_injection(self):
        for kw in ({"subject": "x\r\nBcc: evil@example.com"}, {"name": "x\nBcc: evil@example.com"}, {"to": "a@b.co\r\nBcc: evil@example.com"}):
            with self.subTest(kw):
                mailmod.deliver(self.job(**kw))
                for raw in self.smtp.mails:
                    self.assertIsNone(message_from_bytes(raw)["Bcc"])
                self.assertFalse([c for c in self.smtp.seen if "evil" in c and c.startswith("RCPT")])

    def test_deliver_errors(self):
        self.smtp.rcpt = False
        self.assertIn("SMTPRecipientsRefused", mailmod.deliver(self.job()))
        self.assertNotIn("AUTH", " ".join(self.smtp.seen))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        self.assertIsNotNone(mailmod.deliver(self.job(port=free), timeout=2))
        self.assertLessEqual(len(mailmod.deliver(self.job(host="x" * 500 + ".invalid"), timeout=2)), 300)

    def test_deliver_never_raises_for_accepted_address(self):
        """ที่อยู่ที่ queue() ยอมรับ ต้องได้ผลเป็นข้อความผิดพลาดหรือส่งได้ ไม่ใช่ exception ที่ทำให้ฉบับค้าง “กำลังส่ง”"""
        self.setup_smtp()
        for to in ('"@b.co', "(@b.co", "[@b.co", "a@[.c", "a@(.c", "a:b@c.de", "a@b..c", ".@b.co", "ก@ข.คง", "a\\@b.co", ")@b.co", "a@b.c]", ":@b.co", "a@].c"):
            with self.subTest(to):
                self.queue(to)
                self.app.send_mail()
                self.assertIn(self.last()["state"], ("sent", "failed"))

    def test_tls(self):
        with mock.patch.object(smtplib, "SMTP") as plain, mock.patch.object(smtplib, "SMTP_SSL") as tls:
            self.assertIsNone(mailmod.deliver(self.job(security="starttls", user="u", password="p")))
            srv = plain.return_value
            order = [c[0] for c in srv.method_calls]
            self.assertLess(order.index("starttls"), order.index("login"))
            ctx = srv.starttls.call_args.kwargs["context"]
            self.assertTrue(ctx.check_hostname)
            tls.assert_not_called()
            self.assertIsNone(mailmod.deliver(self.job(security="ssl", user="u")))
            self.assertTrue(tls.call_args.kwargs["context"].check_hostname)
            tls.return_value.login.assert_called_once_with("u", "")
            srv.starttls.side_effect = smtplib.SMTPNotSupportedError("no tls")
            srv.login.reset_mock()
            self.assertIn("no tls", mailmod.deliver(self.job(security="starttls", user="u", password="p")))
            srv.login.assert_not_called()       # ห้ามส่งรหัสผ่านเมื่อเข้ารหัสไม่ได้

    def test_lock_free_while_sending(self):
        self.setup_smtp()
        self.queue()
        got = []

        def slow(job):
            t = threading.Thread(target=lambda: got.append((self.total("res.partner"), self.last()["state"])))
            t.start()
            t.join(5)
            return None
        with mock.patch.object(appmod, "deliver", slow):
            self.app.send_mail()
        self.assertEqual(got, [(2, "sending")])

    def test_loop_survives(self):
        stop, calls = threading.Event(), []

        def send():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("พัง")
            if len(calls) == 2:
                return True
            stop.set()
            return False
        with mock.patch.object(self.app, "send_mail", send), mock.patch.object(appmod.traceback, "print_exc") as pe:
            self.app.mail_loop(stop, 0.001)
        self.assertEqual((len(calls), pe.call_count), (3, 1))


# ---------------------------------------------------------------- เข้าสู่ระบบ / HTTP
class TestAuth(Core):
    def test_login_throttle_and_expiry(self):
        for _ in range(5):
            with self.assertRaisesRegex(UserError, "ไม่ถูกต้อง"):
                self.app.login("admin", "bad")
        with self.assertRaisesRegex(UserError, "หลายครั้ง"):
            self.app.login(" Admin ", "admin")
        now = time.time()
        with mock.patch.object(appmod.time, "time", lambda: now + 31):
            tok = self.app.login("admin", "admin")
            self.assertEqual(self.app.uid_for(tok), 1)
        self.assertNotIn("admin", self.app.failures)
        with mock.patch.object(appmod.time, "time", lambda: now + 8 * 86400):
            self.assertIsNone(self.app.uid_for(tok))
            self.app.login("admin", "admin")        # ล้าง session หมดอายุ
        self.assertEqual(self.app.conn.execute("SELECT COUNT(*) FROM http_session").fetchone()[0], 1)
        self.assertIsNone(self.app.uid_for(""))
        self.assertEqual(self.app.conn.execute("SELECT COUNT(*) FROM http_session WHERE token=?", (tok,)).fetchone()[0], 0)

    def test_login_lock_survives_flood(self):
        """ยิงชื่อผู้ใช้มั่ว ๆ เกิน 1000 ชื่อ ต้องไม่ปลดล็อกบัญชีที่ถูกเดารหัสอยู่"""
        self.app.failures = {f"x{i}": (1, 0) for i in range(1001)}
        self.app.failures["admin"] = (5, time.time() + 30)
        with self.assertRaises(UserError):
            self.app.login("someone-else", "bad")
        with self.assertRaisesRegex(UserError, "หลายครั้ง"):
            self.app.login("admin", "admin")

    def test_throttle(self):
        for _ in range(10):
            self.app.throttle("ip", "order")
        with self.assertRaisesRegex(UserError, "ถี่เกินไป"):
            self.app.throttle("ip", "order")
        self.app.throttle("ip2", "order")
        self.app.throttle("ip", "products", limit=1)
        with self.assertRaises(UserError):
            self.app.throttle("ip", "products", limit=1)
        now = time.time()
        with mock.patch.object(appmod.time, "time", lambda: now + 61):
            self.app.throttle("ip", "order")
        self.app.hits.update({(i, "x"): [] for i in range(1001)})
        self.app.throttle("ip", "order")
        self.assertLess(len(self.app.hits), 10)     # ทิ้งเฉพาะรายการเก่า ตัวนับที่ยังใช้อยู่ต้องไม่หาย
        with self.assertRaisesRegex(UserError, "ถี่เกินไป"):
            self.app.throttle("ip", "products", limit=1)


class TestWeb(Core):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(appmod.traceback, "print_exc")
        self.trace = p.start()
        self.addCleanup(p.stop)
        self.srv = serve(self.app, port=0, extra_hosts=("erp.local",))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, path, body=None, cookie="", raw=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        data = raw if raw is not None else None if body is None else json.dumps(body)
        try:
            c.request("GET" if data is None else "POST", path, data, {"Content-Type": "application/json", "Cookie": cookie, **headers})
            r = c.getresponse()
            return r, r.read()
        finally:
            c.close()

    def raw(self, text, timeout=1):
        with socket.create_connection(("127.0.0.1", self.srv.server_port), timeout) as s:
            s.sendall(text)
            out = b""
            with contextlib.suppress(OSError):
                while b := s.recv(65536):
                    out += b
            return out

    def cookie(self, login="admin", pw="admin"):
        return self.req("/api/login", {"login": login, "password": pw})[0].getheader("Set-Cookie").split(";")[0]

    def test_attachment_download(self):
        import base64
        i = self.save("res.partner", {"name": "x"})
        up = lambda n: self.call("res.partner", "attach", ids=[i], name=n, data=base64.b64encode(b"<script>1</script>").decode())[-1]["id"]
        up("a.html")
        f = max(x["id"] for x in self.call("res.partner", "files", ids=[i])) if up("ใบ\r\nX: 1.html") else 0
        self.assertEqual(self.req(f"/file/{f}")[0].status, 401)
        k = self.cookie()
        r, d = self.req(f"/file/{f}", cookie=k)
        self.assertEqual((r.status, d, r.getheader("Content-Type"), r.getheader("X")), (200, b"<script>1</script>", "application/octet-stream", None))
        self.assertTrue(r.getheader("Content-Disposition").startswith("attachment; filename*=UTF-8''%"))
        for bad in ("999", "x", "", "1/2", "9" * 30):
            self.assertEqual(self.req("/file/" + bad, cookie=k)[0].status, 404, bad)

    def test_static(self):
        r, d = self.req("/")
        self.assertIn("text/html", r.getheader("Content-Type"))
        self.assertEqual((r.getheader("X-Content-Type-Options"), r.getheader("X-Frame-Options")), ("nosniff", "SAMEORIGIN"))
        self.assertIn("default-src 'self'", r.getheader("Content-Security-Policy"))
        self.assertEqual(self.req("/main.js")[0].getheader("Content-Type"), "text/javascript; charset=utf-8")
        self.assertEqual(self.req("/icon.svg")[0].getheader("Content-Type"), "image/svg+xml")
        self.assertEqual(self.req("/shop")[0].status, 200)
        for p in (b"/../run.py", b"/..\\run.py", b"/C:/Windows/win.ini", b"/..\\data\\erp.db", b"/%2e%2e/run.py", b"/nope", b"/..", b"/."):
            out = self.raw(b"GET " + p + b" HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            self.assertIn(b" 404 ", out.split(b"\r\n")[0], p)

    def test_host_and_content_type(self):
        for h, code in (("localhost:1", 200), ("127.0.0.1", 200), ("erp.local:80", 200), ("evil.example", 403), ("localhost.evil.example", 403), ("", 403)):
            self.assertEqual(self.req("/", Host=h)[0].status, code, h)
        self.assertEqual(self.req("/api/session", {}, Host="evil.example")[0].status, 403)
        self.assertEqual(self.req("/shop/api/products", {}, Host="evil.example")[0].status, 403)
        self.assertEqual(self.req("/api/session", {}, **{"Content-Type": "application/x-www-form-urlencoded"})[0].status, 403)

    def test_sizes(self):
        for n in (b"5000001", b"-1", b"abc"):
            out = self.raw(b"POST /api/session HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: " + n + b"\r\n\r\n")
            self.assertIn(b" 413 ", out.split(b"\r\n")[0], n)

    def test_malformed(self):
        ck = self.cookie()
        for raw in ("{", "[]", '"x"', "null", b"\xff\xfe"):
            self.assertEqual(self.req("/api/call", raw=raw, cookie=ck)[0].status, 400, raw)
        self.assertEqual(self.req("/api/session", raw="", cookie=ck)[0].status, 200)
        for b in ({}, {"model": "res.partner"}, {"model": [], "method": "x"}, {"model": "res.partner", "method": 5},
                  {"model": "res.partner", "method": "search_read", "args": [1]},
                  {"model": "res.partner", "method": "search_read", "args": {"domain": [["name"]]}},
                  {"model": "res.partner", "method": "read_group"}, {"model": "res.partner", "method": "save"},
                  {"model": "res.users", "method": "switch_company", "args": {"nope": 1}}):
            self.assertEqual(self.req("/api/call", b, ck)[0].status, 400, b)
        self.assertEqual(self.req("/api/nope", {}, ck)[0].status, 404)

    def test_huge_numbers_are_client_errors(self):
        ck = self.cookie()
        for args in ({"method": "form_read", "args": {"ids": [2 ** 70]}},
                     {"method": "save", "args": {"vals": {"name": "x", "payment_days": 2 ** 70}}},
                     {"method": "search_read", "args": {"domain": [["id", "=", 2 ** 70]]}}):
            with self.subTest(args):
                r, d = self.req("/api/call", {"model": "res.partner", **args}, ck)
                self.assertEqual(r.status, 400, d.decode())

    def test_unpaired_surrogate_gets_an_answer(self):
        with mock.patch.object(self.srv, "handle_error"):
            try:
                r, _ = self.req("/api/call", raw='{"model":"\\ud800","method":"x"}', cookie=self.cookie())
            except (ConnectionError, http.client.HTTPException) as e:
                self.fail(f"เซิร์ฟเวอร์ตัดการเชื่อมต่อโดยไม่ตอบ: {e!r}")
        self.assertEqual(r.status, 400)

    def test_sessions(self):
        self.assertEqual(self.req("/api/call", {"model": "res.partner", "method": "search_read"})[0].status, 401)
        self.assertEqual(self.req("/api/session", {}, "erp_session=bogus")[0].status, 401)
        self.user("plain")
        ck = self.cookie("plain", "test-plain")
        r, d = self.req("/api/call", {"model": "ir.access", "method": "search_read"}, ck)
        self.assertEqual(r.status, 403)
        self.assertIn("ไม่มีสิทธิ์ดู", json.loads(d)["error"])
        r, _ = self.req("/api/logout", {}, ck)
        self.assertIn("Max-Age=0", r.getheader("Set-Cookie"))
        self.assertEqual(self.req("/api/session", {}, ck)[0].status, 401)
        self.assertIn("SameSite=Strict", r.getheader("Set-Cookie"))

    def test_server_errors(self):
        ck = self.cookie()
        with mock.patch.object(self.app, "call", side_effect=RuntimeError("รายละเอียดภายใน")):
            r, d = self.req("/api/call", {"model": "a", "method": "b"}, ck)
            self.assertEqual(r.status, 500)
            self.assertNotIn("รายละเอียดภายใน", d.decode())
        self.assertTrue(self.trace.called)
        with mock.patch.object(self.app, "call", side_effect=ConnectionResetError):
            body = b'{"model":"a","method":"b"}'
            out = self.raw(b"POST /api/call HTTP/1.1\r\nHost: localhost\r\nCookie: " + ck.encode() +
                           b"\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body, 0.5)
            self.assertEqual(out, b"")
        self.assertEqual(self.req("/api/session", {}, ck)[0].status, 200)

    def test_public(self):
        self.assertEqual(set(self.app.reg.public), {"products", "order"})
        for n in ("nope", "../call", "__class__", "", "load_demo"):
            self.assertEqual(self.req("/shop/api/" + n, {})[0].status, 404, n)
        self.save("product.product", {"published": True}, self.prod)
        r, d = self.req("/shop/api/products", {})
        p = json.loads(d)["result"]["products"][0]
        self.assertEqual((r.status, p["price"]), (200, 107))
        self.assertNotIn("standard_price", p)
        good = {"name": "ก", "phone": "0812345678", "address": "ที่อยู่", "items": [{"id": self.prod, "quantity": 1}]}
        self.assertEqual(self.req("/shop/api/order", good)[0].status, 200)
        for _ in range(9):
            self.req("/shop/api/order", {})
        r, d = self.req("/shop/api/order", good)
        self.assertEqual(r.status, 400)
        self.assertIn("ถี่เกินไป", json.loads(d)["error"])
        self.assertEqual(self.total("sale.order"), 1)


# ---------------------------------------------------------------- ORM กับโมดูลทดลอง
SRC = '''
from addons.base import CompanyDoc
from erp.orm import *
from erp.orm import Model, Rate, Secret
MANIFEST = {"name": "ทดลอง", "depends": ["base"]}
class Tag(Model):
    _name, _description, _order, _access = "t.tag", "ป้าย", "sequence, id", {"sales": "crwd"}
    name = Char("ชื่อ")
    sequence = Integer(default=5)
class Doc(CompanyDoc):
    _name, _description, _log, _access = "t.doc", "เอกสาร", True, {"sales": "crwd"}
    name = Char("ชื่อ", required=True, track=True)
    c = Char("ข้อความ", default="ค่าเริ่ม")
    sec = Secret("ลับ")
    b = Boolean("จริง")
    i = Integer("เต็ม")
    f = Float("ทศนิยม")
    m = Money("เงิน", track=True)
    r = Rate("อัตรา")
    d = Date("วัน")
    s = Selection([("a", "เอ"), ("b", "บี")], "ตัวเลือก", track=True)
    tag_id = Many2one("t.tag", "ป้าย", track=True, ondelete="set null")
    tag_ids = Many2many("t.tag", "หลายป้าย")
    line_ids = One2many("t.line", "doc_id", "บรรทัด")
    loose_ids = One2many("t.loose", "doc_id", "หลวม")
    total = Money("รวม", compute=lambda x: sum(l.amount for l in x.line_ids), depends=["line_ids.amount"])
    double = Money("สองเท่า", compute=lambda x: x.total * 2, depends=["total"])
    label = Char("ฉลาก", compute=lambda x: x.tag_id.name, depends=["tag_id.name"])
    live = Integer("สด", compute=lambda x: x.i + 1)
    near = Many2one("t.tag", "ป้ายสด", compute=lambda x: x.tag_id)
class Line(Model):
    _name, _access, _parent, _order = "t.line", {"sales": "crwd"}, "doc_id", "id"
    doc_id = Many2one("t.doc", required=True, ondelete="cascade")
    amount = Money()
    tag_ids = Many2many("t.tag")
    @action
    def touch(self, by=1):
        self.write({"amount": self.amount + by})
class Loose(Model):
    _name, _access, _rec_name = "t.loose", {"sales": "crwd"}, "id"
    doc_id = Many2one("t.doc", ondelete="set null")
MENUS = [{"id": "t", "name": "ท", "groups": ["sales"], "items": [
    {"name": "ก", "model": "t.doc"}, {"name": "ข", "model": "t.tag", "groups": ["admin"]}, {"name": "ค", "page": "x"}]},
    {"extend": "settings", "items": [{"name": "ง", "model": "t.tag"}]}]
'''


def mini(path, src=SRC, name="addons.t_mini"):
    """แอปที่มีแต่ base กับโมดูลทดลอง"""
    base = [m for m in load_modules() if m.__name__ == "addons.base"]
    mod = types.ModuleType(name)
    exec(src, mod.__dict__)
    with mock.patch.object(appmod, "load_modules", lambda: [*base, mod]):
        return App(path, demo=False)


class Mini(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "m.db"
        self.app = mini(self.path)
        self.addCleanup(lambda: self.app.conn.close())
        self.e = Env(self.app.reg, self.app.conn, 1)
        self.D, self.T = self.e["t.doc"], self.e["t.tag"]


class TestFields(Mini):
    def test_conversion(self):
        t = self.T.create({"name": "x"})
        ok = [("c", 5, "5"), ("c", None, ""), ("c", False, ""), ("b", "yes", True), ("b", None, False), ("i", "7", 7), ("i", None, 0), ("i", 3.9, 3),
              ("f", "1.23456", 1.2346), ("f", None, 0.0), ("m", 1.005, 1.01), ("m", 2.675, 2.68), ("m", -1.005, -1.01), ("r", 1.2345678, 1.234568),
              ("d", "2026-02-28T10:00", "2026-02-28"), ("d", "", ""), ("s", "a", "a"), ("s", "", ""), ("tag_id", t, t), ("tag_id", [t.id, "x"], t),
              ("tag_id", [], self.T), ("tag_id", False, self.T), ("tag_id", str(t.id), t)]
        d = self.D.create({"name": "n"})
        for n, v, want in ok:
            setattr(d, n, v)
            self.assertEqual(getattr(d, n), want, (n, v))
        bad = [("c", [1]), ("c", {}), ("i", "x"), ("i", [1]), ("i", float("inf")), ("i", float("nan")), ("f", "x"), ("f", {"a": 1}), ("f", float("nan")),
               ("f", float("inf")), ("f", 1e14), ("m", "1,000"), ("d", "2026-02-30"), ("d", "x"), ("s", "z"), ("tag_id", "x"), ("tag_id", {"a": 1}),
               ("tag_ids", ["x"]), ("tag_ids", [[]]), ("tag_ids", 5), ("total", 1)]
        for n, v in bad:
            with self.assertRaises(UserError, msg=(n, v)):
                d.write({n: v})

    def test_overflow_is_a_user_error(self):
        d = self.D.create({"name": "n"})
        for n, v in (("i", 2 ** 70), ("f", 10 ** 400), ("tag_id", 2 ** 70), ("tag_id", float("inf")), ("tag_ids", [2 ** 70])):
            with self.subTest(n), self.assertRaises(UserError):
                d.write({n: v})

    def test_money(self):
        self.assertEqual([money(x) for x in (None, 0.005, "1.115", 1.115)], [0, 0.01, 1.12, 1.12])

    def test_class_access_and_meta(self):
        cls = self.app.reg.models["t.doc"]
        for n, typ in (("name", "char"), ("line_ids", "one2many"), ("tag_ids", "many2many"), ("tag_id", "many2one"), ("sec", "password")):
            self.assertIs(getattr(cls, n), cls._fields[n])
            self.assertEqual(cls._fields[n].meta(self.e)["type"], typ)
        self.assertEqual(cls._fields["line_ids"].meta(self.e)["inverse"], "doc_id")
        self.assertEqual(cls._fields["s"].meta(self.e)["options"], [("a", "เอ"), ("b", "บี")])
        opts = self.app.reg.models["ir.access"]._fields["model"].meta(self.e)["options"]
        self.assertIn(["t.doc", "เอกสาร (t.doc)"], opts)
        self.assertNotIn("t.line", [o[0] for o in opts])

    def test_action_decorator(self):
        self.assertEqual((action(lambda s: 1)._rpc_access, action(access="r")(lambda s: 1)._rpc_access), ("w", "r"))


class TestRecords(Mini):
    def test_recordset(self):
        a, b = (self.T.create({"name": n}) for n in "ab")
        both = a + b + a
        self.assertEqual((len(both), both[0], both[1:].id, [r.id for r in both]), (2, a, b.id, [a.id, b.id]))
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, 5)
        self.assertEqual(len({a, self.T.browse(a.id)}), 1)
        self.assertEqual(repr(a), f"t.tag({a.id},)")
        self.assertFalse(self.T.browse(False) or self.T.browse(None))
        self.assertEqual((self.T.id, self.T.name, self.T.display_name, self.T.exists().ids), (None, "", "", ()))
        self.assertEqual(self.T.browse([a.id, 99]).exists(), a)
        self.assertEqual(both.filtered(lambda r: r.name == "b"), b)
        with self.assertRaisesRegex(UserError, "หนึ่งรายการ"):
            both.name
        with self.assertRaisesRegex(UserError, "ถูกลบ"):
            self.T.browse(99).name
        self.assertTrue(self.T.write({"name": "z"}) and self.T.unlink())
        self.assertEqual((self.D.line_ids.ids, self.D.tag_ids.ids), ((), ()))
        a.write({"name": ""})
        self.assertEqual(a.display_name, f"#{a.id}")

    def test_create_write_errors(self):
        for v in ({"nope": 1}, {}, {"name": ""}):
            with self.assertRaises(UserError):
                self.D.create(v)
        d = self.D.create({"name": "n"})
        with self.assertRaisesRegex(UserError, "กรุณากรอก: ชื่อ"):
            d.write({"name": None})
        self.assertEqual((d.c, d.company_id.id, d.live), ("ค่าเริ่ม", 1, 1))

    def test_compute_and_commands(self):
        t = self.T.create({"name": "แดง"})
        d = self.D.create({"name": "n", "tag_id": t.id, "line_ids": [{"amount": 1}, [0, 0, {"amount": 2, "tag_ids": [t.id]}]]})
        self.assertEqual((d.total, d.double, d.label, d.near), (3, 6, "แดง", t))
        t.write({"name": "ดำ"})
        self.assertEqual(d.label, "ดำ")
        l1, l2 = d.line_ids
        d.write({"line_ids": [[1, l1.id, {"amount": 10, "doc_id": 999}], [2, l2.id]]})
        self.assertEqual((d.total, d.double, l1.doc_id), (10, 20, d))
        other = self.D.create({"name": "o"})
        with self.assertRaisesRegex(UserError, "ไม่ได้อยู่ในเอกสารนี้"):
            other.write({"line_ids": [[2, l1.id]]})
        l1.write({"doc_id": other.id})      # ย้ายบรรทัด ยอดทั้งสองใบต้องเปลี่ยน
        self.assertEqual((d.total, other.total), (0, 10))
        l1.unlink()
        self.assertEqual(other.double, 0)
        self.app._call(self.e, "t.line", "touch", {"ids": [other._fields["line_ids"].__get__(other).create({"doc_id": other.id}).id], "by": 4})
        self.assertEqual(other.total, 4)
        t.unlink()
        self.assertEqual((d.tag_id.id, d.label), (None, ""))

    def test_tracking(self):
        t = self.T.create({"name": "แดง"})
        d = self.D.create({"name": "n"})
        d.write({"m": 1234.5, "s": "b", "tag_id": t.id, "name": "n"})
        body = self.e.sudo()["mail.message"].search([("model", "=", "t.doc")], "id desc", 1).body
        self.assertEqual(body.split("\n"), ["เงิน: 0.00 → 1,234.50", "ตัวเลือก: — → บี", "ป้าย: — → แดง"])

    def test_copy_and_unlink(self):
        t = self.T.create({"name": "แดง"})
        d = self.D.create({"name": "n", "tag_ids": [t.id], "line_ids": [[0, 0, {"amount": 3, "tag_ids": [t.id]}]], "loose_ids": [[0, 0, {}]]})
        c = d.copy({"name": "สำเนา"})
        self.assertEqual((c.name, c.total, c.tag_ids, c.line_ids.tag_ids, len(c.loose_ids)), ("สำเนา", 3, t, t, 0))
        loose = d.loose_ids
        self.assertEqual(len(loose), 1)
        d.unlink()
        self.assertEqual((loose.doc_id.id, self.e["t.line"].search_count(), self.D.search_count()), (None, 1, 1))
        self.assertEqual(self.e.sudo()["mail.message"].search_count([("model", "=", "t.doc"), ("res_id", "=", d.id)]), 0)

    def test_load_in_batches(self):
        self.app.conn.executemany("INSERT INTO t_tag (name, sequence) VALUES (?,?)", [(str(i), i) for i in range(1100)])
        rows = self.T.search([]).read(["name"])
        self.assertEqual((len(rows), rows[1099]["name"]), (1100, "1099"))

    def test_menus(self):
        info = self.app.session_info(self.e)
        t = next(m for m in info["menus"] if m["id"] == "t")
        self.assertEqual([i["name"] for i in t["items"]], ["ก", "ข", "ค"])
        self.assertIn("ง", [i["name"] for m in info["menus"] if m["id"] == "settings" for i in m["items"]])
        u = self.e["res.users"].create({"name": "s", "login": "s", "password": "12345", "grp_sales": True})
        t = next(m for m in self.app.session_info(Env(self.app.reg, self.app.conn, u.id))["menus"] if m["id"] == "t")
        self.assertEqual([i["name"] for i in t["items"]], ["ก", "ค"])


class TestDomain(Mini):
    def setUp(self):
        super().setUp()
        self.t1, self.t2 = (self.T.create({"name": n, "sequence": s}) for n, s in (("แดง", 9), ("ดำ", 1)))
        self.a = self.D.create({"name": "a_1", "i": 1, "b": True, "s": "a", "d": "2026-01-15", "tag_id": self.t1.id, "tag_ids": [self.t1.id],
                                "line_ids": [[0, 0, {"amount": 5}]]})
        self.b = self.D.create({"name": "b%2", "i": 2, "s": "b", "d": "2026-12-31", "tag_id": self.t2.id, "tag_ids": [self.t1.id, self.t2.id]})
        self.c = self.D.create({"name": "c\\3", "i": 3})

    def names(self, *dom, order="id"):
        return "".join(r.name[0] for r in self.D.search(list(dom), order))

    def test_operators(self):
        for dom, want in [
                ([("i", "=", 1)], "a"), ([("i", "!=", 1)], "bc"), ([("i", "<", 2)], "a"), ([("i", ">=", 2)], "bc"), ([("i", "in", [1, 3])], "ac"),
                ([("i", "in", [])], ""), ([("i", "not in", [])], "abc"), ([("i", "not in", [1])], "bc"), ([("s", "=", False)], "c"), ([("s", "!=", None)], "ab"),
                ([("s", "!=", "a")], "bc"), ([("b", "=", False)], "bc"), ([("b", "=", True)], "a"), ([("b", "in", [True])], "a"),
                ([("name", "ilike", "_")], "a"), ([("name", "ilike", "%")], "b"), ([("name", "ilike", "\\")], "c"), ([("name", "ilike", "A")], "a"),
                ([("tag_id", "=", self.t1)], "a"), ([("tag_id", "ilike", "ดำ")], "b"), ([("tag_id.sequence", ">", 5)], "a"),
                ([("tag_ids", "ilike", "แดง")], "ab"), ([("tag_ids.sequence", "=", 1)], "b"), ([("line_ids.amount", ">", 1)], "a"), ([("line_ids", "!=", 0)], "a"),
                (["|", ("i", "=", 1), "&", ("i", ">", 1), ("s", "=", "b")], "ab"), (["!", ("i", "=", 1)], "bc"),
                (["!", "|", ("i", "=", 1), ("i", "=", 2), ("i", ">", 0)], "c"), ([("d", "<=", "@today")], self.names(("d", "<=", date.today().isoformat()))),
                ([("id", ">", 0)], "abc"), ([("i", "=", "@uid")], "a")]:
            self.assertEqual(self.names(*dom), want, dom)
        self.assertEqual(self.D.search_count(), 3)

    def test_not_in_includes_unset_like_not_equal(self):
        self.assertEqual(self.names(("tag_id", "!=", self.t1.id)), "bc")
        self.assertEqual(self.names(("tag_id", "not in", [self.t1.id])), "bc")

    def test_errors(self):
        for dom in (["|", ("i", "=", 1)], ["!"], [("i", "~", 1)], [("nope", "=", 1)], [("sec", "=", "x")], [("live", "=", 1)], [("i", "=", [1])],
                    [("i", "in", [[1]])], [("tag_id.nope", "=", 1)]):
            with self.assertRaises(UserError, msg=dom):
                self.D.search(dom)
        for o in ("nope", "live", "sec", "line_ids", "id;drop"):
            with self.assertRaises(UserError, msg=o):
                self.D.search([], o)

    def test_order_limit(self):
        self.assertEqual(self.names(order="i desc"), "cba")
        self.assertEqual(self.names(order="tag_id, id"), "cba")     # ตาม sequence ของป้าย
        self.assertEqual([r.id for r in self.D.search([], "id", 1, 1)], [self.b.id])

    def test_read_group(self):
        g = self.D.read_group([], "tag_id", ["i", "m"])
        self.assertEqual([(x["label"], x["count"], x["sums"]["i"]) for x in g], [("ไม่ระบุ", 1, 3), ("ดำ", 1, 2), ("แดง", 1, 1)])
        self.assertEqual({x["label"] for x in self.D.read_group([], "s")}, {"ไม่ระบุ", "เอ", "บี"})
        self.assertEqual([(x["label"], x["domain"]) for x in self.D.read_group([], "b")], [("ไม่ใช่", [["b", "=", False]]), ("ใช่", [["b", "=", True]])])
        for by in ("tag_id", "s", "b", "d:month", "d", "name", "i"):
            for x in self.D.read_group([], by):     # โดเมนของกลุ่มต้องได้จำนวนตรงกับที่นับ
                self.assertEqual(self.D.search_count(x["domain"]), x["count"], (by, x))
        m = self.D.read_group([("d", "!=", False)], "d:month")
        self.assertEqual([x["value"] for x in m], ["2026-01", "2026-12"])
        for a in (("nope",), ("live",), ("sec",), ("line_ids",), ("s", ["name"]), ("s", ["nope"]), ("s", ["live"])):
            with self.assertRaises(UserError, msg=a):
                self.D.read_group([], *a)

    def test_name_search(self):
        self.assertEqual(self.D.name_search(" a_ "), [[self.a.id, "a_1"]])
        self.assertEqual(len(self.D.name_search(None, [("i", ">", 1)], 1)), 1)


class TestRegistry(Mini):
    def test_migration_adds_columns(self):
        d = self.D.create({"name": "เก่า", "i": 4, "line_ids": [[0, 0, {"amount": 5}]]})
        self.app.conn.close()
        self.app = mini(self.path, SRC.replace('    name = Char("ชื่อ", required=True, track=True)', '''    name = Char("ชื่อ", required=True, track=True)
    n1 = Integer("ใหม่", default=7)
    n2 = Many2one("res.company", "ใหม่", default=lambda e: e.company)
    n3 = Money("ใหม่", compute=lambda x: x.total + x.n1, depends=["total", "n1"])
    n4 = Boolean("ใหม่")
    n5 = Many2many("t.tag")
    n6 = Char("ใหม่")
'''))
        e = Env(self.app.reg, self.app.conn, 1)
        d = e["t.doc"].browse(d.id)
        self.assertEqual((d.name, d.i, d.total, d.n1, d.n2.id, d.n3, d.n4, d.n5.ids, d.n6), ("เก่า", 4, 5, 7, 1, 12, False, (), ""))
        d.write({"n1": 1})
        self.assertEqual(d.n3, 6)
        self.assertEqual(e["res.users"].search_count(), 1)

    def test_migrated_boolean_is_searchable(self):
        """ช่องติ๊กที่เพิ่มภายหลัง แถวเก่าต้องค้นด้วย = ไม่ติ๊ก เจอ"""
        self.D.create({"name": "เก่า"})
        self.app.conn.close()
        self.app = mini(self.path, SRC.replace('    c = Char(', '    n4 = Boolean("ใหม่")\n    n5 = Integer("ใหม่")\n    c = Char('))
        D = Env(self.app.reg, self.app.conn, 1)["t.doc"]
        self.assertFalse(D.search([]).n4)
        with self.subTest("boolean"):
            self.assertEqual(D.search_count([("n4", "=", False)]), 1)
        with self.subTest("integer"):
            self.assertEqual(D.search_count([("n5", "=", 0)]), 1)

    def test_failed_start_rolls_back(self):
        bad = SRC + '\ndef load_data(env):\n    env["t.tag"].create({"name": "ค้าง"})\n    raise ValueError("พัง")\n'
        p = Path(self.tmp.name) / "bad.db"
        with self.assertRaisesRegex(ValueError, "พัง") as cm:
            mini(p, bad)
        cm.exception.__traceback__ = None
        import gc
        gc.collect()
        conn = sqlite3.connect(p)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='t_tag'").fetchone()[0], 0)
        conn.close()

    def test_data_runs_once_and_demo_only_on_new_db(self):
        src = SRC + '\ndef load_data(env):\n    env["t.tag"].create({"name": "data"})\ndef load_demo(env):\n    env["t.tag"].create({"name": "demo"})\n'
        p = Path(self.tmp.name) / "x.db"
        for _ in range(2):
            a = mini(p, src)
            self.assertEqual([r[0] for r in a.conn.execute("SELECT name FROM t_tag")], ["data"])
            a.conn.close()

    def test_inherit(self):
        src = SRC + '''
class DocMore(Model):
    _inherit = "t.doc"
    _access = {"account": "r"}
    extra = Char(default="e")
    def _display(self):
        return "+" + super()._display()
'''
        a = mini(Path(self.tmp.name) / "i.db", src)
        D = Env(a.reg, a.conn, 1)["t.doc"]
        self.assertEqual((D.create({"name": "n"}).display_name, D._access), ("+n", {"sales": "crwd", "account": "r"}))
        a.conn.close()

    def test_compute_cycle_stops(self):
        src = '''
from erp.orm import *
MANIFEST = {"name": "วง"}
class Loop(Model):
    _name, _access = "t.loop", {"*": "crwd"}
    a = Integer(compute=lambda r: r.b + 1, depends=["b"])
    b = Integer(compute=lambda r: r.a + 1, depends=["a"])
'''
        src = src.replace("import *", "import Integer, Model")
        a = mini(Path(self.tmp.name) / "l.db", src)
        with self.assertRaisesRegex(RuntimeError, "เป็นวง"):
            a.run(1, lambda e: e["t.loop"].create({}))
        self.assertEqual(a.conn.execute("SELECT COUNT(*) FROM t_loop").fetchone()[0], 0)
        a.conn.close()

    def test_load_modules_order_and_errors(self):
        f = Path(self.tmp.name) / "mods"
        f.mkdir()
        write = lambda n, deps: (f / f"{n}.py").write_text(f"MANIFEST = {{'name': '{n}', 'depends': {deps}}}", "utf8")
        names = ["addons.zz_a", "addons.zz_b"]
        self.addCleanup(lambda: [sys.modules.pop(n, None) for n in names])
        write("zz_a", ["zz_b"])
        write("zz_b", [])
        self.assertEqual([m.__name__ for m in load_modules(f)], names[::-1])
        write("zz_b", ["zz_a"])
        os.utime(f / "zz_b.py", (1, 1))
        with self.assertRaisesRegex(RuntimeError, "depends ผิด: zz_a > zz_b > zz_a"):
            load_modules(f)
        write("zz_b", ["missing_module"])
        with self.assertRaisesRegex(RuntimeError, "missing_module"):
            load_modules(f)


# ---------------------------------------------------------------- run.py และเครื่องมือ
class TestTools(unittest.TestCase):
    def test_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "sub" / "run.db"
            started = []
            with mock.patch.object(sys, "argv", ["run.py", "--db", str(db), "--port", "0", "--no-demo", "--open"]), \
                    mock.patch.object(appmod.ThreadingHTTPServer, "serve_forever", side_effect=KeyboardInterrupt), \
                    mock.patch("webbrowser.open") as wb, mock.patch.object(App, "mail_loop", lambda s, stop: started.append(stop)), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                g = runpy.run_path(str(ROOT / "run.py"), run_name="__main__")
            g["srv"].server_close()
            for _ in range(100):
                if started:
                    break
                time.sleep(0.01)
            self.assertTrue(db.is_file())
            self.assertEqual(g["srv"].server_address[0], "127.0.0.1")
            self.assertTrue(started[0].is_set())
            wb.assert_called_once_with("http://localhost:0")
            self.assertIn("Krob ERP", out.getvalue())
            self.assertEqual(g["app"].conn.execute("SELECT COUNT(*) FROM res_users").fetchone()[0], 1)
            g["app"].conn.close()

    def test_analyze_odoo(self):
        src = '''
STATES = [("a", "A")]
X = Y = 5
Z = unknown(1)
class Order(models.Model, Mixin):
    _name = "x.order"
    _order = "id"
    _other = 1
    plain = 3
    a.b = 4
    state = fields.Selection(STATES, required=True, help="no")
    kind = fields.Selection(selection="_get_kinds")
    total = fields.Float(compute="_total", store=True)
    partner_id = fields.Many2one("res.partner")
    @api.depends("a")
    def _total(self):
        pass
'''
        path = str(ROOT / "tools" / "analyze_odoo.py")
        g = runpy.run_path(path)
        c, = g["analyze"](src)
        self.assertEqual((c["class"], c["bases"], c["_name"], c["_order"]), ("Order", ["models.Model", "Mixin"], "x.order", "id"))
        self.assertEqual(c["fields"], {
            "state": {"type": "Selection", "required": True, "arg": "STATES", "selection": [("a", "A")]},
            "kind": {"type": "Selection", "selection": "_get_kinds"},
            "total": {"type": "Float", "compute": "_total", "store": True},
            "partner_id": {"type": "Many2one", "arg": "res.partner"}})
        self.assertEqual(c["methods"], {"_total": ["api.depends('a')"]})
        self.assertNotIn("_other", c)

        asked = []

        def opener(url, timeout):
            asked.append(url)
            if len(asked) == 1:
                raise OSError("404")
            return io.BytesIO(src.encode())
        with mock.patch("urllib.request.urlopen", opener), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            runpy.run_path(path, run_name="__main__")
        files = json.loads(out.getvalue())["files"]
        self.assertEqual(len(asked), len(g["FILES"]))
        self.assertEqual(files[g["FILES"][0]], {"error": "404"})
        self.assertEqual(files[g["FILES"][1]]["classes"][0]["class"], "Order")
        self.assertIn("404", err.getvalue())

    def cover(self, test_src, *args):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "tiny_cover_t.py").write_text(test_src, "utf8")
            env = {**os.environ, "PYTHONPATH": tmp, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
            return subprocess.run([sys.executable, str(ROOT / "tools" / "cover.py"), "-t", "tiny_cover_t", *args],
                                  capture_output=True, encoding="utf8", env=env, timeout=120)

    def test_cover_cli(self):
        src = ("import threading, unittest\nclass T(unittest.TestCase):\n    def test(self):\n        from erp import mail\n"
               "        t = threading.Thread(target=mail.deliver, args=({'security': 'none'},))\n        t.run = t.run\n"
               "        try:\n            mail.deliver({'name': 'x'})\n        except KeyError:\n            pass\n")
        r = self.cover(src, "erp/mail.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = r.stdout.splitlines()[0]
        self.assertRegex(line, r"^erp/mail\.py +\d+/\d+ +ขาด ")
        missing = [int(x) for x in line.split("ขาด ")[1].split(", ")]
        text = (ROOT / "erp" / "mail.py").read_text("utf8").splitlines()
        self.assertIn("    return None", [text[n - 1] for n in missing])
        self.assertNotIn("import smtplib", [text[n - 1] for n in missing])
        r = self.cover("import unittest\nclass T(unittest.TestCase):\n    def test(self):\n        self.fail('x')\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("addons/base.py", r.stdout)       # ไม่ระบุไฟล์ = ทุกไฟล์
        self.assertIn("รวม 0/", r.stdout)

    def test_cover_code_lines(self):
        g = runpy.run_path(str(ROOT / "tools" / "cover.py"))
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "x.py"
            p.write_text("# หมายเหตุ\ndef f():\n    return [y for y in 'a']\n\nz = 1\n", "utf8")
            self.assertEqual(g["code_lines"](p), {2, 3, 5})


if __name__ == "__main__":
    unittest.main()
