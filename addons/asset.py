"""สินทรัพย์ถาวร: ทะเบียน ค่าเสื่อมราคาเส้นตรงคิดเป็นวัน ตัดจำหน่าย และปรับมูลค่าเงินตราต่างประเทศสิ้นงวด"""
import datetime

from addons.account import ensure_accounts, post_entry, undo_entry
from addons.base import CompanyDoc, add_sequences
from erp.orm import Boolean, Char, Date, Integer, Many2one, Model, Money, One2many, Rate, Selection, Text, UserError, action, money

MANIFEST = {"name": "สินทรัพย์และปิดงวด", "depends": ["finance"]}
ACC = {"account": "crwd"}
tag = lambda t: (lambda e: e["account.account"].by_tag(t))
iso = datetime.date.fromisoformat


class Asset(CompanyDoc):
    _name, _description, _order, _access, _log = "account.asset", "สินทรัพย์ถาวร", "id desc", ACC, True
    _name_fields = ("name", "code", "serial")
    name = Char("ชื่อ", required=True)
    code = Char("รหัส", readonly=True, copy=False)
    serial = Char("หมายเลขเครื่อง", copy=False)
    bill_id = Many2one("account.move", "บิลที่ซื้อ", domain=[["move_type", "=", "in_invoice"], ["state", "=", "posted"]], copy=False,
                       help="การซื้อลงบัญชีที่บิล โดยเลือกบัญชีสินทรัพย์ในรายการบิล")
    date_start = Date("เริ่มใช้งาน", required=True, default=lambda e: e.today())
    cost = Money("ราคาทุน", required=True)
    salvage = Money("มูลค่าซาก", default=1)
    years = Integer("อายุใช้งาน (ปี)", default=5)
    asset_account_id = Many2one("account.account", "บัญชีสินทรัพย์", required=True, domain=[["type", "=", "asset"]], default=tag("fixed_asset"))
    accum_account_id = Many2one("account.account", "บัญชีค่าเสื่อมสะสม", required=True, domain=[["type", "=", "asset"]], default=tag("accum_dep"))
    expense_account_id = Many2one("account.account", "บัญชีค่าเสื่อมราคา", required=True, domain=[["type", "=", "expense"]], default=tag("depreciation"))
    opening = Money("ค่าเสื่อมสะสมยกมา", copy=False, help="ค่าเสื่อมที่ลงบัญชีก่อนเริ่มใช้ระบบนี้")
    line_ids = One2many("account.asset.line", "asset_id", "ค่าเสื่อมราคา", readonly=True, copy=False)
    depreciated = Money("ค่าเสื่อมสะสม", compute=lambda a: a.opening + sum(l.amount for l in a.line_ids), depends=["opening", "line_ids.amount"])
    book_value = Money("มูลค่าตามบัญชี", compute=lambda a: 0 if a.state == "sold" else a.cost - a.depreciated, depends=["cost", "depreciated", "state"])
    sold_date = Date("วันที่จำหน่าย", copy=False)
    sold_price = Money("ราคาขาย", copy=False, help="ไม่รวมภาษีขาย ถ้าออกใบกำกับภาษีให้ใส่ 0 แล้วออกใบแจ้งหนี้แยก")
    journal_id = Many2one("account.journal", "รับเงินเข้า", domain=[["type", "=", "cash"]], copy=False, default=lambda e: e["account.journal"].of("cash"))
    sold_entry_id = Many2one("account.move", "รายการจำหน่าย", readonly=True, copy=False)
    note = Text("หมายเหตุ")
    state = Selection([("draft", "ร่าง"), ("running", "ใช้งาน"), ("sold", "จำหน่ายแล้ว")], "สถานะ", default="draft", readonly=True, track=True, copy=False)

    def _display(self):
        return f"[{self.code}] {self.name}" if self.code else self.name

    def _locked(self):
        return "สินทรัพย์นี้จำหน่ายแล้ว แก้ไขไม่ได้" if self.state == "sold" else None

    def _readonly_fields(self):
        """แก้แผนค่าเสื่อมไม่ได้เมื่อคิดค่าเสื่อมไปแล้ว"""
        return {"date_start", "cost", "salvage", "years", "opening", "asset_account_id", "accum_account_id", "expense_account_id"} if self.line_ids else set()

    def _check(self):
        if self.cost <= 0 or not 0 <= self.salvage < self.cost or not 1 <= self.years <= 100:
            raise UserError("ราคาทุนต้องมากกว่ามูลค่าซาก และอายุใช้งานอยู่ระหว่าง 1 ถึง 100 ปี")
        if self.date_start >= "9000":
            raise UserError("วันที่เริ่มใช้งานไกลเกินไป")
        if not 0 <= self.opening <= self.cost - self.salvage:
            raise UserError("ค่าเสื่อมสะสมยกมาต้องไม่เกินราคาทุนหักมูลค่าซาก")

    def unlink(self):
        if any(a.state != "draft" for a in self):
            raise UserError("ลบสินทรัพย์ที่เปิดใช้งานแล้วไม่ได้ ให้ตัดจำหน่ายแทน")
        return super().unlink()

    def _until(self, date):
        """ค่าเสื่อมสะสมที่ควรมี ณ สิ้นวันที่ระบุ"""
        start = iso(self.date_start)
        try:
            end = start.replace(year=start.year + self.years)
        except ValueError:      # 29 ก.พ.
            end = start.replace(year=start.year + self.years, day=28)
        used, life = (iso(date) - start).days + 1, (end - start).days
        return money((self.cost - self.salvage) * min(max(used, 0), life) / life)

    @action
    def action_confirm(self):
        if self.state != "draft":
            raise UserError("เปิดใช้งานไปแล้ว")
        self.write({"state": "running", "code": self.code or self.env["ir.sequence"].next("FA", self.date_start)})

    @action
    def action_dispose(self):
        """ตัดจำหน่าย: คิดค่าเสื่อมถึงวันที่จำหน่าย ล้างราคาทุนและค่าเสื่อมสะสม ส่วนต่างเป็นกำไร/ขาดทุน"""
        if self.state != "running":
            raise UserError("จำหน่ายได้เฉพาะสินทรัพย์ที่ใช้งานอยู่")
        if not self.sold_date or self.sold_price < 0:
            raise UserError("กรุณากรอกวันที่จำหน่าย และราคาขายที่ไม่ติดลบ")
        if self.sold_date < self.date_start or any(l.date > self.sold_date for l in self.line_ids):
            raise UserError("วันที่จำหน่ายต้องไม่ก่อนวันเริ่มใช้หรือค่าเสื่อมงวดล่าสุดที่ลงแล้ว")
        if self.sold_price and self.journal_id.type != "cash":
            raise UserError("กรุณาเลือกบัญชีที่รับเงิน")
        acc, last = self.env["account.account"], max(money(self._until(self.sold_date) - self.depreciated), 0)
        done = money(self.depreciated + last)
        rows = [(self.expense_account_id, last), (self.accum_account_id, money(done - last)), (self.asset_account_id, -self.cost),
                (self.journal_id.account_id, self.sold_price), (acc.by_tag("asset_gain"), money(self.cost - done - self.sold_price))]
        e = post_entry(self.env, self.sold_date, f"จำหน่าย {self.display_name}", rows, "การจำหน่ายสินทรัพย์ ให้ยกเลิกที่ทะเบียนสินทรัพย์", self.journal_id)
        if last:
            self.env["account.asset.line"].create({"asset_id": self.id, "date": self.sold_date, "amount": last, "final": True})
        self.write({"state": "sold", "sold_entry_id": e.id})

    @action
    def action_undo_dispose(self):
        if self.state != "sold":
            raise UserError("สินทรัพย์นี้ยังไม่ได้จำหน่าย")
        undo_entry(self.sold_entry_id, f"ยกเลิกจำหน่าย {self.display_name}")
        self.line_ids.filtered(lambda l: l.final).unlink()
        self.write({"state": "running", "sold_entry_id": None})

    @classmethod
    def views(cls):
        run = [["state", "=", "running"]]
        return {"list": ["code", "name", "date_start", "cost", "depreciated", "book_value", "state"], "search": ["code", "name", "serial"],
                "groupby": ["asset_account_id", "state"], "measure": "cost", "filters": [["ใช้งานอยู่", run]],
                "form": {"title": "name", "status": "state", "status_values": ["draft", "running", "sold"], "buttons": [
                    {"name": "action_confirm", "label": "เปิดใช้งาน", "primary": 1, "when": [["state", "=", "draft"]]},
                    {"name": "action_dispose", "label": "ตัดจำหน่าย", "confirm": "ตัดจำหน่ายและลงบัญชีตามวันที่และราคาที่กรอก?", "when": [*run, ["sold_date", "!=", ""]]},
                    {"name": "action_undo_dispose", "label": "ยกเลิกการจำหน่าย", "confirm": "กลับรายการจำหน่าย?", "when": [["state", "=", "sold"]]}],
                    "cols": [["code", "serial", "bill_id", "date_start", "cost", "salvage", "years"],
                             ["opening", "depreciated", "book_value", "asset_account_id", "accum_account_id", "expense_account_id"]],
                    "tabs": [{"label": "ค่าเสื่อมราคา", "field": "line_ids", "cols": ["date", "amount", "run_id"]},
                             {"label": "จำหน่าย", "fields": ["sold_date", "sold_price", "journal_id", "sold_entry_id"], "when": [["state", "!=", "draft"]]},
                             {"label": "หมายเหตุ", "fields": ["note"]}]}}


class AssetRun(CompanyDoc):
    _name, _description, _order, _access, _log = "account.asset.run", "รอบค่าเสื่อมราคา", "date desc, id desc", ACC, True
    _rec_name = "date"
    date = Date("คิดถึงสิ้นวันที่", required=True, default=lambda e: (iso(e.today()).replace(day=1) - datetime.timedelta(days=1)).isoformat(), copy=False)
    line_ids = One2many("account.asset.line", "run_id", "รายการ", readonly=True, copy=False)
    total = Money("รวมค่าเสื่อม", compute=lambda r: sum(l.amount for l in r.line_ids), depends=["line_ids.amount"])
    entry_id = Many2one("account.move", "รายการบัญชี", readonly=True, copy=False)
    state = Selection([("draft", "ร่าง"), ("posted", "ลงบัญชีแล้ว"), ("cancel", "ยกเลิก")], "สถานะ", default="draft", readonly=True, track=True, copy=False)

    def _display(self):
        return f"ค่าเสื่อมถึง {self.date}"

    def _locked(self):
        return None if self.state == "draft" else "รอบนี้ลงบัญชีหรือยกเลิกแล้ว แก้ไขไม่ได้"

    def unlink(self):
        if any(r.state != "draft" for r in self):
            raise UserError("ลบได้เฉพาะร่าง")
        return super().unlink()

    @action
    def action_post(self):
        if self.state != "draft":
            raise UserError("รอบนี้ลงบัญชีหรือยกเลิกไปแล้ว")
        if self.search_count([("state", "=", "posted"), ("date", ">=", self.date), ("company_id", "=", self.company_id.id)]):
            raise UserError("มีรอบที่คิดค่าเสื่อมถึงวันนี้หรือหลังจากนี้แล้ว")
        by = {}
        for a in self.env["account.asset"].search([("state", "=", "running"), ("company_id", "=", self.company_id.id)], "id"):
            v = money(a._until(self.date) - a.depreciated)
            if v > 0:
                self.env["account.asset.line"].create({"asset_id": a.id, "run_id": self.id, "date": self.date, "amount": v})
                for acc, x in ((a.expense_account_id, v), (a.accum_account_id, -v)):
                    by[acc] = by.get(acc, 0) + x
        if not by:
            raise UserError("ไม่มีค่าเสื่อมต้องลงในงวดนี้")
        e = post_entry(self.env, self.date, self.display_name, by.items(), "รอบค่าเสื่อมราคา ให้ยกเลิกที่ บัญชี > ค่าเสื่อมราคา")
        self.write({"state": "posted", "entry_id": e.id})

    @action
    def action_cancel(self):
        if self.state != "posted":
            raise UserError("ยกเลิกได้เฉพาะรอบที่ลงบัญชีแล้ว")
        for l in self.line_ids:
            if l.asset_id.state == "sold" or any(o.id > l.id for o in l.asset_id.line_ids):
                raise UserError(f"{l.asset_id.display_name} มีค่าเสื่อมงวดหลังหรือจำหน่ายไปแล้ว ต้องยกเลิกรายการล่าสุดก่อน")
        undo_entry(self.entry_id, f"ยกเลิก{self.display_name}")
        self.line_ids.unlink()
        self.write({"state": "cancel"})

    @classmethod
    def views(cls):
        return {"list": ["date", "total", "state"], "no_copy": True,
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "posted"], "buttons": [
                    {"name": "action_post", "label": "คำนวณและลงบัญชี", "primary": 1, "when": [["state", "=", "draft"]]},
                    {"name": "action_cancel", "label": "ยกเลิก", "confirm": "กลับรายการค่าเสื่อมของรอบนี้?", "when": [["state", "=", "posted"]]}],
                    "cols": [["date"], ["total", "entry_id"]], "tabs": [{"label": "รายการ", "field": "line_ids", "cols": ["asset_id", "amount"]}]}}


class AssetLine(Model):
    _name, _description, _order, _parent, _rec_name = "account.asset.line", "ค่าเสื่อมราคา", "date, id", "asset_id", "date"
    _access = {"account": "r"}
    asset_id = Many2one("account.asset", "สินทรัพย์", required=True, readonly=True)
    run_id = Many2one("account.asset.run", "รอบ", readonly=True)
    date = Date("ถึงวันที่", readonly=True)
    amount = Money("ค่าเสื่อมราคา", readonly=True)
    final = Boolean("งวดจำหน่าย", readonly=True)


# ------------------------------------------------ ปรับมูลค่าเงินตราต่างประเทศสิ้นงวด
class Revaluation(CompanyDoc):
    _name, _description, _order, _access, _log = "account.revaluation", "ปรับมูลค่าเงินตราต่างประเทศ", "date desc, id desc", ACC, True
    _rec_name = "date"
    date = Date("ณ วันที่", required=True, default=lambda e: (iso(e.today()).replace(day=1) - datetime.timedelta(days=1)).isoformat(), copy=False,
                help="ใช้อัตราแลกเปลี่ยนล่าสุดที่ไม่เกินวันนี้ และกลับรายการให้ในวันถัดไป")
    line_ids = One2many("account.revaluation.line", "run_id", "รายการ", readonly=True, copy=False)
    total = Money("กำไร (ขาดทุน)", compute=lambda r: sum(l.gain for l in r.line_ids), depends=["line_ids.gain"])
    entry_id = Many2one("account.move", "รายการบัญชี", readonly=True, copy=False)
    back_id = Many2one("account.move", "รายการกลับ", readonly=True, copy=False)
    state = Selection([("draft", "ร่าง"), ("posted", "ลงบัญชีแล้ว"), ("cancel", "ยกเลิก")], "สถานะ", default="draft", readonly=True, track=True, copy=False)

    def _display(self):
        return f"ปรับมูลค่า ณ {self.date}"

    def _locked(self):
        return None if self.state == "draft" else "รายการนี้ลงบัญชีหรือยกเลิกแล้ว แก้ไขไม่ได้"

    def _check(self):
        if self.date >= "9000":
            raise UserError("วันที่ไกลเกินไป")

    def unlink(self):
        if any(r.state != "draft" for r in self):
            raise UserError("ลบได้เฉพาะร่าง")
        return super().unlink()

    def _open(self, m):
        """(ยอดค้างตามสกุลเงิน, ยอดค้างเป็นบาท) ของเอกสาร ณ วันที่ปรับ ไม่นับการชำระหลังจากนั้น"""
        day, party = self.date, self.env["account.account"].by_tag("receivable" if m.move_type.startswith("out_") else "payable")
        left, base = m.amount_total, abs(sum(l.debit - l.credit for l in m.line_ids if l.account_id == party))
        # การชำระที่ยกเลิกหลังวันปรับ ยังตัดหนี้อยู่ ณ วันนั้น / เงินล่วงหน้านับตั้งแต่วันที่รับเงิน เพราะอยู่ในบัญชีลูกหนี้แล้ว
        used = [(p.amount, p.settled_base) for p in m.payment_ids if p.date <= day and (p.state == "posted" or (p.cancel_date or "") > day)]
        used += [(a.amount, a.settled_base) for a in m.allocation_ids if a.payment_id.date <= day]
        used += [(r.applied_amount, r.applied_base) for r in m.refund_ids if r.state == "posted" and r.date <= day]
        used.append((m.applied_amount, m.applied_base))
        return money(left - sum(u[0] for u in used)), money(base - sum(u[1] for u in used))

    @action
    def action_compute(self):
        if self.state != "draft":
            raise UserError("รายการนี้ลงบัญชีหรือยกเลิกไปแล้ว")
        self.line_ids.unlink()
        for m in self.env["account.move"].search([("state", "=", "posted"), ("move_type", "!=", "entry"), ("currency_id", "!=", None),
                                                  ("date", "<=", self.date), ("company_id", "=", self.company_id.id)], "date, id"):
            left, base = self._open(m)
            if left > 0:
                rate = m.currency_id.rate_on(self.date)
                now = money(left * rate)
                sign = 1 if m.move_type in ("out_invoice", "in_refund") else -1
                self.env["account.revaluation.line"].create({"run_id": self.id, "move_id": m.id, "amount": left, "rate": rate, "book": base, "now": now,
                                                             "gain": sign * (now - base)})
        if not self.line_ids:
            raise UserError("ไม่มีเอกสารสกุลเงินต่างประเทศค้างชำระ ณ วันนี้")

    @action
    def action_post(self):
        self.action_compute()
        if self.search_count([("state", "=", "posted"), ("date", "=", self.date), ("company_id", "=", self.company_id.id)]):
            raise UserError("ปรับมูลค่าของวันนี้ไปแล้ว")
        acc, by = self.env["account.account"], {}
        for l in self.line_ids:
            by[l.move_id.move_type.startswith("out_")] = by.get(l.move_id.move_type.startswith("out_"), 0) + l.gain
        rows = [(acc.by_tag("receivable" if out else "payable"), money(v)) for out, v in by.items()] + [(acc.by_tag("fx"), -self.total)]
        if not any(v for _, v in rows):
            raise UserError("อัตราไม่เปลี่ยน ไม่มีผลต่างต้องลงบัญชี")
        src = "การปรับมูลค่าเงินตราต่างประเทศ ให้ยกเลิกที่ บัญชี > ปรับมูลค่าเงินตรา"
        e = post_entry(self.env, self.date, self.display_name, rows, src)
        after = (iso(self.date) + datetime.timedelta(days=1)).isoformat()
        b = post_entry(self.env, after, f"กลับรายการ {self.display_name}", [(a, -v) for a, v in rows], src)
        self.write({"state": "posted", "entry_id": e.id, "back_id": b.id})

    @action
    def action_cancel(self):
        if self.state != "posted":
            raise UserError("ยกเลิกได้เฉพาะรายการที่ลงบัญชีแล้ว")
        if (self.company_id.lock_date or "") >= self.date:
            raise UserError("ปิดงวดนี้แล้ว ยกเลิกไม่ได้ และไม่จำเป็น เพราะรายการถูกกลับให้ในวันถัดไปแล้ว")
        for e in (self.entry_id, self.back_id):
            undo_entry(e, f"ยกเลิก {e.ref}")
        self.write({"state": "cancel"})

    @classmethod
    def views(cls):
        draft = [["state", "=", "draft"]]
        return {"list": ["date", "total", "state"], "no_copy": True,
                "form": {"title": "display_name", "status": "state", "status_values": ["draft", "posted"], "buttons": [
                    {"name": "action_compute", "label": "คำนวณ", "when": draft}, {"name": "action_post", "label": "ลงบัญชี", "primary": 1, "when": draft},
                    {"name": "action_cancel", "label": "ยกเลิก", "confirm": "กลับรายการปรับมูลค่านี้?", "when": [["state", "=", "posted"]]}],
                    "cols": [["date", "total"], ["entry_id", "back_id"]],
                    "tabs": [{"label": "รายการ", "field": "line_ids", "cols": ["move_id", "amount", "rate", "book", "now", "gain"]}]}}


class RevaluationLine(Model):
    _name, _description, _order, _parent, _rec_name = "account.revaluation.line", "รายการปรับมูลค่า", "id", "run_id", "id"
    _access = {"account": "r"}
    run_id = Many2one("account.revaluation", required=True, readonly=True, ondelete="cascade")
    move_id = Many2one("account.move", "เอกสาร", readonly=True)
    amount = Money("ยอดค้าง (สกุลเดิม)", readonly=True)
    rate = Rate("อัตราใหม่", readonly=True)
    book = Money("บาทตามบัญชี", readonly=True)
    now = Money("บาทตามอัตราใหม่", readonly=True)
    gain = Money("กำไร (ขาดทุน)", readonly=True)


def load_data(env):
    add_sequences(env, [("FA", "สินทรัพย์ถาวร", "FA/{year}/", 4)])
    ensure_accounts(env, [("1210", "อุปกรณ์สำนักงาน", "asset", "fixed_asset"), ("1290", "ค่าเสื่อมราคาสะสม", "asset", "accum_dep"),
                          ("5600", "ค่าเสื่อมราคา", "expense", "depreciation"), ("5970", "กำไร/ขาดทุนจากการจำหน่ายสินทรัพย์", "expense", "asset_gain")])


MENUS = [{"extend": "account", "items": [{"name": "สินทรัพย์", "model": "account.asset", "views": ["list", "graph"]},
                                         {"name": "ค่าเสื่อมราคา", "model": "account.asset.run"},
                                         {"name": "ปรับมูลค่าเงินตรา", "model": "account.revaluation"}]}]
