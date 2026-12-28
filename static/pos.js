// หน้าขาย: ค้นหาหรือยิงบาร์โค้ด ตะกร้า รับเงิน คืนสินค้า ปิดกะ
import { S, call, h, guard, toast, ask, go, url, fmtMoney, fmtNum, lineTotal } from './core.js';

const pos = (method, args = {}) => call('pos.session', method, args);
const cents = (x) => Math.round(x * 100) / 100;

export async function posPage(root) {
  const box = h('div', { class: 'pos-page' });
  root.append(box);
  let cart = [], timer;

  async function refresh() {
    const s = await pos('current');
    if (s) sale(s); else opening();
  }

  function opening() {
    const amount = h('input', { type: 'number', min: 0, step: 'any', value: 0, class: 'num', 'aria-label': 'เงินทอนตั้งต้น' });
    box.replaceChildren(h('form', { class: 'sheet pos-open', onsubmit: (e) => { e.preventDefault(); guard(async () => { await pos('open_session', { opening: Number(amount.value) }); await refresh(); }); } },
      h('h1', {}, 'เปิดกะ'), h('label', {}, 'เงินทอนตั้งต้น (บาท)', amount), h('button', { class: 'btn primary' }, 'เริ่มขาย')));
    amount.select();
  }

  function sale(s) {
    const grid = h('div', { class: 'pos-grid' }), list = h('div', { class: 'pos-lines' }), sum = h('b', {}), change = h('b', {});
    const cash = h('input', { type: 'number', min: 0, step: 'any', class: 'num', 'aria-label': 'รับเงินสด', oninput: () => totals() });
    const bank = h('input', { type: 'number', min: 0, step: 'any', class: 'num', 'aria-label': 'โอนหรือบัตร', oninput: () => totals() });
    const total = () => cents(cart.reduce((a, l) => a + lineTotal(l, l.quantity), 0));
    const totals = () => { sum.textContent = fmtMoney(total()); change.textContent = fmtMoney(Math.max(0, Number(cash.value) + Number(bank.value) - total())); };
    const paint = () => {
      list.replaceChildren(...(cart.length ? cart.map((l) => h('div', { class: 'pos-line' }, h('span', {}, l.name),
        h('input', { type: 'number', min: 0, step: 'any', value: l.quantity, class: 'num', 'aria-label': `จำนวน ${l.name}`, onchange: (e) => { l.quantity = Number(e.target.value); if (!(l.quantity > 0)) cart = cart.filter((x) => x !== l); paint(); } }),
        h('span', { class: 'num' }, fmtMoney(lineTotal(l, l.quantity))))) : [h('p', { class: 'muted' }, 'เลือกสินค้าเพื่อเริ่มขาย')]));
      totals();
    };
    const add = (p) => { const l = cart.find((x) => x.product_id === p.id); if (l) l.quantity += 1; else cart.push({ product_id: p.id, name: p.name, net: p.net, rate: p.rate, include: p.include, quantity: 1 }); paint(); };
    const load = (term = '') => guard(async () => {
      const ps = await pos('products', { term });
      const hit = term && ps.find((p) => p.barcode === term || p.code === term);
      if (hit) { add(hit); find.value = ''; return load(); }
      grid.replaceChildren(...(ps.length ? ps.map((p) => h('button', { class: 'pos-item', onclick: () => add(p) }, h('b', {}, p.name), h('span', {}, fmtMoney(p.price)), h('small', { class: 'muted' }, p.stock === null ? 'บริการ' : `เหลือ ${fmtNum(p.stock)}`))) : [h('p', { class: 'muted' }, 'ไม่พบสินค้า')]));
      return undefined;
    });
    const find = h('input', { type: 'search', placeholder: 'ค้นหาหรือยิงบาร์โค้ด', 'aria-label': 'ค้นหาสินค้า', oninput: () => { clearTimeout(timer); timer = setTimeout(() => load(find.value.trim()), 200); } });
    const pay = () => guard(async () => {
      const args = { lines: cart.map((l) => ({ product_id: l.product_id, quantity: l.quantity })), cash: Number(cash.value), bank: Number(bank.value) };
      if (!cash.value && !bank.value) args.cash = args.bank = null;   // ไม่กรอก = รับเงินสดพอดี
      const r = await pos('sell', args);
      cart = [];
      toast(`${r.name} เงินทอน ${fmtMoney(r.change)} บาท`);
      await refresh();
    });
    const refund = (o) => guard(async () => { if (await ask(`คืนสินค้าทั้งใบ ${o.name} ยอด ${fmtMoney(o.total)} บาท?`, 'คืนสินค้า')) { await pos('refund', { order_id: o.id }); await refresh(); } });
    const close = () => {
      const counted = h('input', { type: 'number', min: 0, step: 'any', class: 'num', value: s.expected, 'aria-label': 'เงินสดที่นับได้' });
      box.replaceChildren(h('form', { class: 'sheet pos-open', onsubmit: (e) => { e.preventDefault(); guard(async () => { const r = await pos('close', { counted: Number(counted.value) }); cart = []; toast(`ปิด ${r.name} แล้ว ขาด/เกิน ${fmtMoney(r.diff)} บาท`); await refresh(); }); } },
        h('h1', {}, `ปิดกะ ${s.name}`), h('p', {}, `ยอดขาย ${fmtMoney(s.total)} บาท เงินสดที่ควรมี ${fmtMoney(s.expected)} บาท`), h('label', {}, 'เงินสดที่นับได้ (บาท)', counted),
        h('div', { class: 'row' }, h('button', { class: 'btn primary' }, 'ยืนยันปิดกะ'), h('button', { class: 'btn', type: 'button', onclick: () => sale(s) }, 'กลับไปขาย'))));
      counted.select();
    };
    box.replaceChildren(h('div', { class: 'pos' },
      h('section', {}, find, grid),
      h('section', { class: 'sheet pos-cart' }, h('div', { class: 'row' }, h('b', { class: 'grow' }, s.name), h('button', { class: 'btn', onclick: close }, 'ปิดกะ')), list,
        h('div', { class: 'pos-sum' }, h('span', {}, 'รวม (รวมภาษี)'), sum), h('label', {}, 'รับเงินสด', cash), h('label', {}, 'โอน/บัตร', bank), h('div', { class: 'pos-sum' }, h('span', {}, 'เงินทอน'), change),
        h('button', { class: 'btn primary pos-pay', onclick: async (e) => { const b = e.currentTarget; b.disabled = true; await pay(); b.disabled = false; } }, 'รับเงิน'),
        s.orders.length ? h('details', {}, h('summary', {}, 'ใบเสร็จในกะนี้'), s.orders.map((o) => h('div', { class: 'row' }, h('span', { class: 'grow' }, `${o.name}  ${fmtMoney(o.total)}`),
          h('button', { class: 'btn', onclick: () => go(url('print', 'pos.order', { id: o.id })) }, 'พิมพ์'),
          o.refund || o.refunded ? h('span', { class: 'muted' }, o.refund ? 'ใบคืน' : 'คืนแล้ว') : h('button', { class: 'btn', onclick: () => refund(o) }, 'คืน')))) : null)));
    paint();
    load();
    find.focus();
  }
  if (!S.info.models['pos.session']) throw new Error('คุณไม่มีสิทธิ์ดูหน้านี้');
  await refresh();
}
