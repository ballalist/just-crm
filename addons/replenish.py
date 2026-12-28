"""เติมสินค้า: สร้างใบขอซื้อ (หรือใบสั่งผลิตถ้ามีสูตร) ให้สินค้าที่คาดการณ์ต่ำกว่าจุดสั่งซื้อ"""
from erp.orm import Many2one, Model, UserError, action

MANIFEST = {"name": "เติมสินค้า", "depends": ["mrp"]}


class ProductReplenish(Model):
    _inherit = "product.product"
    supplier_id = Many2one("res.partner", "ผู้ขายหลัก", domain=[["supplier", "=", True]])

    def _shortage(self):
        """จำนวนที่ต้องเติม หักของที่อยู่ในใบขอซื้อที่ยังไม่ยืนยันแล้ว"""
        pending = self.env.sql(
            "SELECT COALESCE(SUM(l.quantity),0) FROM purchase_order_line l JOIN purchase_order o ON o.id=l.order_id "
            "WHERE o.state IN ('draft','to_approve') AND o.company_id=? AND l.product_id=?", [self.env.company.id, self.id])[0][0]
        making = self.env.sql("SELECT COALESCE(SUM(quantity),0) FROM mrp_production WHERE state='draft' AND company_id=? AND product_id=?",
                              [self.env.company.id, self.id])[0][0]
        have = self.qty_forecast + pending + making
        return round(max(self.max_qty, self.min_qty) - have, 4) if have < self.min_qty else 0

    @action(access="r")
    def run_replenish(self):
        if not self.env.has_group("purchase"):
            raise UserError("เฉพาะฝ่ายจัดซื้อสั่งเติมสินค้าได้")
        by_vendor, made, skipped = {}, 0, []
        for p in self.search([("type", "=", "goods"), ("min_qty", ">", 0)]):
            qty = p._shortage()
            if qty <= 0:
                continue
            bom = self.env["mrp.bom"].search([("product_id", "=", p.id)], limit=1)
            if bom:
                self.env["mrp.production"].create({"bom_id": bom.id, "quantity": qty})
                made += 1
            elif p.supplier_id:
                by_vendor.setdefault(p.supplier_id.id, []).append({
                    "product_id": p.id, "name": p.full_name, "quantity": qty, "price_unit": p.standard_price, "tax_id": p.purchase_tax_id.id})
            else:
                skipped.append(p.display_name)
        for vendor, lines in by_vendor.items():
            self.env["purchase.order"].create({"partner_id": vendor, "line_ids": lines})
        return {"purchase": len(by_vendor), "production": made, "skipped": skipped}

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].insert(-1, "supplier_id")
        return v
