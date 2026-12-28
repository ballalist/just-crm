"""สกุลเงินและอัตราแลกเปลี่ยน สกุลหลักของระบบคือบาท"""
from erp.orm import Boolean, Char, Date, Many2one, Model, One2many, Rate, UserError

MANIFEST = {"name": "สกุลเงิน", "depends": ["base"]}
ACC = {"*": "r", "account": "crwd"}


class Currency(Model):
    _name, _description, _order, _access = "res.currency", "สกุลเงิน", "name", ACC
    name = Char("รหัส", required=True, unique=True, help="เช่น USD")
    label = Char("ชื่อ")
    rate_ids = One2many("res.currency.rate", "currency_id", "อัตราแลกเปลี่ยน")
    active = Boolean("ใช้งาน", default=True)

    def rate_on(self, date):
        """บาทต่อ 1 หน่วย ใช้อัตราล่าสุดที่ไม่เกินวันที่ระบุ"""
        if not self:
            return 1
        r = self.env.sudo()["res.currency.rate"].search(
            [("currency_id", "=", self.id), ("date", "<=", date or self.env.today())], "date desc", 1)
        if not r:
            raise UserError(f"ยังไม่มีอัตราแลกเปลี่ยน {self.name} ณ วันที่ {date or self.env.today()} เพิ่มได้ที่ บัญชี > สกุลเงิน")
        return r.rate

    @classmethod
    def views(cls):
        return {"list": ["name", "label", "active"], "search": ["name", "label"], "filters": [["ปิดใช้งาน", [["active", "=", False]]]],
                "form": {"title": "name", "cols": [["label"], ["active"]],
                         "tabs": [{"label": "อัตราแลกเปลี่ยน", "field": "rate_ids", "cols": ["date", "rate"]}]}}


class CurrencyRate(Model):
    _name, _description, _order, _access = "res.currency.rate", "อัตราแลกเปลี่ยน", "date desc", ACC
    _parent, _rec_name = "currency_id", "date"
    currency_id = Many2one("res.currency", "สกุลเงิน", required=True, ondelete="cascade")
    date = Date("ตั้งแต่วันที่", required=True, default=lambda e: e.today())
    rate = Rate("บาทต่อ 1 หน่วย")

    def _check(self):
        if self.rate <= 0:
            raise UserError("อัตราแลกเปลี่ยนต้องมากกว่า 0")
        if self.search_count([("currency_id", "=", self.currency_id.id), ("date", "=", self.date), ("id", "!=", self.id)]):
            raise UserError(f"มีอัตราของวันที่ {self.date} อยู่แล้ว")


def load_data(env):
    for n, l in (("USD", "ดอลลาร์สหรัฐ"), ("EUR", "ยูโร"), ("JPY", "เยน"), ("CNY", "หยวน"), ("GBP", "ปอนด์")):
        env["res.currency"].create({"name": n, "label": l})
