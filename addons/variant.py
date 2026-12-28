"""สินค้าหลายแบบ: แม่แบบ + คุณสมบัติ (สี, ขนาด) → สร้างสินค้าย่อยทุกคู่ผสม

สินค้าย่อยแต่ละตัวคือ product.product ปกติ จึงมีรหัส บาร์โค้ด ต้นทุน และสต๊อกของตัวเอง
ชื่อ ราคา ภาษี ฯลฯ มาจากแม่แบบ ราคาขาย = ราคาแม่แบบ + ราคาบวกเพิ่มของแต่ละค่า
"""
import itertools
import math
import sqlite3

from erp.orm import (Boolean, Char, Float, Integer, Many2many, Many2one, Model, Money, One2many, Selection, Text,
                     UserError, action, money)

MANIFEST = {"name": "ตัวเลือกสินค้า", "depends": ["lot"]}
ACC = {"*": "r", "sales": "crwd", "purchase": "crwd", "stock": "crwd"}
LIMIT = 500
SHARED = ("name", "type", "category_id", "uom_id", "sale_ok", "purchase_ok", "description", "sale_tax_id", "purchase_tax_id", "tracking")


class Attribute(Model):
    _name, _description, _order, _access = "product.attribute", "คุณสมบัติสินค้า", "sequence, id", ACC
    name = Char("ชื่อ", required=True, unique=True)
    sequence = Integer("ลำดับ", default=10)
    value_ids = One2many("product.attribute.value", "attribute_id", "ค่าที่เลือกได้")

    @classmethod
    def views(cls):
        return {"list": ["sequence", "name"], "order": "sequence", "no_copy": True,
                "form": {"title": "name", "cols": [["sequence"], []], "tabs": [
                    {"label": "ค่าที่เลือกได้", "field": "value_ids", "cols": ["name", "code", "default_extra"]}]}}


class AttributeValue(Model):
    _name, _description, _order, _access = "product.attribute.value", "ค่าคุณสมบัติ", "attribute_id, id", ACC
    _parent = "attribute_id"
    attribute_id = Many2one("product.attribute", "คุณสมบัติ", required=True, ondelete="cascade", create_only=True)
    name = Char("ชื่อ", required=True)
    code = Char("รหัสย่อ", help="ใช้ต่อท้ายรหัสสินค้า เช่น RED หรือ M")
    default_extra = Money("ราคาบวกเพิ่มเริ่มต้น", help="ใช้กับแม่แบบที่เลือกค่านี้หลังจากนี้")

    def _check(self):
        for v in self:
            if self.search_count([("attribute_id", "=", v.attribute_id.id), ("name", "=", v.name), ("id", "!=", v.id)]):
                raise UserError(f"“{v.attribute_id.name}” มีค่า “{v.name}” อยู่แล้ว")

    def write(self, vals):
        res = super().write(vals)
        if "name" in vals:
            self.env.sudo()["product.template"].search(
                [("line_ids.value_ids", "in", list(self.ids)), ("active", "in", [True, False])])._sync()
        return res

    def unlink(self):
        used = self.env.sudo()["product.product"].search_count(
            [("value_ids", "in", list(self.ids)), ("active", "in", [True, False])])
        if used or self.env.sudo()["product.template.line"].search_count([("value_ids", "in", list(self.ids))]) \
                or self.env.sudo()["product.template.exclusion"].search_count([("value_ids", "in", list(self.ids))]):
            raise UserError("ค่านี้มีสินค้าใช้อยู่ ลบไม่ได้")
        return super().unlink()


class Template(Model):
    _name, _description, _order, _access = "product.template", "สินค้าหลายแบบ", "name", ACC
    _log = True
    _name_fields = ("name", "code_prefix")
    name = Char("ชื่อสินค้า", required=True)
    code_prefix = Char("รหัสตั้งต้น", copy=False, help="เช่น TS จะได้ TS-RED-M เว้นว่างถ้าจะกรอกรหัสแต่ละแบบเอง")
    type = Selection([("goods", "สินค้า (นับสต๊อก)"), ("service", "บริการ")], "ประเภท", default="goods", required=True)
    category_id = Many2one("product.category", "หมวด")
    uom_id = Many2one("uom.uom", "หน่วยนับ", required=True, default=lambda e: e["uom.uom"].search([], "id", 1))
    list_price = Money("ราคาขาย", track=True)
    standard_price = Money("ต้นทุนเริ่มต้น", help="ใช้ตอนสร้างแบบใหม่ หลังจากนั้นต้นทุนแยกตามแบบ")
    sale_tax_id = Many2one("account.tax", "ภาษีขาย", domain=[["use", "=", "sale"]],
                           default=lambda e: e["account.tax"].search([("use", "=", "sale")], limit=1))
    purchase_tax_id = Many2one("account.tax", "ภาษีซื้อ", domain=[["use", "=", "purchase"]],
                               default=lambda e: e["account.tax"].search([("use", "=", "purchase")], limit=1))
    tracking = Selection([("none", "ไม่ติดตาม"), ("lot", "ตามล็อต"), ("serial", "ตามซีเรียล (ชิ้นละเลข)")], "การติดตาม", default="none", required=True)
    sale_ok = Boolean("ขายได้", default=True)
    purchase_ok = Boolean("ซื้อได้", default=True)
    description = Text("รายละเอียด")
    active = Boolean("ใช้งาน", default=True)
    line_ids = One2many("product.template.line", "template_id", "คุณสมบัติ")
    extra_ids = One2many("product.template.extra", "template_id", "ราคาบวกเพิ่ม")
    exclude_ids = One2many("product.template.exclusion", "template_id", "ไม่ทำแบบนี้")
    variant_ids = One2many("product.product", "template_id", "แบบทั้งหมด", readonly=True, copy=False)
    variant_count = Float("จำนวนแบบ", compute=lambda t: len(t.variant_ids.filtered(lambda v: v.active)))
    qty_on_hand = Float("คงเหลือรวม", compute=lambda t: sum(v.qty_on_hand for v in t.variant_ids))

    def create(self, vals):
        rec = super().create(vals)
        rec._sync()
        return rec

    def write(self, vals):
        res = super().write(vals)
        if {*SHARED, "list_price", "active", "line_ids", "extra_ids", "exclude_ids", "code_prefix"} & set(vals):
            self._sync()
        return res

    def unlink(self):
        self.check_access("d")
        for t in self.sudo():
            t.variant_ids.unlink()      # แบบที่เคยใช้ในเอกสารจะลบไม่ได้ และยกเลิกทั้งคำสั่ง
        return super().unlink()

    def _child_changed(self):
        self._check()
        self._sync()

    def _check(self):
        for t in self:
            seen = set()
            for l in t.line_ids:
                if l.attribute_id.id in seen:
                    raise UserError(f"เลือกคุณสมบัติ “{l.attribute_id.name}” ซ้ำ ให้รวมค่าไว้บรรทัดเดียว")
                seen.add(l.attribute_id.id)

    def _sync(self):
        """ทำให้สินค้าย่อยตรงกับคุณสมบัติที่เลือก"""
        for t in self.sudo():
            lines = {l.attribute_id.id: list(l.value_ids) for l in t.line_ids}
            total = math.prod(len(v) for v in lines.values())
            if total > LIMIT:
                raise UserError(f"จะได้ {total:,} แบบ เกินที่รองรับ {LIMIT} แบบต่อสินค้า")
            extras = t._sync_extras([v for vs in lines.values() for v in vs])
            want = {frozenset(v.id for v in c): c for c in itertools.product(*lines.values())}
            banned = [set(x.value_ids.ids) for x in t.exclude_ids]
            want = {k: c for k, c in want.items() if not any(b <= k for b in banned)}
            if not want:
                raise UserError("ข้อห้ามตัดออกทุกแบบ ต้องเหลืออย่างน้อยหนึ่งแบบ")
            variants = sorted(t.variant_ids, key=lambda p: (not p.active, p.id))
            have = t._match(variants, lines, want)
            base = {n: t._row()[n] for n in SHARED}
            for key, combo in want.items():
                names = ", ".join(v.name for v in combo)
                vals = {**base, "active": t.active, "variant_name": f"{t.name} ({names})" if names else t.name,
                        "list_price": money(t.list_price + sum(extras[v.id] for v in combo))}
                p = have.get(key)
                if t.code_prefix and not (p and p.code):
                    vals["code"] = "-".join([t.code_prefix, *(v.code or v.name for v in combo)])
                if p:
                    row = p._row()
                    vals = {n: v for n, v in vals.items() if p._fields[n].to_db(t.env, v) != row[n]}
                    if vals:
                        p.write(vals)
                else:
                    t.env["product.product"].create({**vals, "template_id": t.id, "value_ids": list(key),
                                                     "standard_price": t.standard_price})
            keep = {have[k].id for k in want if k in have}
            for p in variants:
                if p.id not in keep:
                    p._drop()

    def _sync_extras(self, values):
        old = {e.value_id.id: e for e in self.extra_ids}
        for v in values:
            if v.id not in old:
                self.env["product.template.extra"].create(
                    {"template_id": self.id, "value_id": v.id, "price_extra": v.default_extra})
        ids = {v.id for v in values}
        for i, e in old.items():
            if i not in ids:
                e.unlink()
        return {e.value_id.id: e.price_extra for e in self.extra_ids}

    def _match(self, variants, lines, want):
        """จับคู่สินค้าเดิมกับคู่ผสมใหม่ คุณสมบัติที่มีค่าเดียวเพิ่มหรือถอดได้โดยไม่เปลี่ยนตัวสินค้า"""
        have, current = {}, {}
        for p in variants:
            current[p.id] = {v.attribute_id.id: v.id for v in p.value_ids}
            have.setdefault(frozenset(current[p.id].values()), p)
        for p in variants:
            old = current[p.id]
            key = frozenset(old.values())
            if key in want or have.get(key) != p:
                continue
            new = {a: vs[0].id for a, vs in lines.items() if len(vs) == 1}
            for a, v in old.items():
                shared = all(c.get(a) == v for c in current.values())
                if a in lines or not shared:
                    new[a] = v
            k = frozenset(new.values())
            if k in want and k not in have:
                p.write({"value_ids": list(k)})
                have[k] = have.pop(key)
        return have

    @action(access="r")
    def view_variants(self):
        return {"type": "list", "model": "product.product", "name": f"ทุกแบบของ {self.name}",
                "domain": [["template_id", "=", self.id]]}

    @classmethod
    def views(cls):
        return {"list": ["name", "category_id", "list_price", "variant_count", "qty_on_hand"],
                "search": ["name", "code_prefix"], "groupby": ["category_id"],
                "filters": [["เก็บเข้าคลังแล้ว", [["active", "=", False]]]],
                "kanban": {"title": "name", "fields": ["list_price", "variant_count", "qty_on_hand"]},
                "form": {"title": "name", "smart": [{"name": "view_variants", "label": "แบบ", "field": "variant_count"}],
                         "cols": [["type", "code_prefix", "category_id", "uom_id", "tracking", "active"],
                                  ["list_price", "standard_price", "sale_tax_id", "purchase_tax_id", "sale_ok", "purchase_ok"]],
                         "tabs": [{"label": "คุณสมบัติ", "field": "line_ids", "cols": ["attribute_id", "value_ids"]},
                                  {"label": "ราคาบวกเพิ่ม", "field": "extra_ids", "fixed": True, "when": [["id", ">", 0]],
                                   "cols": ["attribute_id", "value_id", "price_extra"]},
                                  {"label": "ไม่ทำแบบนี้", "field": "exclude_ids", "cols": ["value_ids"]},
                                  {"label": "แบบทั้งหมด", "field": "variant_ids", "when": [["id", ">", 0]],
                                   "cols": ["name", "code", "barcode", "list_price", "standard_price", "qty_on_hand", "active"]},
                                  {"label": "รายละเอียด", "fields": ["description"]}]}}


class TemplateLine(Model):
    _name, _description, _order, _access = "product.template.line", "คุณสมบัติของสินค้า", "id", ACC
    _parent, _rec_name = "template_id", "id"
    template_id = Many2one("product.template", required=True, ondelete="cascade", create_only=True)
    attribute_id = Many2one("product.attribute", "คุณสมบัติ", required=True)
    value_ids = Many2many("product.attribute.value", "ค่าที่มี", domain_by=("attribute_id", "attribute_id"))

    def _check(self):
        for l in self:
            if not l.value_ids:
                raise UserError(f"กรุณาเลือกค่าของ “{l.attribute_id.name}” อย่างน้อยหนึ่งค่า")
            if any(v.attribute_id != l.attribute_id for v in l.value_ids):
                raise UserError(f"มีค่าที่ไม่ใช่ของคุณสมบัติ “{l.attribute_id.name}”")

    def _onchange(self, vals, field):
        return {"value_ids": []} if field == "attribute_id" else {}


class TemplateExtra(Model):
    _name, _description, _order, _access = "product.template.extra", "ราคาบวกเพิ่ม", "id", ACC
    _parent, _rec_name = "template_id", "id"
    template_id = Many2one("product.template", required=True, ondelete="cascade", create_only=True)
    value_id = Many2one("product.attribute.value", "ค่า", required=True, readonly=True)
    attribute_id = Many2one("product.attribute", "คุณสมบัติ", compute=lambda e: e.value_id.attribute_id.id)
    price_extra = Money("บวกเพิ่ม (บาท)")


class TemplateExclusion(Model):
    """คู่ผสมที่ไม่ทำ เช่น แดง + XL"""
    _name, _description, _order, _access = "product.template.exclusion", "คู่ผสมที่ไม่ทำ", "id", ACC
    _parent, _rec_name = "template_id", "id"
    template_id = Many2one("product.template", required=True, ondelete="cascade", create_only=True)
    value_ids = Many2many("product.attribute.value", "ค่าที่ห้ามอยู่ด้วยกัน")

    def _check(self):
        for x in self:
            if len({v.attribute_id.id for v in x.value_ids}) < 2 or len(x.value_ids) != len({v.attribute_id.id for v in x.value_ids}):
                raise UserError("ให้เลือกค่าจากคุณสมบัติต่างกันอย่างน้อยสองค่า เช่น แดง และ XL")


class ProductVariant(Model):
    _inherit = "product.product"
    template_id = Many2one("product.template", "แม่แบบ", readonly=True, copy=False)
    value_ids = Many2many("product.attribute.value", "ตัวเลือก", readonly=True, copy=False)
    variant_name = Char("ชื่อเต็ม", readonly=True, copy=False)

    @property
    def full_name(self):
        return self.variant_name or super().full_name

    def _readonly_fields(self):
        return {*SHARED, "list_price"} if self.template_id else super()._readonly_fields()

    def name_search(self, term="", domain=(), limit=8):
        """พิมพ์หลายคำได้ เช่น “เสื้อ แดง M”"""
        dom = list(domain or [])
        for w in (term or "").split():
            dom += ["|", "|", "|"] + [(f, "ilike", w) for f in ("name", "code", "barcode", "variant_name")]
        return [[r.id, r.display_name] for r in self.search(dom, limit=limit)]

    def unlink(self):
        if not self.env.su and any(p.template_id for p in self):
            raise UserError("แบบนี้มาจากแม่แบบ ให้เอาค่าคุณสมบัติออกที่แม่แบบแทน")
        return super().unlink()

    def _drop(self):
        """เลิกใช้แบบนี้: ลบถ้ายังไม่เคยใช้ ไม่งั้นเก็บเข้าคลัง"""
        held = self.env.sql(        # ทุกบริษัท เพราะสินค้าใช้ร่วมกัน
            "SELECT 1 FROM stock_move m JOIN stock_location s ON s.id=m.location_id JOIN stock_location d ON d.id=m.location_dest_id "
            "WHERE m.state='done' AND m.product_id=? GROUP BY m.company_id "
            "HAVING ABS(SUM(m.qty_done*((d.usage='internal')-(s.usage='internal'))))>0.00005", [self.id])
        if held or self.env.sql(
                "SELECT 1 FROM stock_move WHERE product_id=? AND state IN ('draft','waiting','ready') LIMIT 1", [self.id]):
            raise UserError(f"{self.display_name} ยังมีสต๊อกหรือใบรับ/ส่งค้างอยู่ ต้องเคลียร์ให้หมดก่อนเลิกใช้แบบนี้")
        self.env.sql("SAVEPOINT drop_variant")
        try:
            self.unlink()
        except sqlite3.IntegrityError:
            self.env.sql("ROLLBACK TO drop_variant")
            self.env.cache.clear()
            if self.active:
                self.write({"active": False})
        self.env.sql("RELEASE drop_variant")

    @action
    def action_make_template(self):
        """เปลี่ยนสินค้าเดี่ยวให้มีหลายแบบ โดยสินค้าเดิมเป็นแบบแรก"""
        if self.template_id:
            raise UserError("สินค้านี้มีแม่แบบอยู่แล้ว")
        row = self._row()
        t = Model.create(self.env["product.template"], {
            **{n: row[n] for n in SHARED}, "list_price": self.list_price, "standard_price": self.standard_price,
            "active": self.active})
        self.write({"template_id": t.id})
        t._sync()
        return {"type": "form", "model": "product.template", "id": t.id}

    @classmethod
    def views(cls):
        v = super().views()
        v["list"].insert(2, "value_ids")
        v["search"].append("variant_name")
        v["groupby"].append("template_id")
        v["kanban"]["fields"].insert(0, "value_ids")
        v["form"]["cols"][0][:0] = [["template_id", [["template_id", "!=", None]]], ["value_ids", [["template_id", "!=", None]]]]
        v["form"].setdefault("buttons", []).append(
            {"name": "action_make_template", "label": "เพิ่มสี / ขนาด", "when": [["template_id", "=", None]]})
        return v


def load_data(env):
    for i, (n, vals) in enumerate([("สี", [("แดง", "RED"), ("น้ำเงิน", "BLU"), ("ดำ", "BLK"), ("ขาว", "WHT")]),
                                   ("ขนาด", [("S", "S"), ("M", "M"), ("L", "L"), ("XL", "XL")])]):
        if not env["product.attribute"].search([("name", "=", n)]):
            env["product.attribute"].create({"name": n, "sequence": i, "value_ids": [{"name": a, "code": c} for a, c in vals]})


def load_demo(env):
    A = env["product.attribute"]
    color, size = (A.search([("name", "=", n)]) for n in ("สี", "ขนาด"))
    t = env["product.template"].create({"name": "เสื้อยืดพนักงาน", "code_prefix": "TS", "list_price": 250, "standard_price": 120, "line_ids": [
        {"attribute_id": color.id, "value_ids": list(color.value_ids.ids[:2])},
        {"attribute_id": size.id, "value_ids": list(size.value_ids.ids)}]})
    t.extra_ids.filtered(lambda e: e.value_id.code == "XL").write({"price_extra": 30})
    t._sync()
    for i, p in enumerate(t.variant_ids):
        env["stock.adjustment"].create({"product_id": p.id, "counted": 10 + i, "reason": "ยอดยกมา"}).action_apply()


_T = {"name": "สินค้าหลายแบบ", "model": "product.template", "views": ["list", "kanban"]}
MENUS = [{"extend": "stock", "items": [_T, {"name": "คุณสมบัติสินค้า", "model": "product.attribute"}]},
         {"extend": "sale", "items": [_T]}, {"extend": "purchase", "items": [_T]}]
