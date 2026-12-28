"""ขายหน้าร้าน: เปิดกะ ขาย ตัดสต๊อกทันที คืนสินค้า ปิดกะแล้วลงบัญชีรวม"""
from addons.account import check_line, line_amounts, signed_lines
from addons.base import CompanyDoc, add_sequences
from erp.orm import (Boolean, Char, Datetime, Float, Many2one, Model, Money, One2many, Selection, UserError, action, money)

MANIFEST = {"name": "ขายหน้าร้าน", "depends": ["finance", "variant"]}
ACC = {"pos": "r", "account": "r"}


def _id(v):
    try:
        v = int(v)
    except OverflowError:
        v = 0
    if not 0 < v < 2 ** 63:
        raise UserError("รหัสรายการไม่ถูกต้อง")
    return v


class UserPos(Model):
    _inherit = "res.users"
    grp_pos = Boolean("ขายหน้าร้าน")

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].append("grp_pos")
        return v


class Session(CompanyDoc):
    _name, _description, _order, _access = "pos.session", "กะขายหน้าร้าน", "id desc", ACC
    name = Char("เลขที่", readonly=True)
    user_id = Many2one("res.users", "พนักงานขาย", readonly=True)
    opened = Datetime("เปิดเมื่อ", readonly=True)
    closed = Datetime("ปิดเมื่อ", readonly=True)
    opening = Money("เงินทอนตั้งต้น", readonly=True)
    counted = Money("เงินสดที่นับได้", readonly=True)
    order_ids = One2many("pos.order", "session_id", "รายการขาย", readonly=True)
    total = Money("ยอดขาย", compute=lambda s: sum(o.amount_total for o in s.order_ids), depends=["order_ids.amount_total"])
    expected = Money("เงินสดที่ควรมี", compute=lambda s: s.opening + sum(o.cash for o in s.order_ids), depends=["opening", "order_ids.cash"])
    diff = Money("เงินขาด/เกิน", compute=lambda s: s.counted - s.expected if s.state == "closed" else 0, depends=["counted", "expected", "state"])
    entry_id = Many2one("account.move", "รายการบัญชี", readonly=True)
    state = Selection([("open", "เปิดอยู่"), ("closed", "ปิดแล้ว")], "สถานะ", default="open", readonly=True)

    def _mine(self, need=True):
        if not self.env.has_group("pos"):
            raise UserError("เฉพาะพนักงานขายหน้าร้านใช้ได้")
        s = self.search([("state", "=", "open"), ("user_id", "=", self.env.uid), ("company_id", "=", self.env.company.id)], limit=1)
        if need and not s:
            raise UserError("ยังไม่ได้เปิดกะ")
        return s

    @action(access="r")
    def current(self):
        s = self._mine(need=False)
        if not s:
            return None
        return {"id": s.id, "name": s.name, "opening": s.opening, "total": s.total, "expected": s.expected, "orders": [
            {"id": o.id, "name": o.name, "total": o.amount_total, "refunded": o.refunded, "refund": bool(o.refund_of_id)}
            for o in sorted(s.order_ids, key=lambda o: -o.id)[:30]]}

    @action(access="r")
    def open_session(self, opening=0):
        if self._mine(need=False):
            raise UserError("คุณมีกะที่เปิดอยู่แล้ว")
        if Session.opening.to_db(self.env, opening) < 0:
            raise UserError("เงินทอนตั้งต้นติดลบไม่ได้")
        self.create({"name": self.env["ir.sequence"].next("POSS"), "user_id": self.env.uid, "opened": self.env.now(), "opening": opening})
        return self.current()

    @action(access="r")
    def products(self, term=""):
        self._mine()
        loc, P = self.env["stock.location"].by_usage("internal"), self.env["product.product"]
        ids = [i for i, _ in P.name_search(term, [("sale_ok", "=", True)], 60)]
        out = []
        for p in P.browse(ids):
            out.append({"id": p.id, "name": p.full_name, "code": p.code, "barcode": p.barcode, "net": p.list_price, "rate": p.sale_tax_id.total_rate, "include": p.sale_tax_id.price_include,
                        "price": money(sum(line_amounts(1, p.list_price, 0, p.sale_tax_id))),
                        "stock": p.available_at(loc) if p.type == "goods" else None})
        return out

    @action(access="r")
    def sell(self, lines, cash=0, bank=0, partner_id=None):
        """ราคาและภาษีคำนวณที่เซิร์ฟเวอร์เสมอ"""
        s, P = self._mine(), self.env["product.product"]
        if not lines:
            raise UserError("ยังไม่มีสินค้าในตะกร้า")
        rows = []
        for l in lines:
            p = P.browse(_id(l["product_id"])).exists()
            if not p or not p.sale_ok or not p.active:
                raise UserError("มีสินค้าที่ขายไม่ได้ในตะกร้า")
            rows.append({"product_id": p.id, "name": p.full_name, "quantity": l.get("quantity", 1), "discount": l.get("discount", 0),
                         "price_unit": p.list_price, "tax_id": p.sale_tax_id.id})
        o = self.env["pos.order"].create({"session_id": s.id, "name": self.env["ir.sequence"].next("POS"), "date": self.env.now(),
                                          "partner_id": partner_id, "line_ids": rows})
        if cash is None and bank is None:       # ไม่กรอก = รับเงินสดพอดี
            cash = o.amount_total
        cash, bank = (Money().to_db(self.env, x) for x in (cash, bank))
        if cash < 0 or bank < 0 or bank > o.amount_total:
            raise UserError("ยอดรับเงินไม่ถูกต้อง")
        if money(cash + bank) < o.amount_total:
            raise UserError(f"รับเงินไม่พอ ขาดอีก {money(o.amount_total - cash - bank):,.2f} บาท")
        o.write({"bank": bank, "cash": money(o.amount_total - bank), "received": cash})
        o._move_stock()
        return {"id": o.id, "name": o.name, "total": o.amount_total, "change": money(cash + bank - o.amount_total)}

    @action(access="r")
    def refund(self, order_id):
        """คืนทั้งใบ คืนเงินช่องทางเดิม"""
        s = self._mine()
        o = self.env["pos.order"].browse(_id(order_id)).exists()
        if not o or o.company_id != s.company_id or o.refund_of_id or o.refunded:
            raise UserError("คืนใบนี้ไม่ได้ หรือคืนไปแล้ว")
        r = self.env["pos.order"].create({
            "session_id": s.id, "name": self.env["ir.sequence"].next("POS"), "date": self.env.now(), "partner_id": o.partner_id.id,
            "refund_of_id": o.id, "cash": -o.cash, "bank": -o.bank, "line_ids": [{**l._copy_vals("order_id"), "origin_id": l.id} for l in o.line_ids]})
        r._move_stock()
        return {"id": r.id, "name": r.name, "total": r.amount_total}

    @action(access="r")
    def close(self, counted):
        s, acc = self._mine(), self.env["account.account"]
        if Session.counted.to_db(self.env, counted) < 0:
            raise UserError("เงินสดที่นับได้ติดลบไม่ได้")
        s.write({"counted": counted, "state": "closed", "closed": self.env.now()})
        J = self.env["account.journal"]
        cash = J.search([("type", "=", "cash"), ("account_id.code", "=", "1010"), ("company_id", "=", s.company_id.id)], limit=1) or J.of("cash")
        by = {}

        def add(account, v):
            by[account.id] = by.get(account.id, 0) + v
        add(cash.account_id, sum(o.cash for o in s.order_ids) + s.diff)
        add(J.of("cash").account_id, sum(o.bank for o in s.order_ids))
        add(acc.by_tag("cash_diff"), -s.diff)
        for o in s.order_ids:
            for l in o.line_ids:
                add(acc.by_tag("service_income" if l.product_id.type == "service" else "income"), -o.sign * l.price_subtotal)
                for t, keep, _ in l.tax_id.split(l.price_tax):
                    add(t.account_id or acc.by_tag("tax_out"), -o.sign * keep)
        rows = [(acc.browse(a), money(v)) for a, v in by.items() if money(v)]
        if rows:
            e = self.env["account.move"].create({"move_type": "entry", "ref": f"ขายหน้าร้าน {s.name}", "journal_id": cash.id, "line_ids": signed_lines(rows, s.name)})
            e.action_post()
            s.write({"entry_id": e.id})
        return {"name": s.name, "total": s.total, "expected": s.expected, "diff": s.diff}

    @classmethod
    def views(cls):
        return {"list": ["name", "user_id", "opened", "closed", "total", "diff", "state"], "groupby": ["user_id", "state"], "measure": "total",
                "form": {"title": "name", "status": "state", "status_values": ["open", "closed"],
                         "cols": [["user_id", "opened", "closed", "entry_id"], ["opening", "expected", "counted", "diff", "total"]],
                         "tabs": [{"label": "รายการขาย", "field": "order_ids", "cols": ["name", "date", "amount_total", "cash", "bank", "refunded"]}]}}


class Order(CompanyDoc):
    _name, _description, _order, _access = "pos.order", "ใบเสร็จหน้าร้าน", "id desc", ACC
    name = Char("เลขที่", readonly=True)
    session_id = Many2one("pos.session", "กะ", required=True, readonly=True)
    partner_id = Many2one("res.partner", "ลูกค้า", readonly=True)
    date = Datetime("เวลา", readonly=True)
    refund_of_id = Many2one("pos.order", "คืนจาก", readonly=True)
    refund_ids = One2many("pos.order", "refund_of_id", "ใบคืน", readonly=True)
    refunded = Boolean("คืนแล้ว", compute=lambda o: bool(o.refund_ids))
    line_ids = One2many("pos.order.line", "order_id", "รายการ", readonly=True)
    amount_untaxed = Money("ก่อนภาษี", compute=lambda o: o.sign * sum(l.price_subtotal for l in o.line_ids), depends=["line_ids.price_subtotal", "refund_of_id"])
    amount_tax = Money("ภาษีมูลค่าเพิ่ม", compute=lambda o: o.sign * sum(l.price_tax for l in o.line_ids), depends=["line_ids.price_tax", "refund_of_id"])
    amount_total = Money("รวมทั้งสิ้น", compute=lambda o: o.amount_untaxed + o.amount_tax, depends=["amount_untaxed", "amount_tax"])
    cash = Money("เงินสดสุทธิ", readonly=True)
    bank = Money("โอน/บัตร", readonly=True)
    received = Money("รับเงินสดมา", readonly=True)

    @property
    def sign(self):
        return -1 if self.refund_of_id else 1

    def _move_stock(self):
        loc = self.env["stock.location"]
        a, b = loc.by_usage("internal"), loc.by_usage("customer")
        if self.refund_of_id:
            a, b = b, a
        need, M = {}, self.env["stock.move"]
        for l in self.line_ids:
            if l.product_id.type == "goods":
                need[l.product_id.id] = need.get(l.product_id.id, 0) + l.quantity
        for pid, q in need.items():
            p = self.env["product.product"].browse(pid)
            if not self.refund_of_id and q > p.available_at(a) + 1e-6:
                raise UserError(f"{p.display_name} เหลือขายได้ {p.available_at(a):g}")
            m = M.browse(()).create({"product_id": pid, "quantity": q, "qty_done": q, "state": "done", "location_id": a.id,
                                     "location_dest_id": b.id, "note": self.name})
            M += m
            if self.refund_of_id:       # คืนเข้าล็อตเดิมตามจำนวนที่ขายไป
                L = self.env["stock.move.lot"]
                for x in L.search([("move_id.note", "=", self.refund_of_id.name), ("product_id", "=", pid), ("company_id", "=", self.company_id.id)]):
                    L.create({"move_id": m.id, "product_id": pid, "lot_id": x.lot_id.id, "qty": x.qty})
        M._on_done()
        if self.refund_of_id:
            b._goods_arrived()

    @classmethod
    def views(cls):
        return {"list": ["name", "date", "partner_id", "amount_total", "session_id"], "search": ["name", "partner_id"], "groupby": ["session_id"],
                "measure": "amount_total",
                "form": {"title": "name", "print": [], "cols": [["session_id", "partner_id", "refund_of_id"], ["date", "cash", "bank", "received"]],
                         "tabs": [{"label": "รายการ", "field": "line_ids", "cols": ["product_id", "name", "quantity", "price_unit", "discount", "price_subtotal", "price_tax"]}],
                         "totals": ["amount_untaxed", "amount_tax", "amount_total"]}}


class OrderLine(Model):
    _name, _description, _order, _access, _parent = "pos.order.line", "รายการขายหน้าร้าน", "id", ACC, "order_id"
    order_id = Many2one("pos.order", required=True, ondelete="cascade", readonly=True)
    product_id = Many2one("product.product", "สินค้า", required=True, readonly=True)
    name = Char("รายละเอียด", required=True, readonly=True)
    quantity = Float("จำนวน", default=1, readonly=True)
    price_unit = Money("ราคา/หน่วย", readonly=True)
    discount = Float("ส่วนลด %", readonly=True)
    tax_id = Many2one("account.tax", "ภาษี", readonly=True)
    origin_id = Many2one("pos.order.line", "รายการที่คืน", readonly=True)
    price_subtotal = Money("จำนวนเงิน", compute=lambda l: l._amounts()[0], depends=["quantity", "price_unit", "discount", "tax_id", "origin_id"])
    price_tax = Money("ภาษี", compute=lambda l: l._amounts()[1], depends=["quantity", "price_unit", "discount", "tax_id", "origin_id"])

    def _amounts(self):
        """ใบคืนใช้ยอดเดิมเสมอ แม้อัตราภาษีเปลี่ยนไปแล้ว"""
        o = self.origin_id
        return (o.price_subtotal, o.price_tax) if o else line_amounts(self.quantity, self.price_unit, self.discount, self.tax_id)

    def _check(self):
        check_line(self, self.quantity)


class EntryPos(Model):
    _inherit = "account.move"

    def _made_by(self):
        if self.env["pos.session"].search_count([("entry_id", "=", self.id)]):
            return "การปิดกะขายหน้าร้าน แก้ที่นี่ไม่ได้"
        return super()._made_by()


class VatPos(Model):
    _inherit = "account.report"

    def _extra_sales_vat(self, start, end):
        rows = super()._extra_sales_vat(start, end)
        for s in self.env["pos.session"].search([("entry_id.date", ">=", start), ("entry_id.date", "<=", end), ("company_id", "=", self.env.company.id)], "id"):
            rows.append([f"{s.entry_id.date}  {s.name}  ขายหน้าร้าน", money(sum(o.amount_untaxed for o in s.order_ids)), money(sum(o.amount_tax for o in s.order_ids))])
        return rows


def load_data(env):
    add_sequences(env, [("POS", "ใบเสร็จหน้าร้าน", "POS/{year}/", 6), ("POSS", "กะขายหน้าร้าน", "SHIFT/", 5)])


MENUS = [{"id": "pos", "name": "ขายหน้าร้าน", "icon": "store", "color": "#1f7a8a", "groups": ["pos"], "sequence": 22,
          "items": [{"name": "ขาย", "page": "pos"}, {"name": "ใบเสร็จ", "model": "pos.order", "views": ["list", "graph"]},
                    {"name": "กะ", "model": "pos.session"}]},
         {"extend": "account", "items": [{"name": "กะขายหน้าร้าน", "model": "pos.session"}]}]
