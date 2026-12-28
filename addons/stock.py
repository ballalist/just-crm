"""คลังสินค้า: คลัง รับ/ส่ง/โอน ส่งบางส่วน (backorder) คืนสินค้า นับสต๊อก ต้นทุนถัวเฉลี่ย"""
from addons.base import CompanyDoc, add_sequences
from erp.orm import (Char, Date, Float, Many2one, Model, Money, One2many, Rate, Selection, UserError, action, money)

MANIFEST = {"name": "คลังสินค้า", "depends": ["product"]}
EDIT = {"stock": "crwd", "sales": "r", "purchase": "r"}


class Location(CompanyDoc):
    _name, _description, _order = "stock.location", "คลัง/ตำแหน่ง", "id"
    _access = EDIT
    name = Char("ชื่อ", required=True)
    usage = Selection([("internal", "คลังภายใน"), ("customer", "ลูกค้า"), ("supplier", "ผู้ขาย"),
                       ("inventory", "ปรับยอด"), ("production", "การผลิต")], "ประเภท", default="internal", required=True, create_only=True)
    role = Selection([("input", "จุดรับของ"), ("output", "จุดส่งของ")], "หน้าที่", readonly=True)

    def by_usage(self, usage):
        """คลังหลักของบริษัทปัจจุบันตามประเภท"""
        return self.env.sudo()["stock.location"].search(
            [("usage", "=", usage), ("role", "=", None), ("company_id", "=", self.env.company.id)], "id", 1)

    def by_role(self, role):
        """จุดพักของสำหรับรับ/ส่งสองขั้น สร้างเมื่อใช้ครั้งแรก"""
        L = self.env.sudo()["stock.location"]
        return (L.search([("role", "=", role), ("company_id", "=", self.env.company.id)], "id", 1)
                or L.create({"name": dict(Location.role.options)[role], "role": role}))

    def _goods_arrived(self):
        """ของเข้าคลังแล้ว จองให้ใบที่รออยู่ตามกำหนดก่อนหลัง"""
        for p in self.env["stock.picking"].search([("state", "in", ["waiting", "ready"]), ("location_id", "=", self.id)], "date, id"):
            if any(m.reserved < m.quantity for m in p.move_ids) and not any(m.qty_done for m in p.move_ids):
                p._reserve()

    @classmethod
    def views(cls):
        return {"list": ["name", "usage"], "form": {"title": "name", "cols": [["usage"], []]}}


ON_HAND = ("SELECT COALESCE(SUM(CASE WHEN d.usage='internal' THEN m.qty_done ELSE 0 END),0)"
           "-COALESCE(SUM(CASE WHEN s.usage='internal' THEN m.qty_done ELSE 0 END),0) FROM stock_move m "
           "JOIN stock_location s ON s.id=m.location_id JOIN stock_location d ON d.id=m.location_dest_id "
           "WHERE m.state='done' AND m.product_id=? AND m.company_id=?")


class ProductStock(Model):
    _inherit = "product.product"
    min_qty = Float("จุดสั่งซื้อขั้นต่ำ")
    max_qty = Float("เติมให้ถึง", help="0 = เติมแค่ถึงจุดสั่งซื้อขั้นต่ำ")
    qty_on_hand = Float("คงเหลือ", compute=lambda p: round(p.env.sql(ON_HAND, [p.id, p.env.company.id])[0][0], 4) if p.type == "goods" else 0)
    qty_forecast = Float("คาดการณ์", compute=lambda p: p._forecast(), help="คงเหลือ + กำลังรับ − รอส่ง")

    qty_reserved = Float("จองแล้ว", compute=lambda p: p.env.sql(
        "SELECT COALESCE(SUM(reserved),0) FROM stock_move WHERE product_id=? AND company_id=? AND state IN ('waiting','ready')", [p.id, p.env.company.id])[0][0])

    def reserved_at(self, location, exclude=()):
        """จำนวนที่ใบอื่นจองไว้ในคลังนี้"""
        skip = ",".join(str(int(i)) for i in exclude) or "0"
        return self.env.sql("SELECT COALESCE(SUM(reserved),0) FROM stock_move WHERE state IN ('waiting','ready') "
                            f"AND product_id=? AND location_id=? AND id NOT IN ({skip})", [self.id, location.id])[0][0]

    def available_at(self, location, exclude=()):
        return round(max(self.qty_at(location) - self.reserved_at(location, exclude), 0), 4)

    def _forecast(self):
        if self.type != "goods":
            return 0
        return self.qty_on_hand + self.env.sql(
            "SELECT COALESCE(SUM(m.quantity*((d.usage='internal')-(s.usage='internal'))),0) FROM stock_move m "
            "JOIN stock_location s ON s.id=m.location_id JOIN stock_location d ON d.id=m.location_dest_id "
            "WHERE m.state IN ('draft','waiting','ready') AND m.product_id=? AND m.company_id=?", [self.id, self.env.company.id])[0][0]

    def qty_at(self, location):
        q = "SELECT COALESCE(SUM(qty_done),0) FROM stock_move WHERE state='done' AND product_id=? AND {}=?"
        a = [self.id, location.id]
        return round(self.env.sql(q.format("location_dest_id"), a)[0][0] - self.env.sql(q.format("location_id"), a)[0][0], 4)

    def _check(self):
        super()._check()
        for p in self:
            if p.type != "goods" and self.env.sql("SELECT 1 FROM stock_move WHERE product_id=? LIMIT 1", [p.id]):
                raise UserError("สินค้านี้มีการเคลื่อนไหวสต๊อกแล้ว เปลี่ยนเป็นบริการไม่ได้")

    @action(access="r")
    def view_moves(self):
        return {"type": "list", "model": "stock.move", "name": f"เคลื่อนไหว {self.name}",
                "domain": [["product_id", "=", self.id]]}

    @classmethod
    def views(cls):
        v = super().views()
        v["list"] += ["qty_on_hand", "qty_reserved", "qty_forecast"]
        v["kanban"]["fields"] += ["qty_on_hand"]
        v["form"]["cols"][1].__setitem__(slice(-1, -1), ["min_qty", "max_qty"])
        v["form"]["smart"].append({"name": "view_moves", "label": "คงเหลือ", "field": "qty_on_hand",
                                   "when": [["type", "=", "goods"]]})
        return v


LOCATIONS = [("คลังหลัก", "internal"), ("ลูกค้า", "customer"), ("ผู้ขาย", "supplier"), ("ปรับยอด", "inventory")]
STATES = [("draft", "ร่าง"), ("waiting", "รอสินค้า"), ("ready", "พร้อมทำ"), ("done", "เสร็จแล้ว"), ("cancel", "ยกเลิก")]


class Picking(CompanyDoc):
    _name, _description, _order = "stock.picking", "ใบรับ/ส่งสินค้า", "id desc"
    _access, _log = EDIT, True
    _name_fields = ("name", "origin")
    name = Char("เลขที่", readonly=True, copy=False)
    kind = Selection([("in", "รับเข้า"), ("out", "ส่งออก"), ("internal", "โอนภายใน")], "ประเภท", required=True,
                     default="internal", create_only=True)
    partner_id = Many2one("res.partner", "คู่ค้า")
    location_id = Many2one("stock.location", "จาก", required=True)
    location_dest_id = Many2one("stock.location", "ไปยัง", required=True)
    date = Date("กำหนดวันที่", required=True, default=lambda e: e.today())
    date_done = Date("วันที่ทำเสร็จ", readonly=True, copy=False)
    origin = Char("ที่มา", readonly=True)
    return_of_id = Many2one("stock.picking", "คืนจากใบ", readonly=True)
    state = Selection(STATES, "สถานะ", default="draft", readonly=True, track=True, copy=False)
    move_ids = One2many("stock.move", "picking_id", "รายการสินค้า")
    package_ids = One2many("stock.package", "picking_id", "แพ็กเกจ", copy=False)

    def create_chain(self, vals, role):
        """สร้างและยืนยันใบรับ/ส่ง ถ้าบริษัทใช้สองขั้นให้มีใบโอนผ่านจุดพักของด้วย"""
        P, L = self.env["stock.picking"], self.env["stock.location"]
        steps = self.env.company.delivery_steps if role == "output" else self.env.company.receipt_steps
        if steps != "two":
            return P.create(vals).action_confirm()
        hub, main = L.by_role(role), L.by_usage("internal")
        plain = {k: v for k, v in vals.items() if k != "kind"}
        plain["move_ids"] = [{"product_id": m["product_id"], "quantity": m["quantity"]} for m in vals["move_ids"]]
        a, b = (main, hub) if role == "output" else (hub, main)
        inner = {**plain, "kind": "internal", "location_id": a.id, "location_dest_id": b.id}
        outer = {**vals, ("location_id" if role == "output" else "location_dest_id"): hub.id}
        for v in (inner, outer) if role == "output" else (outer, inner):
            P.create(v).action_confirm()

    def _display(self):
        return self.name or f"ใบร่าง #{self.id}"

    def _locked(self):
        return "ใบนี้เสร็จหรือยกเลิกแล้ว แก้ไขไม่ได้" if self.state in ("done", "cancel") else None

    def default_get(self, extra=None):
        v = super().default_get(extra)
        loc = self.env["stock.location"].by_usage
        src, dst = {"in": ("supplier", "internal"), "out": ("internal", "customer")}.get(v["kind"], ("internal", "internal"))
        v.setdefault("location_id", loc(src).id)
        if v["kind"] != "internal":
            v.setdefault("location_dest_id", loc(dst).id)
        return v

    def _check(self):
        for p in self:
            s, d = p.location_id, p.location_dest_id
            if s == d:
                raise UserError("คลังต้นทางและปลายทางต้องต่างกัน")
            want = {"in": (False, True), "out": (True, False), "internal": (True, True)}[p.kind]
            if (s.usage == "internal", d.usage == "internal") != want:
                raise UserError("คลังต้นทาง/ปลายทางไม่ตรงกับประเภทของใบ")

    def write(self, vals):
        res = super().write(vals)
        if {"location_id", "location_dest_id", "state"} & set(vals):
            for p in self:
                p.move_ids.write({"location_id": p.location_id.id, "location_dest_id": p.location_dest_id.id,
                                  "state": p.state})
                if {"location_id", "location_dest_id"} & set(vals) and p.state in ("waiting", "ready"):
                    p._reserve()
        return res

    def _reserve(self):
        """จองของที่ว่าง: ได้ครบหรือบางส่วน = พร้อมทำ, ไม่ได้เลย = รอสินค้า (ใบรับเข้าไม่ต้องจอง)"""
        moves = self.move_ids
        if self.location_id.usage != "internal":
            state = "ready"
        else:
            moves.write({"reserved": 0})
            for m in moves:
                m.write({"reserved": min(m.quantity, m.product_id.available_at(self.location_id))})
            state = "ready" if any(m.reserved for m in moves) else "waiting"
        if state != self.state:
            self.write({"state": state})

    @action
    def action_assign(self):
        if self.state not in ("waiting", "ready"):
            raise UserError("ตรวจสอบสต๊อกได้เฉพาะใบที่ยืนยันแล้วและยังไม่เสร็จ")
        self._reserve()

    @action
    def action_unreserve(self):
        if self.state != "ready" or self.location_id.usage != "internal":
            raise UserError("ใบนี้ไม่มีการจองสินค้า")
        self.move_ids.write({"reserved": 0, "qty_done": 0})
        self.write({"state": "waiting"})

    def unlink(self):
        if any(p.name for p in self):
            raise UserError("ลบใบที่ออกเลขที่แล้วไม่ได้ ให้ยกเลิกแทน")
        return super().unlink()

    @action
    def action_confirm(self):
        if self.state != "draft":
            raise UserError("ยืนยันได้เฉพาะใบร่าง")
        if not self.move_ids:
            raise UserError("กรุณาเพิ่มสินค้า")
        code = {"in": "WHIN", "out": "WHOUT", "internal": "WHINT"}[self.kind]
        self.write({"state": "waiting", "name": self.env["ir.sequence"].next(code, self.date)})
        self._reserve()

    @action
    def action_done(self):
        """ไม่กรอกจำนวนที่ทำจริงเลย = ทำเท่าที่จองได้ (ใบรับเข้า = ครบ), ที่เหลือแยกเป็นใบใหม่"""
        if self.state not in ("waiting", "ready"):
            raise UserError("ใบนี้ยังไม่ยืนยันหรือเสร็จไปแล้ว")
        if not self.move_ids:
            raise UserError("ใบนี้ไม่มีสินค้า")
        self._check_return()
        if not any(m.qty_done for m in self.move_ids):
            self._reserve()
            if self.state == "waiting":
                raise UserError("ไม่มีสินค้าว่างให้ส่ง ของอาจหมดหรือถูกใบอื่นจองไว้")
            internal = self.location_id.usage == "internal"
            for m in self.move_ids:
                m.write({"qty_done": m.reserved if internal else m.quantity})
        if self.location_id.usage == "internal":
            need = {}
            for m in self.move_ids:
                need[m.product_id.id] = need.get(m.product_id.id, 0) + m.qty_done
            for pid, qty in need.items():
                p = self.env["product.product"].browse(pid)
                have = p.available_at(self.location_id, self.move_ids.ids)
                if qty > have + 1e-6:
                    raise UserError(f"{p.display_name} ว่างใน {self.location_id.name} {have:g} (ไม่รวมที่ใบอื่นจอง) แต่ต้องใช้ {qty:g}")
        rest = [{**m._copy_vals("picking_id"), "quantity": round(m.quantity - m.qty_done, 4)}
                for m in self.move_ids if m.quantity - m.qty_done > 1e-6]
        if self.kind == "in":
            self.move_ids._update_cost()
        for m in self.move_ids:
            if not m.qty_done:
                m.unlink()
        self.move_ids.write({"reserved": 0})
        self.write({"state": "done", "date_done": self.env.today()})
        self.move_ids._on_done()
        if rest:
            back = self.copy({"move_ids": rest, "origin": self.origin})
            back.action_confirm()
            self.message_post(f"ส่วนที่เหลือแยกเป็น {back.name}", kind="log")
        if self.location_dest_id.usage == "internal":
            self.location_dest_id._goods_arrived()

    @action
    def action_cancel(self):
        if self.state == "done":
            raise UserError("ใบที่เสร็จแล้วยกเลิกไม่ได้ ให้ใช้การคืนสินค้า")
        self.move_ids.write({"reserved": 0})
        self.write({"state": "cancel"})

    def _returnable(self, states):
        """{สินค้า: จำนวนที่ยังคืนได้} หักใบคืนในสถานะที่ระบุ"""
        left = {}
        for m in self.move_ids:
            left[m.product_id.id] = left.get(m.product_id.id, 0) + m.qty_done
        for r in self.search([("return_of_id", "=", self.id), ("state", "in", states)]):
            for m in r.move_ids:
                left[m.product_id.id] = round(left.get(m.product_id.id, 0) - (m.qty_done if r.state == "done" else m.quantity), 4)
        return left

    def _check_return(self):
        if not self.return_of_id:
            return
        left = self.return_of_id._returnable(["done"])
        whole = not any(m.qty_done for m in self.move_ids)
        for m in self.move_ids:
            left[m.product_id.id] = round(left.get(m.product_id.id, 0) - (m.quantity if whole else m.qty_done), 4)
            if left[m.product_id.id] < 0:
                raise UserError(f"คืน {m.product_id.display_name} เกินจำนวนใน {self.return_of_id.name}")

    @action
    def action_return(self):
        if self.state != "done" or self.kind == "internal" or self.return_of_id:
            raise UserError("คืนได้เฉพาะใบรับ/ส่งที่เสร็จแล้ว")
        left, moves = self._returnable(["draft", "waiting", "ready", "done"]), []
        for m in self.move_ids:
            q = min(m.qty_done, left[m.product_id.id])
            if q > 0:
                left[m.product_id.id] = round(left[m.product_id.id] - q, 4)
                moves.append({**m._copy_vals("picking_id"), "quantity": q})
        if not moves:
            raise UserError("คืนสินค้าในใบนี้ครบแล้ว หรือมีใบคืนรออยู่")
        # รับ/ส่งสองขั้น: คืนเข้าออกที่คลังหลัก ไม่ใช่จุดพักของ
        place = lambda l: l.by_usage("internal").id if l.role else l.id
        new = self.create({
            "kind": "in" if self.kind == "out" else "out", "partner_id": self.partner_id.id,
            "location_id": place(self.location_dest_id), "location_dest_id": place(self.location_id),
            "origin": f"คืนจาก {self.name}", "return_of_id": self.id, "move_ids": moves})
        return {"type": "form", "model": "stock.picking", "id": new.id}

    @classmethod
    def views(cls):
        return {"list": ["name", "partner_id", "date", "origin", "state"], "search": ["name", "partner_id", "origin"], "no_copy": True,
                "filters": [["รอดำเนินการ", [["state", "in", ["draft", "waiting", "ready"]]]],
                            ["รอสินค้า", [["state", "=", "waiting"]]],
                            ["ล่าช้า", [["state", "=", "ready"], ["date", "<", "@today"]]]],
                "groupby": ["state", "partner_id", "date:month"],
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "waiting", "ready", "done"],
                         "buttons": [{"name": "action_confirm", "label": "ยืนยัน", "primary": 1, "when": [["state", "=", "draft"]]},
                                     {"name": "action_done", "label": "ตรวจรับ/ส่งสินค้า", "primary": 1, "when": [["state", "=", "ready"]]},
                                     {"name": "action_assign", "label": "ตรวจสอบสต๊อก", "when": [["state", "=", "waiting"]]},
                                     {"name": "action_unreserve", "label": "ปล่อยการจอง",
                                      "when": [["state", "=", "ready"], ["kind", "!=", "in"]]},
                                     {"name": "action_return", "label": "คืนสินค้า",
                                      "when": [["state", "=", "done"], ["kind", "!=", "internal"], ["return_of_id", "=", None]]},
                                     {"name": "action_cancel", "label": "ยกเลิก", "confirm": "ยกเลิกใบนี้?",
                                      "when": [["state", "in", ["draft", "waiting", "ready"]]]}],
                         "cols": [[["partner_id", [["kind", "!=", "internal"]]], "location_id", "location_dest_id"],
                                  ["date", "date_done", "origin"]],
                         "tabs": [{"label": "รายการสินค้า", "field": "move_ids",
                                   "cols": ["product_id", "quantity", ["reserved", [["kind", "!=", "in"]]], "qty_done", "state"]},
                                  {"label": "แพ็กเกจ", "field": "package_ids", "cols": ["name", "weight", "carrier", "tracking_no", "contents"]}]}}


class Package(Model):
    _name, _description, _order, _access, _parent = "stock.package", "แพ็กเกจ", "id", EDIT, "picking_id"
    picking_id = Many2one("stock.picking", "ใบส่งของ", required=True, ondelete="cascade")
    name = Char("เลขที่กล่อง", readonly=True, copy=False)
    weight = Float("น้ำหนัก (กก.)")
    carrier = Char("ขนส่ง")
    tracking_no = Char("เลขพัสดุ")
    contents = Char("ของในกล่อง")

    def create(self, vals):
        rec = super().create(vals)
        rec.write({"name": self.env["ir.sequence"].next("PACK")})
        return rec

    def _check(self):
        if self.weight < 0:
            raise UserError("น้ำหนักติดลบไม่ได้")


class CompanySteps(Model):
    _inherit = "res.company"
    delivery_steps = Selection([("one", "ส่งจากคลังโดยตรง"), ("two", "หยิบ แล้วส่งจากจุดส่งของ")], "ขั้นตอนส่งของ", default="one", required=True)
    receipt_steps = Selection([("one", "รับเข้าคลังโดยตรง"), ("two", "รับที่จุดรับของ แล้วเก็บเข้าคลัง")], "ขั้นตอนรับของ", default="one", required=True)

    def _setup(self):
        super()._setup()
        for n, u in LOCATIONS:
            self.env["stock.location"].create({"name": n, "usage": u, "company_id": self.id})

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][0] += ["delivery_steps", "receipt_steps"]
        return v


class StockMove(CompanyDoc):
    _name, _description, _order = "stock.move", "ความเคลื่อนไหวสต๊อก", "id"
    _access, _parent, _rec_name = EDIT, "picking_id", "id"
    picking_id = Many2one("stock.picking", "เอกสาร", ondelete="cascade", create_only=True)
    product_id = Many2one("product.product", "สินค้า", required=True, domain=[["type", "=", "goods"]])
    quantity = Float("จำนวน", default=1)
    qty_done = Float("ทำจริง", copy=False, help="เว้นว่างทุกบรรทัด = เท่าที่จองได้")
    reserved = Float("จองแล้ว", readonly=True, copy=False)
    location_id = Many2one("stock.location", "จาก", required=True, readonly=True)
    location_dest_id = Many2one("stock.location", "ไปยัง", required=True, readonly=True)
    state = Selection(STATES, "สถานะ", default="draft", readonly=True, copy=False)
    note = Char("หมายเหตุ", readonly=True)
    unit_cost = Rate("ต้นทุน/หน่วย", readonly=True, copy=False)

    def _locked(self):
        if self.state in ("done", "cancel") or not self.picking_id:
            return "ความเคลื่อนไหวนี้เสร็จหรือยกเลิกแล้ว หรือระบบเป็นผู้ควบคุม แก้ไขไม่ได้"

    def _on_done(self):
        """เรียกครั้งเดียวหลังของเคลื่อนไหวจริง โมดูลอื่นต่อเติมได้ (ล็อต, บัญชีสินค้า)"""
        for m in self:
            cost = m._incoming_cost() if m.location_id.usage != "internal" else None
            m.write({"unit_cost": m.product_id.standard_price if cost is None else cost})

    def create(self, vals):
        p = self.env["stock.picking"].browse(vals.get("picking_id"))
        if p:
            vals = {**vals, "location_id": p.location_id.id, "location_dest_id": p.location_dest_id.id, "state": p.state}
        rec = super().create(vals)
        if p.state in ("waiting", "ready"):
            p._reserve()
        return rec

    def write(self, vals):
        res = super().write(vals)
        if {"quantity", "product_id"} & set(vals):
            for m in self:
                if m.picking_id.state in ("waiting", "ready"):
                    m.picking_id._reserve()
        return res

    def _check(self):
        for m in self:
            if m.quantity <= 0 or m.qty_done < 0:
                raise UserError("จำนวนต้องมากกว่า 0")
            if m.product_id.type != "goods":
                raise UserError("บริการไม่มีสต๊อก")

    def _update_cost(self):
        """ต้นทุนถัวเฉลี่ยเมื่อรับเข้า โมดูลซื้อเป็นผู้บอกราคา"""
        got = {}
        for m in self:
            cost = m._incoming_cost()
            if cost is not None and m.qty_done:
                q, v = got.get(m.product_id.id, (0, 0))
                got[m.product_id.id] = q + m.qty_done, v + m.qty_done * cost
        for pid, (q, v) in got.items():
            p = self.env["product.product"].browse(pid)
            have = max(p.qty_on_hand, 0)
            p.write({"standard_price": money((have * p.standard_price + v) / (have + q))})

    def _incoming_cost(self):
        return None

    @classmethod
    def views(cls):
        return {"list": ["create_date_text", "product_id", "location_id", "location_dest_id", "quantity", "qty_done", "picking_id", "state"],
                "search": ["product_id", "picking_id", "note"], "groupby": ["product_id", "state"], "measure": "qty_done",
                "filters": [["เสร็จแล้ว", [["state", "=", "done"]]]], "readonly": True, "order": "id desc"}

    create_date_text = Char("วันที่บันทึก", compute=lambda m: (m._row()["create_date"] or "")[:16])


class Adjustment(CompanyDoc):
    _name, _description, _order = "stock.adjustment", "นับสต๊อก", "id desc"
    _access, _log, _rec_name = EDIT, True, "id"
    product_id = Many2one("product.product", "สินค้า", required=True, domain=[["type", "=", "goods"]])
    location_id = Many2one("stock.location", "คลัง", required=True, domain=[["usage", "=", "internal"]],
                           default=lambda e: e["stock.location"].by_usage("internal"))
    counted = Float("จำนวนที่นับได้")
    diff = Float("ผลต่าง", readonly=True, copy=False)
    reason = Char("เหตุผล")
    date = Date("วันที่", default=lambda e: e.today(), required=True)
    state = Selection([("draft", "ร่าง"), ("done", "ปรับแล้ว")], "สถานะ", default="draft", readonly=True, copy=False)

    def _display(self):
        return f"นับสต๊อก {self.product_id.name}"

    def _locked(self):
        return "ปรับยอดแล้ว แก้ไขไม่ได้" if self.state == "done" else None

    def _check(self):
        if self.counted < 0 or self.location_id.usage != "internal" or self.product_id.type != "goods":
            raise UserError("จำนวนต้องไม่ติดลบ และต้องเป็นสินค้าในคลังภายใน")

    def unlink(self):
        if any(a.state == "done" for a in self):
            raise UserError("ลบรายการที่ปรับยอดแล้วไม่ได้")
        return super().unlink()

    def _current_qty(self):
        return self.product_id.qty_at(self.location_id)

    def _move_extra(self):
        return {}

    @action
    def action_apply(self):
        if self.state != "draft":
            raise UserError("ปรับยอดไปแล้ว")
        diff = round(self.counted - self._current_qty(), 4)
        if diff:
            inv = self.env["stock.location"].by_usage("inventory")
            a, b = (inv, self.location_id) if diff > 0 else (self.location_id, inv)
            self.env["stock.move"].create({
                **self._move_extra(), "product_id": self.product_id.id, "quantity": abs(diff), "qty_done": abs(diff), "state": "done",
                "location_id": a.id, "location_dest_id": b.id, "note": f"นับสต๊อก {self.reason}".strip()})._on_done()
        self.write({"state": "done", "diff": diff})

    @classmethod
    def views(cls):
        return {"list": ["date", "product_id", "location_id", "counted", "diff", "state"], "search": ["product_id", "reason"],
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "done"],
                         "buttons": [{"name": "action_apply", "label": "ปรับยอด", "primary": 1, "when": [["state", "=", "draft"]]}],
                         "cols": [["product_id", "location_id", "counted", ["diff", [["state", "=", "done"]]]],
                                  ["date", "reason"]]}}


def load_data(env):
    add_sequences(env, [("WHIN", "ใบรับสินค้า", "WH/IN/", 5), ("WHOUT", "ใบส่งสินค้า", "WH/OUT/", 5),
                        ("WHINT", "ใบโอนสินค้า", "WH/INT/", 5)])
    for n, u in LOCATIONS:
        env["stock.location"].create({"name": n, "usage": u})


def load_demo(env):
    env["stock.location"].create({"name": "โชว์รูม"})
    for code, qty, low in (("DESK-01", 12, 5), ("CHAIR-01", 30, 10), ("SHELF-01", 4, 6), ("LAMP-01", 50, 15), ("MON-27", 8, 5)):
        p = env["product.product"].search([("code", "=", code)])
        p.write({"min_qty": low})
        env["stock.adjustment"].create({"product_id": p.id, "counted": qty, "reason": "ยอดยกมา"}).action_apply()


def _pick(name, kind):
    return {"name": name, "model": "stock.picking", "domain": [["kind", "=", kind]], "defaults": {"kind": kind}}


MENUS = [{"id": "stock", "name": "คลังสินค้า", "icon": "box", "color": "#a8641f", "groups": ["stock"], "sequence": 35,
          "items": [_pick("รับสินค้า", "in"), _pick("ส่งสินค้า", "out"), _pick("โอนภายใน", "internal"),
                    {"name": "สินค้า", "model": "product.product", "views": ["list", "kanban"]},
                    {"name": "นับสต๊อก", "model": "stock.adjustment"},
                    {"name": "ความเคลื่อนไหว", "model": "stock.move"}, {"name": "คลัง", "model": "stock.location"},
                    {"name": "หมวดสินค้า", "model": "product.category"}, {"name": "หน่วยนับ", "model": "uom.uom"}]}]
