"""ปฏิทินนัดหมายของทีม"""
import datetime

from addons.base import CompanyDoc
from erp.orm import Boolean, Char, Datetime, Date, Many2many, Many2one, Text, UserError

MANIFEST = {"name": "ปฏิทิน", "depends": ["base"]}


def soon(hours):
    """ต้นชั่วโมงถัดไป"""
    t = datetime.datetime.now().replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1 + hours)
    return t.isoformat(sep=" ", timespec="seconds")


class Meeting(CompanyDoc):
    _name, _description, _order, _access, _log = "calendar.event", "นัดหมาย", "start, id", {"*": "crwd"}, True
    _attach_locked = False
    name = Char("เรื่อง", required=True)
    start = Datetime("เริ่ม", required=True, default=lambda e: soon(0), track=True)
    stop = Datetime("ถึง", required=True, default=lambda e: soon(1), track=True)
    date = Date("วันที่เริ่ม", compute=lambda m: m.start[:10], depends=["start"])
    date_stop = Date("วันที่จบ", compute=lambda m: (datetime.datetime.fromisoformat(m.stop) - datetime.timedelta(seconds=1)).date().isoformat(), depends=["stop"])
    user_id = Many2one("res.users", "ผู้นัด", readonly=True, copy=False, default=lambda e: e.uid, ondelete="set null")
    user_ids = Many2many("res.users", "ผู้เข้าร่วม")
    partner_id = Many2one("res.partner", "ลูกค้า/ผู้ติดต่อ", ondelete="set null")
    place = Char("สถานที่")
    private = Boolean("ส่วนตัว", help="เห็นเฉพาะผู้นัดและผู้เข้าร่วม")
    note = Text("รายละเอียด")

    def _rule(self):
        orphan = ["|", ("user_id", "=", None)] if self.env.has_group("admin") else []     # ผู้นัดถูกลบบัญชีไปแล้ว
        return [*orphan, "|", "|", ("private", "=", False), ("user_id", "=", self.env.uid), ("user_ids", "in", [self.env.uid])]

    def _locked(self):
        mine = self.user_id.id in (self.env.uid, None) or self.env.has_group("admin")
        return None if mine else "แก้ไขได้เฉพาะผู้นัดหมาย"

    def _check(self):
        if self.stop <= self.start:
            raise UserError("เวลาสิ้นสุดต้องหลังเวลาเริ่ม")

    @classmethod
    def views(cls):
        return {"list": ["start", "stop", "name", "partner_id", "place", "user_id"], "search": ["name", "partner_id", "place"], "order": "start desc",
                "filters": [["ที่ฉันเกี่ยวข้อง", ["|", ["user_id", "=", "@uid"], ["user_ids", "in", ["@uid"]]]], ["ตั้งแต่วันนี้", [["date_stop", ">=", "@today"]]]],
                "calendar": {"start": "date", "stop": "date_stop", "time": "start", "ends": "stop"},
                "form": {"title": "name", "cols": [["start", "stop", "user_id", "user_ids"], ["partner_id", "place", "private"]], "tabs": [{"label": "รายละเอียด", "fields": ["note"]}]}}


MENUS = [{"id": "calendar", "name": "ปฏิทิน", "icon": "calendar", "color": "#9a5a2c", "groups": ["*"], "sequence": 5,
          "items": [{"name": "นัดหมาย", "model": "calendar.event", "views": ["calendar", "list"]}]}]
