"""แคมเปญอีเมล: เลือกกลุ่มผู้รับ ส่งผ่านคิวอีเมล และเคารพผู้ที่ไม่ขอรับ"""
import re

from addons.base import CompanyDoc
from erp.orm import Boolean, Char, Datetime, Float, Many2many, Many2one, Model, One2many, Selection, Text, UserError, action

MANIFEST = {"name": "แคมเปญอีเมล", "depends": ["crm"]}
ACC = {"sales": "crwd"}
EMAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")


def clean(email):
    return email.strip().lower()


class PartnerOptOut(Model):
    _inherit = "res.partner"
    no_mail = Boolean("ไม่รับอีเมลข่าวสาร", track=True)

    def _no_mail(self):
        """อีเมลที่ขอเลิกรับ ไม่ว่าจะเป็นผู้ติดต่อคนใด"""
        return {clean(p.email) for p in self.search([("no_mail", "=", True), ("active", "in", [True, False])])}

    @classmethod
    def views(cls):
        v = super().views()
        v["form"]["cols"][1].insert(-1, "no_mail")
        return v


class Campaign(CompanyDoc):
    _name, _description, _order, _access, _log = "marketing.campaign", "แคมเปญอีเมล", "id desc", ACC, True
    name = Char("ชื่อแคมเปญ", required=True)
    audience = Selection([("customer", "ลูกค้าทั้งหมด"), ("supplier", "ผู้ขายทั้งหมด"), ("all", "ผู้ติดต่อทุกคน")], "ส่งถึง", default="customer", required=True)
    tag_ids = Many2many("res.partner.category", "เฉพาะที่มีป้าย", help="เว้นว่าง = ไม่จำกัด")
    subject = Char("หัวเรื่อง", required=True)
    body = Text("เนื้อหา", required=True, help="ใช้ {name} แทนชื่อผู้รับ ระบบเติมข้อความแจ้งวิธีเลิกรับไว้ท้ายอีเมล")
    reach = Float("จำนวนผู้รับ", compute=lambda c: len(c._people()) if c.state == "draft" else len(c.line_ids))
    line_ids = One2many("marketing.recipient", "campaign_id", "ผู้รับ", readonly=True, copy=False)
    sent_at = Datetime("ส่งเมื่อ", readonly=True, copy=False)
    state = Selection([("draft", "ร่าง"), ("sent", "ส่งแล้ว")], "สถานะ", default="draft", readonly=True, track=True, copy=False)

    def _locked(self):
        return "แคมเปญนี้ส่งแล้ว แก้ไขไม่ได้ ทำสำเนาเพื่อส่งใหม่" if self.state == "sent" else None

    def _people(self):
        """ผู้รับที่มีอีเมลถูกต้องและไม่ได้ขอเลิกรับ ไม่ซ้ำอีเมล ถ้าอีเมลเดียวกันมีคนขอเลิกรับ ถือว่าเลิกทั้งหมด"""
        dom = [] if self.audience == "all" else [(self.audience, "=", True)]
        if self.tag_ids:
            dom.append(("tag_ids", "in", self.tag_ids.ids))
        P = self.env["res.partner"]
        stop = P._no_mail()
        by = {clean(p.email): p for p in P.search(dom, "id desc") if EMAIL.fullmatch(clean(p.email))}
        return sorted((p for m, p in by.items() if m not in stop), key=lambda p: p.id)

    @action
    def action_send(self):
        if self.state != "draft":
            raise UserError("แคมเปญนี้ส่งไปแล้ว")
        c, people = self.env.company, self._people()
        if not c.smtp_host or not c.email:
            raise UserError("ยังไม่ได้ตั้งค่าอีเมล ให้ผู้ดูแลกรอกอีเมลบริษัทและ SMTP ที่ ตั้งค่า > บริษัท")
        if not people:
            raise UserError("ไม่มีผู้รับที่มีอีเมลในกลุ่มนี้")
        foot = f"\n\n--\n{c.name}\nหากไม่ต้องการรับอีเมลข่าวสาร กรุณาตอบกลับอีเมลนี้พร้อมคำว่า “ยกเลิก”"
        for p in people:
            o = self.env["mail.outbox"].create({"to": p.email.strip(), "subject": self.subject.replace("{name}", p.name), "body": self.body.replace("{name}", p.name) + foot})
            self.env["marketing.recipient"].create({"campaign_id": self.id, "partner_id": p.id, "email": p.email.strip(), "mail_id": o.id})
        self.write({"state": "sent", "sent_at": self.env.now()})

    def unlink(self):
        if any(c.state == "sent" for c in self):
            raise UserError("ลบแคมเปญที่ส่งแล้วไม่ได้")
        return super().unlink()

    @classmethod
    def views(cls):
        draft = [["state", "=", "draft"]]
        return {"list": ["name", "subject", "audience", "reach", "sent_at", "state"], "search": ["name", "subject"],
                "form": {"title": "name", "status": "state", "status_values": ["draft", "sent"], "buttons": [
                    {"name": "action_send", "label": "ส่งอีเมล", "primary": 1, "confirm": "ส่งอีเมลถึงผู้รับทุกคนในกลุ่มนี้? เรียกกลับไม่ได้", "when": draft}],
                    "cols": [["audience", "tag_ids", "subject"], ["reach", "sent_at"]],
                    "tabs": [{"label": "เนื้อหา", "fields": ["body"]}, {"label": "ผู้รับ", "field": "line_ids", "cols": ["partner_id", "email", "status"], "when": [["state", "=", "sent"]]}]}}


class Recipient(Model):
    _name, _description, _order, _parent, _rec_name = "marketing.recipient", "ผู้รับแคมเปญ", "id", "campaign_id", "email"
    _access = {"sales": "r"}
    campaign_id = Many2one("marketing.campaign", required=True, readonly=True, ondelete="cascade")
    partner_id = Many2one("res.partner", "ผู้ติดต่อ", readonly=True, ondelete="set null")
    email = Char("อีเมล", readonly=True)
    mail_id = Many2one("mail.outbox", readonly=True, ondelete="set null")
    status = Char("ผลการส่ง", compute=lambda r: (r.mail_id._label("state") + (f": {r.mail_id.error}" if r.mail_id.error else "")) if r.mail_id else "ลบจากคิวแล้ว")


class OutboxOptOut(Model):
    _inherit = "mail.outbox"

    def _skip(self):
        """ขอเลิกรับหลังเข้าคิวแล้วก็ไม่ส่ง"""
        if self.env["marketing.recipient"].search_count([("mail_id", "=", self.id)]) and clean(self.to) in self.env["res.partner"]._no_mail():
            return "ผู้รับขอเลิกรับอีเมลข่าวสาร"
        return super()._skip()


MENUS = [{"extend": "crm", "items": [{"name": "แคมเปญอีเมล", "model": "marketing.campaign"}]}]
