"""ร้านค้าออนไลน์: หน้าสาธารณะ /shop ลูกค้าสั่งซื้อแล้วเข้าเป็นใบเสนอราคาให้ฝ่ายขายยืนยัน"""
import re

from addons.account import line_amounts
from erp.orm import Boolean, Char, Model, UserError, money

MANIFEST = {"name": "ร้านค้าออนไลน์", "depends": ["pos", "crm"]}


class ProductShop(Model):
    _inherit = "product.product"
    published = Boolean("แสดงในร้านออนไลน์", copy=False)

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].insert(-1, "published")
        v["filters"].append(["แสดงในร้านออนไลน์", [["published", "=", True]]])
        return v


class OrderShop(Model):
    _inherit = "sale.order"
    web = Boolean("จากร้านออนไลน์", readonly=True, copy=False)
    web_contact = Char("ผู้สั่ง", readonly=True, copy=False)

    @classmethod
    def views(cls):
        v = super().views()
        v["filters"].append(["จากร้านออนไลน์", [["web", "=", True]]])
        v["form"]["cols"][0].append(["web_contact", [["web", "=", True]]])
        return v


def _price(p):
    return money(sum(line_amounts(1, p.list_price, 0, p.sale_tax_id)))


def _on_sale(env, extra=()):
    return env["product.product"].search([("published", "=", True), ("sale_ok", "=", True), *extra], "name", 200)


def products(env, body):
    loc = env["stock.location"].by_usage("internal")
    term = str(body.get("term") or "").strip()[:100]
    found = _on_sale(env, ["|", ("name", "ilike", term), ("variant_name", "ilike", term)] if term else ())
    return {"shop": env.company.name, "products": [
        {"id": p.id, "name": p.full_name, "category": p.category_id.name, "description": p.description, "price": _price(p), "net": p.list_price,
         "rate": p.sale_tax_id.total_rate, "include": p.sale_tax_id.price_include,
         "unit": p.uom_id.name, "available": p.type == "service" or p.available_at(loc) > 0} for p in found]}


def order(env, body):
    text = lambda k, n: re.sub(r"\s+", " ", str(body.get(k) or "")).strip()[:n]
    name, phone, email, address = text("name", 100), text("phone", 30), text("email", 100).lower(), text("address", 300)
    if not name or not re.fullmatch(r"[0-9+\- ]{9,20}", phone) or not address:
        raise UserError("กรุณากรอกชื่อ เบอร์โทร และที่อยู่ให้ครบ")
    if email and not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", email):
        raise UserError("อีเมลไม่ถูกต้อง")
    items = body.get("items")
    if not isinstance(items, list) or not 0 < len(items) <= 50:
        raise UserError("ตะกร้าว่างหรือมีรายการมากเกินไป")
    ids = [it["id"] for it in items if type(it.get("id")) is int and 0 < it["id"] < 2 ** 63]
    ok, lines = {p.id: p for p in _on_sale(env, [("id", "in", ids)])}, []
    for it in items:
        p, q = ok.get(it.get("id")), it.get("quantity")
        if p is None:
            raise UserError("มีสินค้าที่ไม่ได้ขายแล้วในตะกร้า")
        if type(q) is not int or not 1 <= q <= 999:
            raise UserError("จำนวนต้องเป็น 1 ถึง 999")
        lines.append({"product_id": p.id, "name": p.full_name, "quantity": q, "price_unit": p.list_price, "tax_id": p.sale_tax_id.id})
    P = env["res.partner"]      # ไม่แก้ข้อมูลลูกค้าเดิมจากหน้าสาธารณะ
    partner = P.search([("email", "=", email), ("customer", "=", True)], limit=1) if email else P
    partner = partner or P.create({"name": name, "kind": "person", "phone": phone, "email": email, "street": address})
    o = env["sale.order"].create({"partner_id": partner.id, "web": True, "web_contact": f"{name} {phone}", "user_id": None,
                                  "note": f"ส่งที่: {address}", "line_ids": lines})
    o.message_post("ลูกค้าสั่งซื้อจากร้านออนไลน์", kind="log")
    return {"name": o.name, "total": o.amount_total}


PUBLIC = {"products": products, "order": order}


def load_demo(env):
    env["product.product"].search([("sale_ok", "=", True)]).write({"published": True})


MENUS = [{"extend": "sale", "items": [{"name": "คำสั่งซื้อออนไลน์", "model": "sale.order", "domain": [["web", "=", True]]}]}]
