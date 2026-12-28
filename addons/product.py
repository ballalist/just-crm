"""สินค้าและบริการ"""
from erp.orm import Boolean, Char, Many2one, Model, Money, Selection, Text, UserError

MANIFEST = {"name": "สินค้า", "depends": ["base"]}
EDIT = {"*": "r", "sales": "crwd", "purchase": "crwd", "stock": "crwd", "account": "rw"}


class Category(Model):
    _name, _description, _order, _access = "product.category", "หมวดสินค้า", "name", EDIT
    name = Char("ชื่อ", required=True, unique=True)

    @classmethod
    def views(cls):
        return {"list": ["name"], "form": {"title": "name", "cols": [[], []]}}


class Uom(Model):
    _name, _description, _order, _access = "uom.uom", "หน่วยนับ", "name", EDIT
    name = Char("ชื่อ", required=True, unique=True)

    @classmethod
    def views(cls):
        return {"list": ["name"], "form": {"title": "name", "cols": [[], []]}}


class Product(Model):
    _name, _description, _order = "product.product", "สินค้า", "name"
    _name_fields = ("name", "code", "barcode")
    _access, _log = EDIT, True
    name = Char("ชื่อสินค้า", required=True)
    code = Char("รหัสสินค้า", unique=True, copy=False)
    barcode = Char("บาร์โค้ด", unique=True, copy=False)
    type = Selection([("goods", "สินค้า (นับสต๊อก)"), ("service", "บริการ")], "ประเภท", default="goods", required=True)
    category_id = Many2one("product.category", "หมวด")
    uom_id = Many2one("uom.uom", "หน่วยนับ", required=True, default=lambda e: e["uom.uom"].search([], "id", 1))
    list_price = Money("ราคาขาย", track=True)
    standard_price = Money("ต้นทุน", track=True)
    sale_ok = Boolean("ขายได้", default=True)
    purchase_ok = Boolean("ซื้อได้", default=True)
    description = Text("รายละเอียด")
    active = Boolean("ใช้งาน", default=True)

    @property
    def full_name(self):
        return self.name

    def _display(self):
        return f"[{self.code}] {self.full_name}" if self.code else self.full_name

    def _check(self):
        for p in self:
            if p.list_price < 0 or p.standard_price < 0:
                raise UserError("ราคาติดลบไม่ได้")

    @classmethod
    def views(cls):
        return {"list": ["code", "name", "category_id", "list_price", "standard_price", "uom_id"],
                "search": ["name", "code", "barcode"],
                "filters": [["สินค้า", [["type", "=", "goods"]]], ["บริการ", [["type", "=", "service"]]],
                            ["เก็บเข้าคลังแล้ว", [["active", "=", False]]]],
                "groupby": ["category_id", "type"],
                "kanban": {"title": "name", "fields": ["code", "list_price"]},
                "form": {"title": "name", "smart": [],
                         "cols": [["type", "code", "barcode", "category_id", "uom_id"],
                                  ["list_price", "standard_price", "sale_ok", "purchase_ok", "active"]],
                         "tabs": [{"label": "รายละเอียด", "fields": ["description"]}]}}


def load_data(env):
    for n in ("ชิ้น", "กล่อง", "ชั่วโมง", "กิโลกรัม"):
        env["uom.uom"].create({"name": n})


def load_demo(env):
    cat = {n: env["product.category"].create({"name": n}).id for n in ("เฟอร์นิเจอร์", "อุปกรณ์สำนักงาน", "บริการ")}
    hour = env["uom.uom"].search([("name", "=", "ชั่วโมง")]).id
    for code, name, c, price, cost in [
            ("DESK-01", "โต๊ะทำงานไม้โอ๊ค", "เฟอร์นิเจอร์", 8900, 5200), ("CHAIR-01", "เก้าอี้สุขภาพ", "เฟอร์นิเจอร์", 4500, 2600),
            ("SHELF-01", "ชั้นวางหนังสือ", "เฟอร์นิเจอร์", 3200, 1800), ("LAMP-01", "โคมไฟตั้งโต๊ะ", "อุปกรณ์สำนักงาน", 890, 420),
            ("MON-27", "จอมอนิเตอร์ 27 นิ้ว", "อุปกรณ์สำนักงาน", 6900, 4900)]:
        env["product.product"].create({"code": code, "name": name, "category_id": cat[c],
                                       "list_price": price, "standard_price": cost})
    env["product.product"].create({"code": "SRV-INS", "name": "บริการติดตั้ง", "type": "service", "uom_id": hour,
                                   "category_id": cat["บริการ"], "list_price": 600, "standard_price": 250})
