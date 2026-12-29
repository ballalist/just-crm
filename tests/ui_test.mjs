// Browser tests for static/*.js. Run: node tests/ui_test.mjs
//   UI_ONLY=<text>   run only scenarios whose name contains the text (login always runs)
//   UI_SHOTS=<dir>   save screenshots there
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Page, coverageReport, killTree, launch, sleep } from './ui_cdp.mjs';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const XSS = '<img src=x onerror=window.__xss=1>';
const tmp = mkdtempSync(join(tmpdir(), 'justcrm-ui-'));
let passed = 0, serverLog = '', server, browser, p, base, cookie, today;
const failures = [];

function check(name, ok, detail = '') {
  if (ok) passed++;
  else { failures.push(name); console.log(`  FAIL ${name}${detail === '' ? '' : ' | ' + (typeof detail === 'string' ? detail : JSON.stringify(detail)).slice(0, 400)}`); }
}
const same = (name, got, want) => check(name, JSON.stringify(got) === JSON.stringify(want), { got, want });

const freePort = () => new Promise((ok) => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => ok(port)); }); });

async function startServer() {
  const port = await freePort();
  server = spawn('python', ['run.py', '--port', String(port), '--db', join(tmp, 'ui.db')], { cwd: ROOT, env: { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' } });
  for (const s of [server.stdout, server.stderr]) s.on('data', (d) => { serverLog += d; });
  base = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 300; i++) {
    if (server.exitCode !== null) throw new Error('server stopped: ' + serverLog);
    try { if ((await fetch(base + '/')).ok) return; } catch { await sleep(100); }
  }
  throw new Error('server did not start: ' + serverLog);
}

// ---- direct API access, used to prepare data and to verify what the screens stored
async function api(path, body) {
  const r = await fetch(base + path, { method: 'POST', headers: { 'Content-Type': 'application/json', ...(cookie ? { Cookie: cookie } : {}) }, body: JSON.stringify(body) });
  const d = await r.json();
  if (!r.ok) throw new Error(`${path}: ${d.error}`);
  if (path === '/api/login') cookie = r.headers.get('set-cookie').split(';')[0];
  return d.result;
}
const rpc = (model, method, args = {}) => api('/api/call', { model, method, args });
const find = async (model, domain, fields = ['id']) => (await rpc(model, 'search_read', { domain, fields, limit: 1000 })).records;
const create = (model, vals) => rpc(model, 'save', { vals });
const read = async (model, id) => rpc(model, 'form_read', { ids: [id] });
const product = async (code) => (await find('product.product', [['code', '=', code]]))[0].id;

// ---- screen helpers
let mark = 0;
// css of the editor (or value) of a form field, found by its label
async function field(label, inner = 'input,select,textarea') {
  const id = 'f' + ++mark;
  await p.until('field ' + label, (l, i, q) => {
    const f = [...document.querySelectorAll('.field')].find((x) => x.querySelector('.label').innerText.replace(/\s*\*$/, '').trim() === l);
    const e = f?.querySelector(q);
    e?.setAttribute('data-t', i);
    return !!e;
  }, label, id, inner);
  return `[data-t="${id}"]`;
}
async function cell(row, head, inner = 'input,select') {
  const id = 'c' + ++mark;
  await p.until(`cell ${row} ${head}`, (r, hd, i, q) => {
    const t = document.querySelector('table.lines');
    const n = [...(t?.querySelectorAll('thead th') || [])].findIndex((x) => x.innerText.trim() === hd);
    const e = t?.querySelectorAll('tbody tr')[r]?.children[n];
    const x = q ? e?.querySelector(q) : e;
    x?.setAttribute('data-t', i);
    return !!x;
  }, row, head, id, inner);
  return `[data-t="${id}"]`;
}
const ro = async (label) => p.one(await field(label, '.ro,.val>input,.val>select'));
// types into a many2one, waits for the list, picks by keyboard
async function pick(css, term) {
  await p.fill(css, term, false);
  await sleep(230); await p.idle();
  await p.press('Enter'); await p.idle();
}
const btn = (t) => ['button', t];
const barBtn = (t) => ['.control button', t];
const toasts = () => p.text('.toast');
const clearToasts = () => p.eval(() => document.querySelectorAll('.toast').forEach((t) => t.remove()));
async function toastHas(name, part) {
  const ok = await p.until('toast ' + part, (x) => [...document.querySelectorAll('.toast')].some((t) => t.innerText.includes(x)), part).catch(() => false);
  check(name, ok, await toasts());
  await clearToasts();
}
async function login(user) {
  await p.fill('input[name=login]', user, false);
  await p.fill('input[name=password]', user, false);
  await p.press('Enter');
  await p.idle(150);
}
const formId = () => p.eval(() => Number(new URLSearchParams(location.hash.split('?')[1]).get('id')));
const loc = () => p.eval(() => location.hash);
const overflow = () => p.eval(() => {
  const w = document.documentElement.clientWidth, extra = document.documentElement.scrollWidth - w;
  if (extra <= 0) return null;
  const bad = [...document.querySelectorAll('body *')].filter((e) => e.getBoundingClientRect().right > w + 1 && !e.closest('.scroll,.tabs,.menu,.board')).slice(0, 4);
  return `+${extra}px: ` + bad.map((e) => e.tagName + '.' + e.className).join(' ');
});
const errorPage = () => p.eval(() => [...document.querySelectorAll('#main .empty a')].some((a) => a.innerText === 'กลับหน้าแอป') && document.querySelector('#main .empty b').innerText);

// Unexpected script errors and HTTP failures since the last call.
async function clean(name, allowHttp = false) {
  check(name + ': markup from data never ran', !(await p.eval(() => window.__xss)));
  same(name + ': no script errors', p.problems, []);
  const http = p.failed.filter((f) => !allowHttp || f.startsWith('5'));
  same(name + ': no failed requests', http, []);
  p.problems.length = 0; p.failed.length = 0;
}

const scenarios = [];
const scenario = (name, fn) => scenarios.push([name, fn]);

// ================================================================ access
scenario('login', async () => {
  await p.load('/');
  check('login page shown', await p.count('.login form') === 1);
  p.failed.length = 0;
  await login('nobody');
  same('wrong password message', await p.text('.error'), ['ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง']);
  check('failed login stays on the login page', await p.count('.login form') === 1);
  await clean('login failure', true);
  await login('admin');
  const info = await api('/api/session');
  today = info.today;
  same('home lists every app', await p.text('.app'), info.menus.map((m) => m.name));
  await p.shot('home');
  await p.reload();
  check('session survives a reload', await p.count('.app') === info.menus.length);
});

scenario('sales user', async () => {
  await p.click(['.nav-btn', 'ผู้ดูแลระบบ']);
  await p.click(['.popup .opt', 'ออกจากระบบ']);
  check('logout returns to the login page', await p.count('.login form') === 1);
  check('logout ends the server session', await p.eval(async () => (fetch('/api/session', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }).then(async (r) => { await r.text(); return r.status; }))) === 401);
  p.failed.length = 0;
  await login('sales');
  const apps = await p.text('.app');
  check('sales sees sales, CRM, contacts', ['ขาย', 'CRM', 'ผู้ติดต่อ', 'ภาพรวม'].every((a) => apps.includes(a)), apps);
  check('sales does not see other apps', !['บัญชี', 'ตั้งค่า', 'จัดซื้อ', 'คลังสินค้า', 'การผลิต', 'โครงการ', 'ขายหน้าร้าน'].some((a) => apps.includes(a)), apps);
  for (const [h, want] of [['#/list/ir.sequence', 'คุณไม่มีสิทธิ์ดูหน้านี้'], ['#/form/ir.sequence?id=1', 'คุณไม่มีสิทธิ์ดูหน้านี้'], ['#/pos', 'คุณไม่มีสิทธิ์ดูหน้านี้'], ['#/nonsense/x', 'ไม่พบหน้านี้']]) {
    await p.hash(h);
    same('blocked ' + h, await errorPage(), want);
  }
  await p.hash('#/menu/account/0');
  same('menu of a hidden app goes home', await loc(), '#/');
  await p.hash('#/menu/dashboard/0');
  check('sales dashboard has sales charts only', await p.count('.columns') === 1 && !(await p.text('.dash h2')).includes('ต่ำกว่าจุดสั่งซื้อ'));
  await clean('sales pages', true);
  // a comodel the user may only read: no "create" option
  await p.hash('#/form/sale.order');
  await p.fill(await field('สกุลเงิน'), 'ไม่มีจริง', false);
  await sleep(230); await p.idle();
  same('no create option without the right', await p.text('.popup .opt'), ['ไม่พบข้อมูล']);
  await p.press('Enter');
  await p.press('Escape');
  await p.press('Tab');
  // expired session: back to login, then on to the same page
  await p.hash('#/menu/crm/1');
  await p.send('Network.clearBrowserCookies');
  await p.click(['.menu a', 'ป้ายกำกับ']);
  check('expired session shows the login page', await p.count('.login form') === 1);
  p.failed.length = 0;
  await login('admin');
  check('login returns to the page that was asked for', (await loc()) === '#/menu/crm/2' && await p.count('table.list') === 1, await loc());
  await clean('after session expiry');
});

// ================================================================ all pages
scenario('every menu', async () => {
  const { menus } = await api('/api/session');
  let n = 0;
  for (const a of menus) {
    await p.hash('#/');
    await p.click(['.app', a.name]);
    for (const [i, it] of a.items.entries()) {
      const at = `${a.name} > ${it.name}`;
      await p.click(['.menu a', it.name, a.items.filter((x, k) => k < i && x.name === it.name).length]);
      n++;
      check(at + ' opens', !(await errorPage()) && await p.eval(() => document.querySelector('#main').children.length > 0), await errorPage());
      check(at + ' title', (await p.eval(() => document.title)).startsWith(it.name), await p.eval(() => document.title));
      same(at + ' highlighted', await p.text('.menu a.on'), [it.name]);
      for (const v of it.views?.length > 1 ? it.views : []) {
        await p.click(`.switch [data-k=${v}]`);
        check(`${at} ${v}`, await p.count({ list: 'table.list,.empty', kanban: '.board,.cards,.empty', graph: '.panel', calendar: '.cal-grid' }[v]) > 0);
      }
      await clean(at);
    }
  }
  check('menus were opened', n >= 40, n);
});

scenario('every form, desktop and mobile', async () => {
  const { models, menus } = await api('/api/session');
  await p.size(1280, 900);
  for (const [m, x] of Object.entries(models)) {
    if (!x.views.form) continue;
    if (x.can.c && !x.views.readonly) { await p.hash('#/form/' + m); check('new form ' + m, await p.count('.sheet') === 1, await errorPage()); }
    const [r] = (await rpc(m, 'search_read', { fields: ['id'], limit: 1 })).records;
    if (r) {
      await p.hash(`#/form/${m}?id=${r.id}`);
      check('form ' + m, await p.count('.sheet') === 1, await errorPage());
      for (let i = 0; i < await p.count('.tabs button'); i++) await p.click(['.tabs button', null, i]);
    }
    await clean('forms of ' + m);
  }
  await p.size(375, 740);
  for (const a of menus) for (const [i, it] of a.items.entries()) {
    await p.hash(`#/menu/${a.id}/${i}`);
    same(`mobile ${a.name} > ${it.name} fits`, await overflow(), null);
    for (const v of (it.views || []).slice(1)) { await p.click(`.switch [data-k=${v}]`); same(`mobile ${a.name} > ${it.name} ${v} fits`, await overflow(), null); }
  }
  for (const [m, x] of Object.entries(models)) {
    if (!x.views.form || !x.can.c || x.views.readonly) continue;
    await p.hash('#/form/' + m);
    same(`mobile form ${m} fits`, await overflow(), null);
  }
  await p.hash('#/');
  same('mobile home fits', await overflow(), null);
  const so = (await find('sale.order', [['state', '=', 'confirmed']]))[0].id;
  await p.hash('#/form/sale.order?id=' + so); await p.shot('mobile_sale');
  same('mobile saved order fits', await overflow(), null);
  await p.hash('#/print/sale.order?id=' + so);
  same('mobile print page fits', await overflow(), null);
  await p.shot('mobile_print');
  await p.size(1280, 900);
});

// ================================================================ lists
const rows = () => p.count('table.list tbody tr:not(.group)');
const facets = () => p.eval(() => [...document.querySelectorAll('.facet')].map((e) => e.firstChild.textContent));
const pager = () => p.one('.pager span');
const column = (n) => p.eval((i) => [...document.querySelectorAll('table.list tbody tr')].map((r) => r.children[i + 1].innerText.trim()), n);
const filterMenu = async (t) => { await p.click(['.control button', 'ตัวกรอง / จัดกลุ่ม']); await p.click(['.popup .opt', t]); };
const search = async (t) => { await p.fill('.searchbox input', t, false); await p.press('Enter'); await p.idle(); };

scenario('list: search, filter, group, sort, pages', async () => {
  for (let i = 0; i < 205; i++) await create('res.partner', { name: `ทดสอบ ${String(i).padStart(3, '0')}`, city: 'เมืองทดสอบ', phone: i === 3 ? '=1+1' : '', email: i === 4 ? 'q"uote@example.com' : '' });
  const total = (await rpc('res.partner', 'search_read', { domain: [], limit: 1 })).total;
  await p.hash('#/menu/contacts/0');
  check('contacts open as cards', await p.count('.cards .card') === 50);
  same('card pager', await pager(), `1–50 / ${total}`);
  await p.click('.switch [data-k=list]');
  check('page has 50 rows', await rows() === 50);
  const first = await column(0);
  await p.click('.pager [aria-label=หน้าถัดไป]');
  same('second page', await pager(), `51–100 / ${total}`);
  check('second page has other rows', !(await column(0)).some((x) => first.includes(x)));
  await p.click('.pager [aria-label=หน้าก่อน]');
  same('back to page one', await column(0), first);
  check('previous disabled on page one', await p.eval(() => document.querySelector('.pager [aria-label=หน้าก่อน]').disabled));
  // sort
  await p.click(['th .sort', 'ชื่อ']);
  same('ascending mark', await p.eval(() => document.querySelector('th[aria-sort]').getAttribute('aria-sort')), 'ascending');
  await p.click(['th .sort', 'ชื่อ']);
  same('descending mark', await p.eval(() => document.querySelector('th[aria-sort]').getAttribute('aria-sort')), 'descending');
  const want = (await rpc('res.partner', 'search_read', { domain: [], order: 'name desc', fields: ['name'], limit: 50 })).records.map((r) => r.name);
  same('descending rows', await column(0), want);
  // search: Enter adds, words combine with AND, Backspace in the empty box and × remove
  await search('ทดสอบ 0');
  same('search facet', await facets(), ['ทดสอบ 0']);
  same('search count', await pager(), '1–50 / 100');
  await search('01');
  same('two searches combine', await pager(), '1–11 / 11');
  await p.press('Backspace'); await p.idle();
  same('backspace removes the last facet', await facets(), ['ทดสอบ 0']);
  await p.click('.facet button');
  same('× removes the facet', await facets(), []);
  await search('ไม่มีรายการนี้แน่');
  same('nothing found', await p.one('.empty b'), 'ไม่พบรายการที่ตรงกับตัวกรอง');
  await p.click('.facet button');
  // filters toggle
  await filterMenu('ผู้ขาย');
  same('filter facet', await facets(), ['ผู้ขาย']);
  check('filter applied', await rows() === (await rpc('res.partner', 'search_read', { domain: [['supplier', '=', true]], limit: 1 })).total);
  await p.click(['.control button', 'ตัวกรอง / จัดกลุ่ม']);
  same('active filter marked', await p.text('.popup .opt.on'), ['ผู้ขาย']);
  await p.press('Escape');
  check('Escape closes the menu', await p.count('.popup') === 0);
  await filterMenu('ผู้ขาย');
  same('filter removed', await facets(), []);
  // group
  await filterMenu('จังหวัด');
  same('group facet', await facets(), ['จังหวัด']);
  const g = ['tr.group .sort', 'เมืองทดสอบ'];
  await p.click(g);
  check('group shows its first 200', (await p.text('table.list td.muted')).includes('แสดง 200 รายการแรก') && await rows() === 201, await rows());
  same('group says expanded', await p.eval(() => document.querySelector('[aria-expanded=true]').innerText), '▾ เมืองทดสอบ (205)');
  await p.click(g);
  check('group closes', await rows() === 0);
  await p.shot('list_grouped');
  // quick open, close, open while the first answer is still on its way
  await p.hook((r) => (r.postData?.includes('"limit":200') ? { delay: 250 } : null));
  const at = await p.point(g);
  for (let i = 0; i < 3; i++) { await p.mouse('mousePressed', at); await p.mouse('mouseReleased', at); }
  await sleep(400); await p.idle();
  await p.hook(null);
  check('fast clicks do not duplicate group rows', await rows() === 201, await rows());
  await p.click('.facet.group button');
  check('ungrouped', await p.count('tr.group') === 0);
  // the page remembers its filter when coming back
  await search('ทดสอบ 003');
  await p.click('table.list tbody tr');
  check('row opens the form', (await loc()).startsWith('#/form/res.partner?id='));
  await p.back();
  same('filter kept on return', await facets(), ['ทดสอบ 003']);
  await p.eval(() => document.querySelector('table.list tbody tr').focus());
  await p.press('Enter'); await p.idle();
  check('Enter on a row opens the form', (await loc()).startsWith('#/form/res.partner?id='));
  await p.click('.crumbs a');
  check('breadcrumb returns to the list', await loc() === '#/menu/contacts/0');
  await p.click('.facet button');
  await clean('list');
});

scenario('list: select, CSV, delete', async () => {
  await p.eval(() => { window.__csv = []; const real = URL.createObjectURL; URL.createObjectURL = (b) => { b.arrayBuffer().then((x) => window.__csv.push(new TextDecoder('utf-8', { ignoreBOM: true }).decode(x))); return real.call(URL, b); }; HTMLAnchorElement.prototype.click = function () { window.__file = this.download; }; });
  await p.hash('#/menu/contacts/0');
  await p.click('.switch [data-k=list]');
  await search('ทดสอบ 00');
  await p.click(barBtn('ส่งออก CSV'));
  const csv = await p.until('csv', () => window.__csv[0]);
  same('file name', await p.eval(() => window.__file), 'res.partner.csv');
  check('CSV starts with a BOM', csv.charCodeAt(0) === 0xfeff);
  const lines = csv.slice(1).split('\r\n');
  check('CSV has header and 10 rows', lines.length === 11, lines.length);
  check('formula neutralised', csv.includes(`"'=1+1"`));
  check('quotes doubled', csv.includes('"q""uote@example.com"'));
  await clearToasts();
  await p.click(['tbody .chk input', null, 0]);
  await p.click(['tbody .chk input', null, 1]);
  same('selection count', await p.one('.control .muted'), 'เลือก 2 รายการ');
  await p.click(['tbody .chk input', null, 1]);
  same('unselect', await p.one('.control .muted'), 'เลือก 1 รายการ');
  await p.click(['tbody .chk input', null, 1]);
  await p.click(barBtn('ส่งออก CSV'));
  check('CSV of the selection', (await p.until('csv 2', () => window.__csv[1])).split('\r\n').length === 3);
  await p.click(barBtn('ลบ'));
  same('delete asks first', await p.one('dialog p'), 'ลบ 2 รายการถาวร? กู้คืนไม่ได้');
  await p.click(['dialog button', 'ไม่ใช่ตอนนี้']);
  check('declined delete keeps rows', await rows() === 10);
  await p.click(barBtn('ลบ'));
  await p.click(['dialog button', 'ลบ']);
  check('rows deleted', await rows() === 8);
  await toastHas('delete confirmed', 'ลบแล้ว');
  // CSV limited to 10,000 rows says so
  await p.hook((r) => (r.postData?.includes('"limit":10000') ? { body: JSON.stringify({ result: { records: [{ id: 1, name: 'a' }], total: 10001 } }) } : null));
  await p.click(barBtn('ส่งออก CSV'));
  await toastHas('CSV limit is announced', 'จาก 10001');
  await p.hook(null);
  // numbers and dates in the file
  await p.hash('#/menu/sale/1');
  await p.click(barBtn('ส่งออก CSV'));
  const s = await p.until('csv 4', () => window.__csv[3]);
  check('CSV dates are ISO and money is plain', /"SO\/\d{4}\/\d+","\d{4}-\d\d-\d\d",.*"\d+(\.\d+)?"/.test(s), s.slice(0, 400));
  await clean('CSV and delete');
});

scenario('list: search works in every list', async () => {
  const { menus, models } = await api('/api/session');
  const seen = new Set();
  for (const a of menus) for (const [i, it] of a.items.entries()) {
    if (!it.model || seen.has(it.model)) continue;
    seen.add(it.model);
    await p.hash(`#/menu/${a.id}/${i}`);
    if (await p.count('.switch [data-k=list]')) await p.click('.switch [data-k=list]');
    await search('zzz-ไม่มี');
    const bad = [...p.problems, ...p.failed, ...(await p.text('.toast.bad'))];
    check(`search in ${models[it.model].description} (${it.model})`, !bad.length && await p.count('.empty') === 1, bad);
    p.problems.length = 0; p.failed.length = 0; await clearToasts();
    for (const g of models[it.model].views.groupby || []) {     // every grouping loads
      if (await p.count('.facet button')) await p.click('.facet button');
      const f = models[it.model].fields[g.split(':')[0]].string + (g.endsWith(':month') ? ' (เดือน)' : '');
      await filterMenu(f);
      check(`group ${it.model} by ${g}`, await p.count('tr.group,.empty') > 0 && !(await p.count('.toast.bad')), await toasts());
      await clearToasts();
      if (await p.count('.facet.group button')) await p.click('.facet.group button');
    }
    await clean(`${it.model} grouping`);
  }
});

scenario('list: totals of mixed currencies', async () => {
  const usd = (await find('res.currency', [['name', '=', 'USD']]))[0].id;
  await rpc('res.currency', 'save', { ids: [usd], vals: { rate_ids: [[0, 0, { date: '2020-01-01', rate: 35 }]] } });
  const partner = (await find('res.partner', [['customer', '=', true]]))[0].id, prod = await product('LAMP-01');
  const line = (price) => [[0, 0, { product_id: prod, name: 'x', quantity: 1, price_unit: price, tax_id: null }]];
  await create('sale.order', { partner_id: partner, client_ref: 'MIXED', line_ids: line(1000) });
  await create('sale.order', { partner_id: partner, client_ref: 'MIXED', currency_id: usd, line_ids: line(100) });
  await p.hash('#/menu/sale/0');
  await search('MIXED');
  const foot = await p.text('tfoot td.num');
  check('list footer does not add dollars to baht (1,000 THB + 100 USD)', !foot.includes('1,100.00'), foot);
  await clean('mixed currencies');
});

scenario('kanban and graph', async () => {
  const stages = await find('crm.stage', [], ['name']);
  for (let i = 0; i < 61; i++) await create('crm.lead', { name: 'มาก ' + i, stage_id: stages[3].id });
  await p.hash('#/menu/crm/0');
  same('a column per stage', await p.text('.col header b'), stages.map((s) => s.name));
  check('long column says how many more', (await p.text('.col > .muted')).some((t) => /และอีก \d+ รายการ/.test(t)), await p.text('.col > .muted'));
  await p.shot('kanban');
  const card = ['.card', 'เปลี่ยนเก้าอี้ห้องประชุม'];
  await p.drag(card, '.col:nth-child(2)');
  const lead = (await find('crm.lead', [['name', '=', 'เปลี่ยนเก้าอี้ห้องประชุม']], ['stage_id']))[0];
  same('drag moves the lead', lead.stage_id[0], stages[1].id);
  check('card is drawn in the new column', (await p.text('.col:nth-child(2) .card b')).includes('เปลี่ยนเก้าอี้ห้องประชุม'));
  p.failed.length = 0;
  await p.drag(card, '.col:nth-child(2)');
  await p.click('.col:nth-child(3) header button');
  const on = await p.text('.step.on');
  same('quick create uses the column stage', on, [stages[2].name]);
  await p.fill('.title-input', 'ด่วนจากบอร์ด');
  await p.click(['.step', stages[0].name]);
  same('status bar click changes an unsaved lead', await p.text('.step.on'), [stages[0].name]);
  await p.click(barBtn('บันทึก'));
  same('quick created lead', (await find('crm.lead', [['name', '=', 'ด่วนจากบอร์ด']], ['stage_id']))[0].stage_id[0], stages[0].id);
  await p.click(['.step', stages[1].name]);
  same('status bar click saves', (await find('crm.lead', [['name', '=', 'ด่วนจากบอร์ด']], ['stage_id']))[0].stage_id[0], stages[1].id);
  await p.back();
  await p.click('.switch [data-k=graph]');
  const bars = async () => p.count('.bar-row');
  check('graph has a bar per stage', await bars() >= 3);
  await p.choose('.panel select', 'user_id');
  same('graph regroups', await p.value('.panel select'), 'user_id');
  check('graph by user', (await p.text('.bar-label')).some((t) => t.includes('พนักงานขาย')));
  await search('ไม่มีรายการนี้แน่');
  check('empty graph', await p.count('.panel .empty') === 1);
  await p.click('.facet button');
  await p.hash('#/menu/hr/1');
  await p.click('.switch [data-k=graph]');
  await p.hash('#/menu/sale/0');
  await p.click('.switch [data-k=graph]');
  await p.choose('.panel select', 'date:month');
  check('graph by month', await bars() >= 1);
  await p.shot('graph');
  await p.click('.switch [data-k=kanban]');
  check('order board has no drag', await p.count('.card[draggable=true]') === 0 && await p.count('.board .card') > 0);
  await clean('kanban and graph');
});

scenario('calendar, attachments, clock, payslip', async () => {
  const at = (d, t) => `${d} ${t}:00`;
  const today = (await api('/api/session')).today, month = today.slice(0, 8);
  const ids = [];
  for (let i = 0; i < 6; i++) ids.push(await create('calendar.event', { name: `ประชุม ${i} ${XSS}`, start: at(month + '10', `0${i + 1}:30`), stop: at(month + '10', `0${i + 2}:00`) }));
  await create('calendar.event', { name: 'ออกงาน', start: at(month + '12', '09:00'), stop: at(month + '14', '17:00') });
  await p.hash('#/menu/calendar/0');
  const day = (d) => `.cal-day[data-d="${month}${d}"]`;
  same('four shown, two folded', [await p.count(day(10) + ' .cal-item'), await p.one(day(10) + ' .btn.link')], [4, 'อีก 2 รายการ']);
  await p.click(day(10) + ' .btn.link');
  same('unfolded', await p.count(day(10) + ' .cal-item'), 6);
  check('times are shown', (await p.one(day(10) + ' .cal-item')).startsWith('01:30 '));
  same('event covers its days', [await p.count(day(12) + ' .cal-item'), await p.count(day(13) + ' .cal-item'), await p.count(day(14) + ' .cal-item'), await p.count(day(15) + ' .cal-item')], [1, 1, 1, 0]);
  same('today is marked', await p.eval(() => document.querySelector('.cal-day.today').dataset.d), today);
  await p.shot('calendar');
  await p.click(`[aria-label="เพิ่มวันที่ ${month}20"]`);
  same('new meeting on that day', [await p.value(await field('เริ่ม')), await p.value(await field('ถึง'))], [month + '20T09:00', month + '20T10:00']);
  await p.click(barBtn('ทิ้งการแก้ไข'));
  await p.hash('#/menu/calendar/0');
  const title = await p.one('.cal-title');
  await p.click('[aria-label=เดือนก่อน]');
  check('previous month', await p.one('.cal-title') !== title);
  await p.click('[aria-label=เดือนถัดไป]'); await p.click('[aria-label=เดือนถัดไป]');
  await p.click(['.cal button', 'วันนี้']);
  same('back to this month', await p.one('.cal-title'), title);
  // new from a day of a calendar whose date can be typed
  const boss = (await find('hr.employee'))[0].id;
  await p.hash('#/menu/maintenance/0');
  await p.click('.switch [data-k=calendar]');
  await p.click(`[aria-label="เพิ่มวันที่ ${month}20"]`);
  same('day is filled in', await p.value(await field('นัดซ่อม')), month + '20');
  await p.fill('.title-input', 'ไฟกะพริบ');
  await p.click(barBtn('บันทึก'));
  same('saved on that day', (await find('maintenance.request', [['name', '=', 'ไฟกะพริบ']], ['date_plan']))[0].date_plan, month + '20');
  // date and time editor keeps its value and saves changes
  await p.hash('#/form/calendar.event?id=' + ids[0]);
  same('time in the editor', await p.value(await field('เริ่ม')), month + '10T01:30');
  check('opening does not mark it changed', !(await p.count('.dirty')));
  await p.eval((c) => { const e = document.querySelector(c); e.value = e.value.replace('T01:30', 'T01:15'); e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true })); }, await field('เริ่ม'));
  await p.click(barBtn('บันทึก'));
  same('new time stored', (await read('calendar.event', ids[0])).start, at(month + '10', '01:15'));
  // a half cleared time is not saved as empty
  const st = await field('ถึง');
  await p.click(st); await p.press('Delete');
  same('browser calls it incomplete', await p.eval((c) => document.querySelector(c).validity.badInput, st), true);
  await p.fill(await field('สถานที่'), 'ห้อง 1');
  await p.click(barBtn('บันทึก'));
  await toastHas('incomplete time is refused', 'กรอกไม่ครบ');
  same('stored time is kept', (await read('calendar.event', ids[0])).stop, at(month + '10', '02:00'));
  await p.click(barBtn('ทิ้งการแก้ไข'));
  // files
  const attach = (name, size) => p.eval((n, s) => { const e = document.querySelector('.attach input'), t = new DataTransfer(); t.items.add(new File([new Uint8Array(s)], n)); e.files = t.files; e.dispatchEvent(new Event('change')); }, name, size);
  await p.eval(() => { HTMLInputElement.prototype.click = function () { window.__picked = this.type; }; });
  await p.click(['.attach button', 'แนบไฟล์']);
  same('button opens the file picker', await p.eval(() => window.__picked), 'file');
  await attach(XSS + '.txt', 3); await p.idle();
  await attach('ใหญ่.bin', 2 * 1024 * 1024); await p.idle(200);
  same('files listed with sizes', (await p.text('.files small')).sort(), ['1 KB', '2.0 MB']);
  await attach('เกิน.bin', 10 * 1024 * 1024 + 1);
  await toastHas('too large is refused', 'ใหญ่เกิน 10 MB');
  same('file downloads', await p.eval(async () => { const r = await fetch(document.querySelector('.files a').href); await r.arrayBuffer(); return [r.status, r.headers.get('content-type')]; }), [200, 'application/octet-stream']);
  await p.click('.files button');
  await p.click(['dialog button', 'ลบ']);
  await p.idle();
  same('one file left', await p.count('.files li'), 1);
  await p.reload();
  same('files stay after reload', await p.count('.files li'), 1);
  await p.shot('files');
  // clock on the home page
  await p.hash('#/');
  same('no clock without an employee', await p.count('.clock button'), 0);
  await rpc('hr.employee', 'save', { ids: [boss], vals: { user_id: 1 } });
  await p.reload();
  await p.click(['.clock button', 'ลงเวลาเข้างาน']);
  await p.idle();
  check('clocked in', (await p.one('.clock .muted')).startsWith('เข้างานตั้งแต่'), await p.one('.clock'));
  await clearToasts(); p.failed.length = 0;
  await p.click(['.clock button', 'ลงเวลาออก']);
  await toastHas('double press is refused', 'เพิ่งลงเวลา');
  check('button works again', !(await p.eval(() => document.querySelector('.clock button').disabled)));
  p.failed.length = 0; p.problems.length = 0;
  await p.shot('home');
  // pay run and payslip
  const e = await create('hr.employee', { name: 'สมศรี ' + XSS });
  await create('hr.contract', { employee_id: e, wage: 30000, allowance: 1000, date_start: '2026-01-01' });
  const run = await create('payroll.run', { date_from: '2027-01-01', date_pay: '2027-01-31' });
  await p.hash('#/form/payroll.run?id=' + run);
  await p.click(btn('ดึงพนักงานและคำนวณ'));
  await p.idle();
  const slip = (await find('payroll.slip', [['run_id', '=', run], ['employee_id', '=', e]]))[0].id;
  await rpc('payroll.slip', 'save', { ids: [slip], vals: { line_ids: [[0, 0, { kind: 'bonus', name: 'โบนัสปีใหม่', amount: 500 }], [0, 0, { kind: 'deduct', name: 'เงินยืม', amount: 200 }]] } });
  await p.hash('#/print/payroll.slip?id=' + slip);
  const net = (await read('payroll.slip', slip)).net;
  const slipText = await p.one('.paper');
  same('payslip shows its extras', ['โบนัสปีใหม่', 'เงินยืม', 'สมศรี'].filter((t) => !slipText.includes(t)), []);
  check('net is on the slip', slipText.includes(net.toLocaleString('en-US', { minimumFractionDigits: 2 })), net);
  await p.shot('payslip');
  await p.eval(() => { window.print = () => { window.__printed = 1; }; });
  await p.click(['.control button', 'พิมพ์ / บันทึก PDF']);
  same('print button', await p.eval(() => window.__printed), 1);
  await p.click(['.control button', '‹ กลับ']);
  same('back goes to the run', (await loc()).startsWith('#/form/payroll.run'), true);
  await clean('calendar and files', true);
});

// ================================================================ forms
const MARK = '<img src=y onerror=window.__xss=2>';      // unlike XSS, so that searches for one do not find the other
scenario('form: create, required, autosave, discard, copy, delete', async () => {
  await p.hash('#/menu/contacts/0');
  await p.click(barBtn('สร้างใหม่'));
  check('title has focus', await p.eval(() => document.activeElement.classList.contains('title-input')));
  await p.click(barBtn('บันทึก'));
  await toastHas('missing name is reported', 'ชื่อ');
  check('stays unsaved', !(await loc()).includes('id='));
  p.failed.length = 0;
  await p.fill('.title-input', MARK);
  await p.choose(await field('ประเภท'), 'person');
  await p.fill(await field('โทรศัพท์'), '081-111-2222');
  await p.fill(await field('เครดิต (วัน)'), '15');
  await p.click(await field('เป็นผู้ขาย'));
  await p.fill('.tab-body textarea', `หมายเหตุ ${MARK}`);
  // many2many: create, then choose, then remove
  const tags = await field('ป้ายกำกับ');
  await pick(tags, 'ป้ายใหม่');
  same('tag created and added', await p.eval(() => [...document.querySelectorAll('.chips .facet')].map((e) => e.firstChild.textContent)), ['ป้ายใหม่']);
  await pick(tags, 'ป้ายใหม่');
  check('same tag is not added twice', await p.count('.chips .facet') === 1);
  await p.press('Escape');
  await p.press('Tab');
  await p.click('.chips button');
  check('tag removed', await p.count('.chips .facet') === 0);
  await pick(tags, 'ป้ายใหม่');
  await p.press('Tab'); await p.idle();
  await p.click(barBtn('บันทึก'));
  await toastHas('saved', 'บันทึกแล้ว');
  const id = await formId();
  const r = await read('res.partner', id);
  same('all editors stored', [r.name, r.kind, r.phone, r.payment_days, r.supplier, r.note, r.tag_ids.map((t) => t[1])], [MARK, 'person', '081-111-2222', 15, true, `หมายเหตุ ${MARK}`, ['ป้ายใหม่']]);
  check('save buttons hidden when clean', !(await p.text('.control button')).includes('บันทึก'));
  check('title shows markup as text', await p.eval(() => document.title) === MARK + ' · Just CRM');
  // chatter
  await p.click(['.chatter button', 'เพิ่มบันทึก']);
  await toastHas('empty comment refused', 'กรุณาพิมพ์ข้อความ');
  p.failed.length = 0;
  await p.fill('.chatter textarea', MARK, false);
  await p.click(['.chatter button', 'เพิ่มบันทึก']);
  check('comment shown as text', (await p.text('.msg.comment p')).includes(MARK));
  same('comment box cleared', await p.value('.chatter textarea'), '');
  // discard
  await p.fill(await field('โทรศัพท์'), '000');
  await p.click(barBtn('ทิ้งการแก้ไข'));
  same('discard restores', await p.value(await field('โทรศัพท์')), '081-111-2222');
  // autosave on leaving
  await p.fill(await field('โทรศัพท์'), '089-999-9999');
  await p.click(['.menu a,.top a', null, 0]);
  same('leaving goes on', await loc(), '#/');
  same('leaving saved the change', (await read('res.partner', id)).phone, '089-999-9999');
  await p.hash('#/form/res.partner?id=' + id);
  await p.fill(await field('เลขประจำตัวผู้เสียภาษี'), '123');
  await p.click(['.top a', null, 0]);
  await toastHas('failed autosave is reported', '13 หลัก');
  same('failed autosave stays on the form', [await loc(), await p.count('.form-page')], ['#/form/res.partner?id=' + id, 1]);
  p.failed.length = 0;
  const n = (await rpc('res.partner', 'search_read', { limit: 1 })).total;
  await p.click(barBtn('ทำสำเนา'));
  check('copy stops when the edit cannot be saved', await formId() === id && (await rpc('res.partner', 'search_read', { limit: 1 })).total === n);
  p.failed.length = 0; await clearToasts();
  await p.click(barBtn('ทิ้งการแก้ไข'));
  // typed text not yet committed by leaving the field, then the browser's Back button
  await p.hash('#/'); await p.hash('#/form/res.partner?id=' + id);
  await p.fill(await field('จังหวัด'), 'ระยอง', false);
  await p.back();
  same('Back saves the text still being typed', (await read('res.partner', id)).city, 'ระยอง');
  // reload asks first when there are changes
  await p.hash('#/form/res.partner?id=' + id);
  await p.fill(await field('จังหวัด'), 'ตราด');
  p.dialogs = 0;
  await p.reload();
  check('reload with changes warns', p.dialogs === 1);
  // copy (saves first), delete
  await p.fill(await field('จังหวัด'), 'เลย');
  await p.click(barBtn('ทำสำเนา'));
  const copy = await formId();
  check('copy opens a new record', copy && copy !== id);
  same('copy has the unsaved edit', (await read('res.partner', copy)).city, 'เลย');
  await clearToasts();
  await p.click(barBtn('ลบ'));
  await p.press('Escape'); await p.idle();
  check('Escape cancels the delete', await p.count('dialog') === 0 && (await find('res.partner', [['id', '=', copy]])).length === 1);
  await p.click(barBtn('ลบ'));
  await p.click(['dialog button', 'ลบ']);
  check('deleted', (await find('res.partner', [['id', '=', copy]])).length === 0);
  same('delete returns to the page before', await formId(), id);
  // a double click on save makes one record
  await p.hash('#/form/res.partner');
  await p.fill('.title-input', 'กดสองครั้ง');
  const at = await p.point(barBtn('บันทึก'));
  for (let i = 0; i < 2; i++) { await p.mouse('mousePressed', at); await p.mouse('mouseReleased', at); }
  await p.idle();
  same('double click saves once', (await find('res.partner', [['name', '=', 'กดสองครั้ง']])).length, 1);
  await clearToasts();
  // new form discarded
  await p.hash('#/menu/contacts/0');
  await p.click(barBtn('สร้างใหม่'));
  await p.fill('.title-input', 'ไม่เอา');
  await p.click(barBtn('ทิ้งการแก้ไข'));
  same('discarding a new form goes back', await loc(), '#/menu/contacts/0');
  check('discarded record not stored', (await find('res.partner', [['name', '=', 'ไม่เอา']])).length === 0);
  await clean('contact form');
});

scenario('form: many2one', async () => {
  const [a, b] = await find('res.partner', [['name', 'in', ['โรงแรมริมเล', 'คลินิกยิ้มใส']]], ['name']);
  await p.hash('#/form/sale.order');
  const c = await field('ลูกค้า');
  await p.click(c);
  check('list opens on focus', await p.count('.popup .opt') > 1);
  same('nothing preselected', await p.count('.popup .opt.on'), 0);
  await p.press('ArrowDown'); await p.press('ArrowDown'); await p.press('ArrowUp');
  const first = await p.one('.popup .opt.on');
  same('arrows move the choice', first, await p.one('.popup .opt'));
  await p.press('Enter'); await p.idle();
  same('Enter picks', await p.value(c), first);
  await p.press('ArrowDown'); await p.idle();
  check('arrow reopens the list', await p.count('.popup .opt') > 1);
  await p.press('Escape');
  check('Escape closes', await p.count('.popup') === 0);
  await p.fill(c, 'xyz', false);
  await p.press('Escape');
  same('Escape restores the value', await p.value(c), first);
  await p.fill(c, 'xyz');
  same('leaving restores the value', await p.value(c), first);
  // Enter right after typing must not take a row of the previous list
  await p.fill(c, 'โรงแรม', false); await sleep(230); await p.idle();
  await p.press('a', 2); await p.keys('คลินิก'); await p.press('Enter'); await p.idle(); await sleep(230); await p.idle();
  check('fast typing and Enter does not pick a stale row', !(await p.value(c)).includes('โรงแรม'), await p.value(c));
  // click on the field that already has focus, then use the keys
  await p.press('Tab'); await p.click(c); await p.click(c);
  const before = await p.value(c), open = await p.count('.popup');
  await p.press('ArrowDown'); await p.press('Enter'); await p.idle();
  check('Enter never picks from a closed list', open === 1 || await p.value(c) === before, { before, after: await p.value(c) });
  await p.press('Escape'); await p.press('Tab');
  // mouse pick
  await p.fill(c, 'โรงแรมริม', false); await sleep(230); await p.idle();
  await p.click(['.popup .opt', 'โรงแรมริมเล']);
  same('mouse picks', await p.value(c), 'โรงแรมริมเล');
  // create from the field
  await p.fill(c, 'ลูกค้าใหม่ <b>x</b>', false); await sleep(230); await p.idle();
  same('create option shown as text', (await p.text('.popup .opt')).at(-1), '+ สร้าง “ลูกค้าใหม่ <b>x</b>”');
  await p.press('Enter'); await p.idle();
  await p.press('Tab');
  await p.click(barBtn('บันทึก'));
  const so = await read('sale.order', await formId());
  same('created customer used', so.partner_id[1], 'ลูกค้าใหม่ <b>x</b>');
  same('created customer passes the field filter', (await read('res.partner', so.partner_id[0])).customer, true);
  // clearing
  await p.fill(await field('พนักงานขาย'), '');
  await p.click(barBtn('บันทึก'));
  same('clearing empties it', (await read('sale.order', so.id)).user_id || null, null);
  // the open link follows the choice
  await p.hash('#/'); await p.hash('#/form/sale.order?id=' + so.id);
  await pick(await field('ลูกค้า'), a.name);
  await p.click(['.control button', 'บันทึก']);
  await pick(await field('ลูกค้า'), b.name);
  await p.press('Tab');
  const link = await p.eval(() => [...document.querySelectorAll('.field')].find((x) => x.innerText.startsWith('ลูกค้า')).querySelector('a.open')?.getAttribute('href'));
  check('open link points at the chosen customer', !link || link === `#/form/res.partner?id=${b.id}`, { link, chosen: b.id, old: a.id });
  await clean('many2one');
});

scenario('form: lines, templates, users', async () => {
  // value list depends on the attribute chosen on the same line
  await p.hash('#/form/product.template');
  await p.fill('.title-input', 'หมวกทดสอบ');
  await p.click(btn('+ เพิ่มบรรทัด'));
  check('new line has focus', await p.eval(() => !!document.activeElement.closest('table.lines')));
  await pick(await cell(0, 'คุณสมบัติ'), 'สี');
  await p.click(await cell(0, 'ค่าที่มี'));
  const values = await p.text('.popup .opt');
  check('values limited to the attribute', values.length === 4 && values.every((v) => ['แดง', 'น้ำเงิน', 'ดำ', 'ขาว'].some((x) => v.includes(x))), values);
  await p.click(['.popup .opt', values[0]]);
  await pick(await cell(0, 'ค่าที่มี'), 'ชมพู');
  check('new value created on the attribute', (await find('product.attribute.value', [['name', '=', 'ชมพู']], ['attribute_id']))[0]?.attribute_id[1] === 'สี');
  await p.press('Tab');
  await p.click(barBtn('บันทึก'));
  const t = await formId();
  same('two variants made', (await read('product.template', t)).variant_count, 2);
  await p.click(['.tabs button', 'แบบทั้งหมด']);
  check('variants listed with links', await p.count('table.lines a') === 2);
  await p.click(['.tabs button', 'ราคาบวกเพิ่ม']);
  check('fixed lines cannot be added or removed', await p.count('table.lines .del') === 0 && !(await p.text('button')).includes('+ เพิ่มบรรทัด'));
  await p.fill(await cell(0, 'บวกเพิ่ม (บาท)'), '20');
  await p.click(['.tabs button', 'คุณสมบัติ']);
  await p.click(['.tabs button', 'ราคาบวกเพิ่ม']);
  same('edit kept when changing tabs', await p.value(await cell(0, 'บวกเพิ่ม (บาท)')), '20');
  await p.click(['.smart button', 'แบบ']);
  check('smart button saves and opens the list', (await loc()).startsWith('#/list/product.product') && await rows() === 2, await loc());
  check('extra price stored', (await read('product.template', t)).extra_ids.some((e) => e.price_extra === 20));
  // a variant's shared fields are locked
  await p.click('table.list tbody tr');
  check('shared fields of a variant are read-only', await p.count(await field('ราคาขาย', '.ro')) === 1);
  // delete a line, edit a line, cancel an unsaved line
  const cur = (await find('res.currency', [['name', '=', 'GBP']]))[0].id;
  await p.hash('#/form/res.currency?id=' + cur);
  for (const [d, rate] of [['2026-01-01', '44'], ['2026-02-01', '45']]) {
    await p.click(btn('+ เพิ่มบรรทัด'));
    const n = await p.count('table.lines tbody tr') - 1;
    await p.choose(await cell(n, 'ตั้งแต่วันที่'), d);
    await p.fill(await cell(n, 'บาทต่อ 1 หน่วย'), rate);
  }
  await p.click(btn('+ เพิ่มบรรทัด'));
  await p.click(['[aria-label=ลบบรรทัด]', null, 2]);
  await p.click(barBtn('บันทึก'));
  const rates = async () => (await read('res.currency', cur)).rate_ids.map((x) => [x.date, x.rate]);
  same('lines stored', await rates(), [['2026-02-01', 45], ['2026-01-01', 44]]);
  await p.fill(await cell(0, 'บาทต่อ 1 หน่วย'), '46.123456');
  await p.click(['[aria-label=ลบบรรทัด]', null, 1]);
  await p.click(barBtn('บันทึก'));
  same('line edited and line deleted', await rates(), [['2026-02-01', 46.123456]]);
  // users: secret field, checkbox, required selection
  await p.hash('#/form/res.users');
  await p.fill('.title-input', 'ผู้ใช้ทดสอบ');
  await p.fill(await field('ชื่อเข้าใช้'), 'tester');
  same('password input is masked', await p.eval((c) => document.querySelector(c).type, await field('รหัสผ่าน')), 'password');
  await p.fill(await field('รหัสผ่าน'), 'tester');
  await p.click(await field('จัดซื้อ'));
  await p.click(barBtn('บันทึก'));
  const u = await read('res.users', await formId());
  same('user stored', [u.login, u.grp_purchase, u.password ?? null], ['tester', true, null]);
  // password change of another user keeps this session; a second save works
  await p.fill(await field('รหัสผ่าน'), 'tester2');
  await p.click(barBtn('บันทึก'));
  check('still signed in', await p.count('.form-page') === 1);
  await clean('lines, templates, users');
});

// ================================================================ documents
const totals = () => p.text('.totals dd');
const dates = (label, v) => field(label).then((c) => p.choose(c, v));

scenario('sale: quotation to payment', async () => {
  const usd = (await find('res.currency', [['name', '=', 'USD']]))[0].id;
  if (!(await read('res.currency', usd)).rate_ids.length) await rpc('res.currency', 'save', { ids: [usd], vals: { rate_ids: [[0, 0, { date: '2020-01-01', rate: 35 }]] } });
  // foreign currency: baht price 8,900 at 35 = 254.29
  await p.hash('#/form/sale.order');
  await pick(await field('ลูกค้า'), 'โรงแรมริมเล');
  await pick(await field('สกุลเงิน'), 'USD');
  await p.click(btn('+ เพิ่มบรรทัด'));
  await pick(await cell(0, 'สินค้า'), 'DESK-01');
  await p.idle();
  same('line price is in dollars', await p.value(await cell(0, 'ราคา/หน่วย')), '254.29');
  same('totals while editing', await totals(), ['254.29', '17.80', '272.09']);
  await p.fill(await cell(0, 'จำนวน'), '3');
  await p.fill(await cell(0, 'ส่วนลด %'), '10');
  const gross = Math.round(254.29 * 3 * 90) / 100;
  same('discounted total', (await totals())[0], gross.toFixed(2));
  await p.click(btn('+ เพิ่มบรรทัด'));
  await pick(await cell(1, 'สินค้า'), 'SRV-INS');
  await p.idle();
  check('second line counted', Number((await totals())[0]) > gross);
  await p.click(['[aria-label=ลบบรรทัด]', null, 1]);
  same('total after removing a line', (await totals())[0], gross.toFixed(2));
  await p.shot('form_quotation');
  await p.click(barBtn('บันทึก'));
  const q = await formId();
  same('server agrees with the shown total', (await read('sale.order', q)).amount_untaxed, gross);
  await p.click(barBtn('พิมพ์'));
  same('quotation title', await p.one('.paper h1'), 'ใบเสนอราคา');
  check('print names the currency', (await p.one('.paper header dl')).includes('USD'));
  await p.click(['.control button', 'พิมพ์ / บันทึก PDF']);
  same('print was called', await p.eval(() => window.__printed), 1);
  await p.click(['.control button', '‹ กลับ']);
  same('back from print', await formId(), q);
  // baht order through to a paid invoice; customer and product names contain markup
  const cust = await create('res.partner', { name: XSS, customer: true, street: XSS, vat: '1234567890123', branch: 'สาขา 2', email: 'a@example.com' });
  const prod = await create('product.product', { name: 'สินค้า ' + XSS, type: 'service', list_price: 1000, description: XSS, published: true });
  await p.hash('#/menu/sale/0');
  await p.click(barBtn('สร้างใหม่'));
  await pick(await field('ลูกค้า'), XSS);
  await p.click(btn('+ เพิ่มบรรทัด'));
  await pick(await cell(0, 'สินค้า'), 'สินค้า ' + XSS);
  await p.idle();
  await p.click(['.tabs button', 'เงื่อนไข']);
  await p.fill('.tab-body textarea', XSS + '\nบรรทัดสอง');
  await p.click(btn('ทำเครื่องหมายว่าส่งแล้ว'));          // saves the new document first
  const so = await formId();
  same('button saved and ran', (await read('sale.order', so)).state, 'sent');
  same('status bar', await p.text('.step.on'), ['ส่งให้ลูกค้าแล้ว']);
  await p.click(btn('ยืนยันการขาย'));
  check('confirmed order is locked', (await p.one('.lock')).includes('แก้ไขไม่ได้') && await p.count('.sheet input,.sheet textarea') === 0);
  check('locked order cannot be deleted or saved', !(await p.text('.control button')).some((t) => ['ลบ', 'บันทึก'].includes(t)));
  await p.shot('form_locked');
  await p.click(barBtn('พิมพ์'));
  same('order title', await p.one('.paper h1'), 'ใบสั่งขาย');
  check('print shows markup as text', (await p.one('.paper')).includes(XSS) && await p.count('.paper img') === 0);
  await p.back();
  await p.click(btn('ออกใบแจ้งหนี้'));
  check('action opens the invoice', (await loc()).startsWith('#/form/account.move?id='));
  const inv = await formId();
  // due date follows the partner's credit days when the date changes
  await dates('วันที่เอกสาร', '2026-12-01');
  same('due date recalculated', await p.value(await field('ครบกำหนด')), '2026-12-31');
  await p.click(barBtn('พิมพ์'));                // leaves the form, which saves it
  check('draft mark on a draft invoice', (await p.text('.draft-mark'))[0]?.includes('ฉบับร่าง'));
  same('invoice title', await p.one('.paper h1'), 'ใบแจ้งหนี้ / ใบกำกับภาษี');
  same('date saved on leaving', (await read('account.move', inv)).date, '2026-12-01');
  await p.back();
  await p.click(btn('ลงบัญชี'));
  same('invoice posted', (await read('account.move', inv)).state, 'posted');
  await p.click(['.tabs button', 'รายการบัญชี']);
  check('entry lines are read-only', await p.count('table.lines tr') > 2 && await p.count('table.lines input') === 0);
  await p.click(btn('บันทึกการชำระ'));
  same('payment form is filled in', [await p.value(await field('จำนวนเงิน')), await p.value(await field('ฐานคำนวณหัก ณ ที่จ่าย'))], ['1070', '1000']);
  await p.choose(await field('หัก ณ ที่จ่าย'), 'service');
  await p.click(btn('ยืนยันการชำระ'));
  same('payment returns to the invoice', [await loc(), (await read('account.move', inv)).payment_state], [`#/form/account.move?id=${inv}`, 'paid']);
  await p.click(['.tabs button', 'การชำระ']);
  same('payment listed with tax withheld', await p.one(await cell(0, 'ภาษีหัก ณ ที่จ่าย', null)), '30.00');
  // confirm dialog on a button
  await p.click(btn('กลับเป็นร่าง'));
  await p.click(['dialog button', 'ไม่ใช่ตอนนี้']);
  same('declined confirmation does nothing', (await read('account.move', inv)).state, 'posted');
  await p.click(btn('กลับเป็นร่าง'));
  await p.click(['dialog button', 'ยืนยัน']);
  await toastHas('server refusal is shown', 'มีการชำระ');
  p.failed.length = 0;
  // credit note
  await p.click(btn('ออกใบลดหนี้'));
  await p.click(barBtn('พิมพ์'));
  same('credit note title', await p.one('.paper h1'), 'ใบลดหนี้');
  // cancelled quotation
  await p.hash('#/form/sale.order?id=' + q);
  await p.click(btn('ยกเลิก'));
  await p.click(['dialog button', 'ยืนยัน']);
  await p.click(barBtn('พิมพ์'));
  check('cancelled mark', (await p.text('.draft-mark')).includes('ยกเลิก'));
  await p.back();
  await p.click(btn('กลับเป็นร่าง'));
  same('back to draft', (await read('sale.order', q)).state, 'draft');
  check('data markup never ran', !(await p.eval(() => window.__xss)));
  // smart buttons: one linked document opens it, several open a list
  const done = (await find('sale.order', [['state', '=', 'confirmed'], ['invoice_status', '=', 'invoiced'], ['partner_id', '!=', cust]]))[0].id;
  await p.hash('#/form/sale.order?id=' + done);
  await p.click(['.smart button', 'ใบส่งของ']);
  check('smart button opens the delivery', (await loc()).startsWith('#/form/stock.picking?id='), await loc());
  await p.back();
  await p.click(['.smart button', 'ใบแจ้งหนี้']);
  check('breadcrumb trail', (await p.text('.crumbs a')).length > 0);
  await p.hash('#/form/res.partner?id=' + cust);
  await p.click(['.smart button', 'ยอดขาย']);
  same('smart list is filtered', await rows(), 1);
  check('product with markup in lists', !(await p.eval(() => window.__xss)) && prod > 0);
  await clean('sale flow');
});

scenario('invoice made by hand; journal entry', async () => {
  const usd = (await find('res.currency', [['name', '=', 'USD']]))[0].id;
  if (!(await read('res.currency', usd)).rate_ids.length) await rpc('res.currency', 'save', { ids: [usd], vals: { rate_ids: [[0, 0, { date: '2020-01-01', rate: 35 }]] } });
  const { menus } = await api('/api/session');
  const acc = menus.find((m) => m.id === 'account');
  for (const [i, it] of acc.items.entries()) {
    const kind = it.defaults?.move_type;
    if (!kind) continue;
    await p.hash(`#/menu/account/${i}`);
    await p.click(barBtn('สร้างใหม่'));
    if (kind === 'entry') {
      for (const [n, side] of [[0, 'เดบิต'], [1, 'เครดิต']]) {
        await p.click(btn('+ เพิ่มบรรทัด'));
        await pick(await cell(n, 'บัญชี'), n ? '3' : '1');
        await p.fill(await cell(n, side), '500');
      }
    } else {
      await pick(await field('คู่ค้า'), 'โรงแรมริมเล');
      await pick(await field('สกุลเงิน'), 'USD');
      await p.click(btn('+ เพิ่มบรรทัด'));
      await pick(await cell(0, 'สินค้า'), 'DESK-01');
      await p.idle();
      same(`${kind} price in dollars`, await p.value(await cell(0, 'ราคา/หน่วย')), kind.startsWith('out') ? '254.29' : (5200 / 35).toFixed(2));
    }
    await p.click(btn('ลงบัญชี'));
    const d = await read('account.move', await formId());
    same(`${kind} posted`, d.state, 'posted');
    same(`${kind} currency kept`, d.currency_id?.[1] || null, kind === 'entry' ? null : 'USD');
    if (kind !== 'entry') { await p.click(barBtn('พิมพ์')); check(`${kind} print`, (await p.one('.paper h1')).length > 0 && (await p.one('.paper section b')) === (kind.startsWith('in_') ? 'ผู้ขาย' : 'ลูกค้า')); }
    await clean(kind);
  }
});

scenario('purchase and withholding certificate', async () => {
  await p.hash('#/menu/purchase/0');
  await p.click(barBtn('สร้างใหม่'));
  await pick(await field('ผู้ขาย'), 'เทคพาร์ท อิมพอร์ต');
  await p.click(btn('+ เพิ่มบรรทัด'));
  await pick(await cell(0, 'สินค้า'), 'SRV-INS');
  await p.idle();
  await p.fill(await cell(0, 'จำนวน'), '4');
  await p.click(btn('ยืนยันสั่งซื้อ'));
  const po = await formId();
  await p.click(barBtn('พิมพ์'));
  same('purchase order title', await p.one('.paper h1'), 'ใบสั่งซื้อ');
  same('purchase order names the vendor', await p.one('.paper section b'), 'ผู้ขาย');
  const vendor = (await read('purchase.order', po)).partner_id[0];
  const bill = await create('account.move', { move_type: 'in_invoice', partner_id: vendor, invoice_line_ids: [[0, 0, { name: 'ค่าบริการ', quantity: 1, price_unit: 1000 }]] });
  await rpc('account.move', 'action_post', { ids: [bill] });
  await p.hash('#/form/account.move?id=' + bill);
  await p.click(btn('บันทึกการชำระ'));
  await p.choose(await field('หัก ณ ที่จ่าย'), 'service');
  await p.click(btn('ยืนยันการชำระ'));
  const pay = (await find('account.payment', [['move_id', '=', bill]], ['wht_no']))[0];
  await p.hash('#/form/account.payment?id=' + pay.id);
  await p.click(barBtn('พิมพ์'));
  const paper = await p.one('.paper');
  check('certificate content', [pay.wht_no, 'หนังสือรับรองการหักภาษี ณ ที่จ่าย', '1,000.00', '30.00', 'เทคพาร์ท อิมพอร์ต', 'ค่าบริการ'].every((t) => paper.includes(t)), paper);
  await p.shot('certificate');
  const n = await p.eval(() => window.__printed);
  await p.click(['.control button', 'พิมพ์ / บันทึก PDF']);
  same('certificate prints', await p.eval(() => window.__printed), n + 1);
  await p.click(['.control button', '‹ กลับ']);
  same('back from certificate', await formId(), pay.id);
  await clean('purchase');
});

scenario('dashboard, reports, modules', async () => {
  await p.hash('#/menu/dashboard/0');
  const d = await rpc('board.dashboard', 'data');
  same('tiles', await p.text('.tile span'), d.tiles.map((t) => t.label));
  await p.shot('dashboard');
  const at = await p.point('.column:last-child');
  await p.mouse('mouseMoved', at, { button: 'none', buttons: 0 });
  check('hover shows the amount', /บาท$/.test(await p.one('.tip')));
  await p.eval(() => document.querySelector('.column').focus());
  await create('product.product', { name: 'ต้องเติม', min_qty: 5, supplier_id: (await find('res.partner', [['supplier', '=', true]]))[0].id });
  await create('product.product', { name: 'ไม่มีผู้ขาย', min_qty: 5 });
  await p.hash('#/'); await p.hash('#/menu/dashboard/0');
  const orders = (await rpc('purchase.order', 'search_read', { limit: 1 })).total;
  check('something is below its minimum', d.low.length > 0);
  await p.click(btn('สร้างใบเติมสินค้า'));
  await toastHas('replenish reports what it could not order', 'ยังไม่ได้ตั้งผู้ขายหลัก: ');
  same('replenish made a request', (await rpc('purchase.order', 'search_read', { limit: 1 })).total, orders + 1);
  check('button enabled again', await p.eval(() => ![...document.querySelectorAll('.panel button')].some((b) => b.disabled)));
  await p.click('.dash table a');
  check('product link', (await loc()).startsWith('#/form/product.product?id='));
  await p.back();
  await p.click(['.tile', null, 1]);
  check('tile opens its list', (await loc()).startsWith('#/list/') && await rows() > 0, await loc());
  // every report
  await p.hash('#/reports');
  const shown = async (k, name) => {
    await p.click(`.tabs [data-k=${k}]`);
    same(name + ' report', [await p.one('.report h1'), await p.count('.report table tbody') > 0, await p.count('.tabs [aria-selected=true]')], [name, true, 1]);
    same(name + ' matches the server', (await rpc('account.report', 'get', { kind: k, start: today.slice(0, 4) + '-01-01', end: today })).sections.length, await p.count('.report tbody'));
  };
  for (const [k, n] of [['pnl', 'กำไรขาดทุน'], ['balance', 'งบแสดงฐานะการเงิน'], ['trial', 'งบทดลอง'], ['vat', 'ภาษีมูลค่าเพิ่ม'], ['wht', 'หัก ณ ที่จ่าย'], ['aged', 'อายุลูกหนี้/เจ้าหนี้']]) await shown(k, n);
  await p.shot('report_aged');
  await p.click('.tabs [data-k=pnl]');
  await p.choose(['.form-page input', null, 0], '2026-06-01');
  await p.choose(['.form-page input', null, 1], '2026-06-30');
  check('period shown', /1 มิ\.ย\. 2026 – 30 มิ\.ย\. 2026/.test(await p.one('.report .muted')), await p.one('.report .muted'));
  const n = await p.eval(() => window.__printed);
  await p.click(btn('พิมพ์'));
  same('report prints', await p.eval(() => window.__printed), n + 1);
  await p.choose(['.form-page input', null, 0], '2026-07-15');
  await toastHas('wrong period refused', 'วันเริ่มต้น');
  p.failed.length = 0;
  // answers arriving in the wrong order must not mix one report's title with another's figures
  await p.choose(['.form-page input', null, 0], '2026-01-01');
  await p.choose(['.form-page input', null, 1], '2026-12-31');
  await p.hook((r) => (r.postData?.includes('"kind":"pnl"') ? { delay: 400 } : null));
  await p.click('.tabs [data-k=trial]');
  const a = await p.point('.tabs [data-k=pnl]'), b = await p.point('.tabs [data-k=trial]');
  for (const x of [a, b]) { await p.mouse('mousePressed', x); await p.mouse('mouseReleased', x); }
  await sleep(500); await p.idle();
  await p.hook(null);
  check('late report answer is ignored', !((await p.one('.report h1')) === 'งบทดลอง' && (await p.one('.report')).includes('รวมรายได้')), (await p.one('.report')).slice(0, 80));
  await p.hash('#/modules');
  same('modules listed', await p.count('table.list tbody tr'), (await api('/api/session')).modules.length);
  await clean('dashboard and reports');
});

scenario('second company', async () => {
  const id = await create('res.company', { name: 'บริษัทสอง ' + XSS });
  await p.reload();
  const first = (await api('/api/session')).company;
  // an unsaved contact is saved before switching
  const who = (await find('res.partner', [['name', '=', 'โรงแรมริมเล']]))[0].id;
  await p.hash('#/form/res.partner?id=' + who);
  await p.fill(await field('เลขประจำตัวผู้เสียภาษี'), '1');
  await p.click('[aria-label=เปลี่ยนบริษัท]');
  await p.click(['.popup .opt', 'บริษัทสอง ' + XSS]);
  await toastHas('invalid edit stops the switch', '13 หลัก');
  p.failed.length = 0;
  same('still in the first company', (await api('/api/session')).company.id, first.id);
  await p.click(['.nav-btn', 'ผู้ดูแลระบบ']);
  await p.click(['.popup .opt', 'ออกจากระบบ']);
  check('invalid edit stops the logout', await p.count('.login form') === 0);
  p.failed.length = 0; await clearToasts();
  await p.fill(await field('เลขประจำตัวผู้เสียภาษี'), '0105500000199');
  await p.click('[aria-label=เปลี่ยนบริษัท]');
  await p.click(['.popup .opt', 'บริษัทสอง ' + XSS]);
  same('switched', [await loc(), (await api('/api/session')).company.id], ['#/', id]);
  same('edit was saved before switching', (await read('res.partner', who)).vat, '0105500000199');
  same('company name shown as text', await p.one('[aria-label=เปลี่ยนบริษัท]'), 'บริษัทสอง ' + XSS);
  await p.hash('#/menu/sale/1');
  same('other company has no orders', await p.one('.empty b'), 'ยังไม่มีข้อมูล');
  await p.hash('#/menu/dashboard/0');
  check('empty dashboard', (await p.text('.dash p')).includes('ยังไม่มียอดขาย'));
  await p.hash('#/reports');
  for (const k of ['balance', 'trial', 'vat', 'wht', 'aged']) await p.click(`.tabs [data-k=${k}]`);
  await p.click('[aria-label=เปลี่ยนบริษัท]');
  await p.click(['.popup .opt', first.name]);
  same('switched back', (await api('/api/session')).company.id, first.id);
  await p.size(375, 740);
  await p.hash('#/menu/sale/0');
  same('mobile header with a company button fits', await overflow(), null);
  await p.shot('mobile_company');
  await p.hash('#/menu/pos/1');
  const wide = await p.eval(() => document.querySelector('.top .menu').clientWidth);
  check('mobile app menu has room for at least one item', wide >= 60, wide + 'px');
  await p.size(1280, 900);
  check('markup in the company name never ran', !(await p.eval(() => window.__xss)));
  await clean('companies');
});

// ================================================================ point of sale
const cartLines = () => p.eval(() => [...document.querySelectorAll('.pos-line')].map((l) => [l.children[0].innerText, l.children[1].value, l.children[2].innerText]));
const sums = () => p.text('.pos-sum b');
const num = (s) => Number(s.replaceAll(',', ''));

scenario('point of sale', async () => {
  const lamp = await product('LAMP-01');
  await rpc('product.product', 'save', { ids: [lamp], vals: { barcode: '8850001112223' } });
  await create('product.product', { name: 'กาแฟ ' + XSS, code: 'RND', type: 'service', list_price: 99.3 });
  await p.hash('#/menu/pos/0');
  check('asks to open a shift', await p.one('.pos-open h1') === 'เปิดกะ');
  await p.fill('.pos-open input', '1000', false);
  await p.click(btn('เริ่มขาย'));
  check('sale page', (await p.one('.pos-cart b')).startsWith('SHIFT/'));
  check('search has focus', await p.eval(() => document.activeElement.type) === 'search');
  await p.click(btn('รับเงิน'));
  await toastHas('empty cart refused', 'ยังไม่มีสินค้า');
  p.failed.length = 0;
  const lampBtn = ['.pos-item', 'โคมไฟตั้งโต๊ะ'];
  await p.click(lampBtn); await p.click(lampBtn);
  same('two clicks, quantity two', await cartLines(), [['โคมไฟตั้งโต๊ะ', '2', '1,904.60']]);
  await p.fill('.pos input[type=search]', '8850001112223', false); await sleep(250); await p.idle();
  same('barcode adds one', (await cartLines())[0][1], '3');
  same('search cleared after a scan', await p.value('.pos input[type=search]'), '');
  await p.keys('CHAIR-01'); await sleep(250); await p.idle();
  same('product code adds a line', (await cartLines()).map((l) => l[0]), ['โคมไฟตั้งโต๊ะ', 'เก้าอี้สุขภาพ']);
  await p.keys('เก้าอี้'); await sleep(250); await p.idle();
  check('search filters products', (await p.text('.pos-item b')).every((t) => t.includes('เก้าอี้')));
  await p.fill('.pos input[type=search]', 'ไม่มีแน่', false); await sleep(250); await p.idle();
  same('nothing found', await p.one('.pos-grid'), 'ไม่พบสินค้า');
  await p.fill('.pos input[type=search]', '', false); await sleep(250); await p.idle();
  await p.shot('pos');
  await p.fill(['.pos-line input', null, 1], '0');
  same('quantity 0 removes the line', (await cartLines()).length, 1);
  await p.fill(['.pos-line input', null, 0], '2');
  same('total', (await sums())[0], '1,904.60');
  // not enough, then split payment with change
  await p.fill('[aria-label=รับเงินสด]', '100', false);
  await p.click(btn('รับเงิน'));
  await toastHas('short payment refused', 'รับเงินไม่พอ');
  p.failed.length = 0;
  check('cart kept after a refusal', (await cartLines()).length === 1);
  await p.fill('[aria-label=โอนหรือบัตร]', '1000', false);
  await p.fill('[aria-label=รับเงินสด]', '1000', false);
  same('change shown', (await sums())[1], '95.40');
  await p.click(btn('รับเงิน'));
  await toastHas('change announced', 'เงินทอน 95.40');
  check('cart emptied', (await cartLines()).length === 0);
  const o = (await find('pos.order', [], ['name', 'amount_total', 'cash', 'bank', 'received']))[0];
  same('split payment stored', [o.amount_total, o.cash, o.bank, o.received], [1904.6, 904.6, 1000, 1000]);
  // too many
  await p.click(lampBtn);
  await p.fill('.pos-line input', '9999');
  await p.click(btn('รับเงิน'));
  await toastHas('out of stock refused', 'เหลือขายได้');
  p.failed.length = 0;
  await p.fill('.pos-line input', '1');
  await p.click(btn('รับเงิน'));                  // nothing typed = exact cash
  await toastHas('exact cash', 'เงินทอน 0.00');
  // 10 x 99.30: tax is rounded per line on the server
  await p.click(['.pos-item', 'กาแฟ']);
  await p.fill('.pos-line input', '10');
  const shown = num((await sums())[0]);
  await p.click(btn('รับเงิน'));
  const bad = await p.text('.toast.bad');
  same('exact cash works when tax rounds by line', bad, []);
  p.failed.length = 0; await clearToasts();
  if (bad.length) { await p.fill('[aria-label=รับเงินสด]', '2000', false); await p.click(btn('รับเงิน')); await clearToasts(); }
  same('shown total is the charged total', shown, (await find('pos.order', [], ['amount_total']))[0].amount_total);
  // receipt and refund
  await p.click('.pos-cart summary');
  await p.click(['details .btn', 'พิมพ์', 2]);
  same('receipt', [await p.one('.paper h1'), (await p.one('.paper')).includes('1,904.60')], ['ใบเสร็จรับเงิน / ใบกำกับภาษีอย่างย่อ', true]);
  await p.shot('receipt');
  await p.click(['.control button', '‹ กลับ']);
  await p.click('.pos-cart summary');
  await p.click(['details .btn', 'คืน', 2]);
  await p.click(['dialog button', 'ไม่ใช่ตอนนี้']);
  same('declined refund', (await find('pos.order', [['refund_of_id', '=', o.id]])).length, 0);
  await p.click(['details .btn', 'คืน', 2]);
  await p.click(['dialog button', 'คืนสินค้า']);
  same('refund made', (await find('pos.order', [['refund_of_id', '=', o.id]], ['amount_total']))[0]?.amount_total, -1904.6);
  await p.click('.pos-cart summary');
  check('refund labelled', (await p.text('details .muted')).join() === 'ใบคืน,คืนแล้ว', await p.text('details .muted'));
  await p.click(['details .btn', 'พิมพ์', 0]);
  same('refund receipt', await p.one('.paper h1'), 'ใบคืนสินค้า');
  await p.back();
  // mobile
  await p.click(lampBtn);
  await p.size(375, 740);
  same('mobile point of sale fits', await overflow(), null);
  await p.shot('mobile_pos');
  await p.size(1280, 900);
  // close
  const s = await rpc('pos.session', 'current').catch(() => null);
  await p.click(btn('ปิดกะ'));
  await p.click(btn('กลับไปขาย'));
  check('cart kept when closing is cancelled', (await cartLines()).length === 1);
  await p.click(btn('ปิดกะ'));
  same('expected cash offered', Number(await p.value('.pos-open input')), s.expected);
  await p.fill('.pos-open input', String(s.expected - 5), false);
  await p.click(btn('ยืนยันปิดกะ'));
  await toastHas('difference announced', 'ขาด/เกิน -5.00');
  check('asks for a new shift', await p.one('.pos-open h1') === 'เปิดกะ');
  check('markup in product names never ran', !(await p.eval(() => window.__xss)));
  await clean('point of sale');
});

// ================================================================ public shop
scenario('public shop', async () => {
  const svc = await create('product.product', { name: 'บริการ ' + XSS, type: 'service', list_price: 100, description: XSS, published: true });
  await create('product.product', { name: 'ของหมด', type: 'goods', list_price: 50, published: true });
  await create('product.product', { name: 'ปัดเศษ', type: 'service', list_price: 99.3, published: true });
  await p.eval(() => { localStorage.shopCart = 'broken'; });
  await p.send('Network.clearBrowserCookies');
  await p.load('/shop');
  check('shop opens without login', await p.count('article.pos-item') > 3);
  same('broken saved cart is ignored', await p.one('aside .muted'), 'ยังไม่มีสินค้า');
  same('sold out cannot be ordered', await p.eval(() => { const a = [...document.querySelectorAll('article')].find((x) => x.innerText.includes('ของหมด')); return [a.querySelector('button').disabled, a.querySelector('button').innerText]; }), [true, 'สินค้าหมด']);
  await p.shot('shop');
  const find1 = '[aria-label=ค้นหาสินค้า]';
  await p.fill(find1, 'โคมไฟ', false); await p.press('Enter'); await p.idle();
  same('search', await p.text('article b'), ['โคมไฟตั้งโต๊ะ']);
  const add = 'article button';
  await p.click(add); await p.click(add);
  same('cart', await cartLines(), [['โคมไฟตั้งโต๊ะ', '2', '1,904.60']]);
  await p.fill(find1, 'ไม่มีแน่', false); await p.press('Enter'); await p.idle();
  same('no result', await p.one('.pos-grid'), 'ไม่พบสินค้า');
  check('cart kept while searching', (await cartLines()).length === 1);
  await p.fill(find1, '', false); await p.press('Enter'); await p.idle();
  const addNamed = async (n) => { const i = (await p.text('article b')).findIndex((t) => t.includes(n)); await p.click(['article:nth-child(' + (i + 1) + ') button']); };
  await addNamed('บริการ ' + XSS);
  await p.fill(['.pos-line input', null, 0], '1.9');
  same('quantity becomes whole', (await cartLines())[0][1], '1');
  await p.fill(['.pos-line input', null, 0], '5000');
  same('quantity limited', (await cartLines())[0][1], '999');
  await p.fill(['.pos-line input', null, 0], '2');
  await p.reload();
  same('cart survives a reload', (await cartLines()).map((l) => l[1]), ['2', '1']);
  // validation
  await p.click(btn('ส่งคำสั่งซื้อ'));
  check('browser blocks an empty form', await p.count('aside form') === 1 && await p.eval(() => !document.querySelector('aside form').checkValidity()));
  const count = async () => (await rpc('sale.order', 'search_read', { domain: [['web', '=', true]], limit: 1 })).total;
  const before = await count();
  await p.fill('[name=name]', XSS, false);
  await p.fill('[name=phone]', '12', false);
  await p.fill('[name=address]', '1 ถนนทดสอบ', false);
  await p.click(btn('ส่งคำสั่งซื้อ'));
  await toastHas('bad phone refused', 'เบอร์โทร');
  same('no order made', await count(), before);
  p.failed.length = 0;
  await p.fill('[name=phone]', '081-234-5678', false);
  await addNamed('โคมไฟ');
  same('changing the cart keeps the typed address', [await p.value('[name=phone]'), await p.value('[name=address]')], ['081-234-5678', '1 ถนนทดสอบ']);
  await p.fill('[name=name]', XSS, false);
  await p.fill('[name=phone]', '081-234-5678', false);
  await p.fill('[name=email]', 'shop@example.com', false);
  await p.fill('[name=address]', '1 ถนนทดสอบ', false);
  await p.shot('shop_cart');
  const total = (await sums())[0];
  await p.click(btn('ส่งคำสั่งซื้อ'));
  const done = await p.one('aside');
  check('order confirmed', done.includes('รับคำสั่งซื้อแล้ว') && done.includes(total), done);
  const o = (await find('sale.order', [['web', '=', true]], ['name', 'amount_total', 'web_contact']))[0];
  same('order stored', [await count(), num(total), o.web_contact], [before + 1, o.amount_total, XSS + ' 081-234-5678']);
  await p.reload();
  same('cart empty after ordering', (await cartLines()).length, 0);
  // rounding: price shown for 10 must be the price charged
  await addNamed('ปัดเศษ');
  await p.fill('.pos-line input', '10');
  const cart10 = num((await sums())[0]);
  for (const [n, v] of [['name', 'ก'], ['phone', '0812345678'], ['address', 'ข']]) await p.fill(`[name=${n}]`, v, false);
  await p.click(btn('ส่งคำสั่งซื้อ'));
  same('shop total is the ordered total', cart10, (await find('sale.order', [['web', '=', true]], ['amount_total']))[0].amount_total);
  // a product withdrawn while it is in the cart
  await addNamed('บริการ ' + XSS);
  await rpc('product.product', 'save', { ids: [svc], vals: { published: false } });
  for (const [n, v] of [['name', 'ก'], ['phone', '0812345678'], ['address', 'ข']]) await p.fill(`[name=${n}]`, v, false);
  await p.click(btn('ส่งคำสั่งซื้อ'));
  await toastHas('withdrawn product refused', 'ไม่ได้ขายแล้ว');
  p.failed.length = 0;
  await p.fill('.pos-line input', '0');
  check('quantity 0 empties the cart', (await cartLines()).length === 0);
  await p.size(375, 740);
  await p.reload();
  await addNamed('โคมไฟ');
  same('mobile shop fits', await overflow(), null);
  await rpc('product.product', 'save', { ids: [svc], vals: { name: 'รุ่น ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789-LONG', published: true } });
  await p.reload();
  same('mobile shop fits with a long product code in a name', await overflow(), null);
  await rpc('product.product', 'save', { ids: [svc], vals: { name: 'บริการ ' + XSS } });
  await p.shot('mobile_shop');
  check('markup never ran in the shop', !(await p.eval(() => window.__xss)));
  await clean('shop');
  // server failure at start
  await p.eval(() => localStorage.clear());
  await p.hook((r) => (r.url.includes('/shop/api/products') ? { status: 500, body: JSON.stringify({ error: 'ทดสอบขัดข้อง' }) } : null));
  await p.reload();
  same('shop shows a server error', await p.one('.empty'), 'ทดสอบขัดข้อง');
});

// ================================================================ failures
scenario('failures', async () => {
  await p.hash('#/menu/crm/1');
  await p.send('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  await p.click(['th .sort', 'ชื่อ']);
  await toastHas('offline message', 'ติดต่อเซิร์ฟเวอร์ไม่ได้');
  await p.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  p.problems.length = 0;
  await p.hook((r) => (r.postData?.includes('search_read') ? { status: 502, body: '<html>bad gateway</html>' } : null));
  await p.click(['th .sort', 'ชื่อ']);
  await toastHas('answer that is not JSON', 'เกิดข้อผิดพลาด');
  await p.hook((r) => (r.postData?.includes('search_read') ? { body: '{}' } : null));
  await p.click(['th .sort', 'ชื่อ']);
  check('malformed answer is reported', await p.count('.toast.bad') === 1 && p.problems.some((x) => x.startsWith('console.error')));
  await clearToasts();
  // stage list of the status bar fails
  const lead = (await find('crm.lead', []))[0].id;
  await p.hook((r) => (r.postData?.includes('name_search') ? { status: 500, body: '{"error":"ขั้นตอนโหลดไม่ได้"}' } : null));
  await p.hash('#/form/crm.lead?id=' + lead);
  await toastHas('status bar failure', 'ขั้นตอนโหลดไม่ได้');
  await p.hook(null);
  // missing record, broken addresses, damaged saved navigation
  await p.hash('#/form/crm.lead?id=999999');
  check('missing record shows a message', !!(await errorPage()), await errorPage());
  p.problems.length = 0;
  await p.click(['#main a', 'กลับหน้าแอป']);
  check('the way back from a missing record works', await p.count('.app') > 0, p.problems);
  await p.reload();
  await p.hash('#/list/crm.lead?domain=%7Bbroken');
  check('broken address still shows the list', await rows() > 0, [await p.one('#main'), await toasts()]);
  await p.hash('#/print/sale.order?id=999999');
  check('missing print shows a message', !!(await errorPage()));
  await p.eval(() => { sessionStorage.nav = 'x'; });
  p.problems.length = 0;
  await p.reload();
  check('damaged navigation is ignored', await p.count('#main') === 1);
  // toasts leave by themselves; clicking or scrolling elsewhere closes a menu
  await p.hash('#/menu/contacts/0');
  await p.click('.switch [data-k=list]');
  await p.click(['.control button', 'ตัวกรอง / จัดกลุ่ม']);
  await p.click('.crumbs');
  check('click elsewhere closes the menu', await p.count('.popup') === 0);
  await p.size(1280, 300);
  await p.click(['.control button', 'ตัวกรอง / จัดกลุ่ม']);
  await p.eval(() => scrollBy(0, 100)); await sleep(100);
  check('scrolling closes the menu', await p.count('.popup') === 0);
  await p.size(1280, 900);
  await p.click(barBtn('ส่งออก CSV'));
  check('toast shown', await p.count('.toast') === 1);
  await sleep(3200);
  check('toast disappears', await p.count('.toast') === 0);
  // a list for a menu opened near the bottom goes above its field
  await p.size(1280, 420);
  await p.hash('#/form/sale.order');
  await p.click(btn('+ เพิ่มบรรทัด'));
  await p.eval(() => document.activeElement.blur());
  await p.click(await cell(0, 'ภาษี'));
  check('popup stays on screen', await p.eval(() => { const r = document.querySelector('.popup').getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }));
});

// ================================================================ run
try {
  await startServer();
  await api('/api/login', { login: 'admin', password: 'admin' });
  browser = await launch(join(tmp, 'profile'));
  p = await Page.open(browser, base);
  for (const [name, fn] of scenarios) {
    if (process.env.UI_ONLY && name !== 'login' && !process.env.UI_ONLY.split(',').some((x) => name.includes(x))) continue;
    console.log('- ' + name);
    const t = Date.now();
    try { await fn(); } catch (e) { check(name + ' finished', false, e.stack.split('\n').slice(0, 5).join(' ')); await p.shot('crash_' + name.replace(/\W+/g, '_')); }
    try {       // leave the browser usable for the next scenario
      await p.hook(null); await p.size(1280, 900);
      await p.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
      const own = cookie;
      await api('/api/login', { login: 'admin', password: 'admin' });    // a session of its own for the browser
      const [k, v] = cookie.split('=');
      cookie = own;
      await p.send('Network.setCookie', { name: k, value: v, url: base, httpOnly: true });
      p.problems.length = 0; p.failed.length = 0;
      if (name !== scenarios.at(-1)[0]) await p.load('/');
    } catch (e) { check(name + ' cleaned up', false, e.message); }
    if (process.env.UI_TIME) console.log(`  ${Date.now() - t} ms`);
  }
  await p.snapshot();
  check('no server error', !/Traceback/.test(serverLog), serverLog.slice(-1500));
  console.log('\nCoverage');
  for (const c of coverageReport(p)) {
    console.log(`${c.file.padEnd(9)} lines ${c.hit}/${c.lines} (${(100 * c.hit / c.lines).toFixed(1)}%), code characters ${(100 * c.chars).toFixed(1)}%`);
    if (c.missed.length) console.log('  not run: ' + c.missed.join(', '));
    for (const [l, parts] of c.partial) console.log(`  partly ${l}: ${parts.join('  |  ')}`);
  }
} catch (e) {
  failures.push('runner'); console.log(e.stack);
} finally {
  killTree(browser?.proc); killTree(server);
  await sleep(300);
  try { rmSync(tmp, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); } catch { console.log('could not remove ' + tmp); }
}
console.log(`\n${passed} checks passed, ${failures.length} failed`);
for (const f of failures) console.log('  ' + f);
process.exit(failures.length ? 1 : 0);
