// ถ่ายภาพประกอบคู่มือใหม่ทั้งชุดจากข้อมูลสาธิต (ไม่แตะ data/): node tools/manual_shots.mjs
// ใช้ปุ่มจริงตามขั้นตอนในคู่มือ ถ้าปุ่มไหนหายหรือเปลี่ยนชื่อ สคริปต์จะหยุดพร้อมบอกจุดที่ต้องแก้คู่มือ
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Page, killTree, launch, sleep } from '../tests/ui_cdp.mjs';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
process.env.UI_SHOTS = join(ROOT, 'docs', 'img');
const tmp = mkdtempSync(join(tmpdir(), 'justcrm-doc-'));
const base = 'http://127.0.0.1:18470';
const server = spawn('python', ['run.py', '--port', '18470', '--db', join(tmp, 'doc.db')], { cwd: ROOT, env: { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' } });
let browser, cookie = '', mark = 0;

async function api(path, body) {
  const r = await fetch(base + path, { method: 'POST', headers: { 'Content-Type': 'application/json', Cookie: cookie }, body: JSON.stringify(body) });
  const d = await r.json();
  if (!r.ok) throw new Error(d.error);
  if (path === '/api/login') cookie = r.headers.get('set-cookie').split(';')[0];
  return d.result;
}
const save = (model, vals) => api('/api/call', { model, method: 'save', args: { vals } });
const find = async (model, domain) => (await api('/api/call', { model, method: 'search_read', args: { domain, fields: ['id'] } })).records[0]?.id;

try {
  for (let i = 0; ; i++) { try { await fetch(base); break; } catch (e) { if (i > 200) throw e; await sleep(100); } }
  browser = await launch(join(tmp, 'profile'));
  const p = await Page.open(browser, base);
  const btn = (t) => p.click(['button', t]);
  // ช่องในฟอร์ม หาจากชื่อช่อง / ช่องในตาราง หาจากหัวคอลัมน์
  const at = async (label, row) => {
    const id = 'm' + ++mark;
    await p.until('ช่อง ' + label, (l, r, i) => {
      const n = [...document.querySelectorAll('table.lines thead th')].findIndex((x) => x.innerText.trim() === l);
      const e = r === null ? [...document.querySelectorAll('.field')].find((x) => x.querySelector('.label').innerText.replace(/\s*\*$/, '').trim() === l)?.querySelector('input,select,textarea')
        : document.querySelectorAll('table.lines tbody tr')[r]?.children[n]?.querySelector('input,select');
      e?.setAttribute('data-t', i);
      return !!e;
    }, label, row ?? null, id);
    return `[data-t="${id}"]`;
  };
  const pick = async (css, term) => { await p.fill(css, term, false); await sleep(260); await p.idle(); await p.press('Enter'); await p.idle(); };
  const shot = async (name) => { await p.eval(() => { document.activeElement?.blur?.(); scrollTo(0, 0); document.querySelectorAll('.toast').forEach((t) => t.remove()); }); await p.idle(); await p.shot(name); };

  await p.size(1200, 760);
  await p.load('/');
  await shot('login');
  await p.fill('input[name=login]', 'admin', false);
  await p.fill('input[name=password]', 'admin', false);
  await p.press('Enter');
  await p.idle(200);
  await api('/api/login', { login: 'admin', password: 'admin' });
  await shot('home');

  // ขาย: ใบเสนอราคา > ยืนยัน > ส่งของ > แจ้งหนี้ > รับเงิน
  await p.hash('#/menu/sale/0');
  await btn('สร้างใหม่');
  await pick(await at('ลูกค้า'), 'โรงแรมริมเล');
  await btn('+ เพิ่มบรรทัด');
  await pick(await at('สินค้า', 0), 'CHAIR-01');
  await p.fill(await at('จำนวน', 0), '2');
  await shot('sale_quotation');
  await btn('บันทึก');
  await btn('ยืนยันการขาย');
  await p.idle();
  await shot('sale_order');
  const order = await p.eval(() => location.hash);
  await btn('ใบส่งของ');
  await p.idle();
  await shot('delivery');
  await btn('ตรวจรับ/ส่งสินค้า');
  await p.idle();
  await p.hash(order);
  await btn('ออกใบแจ้งหนี้');
  await p.idle();
  await btn('ลงบัญชี');
  await p.idle();
  await shot('invoice');
  await btn('บันทึกการชำระ');
  await p.idle();
  await shot('payment');
  await btn('ยืนยันการชำระ');
  await p.idle();

  // เงินเดือน
  await p.hash('#/menu/payroll/0');
  await btn('สร้างใหม่');
  await btn('บันทึก');
  await btn('ดึงพนักงานและคำนวณ');
  await p.idle();
  await shot('payroll');

  // ขายหน้าร้าน
  await p.hash('#/menu/pos/0');
  await btn('เริ่มขาย');
  await p.idle();
  await p.click(['.pos-item', null, 0]);
  await p.click(['.pos-item', null, 1]);
  await shot('pos');

  for (const [name, hash] of [['crm', '#/menu/crm/0'], ['reports', '#/menu/account/6'], ['dashboard', '#/menu/dashboard/0'], ['helpdesk', '#/menu/helpdesk/0']]) { await p.hash(hash); await shot(name); }
  await p.hash('#/form/res.users?id=' + await find('res.users', [['login', '=', 'sales']]));
  await shot('user');
  const d = (await api('/api/session')).today;
  await save('calendar.event', { name: 'ประชุมทีมขาย', start: `${d} 09:30:00`, stop: `${d} 10:30:00` });
  await p.hash('#/menu/calendar/0');
  await shot('calendar');
  if (p.problems.length) throw new Error(p.problems.join('\n'));
  console.log('บันทึกภาพไว้ที่ docs/img แล้ว');
} finally {
  killTree(browser?.proc); killTree(server);
  await sleep(300);
  try { rmSync(tmp, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); } catch { console.log('ลบไม่ได้: ' + tmp); }
}
