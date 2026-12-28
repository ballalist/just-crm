"""เริ่มเซิร์ฟเวอร์: python run.py [--port 8069] [--no-demo] [--open]"""
import argparse
import threading
from pathlib import Path

from erp.app import App, serve

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8069)
    p.add_argument("--db", default=str(Path(__file__).parent / "data" / "erp.db"))
    p.add_argument("--no-demo", action="store_true", help="ฐานข้อมูลใหม่แบบไม่มีข้อมูลตัวอย่าง")
    p.add_argument("--open", action="store_true", help="เปิดเบราว์เซอร์ให้")
    a = p.parse_args()
    Path(a.db).parent.mkdir(parents=True, exist_ok=True)
    app = App(a.db, demo=not a.no_demo)
    srv = serve(app, port=a.port)
    url = f"http://localhost:{a.port}"
    print(f"Krob ERP: {url}  (Ctrl+C to stop)", flush=True)
    if a.open:
        import webbrowser
        webbrowser.open(url)
    stop = threading.Event()
    threading.Thread(target=app.mail_loop, args=(stop,), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        stop.set()
