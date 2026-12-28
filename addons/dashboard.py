"""ภาพรวมกิจการ แสดงเฉพาะส่วนที่ผู้ใช้มีสิทธิ์"""
import datetime

from erp.orm import Model, action

MANIFEST = {"name": "ภาพรวม", "depends": ["crm", "replenish"]}


class Dashboard(Model):
    _name, _description, _abstract = "board.dashboard", "ภาพรวม", True
    _access = {"sales": "r", "purchase": "r", "stock": "r", "account": "r"}

    @action(access="r")
    def data(self):
        env, tiles, out = self.env, [], {}
        one = lambda q, *p: env.sql(q, p)[0][0] or 0
        today = env.today()
        user = env.as_user()

        def rows(model):
            """แถวที่ผู้ใช้คนนี้เห็นได้ เป็นเงื่อนไข SQL พร้อมพารามิเตอร์"""
            w, p = user[model]._query([])
            t = user[model]._table
            return f"id IN (SELECT id FROM {t} WHERE {w})", p
        see = lambda group, model: env.has_group(group) and user[model]._can("r")
        month = today[:7]

        def tile(label, value, model, domain, money=True):
            tiles.append({"label": label, "value": value, "money": money, "model": model, "domain": domain})

        if see("sales", "sale.order"):
            me, p = rows("sale.order")
            tile("ยอดขายเดือนนี้", one(f"SELECT SUM(amount_base) FROM sale_order WHERE {me} AND state='confirmed' AND substr(date,1,7)=?", *p, month),
                 "sale.order", [["state", "=", "confirmed"], ["date", ">=", month + "-01"]])
            tile("ใบเสนอราคาที่รอปิด", one(f"SELECT SUM(amount_base) FROM sale_order WHERE {me} AND state IN ('draft','sent')", *p),
                 "sale.order", [["state", "in", ["draft", "sent"]]])
            first = datetime.date.fromisoformat(month + "-01")
            months = []
            for _ in range(6):
                months.insert(0, first.isoformat()[:7])
                first = (first - datetime.timedelta(days=1)).replace(day=1)
            got = dict(env.sql(f"SELECT substr(date,1,7), SUM(amount_base) FROM sale_order WHERE {me} AND state='confirmed' GROUP BY 1", p))
            out["sales"] = [[m, got.get(m, 0)] for m in months]
            out["top"] = [[env.sudo()["product.product"].browse(r[0]).full_name, r[1]] for r in env.sql(
                "SELECT p.id, SUM(l.price_subtotal*o.currency_rate) FROM sale_order_line l JOIN sale_order o ON o.id=l.order_id "
                f"JOIN product_product p ON p.id=l.product_id WHERE o.{me} AND o.state='confirmed' GROUP BY p.id ORDER BY 2 DESC LIMIT 5", p)]
        if see("account", "account.move"):
            me, p = rows("account.move")
            for label, typ in (("ลูกหนี้ค้างรับ", "out_invoice"), ("เจ้าหนี้ค้างจ่าย", "in_invoice")):
                tile(label, one(f"SELECT SUM(amount_residual*currency_rate) FROM account_move WHERE {me} AND move_type=?", *p, typ),
                     "account.move", [["move_type", "=", typ], ["amount_residual", ">", 0]])
        if see("stock", "stock.picking"):
            me, p = rows("stock.picking")
            tile("ใบส่งของที่รอส่ง", one(f"SELECT COUNT(*) FROM stock_picking WHERE {me} AND kind='out' AND state IN ('waiting','ready')", *p),
                 "stock.picking", [["kind", "=", "out"], ["state", "in", ["waiting", "ready"]]], False)
        if env.has_group("stock") or env.has_group("purchase"):
            out["low"] = [{"id": p.id, "name": p.display_name, "qty": p.qty_on_hand, "min": p.min_qty}
                          for p in user["product.product"].search([("type", "=", "goods"), ("min_qty", ">", 0)])
                          if p.qty_on_hand < p.min_qty]
            out["can_replenish"] = env.has_group("purchase")
        return {"tiles": tiles, **out}


MENUS = [{"id": "dashboard", "name": "ภาพรวม", "icon": "chart", "color": "#44546a",
          "groups": ["sales", "purchase", "stock", "account"], "sequence": 1,
          "items": [{"name": "ภาพรวม", "page": "dashboard"}]}]
