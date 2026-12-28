"""รันเทสต์แล้วรายงานบรรทัด Python ที่ยังไม่ถูกรัน (ใช้แต่ไลบรารีมาตรฐาน)

python tools/cover.py                     ทุกไฟล์ ทุกเทสต์
python tools/cover.py addons/pos.py ...   เฉพาะไฟล์ที่ระบุ
python tools/cover.py -t test_pos addons/pos.py   เฉพาะเทสต์ที่ระบุ
"""
import argparse
import sys
import threading
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def code_lines(path):
    """บรรทัดที่รันได้จริงตามที่คอมไพเลอร์บอก"""
    out, todo = set(), [compile(path.read_text(encoding="utf8"), str(path), "exec")]
    while todo:
        c = todo.pop()
        out |= {n for _, _, n in c.co_lines() if n}
        todo += [k for k in c.co_consts if isinstance(k, types.CodeType)]
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("files", nargs="*")
    p.add_argument("-t", "--tests", action="append", help="ชื่อโมดูลเทสต์ เช่น test_pos")
    a = p.parse_args()
    files = [ROOT / f for f in a.files] or sorted([*(ROOT / "erp").glob("*.py"), *(ROOT / "addons").glob("*.py")])
    hits = {str(f.resolve()).lower(): set() for f in files}

    def trace(frame, event, arg):
        seen = hits.get(frame.f_code.co_filename.lower())
        if seen is None:
            return None
        seen.add(frame.f_lineno)

        def local(fr, ev, _):
            seen.add(fr.f_lineno)
            return local
        return local

    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    threading.settrace(trace)
    sys.settrace(trace)
    load = unittest.defaultTestLoader
    suite = load.loadTestsFromNames(a.tests) if a.tests else load.discover(str(ROOT / "tests"))
    ok = unittest.TextTestRunner(verbosity=0).run(suite).wasSuccessful()
    sys.settrace(None)
    threading.settrace(None)
    total = missed = 0
    for f in files:
        want = code_lines(f)
        miss = sorted(want - hits[str(f.resolve()).lower()] - {0})
        total, missed = total + len(want), missed + len(miss)
        print(f"{f.relative_to(ROOT).as_posix():24} {len(want) - len(miss):5}/{len(want):<5} {'ครบ' if not miss else 'ขาด ' + ', '.join(map(str, miss))}")
    print(f"รวม {total - missed}/{total} บรรทัด ({100 * (total - missed) / total:.1f}%)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
