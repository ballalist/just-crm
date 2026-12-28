// ส่วนกลาง: เรียก API, สร้าง DOM, จัดรูปแบบค่า, เส้นทาง
export const S = { info: null };

export async function post(path, body = {}) {
  let res;
  try {
    res = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch { throw new Error('ติดต่อเซิร์ฟเวอร์ไม่ได้ ตรวจว่าโปรแกรมยังเปิดอยู่'); }
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== '/api/login') { S.info = null; dispatchEvent(new Event('logged-out')); }
  if (!res.ok) throw new Error(data.error || 'เกิดข้อผิดพลาด');
  return data.result;
}
export const call = (model, method, args = {}) => post('/api/call', { model, method, args });

export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k === 'value' || k === 'checked' || k === 'disabled') el[k] = v;
    else if (k === 'style') el.style.cssText = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...kids.flat(9).filter((x) => x !== null && x !== undefined && x !== false));
  return el;
}

const PATHS = {
  users: 'M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM2 21v-2a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v2M17 3.5a4 4 0 0 1 0 7M22 21v-2a5 5 0 0 0-3.5-4.7',
  gear: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2',
  invoice: 'M6 2h12v20l-3-2-3 2-3-2-3 2ZM9 7h6M9 11h6M9 15h4', box: 'M3 7l9-4 9 4v10l-9 4-9-4ZM3 7l9 4 9-4M12 11v10',
  cart: 'M2 3h3l3 12h10l3-8H6M9 20h.01M17 20h.01', truck: 'M1 5h13v11H1ZM14 9h4l4 4v3h-8M6 19a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM18 19a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z',
  target: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20ZM12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10ZM12 12h.01',
  check: 'M9 11l3 3 9-10M20 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h9',
  badge: 'M5 3h14v18H5ZM12 12a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5ZM8 17a4 4 0 0 1 8 0', chart: 'M3 21h18M6 17v-6M12 17V5M18 17v-9',
  grid: 'M4 4h6v6H4ZM14 4h6v6h-6ZM4 14h6v6H4ZM14 14h6v6h-6Z', list: 'M4 6h16M4 12h16M4 18h16',
  kanban: 'M4 4h4v16H4ZM10 4h4v10h-4ZM16 4h4v13h-4Z', graph: 'M3 21h18M6 17v-6M12 17V5M18 17v-9',
  store: 'M4 10v10h16V10M3 10l2-6h14l2 6a3 3 0 0 1-6 0 3 3 0 0 1-6 0 3 3 0 0 1-6 0M10 20v-5h4v5', factory: 'M3 21V10l6 4v-4l6 4V4h6v17ZM8 17h.01M12 17h.01M16 17h.01',
  wallet: 'M3 7h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 7l12-4v4M16 13.5h.01', wrench: 'M14.5 6.5a4.5 4.5 0 0 1 6-3l-3 3 2 2 3-3a4.5 4.5 0 0 1-6 6L8 20a2.1 2.1 0 0 1-3-3Z',
  chat: 'M4 4h16v12H9l-5 4ZM8 9h8M8 12h5', calendar: 'M4 5h16v16H4ZM4 10h16M8 3v4M16 3v4', clip: 'M20 11l-8.5 8.5a5 5 0 0 1-7-7L13 4a3.3 3.3 0 0 1 4.700 4.700L9.200 17.200a1.700 1.700 0 0 1-2.400-2.400L14 7.500',
  open: 'M14 4h6v6M20 4l-9 9M18 14v6H4V6h6', trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13', print: 'M7 9V3h10v6M7 17H4v-7h16v7h-3M7 14h10v7H7Z',
};
export function icon(name, size = 18) {
  const ns = 'http://www.w3.org/2000/svg';
  const s = document.createElementNS(ns, 'svg');
  for (const [k, v] of Object.entries({ viewBox: '0 0 24 24', width: size, height: size, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' })) s.setAttribute(k, v);
  const p = document.createElementNS(ns, 'path');
  p.setAttribute('d', PATHS[name] || PATHS.grid);
  s.append(p);
  return s;
}

const money = new Intl.NumberFormat('th-TH', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const num = new Intl.NumberFormat('th-TH', { maximumFractionDigits: 4 });
const dfmt = new Intl.DateTimeFormat('th-TH-u-ca-gregory', { day: 'numeric', month: 'short', year: 'numeric' });
const tfmt = (v) => `${fmtDate(v)} ${v.slice(11, 16)}`;
const mfmt = new Intl.DateTimeFormat('th-TH-u-ca-gregory', { month: 'short', year: '2-digit' });
export const fmtMoney = (v) => money.format(v || 0);
export const fmtNum = (v) => num.format(v || 0);
export const fmtDate = (v) => (v ? dfmt.format(new Date(v.slice(0, 10) + 'T00:00')) : '');
export const fmtMonth = (v) => (/^\d{4}-\d\d$/.test(v) ? mfmt.format(new Date(v + '-01T00:00')) : v);
// ยอดรวมภาษีของหนึ่งบรรทัด ปัดเศษแบบเดียวกับเซิร์ฟเวอร์ (ปัดรายบรรทัด ไม่ใช่รายชิ้น)
export function lineTotal(p, qty) {
  const up = (x) => Math.floor(x + 0.5 + 1e-7);
  const base = up(Math.round(p.net * 100) * qty);
  return (p.include ? base : base + up(base * p.rate / 100)) / 100;
}
export const isNum = (f) => ['integer', 'float', 'money'].includes(f.type);

export function text(f, v) {
  if (v === null || v === undefined || v === '') return '';
  switch (f.type) {
    case 'many2one': return Array.isArray(v) ? v[1] : '';
    case 'many2many': return v.map((x) => x[1]).join(', ');
    case 'selection': return (f.options.find((o) => o[0] === v) || [0, v])[1];
    case 'money': return fmtMoney(v);
    case 'float': case 'integer': return fmtNum(v);
    case 'date': return fmtDate(v);
    case 'datetime': return tfmt(v);
    case 'boolean': return v ? 'ใช่' : '';
    default: return String(v);
  }
}
const TONE = { running: 'ok', progress: 'info', posted: 'ok', done: 'ok', confirmed: 'ok', paid: 'ok', approved: 'ok', invoiced: 'ok', cancel: 'bad', reversed: 'info', waiting: 'warn', to_approve: 'warn', refused: 'bad', wait2: 'warn', failed: 'bad', queued: 'info', open: 'info', closed: 'ok', not_paid: 'warn', partial: 'warn', to_invoice: 'warn', ready: 'info', wait: 'warn', sent: 'info' };
export function display(f, v, name) {
  if (f.type === 'selection' && v && ['state', 'payment_state', 'invoice_status', 'ot_state'].includes(name)) return h('span', { class: 'pill ' + (TONE[v] || '') }, text(f, v));
  if (f.type === 'boolean') return h('span', { class: v ? 'yes' : 'muted' }, v ? '✓' : '–');
  return text(f, v);
}

// เงื่อนไข when: ทุกข้อต้องจริง
export function matches(when, rec) {
  return (when || []).every(([f, op, val]) => {
    let v = rec[f];
    if (Array.isArray(v)) v = v[0];
    if (op === '=') return v === val;
    if (op === '!=') return (v ?? null) !== val && !(val === '' && !v);
    if (op === '>') return v > val;
    if (op === 'in') return val.includes(v);
    return false;
  });
}
export const spec = (x) => (Array.isArray(x) ? { name: x[0], when: x[1] } : { name: x });

export function toast(msg, kind = 'ok') {
  const t = h('div', { class: 'toast ' + kind }, msg);
  document.getElementById('toasts').append(t);
  setTimeout(() => t.remove(), kind === 'bad' ? 7000 : 3000);
}
export async function guard(fn) {
  try { return await fn(); } catch (e) { toast(e.message, 'bad'); if (!(e instanceof Error) || e.name !== 'Error') console.error(e); return undefined; }
}
export function ask(message, okLabel = 'ตกลง') {
  return new Promise((done) => {
    const close = (v) => { d.close(); d.remove(); done(v); };
    const d = h('dialog', { class: 'modal', oncancel: (e) => { e.preventDefault(); close(false); } }, h('p', {}, message),
      h('div', { class: 'row end' }, h('button', { class: 'btn', onclick: () => close(false) }, 'ไม่ใช่ตอนนี้'),
        h('button', { class: 'btn primary', onclick: () => close(true) }, okLabel)));
    document.body.append(d);
    d.showModal();
  });
}
let openMenu = null;
export function closeMenu() { openMenu?.remove(); openMenu = null; }
// เมนูลอยติดกับปุ่ม
export function popup(anchor, content, cls = '') {
  closeMenu();
  const r = anchor.getBoundingClientRect();
  const m = h('div', { class: 'popup ' + cls }, content);
  document.body.append(m);
  m.style.minWidth = Math.max(r.width, 180) + 'px';
  m.style.left = Math.max(4, Math.min(r.left, innerWidth - m.offsetWidth - 8)) + 'px';
  const below = innerHeight - r.bottom - 12;
  if (m.offsetHeight > below && r.top > below) m.style.top = Math.max(4, r.top - m.offsetHeight - 4) + 'px';
  else m.style.top = r.bottom + 4 + 'px';
  openMenu = m;
  return m;
}
addEventListener('mousedown', (e) => { if (openMenu && !openMenu.contains(e.target)) closeMenu(); });
addEventListener('scroll', (e) => { if (openMenu && !openMenu.contains(e.target)) closeMenu(); }, true);
addEventListener('keydown', (e) => { if (e.key === 'Escape') closeMenu(); });

// ---- routing: hash เก็บทุกอย่าง จึงเปิดลิงก์ซ้ำหรือกดย้อนกลับได้
export function url(kind, model, extra = {}) {
  const q = Object.entries(extra).filter(([, v]) => v !== undefined && v !== null).map(([k, v]) => k + '=' + encodeURIComponent(typeof v === 'string' ? v : JSON.stringify(v)));
  return `#/${kind}/${model}${q.length ? '?' + q.join('&') : ''}`;
}
export const go = (u) => { location.hash = u; };
export function doAction(a) {
  if (!a?.type) return false;
  if (a.type === 'form') go(url('form', a.model, { id: a.id, defaults: a.defaults }));
  else go(url('list', a.model, { domain: a.domain, name: a.name, defaults: a.defaults, views: a.views }));
  return true;
}
