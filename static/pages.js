import { S, call, h, icon, guard, toast, url, fmtMoney, fmtNum, fmtDate, fmtMonth, text } from './core.js';
import { bars } from './list.js';

// ปุ่มลงเวลาในหน้าแรก แสดงเมื่อบัญชีนี้ผูกกับพนักงาน
function clock() {
  const box = h('div', { class: 'clock' });
  const paint = (s) => box.replaceChildren(...(s ? [h('button', { class: 'btn' + (s.since ? '' : ' primary'), onclick: (e) => { const b = e.currentTarget; b.disabled = true; guard(async () => { paint(await call('hr.attendance', 'punch')); toast('ลงเวลาแล้ว'); }).finally(() => { b.disabled = false; }); } }, s.since ? 'ลงเวลาออก' : 'ลงเวลาเข้างาน'),
    s.since ? h('span', { class: 'muted' }, `เข้างานตั้งแต่ ${s.since.slice(11, 16)} (${fmtDate(s.since)})`) : ''] : []));
  if (S.info.models['hr.attendance']) guard(async () => paint(await call('hr.attendance', 'status')));
  return box;
}

export function home(root) {
  root.append(h('div', { class: 'home' }, h('h1', {}, `สวัสดี ${S.info.user.name}`), h('p', { class: 'muted' }, 'เลือกแอปเพื่อเริ่มงาน'), clock(),
    h('div', { class: 'apps' }, S.info.menus.map((a) => h('a', { href: `#/menu/${a.id}/0`, class: 'app' }, h('span', { class: 'app-icon', style: `background:${a.color}` }, icon(a.icon, 30)), a.name)))));
}

function columns(rows) {
  const max = Math.max(...rows.map((r) => r[1]), 1);
  const tip = h('div', { class: 'tip', role: 'status' }, 'ชี้ที่แท่งเพื่อดูยอด');
  return h('div', {}, tip, h('div', { class: 'columns' }, rows.map(([m, v], i) => {
    const show = () => { tip.textContent = `${fmtMonth(m)}: ${fmtMoney(v)} บาท`; };
    return h('div', { class: 'column', tabindex: 0, 'aria-label': `${fmtMonth(m)} ${fmtMoney(v)} บาท`, onmouseenter: show, onfocus: show },
      h('div', { class: 'column-plot' }, i === rows.length - 1 ? h('small', {}, fmtNum(Math.round(v))) : null, h('div', { class: 'column-bar', style: `height:${(v / max) * 82}%` })), h('small', { class: 'muted' }, fmtMonth(m)));
  })));
}

export async function dashboard(root) {
  const d = await call('board.dashboard', 'data');
  root.append(h('div', { class: 'dash' }, h('h1', {}, 'ภาพรวมกิจการ'),
    h('div', { class: 'tiles' }, d.tiles.map((t) => h(S.info.models[t.model] ? 'a' : 'div', { class: 'tile', href: S.info.models[t.model] ? url('list', t.model, { domain: t.domain, name: t.label }) : null }, h('span', {}, t.label), h('b', {}, t.money ? fmtMoney(t.value) : fmtNum(t.value))))),
    h('div', { class: 'dash-grid' },
      d.sales ? h('section', { class: 'panel' }, h('h2', {}, 'ยอดขาย 6 เดือนล่าสุด (บาท รวมภาษี)'), columns(d.sales)) : null,
      d.top ? h('section', { class: 'panel' }, h('h2', {}, 'สินค้าขายดี (บาท ก่อนภาษี)'), d.top.length ? bars(d.top) : h('p', { class: 'muted' }, 'ยังไม่มียอดขาย')) : null,
      d.low ? h('section', { class: 'panel' }, h('h2', {}, 'ต่ำกว่าจุดสั่งซื้อ'), d.can_replenish && d.low.length ? h('button', { class: 'btn', onclick: (e) => { const b = e.currentTarget; b.disabled = true; guard(async () => {
        const r = await call('product.product', 'run_replenish');
        toast(`สร้างใบขอซื้อ ${r.purchase} ใบ ใบสั่งผลิต ${r.production} ใบ` + (r.skipped.length ? ` (ยังไม่ได้ตั้งผู้ขายหลัก: ${r.skipped.join(', ')})` : ''));
      }).finally(() => { b.disabled = false; }); } }, 'สร้างใบเติมสินค้า') : null, d.low.length ? h('table', { class: 'list' }, h('thead', {}, h('tr', {}, h('th', {}, 'สินค้า'), h('th', { class: 'num' }, 'คงเหลือ'), h('th', { class: 'num' }, 'ขั้นต่ำ'))),
        h('tbody', {}, d.low.map((p) => h('tr', {}, h('td', {}, h('a', { href: url('form', 'product.product', { id: p.id }) }, p.name)), h('td', { class: 'num' }, fmtNum(p.qty)), h('td', { class: 'num' }, fmtNum(p.min)))))) : h('p', { class: 'muted' }, 'สต๊อกเพียงพอทุกรายการ')) : null)));
}

export async function reports(root) {
  const kinds = [['pnl', 'กำไรขาดทุน'], ['balance', 'งบแสดงฐานะการเงิน'], ['trial', 'งบทดลอง'], ['vat', 'ภาษีมูลค่าเพิ่ม'], ['wht', 'หัก ณ ที่จ่าย'], ['aged', 'อายุลูกหนี้/เจ้าหนี้']];
  let kind = 'pnl', turn = 0;
  const start = h('input', { type: 'date', value: S.info.today.slice(0, 4) + '-01-01', onchange: () => draw() });
  const end = h('input', { type: 'date', value: S.info.today, onchange: () => draw() });
  const out = h('div', { class: 'sheet report' });
  const tabs = h('div', { class: 'tabs', role: 'tablist' }, kinds.map(([k, l]) => h('button', { role: 'tab', 'data-k': k, onclick: () => { kind = k; draw(); } }, l)));
  root.append(h('div', { class: 'form-page' }, h('div', { class: 'row no-print' }, h('label', {}, 'ตั้งแต่ ', start), h('label', {}, 'ถึง ', end), h('button', { class: 'btn', onclick: () => print() }, icon('print', 16), 'พิมพ์')), h('div', { class: 'no-print' }, tabs), out));
  const draw = () => guard(async () => {
    const me = ++turn;
    tabs.querySelectorAll('button').forEach((b) => b.setAttribute('aria-selected', b.dataset.k === kind));
    const d = await call('account.report', 'get', { kind, start: start.value, end: end.value });
    if (me !== turn) return;        // มีคำขอใหม่กว่าแล้ว
    const cell = (x, i) => h('td', { class: i ? 'num' : '' }, typeof x === 'number' ? fmtMoney(x) : x);
    const period = kind === 'aged' ? `ณ ${fmtDate(S.info.today)}` : ['balance', 'trial'].includes(kind) ? `ณ ${fmtDate(end.value)}` : `${fmtDate(start.value)} – ${fmtDate(end.value)}`;
    out.replaceChildren(h('h1', {}, kinds.find((k) => k[0] === kind)[1]), h('p', { class: 'muted' }, `${S.info.company.name} · ${period}`),
      h('div', { class: 'scroll' }, h('table', { class: 'list' }, h('thead', {}, h('tr', {}, d.cols.map((c, i) => h('th', { class: i ? 'num' : '' }, c)))),
        d.sections.map((s) => h('tbody', {}, s.title ? h('tr', { class: 'group' }, h('td', { colspan: d.cols.length }, s.title)) : null, s.rows.map((x) => h('tr', {}, x.map(cell))), h('tr', { class: 'total' }, s.total.map(cell)))))));
  });
  await draw();
}

export function modules(root) {
  root.append(h('div', { class: 'form-page' }, h('div', { class: 'sheet' }, h('h1', {}, 'โมดูลที่โหลดอยู่'), h('p', { class: 'muted' }, 'เพิ่มโมดูลโดยวางไฟล์ .py ใน addons/ แล้วเริ่มเซิร์ฟเวอร์ใหม่'),
    h('table', { class: 'list' }, h('thead', {}, h('tr', {}, h('th', {}, 'โมดูล'), h('th', {}, 'ต้องใช้ร่วมกับ'))), h('tbody', {}, S.info.modules.map((m) => h('tr', {}, h('td', {}, m.name), h('td', {}, m.depends.join(', ') || '–'))))))));
}

// หนังสือรับรองการหักภาษี ณ ที่จ่าย
async function certificate(root, d, c) {
  const [p] = (await call('res.partner', 'search_read', { domain: [['id', '=', d.partner_id[0]], ['active', 'in', [true, false]]], fields: ['name', 'vat', 'street', 'city', 'zip'] })).records;
  const base = d.wht_base * d.currency_rate, tax = d.wht_amount * d.currency_rate;
  const kind = text(S.info.models['account.payment'].fields.wht_type, d.wht_type);
  root.append(h('div', { class: 'row no-print control' }, h('button', { class: 'btn', onclick: () => history.back() }, '‹ กลับ'), h('button', { class: 'btn primary', onclick: () => print() }, icon('print', 16), 'พิมพ์ / บันทึก PDF')),
    h('article', { class: 'paper' }, h('header', {}, h('div', {}, h('b', {}, 'ผู้มีหน้าที่หักภาษี'), h('p', {}, c.name), h('p', {}, c.address), h('p', {}, `เลขประจำตัวผู้เสียภาษี ${c.vat || '-'}`)),
      h('div', {}, h('h1', {}, 'หนังสือรับรองการหักภาษี ณ ที่จ่าย'), h('p', {}, `เลขที่ ${d.wht_no}`), h('p', {}, `วันที่จ่าย ${fmtDate(d.date)}`))),
    h('section', {}, h('b', {}, 'ผู้ถูกหักภาษี'), h('p', {}, p.name), h('p', {}, [p.street, p.city, p.zip].filter(Boolean).join(' ')), h('p', {}, `เลขประจำตัวผู้เสียภาษี ${p.vat || '-'}`)),
    h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'ประเภทเงินได้'), h('th', { class: 'num' }, 'จำนวนเงินที่จ่าย'), h('th', { class: 'num' }, 'ภาษีที่หัก'))), h('tbody', {}, h('tr', {}, h('td', {}, kind), h('td', { class: 'num' }, fmtMoney(base)), h('td', { class: 'num' }, fmtMoney(tax))))),
    h('footer', {}, h('div', {}, 'ผู้จ่ายเงิน'), h('div', {}, 'ผู้รับเอกสาร'))));
}

// สลิปเงินเดือน
function payslip(root, d, c) {
  const f = S.info.models['payroll.slip'].fields;
  const row = (n) => (d[n] ? h('tr', {}, h('td', {}, f[n].string), h('td', { class: 'num' }, fmtMoney(d[n]))) : null);
  const extra = (kinds) => d.line_ids.filter((l) => kinds.includes(l.kind)).map((l) => h('tr', { class: 'muted' }, h('td', {}, '· ' + l.name), h('td', { class: 'num' }, fmtMoney(l.amount))));
  const table = (title, ...rows) => h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, title), h('th', { class: 'num' }, 'บาท'))), h('tbody', {}, rows));
  root.append(h('div', { class: 'row no-print control' }, h('button', { class: 'btn', onclick: () => history.back() }, '‹ กลับ'), h('button', { class: 'btn primary', onclick: () => print() }, icon('print', 16), 'พิมพ์ / บันทึก PDF')),
    h('article', { class: 'paper' }, h('header', {}, h('div', {}, h('h2', {}, c.name), h('p', {}, c.address)), h('div', {}, h('h1', {}, 'ใบจ่ายเงินเดือน'), h('p', {}, fmtMonth(d.date_from.slice(0, 7))))),
      h('section', {}, h('b', {}, 'พนักงาน'), h('p', {}, d.employee_id[1])),
      table('เงินได้', row('wage'), row('allowance'), row('ot_pay'), row('bonus'), extra(['bonus']), row('exempt'), extra(['exempt']), row('leave_deduct') && h('tr', {}, h('td', {}, 'หักวันลาไม่รับค่าจ้าง'), h('td', { class: 'num' }, fmtMoney(-d.leave_deduct))), row('gross')),
      table('รายการหัก', row('sso'), row('tax'), row('other_deduct'), extra(['deduct'])),
      h('div', { class: 'paper-end' }, h('div', {}, h('p', {}, `สะสมทั้งปี: เงินได้ ${fmtMoney(d.ytd_income)} · ประกันสังคม ${fmtMoney(d.ytd_sso)} · ภาษี ${fmtMoney(d.ytd_tax)}`)),
        h('dl', { class: 'totals' }, h('dt', { class: 'big' }, f.net.string), h('dd', { class: 'big' }, fmtMoney(d.net)))),
      h('footer', {}, h('div', {}, 'ผู้จ่ายเงิน'), h('div', {}, 'ผู้รับเงิน'))));
}

export async function printPage(root, r) {
  const d = await call(r.model, 'form_read', { ids: [r.id] });
  const c = S.info.company;
  if (r.model === 'account.payment') return certificate(root, d, c);
  if (r.model === 'payroll.slip') return payslip(root, d, c);
  const [p] = d.partner_id ? (await call('res.partner', 'search_read', { domain: [['id', '=', d.partner_id[0]], ['active', 'in', [true, false]]], fields: ['name', 'vat', 'branch', 'street', 'city', 'zip', 'phone'] })).records : [{}];
  const title = { out_invoice: 'ใบแจ้งหนี้ / ใบกำกับภาษี', out_refund: 'ใบลดหนี้', in_invoice: 'บิลผู้ขาย', in_refund: 'ใบลดหนี้ผู้ขาย' }[d.move_type]
    || (r.model === 'pos.order' ? (d.refund_of_id ? 'ใบคืนสินค้า' : 'ใบเสร็จรับเงิน / ใบกำกับภาษีอย่างย่อ') : r.model === 'purchase.order' ? 'ใบสั่งซื้อ' : d.state === 'confirmed' ? 'ใบสั่งขาย' : 'ใบเสนอราคา');
  const f = S.info.models[r.model].fields;
  const ls = d.invoice_line_ids || d.line_ids;
  const facts = [['เลขที่', d.name || 'ร่าง'], ['วันที่', fmtDate(d.date)], ['ครบกำหนด', fmtDate(d.due_date)], ['ยืนราคาถึง', fmtDate(d.validity_date)], ['สกุลเงิน', d.currency_id?.[1]], ['อ้างอิง', d.ref || d.client_ref || d.origin]].filter((x) => x[1]);
  root.append(h('div', { class: 'row no-print control' }, h('button', { class: 'btn', onclick: () => history.back() }, '‹ กลับ'), h('button', { class: 'btn primary', onclick: () => print() }, icon('print', 16), 'พิมพ์ / บันทึก PDF')),
    h('article', { class: 'paper' },
      d.state === 'draft' && d.move_type ? h('p', { class: 'draft-mark' }, 'ฉบับร่าง ยังไม่ลงบัญชี') : null, d.state === 'cancel' ? h('p', { class: 'draft-mark' }, 'ยกเลิก') : null,
      h('header', {}, h('div', {}, h('h2', {}, c.name), h('p', {}, c.address), h('p', {}, [c.phone, c.email].filter(Boolean).join(' · ')), h('p', {}, c.vat ? `เลขประจำตัวผู้เสียภาษี ${c.vat} (${c.branch})` : '')),
        h('div', {}, h('h1', {}, title), h('dl', {}, facts.map(([a, b]) => [h('dt', {}, a), h('dd', {}, b)])))),
      !p?.name ? null : h('section', {}, h('b', {}, r.model === 'purchase.order' || d.move_type?.startsWith('in_') ? 'ผู้ขาย' : 'ลูกค้า'), h('p', {}, p?.name), h('p', {}, [p?.street, p?.city, p?.zip].filter(Boolean).join(' ')), p?.vat ? h('p', {}, `เลขประจำตัวผู้เสียภาษี ${p.vat}${p.branch ? ` (${p.branch})` : ''}`) : null),
      h('table', {}, h('thead', {}, h('tr', {}, ['#', 'รายการ', 'จำนวน', 'ราคา/หน่วย', 'ส่วนลด', 'จำนวนเงิน'].map((x, i) => h('th', { class: i > 1 ? 'num' : '' }, x)))),
        h('tbody', {}, ls.map((l, i) => h('tr', {}, h('td', {}, i + 1), h('td', {}, l.name), h('td', { class: 'num' }, fmtNum(l.quantity)), h('td', { class: 'num' }, fmtMoney(l.price_unit)), h('td', { class: 'num' }, l.discount ? fmtNum(l.discount) + '%' : ''), h('td', { class: 'num' }, fmtMoney(l.price_subtotal)))))),
      h('div', { class: 'paper-end' }, h('div', {}, d.amount_text ? `(${d.amount_text})` : '', h('p', { class: 'pre' }, d.note || '')),
        h('dl', { class: 'totals' }, ['amount_untaxed', 'amount_tax', 'amount_total'].map((n) => [h('dt', { class: n === 'amount_total' ? 'big' : '' }, f[n].string), h('dd', { class: n === 'amount_total' ? 'big' : '' }, fmtMoney(d[n]))]))),
      h('footer', {}, h('div', {}, 'ผู้จัดทำ'), h('div', {}, 'ผู้รับเอกสาร'))));
}
