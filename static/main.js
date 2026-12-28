import { S, post, call, h, icon, toast, guard, closeMenu, popup, url } from './core.js';
import { listPage } from './list.js';
import { formPage } from './form.js';
import { posPage } from './pos.js';
import { home, dashboard, reports, modules, printPage } from './pages.js';

const app = document.getElementById('app');
let leave = null, shown = null, trail = [], ctx = null, run = 0;
try { ({ trail, ctx } = JSON.parse(sessionStorage.nav)); } catch { trail = []; }

function parse(hash) {
  const [path, q = ''] = hash.replace(/^#\/?/, '').split('?');
  const [kind = '', model = '', idx = ''] = path.split('/');
  const p = Object.fromEntries(new URLSearchParams(q));
  const json = (k) => { try { return p[k] ? JSON.parse(p[k]) : undefined; } catch { return undefined; } };
  return { kind, model, idx: Number(idx) || 0, id: Number(p.id) || null, domain: json('domain'), defaults: json('defaults'), views: json('views'), name: p.name, key: hash };
}

function loginPage() {
  leave = null; shown = null;
  document.title = 'เข้าสู่ระบบ · Krob ERP';
  const u = h('input', { name: 'login', autocomplete: 'username', required: true, autofocus: true });
  const p = h('input', { name: 'password', type: 'password', autocomplete: 'current-password', required: true });
  const err = h('p', { class: 'error', role: 'alert' });
  app.replaceChildren(h('main', { class: 'login' }, h('form', { onsubmit: async (e) => {
    e.preventDefault();
    try { await post('/api/login', { login: u.value, password: p.value }); await start(); } catch (x) { err.textContent = x.message; }
  } }, h('img', { src: '/icon.svg', alt: '', width: 48 }), h('h1', {}, 'Krob ERP'), h('label', {}, 'ชื่อผู้ใช้', u), h('label', {}, 'รหัสผ่าน', p), err, h('button', { class: 'btn primary' }, 'เข้าสู่ระบบ'),
    h('p', { class: 'muted' }, 'บัญชีเริ่มต้นอยู่ในไฟล์ README.md ควรเปลี่ยนรหัสผ่านหลังเข้าใช้ครั้งแรก'))));
  u.focus();
}

function shell() {
  const a = S.info.menus.find((m) => m.id === ctx?.app);
  const me = S.info.companies.find((c) => c[0] === S.info.company.id);
  const firm = S.info.companies.length > 1 ? h('button', { class: 'nav-btn', 'aria-label': 'เปลี่ยนบริษัท', onclick: () => popup(firm, S.info.companies.map((c) => h('button', { class: 'opt', onclick: () => guard(async () => {
    closeMenu();
    if (leave && !(await leave.leave())) return;
    await call('res.users', 'switch_company', { company_id: c[0] });
    leave = null; trail = []; ctx = null;
    location.hash = '#/';
    await start();
  }) }, c[1]))) }, me[1]) : null;
  const user = h('button', { class: 'nav-btn', onclick: () => popup(user, h('button', { class: 'opt', onclick: () => guard(async () => { closeMenu(); if (leave && !(await leave.leave())) return; await post('/api/logout'); S.info = null; trail = []; loginPage(); }) }, 'ออกจากระบบ')) }, S.info.user.name);
  const main = h('main', { id: 'main' });
  app.replaceChildren(h('nav', { class: 'top no-print' }, h('a', { href: '#/', class: 'nav-btn', 'aria-label': 'แอปทั้งหมด' }, icon('grid', 20)), a ? h('b', {}, a.name) : h('b', {}, 'Krob ERP'),
    h('div', { class: 'menu' }, a ? a.items.map((it, i) => h('a', { href: `#/menu/${a.id}/${i}`, class: ctx.idx === i ? 'on' : '' }, it.name)) : null), firm, user), main);
  return main;
}

function crumbs() {
  const cur = h('b', {}, trail.at(-1)?.title || '…');
  const el = h('span', { class: 'crumbs' }, trail.slice(0, -1).slice(-3).map((t) => [h('a', { href: t.hash }, t.title), h('span', { class: 'muted' }, '/')]), cur);
  return { el, set: (t) => { cur.textContent = t; document.title = t + ' · Krob ERP'; const x = trail.at(-1); if (x) { x.title = t; x.hash = location.hash || '#/'; } keep(); } };
}
const keep = () => { sessionStorage.nav = JSON.stringify({ trail, ctx }); };

async function route() {
  if (!S.info) return;
  const target = location.hash || '#/';
  if (leave && shown && target !== shown.now()) {
    // บันทึกให้อัตโนมัติก่อนออกจากฟอร์ม ถ้าบันทึกไม่ผ่านให้อยู่หน้าเดิม
    const was = shown.now();
    document.activeElement?.blur?.();     // ช่องที่กำลังพิมพ์ยังไม่ส่งค่า
    if (leave.dirty()) {
      const l = leave;
      history.replaceState(null, '', was);
      if (!(await l.leave())) return;
      leave = null;
      history.replaceState(null, '', target);
    }
  }
  const me = ++run;
  leave = null;
  closeMenu();
  let r = parse(target);
  if (r.kind === 'menu') {
    const a = S.info.menus.find((m) => m.id === r.model);
    const it = a?.items[r.idx];
    if (!it) { location.hash = '#/'; return; }
    ctx = { app: a.id, idx: r.idx };
    trail = [];
    r = { kind: it.page || 'list', model: it.model, domain: it.domain, defaults: it.defaults, views: it.views, list: it.list, name: it.name, key: target };
  } else if (!r.kind) { ctx = null; trail = []; }
  const at = trail.findIndex((t) => t.hash === target);
  if (at >= 0) trail = trail.slice(0, at + 1);
  else trail.push({ hash: target, title: r.name || '…' });
  let now = target;
  shown = { now: () => now };
  const main = shell();
  const c = crumbs();
  const setTitle = (t) => { if (me !== run) return; now = location.hash || '#/'; c.set(t); };
  const pages = {
    '': home, dashboard, reports, modules, print: printPage, pos: posPage,
    list: (root) => listPage(root, r, c.el), form: (root) => formPage(root, r, c.el, setTitle, (g) => { if (me === run) leave = g; }),
  };
  if (r.kind !== 'form') setTitle(r.name || (r.kind === 'list' ? S.info.models[r.model]?.description : '') || (r.kind === 'print' ? 'พิมพ์' : 'แอป'));
  try {
    if (!pages[r.kind]) throw new Error('ไม่พบหน้านี้');
    await pages[r.kind](main, r);
  } catch (e) {
    if (me === run && S.info) main.replaceChildren(h('div', { class: 'empty' }, h('b', {}, e.message), h('p', {}, h('a', { href: '#/' }, 'กลับหน้าแอป'))));
  }
}

async function start() {
  try { S.info = await post('/api/session'); } catch (e) { if (!S.info) loginPage(); return; }
  await route();
}
addEventListener('hashchange', route);
addEventListener('logged-out', loginPage);
addEventListener('beforeunload', (e) => { if (leave?.dirty()) e.preventDefault(); });
start();
