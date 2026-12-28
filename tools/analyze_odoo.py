"""แกะโครงสร้าง Odoo Community จากซอร์สสาธารณะด้วย AST (อ่านอย่างเดียว ไม่รัน ไม่บันทึกซอร์สลงเครื่อง)

python tools/analyze_odoo.py > docs/odoo_structure.json
"""
import ast
import json
import sys
import urllib.request

BRANCH = "18.0"
RAW = f"https://raw.githubusercontent.com/odoo/odoo/{BRANCH}/"
FILES = """odoo/addons/base/models/res_partner.py odoo/addons/base/models/ir_rule.py odoo/addons/base/models/ir_sequence.py
addons/product/models/product_template.py addons/crm/models/crm_lead.py addons/crm/models/crm_stage.py
addons/sale/models/sale_order.py addons/sale/models/sale_order_line.py addons/sale_stock/models/sale_order_line.py
addons/purchase/models/purchase_order.py addons/purchase/models/purchase_order_line.py
addons/stock/models/stock_picking.py addons/stock/models/stock_move.py addons/stock/models/stock_quant.py
addons/stock/models/stock_location.py addons/account/models/account_move.py addons/account/models/account_move_line.py
addons/account/models/account_payment.py addons/account/models/account_tax.py addons/account/models/account_partial_reconcile.py
addons/project/models/project_task.py addons/hr_holidays/models/hr_leave.py odoo/fields.py odoo/models.py odoo/api.py
addons/web/controllers/dataset.py""".split()


def lit(n):
    try:
        return ast.literal_eval(n)
    except (ValueError, TypeError, SyntaxError):
        return ast.unparse(n)[:120]


def analyze(src):
    tree = ast.parse(src)
    consts = {t.id: lit(n.value) for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    out = []
    for c in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        d = {"class": c.name, "bases": [ast.unparse(b) for b in c.bases], "fields": {}, "methods": {}}
        for n in c.body:
            if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
                name, v = n.targets[0].id, n.value
                if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and ast.unparse(v.func.value) == "fields":
                    kw = {k.arg: lit(k.value) for k in v.keywords if k.arg in
                          ("selection", "comodel_name", "inverse_name", "compute", "store", "required", "related", "selection_add")}
                    if v.args:
                        kw["arg"] = lit(v.args[0])
                    sel = kw.get("selection", kw.get("arg"))
                    if v.func.attr == "Selection" and isinstance(sel, str) and sel in consts:
                        kw["selection"] = consts[sel]
                    d["fields"][name] = {"type": v.func.attr, **kw}
                elif name.startswith("_") and name in ("_name", "_inherit", "_order", "_rec_name", "_sql_constraints"):
                    d[name] = lit(v)
            elif isinstance(n, ast.FunctionDef):
                d["methods"][n.name] = [ast.unparse(x)[:300] for x in n.decorator_list]
        out.append(d)
    return out


if __name__ == "__main__":
    res = {"branch": BRANCH, "files": {}}
    for f in FILES:
        try:
            with urllib.request.urlopen(RAW + f, timeout=60) as r:
                src = r.read().decode()
            res["files"][f] = {"lines": src.count("\n"), "classes": analyze(src)}
        except Exception as e:  # ไฟล์ย้ายที่ได้ในแต่ละรุ่น
            res["files"][f] = {"error": str(e)}
            print(f, e, file=sys.stderr)
    json.dump(res, sys.stdout, ensure_ascii=False, indent=1, default=str)
