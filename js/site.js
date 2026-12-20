{
const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];

/* header: stuck state, progress, menu, active link */
const hdr = $('#hdr'), prog = $('#prog');
const onScroll = () => {
  hdr.classList.toggle('stuck', scrollY > 8);
  const h = document.documentElement.scrollHeight - innerHeight;
  prog.style.transform = 'scaleX(' + (h > 0 ? scrollY / h : 0) + ')';
};
addEventListener('scroll', onScroll, {passive:true}); onScroll();
$('#menu').addEventListener('click', e => {
  const open = $('#nav').classList.toggle('open');
  e.currentTarget.setAttribute('aria-expanded', String(open));
});
$$('#nav a').forEach(a => a.addEventListener('click', () => { $('#nav').classList.remove('open'); $('#menu').setAttribute('aria-expanded','false'); }));

const navLinks = $$('#nav a'), secs = navLinks.map(a => document.querySelector(a.getAttribute('href')));
const navObs = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) navLinks.forEach((a, i) => a.classList.toggle('on', secs[i] === e.target)); }), {rootMargin:'-40% 0px -55% 0px'});
secs.forEach(x => x && navObs.observe(x));

/* email built in script */
{
  const u = ['eslam','alaa','zaki'].join('.'), d = 'gmail' + '.' + 'com', addr = u + '@' + d;
  const li = $('#mail'); li.textContent = '';
  const a = document.createElement('a'); a.href = 'mailto:' + addr; a.textContent = addr; li.append(a);
}

/* in-view animations */
const seen = new IntersectionObserver(es => es.forEach(e => {
  if (e.isIntersecting) { e.target.classList.add('in'); e.target.querySelectorAll('.k,.draw').forEach(x => x.classList.add('in')); e.target.dispatchEvent(new Event('enter')); seen.unobserve(e.target); }
}), {threshold:.3});
$$('.anim').forEach(el => seen.observe(el));

/* stage rail */
const links = $$('#rail a'), stages = $$('.stage');
const stageObs = new IntersectionObserver(es => es.forEach(e => {
  if (!e.isIntersecting) return;
  const i = stages.indexOf(e.target);
  links.forEach((a, j) => { a.classList.toggle('on', j === i); a.classList.toggle('done', j < i); });
  const on = links[i]; if (on) on.parentNode.scrollTo({left:on.offsetLeft - 20, behavior: reduce ? 'auto' : 'smooth'});
}), {rootMargin:'-45% 0px -50% 0px'});
stages.forEach(s => stageObs.observe(s));

/* hero lineage */
const svg = $('#lin'), NS = 'http://www.w3.org/2000/svg';
const T = [
  {id:'r', x:12, y:16, w:196, name:'pos.receipts', d:'One row per checkout', cols:['receipt_id','store_id','cust_id','sold_at'], lane:0},
  {id:'l', x:12, y:160, w:196, name:'pos.receipt_lines', d:'Items sold on a receipt', cols:['line_id','receipt_id','sku','amount'], lane:0},
  {id:'c', x:12, y:304, w:196, name:'pos.customers', d:'Loyalty members', cols:['cust_id','full_name','email','national_id'], lane:0},
  {id:'sr', x:252, y:36, w:156, name:'stg_receipts', cols:[], lane:1},
  {id:'sl', x:252, y:180, w:156, name:'stg_receipt_lines', cols:[], lane:1},
  {id:'sc', x:252, y:324, w:156, name:'stg_customers', cols:[], lane:1},
  {id:'dd', x:448, y:16, w:164, name:'dim_date', cols:[], lane:2},
  {id:'ds', x:448, y:86, w:164, name:'dim_store', cols:[], lane:2},
  {id:'fs', x:448, y:158, w:164, name:'fact_sales', cols:['date_key','store_key','customer_key','net_amount'], lane:2},
  {id:'dc', x:448, y:324, w:164, name:'dim_customer', cols:['customer_key','segment'], lane:2},
  {id:'md', x:652, y:96, w:156, name:'mart_daily_sales', cols:['date_key','net_sales'], lane:3},
  {id:'mc', x:652, y:262, w:156, name:'mart_cust_value', cols:['customer_key','visits'], lane:3}
];
const el = (tag, attrs, parent) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); if (parent) parent.append(n); return n; };
const txt = (s, attrs, parent) => { const n = el('text', attrs, parent); n.textContent = s; return n; };
[['Sources',12],['Staging',252],['Core',448],['Mart',652]].forEach(([s,x]) => txt(s, {class:'lane', x, y:10}, svg));
const lines = el('g', {}, svg), nodes = el('g', {}, svg), over = el('g', {}, svg);
const box = {};
T.forEach(t => {
  const hasD = !!t.d || t.lane >= 1, h = 30 + (hasD ? 22 : 0) + t.cols.length * 19 + (t.cols.length ? 8 : 0);
  const g = el('g', {class:'nd k up', id:'n-' + t.id}, nodes);
  el('rect', {class:'b', x:t.x, y:t.y, width:t.w, height:h, rx:9}, g);
  el('rect', {class:'h', x:t.x + 1, y:t.y + 1, width:t.w - 2, height:28, rx:8}, g);
  txt(t.name, {class:'t', x:t.x + 12, y:t.y + 19}, g);
  if (t.d) txt(t.d, {class:'d k', id:'d-' + t.id, x:t.x + 12, y:t.y + 44}, g);
  t.cols.forEach((c, i) => txt(c, {class:'c', x:t.x + 12, y:t.y + 30 + (hasD ? 22 : 0) + 17 + i * 19}, g));
  box[t.id] = {x:t.x, y:t.y, w:t.w, h, rowY: i => t.y + 30 + (hasD ? 22 : 0) + 13 + i * 19};
  if (t.lane >= 1) { const tg = el('g', {class:'tag ' + (t.lane === 1 ? 'gen' : 'ai')}, g); const w = t.lane === 1 ? 118 : 62; el('rect', {x:t.x + 10, y:t.y + 34, width:w, height:17}, tg); txt(t.lane === 1 ? 'generated by DAWAM' : '✦ AI draft', {x:t.x + 16, y:t.y + 46}, tg); }
});
const link = (a, b, cls, id) => {
  const A = box[a], B = box[b], x1 = A.x + A.w, y1 = A.y + 15, x2 = B.x, y2 = B.y + 15, mx = (x1 + x2) / 2;
  return el('path', {class:'ln k ' + cls, id, d:`M${x1} ${y1} C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`}, lines);
};
const L1 = [['r','sr'],['l','sl'],['c','sc']].map(([a,b], i) => link(a, b, 'flow', 'l1' + i));
const L2 = [['sr','fs'],['sl','fs'],['sr','ds'],['sr','dd'],['sc','dc']].map(([a,b], i) => link(a, b, '', 'l2' + i));
const L3 = [['fs','md'],['fs','mc'],['dc','mc'],['dd','md']].map(([a,b], i) => link(a, b, '', 'l3' + i));
/* inferred FK between receipt_lines.receipt_id and receipts.receipt_id */
const ry1 = box.r.rowY(0), ry2 = box.l.rowY(1);
const fk = el('path', {class:'fk draw', style:'--l:200', d:`M208 ${ry1} C234 ${ry1} 234 ${ry2} 208 ${ry2}`}, over);
const fkTag = el('g', {class:'tag fkb k', id:'fkt'}, over); el('rect', {x:200, y:(ry1 + ry2) / 2 - 9, width:46, height:18}, fkTag); txt('FK ✦', {x:207, y:(ry1 + ry2) / 2 + 4}, fkTag);
const pii = [2, 3].map(i => { const g = el('g', {class:'tag pii k'}, over); el('rect', {x:box.c.x + box.c.w - 44, y:box.c.rowY(i) - 9, width:34, height:17}, g); txt('PII', {x:box.c.x + box.c.w - 36, y:box.c.rowY(i) + 3}, g); return g; });

const items = $$('#ast li');
const say = i => items.forEach((li, j) => { li.classList.toggle('done', j < i); li.classList.toggle('now', j === i); });
const on = (list, v = true) => list.forEach(n => n && n.classList.toggle('in', v));
const S = id => document.getElementById(id);
const steps = [
  () => { say(0); on(['r','l','c'].map(i => S('n-' + i))); },
  () => { say(1); on(['r','l','c'].map(i => S('d-' + i))); },
  () => { say(2); on([fk, S('fkt')]); },
  () => { say(3); on(pii); },
  () => { say(4); },
  () => { say(5); on(['sr','sl','sc'].map(i => S('n-' + i))); on(L1); },
  () => { say(6); on(['dd','ds','fs','dc'].map(i => S('n-' + i))); on(L2); },
  () => { say(7); on(['md','mc'].map(i => S('n-' + i))); on(L3); },
  () => { say(8); [...L2, ...L3].forEach(l => l.classList.add('flow')); },
  () => { say(9); on([S('hcheck'), S('hrev')]); },
  () => { say(10); },
  () => { say(11); on([S('prop')]); }
];
const all = () => { [...L2, ...L3].forEach(l => l.classList.remove('flow')); return [...svg.querySelectorAll('.k,.draw'), S('hcheck'), S('hrev'), S('prop')]; };
let si = 0, timer;
const run = () => { steps[si](); si++; if (si < steps.length) timer = setTimeout(run, 1300); else timer = setTimeout(() => { on(all(), false); say(-1); $('#revst').textContent = ''; si = 0; timer = setTimeout(run, 900); }, 5200); };
steps.forEach(f => f());
if (!reduce) {
  let first = true;
  const heroObs = new IntersectionObserver(es => es.forEach(e => { clearTimeout(timer); if (e.isIntersecting) { if (first) { on(all(), false); say(-1); first = false; } si = 0; timer = setTimeout(run, 300); } }), {threshold:.2});
  heroObs.observe(svg);
}

$('#revbtn').addEventListener('click', () => { $('#revst').textContent = 'Each one waits in its Suggested tab for you to accept or reject, row by row.'; });

$('#chy').addEventListener('click', () => { $('#chst').textContent = 'Accepted: the rename carries through Staging, Core, Mart and the KPI formula, and is recorded in Activity.'; $$('.imp').forEach(r => r.style.background = 'var(--prisub)'); });
$('#chn').addEventListener('click', () => { $('#chst').textContent = 'Rejected: the design stays as it is.'; $$('.imp').forEach(r => r.style.background = ''); });

/* chat answer streaming */
const ANS = 'Refunds are in <span class="mono">pos.returns</span>. Each return points to <span class="mono">receipt_lines.line_id</span>, so it joins sales at line level. I suggest a <span class="mono">fact_returns</span> with the same grain as <span class="mono">fact_sales</span>.';
const ans = $('#ans');
const stream = () => {
  const words = ANS.split(' '); let i = 0; ans.innerHTML = '';
  if (reduce) { ans.innerHTML = ANS; return; }
  const tick = () => { i++; ans.innerHTML = words.slice(0, i).join(' ') + (i < words.length ? ' <span class="caret"></span>' : ''); if (i < words.length) setTimeout(tick, 55); };
  tick();
};
ans.innerHTML = ANS;
$('#chatc').addEventListener('enter', stream);

/* descriptions typing */
const descs = $$('#desc em');
descs.forEach(e => e.textContent = e.dataset.t);
$('#desc').closest('.anim').addEventListener('enter', () => {
  if (reduce) return;
  descs.forEach(e => e.textContent = '');
  let k = 0;
  const typeOne = () => {
    const e = descs[k]; if (!e) return; const full = e.dataset.t; let n = 0; e.classList.add('ty-cur');
    const t = () => { n++; e.textContent = full.slice(0, n); if (n < full.length) setTimeout(t, 28); else { e.classList.remove('ty-cur'); k++; setTimeout(typeOne, 250); } };
    t();
  };
  typeOne();
});

/* star schema assemble */
const starCell = $('#st1').closest('.anim');
['st1','st2','st3','st4'].forEach(id => S(id).classList.add('in'));
starCell.addEventListener('enter', () => {
  if (reduce) return;
  const ids = ['st1','st2','st3','st4'];
  ids.forEach(id => S(id).classList.remove('in'));
  ids.forEach((id, i) => setTimeout(() => S(id).classList.add('in'), 300 + i * 380));
});

/* DDL typing with dialect switch */
const DDL = {
  PostgreSQL: '<span class="kw">CREATE TABLE IF NOT EXISTS</span> core.fact_sales (\n  date_key     <span class="ty">integer</span> NOT NULL,\n  store_key    <span class="ty">integer</span> NOT NULL,\n  customer_key <span class="ty">bigint</span>  NOT NULL,\n  qty          <span class="ty">integer</span>,\n  net_amount   <span class="ty">numeric(18,2)</span>\n);',
  'SQL Server': '<span class="kw">IF OBJECT_ID</span>(\'core.fact_sales\') <span class="kw">IS NULL</span>\n<span class="kw">CREATE TABLE</span> core.fact_sales (\n  date_key     <span class="ty">int</span> NOT NULL,\n  store_key    <span class="ty">int</span> NOT NULL,\n  customer_key <span class="ty">bigint</span> NOT NULL,\n  net_amount   <span class="ty">decimal(18,2)</span>\n);',
  Snowflake: '<span class="kw">CREATE TABLE IF NOT EXISTS</span> core.fact_sales (\n  date_key     <span class="ty">NUMBER(10)</span> NOT NULL,\n  store_key    <span class="ty">NUMBER(10)</span> NOT NULL,\n  customer_key <span class="ty">NUMBER(19)</span> NOT NULL,\n  net_amount   <span class="ty">NUMBER(18,2)</span>\n);',
  BigQuery: '<span class="kw">CREATE TABLE IF NOT EXISTS</span> core.fact_sales (\n  date_key     <span class="ty">INT64</span> NOT NULL,\n  store_key    <span class="ty">INT64</span> NOT NULL,\n  customer_key <span class="ty">INT64</span> NOT NULL,\n  net_amount   <span class="ty">NUMERIC</span>\n);',
  Oracle: '<span class="kw">CREATE TABLE</span> core.fact_sales (\n  date_key     <span class="ty">NUMBER(10)</span> NOT NULL,\n  store_key    <span class="ty">NUMBER(10)</span> NOT NULL,\n  customer_key <span class="ty">NUMBER(19)</span> NOT NULL,\n  net_amount   <span class="ty">NUMBER(18,2)</span>\n);'
};
const pre = $('#ddl'); let typing;
const showDDL = (k, animate) => {
  clearTimeout(typing);
  const html = DDL[k];
  if (!animate || reduce) { pre.innerHTML = html; return; }
  /* type character by character over the plain text while keeping markup */
  const tmp = document.createElement('div'); tmp.innerHTML = html; const total = tmp.textContent.length; let n = 0;
  const cut = len => { let left = len, out = ''; const walk = node => { for (const c of node.childNodes) { if (left <= 0) return; if (c.nodeType === 3) { const s = c.textContent.slice(0, left); left -= s.length; out += s.replace(/&/g,'&amp;').replace(/</g,'&lt;'); } else { const inner = (() => { const save = out; out = ''; walk(c); const r = out; out = save; return r; })(); out += '<span class="' + c.className + '">' + inner + '</span>'; } } }; walk(tmp); return out; };
  const step = () => { n = Math.min(total, n + 3); pre.innerHTML = cut(n) + (n < total ? '<span class="caret"></span>' : ''); if (n < total) typing = setTimeout(step, 18); };
  step();
};
showDDL('PostgreSQL', false);
$$('#dial span').forEach(s => {
  const pick = () => { $$('#dial span').forEach(x => x.classList.toggle('on', x === s)); showDDL(s.textContent, true); };
  s.addEventListener('click', pick);
  s.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
});
$('#ddlv').addEventListener('enter', () => showDDL('PostgreSQL', true));

/* demo video */
/* contact form: posts to a Google Apps Script web app set in data-endpoint */
{
  const f = $('#cform'), sent = $('#sent'), btn = $('#fsend');
  const u = ['eslam','alaa','zaki'].join('.'), addr = u + '@' + 'gmail' + '.' + 'com';
  const m2 = $('#mail2'); const a2 = document.createElement('a'); a2.href = 'mailto:' + addr; a2.innerHTML = m2.innerHTML + '<span>' + addr + '</span>'; m2.replaceWith(a2);
  const checks = {name: v => v.trim() ? '' : 'Enter your name.', email: v => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v.trim()) ? '' : 'Enter a valid email.', message: v => v.trim().length >= 10 ? '' : 'Write at least 10 characters.'};
  const check = el => { const e = checks[el.name](el.value), fld = el.closest('.fld'); fld.classList.toggle('bad', !!e); fld.querySelector('.err').textContent = e; return !e; };
  Object.keys(checks).forEach(n => f.elements[n].addEventListener('blur', e => check(e.target)));
  f.addEventListener('submit', async e => {
    e.preventDefault();
    const ok = Object.keys(checks).map(n => check(f.elements[n]));
    if (ok.includes(false)) { f.querySelector('.fld.bad input, .fld.bad textarea').focus(); return; }
    btn.disabled = true; btn.textContent = 'Sending...';
    const data = new URLSearchParams(new FormData(f)); data.append('page', location.href);
    try {
      if (f.elements.website.value) throw 0; /* bot filled the hidden field */
      if (f.dataset.endpoint) await fetch(f.dataset.endpoint, {method: 'POST', mode: 'no-cors', body: data});
      else await new Promise(r => setTimeout(r, 700));
    } catch (_) {}
    sent.classList.add('on'); $('#fagain').focus();
    btn.disabled = false; btn.textContent = 'Send message';
  });
  $('#fagain').addEventListener('click', () => { f.reset(); sent.classList.remove('on'); f.elements.name.focus(); });
}
{
  /* two YouTube videos: the picker swaps the poster; play loads the player in place */
  const box = $('#vbox'), thumb = $('#vthumb'), picks = $$('.vpick button');
  let id = picks[0].dataset.video;
  const reset = () => { const f = box.querySelector('iframe'); if (f) f.remove(); box.classList.remove('on'); };
  picks.forEach(b => b.addEventListener('click', () => {
    picks.forEach(o => { const on = o === b; o.classList.toggle('p', on); o.setAttribute('aria-pressed', on); });
    id = b.dataset.video; thumb.src = b.dataset.thumb; reset();
  }));
  /* links such as #demo-full (README) open the section with that video chosen */
  const pick = { '#demo-overview': 0, '#demo-full': 1 }[location.hash];
  if (pick !== undefined) { picks[pick].click(); $('#demo').scrollIntoView(); }
  $('#play').addEventListener('click', () => {
    const f = document.createElement('iframe');
    f.src = 'https://www.youtube-nocookie.com/embed/' + id + '?autoplay=1&rel=0&cc_load_policy=1&cc_lang_pref=en';
    f.title = 'DAWAM video'; f.allow = 'autoplay; encrypted-media; picture-in-picture; fullscreen'; f.allowFullscreen = true;
    box.append(f); box.classList.add('on');
  });
}

/* deployment options */
const OPTS = [
  {t:'Start DAWAM', n:'Builds the images and starts everything in one step.', c:'docker compose up -d --build', o:'When <code>app</code>, <code>web</code> and <code>edge</code> show healthy in <code>docker compose ps</code>, open <code>http://localhost:8000</code> and sign in as the admin. Add a model provider in Admin &gt; AI, or run without one.'},
  {t:'Start DAWAM with Ollama', n:'Pulls the default chat and embedding models on first start.', c:'docker compose -f deploy/docker-compose.yaml \\\n  --env-file .env up -d --build\n\n# follow the model download\ndocker compose -f deploy/docker-compose.yaml \\\n  --env-file .env logs -f ollama-pull', o:'Open <code>http://localhost:8000</code> and sign in. Add the Ollama provider in Admin &gt; AI &gt; Language models, then give the models their roles. Emails land in the mail catcher at <code>http://127.0.0.1:8025</code>.'},
  {t:'Start DAWAM on the GPU', n:'Add the GPU file to either setup. The first GPU build is large, about 12 GB.', c:'docker compose -f compose.yaml \\\n  -f deploy/docker-compose.gpu.yaml up -d --build\n\n# all-in-one on the GPU\ndocker compose -f deploy/docker-compose.yaml \\\n  -f deploy/docker-compose.gpu.yaml \\\n  --env-file .env up -d --build', o:'Open <code>http://localhost:8000</code> and sign in. Pass the same <code>-f</code> flags to every later command.'},
  {t:'Install the services', n:'You need Python 3.12, Node.js 22.12+, PostgreSQL 16 with pgvector, Redis 6.2+ and nginx.', c:'# Step by step in the deployment guide:\n#   4. Local run without Docker\n#   5. Linux server without Docker (systemd)', o:'nginx serves DAWAM; open the address you configured and sign in as the admin.'}
];
$$('#opts button').forEach(b => b.addEventListener('click', () => {
  $$('#opts button').forEach(x => x.setAttribute('aria-selected', String(x === b)));
  const o = OPTS[+b.dataset.o];
  $('#ist').textContent = o.t; $('#isn').textContent = o.n; $('#isc').textContent = o.c; $('#iso').innerHTML = o.o;
}));

/* copy buttons */
$$('.copy').forEach(b => b.addEventListener('click', async () => {
  const t = b.previousElementSibling.textContent;
  try { await navigator.clipboard.writeText(t); b.textContent = 'Copied'; } catch { b.textContent = 'Select and copy'; }
  setTimeout(() => { b.textContent = 'Copy'; }, 1600);
}));
}
