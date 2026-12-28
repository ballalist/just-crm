"""ล็อตและซีเรียล: ระบุตอนรับ เลือกอัตโนมัติแบบหมดอายุก่อนออกก่อน (FEFO) ตอนส่ง และตรวจย้อนกลับได้"""
from addons.base import CompanyDoc
from addons.stock import EDIT
from erp.orm import (Boolean, Char, Date, Float, Many2one, Model, One2many, Selection, UserError, action)

MANIFEST = {"name": "ล็อต/ซีเรียล", "depends": ["purchase"]}
SUM = ("SELECT COALESCE(SUM(CASE WHEN location_dest_id=:l THEN qty ELSE 0 END),0)-COALESCE(SUM(CASE WHEN location_id=:l THEN qty "
       "ELSE 0 END),0) FROM stock_move_lot WHERE done=1 AND lot_id=:i")


class ProductTracking(Model):
    _inherit = "product.product"
    tracking = Selection([("none", "ไม่ติดตาม"), ("lot", "ตามล็อต"), ("serial", "ตามซีเรียล (ชิ้นละเลข)")], "การติดตาม",
                         default="none", required=True, track=True)

    def write(self, vals):
        if "tracking" in vals:
            for p in self:
                if (vals["tracking"] or "none") != p.tracking and self.env.sql(
                        "SELECT 1 FROM stock_move WHERE product_id=? AND state!='cancel' LIMIT 1", [p.id]):
                    raise UserError(f"{p.display_name} มีการเคลื่อนไหวสต๊อกแล้ว เปลี่ยนวิธีติดตามไม่ได้")
        return super().write(vals)

    def _check(self):
        super()._check()
        if any(p.tracking != "none" and p.type != "goods" for p in self):
            raise UserError("บริการติดตามล็อตไม่ได้")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][0].append("tracking")
        return v


class Lot(Model):
    _name, _description, _order, _access, _log = "stock.lot", "ล็อต/ซีเรียล", "id desc", EDIT, True
    name = Char("เลขล็อต/ซีเรียล", required=True)
    product_id = Many2one("product.product", "สินค้า", required=True, create_only=True, domain=[["tracking", "!=", "none"]])
    expiry = Date("วันหมดอายุ")
    qty = Float("คงเหลือ", compute=lambda l: sum(l.qty_at(x) for x in l.env["stock.location"].search(
        [("usage", "=", "internal"), ("company_id", "=", l.env.company.id)])))
    trace_ids = One2many("stock.move.lot", "lot_id", "เส้นทาง", readonly=True, copy=False)

    def qty_at(self, location):
        return round(self.env.conn.execute(SUM, {"l": location.id, "i": self.id}).fetchone()[0], 4)

    def _check(self):
        for l in self:
            if self.search_count([("name", "=", l.name), ("product_id", "=", l.product_id.id), ("id", "!=", l.id)]):
                raise UserError(f"สินค้านี้มีเลข {l.name} อยู่แล้ว")

    @classmethod
    def views(cls):
        return {"list": ["name", "product_id", "expiry", "qty"], "search": ["name", "product_id"], "groupby": ["product_id"], "no_copy": True,
                "filters": [["หมดอายุแล้ว", [["expiry", "<", "@today"]]]],
                "form": {"title": "name", "cols": [["product_id", "expiry"], ["qty"]], "tabs": [
                    {"label": "เส้นทาง", "field": "trace_ids", "cols": ["date", "picking_id", "location_id", "location_dest_id", "qty", "done"]}]}}


class MoveLot(CompanyDoc):
    _name, _description, _order, _access, _parent = "stock.move.lot", "ล็อตในใบรับ/ส่ง", "id", EDIT, "picking_id"
    _rec_name = "lot_name"
    picking_id = Many2one("stock.picking", "เอกสาร", ondelete="cascade", create_only=True)
    move_id = Many2one("stock.move", "ความเคลื่อนไหว", readonly=True, ondelete="cascade")
    product_id = Many2one("product.product", "สินค้า", required=True, domain=[["tracking", "!=", "none"]])
    lot_id = Many2one("stock.lot", "ล็อตที่มีอยู่")
    lot_name = Char("หรือเลขใหม่")
    expiry = Date("หมดอายุ")
    qty = Float("จำนวน", default=1)
    location_id = Many2one("stock.location", "จาก", readonly=True)
    location_dest_id = Many2one("stock.location", "ไปยัง", readonly=True)
    date = Date("วันที่", readonly=True)
    done = Boolean("เสร็จแล้ว", readonly=True)

    def _locked(self):
        return "ล็อตในใบที่เสร็จหรือยกเลิกแล้ว แก้ไขไม่ได้" if self.done or not self.picking_id else None

    def _check(self):
        for l in self:
            if l.qty <= 0:
                raise UserError("จำนวนในล็อตต้องมากกว่า 0")
            if l.product_id.tracking == "none":
                raise UserError(f"{l.product_id.display_name} ไม่ได้ติดตามล็อต")
            if l.lot_id and l.lot_id.product_id != l.product_id:
                raise UserError(f"ล็อต {l.lot_id.name} เป็นของสินค้าอื่น")

    def _resolve(self, source):
        """หาหรือสร้างล็อต แล้วตรวจจำนวน"""
        name, L = self.lot_name.strip(), self.env["stock.lot"]
        lot = self.lot_id or (L.search([("name", "=", name), ("product_id", "=", self.product_id.id)], limit=1) if name else L)
        if not lot:
            if not name:
                raise UserError(f"กรุณาระบุล็อต/ซีเรียลของ {self.product_id.display_name}")
            if source.usage == "internal":
                raise UserError(f"ไม่พบล็อต {name} ของ {self.product_id.display_name}")
            lot = L.create({"name": name, "product_id": self.product_id.id, "expiry": self.expiry})
        if self.product_id.tracking == "serial" and self.qty != 1:
            raise UserError(f"ซีเรียล {lot.name} ต้องมีจำนวน 1")
        if source.usage == "internal" and self.qty > lot.qty_at(source) + 1e-6:
            raise UserError(f"ล็อต {lot.name} ใน {source.name} มี {lot.qty_at(source):g} แต่ต้องใช้ {self.qty:g}")
        return lot


class PickingLots(Model):
    _inherit = "stock.picking"
    lot_ids = One2many("stock.move.lot", "picking_id", "ล็อต/ซีเรียล", copy=False)
    has_tracking = Boolean(compute=lambda p: any(m.product_id.tracking != "none" for m in p.move_ids))

    def action_return(self):
        res = super().action_return()
        self.browse(res["id"]).write({"lot_ids": [
            {"product_id": l.product_id.id, "lot_id": l.lot_id.id, "qty": l.qty} for l in self.lot_ids if l.done]})
        return res

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["tabs"].insert(1, {"label": "ล็อต/ซีเรียล", "field": "lot_ids", "when": [["has_tracking", "=", True]],
                                     "cols": ["product_id", "lot_id", "lot_name", "expiry", "qty"]})
        return v


class MoveTracking(Model):
    _inherit = "stock.move"
    lot_name = Char("ล็อต", readonly=True, copy=False, help="ใช้กับการผลิตและการนับสต๊อก หลายซีเรียลคั่นด้วยจุลภาค")

    def _on_done(self):
        super()._on_done()
        groups = {}
        for m in self:
            if m.product_id.tracking != "none" and m.qty_done:
                key = (m.picking_id.id or -m.id, m.product_id.id, m.location_id.id, m.location_dest_id.id)
                groups.setdefault(key, []).append(m)
        for ms in groups.values():
            self._assign_lots(ms)
        for p in {m.picking_id for m in self if m.picking_id}:
            p.lot_ids.filtered(lambda l: not l.done).unlink()     # สินค้าที่ไม่ได้ทำรอบนี้

    def _assign_lots(self, moves):
        m = moves[0]
        need, L = round(sum(x.qty_done for x in moves), 4), self.env["stock.move.lot"]
        base = {"picking_id": m.picking_id.id, "product_id": m.product_id.id}
        lines = (m.picking_id.lot_ids if m.picking_id else L.search([("move_id", "=", m.id)])).filtered(
            lambda l: l.product_id == m.product_id and not l.done)
        if not lines and m.lot_name:
            names = [n.strip() for n in m.lot_name.split(",") if n.strip()]
            each = round(need / len(names), 4)      # เศษจากการหารอยู่ที่ล็อตสุดท้าย
            lines = [L.create({**base, "lot_name": n, "qty": each if i else round(need - each * (len(names) - 1), 4)})
                     for i, n in enumerate(names)]
        elif not lines and m.location_id.usage == "internal":
            lines = [L.create({**base, "lot_id": lot.id, "qty": q}) for lot, q in self._fefo(m, need)]
        got = round(sum(l.qty for l in lines), 4)
        if got != need:
            raise UserError(f"{m.product_id.display_name} ต้องระบุล็อต/ซีเรียลให้ครบ {need:g} (ระบุแล้ว {got:g})")
        for l in lines:
            lot = l._resolve(m.location_id)
            l.write({"lot_id": lot.id, "lot_name": lot.name, "move_id": m.id, "done": True, "date": self.env.today(),
                     "location_id": m.location_id.id, "location_dest_id": m.location_dest_id.id})
            if m.product_id.tracking == "serial" and lot.qty > 1:
                raise UserError(f"ซีเรียล {lot.name} มีอยู่ในคลังแล้ว")

    def _fefo(self, m, need):
        out, today = [], self.env.today()
        lots = self.env["stock.lot"].search([("product_id", "=", m.product_id.id)], "id")
        for lot in sorted(lots, key=lambda x: (x.expiry or "9999", x.id)):
            if (m.location_dest_id.usage == "customer" or m.location_dest_id.role == "output") and lot.expiry and lot.expiry < today:
                continue        # ไม่หยิบของหมดอายุให้ลูกค้าเอง
            q = min(lot.qty_at(m.location_id), need)
            if q > 0:
                out.append((lot, q))
                need = round(need - q, 4)
            if need <= 0:
                break
        return out


class AdjustmentLot(Model):
    _inherit = "stock.adjustment"
    lot_name = Char("ล็อต/ซีเรียล", help="จำเป็นสำหรับสินค้าที่ติดตามล็อต จำนวนที่นับคือจำนวนในล็อตนี้")

    def _tracked(self):
        return self.product_id.tracking != "none"

    def _current_qty(self):
        if not self._tracked():
            return super()._current_qty()
        return round(sum(l.qty_at(self.location_id) for l in self._lots()), 4)

    def _lots(self):
        return self.env["stock.lot"].search([("name", "in", self._names()), ("product_id", "=", self.product_id.id)])

    def _names(self):
        return [n.strip() for n in self.lot_name.split(",") if n.strip()]

    def _move_extra(self):
        if self._tracked() and len(self._names()) > 1 and self._current_qty():
            raise UserError("บางล็อตมีของอยู่แล้วและยอดไม่ตรง ให้นับทีละล็อต")
        return {**super()._move_extra(), "lot_name": self.lot_name}

    @action
    def action_apply(self):
        if self._tracked() and not self._names():
            raise UserError("กรุณาระบุล็อต/ซีเรียลที่นับ")
        return super().action_apply()

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][0].insert(2, "lot_name")
        return v


MENUS = [{"extend": "stock", "items": [{"name": "ล็อต/ซีเรียล", "model": "stock.lot"}]}]
