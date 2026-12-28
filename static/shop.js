// หน้าร้านสาธารณะ ไม่ต้องเข้าสู่ระบบ
import { post, h, guard, toast, fmtMoney, lineTotal } from './core.js';

const root = document.getElementById('shop');
const api = (name, body) => post('/shop/api/' + name, body);
let cart = [];
const typed = {};       // ข้อมูลผู้รับที่กรอกค้างไว้ ไม่หายเมื่อแก้ตะกร้า
try { cart = JSON.parse(localStorage.shopCart).filter((l) => l.id && l.quantity > 0 && l.net >= 0); } catch { cart = []; }
const keep = () => { localStorage.shopCart = JSON.stringify(cart); };

function cartView(products, side) {
  for (const l of cart) Object.assign(l, products.find((p) => p.id === l.id) || {});
  const total = cart.reduce((a, l) => a + Math.round(lineTotal(l, l.quantity) * 100), 0) / 100;
  const again = () => { keep(); cartView(products, side); };
  const field = (name, label, extra = {}) => h('label', {}, label, h(name === 'address' ? 'textarea' : 'input', { name, value: typed[name] || '', oninput: (e) => { typed[name] = e.target.value; }, ...extra }));
  side.replaceChildren(h('h2', {}, 'ตะกร้า'), ...(cart.length ? [
    ...cart.map((l) => h('div', { class: 'pos-line' }, h('span', {}, l.name), h('input', { type: 'number', min: 0, max: 999, value: l.quantity, class: 'num', 'aria-label': `จำนวน ${l.name}`, onchange: (e) => { l.quantity = Math.min(999, Math.floor(Number(e.target.value))); if (!(l.quantity > 0)) cart = cart.filter((x) => x !== l); again(); } }), h('span', { class: 'num' }, fmtMoney(lineTotal(l, l.quantity))))),
    h('div', { class: 'pos-sum' }, h('span', {}, 'รวม (รวมภาษี)'), h('b', {}, fmtMoney(total))),
    h('form', { onsubmit: (e) => { e.preventDefault(); const b = e.submitter; if (b) b.disabled = true; guard(async () => {
      const r = await api('order', { ...Object.fromEntries(new FormData(e.target)), items: cart.map((l) => ({ id: l.id, quantity: l.quantity })) });
      cart = []; keep();
      side.replaceChildren(h('h2', {}, 'รับคำสั่งซื้อแล้ว'), h('p', {}, `เลขที่ ${r.name}`), h('p', {}, `ยอดรวม ${fmtMoney(r.total)} บาท`), h('p', { class: 'muted' }, 'ร้านจะติดต่อกลับเพื่อยืนยันและแจ้งวิธีชำระเงิน'));
    }).finally(() => { if (b) b.disabled = false; }); } },
    field('name', 'ชื่อผู้รับ', { required: true, autocomplete: 'name' }), field('phone', 'เบอร์โทร', { required: true, type: 'tel', autocomplete: 'tel' }), field('email', 'อีเมล (ไม่บังคับ)', { type: 'email', autocomplete: 'email' }), field('address', 'ที่อยู่จัดส่ง', { required: true, rows: 3 }),
    h('button', { class: 'btn primary' }, 'ส่งคำสั่งซื้อ')),
  ] : [h('p', { class: 'muted' }, 'ยังไม่มีสินค้า')]));
}

async function start(term = '') {
  const d = await api('products', { term });
  document.title = d.shop;
  const side = h('aside', { class: 'sheet pos-cart' });
  const find = h('input', { type: 'search', placeholder: 'ค้นหาสินค้า', 'aria-label': 'ค้นหาสินค้า', value: term, onchange: () => guard(() => start(find.value)) });
  const add = (p) => { const l = cart.find((x) => x.id === p.id); if (l) l.quantity = Math.min(999, l.quantity + 1); else cart.push({ ...p, quantity: 1 }); keep(); cartView(d.products, side); toast('ใส่ตะกร้าแล้ว'); };
  root.replaceChildren(h('nav', { class: 'top' }, h('b', {}, d.shop)), h('main', { class: 'pos pos-page' }, h('section', {}, find,
    h('div', { class: 'pos-grid' }, d.products.length ? d.products.map((p) => h('article', { class: 'pos-item' }, h('b', {}, p.name), p.description ? h('p', { class: 'muted' }, p.description) : null, h('span', {}, `${fmtMoney(p.price)} บาท/${p.unit}`),
      h('button', { class: 'btn', disabled: !p.available, onclick: () => add(p) }, p.available ? 'ใส่ตะกร้า' : 'สินค้าหมด'))) : h('p', { class: 'muted' }, 'ไม่พบสินค้า'))), side));
  cartView(d.products, side);
}
start().catch((e) => root.replaceChildren(h('p', { class: 'empty' }, e.message)));
