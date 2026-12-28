"""ส่งอีเมลหนึ่งฉบับผ่าน SMTP"""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr


def deliver(job, timeout=20):
    """คืนข้อความผิดพลาด หรือ None เมื่อส่งสำเร็จ"""
    try:
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = formataddr((job["name"], job["sender"])), job["to"], job["subject"]
        m.set_content(job["body"])
        ctx = ssl.create_default_context()
        if job["security"] == "ssl":
            srv = smtplib.SMTP_SSL(job["host"], job["port"], timeout=timeout, context=ctx)
        else:
            srv = smtplib.SMTP(job["host"], job["port"], timeout=timeout)
        with srv:
            if job["security"] == "starttls":
                srv.starttls(context=ctx)
            if job["user"]:
                srv.login(job["user"], job["password"] or "")
            srv.send_message(m)
    except Exception as e:      # ผิดพลาดแบบใดก็ต้องบันทึกผล ไม่ให้ค้างที่ “กำลังส่ง”
        return f"{type(e).__name__}: {e}"[:300]
    return None
