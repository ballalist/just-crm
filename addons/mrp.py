"""การผลิต: สูตรการผลิต → ใบสั่งผลิต จองวัตถุดิบ ผลิตบางส่วนได้ และคำนวณต้นทุนสินค้าที่ผลิต"""
from addons.base import CompanyDoc, add_sequences
from erp.orm import (Boolean, Char, Date, Float, Many2one, Model, Money, One2many, Selection, UserError, action, money)

MANIFEST = {"name": "การผลิต", "depends": ["lot", "finance"]}
ACC = {"mrp": "crwd", "stock": "r"}


class UserMrp(Model):
    _inherit = "res.users"
    grp_mrp = Boolean("การผลิต")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].append("grp_mrp")
        return v


class AccessForMrp(Model):
    _inherit = "product.product"
    _access = {"mrp": "r"}


class LotForMrp(Model):
    _inherit = "stock.lot"
    _access = {"mrp": "r"}


class MoveForMrp(Model):
    _inherit = "stock.move"
    _access = {"mrp": "r"}
    production_id = Many2one("mrp.production", "ใบสั่งผลิต", readonly=True, copy=False)
    finished = Boolean(readonly=True, copy=False)


class Bom(Model):
    _name, _description, _order, _access, _rec_name = "mrp.bom", "สูตรการผลิต", "id desc", ACC, "product_id"
    _name_fields = ("product_id",)
    product_id = Many2one("product.product", "สินค้าที่ผลิต", required=True, unique=True, create_only=True, domain=[["type", "=", "goods"]], copy=False)
    quantity = Float("ได้จำนวน", default=1)
    extra_cost = Money("ค่าแรงและโสหุ้ยต่อสูตร")
    line_ids = One2many("mrp.bom.line", "bom_id", "วัตถุดิบ")
    cost = Money("ต้นทุนต่อหน่วย", compute=lambda b: (sum(l.quantity * l.product_id.standard_price for l in b.line_ids)
                                                       + b.extra_cost + b._work_cost()) / (b.quantity or 1))

    def _work_cost(self):
        """ค่าเดินงานต่อสูตร โมดูลศูนย์งานมาเติม"""
        return 0

    def _display(self):
        return self.product_id.display_name

    def _check(self):
        if self.quantity <= 0 or self.extra_cost < 0:
            raise UserError("จำนวนต้องมากกว่า 0 และค่าแรงต้องไม่ติดลบ")
        if self.product_id.type != "goods":
            raise UserError("ผลิตได้เฉพาะสินค้าที่นับสต๊อก")
        self._no_loop(self.product_id, ())

    def _no_loop(self, product, seen):
        if product.id in seen:
            raise UserError(f"สูตรวนกลับมาใช้ {product.display_name} เป็นวัตถุดิบของตัวเอง")
        for l in self.search([("product_id", "=", product.id)]).line_ids:
            self._no_loop(l.product_id, (*seen, product.id))

    @classmethod
    def views(cls):
        return {"list": ["product_id", "quantity", "cost"], "search": ["product_id"], "no_copy": True,
                "form": {"title": "display_name", "cols": [["product_id", "quantity"], ["extra_cost", "cost"]],
                         "tabs": [{"label": "วัตถุดิบ", "field": "line_ids", "cols": ["product_id", "quantity"]}]}}


class BomLine(Model):
    _name, _description, _order, _access, _parent, _rec_name = "mrp.bom.line", "วัตถุดิบ", "id", ACC, "bom_id", "id"
    bom_id = Many2one("mrp.bom", required=True, ondelete="cascade")
    product_id = Many2one("product.product", "วัตถุดิบ", required=True, domain=[["type", "=", "goods"]])
    quantity = Float("จำนวน", default=1)

    def _check(self):
        for l in self:
            if l.quantity <= 0 or l.product_id.type != "goods":
                raise UserError("วัตถุดิบต้องเป็นสินค้าที่นับสต๊อก และจำนวนมากกว่า 0")
            l.bom_id._no_loop(l.bom_id.product_id, ())


class Production(CompanyDoc):
    _name, _description, _order, _access, _log = "mrp.production", "ใบสั่งผลิต", "id desc", ACC, True
    name = Char("เลขที่", readonly=True, copy=False)
    bom_id = Many2one("mrp.bom", "สูตร", required=True)
    product_id = Many2one("product.product", "สินค้า", compute=lambda o: o.bom_id.product_id.id, depends=["bom_id.product_id"])
    quantity = Float("จำนวนที่จะผลิต", default=1)
    qty_producing = Float("ผลิตรอบนี้", copy=False, help="เว้นว่าง = ผลิตครบ ถ้าน้อยกว่าจะแยกส่วนที่เหลือเป็นใบใหม่")
    lot_name = Char("ล็อต/ซีเรียลที่ผลิตได้", copy=False, help="หลายซีเรียลคั่นด้วยจุลภาค")
    date = Date("กำหนดผลิต", required=True, default=lambda e: e.today())
    unit_cost = Money("ต้นทุนจริงต่อหน่วย", readonly=True, copy=False)
    state = Selection([("draft", "ร่าง"), ("waiting", "รอวัตถุดิบ"), ("ready", "พร้อมผลิต"), ("done", "เสร็จแล้ว"), ("cancel", "ยกเลิก")],
                      "สถานะ", default="draft", readonly=True, track=True, copy=False)
    move_ids = One2many("stock.move", "production_id", "ความเคลื่อนไหว", readonly=True, copy=False)

    def _display(self):
        return self.name or f"ใบสั่งผลิตร่าง #{self.id}"

    def _locked(self):
        return "ใบนี้เสร็จหรือยกเลิกแล้ว แก้ไขไม่ได้" if self.state in ("done", "cancel") else None

    def _readonly_fields(self):
        return set() if self.state == "draft" else {"bom_id", "quantity", "date"}

    def _check(self):
        if self.quantity <= 0 or not 0 <= self.qty_producing <= self.quantity:
            raise UserError("จำนวนผลิตต้องมากกว่า 0 และผลิตรอบนี้ต้องไม่เกินจำนวนในใบ")

    def unlink(self):
        if any(o.name for o in self):
            raise UserError("ลบใบที่ออกเลขที่แล้วไม่ได้ ให้ยกเลิกแทน")
        return super().unlink()

    @property
    def parts(self):
        return self.move_ids.filtered(lambda m: not m.finished)

    @action
    def action_confirm(self):
        if self.state != "draft":
            raise UserError("ยืนยันได้เฉพาะใบร่าง")
        if not self.bom_id.line_ids:
            raise UserError("สูตรนี้ยังไม่มีวัตถุดิบ")
        loc = self.env["stock.location"]
        stock, floor, M = loc.by_usage("internal"), loc.by_usage("production"), self.env["stock.move"]
        name, need = self.env["ir.sequence"].next("MO", self.date), {}
        for l in self.bom_id.line_ids:
            need[l.product_id.id] = need.get(l.product_id.id, 0) + l.quantity * self.quantity / self.bom_id.quantity
        base = {"production_id": self.id, "state": "waiting", "note": name}
        for pid, q in need.items():
            M.create({**base, "product_id": pid, "quantity": q, "location_id": stock.id, "location_dest_id": floor.id})
        M.create({**base, "product_id": self.product_id.id, "quantity": self.quantity, "finished": True,
                  "location_id": floor.id, "location_dest_id": stock.id})
        self.write({"name": name, "state": "waiting"})
        self._reserve()

    def _reserve(self):
        self.parts.write({"reserved": 0})
        for m in self.parts:
            m.write({"reserved": min(m.quantity, m.product_id.available_at(m.location_id))})
        state = "ready" if all(m.reserved >= m.quantity for m in self.parts) else "waiting"
        if state != self.state:
            self.write({"state": state})

    def _labour(self, made):
        """ค่าแรงและโสหุ้ยของจำนวนที่ผลิต"""
        return self.bom_id.extra_cost * made / self.bom_id.quantity

    def _split(self, new):
        """เรียกหลังแยกส่วนที่เหลือเป็นใบใหม่ โมดูลอื่นต่อเติมได้"""

    def _need_open(self):
        if self.state not in ("waiting", "ready"):
            raise UserError("ใบนี้ยังไม่ยืนยันหรือเสร็จไปแล้ว")

    @action
    def action_assign(self):
        self._need_open()
        self._reserve()

    @action
    def action_done(self):
        self._need_open()
        made = self.qty_producing or self.quantity
        ratio, cost = made / self.quantity, self._labour(made)
        for m in self.parts:
            q = round(m.quantity * ratio, 4)
            have = m.product_id.available_at(m.location_id, self.parts.ids)
            if q > have + 1e-6:
                raise UserError(f"{m.product_id.display_name} มีให้ใช้ {have:g} แต่ต้องใช้ {q:g}")
            m.write({"qty_done": q, "reserved": 0, "state": "done"})
            cost += q * m.product_id.standard_price
        self.parts._on_done()
        out = self.move_ids.filtered(lambda m: m.finished)
        unit, p = money(cost / made), self.product_id
        have = max(p.qty_on_hand, 0)
        p.write({"standard_price": money((have * p.standard_price + cost) / (have + made))})
        self.write({"unit_cost": unit})
        out.write({"qty_done": made, "state": "done", "lot_name": self.lot_name})
        out._on_done()
        rest = round(self.quantity - made, 4)
        self.write({"state": "done", "quantity": made})
        if rest > 0:
            new = self.copy({"quantity": rest})
            new.action_confirm()
            self._split(new)
            self.message_post(f"ส่วนที่เหลือแยกเป็น {new.name}", kind="log")
        out.location_dest_id._goods_arrived()

    @action
    def action_cancel(self):
        if self.state in ("done", "cancel"):
            raise UserError("ใบนี้เสร็จหรือยกเลิกไปแล้ว")
        self.move_ids.write({"state": "cancel", "reserved": 0})
        self.write({"state": "cancel"})

    @classmethod
    def views(cls):
        opened = [["state", "in", ["waiting", "ready"]]]
        return {"list": ["name", "product_id", "quantity", "date", "state"], "search": ["name", "product_id"], "groupby": ["state", "product_id"],
                "filters": [["รอดำเนินการ", opened]], "kanban": {"title": "name", "fields": ["product_id", "quantity", "date"], "group": "state"},
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "waiting", "ready", "done"], "buttons": [
                    {"name": "action_confirm", "label": "ยืนยัน", "primary": 1, "when": [["state", "=", "draft"]]},
                    {"name": "action_done", "label": "ผลิตเสร็จ", "primary": 1, "when": [["state", "=", "ready"]]},
                    {"name": "action_done", "label": "ผลิตบางส่วน", "when": [["state", "=", "waiting"], ["qty_producing", ">", 0]]},
                    {"name": "action_assign", "label": "ตรวจสอบวัตถุดิบ", "when": [["state", "=", "waiting"]]},
                    {"name": "action_cancel", "label": "ยกเลิก", "confirm": "ยกเลิกใบสั่งผลิตนี้?", "when": [["state", "in", ["draft", "waiting", "ready"]]]}],
                    "cols": [["bom_id", "quantity", ["qty_producing", opened], "lot_name"], ["date", ["unit_cost", [["state", "=", "done"]]]]],
                    "tabs": [{"label": "ความเคลื่อนไหว", "field": "move_ids",
                              "cols": ["product_id", "location_id", "location_dest_id", "quantity", "reserved", "qty_done", "state"]}]}}


class FinishedCost(Model):
    _inherit = "stock.move"

    def _incoming_cost(self):
        return self.production_id.unit_cost if self.finished else super()._incoming_cost()


class LocationMrp(Model):
    _inherit = "stock.location"

    def _goods_arrived(self):
        super()._goods_arrived()
        for o in self.env["mrp.production"].search([("state", "=", "waiting"), ("company_id", "=", self.company_id.id)], "date, id"):
            o._reserve()


class CompanyMrp(Model):
    _inherit = "res.company"

    def _setup(self):
        super()._setup()
        self.env["stock.location"].create({"name": "การผลิต", "usage": "production", "company_id": self.id})


def load_data(env):
    add_sequences(env, [("MO", "ใบสั่งผลิต", "MO/{year}/", 5)])
    env["stock.location"].create({"name": "การผลิต", "usage": "production"})


def load_demo(env):
    P = env["product.product"]
    wood, leg = (P.create({"code": c, "name": n, "standard_price": s, "sale_ok": False}) for c, n, s in (
        ("MAT-WOOD", "แผ่นไม้โอ๊ค", 1800), ("MAT-LEG", "ขาโต๊ะเหล็ก", 350)))
    for p, q in ((wood, 10), (leg, 40)):
        env["stock.adjustment"].create({"product_id": p.id, "counted": q, "reason": "ยอดยกมา"}).action_apply()
    env["mrp.bom"].create({"product_id": P.search([("code", "=", "DESK-01")]).id, "extra_cost": 900, "line_ids": [
        {"product_id": wood.id, "quantity": 1}, {"product_id": leg.id, "quantity": 4}]})


MENUS = [{"id": "mrp", "name": "การผลิต", "icon": "factory", "color": "#7a4e2d", "groups": ["mrp"], "sequence": 36,
          "items": [{"name": "ใบสั่งผลิต", "model": "mrp.production", "views": ["list", "kanban"]}, {"name": "สูตรการผลิต", "model": "mrp.bom"},
                    {"name": "สินค้า", "model": "product.product"}]}]
