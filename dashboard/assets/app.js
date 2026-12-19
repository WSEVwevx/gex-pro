const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
// links from outside feeds: web addresses only (a "javascript:" address would run as code when clicked)
const link = u => /^https?:[/][/]/i.test(String(u ?? "").trim()) ? esc(String(u).trim()) : "#";
const num = (x, d=2) => x == null || !isFinite(x) ? "-" : Number(x).toLocaleString("en-US",{minimumFractionDigits:d,maximumFractionDigits:d});
const money = x => x == null || !isFinite(x) ? "-" : (x<0?"-":"+") + "$" + (Math.abs(x)>=1e9 ? num(Math.abs(x)/1e9,2)+"B" : num(Math.abs(x)/1e6,0)+"M");
const signed = (x, d=2) => x == null || !isFinite(x) ? "" : (Math.abs(x) < 0.5 * 10 ** -d ? "" : x > 0 ? "+" : "-") + num(Math.abs(x), d);   // no "-0.00"
// price outside the prior-close band, in band widths (engine spot_sigma, decision 001 C1); "" while inside or unknown
const bandNote = em => em && em.spot_sigma != null && isFinite(em.spot_sigma) && Math.abs(em.spot_sigma) > 1 ? `price ${signed(em.spot_sigma, 1)}σ, outside the band` : "";
// Sandbox tiles (owner, 19 Dec 2026): ?embed=<page>.<card>&m=NQ|ES shows one card of a page alone, in one market.
// A tile never writes this browser's settings: the main window's market, page, theme and card heights stay its own.
const EMBED = (() => { const q = new URLSearchParams(location.search), c = q.get("embed") || "", m = q.get("m");
  return /^[a-z]+\.[a-z0-9-]+$/.test(c) ? {card: c, page: c.split(".")[0], m: m === "NQ" || m === "ES" ? m : null} : null; })();
const store = { get(k, d){ try { return localStorage.getItem(k) ?? d; } catch(e){ return d; } }, set(k, v){ if(EMBED) return; try { localStorage.setItem(k, v); } catch(e){} } };

// Static mode: the hosted copy (python -m gexsys build-site) reads files that a scheduled job rewrites,
// instead of the local service's /api endpoints.
const STATIC = !!window.GEX_STATIC;
const API = STATIC ? {all: "data/all.json", news: "data/news.json", posts: "data/posts.json", indicator: "data/indicator.json", briefings: "data/briefings.json", track: "data/trackrecord.json", trackOcc: "data/trackrecord-occ.json", quotes: "data/quotes.json", positioning: "data/positioning.json", sources: "data/sources.json", pastes: "data/pastes.json", archive: "data/archive.json", studies: "data/studies.json", about: "data/about.json", vixspx: "data/vix-spx.json"}
                   : {all: "/api/all", news: "/api/news", posts: "/api/posts", indicator: "/api/indicator", briefings: "/api/briefings", track: "/api/trackrecord", trackOcc: "/api/trackrecord-occ", quotes: "/api/quotes", positioning: "/api/positioning", sources: "/api/sources", pastes: "/api/pastes", archive: "/api/archive", studies: "/api/studies", about: "/api/about", quant: "/api/quant"};
const pineUrl = m => STATIC ? `data/pine-published${m ? "-" + m : ""}.txt`
                            : `/api/pine/all?which=published${m ? "&market=" + encodeURIComponent(m) : ""}`;
// every data request skips the browser cache; on the hosted copy a unique query also skips GitHub's
// 10-minute CDN cache, so opening the page always gets the newest build
const fetchOwn = url => fetch(STATIC ? url + (url.includes("?") ? "&" : "?") + "t=" + Date.now() : url, {cache: "no-store"});
// a tile asks the Sandbox page that holds it (window.__intraq, same site only), which answers every tile from one request
const TILE = (() => { if(!EMBED) return null; try { const h = window.parent !== window && window.parent.__intraq; return h && h.v === 1 ? h : null; } catch(e){ return null; } })();
const asResponse = o => new Response(o.status === 204 || o.status === 304 ? null : o.text, {status: o.status, headers: {"content-type": o.type}});
const fetchFresh = url => TILE ? TILE.fetch(url, true).then(asResponse) : fetchOwn(url);
const fetchBuild = url => TILE ? TILE.fetch(url, false).then(asResponse) : fetch(url);
// a tile's timers (data pulls, the clock, the page's own refresh) skip their turn while the Sandbox is not on screen:
// its frames stay, so going back is instant, and it catches up then (tileWake)
if(TILE){ const every = window.setInterval; window.setInterval = (f, ms, ...a) => every(() => { if(!TILE.shown || TILE.shown()) f(...a); }, ms); }
// a failure says what failed, what is still on screen, and that the page is retrying
const lastGood = () => data && data.now ? new Date(data.now).toLocaleTimeString("en-US", {timeZone: "America/New_York", hour: "numeric", minute: "2-digit"}) : null;
const offline = () => (STATIC ? "Can't reach the data file. " : "Can't reach the INTRAQ service on this PC (is INTRAQ still running?). ")
  + (lastGood() ? `Showing the ${lastGood()} ET numbers. ` : "Nothing to show yet. ") + "Retrying by itself.";
const stateHtml = (kind, title, text) => `<div class="state ${kind}"><i></i><div><b>${esc(title)}</b>${esc(text)}</div></div>`;

if (location.protocol === "file:" && !STATIC) {
  document.body.innerHTML = `<div class="wrap"><div class="banner bad fatal">
  This page only works while the INTRAQ service is running.<br>1. Double-click <b>START.bat</b> in your Options Indicator folder.<br>
  2. Your browser opens <b>http://127.0.0.1:8765</b> automatically.</div></div>`;
  throw new Error("opened as file");
}

let data = null, market = (EMBED && EMBED.m) || store.get("gex.market", "NQ");

// ---------- loading without jumps: each card keeps the height it had last time on this screen width, so the data
// arriving moves nothing below it. Heights are remembered per card (and per market on the market pages).
const HKEY = "gex.h." + Math.round(innerWidth / 40);
let cardH = {};
try { cardH = JSON.parse(store.get(HKEY, "{}")) || {}; } catch(e) {}
const PER_MARKET = ["levelsView", "ladderView", "heatmapView", "cockpitView", "screenerView", "biasView"];
const cardKey = c => { if(c.hasAttribute("data-reserve")) return c.id; const v = c.closest("[id$=View]"); return v ? v.id + ":" + (c.dataset.ci ?? [...v.querySelectorAll(".card")].indexOf(c)) + (PER_MARKET.includes(v.id) ? ":" + market : "") : null; };
// a first visit has no heights of its own yet: it reserves the usual ones (measured on the live site at 1366 and
// 375 px wide, every page re-measured 2026-11-20 after the redesign, NQ, folds closed), by page and card order. They are replaced by this device's real heights after one draw.
const DEFAULT_H = {wide: {sandboxView:[60],levelsView:[207,434,102,577,571,373,373,124,124,124,1228],ladderView:[184,797,220,328,312],heatmapView:[648],cockpitView:[328,0,640,640,640,140,394,300,149],screenerView:[291,370,97,679],biasView:[200,633,220,223,238],trackView:[259,578,635,297,272,1661,279,300,266,370,365,365,320],backtestView:[255,260,528,536,291,165,301,803,520],briefingsView:[448,292,0,0],newsView:[800,988],indicatorView:[217,217,217,67,369],libraryView:[155,628,1371],glossaryView:[5493],healthView:[1515,200,224],settingsView:[150,110,110],quantView:[187,267,373,403,540,250,353,289,351]},
  narrow: {sandboxView:[60],levelsView:[186,514,94,894,618,365,365,81,116,109,1757],ladderView:[184,892,193,320,272],heatmapView:[879],cockpitView:[423,0,450,640,420,160,420,300,235],screenerView:[304,389,146,754],biasView:[332,731,393,250,368],trackView:[446,891,823,334,291,2528,440,420,420,637,384,407,359],backtestView:[510,252,566,718,385,275,312,834,600],briefingsView:[1029,303,0,0],newsView:[936,718],indicatorView:[252,251,254,95,980],libraryView:[317,1066,1726],glossaryView:[13616],healthView:[2870,303,333],settingsView:[330,110,146],quantView:[313,396,356,378,701,330,382,406,563]}};
// each card's place in the page as written: the key for its height even after the Levels order moves it
document.querySelectorAll("[id$=View]").forEach(v => v.querySelectorAll(".card").forEach((c, i) => { c.dataset.ci = i; }));
function reserve(){
  if(EMBED) return;
  const usual = DEFAULT_H[innerWidth < 700 ? "narrow" : "wide"];
  document.querySelectorAll("[id$=View] .card, [data-reserve]").forEach(c => {      // [data-reserve]: the banner keeps its last height
    const v = c.closest("[id$=View]"), h = cardH[cardKey(c)] || (v ? (usual[v.id] || [])[c.dataset.ci] : 0);
    c.style.minHeight = h ? h + "px" : "";
  });
}
reserve();
document.body.classList.add("first");                       // cards fade in once, on the first paint only
setTimeout(() => document.body.classList.remove("first"), 600);
let settleT = 0;
// a page's own loads in flight: its cards keep their reserved heights until the data lands, then are measured (a slow
// Track record load released them at 0.9 s and the page collapsed and regrew, sweep 7 Dec 2026)
const loading = {};
function pageLoad(p, ...loads){
  loading[p] = (loading[p] || 0) + 1;
  Promise.allSettled(loads).then(() => { loading[p]--; if(page === p) settle(); });
}
function settle(){                                           // after a page has drawn: remember its cards' real heights
  clearTimeout(settleT);
  settleT = setTimeout(() => {
    const v = document.querySelector("[id$=View]:not([hidden])");
    if(!v || loading[page]) return;
    // the page bar is two rows high on Levels once its chips fill in: its height is kept for Levels only
    [...v.querySelectorAll(".card"), ...[...document.querySelectorAll("[data-reserve]")].filter(e => e.offsetParent && (e.id !== "pagebar" || page === "levels"))].forEach(c => {
      if([...c.querySelectorAll(".skeleton")].some(k => k.offsetParent)) return;     // still loading: keep the reservation
      c.style.minHeight = "";
      cardH[cardKey(c)] = Math.round(c.getBoundingClientRect().height);
    });
    store.set(HKEY, JSON.stringify(cardH));
  }, 900);
}

// ---------- motion (durations and curves: the tokens at the top of terminal.css). A number that changed counts to its
// new value; a level that really moved is marked for a few seconds. Nothing runs on the first paint, in a background
// tab, or for people who ask for reduced motion.
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const seenNum = new Map();
const numIn = t => { const m = /-?[\d,]+(?:\.\d+)?/.exec(t); return m ? {m, v: parseFloat(m[0].replace(/,/g, ""))} : null; };
function countTo(node, from, to, text){
  const hit = numIn(text), dec = (hit.m[0].split(".")[1] || "").length, t0 = performance.now(), ms = 280;
  const step = now => {
    const u = Math.min(1, (now - t0) / ms), e = 1 - (1 - u) * (1 - u);
    const v = (from + (to - from) * e).toLocaleString("en-US", {minimumFractionDigits: dec, maximumFractionDigits: dec});
    if(!node.isConnected) return;
    node.nodeValue = u < 1 ? text.slice(0, hit.m.index) + v + text.slice(hit.m.index + hit.m[0].length) : text;
    if(u < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}
function showChanges(){
  const v = document.querySelector("[id$=View]:not([hidden])");
  if(!v) return;
  const calm = REDUCED || document.hidden;
  v.querySelectorAll(".big, #ladder .row .p").forEach((el, i) => {
    const node = [...el.childNodes].find(n => n.nodeType === 3 && numIn(n.nodeValue));
    if(!node) return;
    const row = el.closest(".row"), name = row ? (row.querySelector(".name") || {}).firstChild : null;
    const key = v.id + "|" + market + "|" + (row && name ? "lv:" + name.nodeValue.trim() : (el.closest("[id]") || {}).id + ":" + i);
    const text = node.nodeValue, now = numIn(text).v, was = seenNum.get(key);
    seenNum.set(key, now);
    if(was == null || was === now || calm) return;
    countTo(node, was, now, text);
    // a level row: a strike level moved if its price changed at all; zero gamma once it has moved 0.1% (the replay's rule)
    if(row && (!/zero gamma/i.test(name.nodeValue) || Math.abs(now - was) >= 0.001 * Math.abs(was))){
      row.classList.add("moved");
      const d = document.createElement("span");
      d.className = "delta"; d.textContent = (now > was ? "▲ +" : "▼ ") + (now - was).toLocaleString("en-US", {maximumFractionDigits: 2});
      el.parentNode.appendChild(d);
      setTimeout(() => { d.remove(); row.classList.remove("moved"); }, 6000);
    }
  });
}
// One view at a time ("show only"). The old on/off toggles could hide the key levels by accident.
try { localStorage.removeItem("gex.groups"); } catch(e) {}
let view = store.get("gex.view", "all");
let showTable = false;

const GROUPS = [["key","Key levels"],["odte","0DTE"],["flow","Volume & OI"],["mp","Max pain"],["range","Expected move"]];
const VIEWS = [["all","All"], ...GROUPS];
const KIND_COLOR = {ag:"var(--ag)", zg:"var(--zg)", call:"var(--pos)", put:"var(--neg)", vol:"var(--vol)", oi:"var(--oi)", mp:"var(--mp)", em:"var(--em)"};

function toast(msg){ const t=$("toast"); t.textContent=msg; t.classList.add("show"); clearTimeout(t._h); t._h=setTimeout(()=>t.classList.remove("show"),3800); }
// clipboard, else the old copy command, else a box with the text selected (long code never goes through prompt())
async function copyText(text, done){
  try { await navigator.clipboard.writeText(text); toast(done); return; } catch(e) {}
  const ta = $("copyText"); ta.value = text; dlgShow("copyBox", true); ta.focus(); ta.select(); ta.scrollTop = 0;
  try { if(document.execCommand("copy")){ dlgShow("copyBox", false); toast(done); } } catch(e) {}
}
$("copyClose").onclick = () => dlgShow("copyBox", false);
$("copyBox").onclick = e => { if(e.target === $("copyBox")) dlgShow("copyBox", false); };
// ---------- 9:30 AM pastes (Backtesting page): each past session's paste as it stood at the open, for backtesting
let pastes = null, pasteWeeks = [];
async function loadPastes(){
  try { const j = await (await fetchFresh(API.pastes)).json(); pastes = j.pastes || []; pasteWeeks = j.weeks || []; renderWeeks(); }
  catch(e){ if(!pastes){ $("pastesList").innerHTML = `<div class="expl">${esc(offline())}</div>`; return; } }
  const days = [...new Set(pastes.map(p => p.session))].sort().reverse();
  const get = (d, m) => (pastes.find(p => p.session === d && p.market === m) || {}).paste;
  $("pastesSub").textContent = days.length ? `${days.length} session${days.length === 1 ? "" : "s"}` : "";
  if(!days.length){ $("pastesList").innerHTML = `<div class="expl">The first one is saved at the next 9:30 AM open.</div>`; return; }
  const btn = (d, which, label) => `<button class="linkbtn" data-d="${esc(d)}" data-w="${which}">${label}</button>`;
  $("pastesList").innerHTML = `<table class="trk-table paste-table"><tr><th>Session</th><th>NQ</th><th>ES</th><th>Both</th></tr>${days.map(d => `<tr>
    <td>${esc(new Date(d + "T12:00:00Z").toLocaleDateString("en-US", {weekday: "short", month: "short", day: "numeric", ...(d.slice(0, 4) === String(new Date().getFullYear()) ? {} : {year: "numeric"}), timeZone: "UTC"}))}</td>
    <td>${get(d, "NQ") ? btn(d, "NQ", "Copy") : `<span class="dim">-</span>`}</td><td>${get(d, "ES") ? btn(d, "ES", "Copy") : `<span class="dim">-</span>`}</td>
    <td>${get(d, "NQ") && get(d, "ES") ? btn(d, "both", "Copy") : `<span class="dim">-</span>`}</td></tr>`).join("")}</table>`;
  $("pastesList").querySelectorAll("button[data-d]").forEach(b => b.onclick = () => {
    const d = b.dataset.d, w = b.dataset.w, when = new Date(d + "T12:00:00Z").toLocaleDateString("en-US", {month: "short", day: "numeric", timeZone: "UTC"});
    const text = w === "both" ? [get(d, "NQ"), get(d, "ES")].join("|") : get(d, w);     // one paste for both charts, like the scheduled one
    copyText(text, `Copied the ${w === "both" ? "NQ + ES" : w} levels from the ${when} 9:30 AM open. Paste them into Levels payload.`);
  });
}
function renderWeeks(){
  const wks = [...new Set(pasteWeeks.map(w => w.week))];          // newest first
  const get = (wk, m) => pasteWeeks.find(w => w.week === wk && w.market === m);
  const thisMon = (() => { const t = new Date(new Date().toLocaleString("en-US", ET)); t.setDate(t.getDate() - ((t.getDay() + 6) % 7));
    return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, "0")}-${String(t.getDate()).padStart(2, "0")}`; })();
  const label = wk => wk === thisMon ? "This week" : "Week of " + new Date(wk + "T12:00:00Z").toLocaleDateString("en-US", {month: "short", day: "numeric", timeZone: "UTC"});
  $("weeksSub").textContent = wks.length ? `${wks.length} week${wks.length === 1 ? "" : "s"}` : "";
  if(!wks.length){ $("weeksList").innerHTML = `<div class="expl">The first week appears after the next 9:30 AM open.</div>`; return; }
  const btn = (wk, which, txt) => `<button class="linkbtn" data-wk="${esc(wk)}" data-w="${which}">${txt}</button>`;
  $("weeksList").innerHTML = `<table class="trk-table paste-table"><tr><th>Week</th><th>Days</th><th>NQ</th><th>ES</th><th>Both</th></tr>${wks.map(wk => { const n = get(wk, "NQ"), e = get(wk, "ES");
    return `<tr><td>${esc(label(wk))}</td><td class="m">${Math.max((n || {}).days || 0, (e || {}).days || 0)}</td><td>${n ? btn(wk, "NQ", "Copy") : `<span class="dim">-</span>`}</td>
      <td>${e ? btn(wk, "ES", "Copy") : `<span class="dim">-</span>`}</td><td>${n && e ? btn(wk, "both", "Copy") : `<span class="dim">-</span>`}</td></tr>`; }).join("")}</table>`;
  $("weeksList").querySelectorAll("button[data-wk]").forEach(b => b.onclick = () => {
    const wk = b.dataset.wk, w = b.dataset.w, text = w === "both" ? [get(wk, "NQ").paste, get(wk, "ES").paste].join("|") : get(wk, w).paste;
    copyText(text, `Copied ${label(wk).toLowerCase()}'s ${w === "both" ? "NQ + ES" : w} levels. Paste them into Levels payload, then scroll through the week.`);
  });
}
function showPastes(){ setPage("backtest"); }
$("indPastesJump").onclick = showPastes;
async function copyFrom(url, what){
  let text;
  try { text = (await (await fetchFresh(url)).text()).trim(); } catch(e){ toast(offline()); return; }
  if(!text){ toast("Nothing to copy yet - the first scheduled update hasn't happened."); return; }
  await copyText(text, `Copied ${what}. In TradingView: indicator settings > Levels payload > Ctrl+A, Ctrl+V > OK.`);
}
$("copyAll").onclick = () => copyFrom(pineUrl(""), "the scheduled update for NQ and ES");
// the phone's bottom bar: pages, search (the command bar over the top bar) and the paste
document.querySelectorAll("#botbar [data-p]").forEach(b => b.onclick = () => setPage(b.dataset.p));
$("bbCopy").onclick = () => $("copyAll").click();
$("bbSearch").onclick = () => { document.body.classList.add("cmd-open"); $("cmd").focus(); };
$("cmd").addEventListener("blur", () => setTimeout(() => document.body.classList.remove("cmd-open"), 150));
// a sideways swipe on the price (only there: never a table or the page row) switches NQ and ES; the buttons stay
(() => { let x0 = null, y0 = 0;
  $("lvHead").addEventListener("touchstart", e => { const t = e.touches[0]; x0 = t.clientX; y0 = t.clientY; }, {passive: true});
  $("lvHead").addEventListener("touchend", e => { if(x0 == null) return; const t = e.changedTouches[0], dx = t.clientX - x0, dy = t.clientY - y0; x0 = null;
    if(Math.abs(dx) >= 60 && Math.abs(dx) > 2 * Math.abs(dy)) setMarket(market === "NQ" ? "ES" : "NQ"); }, {passive: true});
})();
$("tableToggle").onclick = () => { showTable = !showTable; render(); };

// ---------- pages: Levels | News
let page = "cockpit";                                  // always open on the Cockpit (owner, 9 Dec 2026)
try { localStorage.removeItem("gex.page"); } catch(e) {}
let impactF = store.get("gex.impact", "med");       // high | med | all
let curF = store.get("gex.cur", "USD");             // USD | all
let news = null;
const VIEW_IDS = ["levels", "ladder", "heatmap", "cockpit", "screener", "bias", "track", "backtest", "quant", "briefings", "news", "indicator", "library", "glossary", "health", "settings", "sandbox"];
// the backup chain is OCC open interest only: no traded volume, so the volume figures say why they are missing
const NO_VOLUME = "unavailable: OCC open interest has no volume";
function setPage(p){
  if(EMBED && p !== EMBED.page){ if(TILE) TILE.open(p, EMBED.m); return; }      // a tile's link to a page opens it in the main window
  if(!VIEW_IDS.includes(p)) p = "levels";
  if(p !== page){ const ar = document.querySelector(".area"); if(ar) ar.scrollTop = 0; window.scrollTo(0, 0); }   // a new page opens at its top
  document.querySelectorAll("#pages button[data-p]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.p === p)));
  const tab = document.querySelector(`#pages button[data-p="${p}"]`), row = $("pages");   // on a phone the page row scrolls: keep the open page in view
  if(tab && row.scrollWidth > row.clientWidth) row.scrollLeft = Math.max(0, tab.offsetLeft - (row.clientWidth - tab.offsetWidth) / 2);
  const arriving = p !== page || $(p + "View").hidden;
  VIEW_IDS.forEach(v => { $(v + "View").hidden = v !== p; });
  if(arriving){ const vw = $(p + "View"); vw.classList.remove("view-enter"); void vw.offsetWidth; vw.classList.add("view-enter"); }
  page = p;
  if(p !== "levels") $("pagebar").style.minHeight = "";       // its reserved height is Levels' (settle)
  settle();
  $("pageTitle").textContent = (PAGES.find(x => x[0] === p) || ["", "Levels"])[1];
  $("tabs").hidden = $("status").hidden = NO_MARKET_PAGES.includes(p);
  $("density").hidden = $("phaseLab").hidden = p !== "levels";
  document.querySelectorAll("#botbar [data-p]").forEach(b => b.dataset.p === p ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  $("explain").classList.contains("open") && openExplain(PAGE_HELP[p] || "regime");
  if(p === "briefings") loadBriefings();
  if(p === "news") renderNews();
  if(p === "indicator") loadIndicator();
  if(p === "backtest") pageLoad(p, loadPastes(), loadArchive(), loadStudies(), ...(STATIC ? [loadVix()] : []));
  if(p === "library") renderLibrary();
  if(p === "glossary") renderGlossary();
  if(p === "track") pageLoad(p, loadTrack());
  if(p === "quant") pageLoad(p, loadQuant());
  if(p === "health"){ loadSources(); loadMathCheck(); loadAbout(); }
  if(p === "screener") loadScreener();
  if(p === "heatmap" && window.__hmOpen) window.__hmOpen();
  if(p === "cockpit"){ CKC.reset(); loadCockpit(); }
  if(p === "sandbox") sbxOpen();
  if(!NO_MARKET_PAGES.includes(p) && data) render();
  $("explainTab").title = "Explain this page (X)";
}
document.querySelectorAll("#pages button[data-p]").forEach(b => b.onclick = () => setPage(b.dataset.p));
async function loadNews(){
  try { news = await (await fetchFresh(API.news)).json(); }
  catch(e) { news = news || {events: [], error: offline()}; }
  renderNews(); if(data) render();
}
const ET = {timeZone: "America/New_York"};
const dur = ms => { const m = Math.max(0, Math.round(ms/60000)); return m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m/60)}h ${m%60}m` : `${Math.floor(m/1440)}d ${Math.floor(m%1440/60)}h`; };
const etTime = iso => new Date(iso).toLocaleTimeString("en-US", {...ET, hour:"numeric", minute:"2-digit"});
function newsFilter(e){
  const imp = {high:["High"], med:["High","Medium"], all:["High","Medium","Low","Holiday"]}[impactF] || ["High"];
  return imp.includes(e.impact) && (curF === "all" || e.country === curF);
}
// next high-impact USD event, else the next medium one (some weeks have no high-impact USD events)
// ---------- Trump posts (Truth Social)
let posts = null, postF = store.get("gex.postf", "all");      // all | market
async function loadPosts(){
  try { posts = await (await fetchFresh(API.posts)).json(); }
  catch(e) { posts = posts || {posts: [], error: offline()}; }
  renderPosts();
}
function renderPosts(){
  $("postF").innerHTML = [["all","All"],["market","Market-related"]].map(([k, t]) => `<button role="tab" aria-selected="${postF === k}" data-k="${k}">${t}</button>`).join("");
  [...$("postF").children].forEach(b => b.onclick = () => { postF = b.dataset.k; store.set("gex.postf", postF); renderPosts(); });
  if(!posts) return;
  const list = (posts.posts || []).filter(p => postF === "all" || (p.market_words || []).length);
  const when = iso => { const t = new Date(iso); return `${ago(iso)} · ${t.toLocaleString("en-US", {...ET, weekday:"short", hour:"numeric", minute:"2-digit"})} ET`; };
  $("posts").innerHTML = list.map(p => {
    const hot = (p.market_words || []).length > 0;
    const kind = p.kind === "retruth" ? `<span class="chip">ReTruth${p.author ? " of @" + esc(p.author) : ""}</span>` : p.kind === "quote" ? `<span class="chip">Quote</span>` : "";
    const media = (p.media || [])[0];
    const counts = p.counts ? `<span>${num(p.counts.likes, 0)} likes · ${num(p.counts.retruths, 0)} ReTruths</span>` : "";
    return `<div class="post${hot ? " hot" : ""}">
      <div class="meta"><b>${when(p.time)}</b>${kind}${counts}${p.url ? `<a href="${link(p.url)}" target="_blank" rel="noopener">open</a>` : ""}</div>
      ${p.text ? `<div class="txt" role="button" tabindex="0" onclick="this.classList.toggle('open')" title="Click to expand">${esc(p.text)}</div>` : `<div class="txt c-ink3">${media ? (media.type === "video" ? "Video post" : "Image post") : "Post without text"}</div>`}
      ${media && media.preview ? `<img loading="lazy" src="${esc(media.preview)}" alt="${media.type === "video" ? "video preview" : "image"} from the post" referrerpolicy="no-referrer">` : ""}
      ${p.link && p.link.url ? `<a class="fs-base" href="${link(p.link.url)}" target="_blank" rel="noopener">${esc(p.link.title || p.link.url)}</a>` : ""}
      ${hot ? `<div class="tags">${p.tone ? `<span class="tone ${p.tone}" title="Keyword guess at what this post means for stocks, not a forecast">${p.tone}</span>` : ""}${p.market_words.map(w => `<span class="mw">${esc(w)}</span>`).join("")}</div>` : ""}
    </div>`; }).join("") || `<div class="expl">${postF === "market" ? "No recent posts mention market topics." : "No posts available."}</div>`;
  $("postsFoot").innerHTML = `Source: ${esc(posts.source || "-")}${posts.fetched_at ? `, updated ${ago(posts.fetched_at)}` : ""}; checked every 5 min. Yellow tags flag market topics (tariffs, the Fed, China, oil...); Bullish / Bearish is a keyword guess at the post's lean for stocks, shown only when it is clear. Posts can move futures quickly, and nothing here predicts how.${posts.error ? ` <span class="c-warn">${esc(posts.error)}</span>` : ""}`;
}

// ---------- Briefings page: NY AM and Asia session write-ups
let brief = null, briefPick = "";                          // "" = the newest briefing
async function loadBriefings(){
  try { brief = await (await fetchFresh(API.briefings)).json(); }
  catch(e){ $("briefTitle").textContent = "Briefings unavailable"; $("briefLead").textContent = offline(); return; }
  renderBriefings();
}
const BKIND = {nyam: "NY AM", asia: "Asia", weekly: "Weekly"};
// ---------- the five-block NY AM brief (briefings/morning.py): figures only, each block linked to the page it lives on
const B2_COL = n => /call/i.test(n) ? "var(--pos)" : /put/i.test(n) ? "var(--neg)" : /zero/i.test(n) ? "var(--zg)" : "var(--ag)";
const B2_TAG = {band: "Range", regime_range: "Regime", key_level: "Level", wall_holds: "Wall"};
const isBrief2 = b => !!b && (b.kind === "nyam" || b.kind === "asia") && b.version >= 2;
// the session before d (YYYY-MM-DD) from the build's calendar, or null when the calendar does not reach back that far
function prevSession(d){
  const cal = data && data.calendar, ds = [...((cal && cal.past_sessions) || []), ...((cal && cal.sessions) || [])].map(x => x.date).filter(x => x < d).sort();
  return ds.length ? ds[ds.length - 1] : null;
}
// "Yesterday" only when the graded session is the one right before the brief's; briefs frozen before the brief named a
// gap itself (2026-11-28) are judged from the calendar (hosted sweep: briefs of Nov 23-27 said "Yesterday" for Nov 20)
function yGap(y, session){
  if(!y) return false;
  if(y.gap) return true;
  const prev = session && prevSession(session);
  return !!prev && y.session < prev;
}
function briefMarket2(m, grades, kind, session){
  const col = m.regime === "POSITIVE" ? "var(--pos)" : m.regime === "NEGATIVE" ? "var(--neg)" : "var(--zg)";
  const go = (p, t) => `<button class="blink" data-go="${p}" data-m="${esc(m.market)}">${t} →</button>`;
  const r = m.range;
  let bar = "";
  if(r){                                                    // price and the three levels inside the expected range
    const lo = r.low - r.em * 0.3, hi = r.high + r.em * 0.3, at = p => Math.max(0, Math.min(100, 100 * (p - lo) / (hi - lo)));
    bar = `<div class="b2-bar" role="img" aria-label="Price and the key levels inside the expected range">
      <i class="b2-band" style="left:${at(r.low)}%;width:${at(r.high) - at(r.low)}%"></i>
      ${(m.levels || []).filter(l => l.price >= lo && l.price <= hi).map(l => `<i class="b2-tick" style="left:${at(l.price)}%;background:${B2_COL(l.name)}" title="${esc(l.name)} ${num(l.price)}"></i>`).join("")}
      <i class="b2-dot" style="left:${at(m.price)}%" title="Price ${num(m.price)}"></i></div>
      <div class="b2-ends"><span>${num(r.low)}</span><span>±${num(r.em, 0)} pts (1σ)</span><span>${num(r.high)}</span></div>`;
  }
  const g = (grades || []).filter(x => x.market === m.market);
  return `<section class="card bm b2 accent" style="--accent:${col}">
    <div class="head mb-0"><h2>${esc(m.market)}</h2><span class="chip" style="color:${col}">${esc({POSITIVE: "positive gamma", NEGATIVE: "negative gamma"}[m.regime] || "balanced gamma")}</span><span class="spacer"></span>${go("levels", "Levels")}</div>
    <div class="b2-px"><b>${num(m.price)}</b>${m.sigma == null ? "" : `<span><b style="color:${col}">${num(Math.abs(m.sigma), 1)}σ ${m.sigma >= 0 ? "above" : "below"}</b> zero gamma ${num(m.zero_gamma)}</span>`}</div>
    <p class="b2-p">${esc(m.history)} ${go("track", "Track record")}</p>
    <div class="eyebrow b2-eb">The three levels that matter</div>
    <div class="b2-lv">${(m.levels || []).map(l => `<div><i style="background:${B2_COL(l.name)}"></i><span>${esc(l.name)}<small>${esc(l.why)}</small></span><b>${num(l.price)}<em>${signed(l.dist, 1)}${l.dist_em == null ? "" : ` · ${num(l.dist_em)}σ`}</em></b></div>`).join("")}</div>
    ${bar}
    <div class="eyebrow b2-eb">${m.changes.since ? `Since ${esc(m.changes.since)}'s close` : "Since the previous close"}</div>
    <ul class="b2-ul">${m.changes.items.map(x => `<li>${esc(x)}</li>`).join("")}</ul>
    <div class="eyebrow b2-eb">${kind === "asia" || yGap(m.yesterday, session) ? "Last session, graded" : "Yesterday, graded"}</div>
    <p class="b2-p">${m.yesterday ? esc(m.yesterday.text) : "No earlier session in the track record yet."}</p>
    ${g.length ? `<div class="eyebrow b2-eb">This brief, graded after the close</div><div class="b2-gr">${g.map(x => `<span class="trk-tag ${x.hit ? "good" : "bad"}">${x.hit ? "✓" : "✗"} ${B2_TAG[x.type] || esc(x.type)}</span>`).join("")}</div>` : ""}
    ${m.stale ? `<div class="expl c-warn">${esc(m.stale)}</div>` : ""}</section>`;
}
// one line for where every number comes from: "NDX+QQQ (9:01 AM) and SPX+SPY (9:01 AM) options, 15-min delayed; ..."
function briefData(ms){
  const p = ms.map(m => /^(.+) options, (.+), calculated (.+) ET; (.+)$/.exec(m.data || ""));
  return p.length > 1 && p.every(x => x && x[2] === p[0][2] && x[4] === p[0][4])
    ? `${p.map(x => `${x[1]} (${x[3]} ET)`).join(" and ")} options, ${p[0][2]}; ${p[0][4]}` : ms.map(m => m.data).filter(Boolean).join(" ");
}
const briefDay = d => new Date(d + "T12:00:00Z").toLocaleDateString("en-US", {weekday: "short", month: "short", day: "numeric", timeZone: "UTC"});
function briefScore(sc){
  const rows = (sc && sc.rows) || [], pct = v => v == null ? "-" : num(100 * v, 0) + "%";
  const tag = r => !r.n ? `<span class="trk-tag">not graded yet</span>` : !r.enough ? `<span class="trk-tag">${r.n} of ${sc.min} needed</span>`
    : r.flagged ? `<span class="trk-tag bad">below baseline: flagged</span>` : r.ci[0] > r.baseline ? `<span class="trk-tag good">beats baseline</span>` : `<span class="trk-tag">in line with baseline</span>`;
  return `<div class="b2-sc">${rows.map(r => `<div><span>${esc(r.label)}<small>${r.baseline == null ? "baseline depends on each level's distance" : `guessing scores ${pct(r.baseline)}`}</small></span><b>${pct(r.rate)}<small>${r.n ? `${r.k} of ${r.n}` : "no grades"}</small></b>${tag(r)}</div>`).join("")}</div>
    <div class="expl">${sc && sc.briefs ? `${sc.briefs} brief${sc.briefs > 1 ? "s" : ""} graded${sc.first ? `, sessions ${briefDay(sc.first)}${sc.newest !== sc.first ? ` to ${briefDay(sc.newest)}` : ""}, as of ${briefDay(sc.newest)}'s close` : ""}.` : "Grading starts after the first session closes."} A brief is frozen when written, then scored against the index's session after the close. The baseline is what guessing would score. A statement type is flagged for removal once, from ${sc ? sc.min : 20} grades on, even the top of its 95% range is below its baseline.</div>`;
}
function renderBriefings(){
  if(!brief) return;
  const latest = Object.values(brief.latest || {}).filter(Boolean).sort((a, b) => b.slot.localeCompare(a.slot));
  const b = briefPick ? (brief.by_id[briefPick] || brief.latest[briefPick]) : latest[0];
  const kindNow = b ? b.kind : null;
  $("briefKind").innerHTML = ["nyam", "asia", "weekly"].map(k => `<button role="tab" aria-selected="${kindNow === k && !String(briefPick).includes("-")}" data-k="${k}"${brief.latest[k] ? "" : " disabled"}>${BKIND[k]}</button>`).join("");
  [...$("briefKind").children].forEach(x => x.onclick = () => { briefPick = x.dataset.k; renderBriefings(); });
  $("briefPick").innerHTML = `<option value="">Earlier briefings</option>` + (brief.history || []).filter(h => brief.by_id[h.id]).map(h =>
    `<option value="${esc(h.id)}"${briefPick === h.id ? " selected" : ""}>${esc(BKIND[h.kind])} · ${new Date(h.session + "T12:00:00Z").toLocaleDateString("en-US", {weekday:"short", month:"short", day:"numeric", timeZone:"UTC"})}</option>`).join("");
  $("briefPick").onchange = e => { briefPick = e.target.value; renderBriefings(); };
  const nxt = Object.entries(brief.next || {}).filter(([, v]) => v).map(([k, v]) => `<span class="chip">Next ${BKIND[k]} <b>${new Date(v).toLocaleString("en-US", {...ET, weekday:"short", hour:"numeric", minute:"2-digit"})} ET</b></span>`).join("");
  if(!b){
    $("briefTitle").textContent = "No briefing yet";
    $("briefMeta").innerHTML = nxt; $("briefLead").textContent = "The first one is written at the next briefing time (or as soon as the app starts during a briefing window).";
    $("briefMarkets").innerHTML = ""; $("briefCal").innerHTML = ""; $("briefPosts").innerHTML = ""; return;
  }
  const weekly = b.kind === "weekly", when = o => new Date(b.session + "T12:00:00Z").toLocaleDateString("en-US", {...o, timeZone: "UTC"});
  $("briefHead").style.setProperty("--accent", b.kind === "asia" ? "var(--oi)" : "var(--pos)");
  $("briefKicker").textContent = weekly ? "The week in prices" : b.kind === "asia" ? "Night session · Asia open" : "Before the US open";
  $("briefTitle").textContent = weekly ? `${b.title} · week ending ${when({month: "short", day: "numeric"})}` : isBrief2(b) ? `${b.kind === "asia" ? "Asia brief · for" : "NY AM brief ·"} ${when({weekday: "short", month: "short", day: "numeric"})}` : `${b.title} · ${when({weekday: "long", month: "short", day: "numeric"})} session`;
  $("briefSides").hidden = weekly;      // no calendar or posts in a recap
  $("briefHead").classList.toggle("b2h", isBrief2(b));
  $("briefMeta").innerHTML = `<span class="chip">Written <b>${new Date(b.generated_at).toLocaleString("en-US", {...ET, weekday:"short", hour:"numeric", minute:"2-digit"})} ET</b></span>`
    // a NY AM brief written after the open is built from what was saved before it, and says so (briefings/morning.py rebuilt_note)
    + (b.rebuilt ? `<span class="chip"><i class="dot warn"></i>Rebuilt after the open · not graded</span>`
      : b.late ? `<span class="chip" title="The app wasn't running at the scheduled time, so this was written when it started"><i class="dot warn"></i>Written late</span>` : "") + nxt
    + (b.indexes || []).map(x => `<span class="chip">${esc(x.name)} <b style="color:${x.pct > 0 ? "var(--good)" : x.pct < 0 ? "var(--bad)" : "inherit"}">${signed(x.pct, 1)}%</b></span>`).join("");
  if(b.sections) $("briefLead").innerHTML = b.sections.map(x => `<div class="bsec"><div class="eyebrow">${esc(x.title)}</div><p>${esc(x.text)}</p></div>`).join("");
  else if(isBrief2(b)) $("briefLead").textContent = b.rebuilt ? b.rebuilt.text : "";      // the cards and the calendar say it once
  else $("briefLead").textContent = b.headline;
  $("briefNews").hidden = !(b.headlines || []).length;
  $("briefNewsList").innerHTML = (b.headlines || []).map(x => `<div class="bpost"><div class="meta"><b class="c-ink2">${esc(new Date(x.day + "T12:00:00Z").toLocaleDateString("en-US", {weekday: "short", timeZone: "UTC"}))}</b>${x.source ? `<span>${esc(x.source)}</span>` : ""}${/^https:/.test(x.url || "") ? `<a href="${link(x.url)}" target="_blank" rel="noopener">open</a>` : ""}</div>${esc(x.title)}</div>`).join("");
  const col = r => r === "POSITIVE" ? "var(--pos)" : r === "NEGATIVE" ? "var(--neg)" : "var(--zg)";
  const v2 = isBrief2(b), oneDay = v2 && b.kind === "nyam", bid = (brief.history.find(h => h.slot === b.slot && h.kind === b.kind) || {}).id;
  $("briefMarkets").innerHTML = v2 ? b.markets.map(m => briefMarket2(m, ((brief.score || {}).grades || {})[bid], b.kind, b.session)).join("")
    : (b.markets || []).map(m => `<section class="card bm accent" style="--accent:${col(m.regime)}">
    <div class="head mb-0"><h2>${esc(m.market)}</h2><span class="chip" style="color:${col(m.regime)}">${esc((m.regime || "").toLowerCase())} gamma</span></div>
    <div class="hl">${esc(m.headline)}</div>
    <div class="blv">${(m.levels || []).map(l => `<div><span>${esc(l.name)}</span><b>${num(l.price)} <span class="c-ink3 fw-500">${signed(l.price - m.price, 1)}</span></b></div>`).join("")}</div>
    ${m.range ? `<div class="bsec"><div class="eyebrow">Expected range</div><p>${esc(m.range.text)}</p></div>` : ""}
    ${m.odte ? `<div class="bsec"><div class="eyebrow">0DTE levels</div><p>${esc(m.odte)}</p></div>` : ""}
    ${m.bias ? `<div class="bsec"><div class="eyebrow">Bias</div><p>${esc(m.bias)}</p>${(r => r ? `<p class="bv-rec${r.below ? " c-warn" : ""}">${esc(r.text)}</p>` : "")(biasRecord())}</div>` : ""}
    <div class="bsec"><div class="eyebrow">Game plan</div><p>${esc(m.plan)}</p></div>
    ${(m.changes || []).length ? `<div class="bsec"><div class="eyebrow">What changed</div>${m.changes.map(c => `<p>${esc(c)}</p>`).join("")}</div>` : ""}
    ${m.data ? `<div class="expl">${esc(m.data)}</div>` : ""}</section>`).join("");
  $("briefCal").innerHTML = (b.calendar || []).map(c => c.unavailable || v2 && !(c.items || []).length   // an empty calendar is one line, not a section
    ? `<div class="expl" style="margin-top:${c === b.calendar[0] ? 0 : 10}px"><b class="c-ink2">${esc(c.title.replace(" (ET)", ""))}:</b> ${c.unavailable ? `unavailable: ${esc(c.unavailable)}.` : "no high- or medium-impact events."}</div>`
    : `<div class="head" style="margin:${c === b.calendar[0] ? 0 : 18}px 0 6px"><h2>${esc(c.title)}</h2></div>`
    + ((c.items || []).map(e => `<div class="bev${oneDay ? " today" : ""}"><span class="tm">${oneDay ? "" : esc(e.day) + " "}${esc(e.clock)}</span><span class="imp ${esc(e.impact)}">${esc(e.impact === "Medium" ? "Med" : e.impact)}</span><span>${esc(e.title)} <span class="c-ink3 mono-sm">${esc(e.country)}</span></span><span class="fp">${esc(e.detail || "")}</span></div>`).join("")
       || `<div class="expl mt-0">No high- or medium-impact events.</div>`)
    + (c.history ? `<div class="expl">${esc(c.history)}</div>` : "")).join("")
    + (v2 ? `<div class="expl">${esc(briefData(b.markets))}</div>` : "");       // where the numbers come from, once
  $("briefPostsTitle").textContent = v2 ? "How the NY AM brief has scored" : (b.posts || {}).title || "Market-moving posts";
  $("briefPosts").innerHTML = v2 ? briefScore(brief.score) : ((b.posts || {}).items || []).map(x => `<div class="bpost"><div class="meta"><b class="c-ink2">${esc(x.clock)} ET</b>${x.tone ? `<span class="tone ${esc(x.tone)}">${esc(x.tone)}</span>` : ""}${(x.words || []).map(w => `<span class="mw">${esc(w)}</span>`).join("")}${x.url ? `<a href="${link(x.url)}" target="_blank" rel="noopener">open</a>` : ""}</div>${esc(x.text)}</div>`).join("")
    || `<div class="expl mt-0">No market-related posts in this window.</div>`;
}

$("briefMarkets").addEventListener("click", e => {
  const t = e.target.closest("[data-go]");
  if(t){ if(t.dataset.m){ market = t.dataset.m; store.set("gex.market", market); } setPage(t.dataset.go); }
});

// ---------- Indicator page: the TradingView script, always the current file
const PINE_KW = new Set("if else for to by in while switch var varip true false na and or not import export method type return continue break series simple const".split(" "));
function pineHtml(line){
  const re = /(\/\/.*$)|("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|(#[0-9a-fA-F]{6,8}\b|\b\d+(?:\.\d+)?\b)|\b([A-Za-z_]\w*)(\s*\.\s*[A-Za-z_]\w*)?(?=\s*\()|\b([A-Za-z_]\w*)\b/g;
  let out = "", last = 0, m;
  while((m = re.exec(line))){
    out += esc(line.slice(last, m.index)); last = re.lastIndex;
    if(m[1]) out += `<span class="tk-c">${esc(m[1])}</span>`;
    else if(m[2]) out += `<span class="tk-s">${esc(m[2])}</span>`;
    else if(m[3]) out += `<span class="tk-n">${esc(m[3])}</span>`;
    else if(m[4]) out += m[5] ? `<span class="tk-ns">${esc(m[4])}</span><span class="tk-f">${esc(m[5])}</span>` : (PINE_KW.has(m[4]) ? `<span class="tk-k">${esc(m[4])}</span>` : `<span class="tk-f">${esc(m[4])}</span>`);
    else out += PINE_KW.has(m[6]) ? `<span class="tk-k">${esc(m[6])}</span>` : esc(m[6]);
  }
  return out + esc(line.slice(last));
}
let ind = null, indShown = null;
async function loadIndicator(){
  let d;
  try { d = await (await fetchFresh(API.indicator)).json(); }
  catch(e){ $("indMeta").innerHTML = `<span class="chip"><i class="dot warn"></i>${offline()}</span>`; return; }
  const changed = ind && ind.version !== d.version;
  ind = d;
  if(changed) toast("The indicator code was just updated. Copy the new version into TradingView.");
  renderIndicator();
}
function renderIndicator(){
  if(!ind) return;
  const when = new Date(ind.updated);
  $("indName").textContent = ind.name;
  $("indFile").textContent = ind.filename;
  $("indMeta").innerHTML = `<span class="chip">Pine <b>v${esc(ind.pine_version)}</b></span><span class="chip">Version <b>${esc(ind.version)}</b></span>
    <span class="chip" title="${esc(when.toLocaleString("en-US", {...ET}))} ET">Updated <b>${ago(ind.updated)}</b></span>
    <span class="chip"><b>${num(ind.lines, 0)}</b> lines</span><span class="chip"><b>${num(ind.inputs, 0)}</b> settings</span>`;
  if(indShown !== ind.version){                  // re-render the (long) code only when it changed
    $("indCode").innerHTML = ind.code.split("\n").map((l, i) => `<div class="cl"><span class="ln">${i + 1}</span><span class="lc">${pineHtml(l) || " "}</span></div>`).join("");
    indShown = ind.version;
  }
  $("indChanges").innerHTML = (ind.changes || []).map(c => `<div class="change"><code>${esc(c.commit)}</code><span>${esc(c.message)}</span><span class="when">${new Date(c.date).toLocaleDateString("en-US", {...ET, month:"short", day:"numeric"})} · ${ago(c.date)}</span></div>`).join("")
    || `<div>${stateHtml("empty", "No change history here", "The list of recent script changes comes from the project's git history, which this copy was built without. The script itself is current.")}</div>`;
  const pub = data && data.workers.find(w => w.published);
  $("indPasteTime").textContent = pub ? `${slotTxt(pub.published.slot_et)} paste` : "Waiting for the first paste";
  // the cadence: the OCC estimate is pasted every slot since 2 Dec 2026 (it was held before, sweep of 28 Nov 2026)
  $("indCadence").textContent = "A new paste every 30 minutes (:00 and :30 ET), plus 9:45 AM ET.";
}
async function copyCode(){
  if(!ind) return;
  await copyText(ind.code, `Copied ${num(ind.lines, 0)} lines of ${ind.name} (version ${ind.version}). Paste it into TradingView's Pine Editor and click Save.`);
}
$("indCopy").onclick = copyCode;
$("indCopy2").onclick = copyCode;
$("indShow").onclick = () => { const c = $("indCode"), show = c.hidden; c.hidden = !show;
  $("indShow").textContent = show ? "Hide source" : "Show source"; $("indShow").setAttribute("aria-expanded", String(show)); };
document.querySelector(".bt-more").ontoggle = e => { if(e.target.open) renderBacktest(); };     // its charts measure their width
$("indDownload").onclick = () => {
  if(!ind) return;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([ind.code], {type: "text/plain"}));
  a.download = ind.filename; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
};
$("indPaste").onclick = () => copyFrom(pineUrl(""), "the latest levels for NQ and ES");

function nextHighUSD(){
  const now = Date.now(), up = news ? (news.events || []).filter(e => e.country === "USD" && Date.parse(e.time) > now) : [];
  return up.find(e => e.impact === "High") || up.find(e => e.impact === "Medium");
}
// News: the next high-impact US release, large, with what the options price in today for scale; then the week at a glance
function newsHero(nh, now){
  const em = m => { const w = data && data.workers.find(x => x.market === m && x.result); const M = w && (w.result.mapped || w.result.summary);
    const e = M && M.extras && M.extras.expected_move; const d = e && (e.daily_points_fut ?? e.daily_points); return d ? `${m} ±${num(d, 0)}` : null; };
  const move = [em("NQ"), em("ES")].filter(Boolean).join(" · ");
  const usd = ((news && news.events) || []).filter(e => e.country === "USD" && (e.impact === "High" || e.impact === "Medium"));
  const days = [...new Set(usd.map(e => new Date(e.time).toLocaleDateString("en-CA", ET)))].sort();
  const today = new Date(now).toLocaleDateString("en-CA", ET);
  const week = days.map(d => { const es = usd.filter(e => new Date(e.time).toLocaleDateString("en-CA", ET) === d);
    const nm = new Date(d + "T12:00:00Z").toLocaleDateString("en-US", {timeZone: "UTC", weekday: "short", day: "numeric"});
    return `<div class="${d === today ? "today" : d < today ? "past" : ""}" title="${esc(es.map(e => etTime(e.time) + " " + e.title + " (" + e.impact + ")").join(" · "))}"><b>${esc(nm)}</b><span>${es.map(e => `<i class="dot ${e.impact === "High" ? "bad" : "warn"}"></i>`).join("")}</span></div>`; }).join("");
  const hero = nh ? `<div class="nh-main"><span class="eyebrow">Next up · ${nh.impact === "High" ? "high" : "medium"} impact</span>
      <div class="nh-title">${esc(nh.title)}</div>
      <div class="nh-meta"><b class="m">${esc(new Date(nh.time).toLocaleDateString("en-US", {...ET, weekday: "short"}))} ${esc(etTime(nh.time))} ET</b><span class="chip">in ${dur(Date.parse(nh.time) - now)}</span>${nh.forecast ? `<span>Forecast <b class="m">${esc(nh.forecast)}</b></span>` : ""}${nh.previous ? `<span>Previous <b class="m">${esc(nh.previous)}</b></span>` : ""}</div></div>
      ${move ? `<div class="nh-move"><span class="eyebrow">Priced in today (±1σ)</span><b class="m">${esc(move)}</b><span class="expl">a release can move price this far or more</span></div>` : ""}` : "";
  return hero || week ? `${hero}${week ? `<div class="nh-week" aria-label="This week's US releases">${week}</div>` : ""}` : "";
}
function renderNews(){
  const opt = (id, cur, items, key) => {
    $(id).innerHTML = items.map(([k, t]) => `<button role="tab" aria-selected="${cur === k}" data-k="${k}">${t}</button>`).join("");
    [...$(id).children].forEach(b => b.onclick = () => { if(key === "imp"){ impactF = b.dataset.k; store.set("gex.impact", impactF); } else { curF = b.dataset.k; store.set("gex.cur", curF); } renderNews(); });
  };
  opt("impactF", impactF, [["high","High"],["med","High + Medium"],["all","All"]], "imp");
  opt("curF", curF, [["USD","USD"],["all","All currencies"]], "cur");
  if(!news){ return; }
  const now = Date.now(), evs = (news.events || []).filter(newsFilter);
  const next = evs.find(e => Date.parse(e.time) > now);
  let html = "", day = "";
  for(const e of evs){
    const d = new Date(e.time).toLocaleDateString("en-US", {...ET, weekday:"long", month:"short", day:"numeric"});
    if(d !== day){ day = d; html += `<div class="news-day">${esc(d)}</div>`; }
    const t = Date.parse(e.time), allDay = etTime(e.time) === "12:00 AM";
    html += `<div class="ev${t < now ? " past" : ""}${e === next ? " next" : ""}">
      <span class="tm">${allDay ? "All day" : etTime(e.time)}</span><span class="imp ${esc(e.impact)}">${esc(e.impact === "Medium" ? "Med" : e.impact)}</span>
      <span class="cur">${esc(e.country)}</span><span>${esc(e.title)}${e === next ? ` <span class="chip">in ${dur(t - now)}</span>` : ""}</span>
      <span class="fp">${e.forecast ? `F <b>${esc(e.forecast)}</b>` : ""}${e.forecast && e.previous ? " · " : ""}${e.previous ? `P <b>${esc(e.previous)}</b>` : ""}</span></div>`;
  }
  $("news").innerHTML = html || `<div class="expl">No ${impactF === "high" ? "high-impact " : impactF === "med" ? "high- or medium-impact " : ""}${curF === "all" ? "" : curF + " "}events this week. Try a wider filter above.</div>`;
  const nh = nextHighUSD();
  $("newsHero").innerHTML = newsHero(nh, now);
  $("newsNext").textContent = nh ? `Next ${nh.impact === "High" ? "high" : "medium"}-impact USD: ${nh.title}, ${new Date(nh.time).toLocaleDateString("en-US", {...ET, weekday:"short"})} ${etTime(nh.time)} ET (in ${dur(Date.parse(nh.time) - now)})` : "";
  $("newsFoot").innerHTML = `Source: <a class="c-ink2" href="https://www.forexfactory.com/calendar" target="_blank" rel="noopener">ForexFactory calendar</a> (weekly export feed), checked every 30 min${news.fetched_at ? `, last updated ${ago(news.fetched_at)}` : ""}. Times in ET. F = forecast, P = previous; the feed has no actual results - see ForexFactory for those.${news.error ? ` <span class="c-warn">${esc(news.error)}</span>` : ""}`;
}

let stamp = null;
async function load(){
  try{
    // hosted: the site rebuilds every few minutes, so check its build stamp (a few bytes) before the full data file
    const st = STATIC ? await fetchFresh("data/stamp.txt").then(r => r.ok ? r.text() : null).catch(() => null) : null;
    if(!st || st !== stamp || !data){
      data = await (await (st ? fetchBuild(`${API.all}?b=${encodeURIComponent(st)}`) : fetchFresh(API.all))).json();
      stamp = st;
    }
    if(data.calendar && data.calendar.sessions) store.set("gex.cal", JSON.stringify({sessions: data.calendar.sessions}));   // the next visit orders Levels by it
    render(); if(page === "indicator") renderIndicator();
    if(TILE) tileTell({ok: true});
  }
  catch(e){ $("banner").innerHTML = `<div class="banner bad">${offline()}</div>`; if(TILE) tileTell({ok: false}); }
}

// ---------- data health: every outside source, when it last worked, whether its last try failed
let sources = null;
const HL = {ok: ["ok", "Working"], partial: ["warn", "Working, partly"], late: ["warn", "Late"], waiting: ["", "Not checked yet"],
            failing: ["bad", "Last try failed"], down: ["bad", "Not working"]};
// the hosted copy is only as fresh as its last build: about every 3-6 min while futures trade, hourly otherwise
const buildLag = iso => STATIC && (Date.now() - Date.parse(iso)) / 60000 > (sessionLabel(new Date())[0] === "Futures closed" ? 90 : 20);
async function loadSources(){
  try { sources = await (await fetchFresh(API.sources)).json(); }
  catch(e) { sources = sources || {sources: [], error: offline()}; }
  const bad = (sources.sources || []).some(r => r.status === "failing" || r.status === "down");     // red = failed; late stays amber
  document.querySelector('#pages button[data-p="health"]').classList.toggle("alert", !!bad);
  if(page === "health") renderSources();
}
function renderSources(){
  if(!sources){ $("hlList").innerHTML = '<div class="expl">Checking every source...</div>'; return; }
  const rows = (sources.sources || []).slice();
  if(STATIC && sources.now) rows.unshift({name: "Hosted site", provider: "GitHub Actions", pages: ["Every page"], last_ok: sources.now,
    status: buildLag(sources.now) ? "late" : "ok", detail: "Rebuilt about every 3 minutes in cash hours, every 6 minutes overnight while futures trade, and hourly when they are closed."});
  const n = rows.filter(r => !["ok", "waiting"].includes(r.status)).length, wait = rows.filter(r => r.status === "waiting").length;
  $("hlSub").textContent = sources.error || (n ? `${n} of ${rows.length} need attention` + (wait ? `, ${wait} not checked yet` : "") : wait ? `${rows.length - wait} working, ${wait} not checked yet`
    : `All ${rows.length} working`) + (sources.now ? ` · checked ${ago(sources.now)}` : "");
  const rank = {down: 0, failing: 1, late: 2, partial: 3, waiting: 4, ok: 5};          // problems first, otherwise the order stays
  rows.sort((a, b) => (rank[a.status] ?? 5) - (rank[b.status] ?? 5));
  $("hlList").innerHTML = rows.map(r => {
    const [cls, word] = HL[r.status] || ["", r.status], msg = polish(r.error || r.note || r.detail || "");
    const when = r.last_ok ? `worked ${Date.now() - Date.parse(r.last_ok) < 60000 ? "just now" : dur(Date.now() - Date.parse(r.last_ok)) + " ago"}` : "no good copy yet";
    return `<div class="hl-row"><i class="dot ${cls}"></i><div><b>${esc(r.name)}</b><span>${esc(r.provider || "")}</span></div>
      <div><b>${esc(word)}</b><span>${esc(when)}</span></div>
      <div class="hl-msg">${esc(msg)}${(r.pages || []).length ? `<span>Used by: ${esc(r.pages.join(", "))}</span>` : ""}</div></div>`;
  }).join("");
}

// ---------- about (gexpro/about.py): the version, this PC's data folder, and the disclaimer
var about = null;                                   // var: render() may read it before this line has run
async function loadAbout(){
  try { about = await (await fetchFresh(API.about)).json(); } catch(e) { about = about || {error: offline()}; }
  renderAbout();
  if(data) document.title = `INTRAQ${about.label ? " " + about.label : ""} · ${market}`;
}
function renderAbout(){
  if(!about) return;
  $("abSub").textContent = about.error || `Version ${about.label || about.version}${about.commit ? " · " + about.commit : ""}`;
  const rows = [["Version", `${about.version || "unknown"}${about.commit ? " (commit " + about.commit + ")" : ""}`,
    about.behind == null ? (STATIC ? "the hosted copy" : "not compared with GitHub yet") : about.behind ? `${about.behind} newer commit${about.behind === 1 ? "" : "s"} on GitHub: git pull, then start it again` : "up to date with GitHub"]];
  if(!STATIC && about.data_dir) rows.push(["Data on this PC", about.data_dir, `backed up with: python -m gexpro backup · logs in ${about.logs}`]);
  $("abList").innerHTML = rows.map(([k, v, note], i) => `<div class="hl-row"><i class="dot ${i === 0 && about.behind ? "warn" : "ok"}"></i><div><b>${esc(k)}</b><span>${esc(v)}</span></div>
    <div>${i === 1 ? '<button class="btn ghost sm" type="button" id="abOpen">Open the folder</button>' : ""}</div><div class="hl-msg">${esc(note)}</div></div>`).join("");
  $("abNote").textContent = about.disclaimer || "Not investment advice. Levels are estimates.";
  const o = $("abOpen");
  if(o) o.onclick = () => fetch("/api/about/open-folder", {method: "POST", headers: {"X-GEX-Action": "1"}}).catch(() => {});
}
loadAbout();

// ---------- math check (local only): gexpro/mathcheck.py
let mc = null, mcOpen = {};
$("mcCard").hidden = STATIC;                                   // shown from the first paint: its height is reserved (DEFAULT_H)
async function loadMathCheck(){
  if(STATIC) return;
  try { mc = await (await fetch("/api/mathcheck", {cache: "no-store"})).json(); } catch(e) { mc = {error: offline()}; }
  renderMathCheck();
  if(mc && mc.running) setTimeout(() => { if(page === "health") loadMathCheck(); }, 3000);
}
function renderMathCheck(){
  $("mcCard").hidden = STATIC;
  if(STATIC || !mc) return;
  // a skip is not a pass (amber); differences or a step that did not finish need a look (red)
  const checks = mc.checks || [], bad = checks.filter(c => c.verdict !== "all match" && c.verdict !== "skipped").length;
  const skip = checks.filter(c => c.verdict === "skipped").length;
  $("mcRun").disabled = !!mc.running; $("mcRun").textContent = mc.running ? "Running..." : "Run";
  $("mcSub").textContent = mc.error || (mc.running ? `running since ${ago(mc.started)}`
    : !checks.length ? `not run yet · runs ${mc.schedule || "after every cash close"}`
    : `${bad ? bad + " of " + checks.length + " need a look" : "All match"}${skip ? ` · ${skip} skipped` : ""} · ${ago(mc.finished)} (${mc.trigger || "on request"}) · ${Math.round(mc.seconds)} s · runs ${mc.schedule || "after every cash close"}`);
  $("mcList").innerHTML = checks.map((c, i) => {
    const ok = c.verdict === "all match";
    return `<div class="hl-row"><i class="dot ${ok ? "ok" : c.verdict === "skipped" ? "warn" : "bad"}"></i><div><b>${esc(c.name)}</b><span>${esc(c.command)}</span></div>
      <div><b>${esc(c.verdict)}</b><span>${esc(c.summary || "exit " + c.exit)}</span></div>
      <div class="hl-msg"><button class="btn ghost sm" type="button" data-mc="${i}">${mcOpen[i] ? "Hide" : "Show"} the output</button>${mcOpen[i] ? `<pre class="mono-sm mc-out">${esc((c.tail || []).join("\n"))}</pre>` : ""}</div></div>`;
  }).join("");
  $("mcList").querySelectorAll("[data-mc]").forEach(b => b.onclick = () => { mcOpen[b.dataset.mc] = !mcOpen[b.dataset.mc]; renderMathCheck(); });
}
$("mcRun").onclick = async () => {
  $("mcRun").disabled = true;
  try { await fetch("/api/mathcheck/run", {method: "POST", headers: {"X-GEX-Action": "1"}}); } catch(e) {}
  loadMathCheck();
};

// beyond two days: whole New York days, as the dates beside it
function ago(iso){ const m = (Date.now() - Date.parse(iso))/60000, r = Math.round(m); return m < 1 ? "just now" : r < 60 ? `${r} min ago` : r < 2880 ? `${Math.floor(r/60)} h ${r%60} min ago` : `${Math.round((Date.parse(new Date().toLocaleDateString("en-CA", {timeZone: "America/New_York"})) - Date.parse(new Date(iso).toLocaleDateString("en-CA", {timeZone: "America/New_York"}))) / 864e5)} days ago`; }

function render(){
  document.documentElement.classList.remove("booting");                  // drawn in this same task: no frame with old heights
  const ws = data.workers, markets = [...new Set(ws.map(w => w.market))];
  if(!markets.includes(market)) market = markets[0];
  document.title = `INTRAQ${about && about.label ? " " + about.label : ""} · ${market}`;   // the version and the market shown
  $("tabs").innerHTML = markets.map(m => `<button role="tab" aria-selected="${m===market}" data-m="${m}">${m}</button>`).join("");
  [...$("tabs").children].forEach(b => b.onclick = () => setMarket(b.dataset.m));
  const anyPub = ws.some(w => w.published);
  $("copyAll").disabled = !anyPub;
  // the estimate is pasted like any calculation since 2 Dec 2026 (the full-chain source is gone); the button names the paste's time
  $("copyAll").textContent = anyPub ? `Copy for TradingView · ${slotTxt(ws.find(w=>w.published).published.slot_et)}` : "Copy for TradingView";
  $("copyAll").title = "";
  $("bbCopy").disabled = !anyPub; $("bbCopyT").textContent = anyPub ? slotTxt(ws.find(w=>w.published).published.slot_et).replace(/^[A-Z][a-z]{2}, /, "") : "not available yet";

  const w = ws.find(x => x.market === market && x.result) || ws.find(x => x.market === market);
  const h = w.health;
  const s = w.result && w.result.summary;
  // hosted copy: health was taken when the site was built, so also judge how old the build is
  const built = STATIC ? (Date.now() - Date.parse(data.now)) / 60000 : 0;
  const open = sessionLabel(new Date())[0] !== "Futures closed";          // builds every 3-6 min while open, hourly otherwise
  const lag = STATIC && built > (open ? 20 : 90);
  // this PC, in the cash session: levels refresh every minute or two, so ones much older than that are behind and say
  // so (project review, 12 Dec 2026: the service called itself stale only after 45 minutes)
  const ageS = s ? (Date.now() - Date.parse(s.asof)) / 1000 : 0;
  const cashNow = sessionPhase(new Date(), data && data.calendar).phase === "cash session";
  // and outside it the state's own limit (gexsys/freshness.py: 35 minutes overnight, 65 while the futures are shut; it
  // said nothing outside the cash session, so levels hours old overnight looked current: Phase 3.2, 14 Dec 2026)
  const FR = data && data.freshness;
  // (a server that sends no table yet, before its restart: the old cash-session rule, 3 minutes with Tradier, else 6)
  const rthMin = s && s.chain === "tradier" ? (FR ? FR.levels_rth_tradier : 3) : (FR && ageLimit("levels")) || 6;
  const slow = !STATIC && !!s && (cashNow ? ageS > 60 * rthMin
    : !!overAge(Date.parse(s.asof), "levels"));
  const svc = h.status === "ok" && !lag && !slow ? "ok" : h.status === "starting" ? "" : "warn";
  const prov = (s && s.provider) || w.provider, used = !STATIC && prov === "OCCLSE" ? "OCC + LSE" : provName(prov), rt = s && s.ref_quality === "RT", bk = s && s.backup;
  const opts = s ? esc(s.options_source || w.source) + (s.etf ? "+" + esc(s.etf) : "") : esc(w.source);
  $("status").innerHTML = `<span class="chip"><i class="dot ${svc}"></i>Data <b>${esc(used)}</b> · ${opts}</span>
    <span class="chip">Options <b>${bk ? "last close OI" : rt ? "real-time" : s && s.chain === "tradier" ? (cashNow ? "not confirmed real-time" : "cash session closed") : "15-min delayed"}</b></span>
    ${liveVol(s) ? (liveQuiet(s) ? `<span class="chip" title="The newest option trade is more than 5 minutes older than this calculation: the stream is quiet or down (Data health says why). Each strike keeps the vol from its newest trades."><i class="dot warn"></i>Vol <b>from ${esc(liveAt(liveVol(s)))} ET</b> (stream quiet)</span>` : `<span class="chip" title="Each strike's implied vol from today's option trades (LSE stream): the newest trade used"><i class="dot ok"></i>Vol <b>live ${esc(liveAt(liveVol(s)))} ET</b></span>`) : ""}
    ${s ? (oldDay(s.asof) ? `<span class="chip">Updated <b class="c-warn">${esc(oldDay(s.asof))}</b></span>` : `<span class="chip" title="Every number on this page is from this calculation">Updated <b>${esc(tmET(Date.parse(s.asof)))} ET</b> · ${ago(s.asof)}</span>`) : ""}
    <span class="chip">Next paste <b>${h.next_publish_et && h.next_publish_et > etStampNow() ? esc(hm12(h.next_publish_et.slice(11))) + " ET" : "-"}</b></span>
    ${(() => { const e = nextHighUSD(); return e ? `<span class="chip" title="Next ${e.impact.toLowerCase()}-impact USD event (ForexFactory)"><i class="dot ${e.impact === "High" ? "bad" : "warn"}"></i>${esc(e.title)} <b>in ${dur(Date.parse(e.time) - Date.now())}</b></span>` : ""; })()}`;
  $("banner").innerHTML = !w.result ? `<div class="banner">${h.last_error ? "The options data source failed on its last try. Nothing to show yet; retrying by itself. Details are on the Data health page." : "First calculation in progress: levels appear within a minute."}</div>`
    : s && s.backup ? ""          // the estimate is named by the Data chip and the price's "Estimate ·" tag (owner, 3 Dec 2026: no banner)
    // closed market and the close's numbers already shown: a failed retry changes nothing (Data health still says so)
    : h.last_error && !h.holds_latest ? `<div class="banner" title="${esc(h.last_error)}">The options data source failed on its last try. Showing the last good numbers; retrying by itself. Details are on the Data health page.</div>`
    // kept on purpose (the source gave nothing usable since: _accept): still old, but the refresh is not what is behind
    : slow ? `<div class="banner">These levels are from ${esc(tmET(Date.parse(s.asof)))} ET (${ago(s.asof)}): ${h.last_error && h.holds_latest ? "the options source has given nothing newer since" : "the refresh is behind"} ${esc(STATE_WORD[stateAt(Date.now())] || "")}. Data health says why.</div>`
    : lag ? `<div class="banner">The hosted data was built ${ago(data.now)}. GitHub runs the refresh on a schedule that sometimes runs late; this page picks up the next build by itself.</div>` : "";
  // old data says so on each market card, not only in the banner
  document.body.classList.toggle("stale-data", !!lag || slow);
  document.body.classList.remove("backup-data");
  document.body.style.setProperty("--stale-text", lag ? `"data from ${lastGood()} ET"` : slow ? `"data from ${tmET(Date.parse(s.asof))} ET"` : '""');
  if(!w.result) return;
  const L = w.result.mapped || s, X = L.extras || {};
  const ref = L.futures_equiv_of_ref ?? s.ref_price;
  $("phaseLab").textContent = [phaseBase, ...calNotes(new Date(), data.calendar)].filter(Boolean).join(" · ");
  renderHero(w, s, L, X, ref);
  renderPlan(w);
  renderLevelMap(w, L, X, ref);
  loadLevelHistory();
  renderLadder(L, X, ref, s.backup ? (s.chain === "occ+lse" ? "smile" : "curve") : "");
  renderChart(w, s, L, ref);
  renderMaxPain(X);
  renderStats(w, s, L, X);
  renderExpiry(s);
  if(page === "bias"){ renderBias(w); loadLedger(); }
  renderTicker();
  if(page === "ladder") renderLiveTable();
  if(page === "screener") renderScreener();
  if(page === "cockpit"){ if(ckHm && ckHm._key === market) renderCockpit(); else { CKC.reset(); loadCockpit(); } }
  if(page === "heatmap" && HMC.key !== market + hmTf){ HMC.reset(); loadHeatmap(); }
  $("foot").innerHTML = `Model estimates from ${esc(provName(s.provider || w.provider))} ${opts} options (${liveVol(s) ? `each strike's implied vol from today's live option trades${s.smile.credit ? ` · ${esc(s.smile.credit)}` : ""}` : s.chain === "occ+lse" ? `each strike's implied vol from the previous session's smile${s.smile && s.smile.credit ? ` · ${esc(s.smile.credit)}` : ""}` : s.backup ? "VIX-family volatility, no option quotes" : s.chain === "tradier" ? `your Tradier quotes, ${s.ref_quality === "RT" ? "real-time" : "not shown to be real-time"}, IV solved from each quote` : s.ref_quality === "RT" ? "real-time quotes" : "15-minute-delayed quotes"}) and end-of-day open interest, assuming dealers are long calls and short puts.
    ${w.result.mapped ? "Futures prices use " + esc(w.result.mapped.mapping.futures_ref_mode) + "; TradingView re-maps with your live chart." : (s.mapping_note ? esc(s.mapping_note) + "." : "")}
    These are proxy levels from index and ETF options, not NQ/ES futures options, and not trading advice.`;
}

// a paste slot ("2026-11-19 16:30" ET): the time alone if it is today's, else with its day, so an old paste never reads as today's
// "16:30" -> "4:30 PM": every time a trader reads is 12-hour (owner, 7 Dec 2026)
const hm12 = s => { const [h, m] = s.split(":").map(Number); return `${h % 12 || 12}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`; };
const slotTxt = slot => slot.slice(0, 10) === new Date().toLocaleDateString("en-CA", ET) ? `${hm12(slot.slice(11))} ET`
  : `${new Date(slot.slice(0, 10) + "T12:00:00Z").toLocaleDateString("en-US", {timeZone: "UTC", weekday: "short", month: "short", day: "numeric"})}, ${hm12(slot.slice(11))} ET`;
// the time of the price every level is measured from (after the close it is the 16:00 print, not a live quote)
const refAt = t => t ? ` · ${new Date(t).toLocaleString("en-US", {...ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit"})} ET` : "";
// which math made the numbers: one badge, the same everywhere (banner, key number), from the summary itself
// the data source as a trader reads it, never the engine's internal name (OCCLSE)
const provName = p => ({OCCLSE: "OCC", OCC: "OCC", TRADIER: "Tradier"})[p] || p;   // the status chip says "OCC + LSE" on the local app only (owner, 3 Dec 2026)
// today's live smile from LSE's trade stream (gexsys/livevol.py; this PC only): its newest trade, in ET
const liveVol = s => (s && s.smile && s.smile.live) || null;
// the stream went quiet: the newest trade is over 5 minutes older than the calculation it fed
const liveQuiet = s => { const lv = liveVol(s); return !!(lv && s.asof && Date.parse(s.asof) - Date.parse(lv.newest) > 5 * 60e3); };
const liveAt = lv => new Date(lv.newest).toLocaleTimeString("en-US", {...ET, hour: "numeric", minute: "2-digit", second: "2-digit"});
const smileDay = s => s.smile && s.smile.session ? new Date(s.smile.session + "T12:00:00Z").toLocaleDateString("en-US", {month: "short", day: "numeric", timeZone: "UTC"}) : "previous session";
// how fresh the quotes are, in one wording everywhere: freshness is measured in the cash session only (V3)
const quoteWord = s => s && s.ref_quality === "RT" ? "real-time" : sessionPhase(new Date(), data && data.calendar).phase === "cash session" ? "not confirmed real-time" : "outside cash hours";
function srcText(s, short){
  if(!s) return "";
  const rb = s.rebuilt && s.rebuilt.built_at ? `Rebuilt ${new Date(s.rebuilt.built_at).toLocaleTimeString("en-US", {...ET, hour: "numeric", minute: "2-digit"})} ET` : "";
  const lv = liveVol(s);
  const what = s.chain === "tradier" ? (short ? "Tradier · full chain" : `Tradier full chain (this PC) · quotes ${quoteWord(s)} · OCC OI (end of day)`)
    : lv ? (short ? "Estimate · OCC + live smile" : `Estimate · OCC OI (end of day) + LSE live smile (${liveAt(lv)} ET)`)
    : s.chain === "occ+lse" ? (short ? `Estimate · OCC + smile ${smileDay(s)}` : `Estimate · OCC OI (end of day) + LSE smile (${smileDay(s)})`)
    : s.backup ? (short ? "Estimate · OCC + VIX vols" : "Estimate · OCC OI (end of day) + VIX-family vols") : "";
  // what the removed banner said (owner, 3 Dec 2026): whether today's expiry is in the levels, and why not
  const z = !s.backup ? "" : lv ? (lv.zero_dte ? "0DTE in" : "0DTE out (too few trades yet)")
    : s.chain === "occ+lse" ? "0DTE out (yesterday's smile)" : "no 0DTE, top levels only (one vol per expiry)";
  return [what, z, rb].filter(Boolean).join(" · ");
}
// the full words on a wide screen, the short ones in a phone's narrow price column (one line instead of four)
const srcBadge = s => { const t = srcText(s); return t ? `<div class="src-badge" title="${esc(t)}"><span class="sb-long">${esc(t)}</span><span class="sb-short">${esc(srcText(s, true))}</span></div>` : ""; };
// The sentence under the price (redesign Phase 4): fixed templates only, never AI. Every number in it is on the page
// in the same units (the key levels' "pts above · σ"), measured from the price above it, with that price's time.
// It describes the market; it never says buy, sell, should, target or will (tests/test_sentence.py).
const SAY_GAMMA = {POSITIVE: ["modeled dealer gamma is positive", ", where hedging tends to lean against moves"],
                   NEGATIVE: ["modeled dealer gamma is negative", ", where hedging tends to add to moves"],
                   INDETERMINATE: ["modeled dealer gamma is close to balanced", ", with no clear tilt"]};
const lvPrice = v => v && typeof v === "object" ? v.price : v;
function stateSentence(o){
  // "330 pts (0.3σ) below": the same distance and σ the key-level tiles show; a level on the price reads "at"
  // from = "level": where the level is from the price; from = "price": where the price is from the level
  const gap = (v, from = "level") => { const d = Math.abs(v - o.ref), pts = num(d, 0);
    return pts === "0" ? null : `${pts} pts${o.emd ? ` (${num(d / o.emd, 1)}σ)` : ""} ${(v > o.ref) === (from === "level") ? "above" : "below"}`; };
  const [g, why] = SAY_GAMMA[o.regime] || ["modeled dealer gamma is unavailable", ""];
  const range = /\+\/-([\d.]+%)/.exec(o.zgStatus || "");
  const first = o.zg != null ? `${o.m} is ${gap(o.zg, "price") || "at"} zero gamma (${num(o.zg)}); ${g}${why}.`
    : /^NO CROSSING/i.test(o.zgStatus || "") ? `${o.m} has no zero-gamma crossing within ${range ? "±" + range[1] : "the modeled range"} of the price; ${g}${why ? " throughout that range" : ""}${why}.`
    : `Zero gamma for ${o.m} is unavailable; ${g}${why}.`;
  const wall = (name, v) => v == null ? `the ${name} is unavailable` : `the ${name}, ${num(v)}, is ${gap(v) || "at the price"}`;
  const second = wall("put wall", o.pw) + "; " + wall("call wall", o.cw) + ".";
  const out = first + " " + second[0].toUpperCase() + second.slice(1);
  // a reading of an earlier session is told as what it was, with its day, never in the present tense
  return o.past ? `As of ${o.past}, ` + (out[0] === "Z" ? "z" : "") + out.slice(out[0] === "Z" ? 1 : 0).replace(/\b(is|has)\b/g, v => v === "is" ? "was" : "had") : out;
}
// the line under the headline: the number actually converted, so the sum adds up (site sweep, 14 Dec 2026: it showed the
// index's Friday close, 7,066.17, under an overnight parity forward of 7,104.30 × basis)
// what the reference price is: the options' parity forward, the index at the live future (moved), or the index itself
function refName(s, w){
  const f = s.forward || {}, rs = f.reference_source || "";
  if(f.moved_at) return `${esc(w.source)} at the live future`;
  return /^\S+ \d{4}-\d{2}-\d{2} parity forward/.test(rs) ? `${esc(rs.split(" ")[0])} options' forward${/carried back/.test(rs) ? ", carried back" : ""}` : esc(w.source);
}
function refSub(s, w, mp){
  const f = s.forward || {};
  if(f.moved_at) return `The live ${esc(w.market || market)} future: ${esc(w.source)} options are not trading, so the levels keep the close's open interest and vols`;
  const what = refName(s, w);
  const conv = mp.method === "offset" ? `${mp.offset < 0 ? "−" : "+"} basis ${num(Math.abs(mp.offset), 2)}` : `× basis ${num(mp.factor, 5)}`;
  return `${what} ${num(s.ref_price, 2)} ${conv}, not the live futures price`;
}
function renderHero(w, s, L, X, ref){
  const R = {POSITIVE:["Positive gamma","+","var(--pos)","Modeled dealers are long gamma, so their hedging leans against moves. That tends to mean tighter ranges and more mean reversion."],
             NEGATIVE:["Negative gamma","-","var(--neg)","Modeled dealers are short gamma, so their hedging follows the move. That tends to mean wider ranges and more trend days."],
             INDETERMINATE:["Balanced","~","var(--zg)","Exposure is close to balanced, or price sits near zero gamma, so there's no clear tilt either way."]}[s.regime]
             || [s.regime, "?", "var(--ink3)", "No usable estimate right now."];
  const changed = w.result.delta && w.result.delta.regime_changed;
  // distance to zero gamma measured in today's expected moves: < 0.3 means price sits right at the flip
  const zgp = L.zero_gamma && L.zero_gamma.price, emx = X.expected_move || {}, emd = emx.daily_points_fut ?? emx.daily_points;
  const sig = zgp != null && emd ? (ref - zgp) / emd : null;
  const sigTxt = sig == null ? "" : `<div class="kv mt-3"><span>Price vs zero gamma</span><b>${num(Math.abs(sig), 1)}σ ${sig >= 0 ? "above" : "below"}</b></div>
    <div class="expl mt-1">${Math.abs(sig) < 0.3 ? "Right at the flip: the regime can change with a small move." : Math.abs(sig) < 1 ? "Within one expected move of the flip." : "More than a full expected move from the flip; the regime is well established."}</div>`;
  const rc = {POSITIVE: "c-pos", NEGATIVE: "c-neg", INDETERMINATE: "c-zg"}[s.regime] || "c-ink3";
  const says = {POSITIVE: "hedging leans against moves", NEGATIVE: "moves can extend", INDETERMINATE: "no clear tilt either way"}[s.regime] || "no usable estimate";
  const mp = w.result.mapped && w.result.mapped.mapping;     // the headline is the index converted with the frozen basis
  const pOld = oldDay(s.ref_time), rOld = oldDay(s.asof);
  $("lvHead").innerHTML = `<div class="lvh-px"><div class="eyebrow">${esc(market)} ${w.result.mapped ? "equiv. of " + esc(w.source) : esc(w.source)}${refAt(s.ref_time)}${pOld ? ` <b class="c-warn">from ${esc(pOld)}</b>` : ""}</div><div class="lvh-big">${num(ref)}</div>${mp ? `<div class="lvh-sub">${refSub(s, w, mp)}</div>` : ""}${srcBadge(s)}</div>
    <div class="lvh-rg"><div class="eyebrow"><span class="wide-only">Gamma </span>regime (model)</div><div class="lvh-regime ${rc}">${R[0]}</div>
      <div class="lvh-sub">${sig == null ? "" : `${num(Math.abs(sig), 1)}σ ${sig >= 0 ? "above" : "below"} zero gamma · `}${says}</div></div>
    <div class="lvh-net"><div class="eyebrow">Net gamma, all expiries</div><div class="lvh-mid ${s.net >= 0 ? "c-pos" : "c-neg"}">${money(s.net)}</div><div class="lvh-sub">per 1% move</div></div>
    <p class="lvh-say" id="lvSay">${esc(stateSentence({m: market, regime: s.regime, ref, zg: zgp, zgStatus: L.zero_gamma_status || s.zero_gamma_status,
      emd, cw: lvPrice(L.call_wall), pw: lvPrice(L.put_wall), backup: !!s.backup, past: rOld}))}</p>`;
  $("regimeCard").parentElement.classList.add("accent"); $("regimeCard").parentElement.style.setProperty("--accent", R[2]);
  $("regimeCard").innerHTML = `<div class="eyebrow">Gamma regime (model)</div>
    <div class="regime"><span class="tag" style="border-color:${R[2]}">${R[1]}</span><span style="color:${R[2]}">${R[0]}</span>${changed ? '<span class="chip">changed since last update</span>' : ""}</div>
    <div class="expl">${R[3]}</div>${sigTxt}`;
  const fop = /_FOP$/.test(w.source);                 // levels straight from CME options on the future
  $("priceCard").innerHTML = `<div class="eyebrow">Reference price${refAt(s.ref_time)}</div>
    <div class="big">${num(ref)}</div>
    <div class="kv"><span>${fop ? esc(s.underlying || market) + " future" : refName(s, w) === esc(w.source) ? esc(w.source) + " close / last" : refName(s, w)}</span><b>${num(s.ref_price)}</b></div>
    <div class="expl">${fop ? "Levels come from CME options on the " + market + " future itself, so they are already in futures prices; no conversion needed."
      : (s.forward || {}).moved_at ? `The live ${esc(market)} future: ${esc(w.source)} options are not trading, so the levels keep the close's open interest and vols. Your TradingView chart uses the live price.`
      : w.result.mapped ? market + " equivalent of the index price, from " + (/^measured/.test(w.result.mapped.mapping.futures_ref_mode || "") ? "the measured futures / index basis" : "the carry model") + ". Your TradingView chart uses the live price." : "Options-underlying price (no futures conversion available)."}</div>`;
  $("netCard").innerHTML = `<div class="eyebrow">Net gamma exposure</div>
    <div class="big sm" style="color:${s.net>=0?"var(--pos)":"var(--neg)"}">${money(s.net)}<span class="fs-base c-ink3"> per 1% move</span></div>
    <div class="kv"><span>Expirations included</span><b>${s.basket.length} (to ${esc((s.basket.at(-1)||"").slice(5))})</b></div>
    <div class="expl">Roughly how many dollars of stock or futures dealers would trade for a 1% move. The bigger the number, the stronger the effect described on the left.</div>`;
}

function levels(L, X){
  const p = v => v && typeof v === "object" ? v.price : v;
  const n = X.nearest || {}, lab = n.label || "0DTE", em = X.expected_move || {};
  const a = em.anchor_fut ?? em.anchor, d = em.daily_points_fut ?? em.daily_points, wk = em.weekly_points_fut ?? em.weekly_points;
  const out = [
    ["key","zg","Zero gamma (est.)", p(L.zero_gamma), "Estimated price where modeled dealer gamma flips sign. Above it hedging tends to calm moves; below it hedging tends to amplify them. When today's live smile is in, today's expiring options count too and can shift it noticeably (measured once, 2 Dec 2026: ES by about a third of an expected move, NQ by a twentieth)."],
    ["key","call","Call wall", p(L.call_wall), "Strike at or above price with the most call gamma. Often watched as resistance, since hedging there can slow a rally."],
    ["key","put","Put wall", p(L.put_wall), "Strike at or below price with the most put gamma. Often watched as support; a clean break below can speed up selling."],
    ["key","call","Largest +GEX strike", p(L.max_positive), "Strike with the most positive gamma. Price often gets 'sticky' around big positive-gamma strikes."],
    ["key","put","Largest -GEX strike", p(L.max_negative), "Strike with the most negative gamma. Moves through it can accelerate."],
    ["key","ag","Absolute gamma strike", p(L.abs_gamma), "Strike with the most total gamma, calls and puts together. It often acts like a magnet, and it doesn't depend on any assumption about who holds the options."],
    ["odte","zg",`${lab} zero gamma`, p(n.zero_gamma), "The same flip point using only today's expiring options. It matters most intraday and stops mattering at the close."],
    ["odte","call",`${lab} call wall`, p(n.call_wall), "Biggest call-gamma strike above price for today's expiration. A common intraday ceiling."],
    ["odte","put",`${lab} put wall`, p(n.put_wall), "Biggest put-gamma strike below price for today's expiration. A common intraday floor."],
    ["flow","vol","Volume call wall", p(X.vol_call), "Strike above price where the most calls traded today. Shows where today's upside bets are concentrated; it moves during the session."],
    ["flow","vol","Volume put wall", p(X.vol_put), "Strike below price where the most puts traded today. Shows where today's hedging or downside bets are concentrated."],
    ["flow","oi","OI call wall", p(X.oi_call), "Strike above price with the most open calls as of yesterday's close. Large open positions that dealers may be hedging."],
    ["flow","oi","OI put wall", p(X.oi_put), "Strike below price with the most open puts as of yesterday's close."],
    ...(X.max_pain || []).slice(0, 2).map((m, i) => ["mp","mp",`Max pain ${m.expiration.slice(5)}`, m.price, i === 0 ? "Price where option holders lose the most at this expiration. Some traders watch for a drift toward it into the close; it is not a target." : "Max pain for the next expiration."]),
    ["range","em","Expected high today", a != null && d != null ? a + d : null, `One standard deviation above the previous close, priced from options. If options are priced right, about two days in three stay inside the band.${em.daily_method ? ` Vol: ${esc(em.daily_method)}${em.daily_iv_expiry ? `, the ${esc(em.daily_iv_expiry.slice(5))} expiry` : ""}.` : ""}`],
    ["range","em","Expected low today", a != null && d != null ? a - d : null, "One standard deviation below the previous close."],
    ["range","em",`Expected high this week`, a != null && wk != null ? a + wk : null, `The same range through ${esc((em.weekly_expiry||"").slice(5))}, this week's last expiration.`],
    ["range","em","Expected low this week", a != null && wk != null ? a - wk : null, "One standard deviation below, through this week's last expiration."],
  ];
  return out.filter(x => x[3] != null && isFinite(x[3]));
}

function renderLadder(L, X, ref, backup){
  if(!VIEWS.some(v => v[0] === view)) view = "all";
  $("filters").innerHTML = VIEWS.map(([k, t]) => `<button role="tab" aria-selected="${view === k}" data-v="${k}">${t}</button>`).join("");
  [...$("filters").children].forEach(b => b.onclick = () => { view = b.dataset.v; store.set("gex.view", view); render(); });
  const all = levels(L, X);
  const rows = all.filter(x => view === "all" || x[0] === view).sort((a, b) => b[3] - a[3]);
  // levels at the same price share one row: the first key level names it, the rest are listed under it
  const merged = [];
  for(const r of rows){
    const same = merged.find(m => Math.abs(m[0][3] - r[3]) < 0.005);
    if(same) same.push(r); else merged.push([r]);
  }
  let html = "", placed = false;
  for(const grp of merged){
    grp.sort((a, b) => (b[0] === "key") - (a[0] === "key"));
    const [g, kind, name, price] = grp[0], isKey = grp.some(x => x[0] === "key");
    if(!placed && price < ref){ html += nowRow(ref); placed = true; }
    const also = grp.slice(1).map(x => x[2]);
    html += `<div class="row${isKey ? " key" : ""}"><div class="rule" style="background:${KIND_COLOR[kind]}"></div>
      <div><div class="name">${esc(name)} ${isKey ? '<span class="badge">KEY</span>' : `<span class="kind">${esc(GROUPS.find(x => x[0] === g)[1])}</span>`}</div>${also.length ? `<div class="also">also ${also.map(esc).join(" · ")}</div>` : ""}<div class="desc">${grp.map(x => x[4]).join(" ")}</div></div>
      <div class="px"><span class="p">${num(price)}</span><span class="d">${signed(price - ref)}</span></div></div>`;
  }
  if(!placed) html += nowRow(ref);
  const missing = view === "all" || view === "key" ? KEY_NAMES.filter(n => !all.some(x => x[2] === n)) : [];
  $("ladder").innerHTML = (rows.length ? html : `<div class="expl">No levels in this group right now.</div>`)
    + (missing.length ? `<div class="expl">Not available right now: ${missing.map(esc).join(", ")}. ${KEY_WHY}${backup === "curve" && missing.includes("Largest -GEX strike") ? " One vol per expiry leaves out the largest -GEX strike: in a test against a full per-strike chain it was too far off." : ""}</div>` : "");
}
const KEY_NAMES = ["Zero gamma (est.)", "Call wall", "Put wall", "Largest +GEX strike", "Largest -GEX strike", "Absolute gamma strike"];
const KEY_WHY = "Zero gamma is shown only when the model finds a crossing near price; a wall is missing when no strike on that side has exposure.";
const nowRow = ref => `<div class="now"><span>PRICE ${num(ref)}</span></div>`;

function renderChart(w, s, L, ref){
  const m = w.result.mapped, f = m ? (p => p*m.mapping.factor + m.mapping.offset) : (p => p);
  // window: +/-3% of price, widened to include zero gamma and both walls (up to +/-8%)
  const keys = [pickP(L.zero_gamma), pickP(L.call_wall), pickP(L.put_wall)].filter(p => p != null && Math.abs(p / ref - 1) <= 0.08);
  const win = ref * 0.03, pad = ref * 0.004;
  const lo = Math.min(ref - win, ...keys.map(p => p - pad)), hi = Math.max(ref + win, ...keys.map(p => p + pad));
  const bars =w.result.by_strike.map(b => ({p:f(b.strike), k:b.strike, net:b.net})).filter(b => b.p >= lo && b.p <= hi);
  if(showTable){
    $("chartwrap").hidden = true; $("chartTable").hidden = false; $("tableToggle").textContent = "View as chart";
    $("chartTable").innerHTML = `<table><tr><th>Price</th><th>Strike (${esc(w.source)})</th><th>Net GEX per 1%</th></tr>${bars.slice().reverse().map(b => `<tr><td class="m">${num(b.p)}</td><td class="m">${num(b.k,0)}</td><td class="m" style="color:${b.net>=0?"var(--pos)":"var(--neg)"}">${money(b.net)}</td></tr>`).join("")}</table>`;
    return;
  }
  $("chartwrap").hidden = false; $("chartTable").hidden = true; $("tableToggle").textContent = "View as table";
  const svg = $("chart"), W = Math.max($("chartwrap").clientWidth, 280), H = 440, padL = 66, padR = 150, padT = 8, padB = 8;
  const y = p => padT + (hi - p) / (hi - lo) * (H - padT - padB);
  const mx = Math.max(1, ...bars.map(b => Math.abs(b.net)));
  const cx = padL + (W - padL - padR) / 2, xs = (W - padL - padR) / 2 - 4;
  const step = bars.length > 1 ? Math.min(...bars.slice(1).map((b, i) => Math.abs(b.p - bars[i].p)).filter(d => d > 0)) : win;
  const bh = Math.max(2, Math.min(12, step / (hi - lo) * (H - padT - padB) - 2));   // 2px surface gap between bars
  let g = "";
  for(let i = 0; i <= 6; i++){ const p = lo + (hi - lo) * i / 6; g += `<line x1="${padL}" x2="${W-padR}" y1="${y(p)}" y2="${y(p)}" stroke="rgba(var(--fg-rgb),.05)"/><text x="${padL-8}" y="${y(p)+4}" text-anchor="end">${num(p,0)}</text>`; }
  g += `<line x1="${cx}" x2="${cx}" y1="${padT}" y2="${H-padB}" stroke="rgba(var(--fg-rgb),.14)"/>`;
  bars.forEach((b, i) => {
    const len = Math.abs(b.net) / mx * xs, x = b.net >= 0 ? cx : cx - len;
    g += `<rect data-i="${i}" x="${x}" y="${y(b.p) - bh/2}" width="${Math.max(len, 1)}" height="${bh}" rx="${Math.min(3, bh / 2)}" fill="${b.net>=0?"var(--pos)":"var(--neg)"}" fill-opacity=".9"/>`;
  });
  const marks = [[ref, "Price", "var(--ink)", ""], [pickP(L.zero_gamma), "Zero gamma", "var(--zg)", "5 4"],
                 [pickP(L.call_wall), "Call wall", "var(--pos)", "2 3"], [pickP(L.put_wall), "Put wall", "var(--neg)", "2 3"],
                 [pickP(L.abs_gamma), "Abs gamma", "var(--ag)", "1 3"]]
    .filter(m => m[0] != null && m[0] >= lo && m[0] <= hi);
  marks.forEach(([p, , color, dash]) => { g += `<line x1="${padL}" x2="${W-padR}" y1="${y(p)}" y2="${y(p)}" stroke="${color}" stroke-width="1.5" ${dash ? `stroke-dasharray="${dash}"` : ""}/>`; });
  // labels sorted top to bottom and pushed apart so they never overlap
  let lastY = -1e9;
  marks.slice().sort((a, b) => y(a[0]) - y(b[0])).forEach(([p, name, color]) => {
    const ly = Math.max(y(p) + 4, lastY + 14); lastY = ly;
    g += `<text x="${W-padR+8}" y="${ly}" style="fill:${color}">${name} ${num(p,0)}</text>`;
  });
  svg.setAttribute("width", W); svg.setAttribute("height", H); svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = g;
  const tip = $("tip");
  svg.onmousemove = e => {
    const r = svg.getBoundingClientRect(), py = e.clientY - r.top;
    if(!bars.length) return;
    let best = 0; bars.forEach((b, i) => { if(Math.abs(y(b.p) - py) < Math.abs(y(bars[best].p) - py)) best = i; });
    const b = bars[best];
    tip.innerHTML = `${num(b.p)} <span class="c-ink3">(${esc(w.source)} ${num(b.k,0)})</span><br><span class="${b.net>=0? "c-pos" : "c-neg"}">${money(b.net)}</span> per 1%`;
    tipAt(tip, Math.min(e.clientX - r.left + 14, W - 190), (y(b.p) - 18));
  };
  svg.onmouseleave = () => { tip.classList.remove("on"); };
}

const POINT_VALUE = {NQ: 20, MNQ: 2, ES: 50, MES: 5};        // $ per index point per futures contract
function renderStats(w, s, L, X){
  const r = X.ratios || {}, em = X.expected_move || {}, g = X.greeks || {}, d = w.result.delta, f = w.result.mapped ? w.result.mapped.mapping.factor : 1;
  const nearExp = s.basket[0], near = (s.by_expiry || {})[nearExp], lab = (X.nearest && X.nearest.label) || "Nearest";
  const fut = L.futures_equiv_of_ref ?? s.ref_price, contract = fut * (POINT_VALUE[market] || 1);    // $ notional of one contract
  const ct = usd => usd == null || !isFinite(usd) ? null : usd / contract;
  const tile = (k, v, sub, color) => `<div class="stat"><div class="eyebrow">${k}</div><div class="v"${color ? ` style="color:${color}"` : ""}>${v}</div><div class="s">${sub}</div></div>`;
  // the levels a trader looks for first: each with its distance from price
  const p = v => v && typeof v === "object" ? v.price : v, emd = em.daily_points_fut ?? em.daily_points;
  const emc = em.anchor_fut ?? fut;                     // the range's centre: the same anchor the plan, ladder and levels use
  const away = v => v == null ? "" : `${num(Math.abs(v - fut), 0)} pts ${v >= fut ? "above" : "below"}${emd ? ` · ${num(Math.abs(v - fut) / emd, 1)}σ` : ""}`;
  const key = (k, v, color, why) => tile(k, v == null ? "-" : num(v), v == null ? "unavailable" + (why ? ": " + esc(why) : "") : away(v), v == null ? "" : color);
  const zgWhy = /^NO CROSSING/i.test(L.zero_gamma_status || s.zero_gamma_status || "") ? "no crossing near price" : L.zero_gamma_status || s.zero_gamma_status || "";
  $("keyStrip").innerHTML = key("Zero gamma (est.)", p(L.zero_gamma), "var(--zg)", zgWhy) + key("Call wall", p(L.call_wall), "var(--pos)")
    + key("Put wall", p(L.put_wall), "var(--neg)")
    + tile("Expected move today", emd == null ? "-" : "±" + num(emd, 0), emd == null ? "" : `${num(emc - emd, 0)} – ${num(emc + emd, 0)} ${em.anchor_label ? "· " + esc(em.anchor_label) : "(1σ)"}${bandNote(em) ? " · " + bandNote(em) : ""}`);   // ink: --em text read 4.4:1 in light
  const hedge = ct(s.net), charm = ct(g.charm_flow_usd_per_day), vanna = ct(g.vanna_usd_per_vol_pt == null ? null : -g.vanna_usd_per_vol_pt);
  const cts = x => num(Math.abs(x), 0) + " " + market;
  $("stats").innerHTML = [
    tile("Hedging per 1% move", hedge == null ? "-" : cts(hedge), hedge == null ? "" : hedge >= 0
      ? "dealers trade AGAINST a 1% move (sell rallies, buy dips), which calms price" : "dealers trade WITH a 1% move (buy rallies, sell dips), which adds fuel", hedge == null ? "" : hedge >= 0 ? "var(--pos)" : "var(--neg)"),
    tile("Charm flow per day", charm == null ? "-" : (charm >= 0 ? "Dealers buy " : "Dealers sell ") + cts(charm), "dealer hedging from time decay alone, strongest in the last 2 hours; can pull price toward big strikes into the close", charm == null ? "" : charm >= 0 ? "var(--pos)" : "var(--neg)"),
    tile("Vanna: if IV rises 1 pt", vanna == null ? "-" : (vanna >= 0 ? "Dealers buy " : "Dealers sell ") + cts(vanna), "dealer hedging if implied vol rises one point (the reverse if it falls); vol crushes after events often trigger this", vanna == null ? "" : vanna >= 0 ? "var(--pos)" : "var(--neg)"),
    tile("Zero gamma moved", !d || d.zero_gamma == null ? "-" : signed(d.zero_gamma * f) + " pts", `since the previous update${!d || d.net_change == null ? "" : "; net GEX " + money(d.net_change)}`, !d || d.zero_gamma == null ? "" : d.zero_gamma >= 0 ? "var(--pos)" : "var(--neg)"),
    tile("Put / call OI", r.pc_oi == null ? "-" : num(r.pc_oi), "open puts per open call; above 1 = more puts held"),
    tile("Put / call volume", r.pc_volume == null ? "-" : num(r.pc_volume), "puts traded per call today; jumps on hedging days"),
    tile("ATM implied vol", em.daily_iv == null ? "-" : num(em.daily_iv * 100, 1) + "%", "annualized, next expiration; higher = bigger expected swings"),
    tile(`${esc(lab)} share of gamma`, near && s.gross ? num(100 * near.abs / s.gross, 0) + "%" : "-", "how much of all gamma expires next; high = levels can shift fast"),
  ].join("");
}

const BIAS_FLIP = 0.75, GAUGE_MAX = 2;      // the score that makes a call (gexsys/bias.py), and where the gauge ends
const whole = t => t.replace(/\d{1,3}(?:,\d{3})+\.\d\d(?!\d)/g, x => num(Number(x.replace(/,/g, "")), 0));      // index levels in a sentence, to the point
const BIAS_COLOR = {Bullish: "var(--pos)", Bearish: "var(--neg)", Neutral: "var(--zg)"};
// CFTC positioning: fetched once per page load, it only changes weekly
let cot = null, cotAsked = false;
async function loadCot(){
  if(cotAsked) return;
  cotAsked = true;
  try { cot = await (await fetchFresh(API.positioning)).json(); renderCot(); } catch(e){ cotAsked = false; }
}
function renderCot(){
  const s = ((cot || {}).markets || {})[market];
  $("cotCard").hidden = !s;
  if(!s) return;
  const when = new Date(s.asof + "T12:00:00Z").toLocaleDateString("en-US", {month: "short", day: "numeric", timeZone: "UTC"});
  $("cotSub").textContent = `${s.contract} · as of ${when}`;
  const n = v => (v > 0 ? "+" : "") + Math.round(v).toLocaleString("en-US");
  $("cotBody").innerHTML = `<table class="trk-table"><tr><th>Group</th><th>Net</th><th>Week</th><th>Rank</th><th>Reading</th></tr>
    ${s.groups.map(g => `<tr><td>${esc(g.name)}</td><td class="m">${n(g.net)}</td><td class="m">${n(g.change)}</td><td class="m"><span class="rk"><i style="width:${Math.max(0, Math.min(100, g.rank))}%"></i></span><b>${num(g.rank, 0)}%</b></td><td class="trk-mean">${esc(g.label)}</td></tr>`).join("")}</table>`;
}
// no cash session today (weekend, holiday): the card shows the latest bias and says so
const biasDay = () => ({"no cash session today": "Latest bias, no session today", "after the close": "Latest bias, after the close"})[sessionPhase(new Date(), data && data.calendar).phase] || "Today's bias";
// the bias's own graded record beside every call (project review, 12 Dec 2026: it was right 26% of 19 calls against a
// 68% always-the-common-direction baseline, yet shown as plain guidance)
function biasRecord(){
  const S = trk && trk.stats && (trk.stats[market] || trk.stats.ALL), bi = S && S.bias;
  if(!bi || !bi.n || bi.rate == null) return null;
  const below = bi.baseline != null && bi.rate <= bi.baseline;
  return {below, text: `${below ? "No edge so far: " : "Track record: "}right ${pct(bi.rate)} (${bi.k} of ${bi.n} calls) · always picking the more common direction: ${pct(bi.baseline)}`};
}
function renderBias(w){
  loadCot(); renderCot();
  const b = w.result.bias, old = oldDay(w.result.summary.asof), dayLab = old ? `Bias from ${old}, an earlier session` : biasDay();
  if(!b){ $("biasCard").innerHTML = `<div class="eyebrow">${esc(dayLab)}</div><div>${stateHtml("empty", "No plan: no pre-open reading", `(${w.result.summary.status === "UNAVAILABLE" ? "the last calculation was unavailable: see Data health" : "this reading has no expected move"}). It appears with the next refresh that has levels and an expected move.`)}</div>`; return; }
  const col = BIAS_COLOR[b.bias], ref = b.ref;
  const tm = iso => new Date(iso).toLocaleTimeString("en-US", {...ET, hour:"numeric", minute:"2-digit"});
  const card = $("biasCard").parentElement; card.classList.add("accent"); card.style.setProperty("--accent", col);
  const sg = v => (v > 0 ? "+" : v < 0 ? "\u2212" : "") + num(Math.abs(v)), at = v => 50 + 50 * Math.max(-1, Math.min(1, v / GAUGE_MAX));
  const drift = b.target - ref;
  const lean = {Bullish: "Positioning leans up.", Bearish: "Positioning leans down.", Neutral: "No directional lean."}[b.bias];
  const moves = {positive: "Moves are likely to be capped (positive gamma).", negative: "Moves are likely to extend (negative gamma)."}[b.side] || "Price is at the flip: the day type depends on which side of zero gamma it holds.";
  $("biasCard").innerHTML = `<div class="eyebrow">${dayLab} (positioning model)${esc(refAt(w.result.summary.asof))}</div>
    <div class="bv-top">
      <div class="bv-call"><div class="regime"><span class="tag" style="border-color:${col}">${b.bias === "Bullish" ? "▲" : b.bias === "Bearish" ? "▼" : "◆"}</span><span style="color:${col}">${b.bias}</span><span class="chip">${b.confidence} confidence</span></div>
        ${(r => r ? `<div class="bv-rec${r.below ? " c-warn" : ""}">${esc(r.text)}</div>` : "")(biasRecord())}
        <div class="bv-day"><span>Day type</span><b>${esc(b.day_type)}</b></div></div>
      <div class="bv-gauge" role="img" aria-label="Score ${sg(b.score)}. Bearish at ${sg(-BIAS_FLIP)} or less, bullish at ${sg(BIAS_FLIP)} or more.">
        <div class="bv-ends"><span>Bearish</span><b>Score <em style="color:${col}">${sg(b.score)}</em></b><span>Bullish</span></div>
        <div class="bv-track"><i class="neg" style="width:${at(-BIAS_FLIP)}%"></i><i class="pos" style="left:${at(BIAS_FLIP)}%"></i><u></u><b style="left:${at(b.score)}%;background:${col}"></b></div>
        <div class="bv-scale"><span style="left:${at(-BIAS_FLIP)}%">${sg(-BIAS_FLIP)}</span><span style="left:50%">0</span><span style="left:${at(BIAS_FLIP)}%">${sg(BIAS_FLIP)}</span></div>
      </div>
    </div>
    <div class="bv-line">${lean} ${moves}</div>
    <div class="bv-facts"><div><span>Base case by the close</span><b>${num(b.target, 0)}</b><em>${Math.abs(drift) < 0.5 ? "no drift expected" : signed(drift, 0) + " pts from " + num(ref, 0)}</em></div>
      <div><span>Model range</span><b>${num(b.range[0], 0)} – ${num(b.range[1], 0)}</b><em>the 1σ move ±${num(b.expected_move, 0)} pts, scaled for the gamma side</em></div></div>`;
  $("biasSummary").textContent = "";                                    // the strip above says it; replay puts its own hint here
  const asofTxt = new Date(w.result.summary.asof).toLocaleString("en-US", {...ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}) + " ET";
  $("biasWhen").textContent = old ? `From the ${old} reading (${asofTxt}): not the current session's`
    : b.session.live ? `Session in progress · calculated ${ago(w.result.summary.asof)}` : `Plan for the ${new Date(b.session.open).toLocaleDateString("en-US", {...ET, weekday:"long", month:"short", day:"numeric"})} session · data as of ${asofTxt}`;
  const day = b.factors.filter(f => f.name === "Gamma side"), dir = b.factors.filter(f => f.name !== "Gamma side");
  $("biasFactors").innerHTML = day.map(f => `<div class="fx-day"><span>${esc(b.day_type)}</span>${esc(whole(f.why))}. This sets the day type, not the direction.</div>`).join("")
    + dir.map(f => { const c = f.score > 0 ? "var(--pos)" : f.score < 0 ? "var(--neg)" : "var(--ink3)", wd = 50 * Math.min(1, Math.abs(f.score));
      return `<div class="fx"><span class="fx-n">${esc(f.name)}</span><span class="fx-bar"><i style="width:${wd}%;${f.score < 0 ? "right" : "left"}:50%;background:${c}"></i></span><b style="color:${c}">${sg(f.score)}</b><span class="fx-why">${esc(whole(f.why))}</span></div>`; }).join("")
    + (dir.length ? `<div class="fx fx-sum"><span class="fx-n">Score</span><span class="fx-bar"></span><b style="color:${col}">${sg(b.score)}</b><span class="fx-why">The leans added up. ${sg(BIAS_FLIP)} or more is bullish, ${sg(-BIAS_FLIP)} or less is bearish, anything between is neutral.</span></div>`
      : `<div>${stateHtml("empty", "No directional factor today", "Nothing in today's positioning leans either way, so the score is 0 and the bias is neutral.")}</div>`);
  rpSync(b, col);
}

const BIAS_SHORT = {"Call wall": "CW", "Put wall": "PW", "Zero gamma": "ZG", "Abs gamma": "AG", "Max pain 0DTE": "MP", "Base case": "Base"};
const BIAS_LC = {"Call wall": "var(--pos)", "Put wall": "var(--neg)", "Zero gamma": "var(--zg)", "Abs gamma": "var(--ag)", "Max pain 0DTE": "var(--mp)"};
function drawBias(b, col){
  const svg = $("biasChart"), W = Math.max($("biasWrap").clientWidth, 280), H = 420, padT = 14, padB = 30;
  const narrow = W < 520, padL = narrow ? 50 : 70, padR = narrow ? 92 : 132;                // phones: short names, more plot
  const SHORT = BIAS_SHORT;
  const nm = n => narrow ? SHORT[n] || n : n;
  const lv = Object.entries(b.levels || {}).filter(([, p]) => Math.abs(p - b.ref) <= 1.6 * b.expected_move);
  const ys = [...b.cone.flatMap(c => [c[1], c[2]]), ...b.path.map(p => p[1]), ...b.range, ...lv.map(([, p]) => p)];
  const lo = Math.min(...ys) - b.expected_move * 0.08, hi = Math.max(...ys) + b.expected_move * 0.08, T = b.session.minutes;
  const x = m => padL + m / T * (W - padL - padR), y = p => padT + (hi - p) / (hi - lo) * (H - padT - padB);
  const open = new Date(b.session.open);
  const clock = m => new Date(open.getTime() + m * 60000).toLocaleTimeString("en-US", {...ET, hour:"numeric", minute:"2-digit"});
  let g = "";
  for(let i = 0; i <= 6; i++){ const p = lo + (hi - lo) * i / 6; g += `<line x1="${padL}" x2="${W-padR}" y1="${y(p)}" y2="${y(p)}" stroke="var(--line)"/><text x="${padL-8}" y="${y(p)+4}" text-anchor="end">${num(p,0)}</text>`; }
  const every = [60, 120, 180].find(s => (W - padL - padR) * s / T >= (narrow ? 44 : 64)) || 180;     // ticks that never collide
  for(let m = 30; m <= T; m += every){ g += `<line x1="${x(m)}" x2="${x(m)}" y1="${padT}" y2="${H-padB}" stroke="var(--line)"/><text x="${x(m)}" y="${H-10}" text-anchor="middle">${narrow ? clock(m).replace(":00", "") : clock(m)}</text>`; }
  // range band and cone
  g += `<rect x="${x(b.session.start_minute)}" y="${y(b.range[1])}" width="${x(T) - x(b.session.start_minute)}" height="${y(b.range[0]) - y(b.range[1])}" fill="${col}" opacity=".06"/>`;
  g += `<polygon points="${b.cone.map(c => `${x(c[0])},${y(c[2])}`).join(" ")} ${b.cone.slice().reverse().map(c => `${x(c[0])},${y(c[1])}`).join(" ")}" fill="${col}" fill-opacity=".1" stroke="${col}" stroke-opacity=".5" stroke-width="1"/>`;
  // key levels with collision-free labels
  const LC = BIAS_LC;
  lv.forEach(([n, p]) => { g += `<line x1="${padL}" x2="${W-padR}" y1="${y(p)}" y2="${y(p)}" stroke="${LC[n]}" stroke-width="1.3" stroke-dasharray="${n === "Zero gamma" ? "6 4" : "2 3"}"/>`; });
  // levels at the same (rounded) price share one label: "Put wall · Abs gamma 7,021"
  const merged = list => Object.values(list.reduce((acc, [n, p]) => {
    const k = num(p, 0);
    (acc[k] = acc[k] || {p, names: [], color: LC[n]}).names.push(n);
    return acc;
  }, {}));
  const fits = t => t.length * 6.4 <= padR - 12;          // ~6.4 px a character at the chart's 11 px font
  const named = (names, p) => { const t = `${names.map(nm).join(" · ")} ${num(p,0)}`; return fits(t) ? t : `${names.map(n => SHORT[n] || n).join(" · ")} ${num(p,0)}`; };
  const labels = [...merged(lv).map(m => [m.p, named(m.names, m.p), m.color]), [b.target, named(["Base case"], b.target), col]];
  let last = -1e9;
  labels.sort((a, c) => y(a[0]) - y(c[0])).forEach(([p, t, c]) => { const ly = Math.max(y(p) + 4, last + 14); last = ly; g += `<text x="${W-padR+8}" y="${ly}" style="fill:${c}">${esc(t)}</text>`; });
  // levels too far away to draw at this scale: named at the edge they lie beyond (farthest outermost), with their distance
  const off = merged(Object.entries(b.levels || {}).filter(([n, p]) => p != null && !lv.some(([m]) => m === n))).sort((a, c) => c.p - a.p);
  // text inside the plot sits on a plate, so no level line runs through it
  const tag = (X, ly, t, fill, end) => { const w = t.length * 6.4 + 8; return `<rect x="${end ? X - w + 4 : X - 4}" y="${ly - 10}" width="${w}" height="13" rx="2" fill="var(--panel)"/><text x="${X}" y="${ly}"${end ? ' text-anchor="end"' : ""} style="fill:${fill}">${esc(t)}</text>`; };
  const edge = (m, ly, arrow) => tag(W - padR - 6, ly, `${arrow} ${m.names.map(nm).join(" · ")} ${num(m.p,0)} (${m.p > b.ref ? "+" : ""}${num(m.p - b.ref,0)})`, m.color, true);
  off.filter(m => m.p > b.ref).forEach((m, i) => { g += edge(m, padT + 12 + (i + (narrow ? 1 : 0)) * 14, "↑"); });     // phones: under the "open" tag
  off.filter(m => m.p <= b.ref).reverse().forEach((m, i) => { g += edge(m, H - padB - 8 - i * 14, "↓"); });
  // path, start and now markers
  g += `<polyline fill="none" stroke="${col}" stroke-width="2.5" stroke-linejoin="round" points="${b.path.map(p => `${x(p[0])},${y(p[1])}`).join(" ")}"/>`;
  const s0 = b.path[0];
  g += `<circle cx="${x(s0[0])}" cy="${y(s0[1])}" r="5" fill="${col}" stroke="var(--panel)" stroke-width="2"/>`;
  if(b.session.live) g += `<line x1="${x(s0[0])}" x2="${x(s0[0])}" y1="${padT}" y2="${H-padB}" stroke="var(--ink3)" stroke-dasharray="3 3"/>` + tag(x(s0[0]) + 6, padT + 12, "now", "var(--ink2)");
  else g += tag(x(0) + 6, padT + 12, "open", "var(--ink2)");
  const pe = b.path.at(-1);
  g += `<circle cx="${x(pe[0])}" cy="${y(pe[1])}" r="4" fill="var(--panel)" stroke="${col}" stroke-width="2"/>`;
  svg.setAttribute("width", W); svg.setAttribute("height", H); svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = g;
  $("pathSw").style.background = col; $("coneSw").style.background = col;
  document.querySelectorAll("#biasLegend [data-lv]").forEach(el => { el.hidden = !(lv.some(([n]) => n === el.dataset.lv) || off.some(m => m.names.includes(el.dataset.lv))); });   // only what is shown
  const tip = $("biasTip");
  svg.onmousemove = e => {
    const r = svg.getBoundingClientRect(), mx = (e.clientX - r.left - padL) / (W - padL - padR) * T;
    let i = 0; b.path.forEach((p, k) => { if(Math.abs(p[0] - mx) < Math.abs(b.path[i][0] - mx)) i = k; });
    const p = b.path[i], c = b.cone[i];
    tip.innerHTML = `${clock(p[0])} ET<br>Base case <b style="color:${col}">${num(p[1], 0)}</b><br><span class="c-ink3">1σ ${num(c[1],0)} – ${num(c[2],0)}</span>`;
    tipAt(tip, Math.min(x(p[0]) + 12, W - 170), (y(p[1]) - 30));
  };
  svg.onmouseleave = () => { tip.classList.remove("on"); };
}

// ---------- Regime by half-hour: the levels ledger's rows (gexpro/ledger.py view), the shown source, its last five
// days. A cell is one paste slot, coloured by the regime of the newest calculation at or before it (the row's `calc`,
// never the paste: no look-ahead); a slot not yet due is not drawn. Darker = more net gamma, against the largest shown.
const lg = {m: null, d: null, at: 0, wait: null};
const lgUrl = m => STATIC ? `data/ledger-${m}.json` : `/api/ledger?market=${encodeURIComponent(m)}`;
const lgDay = d => new Date(d + "T12:00:00Z").toLocaleDateString("en-US", {weekday: "short", month: "short", day: "numeric", timeZone: "UTC"});
async function loadLedger(){
  const m = market;
  if(lg.m === m && lg.d && Date.now() - lg.at < 60e3) return renderLedger();
  if(lg.m !== m && lg.wait !== m){                       // another market's cells never stay up under this one
    $("lgSub").textContent = "";
    $("lgBody").innerHTML = `<div class="skeleton">Loading</div>`;
  }
  if(lg.wait === m) return;                              // one request at a time per market
  lg.wait = m;
  let d;
  try { const r = await fetchFresh(lgUrl(m)); d = r.ok ? await r.json() : {error: `the levels ledger answered HTTP ${r.status}`}; }
  catch(e){ d = {error: "the levels ledger did not answer"}; }
  lg.wait = null;
  if(m !== market) return;
  Object.assign(lg, {m, d, at: Date.now()});
  renderLedger();
}
function lgTip(r, src){
  const t = `${lgDay(r.slot.slice(0, 10))} ${etTime(r.slot)} ET`;
  if(!r.calc) return `${t} · no levels: ${r.why || "no calculation"}`;
  const c = r.calc, z = (c.levels || {}).zero_gamma;
  const word = {POSITIVE: "positive gamma", NEGATIVE: "negative gamma", INDETERMINATE: "no clear regime"}[c.regime] || "regime unknown";
  return `${t} · ${word} · net ${money(c.net)} per 1%`
    + (z ? ` · zero gamma ${num(z.index, 0)}${z.fut != null ? ` (futures ${num(z.fut, 2)})` : ""}` : "")
    + ` · ${src}, calculated ${etTime(c.asof)} ET` + (c.cloud ? `, from the cloud capture${c.sealed ? ", sealed by GitHub" : ""}` : "")
    + (r.rebuilt ? " · row written after its slot, from the saved calculations" : "");
}
function renderLedger(){
  const L = lg.d, body = $("lgBody");
  if(lg.m !== market) return;
  if(!L || L.error || !(L.days || []).length){
    $("lgSub").textContent = "";
    body.innerHTML = `<div class="expl">Unavailable: ${esc(L ? L.error || L.why || "no ledger day yet" : "loading")}.</div>`;
    return;
  }
  const rows = L.days.flatMap(d => d.rows), got = rows.filter(r => r.calc);
  const mx = Math.max(1, ...got.map(r => Math.abs(r.calc.net || 0)));
  const n = Math.max(...L.days.map(d => d.slots));
  const src = `${L.source} (${L.where})`;
  $("lgSub").textContent = `${L.source} · ${L.where} · ${got.length} of ${rows.length} half-hours with levels · as of ${got.length ? `${lgDay(got[got.length - 1].slot.slice(0, 10))} ${etTime(got[got.length - 1].slot)} ET` : "-"}`;
  const cell = r => {                                     // three shades: under a third, under two thirds, the rest
    const c = r.calc, k = !c ? "none" : ({POSITIVE: "pos", NEGATIVE: "neg"})[c.regime] || "ind";
    const f = c && k !== "ind" ? Math.abs(c.net || 0) / mx : 1, s = f < 1 / 3 ? " s1" : f < 2 / 3 ? " s2" : "";
    return `<i class="lg-c ${k}${s}${r.cash ? " cash" : ""}" title="${esc(lgTip(r, src))}"></i>`;
  };
  const pad = d => `<i class="lg-c pad"></i>`.repeat(Math.max(0, n - d.rows.length));   // slots not due yet: blank
  const full = L.days.find(d => d.slots === n && d.rows.length === n) || L.days[L.days.length - 1];
  const marks = full.rows.map((r, i) => {
    const h = new Date(r.slot).toLocaleTimeString("en-US", {...ET, hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
    const first = r.cash && !(full.rows[i - 1] || {}).cash, lastCash = r.cash && !(full.rows[i + 1] || {}).cash;
    return `<span>${/^(00|06|12|18):00$/.test(h) || first || lastCash ? etTime(r.slot).replace(":00", "") : ""}</span>`;
  }).join("");
  body.innerHTML = `<div class="lg">`
    + L.days.map(d => `<div class="lg-row"><span class="lg-day">${lgDay(d.day)}</span><div class="lg-cells">${d.rows.map(cell).join("")}${pad(d)}</div></div>`).join("")
    + `<div class="lg-row lg-axis"><span class="lg-day"></span><div class="lg-cells">${marks}</div></div></div>`
    + `<div class="lg-legend"><span><i class="lg-c pos"></i>Positive gamma</span><span><i class="lg-c neg"></i>Negative gamma</span>`
    + (got.some(r => !({POSITIVE: 1, NEGATIVE: 1})[r.calc.regime]) ? `<span><i class="lg-c ind"></i>No clear regime</span>` : "")
    + `<span><i class="lg-c none"></i>No levels saved (hover for why)</span><span>Underline: the cash session · darker: more net gamma</span></div>`;
}

// ---------- Bias replay: the session's levels as the site had them, minute by minute (gexsys/timeline.py).
// Nothing after the slider's minute is drawn or used: not price, not a level, not the axis range. At the right end
// ("Live") the chart is drawBias's own, untouched.
const rp = {tl: null, key: null, ver: null, stale: true, min: null, b: null, col: null, busy: null, empty: false, idx: -1};
const RP_GAP_S = 600;                   // no saved snapshot for 10 minutes: the page says the levels are held
const rpUrl = () => STATIC ? `data/bias-history-${market}.json` : `/api/bias-history?market=${encodeURIComponent(market)}`;
const rpTime = (tl, sec) => new Date(Date.parse(tl.session.open) + sec * 1000).toLocaleTimeString("en-US", {...ET, hour: "numeric", minute: "2-digit"});
const rpDay = tl => new Date(tl.session.open).toLocaleDateString("en-US", {...ET, weekday: "short", month: "short", day: "numeric"});

function rpSync(b, col){
  rp.b = b; rp.col = col;
  if(rp.key !== market) Object.assign(rp, {tl: null, key: market, stale: true, min: null, empty: false, idx: -1});
  if(data && rp.ver !== data.now){ rp.ver = data.now; rp.stale = true; }       // a new refresh: fetch again when needed
  $("biasReplay").hidden = rp.empty;
  if(rp.min == null) return rpLive(true);
  rpLoad().then(() => { if(rp.min != null){ rpBounds(); drawReplay(); } });     // scrubbing: the slider stays put
  rpMode(false);
  drawReplay();
}
async function rpLoad(){
  if(rp.tl && !rp.stale) return rp.tl;
  if(!rp.busy) rp.busy = (async () => {
    const want = market;
    try {
      const tl = await (await fetchFresh(rpUrl())).json();
      if(want === market){ rp.tl = tl; rp.stale = false; rp.empty = !tl.rows.length; rpMarks(); }
    } catch(e){ /* keep the copy we have */ }
    finally { rp.busy = null; }
  })();
  await rp.busy;
  return rp.tl;
}
function rpBounds(){
  const s = $("rpSlider"), tl = rp.tl;
  if(!tl) return;
  s.max = Math.max(1, tl.session.now_minute);
  if(rp.min != null && rp.min >= +s.max) rp.min = +s.max - 1;
  rpFill();
}
function rpFill(){ const s = $("rpSlider"); s.style.setProperty("--p", (100 * s.value / (s.max || 1)) + "%"); }
function rpMarks(){
  const tl = rp.tl, max = Math.max(1, tl.session.now_minute), at = m => `${Math.min(100, 100 * m / max)}%`;
  let h = tl.rows.filter(r => r.at(-1)).map(r => `<b style="left:${at(r[0])}"></b>`).join("");      // options levels that moved
  const seen = tl.seen.filter(sv => sv >= 0).concat([tl.session.now_minute * 60]);
  for(let k = 1; k < seen.length; k++) if(seen[k] - seen[k - 1] > RP_GAP_S)
    h += `<s style="left:${at(seen[k - 1] / 60)};width:${Math.min(100, 100 * (seen[k] - seen[k - 1]) / 60 / max)}%"></s>`;
  $("rpMarks").innerHTML = h;
  $("biasReplay").hidden = rp.empty;
}
const RP_TEXT = {};                     // the chart card's own words, put back on Live
function rpMode(live){
  const h = $("biasWhen").parentElement.querySelector("h2"), foot = $("biasLegend").nextElementSibling;
  if(!RP_TEXT.h) Object.assign(RP_TEXT, {h: h.textContent, foot: foot.textContent});
  h.textContent = live ? RP_TEXT.h : "The session as it happened";
  foot.textContent = live ? RP_TEXT.foot : "Each line is where the site had that level at the time (faint: earlier values). Levels come from the options data saved at the time, placed at the minute they were fetched; nothing after the cursor is shown.";
  if(!live && rp.tl){
    $("biasWhen").textContent = `Replay · ${rpDay(rp.tl)} · saved snapshots${rp.tl.estimated ? " · futures mapping estimated" : ""}`;
    $("biasSummary").textContent = "Drag the slider, or use ← → (Shift for 15 minutes). Live or End returns to now.";
  }
  $("rpLive").setAttribute("aria-pressed", live);
  $("biasReplay").classList.toggle("on", !live);
  document.querySelectorAll("#biasLegend [data-live]").forEach(el => { el.hidden = !live; });
  document.querySelectorAll("#biasLegend [data-rp]").forEach(el => { el.hidden = live; });
  $("biasChart").setAttribute("aria-label", live ? "Illustrative path for the session with expected-move cone and key levels"
    : "Replay: futures price and the key levels as they were at the chosen minute");
}
function rpLive(fromRender){
  const s = $("rpSlider"), b = rp.b;
  rp.min = null; rp.idx = -1;
  s.max = rp.tl && !rp.stale ? Math.max(1, rp.tl.session.now_minute)
    : b.session.live ? Math.max(1, Math.floor((Date.now() - Date.parse(b.session.open)) / 60000)) : 390;
  s.value = s.max; s.setAttribute("aria-valuetext", "Live"); rpFill(); rpMode(true);
  $("rpRead").textContent = `Drag to replay ${b.session.live ? "today's session" : "the last session"}${b.via ? ` (from the ${b.via}: this PC saw less of it)` : ""}`;
  if(fromRender) drawBias(b, rp.col);
  else renderBias(curW());
}
// one redraw per screen frame, however many input events a drag sends
let rpFrame = 0;
const rpDraw = () => { if(!rpFrame) rpFrame = requestAnimationFrame(() => { rpFrame = 0; drawReplay(); }); };
async function rpInput(){
  const s = $("rpSlider");
  rpFill();
  if(+s.value >= +s.max) return rpLive();
  rp.min = +s.value;
  if(!rp.tl){
    $("rpRead").innerHTML = `<span class="skeleton sk-line">Loading the session</span>`;
    await rpLoad();
    if(!rp.tl || rp.empty){ rp.min = null; $("biasReplay").hidden = true; return renderBias(curW()); }
    rpBounds();
    if(rp.min == null) return;
  } else if(rp.stale) rpLoad().then(() => { if(rp.min != null){ rpBounds(); rpDraw(); } });   // keep dragging on the copy we have
  if(!$("biasReplay").classList.contains("on")) rpMode(false);
  rpDraw();
}

function drawReplay(){
  const tl = rp.tl, m = rp.min, col = rp.col;
  if(!tl || m == null) return;
  const svg = $("biasChart"), W = Math.max($("biasWrap").clientWidth, 280), H = 420, padT = 14, padB = 30;
  const narrow = W < 520, padL = narrow ? 50 : 70, padR = narrow ? 92 : 132, T = tl.session.minutes;
  const nm = n => narrow ? BIAS_SHORT[n] || n : n;
  const rows = tl.rows, cols = tl.cols;
  let i = -1;
  while(i + 1 < rows.length && rows[i + 1][0] <= m) i++;
  const cur = i >= 0 ? rows[i] : null;
  const px = tl.price.filter(p => p[0] + 1 <= m);                       // bars closed by the slider's minute
  const ref = px.length ? px.at(-1)[1] : cur ? cur.slice(1, -2).find(v => v != null) : null;
  const seen = tl.seen.filter(sv => sv <= m * 60).at(-1);
  const age = seen == null ? null : m * 60 - Math.max(0, seen);
  // readout
  $("rpSlider").setAttribute("aria-valuetext", `${rpTime(tl, m * 60)} Eastern`);
  $("rpRead").innerHTML = `<b>${rpTime(tl, m * 60)}</b> · ` + (seen == null ? "no levels yet" : age > RP_GAP_S ? `levels as of ${rpTime(tl, seen)}` : `levels ${rpTime(tl, seen)}`);
  if(ref == null){
    svg.innerHTML = `<text class="f-ink3" x="${W / 2}" y="${H / 2}" text-anchor="middle">Nothing saved yet at this time</text>`;
    return;
  }
  // the price axis: only what was known by m. It is held steady while dragging: levels count when they are near the
  // price range so far (which only widens as the session goes on), and the ends snap to round grid steps, so the
  // scale changes only when price or a level crosses a gridline, not every minute
  const p0 = px.length ? px[0][1] : ref, pmin = px.length ? Math.min(...px.map(p => p[1])) : ref, pmax = px.length ? Math.max(...px.map(p => p[1])) : ref;
  const reach = p0 * 0.012, near = v => v != null && v >= pmin - reach && v <= pmax + reach;
  let lo = pmin, hi = pmax;
  for(let k = 0; k <= i; k++) cols.forEach((n, c) => { const v = rows[k][c + 1]; if(near(v)){ lo = Math.min(lo, v); hi = Math.max(hi, v); } });
  const raw = Math.max(hi - lo, p0 * 0.004) / 5, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(f => f * mag).find(st => st >= raw);
  lo = Math.floor((lo - step * 0.25) / step) * step; hi = Math.ceil((hi + step * 0.25) / step) * step;
  const x = mm => padL + mm / T * (W - padL - padR), y = p => padT + (hi - p) / (hi - lo) * (H - padT - padB);
  const clock = mm => rpTime(tl, mm * 60);
  let g = `<defs><clipPath id="rpClip"><rect x="${padL}" y="${padT}" width="${W - padL - padR}" height="${H - padT - padB}"/></clipPath>` +
    `<pattern id="rpHatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><line x1="0" y1="0" x2="0" y2="6" stroke="var(--line2)" stroke-width="1"/></pattern></defs>`;
  for(let p = lo; p <= hi + step / 2; p += step){ g += `<line x1="${padL}" x2="${W-padR}" y1="${y(p)}" y2="${y(p)}" stroke="var(--line)"/><text x="${padL-8}" y="${y(p)+4}" text-anchor="end">${num(p, step < 1 ? 2 : 0)}</text>`; }
  const every = [60, 120, 180].find(sp => (W - padL - padR) * sp / T >= (narrow ? 44 : 64)) || 180;
  for(let mm = 30; mm <= T; mm += every){ g += `<line x1="${x(mm)}" x2="${x(mm)}" y1="${padT}" y2="${H-padB}" stroke="var(--line)"/><text x="${x(mm)}" y="${H-10}" text-anchor="middle">${narrow ? clock(mm).replace(":00", "") : clock(mm)}</text>`; }
  // after m: not known yet, so nothing is drawn there
  if(m < T) g += `<rect x="${x(m)}" y="${padT}" width="${x(T) - x(m)}" height="${H - padT - padB}" fill="url(#rpHatch)" opacity=".7"/>`;
  // each level's history up to m: faint steps, the value in force at m solid (it flashes when it has just changed)
  let body = "";
  cols.forEach((n, c) => {
    let d = "", seg = "";
    for(let k = 0; k <= i; k++){
      const v = rows[k][c + 1], pv = k ? rows[k - 1][c + 1] : null, x0 = x(rows[k][0]), x1 = x(k < i ? rows[k + 1][0] : m);
      if(v == null) continue;
      if(pv != null && pv !== v) d += `M${x0},${y(pv)}V${y(v)}`;
      if(k < i) d += `M${x0},${y(v)}H${x1}`; else seg = `M${x0},${y(v)}H${x1}`;
    }
    const moved = i > 0 && rows[i][c + 1] != null && (rows[i].at(-1) & (1 << c)) && rp.idx !== i;
    const dash = n === "Zero gamma" ? "6 4" : "2 3";
    if(d) body += `<path d="${d}" fill="none" stroke="${BIAS_LC[n]}" stroke-width="1.1" stroke-dasharray="${dash}" opacity=".45"/>`;
    if(seg) body += `<path d="${seg}" fill="none" stroke="${BIAS_LC[n]}" stroke-width="1.6" stroke-dasharray="${dash}"${moved ? ' class="rp-flash"' : ""}/>`;
  });
  if(px.length > 1) body += `<polyline fill="none" stroke="var(--ink)" stroke-width="1.6" stroke-linejoin="round" points="${px.map(p => `${x(p[0] + 1)},${y(p[1])}`).join(" ")}"/>`;
  g += `<g clip-path="url(#rpClip)">${body}</g>`;
  // the cursor at m
  g += `<line x1="${x(m)}" x2="${x(m)}" y1="${padT}" y2="${H-padB}" stroke="${col}" stroke-width="1.2"/>`;
  if(px.length) g += `<circle cx="${x(px.at(-1)[0] + 1)}" cy="${y(ref)}" r="4" fill="var(--ink)" stroke="var(--panel)" stroke-width="2"/>`;
  g += `<text class="f-ink2" x="${Math.min(x(m) + 6, W - padR - 44)}" y="${padT + 12}">${esc(clock(m))}</text>`;
  if(age != null && age > RP_GAP_S) g += `<text class="f-ink3" x="${padL + 8}" y="${padT + 12}">levels held since ${esc(rpTime(tl, seen))}: no newer ones were saved</text>`;
  // labels: the values in force at m (same-price levels share one), with the last change if it is under 15 min old
  const lastMove = c => {
    for(let k = i; k > 0; k--) if(rows[k].at(-1) & (1 << c))           // the options level moved, not just the basis
      return m - rows[k][0] <= 15 && rows[k - 1][c + 1] != null && rows[k][c + 1] != null ? rows[k][c + 1] - rows[k - 1][c + 1] || null : null;
    return null;
  };
  const live = cur ? cols.map((n, c) => [n, cur[c + 1], c]).filter(([, v]) => v != null) : [];
  const groups = list => Object.values(list.reduce((acc, [n, p, c]) => {
    const k = num(p, 0), d = lastMove(c);
    (acc[k] = acc[k] || {p, names: [], color: BIAS_LC[n], mv: null}).names.push(n);
    if(d) acc[k].mv = d;
    return acc;
  }, {}));
  const onChart = v => near(v) && v >= lo && v <= hi;
  const inn = groups(live.filter(([, v]) => onChart(v))), out = groups(live.filter(([, v]) => !onChart(v))).sort((a, c) => c.p - a.p);
  let last = -1e9;
  inn.sort((a, c) => y(a.p) - y(c.p)).forEach(gp => {
    const ly = Math.max(y(gp.p) + 4, last + 14); last = ly;
    const mv = gp.mv ? ` <tspan class="f-ink2">${gp.mv > 0 ? "▲" : "▼"}</tspan>` : "";      // moved in the last 15 min
    g += `<text x="${W-padR+8}" y="${ly}" style="fill:${gp.color}">${esc(gp.names.map(nm).join(" · "))} ${num(gp.p,0)}${mv}</text>`;
  });
  const edge = (gp, ly, arrow) => `<text x="${W-padR-6}" y="${ly}" text-anchor="end" style="fill:${gp.color}">${arrow} ${esc(gp.names.map(nm).join(" · "))} ${num(gp.p,0)} (${gp.p > ref ? "+" : ""}${num(gp.p - ref,0)})</text>`;
  out.filter(gp => gp.p > ref).forEach((gp, k) => { g += edge(gp, padT + 12 + (k + 1) * 14, "↑"); });     // under the time label
  out.filter(gp => gp.p <= ref).reverse().forEach((gp, k) => { g += edge(gp, H - padB - 8 - k * 14, "↓"); });
  rp.idx = i;
  svg.setAttribute("width", W); svg.setAttribute("height", H); svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = g;
  document.querySelectorAll("#biasLegend [data-lv]").forEach(el => { el.hidden = !live.some(([n]) => n === el.dataset.lv); });
  // hover: what was known at the hovered minute, never past m
  const tip = $("biasTip");
  svg.onmousemove = e => {
    const r = svg.getBoundingClientRect(), mm = Math.max(0, Math.min(m, Math.round((e.clientX - r.left - padL) / (W - padL - padR) * T)));
    const bar = px.filter(p => p[0] + 1 <= mm).at(-1);
    let k = -1;
    while(k + 1 <= i && rows[k + 1][0] <= mm) k++;
    const lv = k >= 0 ? cols.map((n, c) => [n, rows[k][c + 1], k > 0 && rows[k - 1][c + 1] != null && (rows[k].at(-1) & (1 << c)) ? rows[k][c + 1] - rows[k - 1][c + 1] : 0]).filter(([, v]) => v != null) : [];
    tip.innerHTML = `${clock(mm)} ET${bar ? `<br>Price <b>${num(bar[1])}</b>` : ""}${lv.map(([n, v, d]) => `<br><span style="color:${BIAS_LC[n]}">${esc(n)}</span> ${num(v)}${d ? ` <span class="c-ink3">${d > 0 ? "+" : ""}${num(d)}</span>` : ""}`).join("")}`;
    tipAt(tip, Math.min(x(mm) + 12, W - 190), (bar ? Math.max(0, y(bar[1]) - 30) : padT));
  };
  svg.onmouseleave = () => { tip.classList.remove("on"); };
}
(() => {
  const s = $("rpSlider");
  ["pointerdown", "focus"].forEach(ev => s.addEventListener(ev, () => { rpLoad(); }));
  s.addEventListener("input", rpInput);
  s.addEventListener("keydown", e => {
    if(e.shiftKey && (e.key === "ArrowLeft" || e.key === "ArrowRight")){
      e.preventDefault();
      s.value = Math.max(0, Math.min(+s.max, +s.value + (e.key === "ArrowRight" ? 15 : -15)));
      rpInput();
    }
  });
  $("rpLive").addEventListener("click", () => { if(rp.min != null) rpLive(); });
})();

function renderExpiry(s){
  const rows = Object.entries(s.by_expiry || {}).sort((a, b) => a[0].localeCompare(b[0])).slice(0, 8);
  const mx = Math.max(1, ...rows.map(([, v]) => v.abs));
  $("byExpiry").innerHTML = rows.length ? `<table><tr><th>Expiration</th><th>Net gamma</th><th style="width:38%" title="This expiration's gamma, calls and puts added without sign, as a share of all expirations' (gross)">Share of all gamma</th></tr>${rows.map(([e, v]) => {
    const dLbl = new Date(e + "T12:00:00Z").toLocaleDateString("en-US", {weekday:"short", month:"short", day:"numeric", timeZone:"UTC"});
    return `<tr><td>${esc(dLbl)}</td><td class="m" style="color:${v.net >= 0 ? "var(--pos)" : "var(--neg)"}">${money(v.net)}</td>
      <td><span class="xbar" style="width:${Math.max(2, 100 * v.abs / mx * 0.7)}%;background:${v.net >= 0 ? "var(--pos)" : "var(--neg)"}"></span> <span class="m c-ink3">${s.gross ? num(100 * v.abs / s.gross, 0) : "-"}%</span></td></tr>`; }).join("")}</table>` : `<div>${stateHtml("empty", "Nothing to list yet", "This table fills from the options chain. It appears with the next refresh, about a minute while the market is open.")}</div>`;
}

function renderMaxPain(X){
  const mp = (X.max_pain || []).slice(0, 8);
  $("maxpain").innerHTML = mp.length ? `<table><tr><th>Expiration</th><th>Max pain</th><th>Open interest</th></tr>${mp.map(m => {
    const d = new Date(m.expiration + "T12:00:00Z").toLocaleDateString("en-US",{weekday:"short",month:"short",day:"numeric",timeZone:"UTC"});
    return `<tr><td>${esc(d)}</td><td class="m c-mp">${num(m.price)}</td><td class="m">${num(m.oi,0)}</td></tr>`; }).join("")}</table>` : `<div>${stateHtml("empty", "Nothing to list yet", "This table fills from the options chain. It appears with the next refresh, about a minute while the market is open.")}</div>`;
}

// =====================================================================================================
// Terminal: pages, ticker, clock, command line, keyboard, explain drawer, and the pro modules
// (live table, track record, library)
// =====================================================================================================
const PAGES = [
  ["levels", "Levels", "LVL"], ["ladder", "Live table", "LIVE"], ["heatmap", "Heatmap", "HEAT"], ["screener", "Screener", "SCRN"],
  ["bias", "Bias", "BIAS"], ["track", "Track record", "TRK"], ["briefings", "Briefings", "BRF"], ["news", "News", "NEWS"], ["indicator", "Indicator", "IND"],
  ["library", "Library", "LIB"], ["glossary", "Glossary", "GLOS"], ["health", "Data health", "DATA"],
  ["backtest", "Backtesting", "BT"], ["quant", "Quant", "QNT"], ["cockpit", "Cockpit", "CKPT"], ["settings", "Settings", "SET"], ["sandbox", "Sandbox", "SBX"]];          // last, so number keys 1-9, 0 keep opening the same pages as before it existed
const NO_MARKET_PAGES = ["news", "indicator", "briefings", "library", "glossary", "track", "backtest", "health", "sandbox"];   // the Sandbox: each tile has its own
const pickP = v => v && typeof v === "object" ? v.price : v;
const curW = (mk = market) => data && (data.workers.find(x => x.market === mk && x.result) || data.workers.find(x => x.market === mk));

// ---------- clock and session state (New York)
// Times come only from the build's market calendar (gexsys/marketcal.py via data.calendar): the state changes and the
// cash sessions in UTC. Without them the page says the session is unknown instead of assuming 9:30 AM or 4:00 PM.
const etDay = d => d.toLocaleDateString("en-CA", ET);
function calState(d, cal){
  const st = (cal && cal.states) || [];
  if(!st.length || d < Date.parse(st[0][0])) return null;
  let i = 0; while(i + 1 < st.length && Date.parse(st[i + 1][0]) <= d) i++;
  // past the last change the export is too old to say (it covers 9 days)
  return i === st.length - 1 && d - Date.parse(st[i][0]) > 3 * 864e5 ? null : {state: st[i][1], next: st[i + 1] ? Date.parse(st[i + 1][0]) : null, then: st[i + 1] ? st[i + 1][1] : null};
}
function sessionPhase(d, cal){
  const ss = (cal && cal.sessions) || [], day = etDay(d), s = ss.find(x => x.date === day);
  if(!ss.length) return {phase: "session times unavailable"};
  if(!s){ const nx = ss.find(x => x.date > day); return {phase: "no cash session today", next: nx}; }
  const t = +d, o = Date.parse(s.open), c = Date.parse(s.close);
  return {phase: t < o ? "before the open" : t < c ? "cash session" : "after the close", session: s};
}
// the cash session a moment belongs to: the last one that opened at or before it (after its close, and before the next
// open, a reading still belongs to it); from data.calendar (marketcal). null when the calendar does not say.
function sessionOf(ms, cal){
  let best = null;
  for(const s of [...((cal && cal.past_sessions) || []), ...((cal && cal.sessions) || [])])
    if(Date.parse(s.open) <= ms && (!best || s.date > best.date)) best = s;
  return best;
}
// the futures session state at ms (data.calendar.states, from marketcal): RTH, ETH, CLOSED or HOLIDAY; null if unknown
function stateAt(ms, cal = data && data.calendar){ return stateSpan(ms, cal).state; }
// that state, when it began (ms) and the state before it
function stateSpan(ms, cal = data && data.calendar){
  let state = null, from = null, prev = null;
  for(const [t, s] of (cal && cal.states) || []){ const at = Date.parse(t); if(at > ms) break; prev = state; state = s; from = at; }
  return {state, from, prev};
}
const STATE_WORD = {RTH: "in the cash session", ETH: "overnight", CLOSED: "while the futures are shut", HOLIDAY: "on a holiday"};
// how old a number of this kind may be now (gexsys/freshness.py, data.freshness), in minutes; null: no limit applies
function ageLimit(kind, ms = Date.now(), d = data, st = stateAt(ms, d && d.calendar)){
  const F = d && d.freshness;
  if(!F || !st) return null;
  const t = kind === "levels" ? F.levels[STATIC ? "hosted" : "pc"] : F[kind];
  return t && t[st] != null ? t[st] : null;
}
// "42 min old: over its 35-minute limit overnight", or "" when within it (or no limit applies). Just after a change of
// state the new limit counts from the change, on top of the old state's (none: no limit yet): the first bars after the
// 6 PM reopen and the stock prices at the open arrive minutes later and are not behind
function overAge(atMs, kind, ms = Date.now(), d = data){
  const sp = stateSpan(ms, d && d.calendar), lim = ageLimit(kind, ms, d, sp.state), m = (ms - atMs) / 60000;
  if(lim == null || !isFinite(m) || m <= lim) return "";
  const since = sp.from == null ? Infinity : (ms - sp.from) / 60000;
  if(since < lim){ const was = sp.prev ? ageLimit(kind, ms, d, sp.prev) : null; if(was == null || m <= was + since) return ""; }
  return `${m < 120 ? Math.round(m) + " min" : dur(ms - atMs)} old: over its ${lim}-minute limit ${STATE_WORD[sp.state]}`;
}
const dayName = iso => new Date(iso + "T12:00:00Z").toLocaleDateString("en-US", {timeZone: "UTC", weekday: "short", month: "short", day: "numeric"});
// a time from before the current or most recent session: that session's day ("Fri, Nov 27"), else null. Never shown
// as today's: the page names the day and builds no present-tense sentence from it.
function oldDay(iso, nowMs = Date.now()){
  const cal = data && data.calendar, cur = sessionOf(nowMs, cal), t = Date.parse(iso || "");
  if(!cur || !isFinite(t)) return null;
  const s = sessionOf(t, cal);
  if(s) return s.date < cur.date ? dayName(s.date) : null;
  const first = (cal.past_sessions || [])[0];         // older than the calendar reaches: its own New York day
  return first && t < Date.parse(first.open) ? new Date(t).toLocaleDateString("en-US", {...ET, weekday: "short", month: "short", day: "numeric"}) : null;
}
// "YYYY-MM-DD HH:MM" in New York time, the format of the engine's next_publish_et
const etStampNow = () => { const p = {}; for(const x of new Intl.DateTimeFormat("en-US", {...ET, year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).formatToParts(Date.now())) p[x.type] = x.value; return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}`; };
function sessionLabel(d){
  const cal = (data && data.calendar) || {}, cs = calState(+d, cal);
  if(!cs) return ["Session unknown", "warn"];
  if(cs.state === "RTH") return ["US cash open", "ok"];
  if(cs.state === "HOLIDAY") return ["Market holiday", "bad"];
  if(cs.state === "CLOSED") return cs.next && cs.next - d <= 3600e3 ? ["Daily break", "warn"] : ["Futures closed", "bad"];
  if(cs.then === "HOLIDAY") return ["Globex · holiday session", "warn"];     // a holiday morning: futures trade on to the halt
  const sp = sessionPhase(d, cal), h = +d.toLocaleString("en-US", {...ET, hour: "numeric", hour12: false}) % 24;
  return [sp.phase === "before the open" && h >= 4 ? "Globex · Europe" : "Globex · Asia", "warn"];
}
function tickClock(){
  const d = new Date(), [lab, cls] = sessionLabel(d);
  $("clock").innerHTML = `<i class="dot dot-inl ${cls}"></i>${d.toLocaleTimeString("en-US", ET)} ET · ${lab}`;
}
setInterval(tickClock, 1000); tickClock();

// ---------- ticker: both markets, always visible
function renderTicker(){
  if(!data) return;
  const cells = data.workers.filter(w => w.result).map(w => {
    const s = w.result.summary, L = w.result.mapped || s, em = (L.extras || {}).expected_move || {};
    const ref = L.futures_equiv_of_ref ?? s.ref_price, emd = em.daily_points_fut ?? em.daily_points;
    const rg = {POSITIVE: "+GAMMA", NEGATIVE: "-GAMMA", INDETERMINATE: "~GAMMA"}[s.regime] || "-";
    return `<div class="tk${w.market === market ? " on" : ""}" data-m="${esc(w.market)}" title="Switch to ${esc(w.market)} (${w.market === "NQ" ? "N" : "E"})">
      <span class="sym">${esc(w.market)}</span><span class="px">${num(ref)}</span><span class="rg ${esc(s.regime)}">${rg}</span>
      <span><em>ZG</em> <b>${num(pickP(L.zero_gamma), 0)}</b></span><span><em>CW</em> <b class="c-pos">${num(pickP(L.call_wall), 0)}</b></span>
      <span><em>PW</em> <b class="c-neg">${num(pickP(L.put_wall), 0)}</b></span><span><em>EM</em> <b>±${num(emd, 0)}</b></span>
      <span class="tk-net"><em>NET</em> <b class="${s.net >= 0 ? "c-pos" : "c-neg"}">${money(s.net)}</b></span></div>`;
  }).join("");
  $("ticker").innerHTML = cells;          // data source, age and next paste are on each market page's header
  [...$("ticker").querySelectorAll(".tk[data-m]")].forEach(el => el.onclick = () => setMarket(el.dataset.m));
}
function setMarket(m){
  market = m; store.set("gex.market", m);
  // the per-page market toggles follow the site's switch (each page's own toggle can still pick another, or All)
  trkM = btM = stM = m; store.set("gex.trkm", m); store.set("gex.btm", m); store.set("gex.stm", m);
  render();
  if(trk && page === "track") renderTrack();          // a closed page redraws when it is opened (setPage)
  if(studies && page === "backtest") renderStudies();
  if(page === "quant") loadQuant();
}

// ---------- explain drawer: plain-English help for every module
const HELP = {
  regime: {title: "Gamma regime", tldr: "Are dealers likely to calm the market down, or push it further?", isnt: "Not a direction call: it says whether hedging tends to calm moves or extend them.",
    body: `<p>Options dealers hedge what they sell. When they hold <b>positive gamma</b>, their hedging buys dips and sells rips, which <b>dampens moves</b>: tighter ranges, more mean reversion.</p><p>With <b>negative gamma</b> they must sell into drops and buy into rallies, which <b>amplifies moves</b>: wider ranges, trend days, faster breaks.</p><p>The <b>σ distance</b> says how many of today's expected moves price sits from zero gamma. Under 0.3σ means the regime could change with a small move.</p>`,
    watch: ["Negative gamma + a level break = moves can accelerate", "Positive gamma = fade extremes toward the walls"],
    live: (w, s, L) => `Regime: ${s.regime}\nZero gamma: ${num(pickP(L.zero_gamma))}\nPrice: ${num(L.futures_equiv_of_ref ?? s.ref_price)}`},
  reference: {title: "Reference price", tldr: "The price every level here is measured against.",
    body: `<p>Levels are computed from <b>index and ETF options</b> (SPX + SPY for ES, NDX + QQQ for NQ). The big number is the <b>futures-equivalent</b> price, converted with the measured futures / index basis, so the levels sit in futures prices.</p><p>Open interest is <b>from the last close</b>${STATIC ? " (OCC), with one implied vol per expiry from the VIX-family closes" : ", from your Tradier chain on this PC; each option's implied vol comes from its own Tradier quote (solved from the bid/ask mid, or Tradier's own greeks when only one side is quoted)"}. TradingView re-maps every level to your live chart, so the indicator lines stay aligned in real time.</p><p>The <b>expected move</b> is the 1-standard-deviation range implied by option prices for the session: options price about a 68% chance the close ends inside it. The Track record page shows how often it actually has.</p><p>With the market closed it is one trading session at VIX1D (scaled by VXN for NQ), whatever the calendar gap: over 230 weekends that fitted better than counting calendar days (Backtest study weekend_move v1).</p>`},
  net_gex: {title: "Net gamma exposure", tldr: "How much dealers would have to trade for a 1% move, in dollars.", isnt: "A model of positioning, not observed trades: a map of where hedging pressure likely sits.",
    body: `<p>Adds up every option's gamma times its open interest, using the usual assumption that dealers are <b>long calls and short puts</b>. The result is the dollar amount of stock or futures dealers would buy or sell if price moved 1%.</p><p><b>Positive</b> = they trade against the move (calming). <b>Negative</b> = they trade with it (amplifying). Bigger magnitude = stronger effect.</p>`},
  stats: {title: "Flow dashboard", tldr: "Translates the gamma model into contracts and flows you can feel on the tape.",
    body: `<p><b>Hedging per 1%</b>: futures contracts dealers trade for a 1% move. <b>Charm</b>: what dealers trade just from time passing (strongest into the close). <b>Vanna</b>: what they trade if implied volatility rises a point (vol drops after events often trigger the reverse).</p><p><b>Put/call ratios</b> show protection demand. <b>ATM IV</b> is the market's volatility forecast. <b>Share of gamma</b> in the nearest expiration says how quickly levels can shift.</p>`},
  ladder: {title: "Level ladder", tldr: "Every level, sorted by price, with your distance to it.",
    body: `<p><b>Key levels</b> come from all expirations: <b>call wall</b> (most call gamma above price, often resistance), <b>put wall</b> (most put gamma below, often support), <b>zero gamma</b> (the flip), <b>absolute gamma</b> (the biggest strike overall, often a magnet).</p><p><b>0DTE</b> levels use only today's expiring options: they dominate intraday and vanish at the close. <b>Volume and OI walls</b> show where contracts actually trade or sit. <b>Max pain</b> and <b>expected move</b> add context.</p><p>The white marker is where price is now.</p>`},
  by_strike: {title: "Gamma by price", tldr: "Where the gamma sits, strike by strike.",
    body: `<p>Each bar is one strike's net gamma. <b>Blue</b> strikes (positive) tend to slow price down near them; <b>orange</b> strikes (negative) tend to speed it up through them.</p><p>Clusters of big bars are the "walls". Hover for exact values, or switch to the table.</p>`},
  max_pain: {title: "Max pain", tldr: "The price where option buyers lose the most at expiration.", isnt: "A statistic, not a target: strong trends ignore it.",
    body: `<p>For each expiration, the settlement price at which the options pay out the least in total (option holders lose the most). Some traders watch for a drift toward it into expiry, especially for 0DTE.</p>`},
  by_expiry: {title: "Gamma by expiration", tldr: "Which expirations hold the gamma.",
    body: `<p>A big share in today's or this week's expirations means the levels are driven by short-dated options and can shift quickly, often around the open, after data releases and into the close.</p>`},
  bias: {title: "Daily bias", tldr: "A transparent, rule-based read of direction and day type.", isnt: "A starting scenario, not a forecast and not advice.",
    body: `<p>Adds up a few positioning factors (magnet strike, walls, vanna, 0DTE max pain, and charm flow as a small tie-breaker) into a score. With no real lean it says Neutral rather than guess. The gamma side decides the <b>day type</b> (range, trend or pivot), not the direction.</p>`},
  bias_chart: {title: "Session path", tldr: "An illustration of how the day could unfold.",
    body: `<p>The line is the base-case path; the cone is the ±1σ expected move growing through the session. About one day in three, price leaves the cone.</p>`},
  factors: {title: "Factors", tldr: "Each ingredient of the bias, with its score and reason.", body: `<p>Positive scores lean bullish, negative bearish. "Day type" rows set the character of the session rather than the direction.</p>`},
  briefings: {title: "Briefings", tldr: "A written summary before the US open and before the Asia session.", isnt: "Not a forecast or advice: computed facts, frozen when written, and the NY AM brief graded after the close.",
    body: `<p><b>NY AM</b> at 9:00 AM ET: the regime and how far price is from zero gamma, the three nearest levels, the expected range, what changed since the last close, the last session as the lead record graded it (this PC's Tradier record; on the public site the OCC estimate's) and today's US releases. <b>Asia</b> at 7:00 PM ET: the same for the next session, with the overnight Asia/Europe calendar. <b>Weekly</b> after the week's last close: how the market moved, in under 10 sentences. It also shows what was behind the move: each stock's share of the index move, sectors, earnings reactions, economic data and headlines from the biggest days. Those are measured links by weight and timing, not proof of cause.</p>`},
  regime_strip: {title: "Regime by half-hour", tldr: "The gamma regime the site had at every paste time of the last 5 trading days.", isnt: "A record of what was shown, not a forecast.",
    body: `<p>One cell per paste time, read from the levels ledger, which keeps a row for each one for good: the newest calculation at or before that time, within its age limit. <b>Blue</b>: positive gamma; <b>orange</b>: negative. Darker means more net gamma than the other cells. A hatched cell had no calculation in time, and its tip says why; a cell marked as written after its slot was filled in later from the calculations already saved. Hover a cell for its time, net gamma, zero gamma and the calculation's source.</p>`},
  calendar: {title: "Economic calendar", tldr: "Scheduled data releases that can override any level.",
    body: `<p>From ForexFactory. High-impact USD releases (CPI, payrolls, Fed) move NQ and ES the most. Levels often break on these releases, then rebuild as options reposition.</p>`},
  posts: {title: "Trump posts", tldr: "Posts that have moved futures, tagged when they mention market topics.",
    body: `<p>Yellow tags flag market words (tariffs, the Fed, China, oil). Bullish/bearish is a keyword guess, shown only when clear: read the post before acting.</p>`},
  indicator: {title: "INTRAQ indicator", tldr: "The TradingView script that draws these levels on your chart.",
    body: `<p>Copy the code into TradingView's Pine Editor once (and again whenever the version changes). Then paste the levels payload (a new one every 30 minutes) into its settings: the indicator maps index levels to your live futures chart.</p>`},
  screener: {title: "Index drivers", tldr: "The handful of stocks that move NQ and ES, and how many points each is worth today.", isnt: "Not a forecast: the latest session's moves, turned into index points by each stock's weight.",
    body: `<p>A few giant companies make up most of the Nasdaq-100 and a big share of the S&P 500, so their moves <b>are</b> the futures' moves. This page shows the biggest weights in the index for the market you pick (NQ or ES at the top).</p><p><b>Index pts</b> = the stock's weight × its % move in the latest session × the futures price: roughly how many points of NQ or ES that stock explains. While the market is closed that is the last session's move, and each price shows its own time. The bars show who is lifting and who is dragging. <b>Pre / after</b> is the latest pre-market or after-hours move, and the line above it says what those moves imply for the future before the cash open. <b>Rel vol</b> is today's volume against the 3-month average (1.5× or more is highlighted).</p><p>Watch the <b>earnings</b> dates: when a top-five name reports after the close, NQ and ES often gap on it overnight.</p>`,
    watch: ["Top names all red but the futures green = narrow, fragile move", "A mega cap reporting AMC = overnight gap risk for NQ / ES"]},
  pastes: {title: "9:30 AM pastes for backtesting", tldr: "The exact levels from each past session's open, ready to paste into the indicator.",
    body: `<p>Every session, the paste from the last calculation before 9:30 AM ET is saved, the same one the Track record grades. Copy a day, paste it into the indicator's <b>Levels payload</b>, then scroll your chart back to that day: every level, tag, zone and IV band is drawn as it was at that open, plus the closing levels of the sessions before it.</p><p>The indicator marks it "Backtest" with the date instead of "stale", and its alerts stay off. Click <b>Copy for TradingView</b> at the top of any page and paste that to go back to live levels.</p><p>The website keeps these permanently from now on; days before this feature go back as far as the saved snapshots did (about a week).</p>`,
    watch: ["Compare where price reacted with the C / P tags and the walls that day", "Use Copy both on a layout with NQ and ES charts"]},
  quant: {title: "Quant desk", tldr: "The few numbers a quant desk checks first, from your own data: how wide the market priced the move against how far it really went, tomorrow's vol forecast, and how fat the tails are.",
    body: `<p>Every number names its window, its unit, its sample size and when it was computed. Definitions are fixed in a versioned file in <b>studies/quant/</b>; its name and hash are is under the cards, so any number can be rerun exactly.</p><p>This page is computed on this PC only: it reads Tradier data, which never leaves it.</p><p>Nothing here is advice. Model numbers are labeled as models.</p>`,
    watch: ["Implied − realized above zero: the market priced a wider move than it delivered", "A session move beyond ±1σ: a day the plan's expected move did not cover"]},
  quant_vol: {title: "Vol desk", tldr: "The move the pre-open plan priced, against the move that happened over the same window.",
    body: `<p><b>Implied</b>: the frozen pre-open plan's expected move (index points; its method, e.g. one session at VIX1D). <b>Realized</b>: reference price × √Σr² of 5-minute futures log returns from the plan's time to the close. Comparing over the identical window matters: the engine's vols are on calendar time, so annualized numbers on another clock would be off by up to 23%.</p><p><b>Parkinson</b>: the same window from each bar's high and low, √(Σ(ln H/L)² / 4 ln 2).</p><p><b>Dealer γ P&amp;L (model)</b>: ½ΓS²(σ²<sub>real</sub> − σ²<sub>impl</sub>) = 50 × net gamma exposure × ((realized/ref)² − (implied/ref)²), dealers as a group. It assumes one vol for every strike.</p><p><b>GARCH(1,1)</b>: h<sub>t</sub> = ω + αε²<sub>t−1</sub> + βh<sub>t−1</sub> with Student-t errors, fitted by maximum likelihood on the last 1,000 daily index returns (Tradier). Long-run variance ω/(1−α−β), annualized over 252 sessions.</p><p><b>VIX premium</b>: VIX at a close against the S&amp;P 500's realized vol over the next 21 sessions; overlapping windows, so about n/21 are independent.</p>`,
    watch: ["A run of windows where realized beats implied: the market is under-pricing movement", "Persistence near 1: a vol shock fades slowly"]},
  quant_odds: {title: "Level odds", tldr: "Each level of this session's frozen plan as a chance of being reached before the close, beside how often that kind of level really was.",
    body: `<p><b>Touch by close</b> (a model): the price as a martingale whose move over the window is the plan's implied move; the chance of reaching a level H from S is the first-passage probability Φ((m−b)/s) + (S/H)·Φ((−b−m)/s) above (mirrored below), b = ln(H/S), s = implied move / price, m = −s²/2. Before the open it uses the plan's price and its whole move; in the cash session the index now and the share of the session left. A level the session has already reached says <b>touched</b>.</p><p><b>First</b>: for the nearest level above and below, the chance the upper one is reached first, (S−L)/(U−L).</p><p><b>Record</b>, beside it: over the graded sessions before this one, how often that kind of level was touched (the level between the plan's price and the cash session's range) and, once touched, how often the close stayed on the plan's side (held), with 95% Wilson intervals and n. <b>Model at plan</b> is the model's average chance over the same sessions: if it sits far from the touch rate, the model is miscalibrated.</p>`,
    watch: ["The nearest level's chance above 50% with a record that agrees", "Model at plan far from the touch rate: trust the record over the model"]},
  quant_flow: {title: "Who bought, who sold", tldr: "Is the dealer-sign assumption right? Today's classified customer flow, added to the open-interest gamma, tested against the afternoon.", isnt: "Not a live layer: it runs from the nightly tape. Hypothetical; not advice.",
    body: `<p>The levels assume market makers are long the calls and short the puts in open interest. This card tests that. Each trade from 9:30 AM to 11:00 AM ET is compared with the contract's newest saved quote, at most 90 seconds older: above the mid a customer bought, below the mid a customer sold. At the mid the price move from the previous trade decides. Outside the quote, or with no recent quote, the trade is not counted. Market makers are assumed to take the other side.</p><p>The 11:00 AM ET calculation is rebuilt the same day from the saved responses and checked against the saved levels. The flow is added to it per contract, and both versions are compared from 11:00 AM ET to the close: does more dealer gamma mean a quieter afternoon, and do the walls hold more often?</p><p>A session counts when at least 80% of near-term volume close to the money was classified. One test at 60 sessions (study positioning v1, written before any result); until then the card says unproven. A live one needs a live trade feed.</p>`},
  quant_edge: {title: "Edge lab", tldr: "Does each system signal beat its baseline? One pre-registered study per row, with a plain verdict.",
    body: `<p>Each row is a study written down before its result. <b>Too few (n)</b>: below the study's minimum sample, so no test is run. <b>Edge</b>: the hit rate's Wilson interval, widened for every test ever run (the Šidák level 1 − 0.95<sup>1/N</sup>, N from <b>studies/rules/tries.json</b>), clears the baseline. Otherwise <b>no edge found</b>, a valid result.</p><p>The ring is sessions collected against sessions needed: the study's minimum, or the sample that would show the effect written in the study with 80% power at the same Šidák level the verdict uses. The interval shown beside a rate is the usual 95% one; the verdict uses the wider Šidák interval, so a 95% interval that clears the baseline can still read "no edge found". <b>Chance at least one is luck</b> = 1 − 0.95<sup>N</sup>: exact if the tests were independent; they are not (a rule's grid points move together), so read it as an upper-bound style figure.</p><p>The wall rows come from the Backtesting tab's level-reaction study, with that study's own verdict.</p><p><b>Hypothetical strategies</b>: each rule is written down in <b>studies/rules/</b> before its first run and registered as one more try. A trade row's verdict needs at least 30 trades, a Šidák-level hit-rate interval above 50% and a <b>Deflated Sharpe</b> above 95% (the Sharpe ratio discounted for the number of tries). <b>Per trade</b>: average dollars for one contract with its Newey-West standard error. <b>Half-Kelly</b>: half the Kelly fraction from the lower end of the hit-rate interval. The pair row is a cointegration test only: no pair rule is registered while the two indices are not cointegrated. Everything here is hypothetical, not advice.</p>`,
    watch: ["A ring filling up: a verdict is coming", "\"No edge found\" with a full ring is an answer, not a failure"]},
  quant_options: {title: "Options", tldr: "The at-the-money smile, the straddle's Greeks and what one day's move does to it, from the latest saved quotes.",
    body: `<p>From the newest Tradier chain the app saved (no extra call), the nearest PM expiry at least a day out. The <b>forward</b> comes from put-call parity, as the levels use it: C − P = DF·(F − K). Each strike's <b>gap</b> from that line is compared with half the call's spread plus half the put's; inside means the quotes agree with parity.</p><p><b>Smile</b>: our Black-76 IV from each out-of-the-money mid (solid), Tradier's (dashed) and the IV of LSE's last trade before the quotes (ticks). <b>Greeks</b>: one at-the-money straddle, x100, against the forward; Tradier's are against their own index quote, which can be stale out of hours.</p><p><b>Taylor P&amp;L</b>: Δ·dS + ½Γ·dS² + Θ for a one-day move of the forward by ±1σ, beside a full repricing; the gap is the Taylor error (gamma grows as expiry nears, the expansion holds it fixed). Hypothetical, not advice.</p>`,
    watch: ["Strikes outside the parity bound: stale or one-sided quotes", "LSE ticks far from our line: trades away from the mid"]},
  quant_regime: {title: "Regime", tldr: "Is the market calm or stormy right now? A two-state model of 5-minute returns, using only what was known at each bar.",
    body: `<p>A hidden Markov model with two states, <b>calm</b> and <b>stormy</b> (the one with the larger swings). Its parameters are fitted on up to 20 earlier sessions, never the one shown. The ribbon is each bar's <b>filtered</b> chance of stormy: computed from that bar and the bars before it only, so it never redraws with hindsight.</p><p><b>Big prints</b>: 5-minute moves of more than 3 calm standard deviations. For each, Bayes' rule: the <b>prior</b>, written down before the print, is the model's chance of a switch into stormy at that bar; the <b>posterior</b> is that chance after seeing the print. A small posterior means one big bar alone did not change the regime.</p><p>Futures returns; roll weeks are flagged (the continuous contract can jump).</p>`,
    watch: ["The ribbon turning stormy early: expect wider swings than the calm hours", "A big print with a high posterior: the regime likely changed, not just one bar"]},
  quant_risk: {title: "Risk", tldr: "How much one contract held for one session could lose on a bad day, four ways, and whether those numbers held up in the past.",
    body: `<p>Hypothetical: one long contract, close to close, from the index's daily returns (the last 252 sessions); the index stands in for the future (NQ $20, ES $50 a point). No position is ever taken.</p><p><b>VaR</b> at 95% / 99%: the loss a session exceeds only 5% / 1% of the time. <b>ES</b> (expected shortfall): the average loss on those days. <b>Historical</b>: from the real losses. <b>Normal</b>: from their mean and standard deviation. <b>GARCH</b>: from tomorrow's forecast standard deviation. <b>Cornish-Fisher</b>: the normal corrected for skew and fat tails, shown only where the correction is valid.</p><p><b>Backtest</b> (Kupiec): each of the last 508 sessions against the VaR made from the 252 sessions before it; breaches against the expected count, with a p-value. A small p-value means that VaR was wrong too often (or too rarely).</p>`,
    watch: ["Normal VaR breached far more than expected at 99%: fat tails, trust the historical or GARCH figure", "GARCH VaR above the 252-day figures: volatility is higher now than over the year"]},
  quant_dist: {title: "Distribution", tldr: "How 5-minute returns are really shaped, against the normal curve the models assume.",
    body: `<p>5-minute futures log returns over the bars kept on this PC, standardized by their own mean and standard deviation. <b>Coverage</b>: the share within 1, 2 and 3σ, with 95% Wilson intervals, against the normal 68.3 / 95.4 / 99.7%. <b>Excess kurtosis</b> m₄/m₂² − 3: 0 for a normal; above 0, more quiet bars and more big ones.</p><p><b>Session move</b>: (close, or the index now) minus the plan's reference price, over the plan's expected move.</p>`,
    watch: ["Coverage above 68% at 1σ with kurtosis above 0: a peaked center and fat tails", "Big tails mean normal-based risk numbers understate the bad days"]},
  studies: {title: "Backtesting studies", tldr: "Do the 9:30 AM levels give an edge? Tested against random levels, split by conditions, and as a rule, with the sample each still needs.",
    body: `<p>Four studies, each fixed in a written definition file before any result (its hash is on each card, so any result can be rerun exactly). They use only what was known before each session's 9:30 AM open, checked by a look-ahead audit on every build.</p><p><b>No proven edge yet</b> means no study has an interval that excludes zero, or a split or rule that survives its correction for the number of tests. That is a valid result: with few sessions, real edges and noise look alike.</p><p>Every trade on this page is hypothetical. Nothing here is advice.</p>`,
    watch: ["The verdict stays \"no proven edge yet\" until a study has enough sessions", "A study with too few sessions shows its count only, never a rate"]},
  studies_need: {title: "Sample needed", tldr: "How many sessions each study has, how many it needs, and when that is reached at today's rate.",
    body: `<p><b>Levels vs random:</b> the level type touched most often needs 20 touches before its rate is shown. <b>When it works:</b> the split closest to testable needs 20 sessions in its smallest group. <b>Rule tester:</b> 20 training sessions, then 30 out-of-sample trades, at today's touches per session.</p><p>The dates count trading days from the last data day. They are best cases: a rate seen over a few weeks can change, and the rule tester trades at most one position at a time, so it usually needs more.</p><p><b>Paused</b> replaces the date when the record a study reads has stopped growing: more than 5 sessions have closed since its newest graded session. A date would assume new sessions that are not coming; the row's ? says why the record stopped.</p>`,
    watch: ["Dates move as the touch rate changes", "Reached means the study can report, not that it found anything"]},
  study_levels: {title: "Levels vs random levels", tldr: "Does price turn at a 9:30 AM level more often than at a random level the same distance away?",
    body: `<p>For each level type: how often price, on first reaching the level during the cash session, turned back 4 tolerances before a 1-minute close beyond it. <i>Random</i> is the same rule at random levels from the same sessions, on the same side and distance from the open.</p><p>The difference has a 95% interval from resampling whole sessions (touches on one day are not independent). <b>n&lt;20</b>: fewer than 20 touches, no rate shown. <i>Shifted</i>: the same with the levels moved by the typical futures mapping error, so a result that depends on a few points is visible.</p>`,
    watch: ["An interval that includes 0 is no proven edge", "Compare the shifted results: a real level effect survives a few points"]},
  study_splits: {title: "When it works", tldr: "Is the level effect different on some days: regime, volatility, events, opex, weekday?",
    body: `<p>Seven splits, each known before 9:30 AM, registered before any result: gamma regime, distance from zero gamma, the VIX / VXN third (cutoffs from the past year only), USD high-impact event days, weekday, opex week and the 0DTE share of gamma.</p><p>A split is tested only when every group has 20 sessions, by shuffling whole sessions between groups 10,000 times. With many tests some look good by chance, so Benjamini-Hochberg at q = 0.10 decides which survive; only survivors show their groups' differences.</p>`,
    watch: ["\"Not enough data\" is shown with each group's count", "Event day and 0DTE share started recording on Nov 19, 2026"]},
  vixspx: {title: "VIX vs S&P 500, 5 years", tldr: "How the market's fear gauge and the S&P 500 moved together over five years. Hosted site only.", isnt: "A historical chart, not a signal; not investment advice.",
    body: `<p>Daily closes of the <b>S&amp;P 500</b> (left axis) and the <b>VIX</b> (right axis), on the days both have, over the five years up to the newest one. <b>Indexed to 100</b> rescales the S&amp;P 500 so the first day is 100.</p><p><b>Percentile</b>: the share of the five years' VIX closes at or below today's. <b>Daily correlation</b>: how the S&amp;P 500's daily % change and the VIX's daily point change move together (-1 = always opposite). The VIX usually rises when stocks fall.</p><p>Both series are fetched by the hosted build on GitHub's servers; their sources and dates are named under the chart. Shaded bands mark stretches when the VIX closed above 30.</p>`},
  study_rules: {title: "Rule tester", tldr: "A written trading rule replayed on 1-minute bars, scored only on sessions it was not tuned on. Hypothetical.",
    body: `<p>The rule fades the first touch of a 9:30 AM level: short a level above the open, long one below. Fills are deliberately conservative: entry at the next bar's open plus a tick, stop and target a tick worse, the stop first if both are inside one bar, fees on every trade.</p><p>Eight settings (stop, target, time exit) are compared on past sessions only; the best one trades the next session, then the window grows by a day. Only those next sessions are scored. Under 30 such trades nothing is shown but the count. The p-value is also shown multiplied by every setting ever tried, so trying many rules cannot manufacture a result.</p><p>Hypothetical: no order is ever placed, and nothing here is advice.</p>`,
    watch: ["In-sample far above out-of-sample means the settings were fitted to noise", "R is the distance from entry to the stop"]},
  archive: {title: "History archive", tldr: "INTRAQ's own options history, saved every trading day since Nov 18, 2026.",
    body: `<p>Free options-chain history does not exist, so the site keeps its own. After 5:15 PM ET every trading day it saves, per market: the snapshot the 9:30 AM plan used, the one nearest noon and the last one before the close (levels, ranked levels, expected move, regime, the gamma profile and the 9:30 AM futures mapping), the list of every snapshot it chose from, and 1-minute bars for the future (the whole overnight-to-5:00 PM day) and the index (the cash session).</p><p>Files are only ever added, never changed: each day has a manifest with a SHA-256 fingerprint of every file, and a check fails if any saved file changes. Futures bars name their contract and flag roll weeks. Studies on this page say how many sessions they need and how many exist.</p>`,
    watch: ["A study needs enough sessions before its result means anything", "Missing days are listed, never skipped quietly"]},
  pastes_week: {title: "Whole weeks", tldr: "A week of 9:30 AM levels in one paste, each day drawn on its own day.",
    body: `<p>One paste holds every day of the week. On the chart, each day's zero gamma, call wall, put wall, abs gamma and top three call and put levels are drawn only across that day's 9:30 AM to 4:00 PM ET session, so Monday's levels never run into Tuesday's.</p><p>The panel reads "Backtest week" with the dates and alerts stay off. Click <b>Copy for TradingView</b> at the top to go back to live levels.</p>`,
    watch: ["Scroll day by day and note which levels price respected", "Compare with the reaction stats on the Track record page"]},
  level_history: {title: "Level history", tldr: "Each past session's key levels and how that day traded around them.",
    body: `<p>For every session since the track record started: zero gamma, the call and put walls and the absolute-gamma strike from the last calculation before the 9:30 AM ET open, the ±1σ expected-move band, and the day's range and close. A wall <b>held</b> when price reached it and closed back on its side, <b>broke</b> when it closed through, and was <b>not reached</b> otherwise.</p><p>The chart puts each day side by side: the gray column is the expected-move band, the line is the day's range with a tick at the close, and the colored dashes are that day's levels. A level far outside every day's range is left off the chart (it is still in the table).</p><p>Levels are calculated on the index (NDX / SPX) and converted to NQ / ES with today's basis, so they line up with a back-adjusted continuous chart (NQ1! / ES1!). The TradingView indicator draws the last few sessions' levels on the chart ("Past sessions' levels" in its settings).</p><p><b>Where each day comes from.</b> The first record that saved a plan before that day's open: on this PC the <b>Tradier</b> record (the full quoted chain this site showed), then the public full-chain record (untagged), then an <b>estimate</b> from OCC open interest (with the previous session's smile, else one VIX-family vol per expiry). The hosted site has the public record and the OCC estimate. Point at a tag for its record. A day no record saved before its open is counted in the header as "not saved"; point at it for the dates. Each record's grades are on the Track record page.</p>`,
    watch: ["A wall that keeps holding day after day is a level the market respects", "Days that closed outside the gray band were bigger than the options priced in"]},
  plan: {title: "Today's plan", tldr: "The regime, the key levels and what each side of them means, built from the latest data.",
    body: `<p>The plan uses the first expiry's levels (the same C / P / Ab as the TradingView indicator) and the gamma flip. Each line is a zone: <b>above C1</b> (positive-gamma extension), <b>between the flip and C1</b> (positive gamma: two-way trade), <b>between P1 and the flip</b> (negative gamma: moves extend) and <b>below P1</b>. The highlighted line is where price is now.</p><p><b>Day range ±1σ</b> is the range the options market prices in from the previous close. <b>Data today</b> lists the medium- and high-impact US releases still ahead; <b>Earnings ahead</b> lists drivers reporting before the next open, with the move their options price in and what that is worth in index points.</p>`},
  level_map: {title: "Level map", tldr: "Where price sits among today's levels, drawn to scale.", isnt: "A picture of the model, not a forecast.",
    body: `<p>One vertical price scale, centered on the reference price and reaching 3.3 expected moves each way. Each line is a level: the <b>call wall</b> and <b>C1</b> in blue, <b>zero gamma</b> (and the 0DTE <b>flip</b> when there is one) dashed gray, <b>P1</b> and the <b>put wall</b> in orange; each label gives the distance in points and in expected moves (σ). A level beyond the scale is pinned to the edge with an arrow. The area above zero gamma is shaded blue (positive gamma), below it orange (negative gamma). The gray band is the day's ±1σ range.</p><p><b>The field.</b> The vertical axis in the middle is the meridian, and the price is the bead on it. The strip of color on the meridian is the model's net gamma at each strike (blue positive, orange negative; deeper color = more gamma, so the walls are where it is deepest). The curve is the model's total gamma if the price were at each level: right of the axis positive, left negative, so it crosses the axis at zero gamma. Point at the field, or tap it, for the exact numbers at any price; the strike value is rounded to 1% of the largest strike.</p><p>It shows the same numbers as the cards and the plan, so you can see the distances at a glance.</p>`,
    watch: ["How far price is from zero gamma compared with the gray band", "Which wall price meets first"]},
  changes: {title: "What changed today", tldr: "Every level that moved since the futures session start (the evening before), and when.",
    body: `<p>Each line is a level that moved and stayed moved for at least two snapshots (one-off flickers are ignored): C1 / C2, P1 / P2, Ab1, the 0DTE flip, zero gamma, the walls, and the regime. <b>At the 9:30 AM open</b> shows where the main levels stood when the cash session began, so you can see how far the map has drifted. The TradingView indicator draws those open levels as faint ghosts.</p>`},
  glossary: {title: "Glossary", tldr: "Every term on this site and on the indicator, in one line each.",
    body: `<p>Search a word, pick a topic, or jump to a letter. Each term says what it means, which topic it belongs to and where you see it (a page, a tag on the indicator, the hover box...). <b>Lesson →</b> opens the Library lesson that explains it from zero.</p><p>Every Explain panel lists the glossary terms it mentions; click one to jump straight here.</p>`},
  library: {title: "The Library", tldr: "A short course that explains everything on this site from zero.",
    body: `<p>Six chapters: options basics, dealers and the Greeks, gamma exposure, volatility, the INTRAQ levels (C / P / Ab, first expiry, gamma zones) and using INTRAQ day to day. Start with <b>What an option is</b> and follow them in order, or search for a topic. Each lesson ends with a quick check; answer it correctly and the lesson is marked as read. Your progress is saved in this browser.</p><p>Every Explain panel links to the matching lesson, so you can jump from a number on the screen straight to the idea behind it.</p>`},
  about: {title: "About", tldr: "Which version this is, where its data lives on this PC, and how to update.",
    body: `<p>INTRAQ never updates itself. When the About card says GitHub has newer commits, run <b>git pull</b> in the folder and start it again. Everything it keeps is in one folder on this PC (snapshots, both track records, studies, logs); <b>python -m gexpro backup</b> zips the parts worth keeping, and <b>python -m gexpro restore</b> puts them back without overwriting anything.</p><p>Not investment advice. Levels are estimates.</p>`,
    watch: ["A newer version on GitHub = git pull, then start it again"]},
  mathcheck: {title: "Math check", tldr: "Re-derives the numbers with code that shares nothing with the engine, after every cash close, and says whether every one matches.", isnt: "A check of the arithmetic, not of the market: a difference is a bug to look at, not a market signal.",
    body: `<p>Ten independent recounts run on this computer, one after the other, in about six minutes: the pricing formulas, the OCC + VIX-curve levels from the raw OCC and Yahoo answers, the smile path, the live data and the TradingView paste end to end, the track record's plans and grades, the LSE stream, the newest Tradier pass, the Quant tab, every Heatmap column and every levels-ledger row. Each shares only the raw inputs with the engine (tools/check.py).</p><p>It runs by itself after every cash close (outside the session and the hour before it; again 2 hours later if a step could not finish), and when you press Run. The last result is kept across restarts. "All match" means every number agreed within its tolerance, fixed before the first run; "skipped" is not a pass (e.g. no saved data yet). Only on this computer: the hosted site never runs it.</p>`,
    watch: ["All match = every number agreed", "Skipped (amber) is not a pass", "A difference names the number and both values (show the output)"]},
  health: {title: "Data health", tldr: "Every outside source, when it last worked and whether its last try failed.",
    body: `<p>${STATIC ? "This site uses only free sources: OCC open interest for the options chains" : "On this PC the options chains are your Tradier account's full quoted chains (read-only), checked against OCC open interest and LSE's implied vols, with the free OCC estimate as the backup"}, Yahoo Finance for prices, candles and the VIX family, ForexFactory for the calendar, Truth Social for posts, slickcharts for index weights and the CFTC for positioning. When one fails, its page keeps the <b>last good copy</b> instead of going blank, so a failure is easy to miss. This page shows each one.</p><p><b>Green</b> = working. <b>Amber</b> = late (no new data for longer than usual) or working only partly, e.g. on a backup source. <b>Red</b> = the last try failed. A red dot on <b>Data health</b> in the menu means something failed.</p>`,
    watch: ["Red options chain = levels and the TradingView paste are not updating", "The weekly CFTC report is normally up to 10 days old: that is still green"]},
  track: {title: "Main record", tldr: "What INTRAQ said before each open, graded against what the market did, from full option chains from public sources.", isnt: "Not trades: each morning's plan, frozen before the open and graded once after the close.",
    body: `<p>At every session, the levels from the <b>last calculation timestamped before 9:30 AM ET</b> are frozen as that day's plan: expected move, regime, walls, zero gamma, bias. Nothing can be changed afterwards. After the close, the plan is graded against the index's open, high, low and close.</p><p>Everything is in index points (NDX for NQ, SPX for ES), so the futures basis can't flatter or hurt the result. Missed sessions are listed, not hidden.</p><p>Small samples lie. Until about 20 sessions are graded, read the numbers as a diary, not as proof. The 95% range shows how uncertain each rate still is.</p><p>It grades only full quoted chains from public sources, and those stopped on 19 Nov 2026, so it ends there. The page leads with the record that still grows: ${STATIC ? "the OCC estimate's" : "this PC's Tradier record (the real chain)"}.</p>`,
    watch: ["The 95% range narrows as sessions add up", "\"rebuilt\" = frozen later from saved snapshots, using only data from before the open"]},
  track_scorecard: {title: "Scorecard", tldr: "Each claim the model makes, and how often it came true.",
    body: `<p><b>Expected move:</b> a fair one-sigma band should contain the close about 68% of the time. Much more means the band is too wide; much less, too narrow.</p><p><b>Regime:</b> the model says negative-gamma sessions should range wider than positive-gamma ones, measured in expected moves.</p><p><b>Walls:</b> a wall is <i>touched</i> when price trades within 5% of an expected move of it, and <i>held</i> when the close stays on the near side.</p><p><b>Plain levels:</b> the same test on price levels with no options meaning, run on every session in the backtest history (SPX from 1990, NDX from 2009) at the same distances from price as the walls actually touched. A real wall should beat this. History uses the previous close and the 30-day vol index, so it is a close match, not an exact one.</p><p><b>Bias:</b> only Bullish and Bearish calls are graded, against the close vs the plan's price. Compare it with the baseline, which always picks the more common direction.</p>`},
  positioning: {title: "Big trader positioning", tldr: "How large funds were positioned in the E-minis, compared with their own last 3 years.", isnt: "Not dealer positioning: large funds in the CFTC's weekly report, which is days old when it comes out.",
    body: `<p>From the CFTC's weekly Traders in Financial Futures report. <b>Leveraged funds</b> are hedge funds and similar traders. <b>Asset managers</b> are pensions, mutual funds and insurers.</p><p><b>Net</b> is long contracts minus short contracts. <b>3-year rank</b> is the share of the last 3 years' reports with a lower net position: 90% means longer than 90% of the time. Read the rank, not the sign. Leveraged funds are often short ES as part of hedged trades, so a big short can be completely normal.</p><p>Extreme readings show how crowded a position is, not when it will turn. Positions are from Tuesday and published Friday.</p>`},
  track_moves: {title: "Daily move vs the expected band", tldr: "How far each session moved, measured in expected moves.",
    body: `<p>Each bar is one session's move from the plan price to the close, divided by the plan's expected move. The shaded strip is ±1σ. Bars that closed outside it are amber. A fair band has about a third of bars outside, roughly evenly up and down.</p>`},
  track_reactions: {title: "How price reacted at each level", tldr: "Do GEX levels actually stop or attract price more than any other strike?",
    body: `<p>For every level in the 9:30 AM plan, the first time price traded to it after the open, the page checks where price was 5, 15 and 60 minutes later: back on the side it came from (<b>bounced</b>), through the level (<b>broke</b>), or close to it (<b>stalled</b>). The bar is a quarter of the move normally expected over that time, so a few ticks of noise don't count.</p><p>The comparison that matters is the gray number: what <b>random strikes at the same distance</b> from the open did on the other days. Strikes are round numbers and price often pauses at round numbers anyway, so a level only has an edge if it beats them.</p><p>A verdict appears only with ${15}+ touches and when the gap from random survives a correction for testing every level type and horizon at once, so pure chance shows a false verdict on at most 1 page in 20 (errors are clustered by day, as NQ and ES move together). A real 13-point edge typically takes about 120 sessions to confirm. Until then, treat the rates as anecdotes.</p><p>The four key levels go back to the first saved plan; the other level types begin when full 9:30 AM pastes began to be saved.</p>`,
    watch: ["Bounced well above random = a level that has tended to hold", "Broke well above random = a level that tends to give way, not hold", "No edge = no different from any other strike so far"]},
  track_split: {title: "Where it worked", tldr: "The same results split by gamma regime and plan confidence.",
    body: `<p>Shows whether the band and the bias did better on some kinds of day. Groups here are small, so a big gap between them can easily be chance until there are many more sessions.</p>`},
  track_tradier: {title: "Tradier: the levels this PC shows, graded", tldr: "Plans from the real Tradier option chain, frozen before the open and graded after the close, on this PC only.",
    body: `<p>The levels the local site shows come from the full Tradier option chain. Each morning at about 10:00 AM ET the last Tradier calculation from before 9:30 AM ET is frozen as the plan; after the close it is graded with the same rules as the main record (expected move, walls, bias).</p><p><b>When this PC is off</b>, the private GitHub repo captures the chain at 9:20 AM ET. When the PC is back it brings that capture in and freezes the plan from it. GitHub's own upload time proves the capture was made before the open, so such a morning counts like a live one when GitHub received it by 11:00 AM ET. A plan frozen later without that proof is <b>rebuilt</b>: graded apart, never mixed into the figures. Mornings before this record existed (7 and 8 Dec) are rebuilt too.</p><p><b>Real chain vs estimate</b>: on the sessions the OCC estimate's record also graded, the two are compared session by session (study tradier_vs_occ v1, written before any result: a session bootstrap with a fixed seed; a verdict only from 20 paired sessions).</p><p>Tradier data stays on this PC and in a private GitHub repo, where a copy of this record is kept so it survives the PC. Hypothetical; not advice.</p>`},
  track_smile: {title: "Smile estimate: its own record", tldr: "Plans from the smile estimate, graded on their own.",
    body: `<p>On this PC, with its local data key, the options chain gives each strike its own implied vol from the previous session's smile. Study occ_lse_accuracy found those vols closer to a full option chain's closing quotes than one vol per expiry (10 of 10 sessions, at the money). Plans made from it are frozen before the open and graded like the main record, but kept in their own series, so they never mix with the record built on full option chains. The TradingView paste stays on hold: no study could check the levels against a full chain.</p>`},
  track_occ: {title: "OCC estimate: its own record", tldr: "Plans from the levels the site shows since 19 Nov, graded on GitHub, apart from the main record.",
    body: `<p>Since the free full option chains stopped on 19 Nov, the public site's levels are an estimate: OCC open interest with one VIX-family implied vol per expiry${STATIC ? "" : " (this PC's levels come from your Tradier chain and are not graded here)"}. The main record above only freezes plans made from a full option chain, so this series grades the estimate itself, with the same rules, in its own folder of the public track record. GitHub writes it, so it does not need this PC to be on.</p><p>A plan is frozen at about 10:00 AM ET from the last calculation before 9:30 AM ET. The sessions from 25 Nov until GitHub began writing were rebuilt from the history archive's pre-open snapshots: labeled rebuilt and counted apart, never in the live figures. 23 and 24 Nov have no archived snapshot and are not in this series.</p><p><b>±1σ here</b> is the estimate's: the index × VIX1D × √(1/252) (NQ also × VXN / VIX), from the previous close before the open. The main record used the full chain's at-the-money vol, so the two hit rates are not one method. <b>Levels:</b> an estimate keeps one call and one put level, so this series has C1 and P1 only. <b>Early closes</b> (1:00 PM ET) are flagged: their ±1σ is still a full session's. Fewer than 20 graded sessions mean little.</p>`},
  track_log: {title: "Every session", tldr: "The plan and its grade, one row per market per day.",
    body: `<p><b>Close</b> shows the close and how far it moved from the plan's price in expected moves (σ). <b>In band</b> means the close landed inside ± one expected move. Hover a wall result to see its price.</p><p>A plan marked <b>rebuilt</b> was frozen after the open from snapshots saved before it. Its data is still timestamped before the open, so no later information is used.</p>`},
  backtest: {title: "Historical backtest", tldr: "Decades of data on how well implied volatility predicts the next day's range.", isnt: "Not a test of the GEX levels: it grades the implied-volatility band, which has decades of history.",
    body: `<p>Free history of option open interest doesn't exist, so the gamma levels can only be graded from the day INTRAQ started saving them. Implied volatility history does exist: <b>VIX</b> (S&P 500, since 1990) and <b>VXN</b> (Nasdaq-100, since 2009) are the 30-day implied vols of the same index options.</p><p>Each session's band is: previous close × IV × √(calendar days ÷ 365), the same convention INTRAQ uses for its daily expected move.</p><p>It's a proxy. INTRAQ's own band uses the same-day expiration's IV, which is usually different from the 30-day VIX; free history of that IV does not exist. The live track record above uses INTRAQ's actual band.</p><p><b>Why the band usually holds more than 68%</b>: option sellers are paid for taking risk, so implied moves tend to run larger than realized ones. When breaks lean down, it is usually because falls come faster than rallies. The band counts calendar days, so a weekend counts as three days of risk; a band that holds more often after weekends means that count overstates weekend risk.</p>`},
  backtest_year: {title: "Close inside the band, by year", tldr: "How often the next close stayed within one expected move, year by year.",
    body: `<p>The dashed line is 68.3%, what a perfectly fair one-sigma forecast would give. Bars above it are years where implied vol overstated the moves, which is the usual case. Dips mark stressed years, when realized moves caught up with implied ones. Faded bars are partial years (the first and the current one).</p>`},
  backtest_dist: {title: "Size of the daily move", tldr: "Every day's close-to-close move measured in expected moves.",
    body: `<p>Bars count sessions by how many expected moves (σ) the close moved. The gray curve is a normal distribution, the shape the band assumes.</p><p>Real markets have a taller middle (most days are quieter than implied) and fatter tails (the big days are bigger than a normal curve allows). That's why a band can hold most days and still be blown through on a few.</p>`},
  backtest_vol: {title: "By volatility level", tldr: "Does the band hold better in calm or stressed markets?",
    body: `<p>Sessions split into five equal groups by the vol index the evening before. Compare the close-inside rate and the breaks across the groups to see when the band is most and least reliable.</p>`},
  livetable: {title: "GEX live table", tldr: "Gamma, delta, open interest and volume at every strike near price, for the expirations you pick.", isnt: "Not live positions: open interest is the last close's; volume is the latest session's.",
    body: `<p>Each row is a price band (strikes grouped every few points) in futures prices. <b>Net GEX</b> is the dealer gamma there, in $ per 1% move: right and blue = positive (hedging calms moves), left and orange = negative (hedging adds to moves). <b>Net DEX</b> is the modeled dollar delta of dealers at that strike, <b>Net OI</b> is call minus put open interest, and <b>Net volume</b> is call minus put contracts traded today.</p><p>The highlighted row is price; the amber underline is zero gamma. Chips on the left mark the levels (C1, P1, Ab1, ZG, walls, expected move). Hover a row for its numbers.</p><p>Net DEX is a model: the Net exposure "?" says why its totals can run far above dealers' real delta.</p>`,
    watch: ["Big orange bars just below price = support that can break fast", "Pick only today's expiration to see the 0DTE map"]},
  ladder_strip: {title: "Expirations", tldr: "Pick which expirations the table adds up.",
    body: `<p>Each chip is one expiration: its date, days to expiry, M for monthly (AM for morning settlement), a dot and bar for its net GEX. Click chips to add or remove them; Σ All goes back to every expiration. LATER pools everything further out in the basket.</p>`},
  ladder_side: {title: "Net exposure", tldr: "Totals for the expirations selected.", isnt: "Net DEX is a model, not a measurement: it assumes dealers are long every call and short every put that is open.",
    body: `<p>Net GEX and net DEX added up over the selected expirations (all strikes, not just the rows shown). The regime line always uses every expiration.</p><p>Public open interest cannot show who holds what, so a call and a put at the same strike (often box spreads, which carry about zero delta) count as a full long position, and the total can run far larger than real dealer delta.</p>`},
  ladder_levels: {title: "Key levels", tldr: "Every level on the table, highest first, with its distance from price.",
    body: `<p>+G = the strikes near price with the most positive net GEX, −G = the most negative, AG = the most total gamma, each over every expiry (so they are not the indicator's first-expiry C1 / P1 / Ab1). ZG = zero gamma, CW / PW = the main walls, EM = today's expected move.</p>`},
  ladder_activity: {title: "Chain activity", tldr: "Who is positioned, and what is trading today.",
    body: `<p>Put/call ratios over every strike of the selected expirations (with all selected, the same as the Levels page's): above 1 means more puts. Open interest is from yesterday's close; volume is today's. The most traded strike and the biggest net GEX strike are from the rows shown.</p>`},
  heatmap: {title: "GEX heatmap", tldr: "Futures candles with dealer gamma painted behind them, snapshot by snapshot.", isnt: "Not an order book: each column is one saved model snapshot of dealer gamma.",
    body: `<p>Behind the candles is the net dealer gamma from every INTRAQ snapshot, each one shown from the moment it was taken until the next, with neighboring price bands blended into soft zones (hover for the exact value at any price and time). <b>Today</b>, <b>2 days</b> (the default) and <b>All</b> (about a week) pick how much price action is shown. <b>Blue</b> = positive gamma (hedging leans against moves, so price tends to stall or pin there); <b>orange</b> = negative gamma (hedging adds to moves). Brighter = more gamma.</p><p>The lines are the call wall (blue) and put wall (orange) wherever they held for an hour or more; the ZG, CW and PW labels on the price axis are where zero gamma and the walls were in the latest saved snapshot. Times are New York time; a dashed line marks each 9:30 AM cash open.</p><p>The space right of the last candle shows <b>GEX</b> with the latest saved snapshot's time: that snapshot as bars (right = more gamma, blue or orange by sign), with today's key levels from the first expiry: C1 / C2, P1 / P2, Ab1 and the 0DTE flip, the same levels the TradingView indicator draws. <b>Today / 2 days / All</b> sets how much history is in view; the color scale under the chart says how much gamma the brightest color means. Watch how price reacts when it reaches a bright band, and how the bands move during the day. Hover anywhere for the numbers.</p><p><b>Hatched ground</b> means no GEX was saved for that time: the newest snapshot is more than 90 minutes older than the candle (for example while a source is down). The page leaves it uncolored rather than stretch an old snapshot over it.</p><p>Candles: Yahoo Finance, delayed. Gamma: ${STATIC ? "OCC open interest with VIX-family vols" : "your Tradier chain on this PC (earlier columns name their own source on hover)"}, mapped to futures with today's basis. History builds up as snapshots are saved (about 12 days in the app, 5 on the hosted site).</p>`,
    watch: ["Price stalling at a bright blue band = positive-gamma support or resistance", "Price slicing through orange = negative gamma, moves can extend"]},
  settings: {title: "Settings", tldr: "The look of the whole site and the theme, saved in this browser.",
    body: "Holo terminal: mono type, hairline frames with corner marks and a faint grid (the default). Classic: the look before Holo, unchanged. Gamma field: soft raised cards, rounder corners and larger numbers. σ-space: open panels on faint σ bands, light headings and mono numbers. The look changes only how things are drawn: every number, level and color meaning stays the same. T also switches the theme."},
  cockpit: {title: "Cockpit", tldr: "The session on one screen: the regime, how far price is from zero gamma, the nearest levels, the next big release and the plan.", isnt: "A model of dealer hedging, not advice.",
    body: `<p><b>Band</b> (under a level, and the stripe at the chart's right edge): where 80% of 400 recalculations put that level when the uncertain inputs move. <b>OI</b>: open interest is yesterday's close; each draw scales the contracts by how much the same contracts' open interest really changed over one past session (OCC files, by call/put, distance from the price and days to expiry). <b>IV</b>: on Tradier, a price anywhere between the bid and the ask, solved for its vol (or another IV the fallback order allowed); on the OCC estimate, the gap measured against Tradier at the money. <b>ETF ratio</b>: anywhere in the QQQ or SPY ratio's range seen this session. "most" names the input that moves the level furthest on its own (hover a band for each width). Held fixed: the positioning sign, the rates and the price. A model, recomputed every 5 minutes; an input that could not be drawn is named, so a narrow band never looks more certain than it is. Whether narrow bands hold better is being measured (studies/band_width): no result yet.</p><p><b>Regime line</b>: at each saved snapshot since the futures session start, (the close of the last 1-minute candle that had closed by then − that snapshot's zero gamma) ÷ today's ±1σ expected move. Above the middle line price sat above zero gamma; a vertical tick marks each crossing.</p><p><b>σ strip</b>: every level within ±3σ of the price, in units of today's expected move, so NQ and ES read on one scale.</p><p><b>Field ladder</b>: each level with its distance in points and σ. The bar is the model's gamma at that price in the newest snapshot; the thin strips between rows are the net gamma between two levels. A level within 0.25σ lifts and its chart line thickens; one beyond 2σ dims. After the open, a level whose first touch broke (the track record's rule: 15 minutes later price is past it by a quarter of the 15-minute expected move, on delayed 1-minute bars) is struck through with the time.</p><p><b>Price</b> is Yahoo's delayed futures candle, with its time; levels are in futures prices with the mapping frozen at the open.</p>`,
    watch: ["σ to zero gamma near 0: the regime can change", "A level lifting: price is within a quarter of a day's move of it"]},
  clock: {title: "Charm clock", tldr: "Today's options repriced at later times in the session: where zero gamma, the walls and the levels' gamma would be if only time passed.", isnt: "A model, not a forecast: price, IV and positions all change during the day.",
    body: `<p>Each column is a time left in today's cash session (now + 30 min, each full hour, the close − 15 min, the close − 1 min). At each time every contract keeps its implied volatility, open interest and sign, and the price stays where it is now; only the time to expiry shrinks, and contracts that expire by then drop out.</p><p><b>Zero gamma, walls</b>: the same rules as the live levels, on the repriced chain. <b>Level rows</b>: how much a level's gamma (the strikes within half a band) grows or fades by then. <b>Charm flow</b>: the modeled dealers' hedge flow per hour from time passing alone, in dollars of the index: + is demand (their purchases), − is supply (their sales), the opposite of their delta change. The same sign as the charm flow on Levels and the Bias page. <b>Pin candidate</b>: the strike with the most gamma within 0.5σ of the price at the close − 15 min.</p><p>Recomputed with every snapshot. Method: docs/METHODOLOGY.md 4e.</p>`,
    watch: ["Zero gamma drifting toward the price as the day passes", "A level fading toward 0%: its pull weakens into the close"]},
  paste: {title: "The scheduled paste", tldr: "One text block that carries all levels to TradingView.",
    body: `<p>Published every 30 minutes (:00 and :30 ET), plus 9:45 AM ET, from the same calculation as the Levels page (the paste names its chain, Tradier on this PC or the OCC estimate, and the indicator shows it). One paste holds NQ and ES; each chart draws only its own market. The indicator marks levels stale after 90 minutes.</p>`},
  sandbox: {title: "Sandbox", tldr: "Your own terminal: any card from any page, NQ and ES side by side, arranged the way you trade.", isnt: "Not new numbers: each tile is the same card as on its page, with the same data and the same times.",
    body: `<p><b>Add card</b> lists every card on the site by page. Pick NQ, ES or NQ + ES: NQ + ES adds the card twice, side by side. A layout holds up to 16 tiles.</p><p>Each tile's top bar shows its market and when it last got its data (it says offline while it cannot reach the data, and retries by itself). The page name on the right opens that page.</p><p><b>Edit layout</b>: drag a tile by its top bar to move it and by its corner to resize it; × removes it and Undo brings it back; the arrows button fits the height to the card. With the keyboard: Tab to a tile's handle, then the arrow keys move it, Shift and the arrow keys resize it, Delete removes it.</p><p><b>Layouts</b>: NQ, ES and NQ + ES are templates you can change (Reset puts one back as it was); New, Duplicate and Import make your own. They are saved in this browser: the app on this PC and the website each keep their own, and <b>Copy as text</b> then <b>Import from text</b> moves one between them.</p>`,
    watch: ["A tile's top bar saying offline: it shows its last data until the next pull works"]},
};
const PAGE_HELP = {cockpit: "cockpit", sandbox: "sandbox", levels: "regime", ladder: "livetable", heatmap: "heatmap", screener: "screener", bias: "bias", briefings: "briefings", news: "calendar", indicator: "indicator", library: "library", glossary: "glossary", track: "track", backtest: "studies", quant: "quant", health: "health", settings: "settings"};
let exKey = null, exTile = "";      // exTile: the Sandbox tile (market|page) that opened it, "" for this page
// mk, from: a Sandbox tile's market and page (its "?" opens this drawer for what the tile shows)
function openExplain(key, mk, from){
  if(EMBED){ if(TILE) TILE.explain(key, EMBED.m, EMBED.page); return; }
  const h = HELP[key]; if(!h) return;
  exKey = key; exTile = mk || from ? (mk || "") + "|" + (from || "") : "";
  const M = mk || market, P = from || page;
  $("exKicker").textContent = "Explain · " + (PAGES.find(p => p[0] === P) || ["", ""])[1] + (mk && from ? " · " + mk : "");
  $("exTitle").textContent = h.title;
  const w = curW(M), s = w && w.result && w.result.summary, L = w && w.result && (w.result.mapped || s);
  const live = h.live && s ? `<h4>Right now (${esc(M)})</h4><div class="live">${esc(h.live(w, s, L))}</div>` : "";
  const parts = h.body.split(/(?=<p>)/), first = parts.shift() || "";
  const rest = parts.join("") + (h.watch ? `<h4>What to watch</h4><ul>${h.watch.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : "");
  $("exBody").innerHTML = `<div class="tldr">${h.tldr}</div>${h.isnt ? `<div class="ex-not">${h.isnt}</div>` : ""}${first}${live}`
    + (rest ? `<details class="ex-fold"><summary>More</summary>${rest}</details>` : "");
  const rel = [...document.querySelectorAll(`#${P}View [data-help]`)].map(e => e.dataset.help).filter((k, i, a) => HELP[k] && k !== key && a.indexOf(k) === i);
  const lesson = (window.GEX_LIBRARY || {lessons: []}).lessons.find(l => l.id === ((window.GEX_LIBRARY || {}).forHelp || {})[key]);
  $("exMore").innerHTML = (lesson ? `<button class="ex-learn" data-lesson="${esc(lesson.id)}"><span class="eyebrow">Learn the basics</span><b>${esc(lesson.title)}</b><span>${lesson.minutes} min lesson in the Library →</span></button>` : "")
    + (rel.length ? `<span class="eyebrow w-100">Also on this page</span>` + rel.map(k => `<button data-k="${k}">${esc(HELP[k].title)}</button>`).join("") : "")
    + (() => { const ts = glTermsIn(h.title + " " + h.tldr + " " + (h.isnt || "") + " " + h.body); return ts.length ? `<span class="eyebrow w-100">Terms in the glossary</span>` + ts.map(t => `<button data-g="${esc(t)}">${esc(t)}</button>`).join("") : ""; })();
  [...$("exMore").querySelectorAll("button[data-g]")].forEach(b => b.onclick = () => openGlossary(b.dataset.g));
  [...$("exMore").querySelectorAll("button[data-k]")].forEach(b => b.onclick = () => openExplain(b.dataset.k, mk, from));
  const lb = $("exMore").querySelector("[data-lesson]");
  if(lb) lb.onclick = () => { closeExplain(); openLesson(lb.dataset.lesson); };
  document.querySelectorAll(".ex").forEach(b => b.classList.toggle("on", b.dataset.help === key));
  $("explain").classList.add("open"); $("explain").setAttribute("aria-hidden", "false"); $("explain").inert = false; document.body.classList.add("ex-open");
}
function closeExplain(){
  $("explain").classList.remove("open"); $("explain").setAttribute("aria-hidden", "true"); $("explain").inert = true; document.body.classList.remove("ex-open");
  document.querySelectorAll(".ex.on").forEach(b => b.classList.remove("on")); exKey = null;
}
$("explainTab").onclick = () => exKey ? closeExplain() : openExplain(PAGE_HELP[page] || "regime");
$("exClose").onclick = closeExplain;
document.querySelectorAll("[data-help]").forEach(el => {
  const key = el.dataset.help; if(!HELP[key]) return;
  const b = document.createElement("button");
  b.className = "ex"; b.textContent = "?"; b.title = "Explain: " + HELP[key].title; b.dataset.help = key; b.setAttribute("aria-label", "Explain " + HELP[key].title);
  b.onclick = e => { e.stopPropagation(); exKey === key ? closeExplain() : openExplain(key); };
  const head = [...el.children].find(c => c.classList.contains("head"));
  const title = head && head.querySelector("h2, .eyebrow");
  if(title) title.after(b);                  // right after the module's title, so it never wraps away
  else (head || el).appendChild(b);
});

// ---------- light / dark mode (the page sets the saved theme before it paints; see index.html)
// the look of the whole site (owner, 9 Dec 2026): Holo terminal (default), Classic, Gamma field or σ-space, on <html data-ui>
// the chart's own settings (Settings > Chart, owner 11 Dec 2026): empty means the look's colour; saved in this browser
const CHART_DEF = {up: "", down: "", bg: "", vwap: "", grid: "faint"};
let chartSet = (() => { try { return Object.assign({}, CHART_DEF, JSON.parse(store.get("gex.chart", "{}"))); } catch(e){ return {...CHART_DEF}; } })();
const chUp = () => chartSet.up || lcVar("--good"), chDn = () => chartSet.down || lcVar("--bad");
const chBg = () => chartSet.bg || lcVar("--panel"), chVw = () => chartSet.vwap || lcVar("--warn");
const UI_LOOKS = ["holo", "classic", "field", "space"];
function setUi(u){
  if(!UI_LOOKS.includes(u)) u = "holo";
  document.documentElement.dataset.ui = u; store.set("gex.ui", u); uiMark();
  if(window.__hmTheme) window.__hmTheme();
}
// each look's preview in Settings: two small Cockpit cards drawn in that look (CSS only, so it follows the theme)
document.querySelectorAll(".ui-sw").forEach(s => { s.innerHTML = `<i class="pv-c"><i class="pv-h">Regime</i><i class="pv-n neg">−γ negative</i><i class="pv-bar"></i></i>`
  + `<i class="pv-c"><i class="pv-h">σ to flip</i><i class="pv-n">−0.82σ</i><i class="pv-h">example</i></i>`; });   // fits 89 px in Holo's capitals at 1366 (sweep L2)
function uiMark(){
  const u = document.documentElement.dataset.ui, th = document.documentElement.dataset.theme;
  document.querySelectorAll("#uiOpts [data-ui]").forEach(b => { b.setAttribute("aria-checked", String(b.dataset.ui === u)); b.tabIndex = b.dataset.ui === u ? 0 : -1; });
  document.querySelectorAll("#thOpts [data-th]").forEach(b => { b.setAttribute("aria-checked", String(b.dataset.th === th)); b.tabIndex = b.dataset.th === th ? 0 : -1; });
}
function radioKeys(box, pick){                       // arrow keys move the choice, as in any radio group
  box.addEventListener("keydown", e => {
    if(!/^Arrow/.test(e.key)) return; e.preventDefault();
    const bs = [...box.querySelectorAll("[role=radio]")], i = bs.indexOf(document.activeElement), d = /Right|Down/.test(e.key) ? 1 : -1;
    const n = bs[(i + d + bs.length) % bs.length]; pick(n); n.focus();
  });
}
function setTheme(t){
  document.documentElement.dataset.theme = t; store.set("gex.theme", t); uiMark();
  $("themeBtn").title = `Switch to ${t === "light" ? "dark" : "light"} mode (T)`;
  if(window.__hmTheme) window.__hmTheme();          // the heatmap chart takes its colours from the theme
  if(window.__chartMark) window.__chartMark();      // the Chart settings show the new look's colours
  // the window's title bar takes the page's own background (the app window and phones colour it from this)
  const tc = document.querySelector('meta[name="theme-color"]');
  if(tc) tc.content = hexOf(getComputedStyle(document.body).backgroundColor);
}
// any CSS colour (the tokens are oklch) as #rrggbb, which every title bar reads
function hexOf(css){
  try {
    const c = document.createElement("canvas"); c.width = c.height = 1;
    const x = c.getContext("2d"); x.fillStyle = css; x.fillRect(0, 0, 1, 1);
    return "#" + [...x.getImageData(0, 0, 1, 1).data.slice(0, 3)].map(v => v.toString(16).padStart(2, "0")).join("");
  } catch(e) { return css; }
}
function chartSetApply(){
  store.set("gex.chart", JSON.stringify(chartSet));
  if(window.__hmTheme) window.__hmTheme();
  if($("cockpitView") && !$("cockpitView").hidden) renderCockpit();
}
function chartSetMark(){
  for(const k of ["up", "down", "bg", "vwap"]){ const el = $("chs-" + k); if(el) el.value = hexOf(k === "up" ? chUp() : k === "down" ? chDn() : k === "bg" ? chBg() : chVw()); }
  const gs = $("chs-grid"); if(gs) gs.value = chartSet.grid;
}
for(const k of ["up", "down", "bg", "vwap"]){ const el = $("chs-" + k); if(el) el.addEventListener("input", () => { chartSet[k] = el.value; chartSetApply(); }); }
if($("chs-grid")) $("chs-grid").onchange = () => { chartSet.grid = $("chs-grid").value; chartSetApply(); };
if($("chs-reset")) $("chs-reset").onclick = () => { chartSet = {...CHART_DEF}; chartSetApply(); chartSetMark(); };
$("themeBtn").onclick = () => setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
setTheme(document.documentElement.dataset.theme === "light" ? "light" : "dark");

// ---------- command line
const COMMANDS = [
  ...PAGES.map(([p, name, code]) => ({code, desc: `Open ${name}`, run: () => setPage(p)})),
  {code: "NQ", desc: "Switch to NQ", run: () => setMarket("NQ")}, {code: "ES", desc: "Switch to ES", run: () => setMarket("ES")},
  {code: "COPY", desc: "Copy the TradingView paste (NQ + ES)", run: () => $("copyAll").click()},
  {code: "COPYNQ", desc: "Copy the NQ paste only", run: () => copyFrom(pineUrl("NQ"), "the scheduled update for NQ")},
  {code: "COPYES", desc: "Copy the ES paste only", run: () => copyFrom(pineUrl("ES"), "the scheduled update for ES")},
  {code: "CODE", desc: "Copy the indicator's source code", run: async () => { if(!ind) await loadIndicator(); copyCode(); }},
  {code: "EXPLAIN", desc: "Explain this page", run: () => openExplain(PAGE_HELP[page] || "regime")},
  {code: "REFRESH", desc: "Reload all data now", run: () => { load(); loadNews(); loadPosts(); toast("Refreshing data..."); }},
  {code: "HELP", desc: "Keyboard shortcuts", run: () => showKeys(true)},
  {code: "NOTES", desc: "Show or hide the notes under numbers", run: () => $("notesBtn").click()},
  {code: "LIGHT", desc: "Light mode", run: () => setTheme("light")}, {code: "DARK", desc: "Dark (night) mode", run: () => setTheme("dark")},
  {code: "LEARN", desc: "Start the beginner course", run: () => openLesson(LIB.lessons[0].id)},
  {code: "GLOSSARY", desc: "Open the A-Z glossary", run: () => setPage("glossary")},
  {code: "PASTES", desc: "Past days' 9:30 AM level pastes, for backtesting", run: showPastes},
  {code: "SET", desc: "Settings: the look of the site (Holo terminal, Classic, Gamma field, σ-space) and the theme", run: () => setPage("settings")},
  {code: "COCKPIT", desc: "Open the Cockpit: the session on one screen", run: () => setPage("cockpit")},
  {code: "QUANT", desc: "Open the Quant desk: implied vs realized, the vol forecast, the shape of returns", run: () => setPage("quant")},
  {code: "FOCUS", desc: "Cockpit focus: the chart, the three nearest levels, the regime and the price (F)", run: () => ckSetMode("focus")},
  {code: "MC", desc: "Cockpit mission control: NQ and ES side by side (M)", run: () => ckSetMode("mc")},
  {code: "GLANCE", desc: "Levels at a glance: price, key levels, plan, map", run: () => { setDensity("glance"); setPage("levels"); }},
  {code: "WORK", desc: "Levels: today's full screen", run: () => { setDensity("work"); setPage("levels"); }},
  {code: "STUDY", desc: "Levels with history and every number open", run: () => { setDensity("study"); setPage("levels"); }},
];
// the command bar also finds today's levels (the same prices as Levels, in the same units) and every glossary term
const CMD_LEVELS = [["CW", "Call wall", s => pickP(s.call_wall)], ["PW", "Put wall", s => pickP(s.put_wall)], ["ZG", "Zero gamma", s => pickP(s.zero_gamma)],
  ["AG", "Abs gamma", s => pickP(s.abs_gamma)], ["C1", "C1, first expiry", (s, lv) => lv.C1], ["P1", "P1, first expiry", (s, lv) => lv.P1],
  ["AB1", "Ab1, first expiry", (s, lv) => lv.Ab1], ["FLIP", "0DTE flip", (s, lv) => lv.flip]];
function cmdLevels(){
  const w = curW(), r = w && w.result; if(!r) return [];
  const s = r.mapped || r.summary, lv = (r.session && r.session.levels) || {}, ref = (r.mapped || {}).futures_equiv_of_ref ?? s.ref_price;
  return CMD_LEVELS.map(([code, name, get]) => { const v = get(s, lv);
    return {code, kind: "Level", desc: v == null ? `${market} ${name}: unavailable (Levels says why)` : `${market} ${name} ${num(v, 2)} · ${signed(v - ref, 0)} pts from ${num(ref, 2)}`,
      run: () => { setPage("levels"); const el = $("lvMap"); if(el) el.scrollIntoView({block: "center"}); }}; });
}
const cmdTerms = () => LIB.glossary.map(([t, d]) => ({code: t, kind: "Term", desc: d, run: () => openGlossary(t)}));
// ranking: an exact or starting code, a level named in words, a word in a description, then terms; at most 12, terms from 2 letters
function cmdSearch(q, pool){
  q = q.trim().toLowerCase();
  if(!q) return pool.filter(c => !c.kind);
  const score = c => { const code = c.code.toLowerCase(), desc = c.desc.toLowerCase();
    if(code === q) return 0; if(code.startsWith(q)) return 1; if(new RegExp("\\b" + q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).test(desc)) return 2;
    return desc.includes(q) || code.includes(q) ? 3 : 9; };
  const rank = c => { const s = score(c); return c.kind === "Level" && s === 2 ? .4 : s + (c.kind === "Term" ? .5 : 0); };   // a level named in words beats the term of that name
  return pool.filter(c => (c.kind !== "Term" || q.length >= 2) && score(c) < 9).map((c, i) => [rank(c), i, c])
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]).slice(0, 12).map(x => x[2]);
}
let cmdSel = 0;
function cmdMatches(q){ return cmdSearch(q, [...COMMANDS, ...cmdLevels(), ...cmdTerms()]); }
function renderCmdList(){
  const ms = cmdMatches($("cmd").value), list = $("cmdList"), box = $("cmd");
  if(document.activeElement !== box){ list.hidden = true; box.setAttribute("aria-expanded", "false"); return; }
  cmdSel = Math.min(cmdSel, Math.max(0, ms.length - 1));
  list.innerHTML = ms.map((c, i) => `<div class="${i === cmdSel ? "on" : ""}" data-i="${i}" id="cmdOpt${i}" role="option" aria-selected="${i === cmdSel}"><b>${esc(c.kind === "Term" ? "TERM" : c.code)}</b><span>${c.kind === "Term" ? `<em>${esc(c.code)}</em> ` : ""}${esc(c.desc)}</span><span>${c.kind || "↵"}</span></div>`).join("")
    || `<div role="option" aria-disabled="true"><b>?</b><span>Nothing found. Try a page (LIVE), a level (CW) or a term (gamma)</span><span></span></div>`;
  list.hidden = false; box.setAttribute("aria-expanded", "true");
  box.setAttribute("aria-activedescendant", ms.length ? "cmdOpt" + cmdSel : "");
  [...list.querySelectorAll("[data-i]")].forEach(el => el.onmousedown = e => { e.preventDefault(); runCmd(ms[Number(el.dataset.i)]); });
  const on = list.querySelector(".on"); if(on) on.scrollIntoView({block: "nearest"});
}
function runCmd(c){ if(!c) return; $("cmd").value = ""; $("cmd").blur(); $("cmdList").hidden = true; document.body.classList.remove("cmd-open"); c.run(); }
$("cmd").addEventListener("input", () => { cmdSel = 0; renderCmdList(); });
$("cmd").addEventListener("focus", renderCmdList);
$("cmd").addEventListener("blur", () => setTimeout(() => { $("cmdList").hidden = true; }, 120));
$("cmd").addEventListener("keydown", e => {
  const ms = cmdMatches($("cmd").value);
  if(e.key === "ArrowDown"){ cmdSel = Math.min(ms.length - 1, cmdSel + 1); renderCmdList(); e.preventDefault(); }
  else if(e.key === "ArrowUp"){ cmdSel = Math.max(0, cmdSel - 1); renderCmdList(); e.preventDefault(); }
  else if(e.key === "Enter"){ runCmd(ms[cmdSel]); e.preventDefault(); }          // an exact code ranks first
  else if(e.key === "Escape"){ $("cmd").value = ""; $("cmd").blur(); document.body.classList.remove("cmd-open"); $("cmd").setAttribute("aria-expanded", "false"); }
});

// ---------- keyboard
const KEYS = [["/  or  Ctrl+K", "Search pages, levels, terms and commands"], ["1 - 9, 0", "Pages (Levels, Live table, Heatmap, Screener, Bias, Track record, Briefings, News, Indicator, Library); GLOS opens the Glossary"],
  ["N  /  E", "Switch to NQ / ES"], ["X", "Explain this page"], ["T", "Light / dark mode"], ["D", "Notes under numbers on / off"], ["C", "Copy the TradingView paste"], ["F", "Cockpit: focus (the chart, the three nearest levels, the regime and the price)"], ["M", "Cockpit: mission control (NQ and ES side by side, 1366 px and up)"], ["?", "This list"], ["Esc", "Close panels"]];
// a dialog takes the focus when it opens (its close button) and gives it back to what opened it when it closes
var dlgFrom = null;
function dlgShow(id, on){
  const el = $(id);
  if(on){ if(el.hidden) dlgFrom = document.activeElement; el.hidden = false; const c = el.querySelector(".ex-close"); if(c && !el.contains(document.activeElement)) c.focus(); }
  else if(!el.hidden){ el.hidden = true; if(dlgFrom && dlgFrom.isConnected && dlgFrom.focus) dlgFrom.focus(); dlgFrom = null; }
}
function showKeys(on){ dlgShow("keys", on); if(on) $("keysGrid").innerHTML = KEYS.map(([k, d]) => `<kbd>${esc(k)}</kbd><span>${esc(d)}</span>`).join(""); }
$("keysBtn").onclick = () => showKeys(true);
// one-line notes under the numbers: off by default for a clean screen; the Explain panel has the full text
function setNotes(on){ document.body.classList.toggle("notes", on); $("notesBtn").setAttribute("aria-pressed", String(on)); store.set("gex.notes", on ? "1" : "0"); }
$("notesBtn").onclick = () => setNotes(!document.body.classList.contains("notes"));
setNotes(store.get("gex.notes", "0") === "1");
document.querySelectorAll("#uiOpts [data-ui]").forEach(b => b.onclick = () => setUi(b.dataset.ui));
document.querySelectorAll("#thOpts [data-th]").forEach(b => b.onclick = () => setTheme(b.dataset.th));
radioKeys($("uiOpts"), b => setUi(b.dataset.ui)); radioKeys($("thOpts"), b => setTheme(b.dataset.th));
uiMark();
$("keysClose").onclick = () => showKeys(false);
$("keys").onclick = e => { if(e.target === $("keys")) showKeys(false); };
// rows and posts that open on a click also open with Enter or Space
document.addEventListener("keydown", e => {
  if((e.key === "Enter" || e.key === " ") && e.target.matches && e.target.matches('[role="button"][tabindex]')){ e.preventDefault(); e.target.click(); }
});
function onKeys(e){
  const typing = /INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || "");
  if((e.key === "k" && (e.ctrlKey || e.metaKey)) || (e.key === "/" && !typing)){ e.preventDefault(); $("cmd").focus(); return; }
  if(e.key === "Escape"){ showKeys(false); closeExplain(); dlgShow("copyBox", false); closeStockChart(); sbxEscape(); return; }
  if(typing || e.ctrlKey || e.metaKey || e.altKey) return;
  const n = e.key === "0" ? 10 : Number(e.key);
  if(n >= 1 && n <= PAGES.length) setPage(PAGES[n - 1][0]);
  else if(e.key === "n" || e.key === "N") setMarket("NQ");
  else if(e.key === "e" || e.key === "E") setMarket("ES");
  else if(e.key === "x" || e.key === "X") $("explainTab").click();
  else if(e.key === "t" || e.key === "T") $("themeBtn").click();
  else if(e.key === "d" || e.key === "D") $("notesBtn").click();
  else if(e.key === "c" || e.key === "C") $("copyAll").click();
  else if((e.key === "f" || e.key === "F") && page === "cockpit") ckSetMode("focus");
  else if((e.key === "m" || e.key === "M") && page === "cockpit") ckSetMode("mc");
  else if(e.key === "?") showKeys(true);
}
document.addEventListener("keydown", e => {
  if(!EMBED) return onKeys(e);
  // a tile: Escape closes what is open inside it; the site's shortcuts go to the main window
  if(e.key === "Escape"){ dlgShow("copyBox", false); closeStockChart(); }
  const typing = /INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || "");
  if(typing && e.key !== "Escape") return;
  if((e.key === "k" && (e.ctrlKey || e.metaKey)) || e.key === "/") e.preventDefault();
  if(TILE) TILE.key({key: e.key, ctrlKey: e.ctrlKey, metaKey: e.metaKey, altKey: e.altKey});
});


// ---------- Library: the beginner course (content in assets/library.js)
const LIB = window.GEX_LIBRARY || {chapters: [], lessons: [], glossary: [], diagrams: {}, forHelp: {}};
let libLesson = store.get("gex.lib", LIB.lessons[0] ? LIB.lessons[0].id : ""), libTab = "course";
const libRead = (() => { try { return new Set(JSON.parse(store.get("gex.libread", "[]"))); } catch(e){ return new Set(); } })();
const saveRead = () => store.set("gex.libread", JSON.stringify([...libRead]));
function openLesson(id){ if(EMBED){ if(TILE) TILE.lesson(id); return; } libLesson = id; store.set("gex.lib", id); libTab = "course"; if(page !== "library") setPage("library"); else renderLibrary(); document.querySelector(".area").scrollTo({top: 0, behavior: "auto"}); }
function renderLibrary(){
  const q = ($("libSearch").value || "").trim().toLowerCase();
  const hit = s => !q || s.toLowerCase().includes(q);
  $("libTabs").innerHTML = [["course", "Course"], ["glossary", "Glossary"]].map(([k, t]) => `<button role="tab" aria-selected="${libTab === k}" data-k="${k}">${t}</button>`).join("");
  [...$("libTabs").children].forEach(b => b.onclick = () => { if(b.dataset.k === "glossary") return setPage("glossary"); libTab = b.dataset.k; renderLibrary(); });
  const n = LIB.lessons.length, done = LIB.lessons.filter(l => libRead.has(l.id)).length;
  $("libBar").style.width = (n ? 100 * done / n : 0) + "%";
  $("libCount").textContent = `${done} of ${n} lessons read`;
  const visible = LIB.lessons.filter(l => hit(l.title + " " + l.oneLiner + " " + l.body.replace(/<[^>]+>/g, " ")));
  $("libToc").innerHTML = LIB.chapters.map(([ck, ct]) => {
    const ls = visible.filter(l => l.chapter === ck);
    return ls.length ? `<div class="toc-ch">${esc(ct)}</div>` + ls.map(l => `<button class="toc-l${l.id === libLesson ? " on" : ""}" data-l="${esc(l.id)}"><i class="${libRead.has(l.id) ? "rd" : ""}"></i><span>${esc(l.title)}</span><em>${l.minutes}m</em></button>`).join("") : "";
  }).join("") || `<div class="expl m-2">No lesson matches "${esc(q)}".</div>`;
  [...$("libToc").querySelectorAll("[data-l]")].forEach(b => b.onclick = () => openLesson(b.dataset.l));
  const i = Math.max(0, LIB.lessons.findIndex(l => l.id === libLesson)), L = LIB.lessons[i];
  if(!L){ $("libArticle").innerHTML = ""; return; }
  const ch = (LIB.chapters.find(c => c[0] === L.chapter) || ["", ""])[1];
  const body = L.body.replace(/\{\{d:(\w+)\}\}/g, (_, k) => LIB.diagrams[k] ? `<figure class="lib-fig">${LIB.diagrams[k]()}</figure>` : "");
  const prev = LIB.lessons[i - 1], next = LIB.lessons[i + 1];
  $("libArticle").innerHTML = `<div class="eyebrow">${esc(ch)} · lesson ${i + 1} of ${n} · ${L.minutes} min</div>
    <h2 class="lib-title">${esc(L.title)}</h2>
    <div class="lib-one">${esc(L.oneLiner)}</div>
    <div class="lib-body">${body}</div>
    ${L.points ? `<div class="lib-key"><div class="eyebrow">Key points</div><ul>${L.points.map(x => `<li>${esc(x)}</li>`).join("")}</ul></div>` : ""}
    ${L.example ? `<div class="lib-ex"><div class="eyebrow">Example</div><p>${esc(L.example)}</p></div>` : ""}
    ${L.gex ? `<button class="btn ghost lib-try" data-p="${esc(L.gex[0])}">Try it in INTRAQ: ${esc(L.gex[1])} →</button>` : ""}
    ${L.quiz ? `<div class="lib-quiz" id="libQuiz"><div class="eyebrow">Quick check</div><p class="q">${esc(L.quiz.q)}</p>
      <div class="choices">${L.quiz.choices.map((c, k) => `<button data-k="${k}">${esc(c)}</button>`).join("")}</div><p class="why" hidden></p></div>` : ""}
    <div class="lib-nav">${prev ? `<button class="btn ghost" data-l="${esc(prev.id)}">← ${esc(prev.title)}</button>` : "<span></span>"}
      <button class="btn ghost" id="libMark">${libRead.has(L.id) ? "✓ Read" : "Mark as read"}</button>
      ${next ? `<button class="btn" data-l="${esc(next.id)}">${esc(next.title)} →</button>` : `<span></span>`}</div>`;
  [...$("libArticle").querySelectorAll(".lib-nav [data-l]")].forEach(b => b.onclick = () => { libRead.add(L.id); saveRead(); openLesson(b.dataset.l); });
  $("libMark").onclick = () => { libRead.has(L.id) ? libRead.delete(L.id) : libRead.add(L.id); saveRead(); renderLibrary(); };
  const tryBtn = $("libArticle").querySelector(".lib-try");
  if(tryBtn) tryBtn.onclick = () => setPage(tryBtn.dataset.p);
  const qz = $("libQuiz");
  if(qz) [...qz.querySelectorAll(".choices button")].forEach(b => b.onclick = () => {
    const right = Number(b.dataset.k) === L.quiz.answer;
    [...qz.querySelectorAll(".choices button")].forEach(x => { x.disabled = true; x.classList.toggle("right", Number(x.dataset.k) === L.quiz.answer); });
    if(!right) b.classList.add("wrong");
    const why = qz.querySelector(".why"); why.hidden = false; why.innerHTML = `<b>${right ? "Correct." : "Not quite."}</b> ${esc(L.quiz.why)}`;
    if(right){ libRead.add(L.id); saveRead(); $("libMark").textContent = "✓ Read"; $("libBar").style.width = 100 * LIB.lessons.filter(l => libRead.has(l.id)).length / n + "%";
      $("libCount").textContent = `${LIB.lessons.filter(l => libRead.has(l.id)).length} of ${n} lessons read`; }
  });
}
$("libSearch").addEventListener("input", renderLibrary);


// ---------- Track record: live sessions graded against what happened, plus the historical backtest
let trk = null, trkM = (EMBED && EMBED.m) || store.get("gex.trkm", "ALL"), btM = (EMBED && EMBED.m) || store.get("gex.btm", "ES");
async function loadTrack(){
  try { trk = await (await fetchFresh(API.track)).json(); }
  catch(e){ trk = trk || {error: offline()}; }
  renderTrack();
  await Promise.allSettled([loadTrackTradier(), loadTrackSmile(), loadTrackOcc()]);    // the page's heights are measured after all
}
// the smile estimate's separate record (trackrecord/smile_series.py): this PC only, so the hosted copy never asks
// the Tradier record (trackrecord/tradier_series.py): this PC only, the levels the local site shows, graded
let trkTradier;             // undefined while loading, null when it did not answer
// the lead record first (owner, STOP 1, 14 Dec 2026): on this PC the Tradier record (the real chain), on the public
// site the OCC estimate's (the only one it can show); the main record follows, with why it stopped. The lead card is
// shown while it loads (its reserved height, DEFAULT_H by its written place), and the market filter heads the page.
(function leadRecord(){
  const lead = $(STATIC ? "trkOcc" : "trkTradier"), hero = document.querySelector("#trackView .trk-hero");
  if(!lead || !hero || (!STATIC && store.get("gex.tradierOff", "") === "1")) return;    // remembered: no jump each load
  hero.before(lead);
  lead.classList.remove("mt-3"); hero.classList.add("mt-3");
  lead.hidden = false;
  const sp = document.createElement("span"); sp.className = "spacer";
  lead.querySelector(".head").append(sp, $("trkMarket"));
  $(STATIC ? "trkOccKpis" : "trkTradierKpis").innerHTML = `<div class="skeleton">Loading</div>`;
})();
function unlead(){
  const lead = $("trkTradier"), hero = document.querySelector("#trackView .trk-hero");
  lead.hidden = true;
  if(lead.nextElementSibling === hero) hero.after(lead); else return;      // already in its written place
  hero.classList.remove("mt-3"); lead.classList.add("mt-3");
  hero.querySelector(".head").append($("trkMarket"));
}
async function loadTrackTradier(){
  if(STATIC) return;
  try { const r = await fetchFresh("/api/trackrecord-tradier"); trkTradier = r.ok ? await r.json() : r.status === 404 ? {off: true} : null; } catch(e){ trkTradier = null; }
  renderTrackTradier();
}
function renderTrackTradier(){
  const T = trkTradier;
  if(STATIC || T === undefined) return;               // the public site has none; while loading, its skeleton stays
  if(T && T.off){ store.set("gex.tradierOff", "1"); unlead(); return; }    // no Tradier series here: the main record leads
  store.set("gex.tradierOff", "");
  $("trkTradier").hidden = false;                     // also where it was remembered off and is on again
  if(!T || !T.stats){ $("trkTradierKpis").innerHTML = `<div class="expl">Unavailable: this PC's Tradier record did not answer${T && T.error ? ` (${esc(T.error)})` : ""}.</div>`; return; }
  const S = T.stats[trkM] || T.stats.ALL || {sessions: 0}, n = S.sessions || 0;
  const emc = S.em_close || {}, wh = S.walls_held || {}, bi = S.bias || {}, c = T.counts || {};
  $("trkTradierSub").textContent = `this PC only · since ${sday(T.started)} · as of ${qtWhen(T.now)}`;
  $("trkTradierKpis").innerHTML =
    kpi("Sessions graded", num(n, 0), n < 20 ? `<span class="trk-tag warn">early: ${n} of 20</span>` : `<span class="trk-tag good">sample ok</span>`)
    + kpi("Close inside expected move", pct(emc.rate), emc.n ? `${emc.k} of ${emc.n} · a fair band holds 68%` : "no graded sessions yet")
    + kpi("Walls held when touched", pct(wh.rate), wh.n ? `${wh.k} of ${wh.n} touches` : "no wall touched yet")
    + kpi("Bias direction right", pct(bi.rate), bi.n ? `${bi.k} of ${bi.n} calls · baseline ${pct(bi.baseline)}` : "no directional calls graded yet");
  const pend = (T.sessions || []).filter(s => s.status === "pending" && (trkM === "ALL" || s.market === trkM)).length;
  const R = (T.stats_rebuilt || {})[trkM] || (T.stats_rebuilt || {}).ALL || {}, r = R.sessions || 0;
  const P = T.paired || {};
  const paired = !P.n ? "" : P.status === "tested"
    ? ` Vs the OCC estimate, ${P.n} paired sessions (${P.definition} ${P.hash}): ` + Object.entries(P.measures || {}).map(([k, m]) => `${({em_calibration: "expected-move fit", walls_held: "walls held", bias_right: "bias"})[k] || k}: ${m.verdict}`).join("; ") + "."
    : ` Vs the OCC estimate: ${P.n} paired session${P.n === 1 ? "" : "s"} of the ${P.min_pairs} needed.`;
  // the facts only, each with its count; how the record works is behind its "?" (track_tradier), 12 Dec 2026
  $("trkTradierNote").textContent = ((c.cloud ? ` ${c.cloud} morning${c.cloud === 1 ? "" : "s"} from the cloud capture.` : "")
    + (pend ? ` ${pend} plan${pend === 1 ? "" : "s"} waiting for the close.` : "")
    + (r ? ` Rebuilt, graded apart: ${r} morning${r === 1 ? "" : "s"}, close inside the expected move ${pct((R.em_close || {}).rate)}${(R.em_close || {}).n ? ` (${R.em_close.k} of ${R.em_close.n})` : ""}.` : "")
    + (c.missed ? ` Missed: ${c.missed} session-market${c.missed === 1 ? "" : "s"} (no Tradier calculation before the open).` : "")
    + paired).trim();
}
let trkSmile = null;
async function loadTrackSmile(){
  if(STATIC) return;
  try { const r = await fetchFresh("/api/trackrecord-smile"); trkSmile = r.ok ? await r.json() : null; } catch(e){ trkSmile = null; }
  renderTrackSmile();
}
function renderTrackSmile(){
  $("trkSmile").hidden = !trkSmile;
  if(!trkSmile || !trkSmile.stats) return;
  const S = trkSmile.stats[trkM] || trkSmile.stats.ALL || {sessions: 0}, n = S.sessions || 0;
  const emc = S.em_close || {}, wh = S.walls_held || {}, bi = S.bias || {};
  $("trkSmileSub").textContent = `this PC only · since ${sday(trkSmile.started)}${trkSmile.credit ? ` · ${trkSmile.credit}` : ""}`;   // the credit comes from the local data
  $("trkSmileKpis").innerHTML =
    kpi("Sessions graded", num(n, 0), n < 20 ? `<span class="trk-tag warn">early: ${n} of 20</span>` : `<span class="trk-tag good">sample ok</span>`)
    + kpi("Close inside expected move", pct(emc.rate), emc.n ? `${emc.k} of ${emc.n} · a fair band holds 68%` : "no graded sessions yet")
    + kpi("Walls held when touched", pct(wh.rate), wh.n ? `${wh.k} of ${wh.n} touches` : "no wall touched yet")
    + kpi("Bias direction right", pct(bi.rate), bi.n ? `${bi.k} of ${bi.n} calls · baseline ${pct(bi.baseline)}` : "no directional calls graded yet");
  const pend = (trkSmile.sessions || []).filter(s => s.status === "pending" && (trkM === "ALL" || s.market === trkM)).length;
  $("trkSmileNote").textContent = ((pend ? ` ${pend} plan${pend === 1 ? "" : "s"} waiting for the close.` : "")
    + (() => {     // mornings rebuilt from GitHub's save (the catch-up): their own statistics, never in the figures above
      const R = (trkSmile.stats_rebuilt || {})[trkM] || (trkSmile.stats_rebuilt || {}).ALL || {}, r = R.sessions || 0;
      return r ? ` Rebuilt, graded apart: ${r} morning${r === 1 ? "" : "s"}, close inside the expected move ${pct((R.em_close || {}).rate)}${(R.em_close || {}).n ? ` (${R.em_close.k} of ${R.em_close.n})` : ""}.` : "";
    })()).trim();
}
// the OCC estimate's separate record (trackrecord/occ_series.py): written on GitHub, this PC reads a copy from git
let trkOcc;                 // undefined while loading, null when it did not answer
async function loadTrackOcc(){
  try { const r = await fetchFresh(API.trackOcc); trkOcc = r.ok ? await r.json() : null; } catch(e){ trkOcc = null; }
  renderTrackOcc();
}
function renderTrackOcc(){
  if(trkOcc === undefined) return;
  $("trkOcc").hidden = !trkOcc && !STATIC;          // the public site's lead stays, saying it is unavailable
  if(!trkOcc || !trkOcc.stats){ if(STATIC) $("trkOccKpis").innerHTML = `<div class="expl">Unavailable: the OCC estimate's record could not be read.</div>`; return; }
  const S = trkOcc.stats[trkM] || trkOcc.stats.ALL || {sessions: 0}, n = S.sessions || 0;
  const emc = S.em_close || {}, wh = S.walls_held || {}, bi = S.bias || {};
  const R = (trkOcc.stats_rebuilt || {})[trkM] || (trkOcc.stats_rebuilt || {}).ALL || {}, r = R.sessions || 0, emr = R.em_close || {};
  const mine = (trkOcc.sessions || []).filter(s => trkM === "ALL" || s.market === trkM);
  const newest = mine.filter(s => s.plan).map(s => s.session).sort().at(-1), cp = trkOcc.copy;
  $("trkOccSub").textContent = `graded on GitHub · since ${sdayY(trkOcc.started)}${newest ? ` · newest ${sday(newest)}` : ""}`
    + (cp && cp.ok_at ? ` · copied ${new Date(cp.ok_at).toLocaleTimeString("en-US", {...ET, hour: "numeric", minute: "2-digit"})} ET` : "");
  $("trkOccKpis").innerHTML =
    kpi("Sessions graded", `${num(n, 0)} live · ${num(r, 0)} rebuilt`, n < 20 ? `<span class="trk-tag warn">early: ${n} of 20 live</span>` : `<span class="trk-tag good">sample ok</span>`)
    + kpi("Close inside expected move", pct(emc.rate), (emc.n ? `${emc.k} of ${emc.n} live` : "no live session graded yet") + (emr.n ? ` · rebuilt ${emr.k} of ${emr.n}` : "") + " · a fair band holds 68%")
    + kpi("Walls held when touched", pct(wh.rate), wh.n ? `${wh.k} of ${wh.n} touches (live)` : "no wall touched yet (live)")
    + kpi("Bias direction right", pct(bi.rate), bi.n ? `${bi.k} of ${bi.n} calls (live) · baseline ${pct(bi.baseline)}` : "no directional calls graded yet (live)");
  const pend = mine.filter(s => s.status === "pending").length, early = (trkOcc.early_close || []).map(sday);
  $("trkOccNote").textContent = "Levels graded: C1 and P1 only."
    + (early.length ? ` Early close${early.length === 1 ? "" : "s"} at 1:00 PM ET, graded with a full session's ±1σ band: ${early.join(", ")}.` : "")
    + (pend ? ` ${pend} plan${pend === 1 ? "" : "s"} waiting for the close.` : "")
    + (cp && cp.error ? ` The last copy from GitHub failed (${cp.error}); these figures are from the copy before it.` : "");
}
async function loadArchive(){
  let A;
  try { A = await (await fetchFresh(API.archive)).json(); } catch(e){ A = {unavailable: offline()}; }
  renderArchive(A);
}
function renderArchive(A){
  const day = d => d ? new Date(d + "T12:00:00Z").toLocaleDateString("en-US", {month: "short", day: "numeric", timeZone: "UTC"}) : "-";
  if(A.unavailable){ $("arcSub").textContent = "unavailable"; $("arcKpis").innerHTML = `<div class="expl">${esc(A.unavailable)}</div>`; return; }
  const thru = Object.values(A.markets).map(m => m.through).filter(Boolean).sort().at(-1);
  $("arcSub").textContent = `data through ${day(thru)}${A.via ? ` · ${A.via}` : ""} · checked ${new Date(A.checked).toLocaleTimeString("en-US", {...ET, hour: "numeric", minute: "2-digit"})} ET`;
  $("arcKpis").innerHTML = Object.entries(A.markets).map(([m, v]) => kpi(m, `${v.sessions} session${v.sessions === 1 ? "" : "s"}`, v.from ? `${day(v.from)} to ${day(v.through)}` : `starts ${day(A.first_day)}`)).join("")
    + (A.missing.length ? kpi("Missing", `${A.missing.length} day${A.missing.length === 1 ? "" : "s"}`, esc(A.missing.slice(-3).map(day).join(", ")), "var(--neg)") : "")
    + (A.error ? kpi("Last write", "failed", esc(A.error.slice(0, 80)), "var(--neg)") : "");
}
// ---------- VIX vs S&P 500, five years: the HOSTED SITE ONLY (data/vix-spx.json, gexpro/vixspx.py; owner, 8 Dec 2026)
$("vxCard").hidden = !STATIC;
let vix = null, vxMode = store.get("gex.vxmode") || "price";
async function loadVix(){
  try { vix = await (await fetchFresh(API.vixspx)).json(); } catch(e){ vix = {unavailable: offline()}; }
  renderVix();
}
function renderVix(){
  if(!vix) return;
  if(vix.unavailable){ $("vxSub").textContent = "unavailable"; $("vxKpis").innerHTML = `<div class="expl">${esc(vix.unavailable)}</div>`;
    $("vxChart").innerHTML = ""; $("vxNote").textContent = ""; return; }
  const S = vix.stats, n = vix.n, N = x => x.toLocaleString("en-US");
  const tone = S.vix_last >= 30 ? "var(--neg)" : S.vix_last >= 20 ? "var(--high-fg)" : "var(--pos)";
  const mood = S.vix_last >= 30 ? "stress" : S.vix_last >= 20 ? "elevated" : "calm";
  $("vxSub").textContent = `${sdayY(vix.window.start)} to ${sdayY(vix.window.end)} · n = ${N(n)} days · built ${new Date(vix.built).toLocaleString("en-US", {...ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit"})} ET`;
  const gauge = `<svg class="vx-gauge" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect y="2" width="100" height="2" fill="url(#vxGrad)"/><rect x="${Math.min(Math.max(S.vix_pct, 0), 99)}" width="1" height="6" class="vx-mark"/>`
    + `<defs><linearGradient id="vxGrad"><stop offset="0" stop-color="var(--pos)"/><stop offset=".5" stop-color="var(--high-fg)"/><stop offset="1" stop-color="var(--neg)"/></linearGradient></defs></svg>`;
  $("vxKpis").innerHTML = kpi("VIX now", `${num(S.vix_last)} <span class="vx-mood vx-${mood}">${mood}</span>`, `${num(S.vix_pct, 0)}th percentile of 5 years · ${sday(S.vix_last_date)}${gauge}`, tone)
    + kpi("5-year range", `${num(S.vix_min, 1)} – ${num(S.vix_max, 1)}`, `low ${sdayY(S.vix_min_date)} · high ${sdayY(S.vix_max_date)}`)
    + kpi("Median VIX", num(S.vix_median), `typical close · n = ${N(n)}`)
    + kpi("Moves together", S.corr == null ? "-" : sgn(S.corr, 2), `daily S&amp;P % vs VIX pts · n = ${N(S.corr_n)}`, S.corr < 0 ? "var(--neg)" : null);
  $("vxMode").innerHTML = [["price", "Price"], ["index", "Indexed"]].map(([k, t]) => `<button role="tab" aria-selected="${vxMode === k}" data-k="${k}">${t}</button>`).join("");
  [...$("vxMode").children].forEach(b => b.onclick = () => { vxMode = b.dataset.k; store.set("gex.vxmode", vxMode); renderVix(); });
  drawVix();
  const d = vix.dropped;
  $("vxNote").innerHTML = `<span class="vx-key"><i class="vx-ks"></i>S&amp;P 500 · left axis${vxMode === "index" ? ", first day = 100" : ""}</span>`
    + `<span class="vx-key"><i class="vx-kv"></i>VIX · right axis</span><span class="vx-key"><i class="vx-band"></i>VIX above 30</span><br>`
    + `S&amp;P 500 ${sgn(S.spx_change_pct, 1)}% over the window, on the ${N(n)} days both series have`
    + `${d.vix_only + d.spx_only ? ` (${d.vix_only} VIX-only and ${d.spx_only} S&amp;P-only days left out)` : ""}. `
    + `Sources: ${esc(vix.sources.vix)}, to ${sday(vix.asof.vix)}; ${esc(vix.sources.spx)}, to ${sday(vix.asof.spx)}. Historical, not a signal; not investment advice.`;
}
function drawVix(){
  const svg = $("vxChart"), rows = vix.series, W = Math.max($("vxWrap").clientWidth, 280), H = 340, pl = 54, pr = 40, pt = 14, pb = 26;
  if(!rows || rows.length < 2){ svg.innerHTML = ""; return; }
  const s0 = rows[0][1], sv = r => vxMode === "index" ? r[1] / s0 * 100 : r[1];
  const ext = a => { const lo = Math.min(...a), hi = Math.max(...a), pad = (hi - lo) * 0.06 || 1; return [lo - pad, hi + pad]; };
  const [sLo, sHi] = ext(rows.map(sv)), vLo = 0, vHi = Math.max(...rows.map(r => r[2])) * 1.08;
  const x = i => pl + i / (rows.length - 1) * (W - pl - pr), ys = v => pt + (sHi - v) / (sHi - sLo) * (H - pt - pb), yv = v => pt + (vHi - v) / (vHi - vLo) * (H - pt - pb);
  const line = (f, k) => rows.map((r, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${f(k(r)).toFixed(1)}`).join("");
  const ticks = (lo, hi) => [0, 1, 2, 3, 4].map(j => lo + (hi - lo) * (j + 0.5) / 5);
  const years = rows.map((r, i) => [r[0].slice(0, 4), i]).filter(([y], i, a) => i && y !== a[i - 1][0]);
  const bands = []; let b0 = null;                                    // stretches when the VIX closed above 30
  rows.forEach((r, i) => { if(r[2] > 30 && b0 == null) b0 = i; if((r[2] <= 30 || i === rows.length - 1) && b0 != null){ bands.push([b0, i]); b0 = null; } });
  const sPath = line(ys, sv);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("width", W); svg.setAttribute("height", H);
  svg.innerHTML = `<defs><linearGradient id="vxFill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="var(--pos)" stop-opacity=".28"/><stop offset="1" stop-color="var(--pos)" stop-opacity="0"/></linearGradient></defs>`
    + bands.map(([a, z]) => `<rect x="${x(a)}" y="${pt}" width="${Math.max(x(z) - x(a), 2)}" height="${H - pt - pb}" class="vx-zone"/>`).join("")
    + ticks(sLo, sHi).map(v => `<line x1="${pl}" x2="${W - pr}" y1="${ys(v)}" y2="${ys(v)}" class="vx-grid"/><text x="${pl - 8}" y="${ys(v) + 4}" text-anchor="end" class="vx-ax">${num(v, 0)}</text>`).join("")
    + [10, 20, 30, 40, 50, 60, 70, 80].filter(v => v < vHi).map(v => `<text x="${W - pr + 8}" y="${yv(v) + 4}" class="vx-ax vx-v">${v}</text>`).join("")
    + `<line x1="${pl}" x2="${W - pr}" y1="${yv(30)}" y2="${yv(30)}" class="vx-30"/>`
    + years.map(([y, i]) => `<text x="${x(i)}" y="${H - 8}" text-anchor="middle" class="vx-ax">${y}</text><line x1="${x(i)}" x2="${x(i)}" y1="${H - pb}" y2="${H - pb + 4}" class="vx-grid"/>`).join("")
    + `<path d="${sPath}L${x(rows.length - 1)},${H - pb}L${pl},${H - pb}Z" fill="url(#vxFill)"/>`
    + `<path d="${sPath}" fill="none" stroke="var(--pos)" stroke-width="1.6" stroke-linejoin="round"/>`
    + `<path d="${line(yv, r => r[2])}" fill="none" stroke="var(--neg)" stroke-width="1.1" stroke-linejoin="round" opacity=".9"/>`
    + `<circle cx="${x(rows.length - 1)}" cy="${yv(rows.at(-1)[2])}" r="3.5" fill="var(--neg)" class="vx-now"/>`
    + `<g id="vxHover" visibility="hidden"><line id="vxHair" y1="${pt}" y2="${H - pb}" class="vx-hair"/><circle id="vxDs" r="3.5" fill="var(--pos)"/><circle id="vxDv" r="3.5" fill="var(--neg)"/>`
    + `<rect id="vxBox" rx="6" height="54" width="150" class="vx-box"/><text id="vxT1" class="vx-tip vx-tip-h"></text><text id="vxT2" class="vx-tip"></text><text id="vxT3" class="vx-tip"></text></g>`;
  const g = $("vxHover"), at = (id, k, v) => $(id).setAttribute(k, v);
  svg.onmousemove = e => {
    const bb = svg.getBoundingClientRect(), i = Math.round(Math.min(Math.max((e.clientX - bb.left - pl) / (W - pl - pr), 0), 1) * (rows.length - 1)), r = rows[i];
    const cx = x(i), bx = cx > W / 2 ? cx - 160 : cx + 10;
    at("vxHair", "x1", cx); at("vxHair", "x2", cx); at("vxDs", "cx", cx); at("vxDs", "cy", ys(sv(r))); at("vxDv", "cx", cx); at("vxDv", "cy", yv(r[2]));
    at("vxBox", "x", bx); at("vxBox", "y", pt + 4);
    [["vxT1", sdayY(r[0])], ["vxT2", `S&P 500  ${num(r[1])}`], ["vxT3", `VIX  ${num(r[2])}`]].forEach(([id, t], k) => { at(id, "x", bx + 10); at(id, "y", pt + 21 + k * 15); $(id).textContent = t; });
    g.setAttribute("visibility", "visible");
  };
  svg.onmouseleave = () => g.setAttribute("visibility", "hidden");
}
addEventListener("resize", () => { if(vix && !vix.unavailable && page === "backtest") drawVix(); });
// ---------- Backtesting studies (phases 3-6): data/studies.json, recomputed only when their inputs change
let studies = null, stM = (EMBED && EMBED.m) || store.get("gex.stm") || "NQ", stSeries = store.get("gex.stseries") || "tradier";
let stHasTradier = !STATIC;              // the Tradier series is local only; a 404 hides the switch
// ---------- Quant desk (local app only; gexpro/quant.py)
let quant = null, quantPrev = {};
async function loadQuant(){
  loadFlow();
  if(STATIC || !API.quant){ quant = {status: "unavailable", why: "computed on this PC only"}; return renderQuant(); }
  try { quant = await (await fetchFresh(`${API.quant}?market=${encodeURIComponent(market)}`)).json(); }
  catch(e){ quant = {status: "unavailable", why: offline()}; }
  renderQuant();
}
setInterval(() => { if(page === "quant" && !document.hidden) loadQuant(); }, 60000);
// Who bought, who sold (gexpro/flow_study.py, studies/positioning_v1.json): this PC only; a 404 hides the card
let flowRes = null;
async function loadFlow(){
  if(STATIC){ $("qtFlowCard").hidden = true; return; }
  try { const r = await fetchFresh("/api/flow"); flowRes = r.ok ? await r.json() : null; } catch(e){ flowRes = null; }
  renderFlow();
}
function renderFlow(){
  const F = flowRes;
  $("qtFlowCard").hidden = !F;
  if(!F) return;
  const M = F.measures || {}, mk = market === "ES" ? "ES" : "NQ", B = x => x == null ? "-" : `${x < 0 ? "−" : ""}${num(Math.abs(x) / 1e9, 1)}B`;
  $("qtFlowSub").textContent = `${M.status === "tested" ? "tested" : "unproven"} · ${M.qualifying_days || 0} of ${M.need || 60} sessions · ${defVer(F.definition)} ${F.hash}`;
  const own = (F.sessions || []).filter(s => s.market === mk);
  const N = F.newest && F.newest.market === mk ? F.newest : null;
  let html = "";
  if(N){
    const c = N.counts || {}, tot = Object.values(c).reduce((a, b) => a + b, 0);
    html += `<div class="qt-meta"><b>${sday(N.session)}, 9:30-11:00 AM ET</b>: ${num(100 * N.coverage, 0)}% of near-term volume classified (${num(tot ? 100 * ((c.buy_tick || 0) + (c.sell_tick || 0)) / tot : 0, 0)}% at the mid, by the tick test)</div>`
      + `<div class="qt-meta">customers net ${N.customers_net.calls >= 0 ? "bought" : "sold"} ${num(Math.abs(N.customers_net.calls), 0)} calls, ${N.customers_net.puts >= 0 ? "bought" : "sold"} ${num(Math.abs(N.customers_net.puts), 0)} puts</div>`
      + `<div class="qt-meta">dealer gamma at 11:00 AM ET: OI only ${B(N.net_oi)} · with the morning's flow ${B(N.net_adj)} ($ per 1% move)</div>`;
  } else {
    html += `<div class="qt-na">No qualifying ${mk} session yet: it needs Tradier's quotes from 9:30 AM to 11:00 AM ET (this PC on) and the night's tape.</div>`;
  }
  const recent = own.slice(0, 5).map(s => `${sday(s.session)}: ${s.qualifies ? "qualifies" : esc(s.why || "-")}`).join(" · ");
  if(recent) html += `<div class="qt-meta">${recent}</div>`;
  if((F.waiting_for_tape || []).length) html += `<div class="qt-meta">waiting for the tape: ${F.waiting_for_tape.map(sday).join(", ")}</div>`;
  if(M.status === "tested") html += `<div class="qt-meta">test (sessions 31-60): ${Object.entries(M.test || {}).map(([k, v]) => `${k} ${esc(v.verdict || "-")}`).join(" · ")}</div>`;
  if(F.error) html += `<div class="qt-meta">last run failed: ${esc(F.error)}</div>`;
  $("qtFlow").innerHTML = html + `<div class="qt-meta">as of ${qtWhen(F.now)} · hypothetical, not advice</div>`;
}
const defVer = p => { const m = /_v(\d+)\.json$/.exec(p || ""); return m ? `v${m[1]}` : (p || ""); };     // studies/rules/x_v1.json -> v1 (the path on hover)
const qtWhen = iso => iso ? `${sday(new Date(iso).toLocaleDateString("en-CA", ET))} ${etTime(iso)} ET` : "-";
function qtK(key, label, val, meta, tone){
  key = market + ":" + key;                          // a market switch is not a change
  const fresh = quantPrev[key] !== undefined && quantPrev[key] !== val;
  quantPrev[key] = val;
  return `<div class="qt-k"><div class="qt-lab">${esc(label)}</div><div class="qt-big${tone ? " " + tone : ""}${fresh ? " qt-new" : ""}">${val}</div><div class="qt-meta">${meta}</div></div>`;
}
function qtHist(h){
  const W = 480, H = 140, b = 6, n = h.counts.length, bw = (W - 2 * b) / n, mx = Math.max(...h.counts, ...h.normal) || 1;
  const y = v => (H - 18) - v / mx * (H - 30);
  const bars = h.counts.map((c, i) => `<rect x="${(b + i * bw + 1).toFixed(1)}" y="${y(c).toFixed(1)}" width="${(bw - 2).toFixed(1)}" height="${((H - 18) - y(c)).toFixed(1)}"/>`).join("");
  const line = h.normal.map((c, i) => `${(b + (i + .5) * bw).toFixed(1)},${y(c).toFixed(1)}`).join(" ");
  const ticks = [-4, -2, 0, 2, 4].map(z => `<text x="${(b + (z - h.edges[0]) / (h.edges[n] - h.edges[0]) * (W - 2 * b)).toFixed(1)}" y="${H - 4}">${z}σ</text>`).join("");
  return `<svg class="qt-hist" viewBox="0 0 ${W} ${H}" role="img" aria-label="Histogram of standardized 5-minute returns with the normal curve"><g class="qt-bars">${bars}</g><polyline class="qt-norm" points="${line}"/><g class="qt-ax">${ticks}</g></svg>`;
}
const qtPc = v => v == null ? "-" : num(100 * v, 0) + "%";
const qtCi = c => c ? `${num(100 * c[0], 0)}–${num(100 * c[1], 0)}` : "";
function qtOdds(O){
  if(!O || O.status !== "ok") return `<div class="qt-na">${esc((O && O.why) || "unavailable")}</div>`;
  const R = O.record || {}, T = R.types || {}, fin = O.mode === "final";
  const rows = (O.levels || []).map(l => {
    const r = T[l.key] || {};
    const now = l.touched && !fin ? `<span class="qt-tag">touched</span>` : qtPc(l.p);
    const rec = r.n ? `${qtPc(r.rate)} <span class="qt-dim">${qtCi(r.ci)} · n ${r.n}</span>` : `<span class="qt-dim">n 0</span>`;
    const hold = r.hold_n ? `${qtPc(r.hold_rate)} <span class="qt-dim">${qtCi(r.hold_ci)} · n ${r.hold_n}</span>` : `<span class="qt-dim">n 0</span>`;
    return `<tr${l.key === O.nearest ? ' class="qt-live"' : ""}><td>${esc(l.key)} <span class="qt-dim qt-nm">${esc(l.name)}</span></td><td>${num(l.price, 0)}</td><td class="${l.dist >= 0 ? "pos" : "neg"}">${sgn(l.dist, 0)} <span class="qt-dim">${sgn(l.dist_sigma, 2)}σ</span></td><td>${now}</td>${fin ? `<td>${l.touched ? "touched" : "not reached"}</td>` : ""}<td>${qtPc(r.model)}</td><td>${rec}</td><td>${hold}</td></tr>`;
  }).join("");
  const head = `<tr><th>Level</th><th>Price</th><th>Distance</th><th>${fin ? "Plan's chance" : "Touch by close"} <span class="qt-dim">model</span></th>${fin ? "<th>Session</th>" : ""}<th>Model at plan</th><th>Record: touched</th><th>Held if touched</th></tr>`;
  const F = O.first_hit;
  const fh = F ? `<div class="qt-fh"><span>${esc(F.lower)} first ${qtPc(1 - F.p_upper)}</span><svg class="qt-fhbar" viewBox="0 0 100 8" preserveAspectRatio="none" role="img" aria-label="${esc(F.lower)} first ${qtPc(1 - F.p_upper)}, ${esc(F.upper)} first ${qtPc(F.p_upper)}"><rect class="dn" width="${(100 * (1 - F.p_upper)).toFixed(2)}" height="8"/><rect class="up" x="${(100 * (1 - F.p_upper)).toFixed(2)}" width="${(100 * F.p_upper).toFixed(2)}" height="8"/></svg><span>${esc(F.upper)} first ${qtPc(F.p_upper)}</span></div>` : "";
  const how = O.mode === "live" ? `from ${O.index || "the index"} ${num(O.price, 2)} at ${etTime(O.price_asof)} ET · ${num(100 * O.left, 0)}% of the session left · σ ${num(O.sigma_points, 0)} pts`
    : fin ? `the plan's odds from ${num(O.ref, 2)} (±${num(O.em, 1)}); the session column from the graded cash high and low${O.range && O.range.asof ? " (graded " + qtWhen(O.range.asof) + ")" : ""}`
    : `from the plan's ${num(O.ref, 2)} and its whole move ±${num(O.em, 1)}`;
  const seen = O.range && !fin ? ` · touched from the index range ${num(O.range.low, 2)}–${num(O.range.high, 2)}${O.range.since ? " since " + etTime(O.range.since) + " ET" : ""} (sampled once a minute)` : "";
  const A = R.all || {};
  const recLine = R.sessions ? `Record: ${R.sessions} graded session${R.sessions === 1 ? "" : "s"}, ${sday(R.first)} to ${sday(R.last)}${R.roll_week_sessions ? ` (${R.roll_week_sessions} in a futures roll week)` : ""} · every level: model ${qtPc(A.model)} vs touched ${qtPc(A.rate)} (${qtCi(A.ci)}, n ${A.n} distinct level-sessions, not independent) · Brier ${num(A.brier, 3)}` : "Record: no graded session before this one yet";
  return `<table class="qt-tbl qt-otbl">${head}${rows}</table>${fh}<div class="qt-meta">${esc(O.note ? O.note + " · " : "")}${how}${seen}${O.roll_week ? " · futures roll week" : ""}</div><div class="qt-meta">${recLine}</div>`;
}
function qtRing(have, need){
  const f = need ? Math.max(0, Math.min(1, have / need)) : 0, c = 2 * Math.PI * 9;
  return `<svg class="qt-ring" viewBox="0 0 24 24" role="img" aria-label="${have} of ${need || "?"} sessions"><circle class="bg" cx="12" cy="12" r="9"/><circle class="fg" cx="12" cy="12" r="9" stroke-dasharray="${(f * c).toFixed(2)} ${c.toFixed(2)}" transform="rotate(-90 12 12)"/></svg>`;
}
function qtEdge(E){
  if(!E || E.status !== "ok") return `<div class="qt-na">${esc((E && E.why) || "unavailable")}</div>`;
  const rows = E.rows.map(r => {
    const tone = r.status === "edge" ? "pos" : r.status === "unavailable" ? "dim" : r.status === "none" ? "" : "warn";
    const rate = r.rate == null || r.status === "few" ? "-" : `${qtPc(r.rate)}${r.ci ? ` <span class="qt-dim">${qtCi(r.ci)}</span>` : ""}`;
    const base = r.difference != null ? `${sgn(100 * r.difference, 0)} pts vs random` : r.baseline != null ? `vs ${qtPc(r.baseline)}` : "-";
    const have = r.have_sessions != null ? r.have_sessions : r.n, need = r.need_sessions || r.needed || r.min_n;
    const ring = have != null && need ? `${qtRing(have, need)}<span>${num(have, 0)} / ${num(need, 0)}</span>` : "-";
    return `<tr><td>${esc(r.name)} <span class="qt-dim qt-nm" title="${esc(r.study || "")}">${esc(defVer(r.study))}</span></td><td class="qt-rg">${ring}</td><td>${rate}</td><td>${base}</td><td class="qt-v ${tone}">${esc(r.verdict)}${r.first_verdict ? ` <span class="qt-dim">first verdict around ${sday(r.first_verdict)} at the pace so far (estimate)</span>` : ""}${r.why ? ` <span class="qt-dim">${esc(r.why)}</span>` : ""}${r.paused_since ? ` <span class="qt-dim">series paused since ${sday(r.paused_since)}</span>` : ""}</td></tr>`;
  }).join("");
  const S = E.strategies || [], usd = (v, d = 0) => v == null ? "-" : (v < 0 ? "−$" : "$") + num(Math.abs(v), d);
  const srows = S.map(r => {
    const tone = r.status === "edge" ? "pos" : r.status === "unavailable" ? "dim" : r.status === "none" ? "" : "warn";
    const few = r.status === "few" || r.status === "unavailable";
    const ring = r.n != null && (r.needed || r.min_n) ? `${qtRing(r.n, r.needed || r.min_n)}<span>${num(r.n, 0)} / ${num(r.needed || r.min_n, 0)}</span>` : "-";
    let rate = "-", per = "-";
    if(r.kind === "test" && r.t != null){
      per = `ADF t ${num(r.t, 2)} <span class="qt-dim">vs ${num(r.cv, 2)} at 5%${r.half_life ? ` · half-life ${num(r.half_life, 0)} d` : ""}</span>`;
    } else if(!few){
      rate = r.rate == null ? "-" : `${qtPc(r.rate)}${r.ci ? ` <span class="qt-dim">${qtCi(r.ci)}</span>` : ""}`;
      if(r.kind !== "call" && r.mean_usd != null){
        const bits = [r.se_usd != null ? `±${num(r.se_usd, 0)}` : "", r.sharpe != null ? `Sharpe ${num(r.sharpe, 2)}${r.t_stat != null ? ` (t ${num(r.t_stat, 1)})` : ""}` : "",
                      r.dsr != null ? `DSR ${qtPc(r.dsr)}` : "", r.max_drawdown_usd != null ? `max drawdown ${usd(r.max_drawdown_usd)}` : "",
                      r.half_kelly != null ? `half-Kelly ${qtPc(r.half_kelly)}` : ""].filter(Boolean).join(" · ");
        per = `${usd(r.mean_usd)}${bits ? ` <span class="qt-dim">${bits}</span>` : ""}`;
      }
    }
    return `<tr><td>${esc(r.name)} <span class="qt-dim qt-nm" title="${esc(r.study || "")}">${esc(defVer(r.study))}</span></td><td class="qt-rg">${ring}</td><td>${rate}</td><td>${per}</td><td class="qt-v ${tone}">${esc(r.verdict)}${r.first_verdict ? ` <span class="qt-dim">first verdict around ${sday(r.first_verdict)} at the pace so far (estimate)</span>` : ""}${r.why ? ` <span class="qt-dim">${esc(r.why)}</span>` : ""}</td></tr>`;
  }).join("");
  const strat = S.length ? `<table class="qt-tbl qt-otbl qt-etbl"><tr><th>Hypothetical strategy</th><th>Trades / needed</th><th>Hit rate</th><th>Per trade, one contract</th><th>Verdict</th></tr>${srows}</table><div class="qt-meta">one ${esc(E.market || "")} contract per trade, after 1 tick of slippage each way and $4 fees · trades from the Backtesting runner${E.studies_series ? ` (${esc(E.studies_series)})` : ""}, sessions ${sday((S.find(r => r.data_through) || {}).data_through)} and before${((S.find(r => r.skipped) || {}).skipped || []).map(k => ` · ${sday(k.session)} left out: ${esc(k.why)}`).join("")}${E.studies_at ? ` · computed ${esc(new Date(E.studies_at).toLocaleString("en-US", {...ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}))} ET` : ""} · rules only, never orders, not advice</div>` : "";
  return `<table class="qt-tbl qt-otbl qt-etbl"><tr><th>Signal</th><th>Sessions / needed</th><th>Hit rate</th><th>Baseline</th><th>Verdict</th></tr>${rows}</table>${strat}<div class="qt-meta">${E.tries} tries registered · chance at least one is luck ${qtPc(E.luck)} (exact if independent, an upper bound if correlated) · each verdict at the Šidák level ${num(100 * E.sidak_alpha, 2)}% · hypothetical, not advice</div>`;
}
function qtReg(G){
  if(!G || G.status !== "ok") return `<div class="qt-na">${esc((G && G.why) || "unavailable")}</div>`;
  const rb = G.ribbon, n = rb.length, P = G.params, tm = s => etTime(new Date(s * 1000).toISOString());
  const rects = rb.map((r, i) => `<rect class="st" x="${i}" width="1.02" height="10" fill-opacity="${r[1].toFixed(3)}"/>`).join("");
  const ix = new Map(rb.map((r, i) => [r[0], i]));
  const marks = G.big.map(b => ix.has(b.t) ? `<rect class="bp" x="${ix.get(b.t)}" y="10" width="1.02" height="3"/>` : "").join("");
  const ribbon = n ? `<svg class="qt-rib" viewBox="0 0 ${n} 13" preserveAspectRatio="none" role="img" aria-label="Filtered chance of the stormy state for each 5-minute bar of the session; big prints marked below"><rect class="bg" width="${n}" height="10"/>${rects}${marks}</svg><div class="qt-ribax"><span>${tm(rb[0][0] - 300)} ET</span><span>calm ⟶ stormy shading · ▮ big print</span><span>${tm(rb[n - 1][0])} ET</span></div>` : "";
  const pts = G.sd_points;
  const st = k => `<td>${num(100 * P.sd[k], 3)}%${pts ? ` <span class="qt-dim">${num(pts[k], 1)} pts</span>` : ""}</td><td>${num(P.stay_bars[k], 0)} bars <span class="qt-dim">(${num(P.stay_bars[k] * 5 / 60, 1)} h)</span></td><td>${qtPc(P.stationary[k])}</td>`;
  const tbl = `<table class="qt-tbl qt-otbl"><tr><th>State</th><th>5-min sd</th><th>Expected stay</th><th>Share of time</th></tr><tr><td>Calm</td>${st(0)}</tr><tr><td>Stormy</td>${st(1)}</tr></table>`;
  const bg = G.big.slice(-5).reverse();
  const big = bg.length ? `<table class="qt-tbl qt-otbl"><tr><th>Big print (ET)</th><th>Move</th><th>Calm sd</th><th>Prior of a switch</th><th>After the print</th></tr>${bg.map(b => `<tr><td>${tm(b.t)}</td><td>${sgn(b.points, 1)} pts</td><td>${sgn(b.z_calm, 1)}</td><td>${qtPc(b.prior)}</td><td>${qtPc(b.posterior)}</td></tr>`).join("")}</table>` : `<div class="qt-meta">No big prints this session (more than ${G.big_threshold} calm sd).</div>`;
  const T = G.train;
  return `${ribbon}${tbl}${big}<div class="qt-meta">${G.big.length} big print${G.big.length === 1 ? "" : "s"} this session · fitted on ${num(T.n, 0)} returns, ${T.sessions} session${T.sessions === 1 ? "" : "s"} ${sday(T.first)} to ${sday(T.last)} (never this one${T.partial && T.partial.length ? "; partial: " + T.partial.map(sday).join(", ") : ""}) · ${T.converged ? "converged" : "not converged"} in ${T.iterations} iterations · filtered, never smoothed${G.roll_week ? " · futures roll week" : ""}</div>`;
}
function qtRisk(K, S){
  if(!K || K.status !== "ok") return `<div class="qt-na">${esc((K && K.why) || "unavailable")}</div>`;
  // an empty cell says why (site sweep, 13 Dec 2026: Cornish-Fisher's ES read "-"): the expansion gives a quantile only
  const cell = (v, k) => v && v.var != null ? `${num(v.points, 0)} pts <span class="qt-dim">$${num(v.usd, 0)}</span>`
    : `<span class="qt-dim" title="${esc((v && v.why) || (k === "garch" ? "No GARCH fit for this market yet" : "Too few returns in the window"))}">${v && v.why ? "not valid" : "unavailable"}</span>`;
  const es = (v, k) => v && v.es != null ? `${num(v.es_points, 0)} pts <span class="qt-dim">$${num(v.es_usd, 0)}</span>`
    : k === "cornish_fisher" && v && v.var != null ? `<span class="qt-dim" title="The Cornish-Fisher expansion corrects the quantile (VaR) for skew and kurtosis; it gives no expected shortfall">VaR only</span>`
    : `<span class="qt-dim">${v && v.why ? "not valid" : "unavailable"}</span>`;
  const [a, b] = K.rows;
  const names = [["historical", "Historical"], ["normal", "Normal"], ["garch", "GARCH next session"], ["cornish_fisher", "Cornish-Fisher"]];
  const tn = v => v && v.tail_n ? ` <span class="qt-dim">(${v.tail_n} days)</span>` : "";
  const body = names.map(([k, n]) => `<tr><td>${n}</td><td>${cell(a[k], k)}</td><td>${es(a[k], k)}${k === "historical" ? tn(a[k]) : ""}</td><td>${cell(b[k], k)}</td><td>${es(b[k], k)}${k === "historical" ? tn(b[k]) : ""}</td></tr>`).join("");
  const W = K.window, B = K.backtest;
  const dd = (S || []).filter(r => r.max_drawdown_usd != null && r.n).map(r => `${esc(r.name.toLowerCase())} $${num(r.max_drawdown_usd, 0)} (${r.n} trade${r.n === 1 ? "" : "s"})`).join(", ");
  let bt = `<div class="qt-meta">${esc((B && B.why) || "backtest unavailable")}</div>`;
  if(B && B.status === "ok"){
    const kp = c => `${c.x} <span class="qt-dim">vs ${num(c.expected, 1)} · p ${c.p_value < 0.001 ? "<0.001" : num(c.p_value, 3)}</span>`;
    bt = `<table class="qt-tbl qt-otbl"><tr><th>Backtest, last ${B.n} sessions</th><th>Breaches at 95%</th><th>Breaches at 99%</th></tr>${["historical", "normal"].map(k => `<tr><td>${k === "normal" ? "Normal" : "Historical"} VaR</td><td>${kp(B.levels["0.95"][k])}</td><td>${kp(B.levels["0.99"][k])}</td></tr>`).join("")}</table>`;
  }
  return `<table class="qt-tbl qt-otbl"><tr><th>One ${esc(K.market)} contract, one session</th><th>VaR 95%</th><th>ES 95%</th><th>VaR 99%</th><th>ES 99%</th></tr>${body}</table>${bt}<div class="qt-meta">${W.n} daily returns, ${sdayY(W.first)} to ${sdayY(W.last)}${K.roll_week ? " · futures roll week" : ""} · skew ${num(W.skew, 2)} · excess kurtosis ${num(W.kurt, 2)} · $${num(K.mult, 0)} a point · ${dd ? `Edge lab strategies' max drawdown: ${dd}` : "Edge lab strategies' drawdown: none traded yet"} · hypothetical, not advice</div>`;
}
function qtOpt(P){
  if(!P || P.status !== "ok") return `<div class="qt-na">${esc((P && P.why) || "unavailable")}</div>`;
  const R = P.rows, A = P.atm, T = P.taylor, W = 600, H = 150, pad = 8;
  const ivs = R.flatMap(r => [r.iv, r.iv_tradier, r.iv_lse]).filter(v => v != null);
  const lo = Math.min(...ivs), hi = Math.max(...ivs), k0 = R[0].strike, k1 = R[R.length - 1].strike;
  const x = k => (pad + (W - 2 * pad) * (k - k0) / ((k1 - k0) || 1)).toFixed(1);
  const y = v => (pad + (H - 2 * pad) * (1 - (v - lo) / ((hi - lo) || 1))).toFixed(1);
  const line = key => R.filter(r => r[key] != null).map(r => `${x(r.strike)},${y(r[key])}`).join(" ");
  const lse = R.filter(r => r.iv_lse != null).map(r => `<line class="lse" x1="${x(r.strike)}" x2="${x(r.strike)}" y1="${(+y(r.iv_lse) - 5).toFixed(1)}" y2="${(+y(r.iv_lse) + 5).toFixed(1)}" vector-effect="non-scaling-stroke"/>`).join("");
  const svg = `<svg class="qt-sm" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Implied vol by strike: ours from the quotes, Tradier's, and LSE's trades"><line class="ax" x1="0" x2="${W}" y1="${H - 1}" y2="${H - 1}" vector-effect="non-scaling-stroke"/><line class="atm" x1="${x(A.strike)}" x2="${x(A.strike)}" y1="0" y2="${H}" vector-effect="non-scaling-stroke"/><polyline class="trd" points="${line("iv_tradier")}" vector-effect="non-scaling-stroke"/><polyline class="ours" points="${line("iv")}" vector-effect="non-scaling-stroke"/>${lse}</svg>`;
  const ax = `<div class="qt-ribax"><span>${num(k0, 0)}</span><span><i class="qt-smk"></i>ours ${num(100 * lo, 1)}–${num(100 * hi, 1)}% · <i class="qt-smk trd"></i>Tradier · <i class="qt-smk lse"></i>LSE trades ${P.lse.matched}/${P.lse.of}</span><span>${num(k1, 0)}</span></div>`;
  const usd = v => v == null ? "-" : (v < 0 ? "−$" : "$") + num(Math.abs(v), 0);
  // Tradier's own Greeks and mid IVs, with their time; it gives no model price (site sweep, 13 Dec 2026: both read "-")
  const TR = A.tradier || {}, noTr = A.tradier ? "" : "Tradier gave no Greeks for this strike";
  const g = (n, ours, theirs, d) => `<tr><td>${n}</td><td>${ours}</td><td class="qt-dim">${theirs == null ? `<span title="${esc(noTr || "not in Tradier's answer")}">unavailable</span>` : num(theirs, d)}</td></tr>`;
  const gh = (n, ours, theirs) => `<tr><td>${n}</td><td>${ours}</td><td class="qt-dim">${theirs}</td></tr>`;
  const miv = TR.mid_iv || [], trIv = miv[0] != null && miv[1] != null ? `${num(50 * (miv[0] + miv[1]), 1)}% <span class="qt-dim">${num(100 * miv[0], 1)} / ${num(100 * miv[1], 1)}</span>` : `<span title="${esc(noTr || "Tradier's answer has no mid IV for both sides")}">unavailable</span>`;
  const trAt = TR.updated_at ? Date.parse(String(TR.updated_at).replace(" ", "T") + "Z") : NaN;
  const greeks = `<table class="qt-tbl qt-otbl"><tr><th>ATM straddle ${num(A.strike, 0)}, one contract</th><th>Ours</th><th>Tradier${isFinite(trAt) ? ` <span class="qt-dim">${esc(tmET(trAt))} ET</span>` : ""}</th></tr>${gh("Price", usd(A.price), `<span title="Tradier gives Greeks and implied vols, not a model price">n/a</span>`)}${gh("IV (call / put)", `${num(100 * A.iv, 1)}% <span class="qt-dim">${num(100 * A.iv_call, 1)} / ${num(100 * A.iv_put, 1)}</span>`, trIv)}${g("Delta per point", num(A.delta, 2), TR.delta, 2)}${g("Gamma per point²", num(A.gamma, 3), TR.gamma, 3)}${g("Theta, 1 day", usd(A.theta), TR.theta, 0)}${g("Vega, 1 vol point", usd(A.vega), TR.vega, 0)}</table>`;
  const ty = (n, s) => `<tr><td>${n} ${num(Math.abs(s.dF), 0)} pts</td><td>${usd(s.taylor)}</td><td>${usd(s.exact)}</td><td>${usd(s.error)}</td></tr>`;
  const taylor = `<table class="qt-tbl qt-otbl"><tr><th>Next day, forward ±1σ</th><th>Δ·dS + ½Γ·dS² + Θ</th><th>Full repricing</th><th>Taylor error</th></tr>${ty("Up", T.up)}${ty("Down", T.down)}</table>`;
  const worst = R.reduce((a, r) => Math.abs(r.parity_gap) > Math.abs(a.parity_gap) ? r : a, R[0]);
  const spot = P.spot_stale ? ` · Tradier's ${esc(P.underlying)} quote ${num(P.spot, 2)} is ${sgn(100 * P.spot_gap, 2)}% from the forward: likely stale, so the Greeks use the forward` : ` · ${esc(P.underlying)} ${num(P.spot, 2)}${P.spot_note ? " (the last close: Tradier's derived value is not used outside cash hours)" : P.spot_at ? "" : " (no trade time)"}`;
  return `<div class="qt-opt"><div>${svg}${ax}</div><div>${greeks}${taylor}</div></div><div class="qt-meta">put-call parity: ${P.parity.inside} of ${P.parity.n} strikes inside the bid/ask bound · largest gap ${num(Math.abs(worst.parity_gap), 2)} at ${num(worst.strike, 0)} vs bound ${num(worst.parity_bound, 2)} · forward ${num(P.forward, 2)} (${esc(P.forward_method)}, ${P.forward_n} strikes, rate ${num(100 * P.rate, 2)}%)${spot} · Tradier's Greeks are against their own spot${TR.updated_at ? `, as of ${esc(new Date(TR.updated_at.replace(" ", "T") + "Z").toLocaleString("en-US", {...ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}))} ET` : ""} · one straddle, hypothetical, not advice</div>`;
}
function renderQuant(){
  const Q = quant, hero = $("qtHero");
  if(!Q || !hero) return;
  if(Q.status !== "ok"){
    hero.innerHTML = `<div class="qt-na">${esc(Q.why || "unavailable")}</div>`;
    ["qtOdds", "qtVol", "qtDist", "qtEdge", "qtReg", "qtRisk", "qtOpt"].forEach(id => $(id).innerHTML = `<div class="qt-na">${esc(Q.why || "unavailable")}</div>`);
    ["qtSub", "qtOddsSub", "qtVolSub", "qtDistSub", "qtEdgeSub", "qtRegSub", "qtRiskSub", "qtOptSub", "qtFoot"].forEach(id => $(id).textContent = "");
    return settle();
  }
  const V = Q.vol || {}, D = Q.dist || {}, G = V.garch || {}, R = V.vrp || {}, ws = V.windows || [], last = ws[ws.length - 1], mv = D.move;
  $("qtSub").textContent = `${Q.market} · ${Q.index} · computed ${qtWhen(Q.asof)}`;
  const k = [], O = Q.odds || {}, nl = O.status === "ok" ? (O.levels || []).find(l => l.key === O.nearest) : null;
  k.push(nl ? qtK("odds", `Nearest level · ${esc(nl.key)}`, qtPc(nl.p), `${num(nl.price, 0)} · ${sgn(nl.dist, 0)} pts · ${O.mode === "final" ? (O.session ? sday(O.session) + ": " : "") + "the plan's chance · " + (nl.touched ? "touched" : "not reached") : O.mode === "live" ? "touch by close · live" : "touch by close · plan"}`, "")
            : qtK("odds", "Nearest level", "-", esc(O.why || "unavailable"), "dim"));
  k.push(last ? qtK("diff", "Implied − realized", `${sgn(last.diff, 1)} pts`, `${sday(last.session)}: priced ±${num(last.implied, 1)}, moved ${num(last.realized, 1)} · ${V.n} window${V.n === 1 ? "" : "s"}, ${V.implied_wider} priced wider`, "")
               : qtK("diff", "Implied − realized", "-", "no complete window yet", "dim"));
  k.push(mv ? qtK("move", mv.final ? "Session move" : "Session move, live", `${sgn(mv.sigma, 2)}σ`, `${sday(mv.session)}: ${sgn(mv.points, 1)} pts vs ±${num(mv.em, 1)} priced${mv.final ? " · close" : mv.asof ? " · " + etTime(mv.asof) + " ET" : ""}`, Math.abs(mv.sigma) > 1 ? "warn" : "")
             : qtK("move", "Session move", "-", "no plan yet", "dim"));
  k.push(G.status === "ok" ? qtK("garch", "GARCH next session", `±${num(G.next_points, 0)} pts`, `${num(G.next_pct, 2)}% · ${G.symbol} · ${num(G.n, 0)} sessions to ${sday(G.asof)}`, "")
                           : qtK("garch", "GARCH next session", "-", esc(G.why || G.status || "unavailable"), "dim"));
  const KH = (Q.risk || {}).status === "ok" ? Q.risk.rows[1].historical : null;
  k.push(KH ? qtK("var", "1-day VaR 99%", `$${num(KH.usd, 0)}`, `historical · one ${Q.market} contract · ${num(KH.points, 0)} pts · ${Q.risk.window.n} sessions to ${sday(Q.risk.asof)}`, "warn")
            : qtK("var", "1-day VaR 99%", "-", esc((Q.risk || {}).why || "unavailable"), "dim"));
  const RN = (Q.regime || {}).status === "ok" ? Q.regime.now : null;
  k.push(RN ? qtK("regime", "Regime", RN.p_stormy >= 0.5 ? "Stormy" : "Calm", `${qtPc(RN.p_stormy >= 0.5 ? RN.p_stormy : 1 - RN.p_stormy)} chance · filtered · ${Q.market} 5-min · ${num(Q.regime.train.n, 0)} returns fitted · as of ${etTime(new Date(RN.t * 1000).toISOString())} ET`, RN.p_stormy >= 0.5 ? "warn" : "")
            : qtK("regime", "Regime", "-", esc((Q.regime || {}).why || "unavailable"), "dim"));
  hero.innerHTML = k.join("");
  $("qtOddsSub").textContent = O.status === "ok" ? `${sday(O.session)} plan · ${O.mode === "live" ? "live" : O.mode === "final" ? "graded" : "before the open"}${O.regime ? " · " + O.regime.toLowerCase() + " gamma" : ""}` : "";
  $("qtEdgeSub").textContent = (Q.edge || {}).status === "ok" ? `system signals · ${Q.market} · records: ${Q.record === "trackrecord-smile" ? "smile" : Q.record === "trackrecord-occ" ? "OCC" : "none"}, level reaction: main` : "";
  $("qtEdge").innerHTML = qtEdge(Q.edge);
  const RG = Q.regime || {};
  $("qtRegSub").textContent = RG.status === "ok" ? `${Q.market} futures 5-min · ${sday(RG.session)} session${RG.now ? " · as of " + etTime(new Date(RG.now.t * 1000).toISOString()) + " ET" : ""}` : "";
  $("qtReg").innerHTML = qtReg(RG);
  const K = Q.risk || {};
  $("qtRiskSub").textContent = K.status === "ok" ? `${K.market} · ${Q.index} daily · close ${num(K.close, 2)} on ${sday(K.asof)} · hypothetical` : "";
  $("qtRisk").innerHTML = qtRisk(K, (Q.edge || {}).strategies);
  const OP = Q.options || {}, ETs = s => new Date(s).toLocaleString("en-US", {...ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
  $("qtOptSub").textContent = OP.status === "ok" ? `${OP.root} ${sday(OP.expiry)} · quotes ${ETs(OP.quotes_at)} ET${OP.quote_kind === "end of day" ? " (end of day)" : ""} · ${num(OP.t_years * 365, 1)} days to settlement` : "";
  $("qtOpt").innerHTML = qtOpt(OP);
  $("qtOdds").innerHTML = qtOdds(O.status === "ok" ? Object.assign({index: Q.index}, O) : O);
  // Vol desk
  $("qtVolSub").textContent = Q.record ? `plans: ${Q.record === "trackrecord-smile" ? "smile record" : "OCC record"} · bars: futures 5-min` : "no plan record";
  const lv = V.live;
  const row = (w, live) => `<tr${live ? ' class="qt-live"' : ""}><td>${live ? "Now" : sday(w.session)}</td><td>±${num(w.implied, 1)}</td><td>${num(w.realized, 1)}</td><td>${num(w.parkinson, 1)}</td><td class="${w.diff >= 0 ? "pos" : "neg"}">${sgn(w.diff, 1)}</td><td>${w.gamma_pnl == null ? "-" : (w.gamma_pnl >= 0 ? "+" : "−") + "$" + num(Math.abs(w.gamma_pnl) / 1e6, 0) + "M"}</td></tr>`;
  const tbl = `<table class="qt-tbl"><thead><tr><th>Session</th><th>Implied</th><th>Realized</th><th>Parkinson</th><th>Impl − real</th><th>Dealer γ P&amp;L <span class="qt-dim">model</span></th></tr></thead><tbody>${lv ? row(lv, true) : ""}${ws.slice().reverse().map(w => row(w, false)).join("") || `<tr><td colspan="6" class="qt-na">no complete window yet</td></tr>`}</tbody></table>`;
  const note = `<div class="qt-meta">Index points, each plan's as-of time to that session's close; realized from ${lv ? "the bars so far (" + num(100 * lv.elapsed, 0) + "% of today's window)" : "every 5-minute bar in the window"}.</div>`;
  const facts = [];
  if(G.status === "ok"){
    facts.push([`GARCH(1,1)-t · ${G.symbol}`, `±${num(G.next_points, 0)} pts next session (${num(G.next_pct, 2)}%)`]);
    facts.push(["Long-run vol", `${num(G.longrun_ann_pct, 1)}% a year (252 sessions)`]);
    facts.push(["Persistence α + β", `${num(G.persistence, 3)} · a shock halves in ${num(G.half_life_days, 0)} sessions · t tails ν ${num(G.nu, 1)}`]);
  } else facts.push(["GARCH(1,1)-t", esc(G.why || G.status || "unavailable")]);
  facts.push(R.status === "ok" ? [`VIX − realized after (${R.days} sessions)`, `${sgn(R.mean, 2)} vol pts · ${sdayY(R.first)} to ${sdayY(R.last)}${Q.market === "NQ" ? " · S&amp;P 500 (VXN is not on Tradier)" : ""}`] : ["VIX premium", esc(R.why || "unavailable")]);
  $("qtVol").innerHTML = tbl + note + `<dl class="qt-facts">${facts.map(([a, b]) => `<dt>${a}</dt><dd>${b}</dd>`).join("")}</dl>`;
  // Distribution
  if(D.status === "ok"){
    $("qtDistSub").textContent = `5-min futures returns · n ${num(D.n, 0)} · ${qtWhen(new Date(D.first * 1000).toISOString())} to ${qtWhen(new Date(D.last * 1000).toISOString())}`;
    const cov = D.coverage.map(c => `<div class="qt-cov"><div class="qt-lab">Inside ${c.k}σ</div><div class="qt-mid">${num(100 * c.share, 1)}%</div><div class="qt-meta">${num(100 * c.ci[0], 1)}–${num(100 * c.ci[1], 1)} · normal ${num(100 * c.normal, 1)}</div></div>`).join("");
    $("qtDist").innerHTML = qtHist(D.hist) + `<div class="qt-meta">bars: real counts, −4.5σ to +4.5σ (the end bins hold the tails) · line: the normal curve, same n</div><div class="qt-covs">${cov}</div><div class="qt-meta">skew ${num(D.skew, 2)} · excess kurtosis ${num(D.kurt, 2)} · σ ${num(D.sd_pct, 3)}% per 5 minutes</div>`;
  } else { $("qtDistSub").textContent = ""; $("qtDist").innerHTML = `<div class="qt-na">${esc(D.why || "unavailable")}</div>`; }
  $("qtFoot").textContent = `Definition ${Q.version} · sha256 ${sha8(Q.def_sha256)} · daily history: ${Object.entries(Q.history || {}).map(([s, h]) => `${s} ${num(h.n, 0)} days to ${sday(h.last)}`).join(", ")} (Tradier, this PC only) · hypothetical, not advice`;
  settle();
}
async function loadStudies(){
  const want = stHasTradier && stSeries === "tradier" ? "tradier" : "main";
  try {
    const r = await fetchFresh(want === "tradier" ? API.studies + "?series=tradier" : API.studies);
    if(want === "tradier" && r.status === 404){ stHasTradier = false; return loadStudies(); }
    studies = await r.json();
  } catch(e){ studies = {unavailable: offline()}; }
  renderStudySeries();
  renderStudies();
}
function renderStudySeries(){
  const el = $("stSeries");
  el.hidden = !stHasTradier;
  if(!stHasTradier) return;
  const S = (studies && studies.series) || {}, cur = S.id || stSeries;
  const lab = id => id === "tradier" ? "Tradier record (this PC)" : "Main record";
  const meta = id => id !== cur || S.sessions == null ? ""
    : ` · ${S.sessions} session${S.sessions === 1 ? "" : "s"}${S.data_from ? ` since ${sday(S.data_from)}` : ""}${S.rebuilt ? `, ${S.rebuilt} frozen late` : ""}`;
  el.innerHTML = ["tradier", "main"].map(id => `<button role="tab" aria-selected="${id === cur}" data-series="${id}">${lab(id)}${esc(meta(id))}</button>`).join("");
  el.querySelectorAll("button").forEach(b => b.onclick = () => { stSeries = b.dataset.series; store.set("gex.stseries", stSeries); loadStudies(); });
}
const SPLIT_NAME = {regime: "Gamma regime", zg_distance: "Distance from zero gamma", vol_tercile: "VIX / VXN third", event_day: "Event day",
                    weekday: "Weekday", opex_week: "Opex week", zero_dte_tercile: "0DTE share third"};
const STUDY_NAME = {level_reaction: "Levels vs random", splits: "When it works", rules: "Rule tester"};
// server-written prose as a reader sees it (12 Dec 2026 sweep): "14 session(s)" -> "14 sessions", "1 day(s)" -> "1 day",
// 2026-11-20 -> Nov 20 (the year only when it is not this one), DEGRADED -> degraded
const MON3 = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const polish = (s, year = new Date().getFullYear()) => String(s == null ? "" : s).replace(/([A-Za-z][A-Za-z-]*)\((e?s)\)/g, (m, w, suf, off, str) => { const n = (str.slice(Math.max(0, off - 48), off).match(/(\d[\d,]*)(?=\D*$)/) || [])[1]; return n && +n.replace(/,/g, "") === 1 ? w : w + suf; }).replace(/\b(20\d\d)-(\d\d)-(\d\d)\b(?!T\d)/g, (m, y, mo, d) => `${MON3[+mo - 1]} ${+d}${+y === year ? "" : `, ${y}`}`).replace(/\b(DEGRADED|UNAVAILABLE|PARTIAL)\b/g, w => w.toLowerCase());
const sday = d => d ? new Date(d + "T12:00:00Z").toLocaleDateString("en-US", {month: "short", day: "numeric", timeZone: "UTC"}) : "-";
const sdayY = d => d ? new Date(d + "T12:00:00Z").toLocaleDateString("en-US", {month: "short", day: "numeric", year: "numeric", timeZone: "UTC"}) : "-";
const sgn = (x, d=3) => x == null ? "-" : (x > 0 ? "+" : "") + num(x, d);
const ivTxt = (iv, d=3) => iv ? `${sgn(iv[0], d)} to ${sgn(iv[1], d)}` : "";
const sha8 = h => h ? h.slice(0, 8) : "-";
function renderStudies(){
  const X = studies;
  if(!X) return;
  if(X.unavailable){
    ["stSub", "stNeedSub", "stLvlSub", "stSplitSub", "stRuleSub"].forEach(id => $(id).textContent = "unavailable");
    ["stKpis", "stNeed", "stLvl", "stSplit", "stRule"].forEach(id => $(id).innerHTML = "");
    $("stNote").textContent = X.unavailable; return;
  }
  const ms = Object.keys(X.markets);
  if(!ms.includes(stM)) stM = ms[0];
  $("stMarket").innerHTML = ms.map(m => `<button role="tab" aria-selected="${stM === m}" data-m="${m}">${m}</button>`).join("");
  [...$("stMarket").children].forEach(b => b.onclick = () => { stM = b.dataset.m; store.set("gex.stm", stM); renderStudies(); });
  const M = X.markets[stM], C = M.counts, St = X.studies, edge = M.verdict.edge.length;
  const at = new Date(X.computed_at).toLocaleString("en-US", {...ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
  $("stSub").innerHTML = `<span class="trk-tag ${edge ? "" : "warn"} ml-0">${edge ? "evidence found" : "no proven edge yet"}</span> ${M.sessions} sessions, ${sday(M.data_from)} – ${sday(M.data_through)} · computed ${at} ET`;
  $("stKpis").innerHTML =
    kpi("Sessions", num(M.sessions, 0), `${sday(M.data_from)} to ${sday(M.data_through)} · ${M.archive_sessions} days of 1-minute bars saved`)
    + kpi("Level types with 20+ touches", `${C.level_types_20} of ${C.level_types}`, "below 20 touches no rate is shown")
    + kpi("Splits tested", `${C.splits_tested} of ${C.splits_registered}`, `${St.splits.survivors.filter(x => x.endsWith(":" + stM)).length} survive · ${St.splits.registered} registered for both markets`)
    + kpi("Rule trades out of sample", `${C.oos_trades} of ${C.oos_needed}`, "hypothetical · walk-forward");
  $("stNote").innerHTML = (X.error ? `<b>The last update failed</b> (${esc(X.error)}); these are the results computed ${at} ET. ` : "")
    + (edge ? `Evidence, after each study's correction for the number of tests: ${esc(M.verdict.edge.join("; "))}.`
            : `No proven edge yet: ${M.sessions} sessions. Each study below says how many more it needs.`)
    + " Every rate and trade here comes from past data; none is advice.";
  // sample needed
  // a stopped series gets "paused since" its newest graded session, never a date it cannot reach (gexpro/studies.py)
  const paused = M.needs.find(n => n.paused_since);
  if(!paused){ delete HELP.studies_paused; if(exKey === "studies_paused") closeExplain(); }
  else HELP.studies_paused = {title: "Why paused", tldr: `The ${esc(paused.series || "track record")} has graded no session after ${sdayY(paused.paused_since)}, so this study gets no new data.`,
    body: `<p><b>Why it stopped:</b> ${esc(paused.paused_reason || "no reason was recorded")}.</p><p>A study shows the date it reaches its sample only while its record keeps growing. More than 5 sessions have closed since the newest graded one, so the row says paused instead of a date that cannot come true. Its results through ${sdayY(paused.paused_since)} stay as they are.</p>`};
  $("stNeedSub").textContent = M.needs.length && M.needs.every(n => n.paused_since) ? `paused: nothing graded since ${sdayY(paused.paused_since)}` : "at today's rate · best case";
  const reachedBy = n => n.reached ? "reached"
    : n.paused_since ? `paused since <span class="st-paused">${sdayY(n.paused_since)} <button class="ex" data-help="studies_paused" title="Explain: Why paused" aria-label="Explain Why paused">?</button></span>`
    : n.need == null ? "unknown" : "~" + sdayY(n.est_date);
  $("stNeed").innerHTML = `<table class="trk-table rx-table"><tr><th>Study</th><th>Have</th><th>Need</th><th>Reached by</th></tr>${M.needs.map(n =>
    `<tr><td>${STUDY_NAME[n.study]}<div class="dim">${esc(n.basis)}</div></td><td class="m">${n.have}</td><td class="m">${n.need ?? "-"}</td><td class="m">${reachedBy(n)}</td></tr>`).join("")}</table>`;
  [...$("stNeed").querySelectorAll("button.ex")].forEach(b => b.onclick = e => { e.stopPropagation(); exKey === "studies_paused" ? closeExplain() : openExplain("studies_paused"); });
  // levels vs random
  const LV = St.level_reaction, sh = Object.keys((M.level_reaction[0] || {}).shifted || {});
  $("stLvlSub").textContent = `${M.sessions} sessions through ${sday(M.data_through)} · v${LV.version} ${sha8(LV.sha256)}`;
  $("stLvl").innerHTML = `<table class="trk-table rx-table"><tr><th>Level</th><th>Touches</th><th>Rejected</th><th>Random</th><th>Difference, 95%</th></tr>${M.level_reaction.map(r => {
      if(r.small) return `<tr class="dim"><td>${r.type}</td><td class="m">${r.touches}</td><td class="m" colspan="3">n&lt;20</td></tr>`;
      if(r.unavailable) return `<tr><td>${r.type}</td><td class="m">${r.touches}</td><td class="m">${pct(r.reject)}</td><td class="m" colspan="2">unavailable: ${esc(r.unavailable)}</td></tr>`;
      const out = r.interval[0] > 0 || r.interval[1] < 0;
      return `<tr><td>${r.type}</td><td class="m">${r.touches}</td><td class="m">${pct(r.reject)}</td><td class="m">${pct(r.baseline)}</td><td class="m"><b class="${out ? (r.difference > 0 ? "good" : "bad") : ""}">${sgn(r.difference)}</b><div class="dim">${ivTxt(r.interval)} · ${esc(r.interval_method)} · p ${num(r.p_value, 3)}<br>shifted ${sh.map(k => `${k}: ${sgn(r.shifted[k])}`).join(", ")}</div></td></tr>`;
    }).join("")}</table><div class="expl">Rejected: price turns 4 tolerances back before a 1-minute close beyond the level. Random: the same rule at ${LV.baseline_per_type.toLocaleString("en-US")} random levels per type, the same distance from the open. Intervals from 10,000 whole-session resamples, seed ${X.seed}. Roll-week sessions: ${M.roll_week_sessions}.</div>`;
  // splits
  const SP = St.splits;
  $("stSplitSub").textContent = `${C.splits_tested} of ${C.splits_registered} tested through ${sday(M.data_through)} · v${SP.version} ${sha8(SP.sha256)}`;
  $("stSplit").innerHTML = `<table class="trk-table rx-table"><tr><th>Split</th><th>Sessions per group</th><th>Result</th></tr>${M.splits.map(t => {
      const gs = Object.entries(t.groups).map(([g, v]) => `${esc(g.toLowerCase().replace(/_/g, " "))} ${v.sessions}${v.difference != null && v.interval ? ` (${sgn(v.difference)}, ${ivTxt(v.interval)})` : ""}`).join(" · ");
      const un = Object.values(t.unavailable || {}).reduce((a, b) => a + b, 0);
      const why = un ? `<div class="dim">${un} left out: ${Object.entries(t.unavailable).map(([k, n]) => `${n} ${esc(k.replace(/^regime INDETERMINATE$/, "balanced regime (indeterminate)"))}`).join(" · ")}</div>` : "";
      const res = t.status === "tested" ? `<span class="trk-tag ${t.survives ? "good" : ""} ml-0">${esc(t.verdict)}</span><div class="dim">p ${num(t.p_value, 3)}</div>` : `<span class="dim">${t.status === "unavailable" ? "unavailable: over 10% of shuffles left a group with no touch" : esc(t.status)}</span>`;
      return `<tr><td>${SPLIT_NAME[t.split] || esc(t.split)}</td><td>${gs}${why}</td><td>${res}</td></tr>`;
    }).join("")}</table><div class="expl">Tested only when every group has 20 sessions; ${SP.permutations.toLocaleString("en-US")} permutations of whole sessions; Benjamini-Hochberg at q = ${num(SP.q, 2)} across every test run.</div>`;
  // rule tester
  const RU = St.rules, r = M.rules || {};
  $("stRuleSub").textContent = `fade first touch · v${RU.version} ${sha8(RU.sha256)} · hypothetical`;
  const foot = `<div class="expl">Fade the first touch of a 9:30 AM level: entry at the next 1-minute bar's open + 1 tick, stop and target exits filled 1 tick worse (the stop first inside one bar), time exit, flat by the close, fees $${num(RU.fees_round_turn_usd, 2)} per round turn. Settings are picked on earlier sessions only (${RU.min_train_sessions} first) and scored on the next one. Tries to date: ${RU.tries} grid points. 1-minute bars: ${RU.data_from ? `${sday(RU.data_from)} to ${sday(RU.data_through)}` : "none yet"}${RU.backfilled_from ? ` (${sday(RU.backfilled_from)} to ${sday(RU.backfilled_through)} downloaded later from Yahoo's 30-day history, not captured on the day)` : ""}. Hypothetical trades only: no orders are ever placed.</div>`;
  if(r.status !== "tested"){
    $("stRule").innerHTML = `<div class="trk-kpis st-one"><div class="kpi"><div class="eyebrow">Out-of-sample trades</div><div class="big sm">${r.oos_trades ?? 0} of ${RU.min_oos_trades}</div><div class="s"><span class="trk-tag warn ml-0">not enough data</span> ${r.sessions ?? 0} session${r.sessions === 1 ? "" : "s"} with 1-minute bars; nothing is scored before ${RU.min_oos_trades} out-of-sample trades</div></div></div>` + foot;
    return;
  }
  const e = r.per_trade, ps = r.per_session, nr = r.without_roll_weeks || {};
  $("stRule").innerHTML = `<div class="trk-kpis">`
    + kpi("Expectancy per trade", `${sgn(e.r.mean, 2)} R`, `${ivTxt(e.r.interval, 2)} · ${sgn(e.pts.mean, 1)} pts · $${num(e.usd.mean, 0)} · p ${num(e.r.p_value, 3)}, ${num(r.p_adjusted, 3)} adjusted for ${r.tries} tries`)
    + kpi("Per session", `$${num(ps.usd.mean, 0)}`, `${ivTxt(ps.usd.interval, 0)} · ${r.oos_sessions} sessions`)
    + kpi("Win rate", pct(r.win_rate), `avg win $${num((r.avg_win || {}).usd, 0)} · avg loss $${num((r.avg_loss || {}).usd, 0)}`)
    + kpi("Max drawdown", `$${num(r.max_drawdown_usd, 0)}`, `longest losing streak ${r.longest_losing_streak} · in-sample ${sgn(r.in_sample_r, 2)} R vs ${sgn(r.out_of_sample_r, 2)} R out of sample`)
    + `</div>${equitySvg(r.equity)}<div class="expl">${r.oos_trades} hypothetical trades in ${r.oos_sessions} out-of-sample sessions. Without roll weeks: ${nr.status === "tested" ? sgn(nr.per_trade.r.mean, 2) + " R" : "not enough data"}. Levels shifted ${Object.entries(r.shifted || {}).map(([k, v]) => `${k}: ${v.r_per_trade == null ? "not enough data" : sgn(v.r_per_trade, 2) + " R"}`).join(", ")}.</div>` + foot;
}
function equitySvg(q){
  if(!q || !q.curve.length) return "";
  const n = q.curve.length, all = [...q.lo, ...q.hi, ...q.curve, 0], lo = Math.min(...all), hi = Math.max(...all), H = 120, W = 600;
  const x = i => n === 1 ? W / 2 : 4 + i * (W - 8) / (n - 1), y = v => 6 + (hi - v) * (H - 12) / ((hi - lo) || 1);
  const band = q.hi.map((v, i) => `${x(i)},${y(v)}`).concat(q.lo.map((v, i) => `${x(i)},${y(v)}`).reverse()).join(" ");
  return `<svg class="st-eq" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Cumulative hypothetical dollars by out-of-sample session, with a 95% bootstrap band"><polygon points="${band}" fill="var(--line2)"/><line x1="0" x2="${W}" y1="${y(0)}" y2="${y(0)}" stroke="var(--line3)" stroke-dasharray="3 3"/><polyline points="${q.curve.map((v, i) => `${x(i)},${y(v)}`).join(" ")}" fill="none" stroke="var(--ink)" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>`;
}
const pct = r => r == null ? "-" : num(100 * r, 0) + "%";
const ciTxt = s => s && s.ci ? `${num(100 * s.ci[0], 0)}-${num(100 * s.ci[1], 0)}%` : "-";
const kpi = (label, value, sub, col) => `<div class="kpi"><div class="eyebrow">${label}</div><div class="big sm"${col ? ` style="color:${col}"` : ""}>${value}</div><div class="s">${sub}</div></div>`;
const MKT_NAME = {SPX: "S&P 500", NDX: "Nasdaq-100"};
function trkFilters(){
  const ms = ["ALL", ...Object.keys((trk && trk.stats) || {}).filter(k => k !== "ALL")];
  if(!ms.includes(trkM)) trkM = "ALL";
  $("trkMarket").innerHTML = ms.map(m => `<button role="tab" aria-selected="${trkM === m}" data-m="${m}">${m === "ALL" ? "All" : m}</button>`).join("");
  [...$("trkMarket").children].forEach(b => b.onclick = () => { trkM = b.dataset.m; store.set("gex.trkm", trkM); renderTrack(); });
  const bs = Object.keys(((trk && trk.backtest) || {}).markets || {});
  if(bs.length && !bs.includes(btM)) btM = bs[0];
  $("btMarket").innerHTML = bs.map(m => `<button role="tab" aria-selected="${btM === m}" data-m="${m}">${m} · ${esc(MKT_NAME[trk.backtest.markets[m].underlying] || m)}</button>`).join("");
  [...$("btMarket").children].forEach(b => b.onclick = () => { btM = b.dataset.m; store.set("gex.btm", btM); renderTrack(); });
}
let trkSpan = "";
function renderTrack(){
  if(!trk) return;
  if(trk.error && !trk.stats){ $("trkKpis").innerHTML = `<div class="expl">${esc(trk.error)}</div>`; return; }
  trkFilters();
  const S = trk.stats[trkM] || trk.stats.ALL || {sessions: 0};
  const n = S.sessions || 0;
  // the newest graded session, so a record that stopped growing says where it stops (sweep, 7 Dec 2026)
  const lastGraded = trk.sessions ? trk.sessions.filter(s => s.status === "graded" && (trkM === "ALL" || s.market === trkM)).map(s => s.session).sort().pop() : null;
  const emc = S.em_close || {}, wh = S.walls_held || {}, bi = S.bias || {};
  // every card's numbers name the sessions they come from (site sweep, 13 Dec 2026: the range was only in the top card)
  trkSpan = trk.started && lastGraded ? ` · ${sday(trk.started)} – ${sday(lastGraded)}` : "";
  $("trkKpis").innerHTML =
    kpi("Sessions graded", num(n, 0), trk.started ? `${esc(sday(trk.started))}${lastGraded ? ` – ${esc(sday(lastGraded))}` : ""} · ${S.early ? `<span class="trk-tag warn">early: ${n} of ${trk.rules.min_sample}</span>` : `<span class="trk-tag good">sample ok</span>`}` : "starts with the next session")
    + kpi("Close inside expected move", pct(emc.rate), emc.n ? `${emc.k} of ${emc.n} · a fair band holds 68%` : "no graded sessions yet")
    + kpi("Walls held when touched", pct(wh.rate), wh.n ? `${wh.k} of ${wh.n} touches${wh.baseline ? ` · plain levels ${pct(wh.baseline.rate)}` : ""}` : "no wall touched yet")
    + kpi("Bias direction right", pct(bi.rate), bi.n ? `${bi.k} of ${bi.n} calls · baseline ${pct(bi.baseline)}` : "no directional calls graded yet");
  const proof = trk.proof_url ? ` Every plan and grade is committed to a public git branch as it happens: <a href="${esc(trk.proof_url)}" target="_blank" rel="noopener">the history</a>.` : "";
  const stop = trk.stopped ? `<b>Stopped:</b> ${esc(trk.stopped.why)}; ${trk.stopped.through ? `its newest graded session is ${esc(sday(trk.stopped.through))}` : "nothing was graded"}. ` : "";
  $("trkNote").innerHTML = (stop + (S.early ? `Early days: ${n} graded session${n === 1 ? "" : "s"}; the numbers need about ${trk.rules.min_sample} sessions before they mean much, and 100+ to be convincing.` : "") + proof).trim();
  // scorecard
  // a test with no sessions yet says so, not "-" (site sweep, 14 Dec 2026)
  const row = (name, st, meaning) => !st ? "" : !st.n ? `<tr><td>${name}</td><td class="m dim">no sessions yet</td><td class="m">0</td><td class="m"></td><td class="trk-mean">${meaning}</td></tr>`
    : `<tr><td>${name}</td><td class="m"><b>${pct(st.rate)}</b></td><td class="m">${st.k}/${st.n}</td><td class="m">${ciTxt(st)}</td><td class="trk-mean">${meaning}</td></tr>`;
  const rmx = x => x.mean == null ? `<span class="dim">none yet</span>` : `<b>${num(x.mean, 2)}×</b>`;
  const rp = (S.range_em || {}).positive || {}, rn = (S.range_em || {}).negative || {};
  // a verdict needs a few sessions on each side; one day proves nothing either way
  const regimeVerdict = rp.n >= 5 && rn.n >= 5 ? (rn.mean > rp.mean ? `<span class="trk-tag good">as modeled</span>` : `<span class="trk-tag bad">not as modeled</span>`)
    : rp.n && rn.n ? `<span class="trk-tag">too few sessions to judge</span>` : "";
  // plain verdicts: the band against its 68% target (by the 95% range), the bias against always picking the commoner direction
  const bandVerdict = !emc.ci ? "" : emc.ci[0] > emc.expected ? `<span class="trk-tag warn">band looks too wide</span>` : emc.ci[1] < emc.expected ? `<span class="trk-tag warn">band looks too narrow</span>` : `<span class="trk-tag good">in line with 68%</span>`;
  const wb = wh.baseline, wallVerdict = !wb || !wh.ci ? "" : wh.ci[1] < wb.rate ? `<span class="trk-tag bad">worse than plain levels</span>`
    : wh.ci[0] > wb.rate ? `<span class="trk-tag good">beats plain levels</span>` : wh.rate > wb.rate ? `<span class="trk-tag">above plain levels, not proven</span>` : `<span class="trk-tag">no edge so far</span>`;
  const biasVerdict = bi.rate == null || bi.baseline == null ? "" : !bi.ci || bi.ci[0] <= bi.baseline ? (bi.rate > bi.baseline ? `<span class="trk-tag">above baseline, not proven</span>` : `<span class="trk-tag bad">no edge so far</span>`) : `<span class="trk-tag good">beats baseline</span>`;
  $("trkScoreSub").textContent = n ? `${n} session${n === 1 ? "" : "s"}${trkSpan} · ${trkM === "ALL" ? "NQ and ES together" : trkM}` : "";
  $("trkScore").innerHTML = n ? `<table class="trk-table"><tr><th>Test</th><th>Result</th><th>Count</th><th>95% range</th><th>What it means</th></tr>
    ${row("Close inside the expected move", S.em_close, `A fair 1σ band holds about 68%. Far above = band too wide; far below = too narrow. ${bandVerdict}`)}
    ${row("Whole session inside the band", S.em_range, "Both the high and the low stayed inside the band.")}
    ${row("Broke above the band", S.em_up_break, "The high went past the upper edge.")}
    ${row("Broke below the band", S.em_down_break, "The low went past the lower edge.")}
    <tr><td>Range: positive vs negative gamma</td><td class="m">${rmx(rp)} vs ${rmx(rn)}</td><td class="m">${rp.n || 0} / ${rn.n || 0}</td><td class="m"></td>
      <td class="trk-mean">Session range in expected moves. The model says negative gamma runs wider. ${regimeVerdict}</td></tr>
    ${row("Call wall held when touched", S.call_wall.held, `Reached on ${S.call_wall.touched.k} of ${S.call_wall.touched.n} sessions with a wall above.`)}
    ${row("Put wall held when touched", S.put_wall.held, `Reached on ${S.put_wall.touched.k} of ${S.put_wall.touched.n} sessions with a wall below.`)}
    ${row("Walls held vs plain levels", wh, wb ? `Plain price levels at the same distances held ${pct(wb.rate)}, over ${wb.days.toLocaleString("en-US")} real sessions. ${wallVerdict}` : "Needs a touched wall to compare.")}
    ${row("Traded through zero gamma", S.zg_crossed, "How often the flip level was crossed during the session.")}
    ${row("Bias direction right", S.bias, `Neutral days are not graded. Baseline: always picking the more common direction = ${pct(bi.baseline)}. ${biasVerdict}`)}
    ${row("Base case beat \"no change\"", S.target_beat, "The close was nearer the base-case target than to the price the plan was made at.")}
    ${row("Closed nearer the magnet strike", S.magnet, "Positive gamma only: the close ended nearer the absolute gamma strike than the open.")}
  </table>` : `<div class="expl">Nothing graded yet. The first plan is graded after its session closes.</div>`;
  // every session
  const ss = (trk.sessions || []).filter(s => trkM === "ALL" || s.market === trkM);
  renderTrackMoves(ss); renderTrackSplit(ss); renderReactions(); renderTrackTradier(); renderTrackSmile(); renderTrackOcc();
  $("trkCsv").onclick = () => trackCsv(ss);
  $("trkLogSub").textContent = `${ss.length} session${ss.length === 1 ? "" : "s"} · newest first`;
  const wall = w => !w ? `<span class="dim">-</span>` : !w.touched ? `<span class="dim" title="${num(w.level, 2)}">not reached</span>`
    : w.held ? `<span class="good" title="${num(w.level, 2)}">held</span>` : `<span class="bad" title="${num(w.level, 2)}">broke</span>`;
  const yes = (v, a = "yes", b = "no") => v == null ? `<span class="dim">-</span>` : v ? `<span class="good">${a}</span>` : `<span class="bad">${b}</span>`;
  // the 09:30 open in real time, whichever side of daylight saving the session falls on
  const openMs = day => { const noon = Date.parse(day + "T16:00:00Z") / 1000; return (Date.parse(day + "T09:30:00Z") / 1000 + noon - chartTimeET(noon)) * 1000; };
  const rebuilt = s => s.plan && s.plan.frozen_at && Date.parse(s.plan.frozen_at) - openMs(s.session) > 4 * 3600e3;
  $("trkLog").innerHTML = ss.length ? `<table class="trk-table"><tr><th>Session</th><th>Mkt</th><th>Plan</th><th>Ref</th><th>±EM</th><th>Close</th><th>In band</th><th>Call wall</th><th>Put wall</th><th>Bias</th><th></th></tr>${ss.map(s => {
    const p = s.plan, o = s.outcome, day = new Date(s.session + "T12:00:00Z").toLocaleDateString("en-US", {weekday: "short", month: "short", day: "numeric", timeZone: "UTC"});
    // the weekday folds away in a narrow window (900 px: the log was 689 px in 636, sweep L6); the date stays
    const dayTd = `<td title="${esc(day)}"><span class="trk-wd">${esc(day.split(", ")[0])}, </span>${esc(day.split(", ").slice(1).join(", "))}</td>`;
    if(!p) return `<tr>${dayTd}<td>${esc(s.market)}</td><td colspan="9" class="dim">${esc(s.why || s.status)}</td></tr>`;
    const reg = (p.regime || "").toLowerCase(), regCol = p.regime === "POSITIVE" ? "var(--pos)" : p.regime === "NEGATIVE" ? "var(--neg)" : "var(--zg)";
    const tail = s.status === "pending" ? `<span class="trk-tag">waiting for the close</span>` : s.status === "no_prices" ? `<span class="trk-tag bad">no price data</span>` : "";
    const rb = rebuilt(s) ? `<span class="trk-tag" title="Frozen later from saved snapshots; the data is timestamped ${esc(new Date(p.asof).toLocaleString("en-US", {...ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}))} ET, before the open">rebuilt</span>` : "";
    const fix = s.correction ? `<span class="trk-tag" title="Graded first on the 3:59 PM minute bar (${esc(num(s.correction.recorded, 2))}), which misses the closing print. Shown here on the official close, ${esc(num(s.correction.official, 2))}. The original grade stays in the public record.">corrected</span>` : "";
    return `<tr>${dayTd}<td>${esc(s.market)}</td><td><span style="color:${regCol}">${esc(reg)}</span> · ${esc(p.bias || "-")}</td><td class="m">${num(p.ref, 2)}</td><td class="m">${num(p.em, 0)}</td>
      <td class="m">${o ? `${num(o.close, 2)} <span class="${o.move >= 0 ? "c-good" : "c-bad"}">${signed(o.move_em, 2)}σ</span>` : "-"}</td>
      <td>${o ? yes(o.em_close) : "-"}</td><td>${o ? wall(o.cw) : "-"}</td><td>${o ? wall(o.pw) : "-"}</td><td>${!o ? "-" : o.bias_hit == null && p.bias === "Neutral" ? `<span class="dim" title="A Neutral plan calls no direction, so it is not graded">not graded</span>` : yes(o.bias_hit, "right", "wrong")}</td><td>${tail}${rb}${fix}</td></tr>`;
  }).join("")}</table>` : `<div>${stateHtml("empty", "No sessions yet", "A session is added when its plan is frozen before the 9:30 AM ET open, and graded after the close.")}</div>`;
  renderBacktest();
}
// each graded session's move from the plan price against the ±1σ band; ALL pairs NQ and ES day by day
function renderTrackMoves(ss){
  const rows = ss.filter(s => s.outcome && s.outcome.move_em != null).slice().sort((a, b) => a.session.localeCompare(b.session) || a.market.localeCompare(b.market));
  const wrap = $("trkMoveWrap"), svg = $("trkMove"), tip = $("trkMoveTip");
  if(!rows.length){ $("trkMoveSub").textContent = ""; svg.innerHTML = ""; svg.setAttribute("height", 0); return; }
  const out = rows.filter(s => !s.outcome.em_close).length;
  $("trkMoveSub").textContent = `${out} of ${rows.length} closed outside the band (amber)${trkSpan}${trkM === "ALL" ? " · ES left, NQ right on each day" : ""}`;
  const W = Math.max(wrap.clientWidth, 280), H = 220, pl = 40, pr = 10, pt = 12, pb = 26;
  const edge = Math.max(2, Math.ceil(Math.max(...rows.map(s => Math.abs(s.outcome.move_em))))), days = [...new Set(rows.map(s => s.session))];
  const y = v => pt + (edge - v) / (2 * edge) * (H - pt - pb), bw = (W - pl - pr) / rows.length;
  let g = `<rect x="${pl}" y="${y(1)}" width="${W - pl - pr}" height="${y(-1) - y(1)}" fill="rgba(var(--fg-rgb),.05)"/>`;
  for(let v = -edge; v <= edge; v++) g += `<line x1="${pl}" x2="${W - pr}" y1="${y(v)}" y2="${y(v)}" stroke="rgba(var(--fg-rgb),${v === 0 ? .25 : .05})"/><text x="${pl - 6}" y="${y(v) + 4}" text-anchor="end">${v === 0 ? "0" : signed(v, 0) + "σ"}</text>`;
  rows.forEach((s, i) => {
    const v = s.outcome.move_em, top = y(Math.max(v, 0)), h = Math.max(1, Math.abs(y(v) - y(0)));
    g += `<rect x="${pl + i * bw + bw * 0.2}" y="${top}" width="${Math.max(2, bw * 0.6)}" height="${h}" rx="1.5" fill="${s.outcome.em_close ? "var(--pos)" : "var(--warn)"}"/>`;
  });
  const every = Math.ceil(days.length / Math.max(2, Math.floor((W - pl - pr) / 60)));
  days.forEach((d, i) => { if(i % every) return;
    const first = rows.findIndex(s => s.session === d), n = rows.filter(s => s.session === d).length;
    g += `<text x="${pl + (first + n / 2) * bw}" y="${H - 8}" text-anchor="middle">${esc(d.slice(5))}</text>`; });
  svg.setAttribute("width", W); svg.setAttribute("height", H); svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.innerHTML = g;
  svg.onmousemove = e => {
    const i = Math.max(0, Math.min(rows.length - 1, Math.floor((e.clientX - svg.getBoundingClientRect().left - pl) / bw))), s = rows[i], o = s.outcome;
    tip.innerHTML = `<b>${esc(s.session)} ${esc(s.market)}</b><br>Move ${signed(o.move, 0)} pts · ${signed(o.move_em, 2)}σ<br>${o.em_close ? "Closed inside the band" : "Closed outside the band"} · ${esc((s.plan.regime || "").toLowerCase())} gamma`;
    tipAt(tip, Math.min(pl + i * bw + 12, W - 230), 14);
  };
  svg.onmouseleave = () => { tip.classList.remove("on"); };
}
// the same results split by gamma regime and by the plan's confidence, counted from the sessions in view
// level reactions (trackrecord/reactions.py): first touch of each level vs random strikes at the same distance
let rxH = store.get("gex.rxh", "15");
function renderReactions(){
  const R = trk && trk.reactions;
  $("trkRxH").innerHTML = ["5", "15", "60"].map(h => `<button role="tab" aria-selected="${rxH === h}" data-h="${h}">${h} min</button>`).join("");
  [...$("trkRxH").children].forEach(b => b.onclick = () => { rxH = b.dataset.h; store.set("gex.rxh", rxH); renderReactions(); });
  if(!R || !R.types){ $("trkRxSub").textContent = ""; $("trkRx").innerHTML = `<div class="expl">Starts once a graded session's 1-minute prices are saved.</div>`; return; }
  const need = R.rules.min_touches;
  $("trkRxSub").textContent = `${R.days} session${R.days === 1 ? "" : "s"} · NQ and ES together · after ${rxH} min`;
  const rate = c => c.rate == null ? `<span class="dim">-</span>` : `<b title="${c.ci ? `95% range ${pct(c.ci[0])} to ${pct(c.ci[1])} (${c.k} of ${c.n})` : `${c.k} of ${c.n}`}">${pct(c.rate)}</b> <span class="dim nowrap">vs ${pct(c.random)}</span>`;
  const VERDICT = {bounce: ["good", "bounces more"], break: ["warn", "breaks more"], fewer_bounces: ["bad", "bounces less"],
                   fewer_breaks: ["good", "breaks less"], none: ["", "no edge"]};
  const rows = R.types.map(t => { const c = t.h[rxH]; if(!c) return "";
    const [cls, word] = c.verdict === "few" ? ["", `too few (${c.touches}/${need})`] : VERDICT[c.verdict] || ["", c.verdict];
    return `<tr><td>${esc(t.name)}</td><td class="m">${c.touches}</td><td class="m">${rate(c.bounce)}</td><td class="m">${rate(c.break)}</td><td class="ta-l"><span class="trk-tag ${cls} ml-0">${word}</span></td></tr>`; }).join("");
  $("trkRx").innerHTML = `<table class="trk-table rx-table"><tr><th>Level</th><th>Touches</th><th>Bounced</th><th>Broke</th><th title="Compared with random strikes at the same distance">Vs random</th></tr>${rows}</table>
    <div class="expl mt-2">Key levels since ${R.since ? sdayY(R.since) : "the start"}${R.full_since && R.full_since !== R.since ? `; the other level types since ${sdayY(R.full_since)}` : ""}. A verdict needs ${need}+ touches.</div>`;
}
function renderTrackSplit(ss){
  const done = ss.filter(s => s.plan && s.outcome), tally = (rows, f) => { const v = rows.map(f).filter(x => x != null); return {k: v.filter(Boolean).length, n: v.length}; };
  const cell = t => t.n ? `<td class="m"><b>${pct(t.k / t.n)}</b> <span class="dim">${t.k}/${t.n}</span></td>` : `<td class="m dim">-</td>`;
  const group = (label, key, order) => order.map(v => { const r = done.filter(s => s.plan[key] === v); if(!r.length) return "";
    return `<tr><td>${label} ${esc(v.toLowerCase())}</td><td class="m">${r.length}</td>${cell(tally(r, s => s.outcome.em_close))}${cell(tally(r, s => s.outcome.bias_hit))}</tr>`; }).join("");
  const others = (key, known) => [...new Set(done.map(s => s.plan[key]).filter(v => v && !known.includes(v)))];
  const regs = ["POSITIVE", "NEGATIVE"], confs = ["High", "Medium", "Low"];
  $("trkSplitSub").textContent = done.length ? `${done.length} graded${trkSpan} · small groups swing a lot` : "";
  $("trkSplit").innerHTML = done.length ? `<table class="trk-table"><tr><th>Group</th><th>Sessions</th><th>Close in band</th><th>Bias right</th></tr>
    ${group("Regime:", "regime", [...regs, ...others("regime", regs)])}${group("Confidence:", "confidence", [...confs, ...others("confidence", confs)])}</table>` : `<div>${stateHtml("empty", "Nothing graded yet", "The breakdown appears once a session's plan has been graded, after its close.")}</div>`;
}
function trackCsv(ss){
  const q = v => v == null ? "" : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v);
  const head = ["session", "market", "status", "regime", "bias", "confidence", "ref", "expected_move", "open", "high", "low", "close", "move_pts", "move_sigma", "closed_in_band", "bias_right"];
  const rows = ss.map(s => { const p = s.plan || {}, o = s.outcome || {}; return [s.session, s.market, s.status, p.regime, p.bias, p.confidence, p.ref, p.em, o.open, o.high, o.low, o.close, o.move, o.move_em, o.em_close, o.bias_hit].map(q).join(","); });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([[head.join(","), ...rows].join("\n") + "\n"], {type: "text/csv"}));
  a.download = `gex-track-record-${trkM}.csv`; a.click(); URL.revokeObjectURL(a.href);
}
function renderBacktest(){
  const B =(((trk || {}).backtest || {}).markets || {})[btM];
  if(!B){ $("btTitle").textContent = "Backtest data not available yet"; $("btKpis").innerHTML = ""; return; }
  const O = B.overall, R = B.recent, g1 = B.after_gap.one_day, gw = B.after_gap.weekend_or_holiday;
  $("btTitle").textContent = `${MKT_NAME[B.underlying] || B.underlying} with ${B.vol_index}, ${B.start.slice(0, 4)} to ${B.end.slice(0, 4)}: ${O.n.toLocaleString("en-US")} sessions`;
  $("btKpis").innerHTML = kpi("Close inside the band", pct(O.close_in.rate), `vs 68.3% for a fair band · 95% ${ciTxt(O.close_in)}`, "var(--pos)")
    + kpi("Whole session inside", pct(O.range_in.rate), "high and low both inside")
    + kpi("Broke above / below", `${pct(O.up_break.rate)} / ${pct(O.down_break.rate)}`, "share of sessions")
    + kpi("Last 12 months", pct(R.close_in.rate), `close inside · ${R.n} sessions · avg ${B.vol_index} ${num(R.avg_vol, 1)}`);
  const rich = O.close_in.rate > 0.683;
  // the findings only; why they happen and the proxy's method are behind the card's ? (12 Dec 2026 sweep: 621 chars)
  const side = O.down_break.rate > O.up_break.rate ? `more often down (${pct(O.down_break.rate)} vs ${pct(O.up_break.rate)} up)` : `more often up (${pct(O.up_break.rate)} vs ${pct(O.down_break.rate)} down)`;
  $("btNote").innerHTML = `Implied vol has ${rich ? "<b>overstated</b>" : "not overstated"} the next day's move. Breaks: ${side}. After weekends and holidays the band held ${pct(gw.close_in.rate)} vs ${pct(g1.close_in.rate)} after one-day gaps.
    <span class="qt-dim">Proxy: the 30-day ${B.vol_index}, not INTRAQ's own same-day IV.</span>`;
  // by year
  const ys = B.by_year, wrap = $("btYearWrap"), svg = $("btYear");
  const W = Math.max(wrap.clientWidth, 280), H = 260, pl = 44, pr = 10, pt = 12, pb = 26, lo = 0.4, hi = 1.0;
  const bw = (W - pl - pr) / ys.length, y = v => pt + (hi - Math.max(lo, Math.min(hi, v))) / (hi - lo) * (H - pt - pb);
  let g = "";
  for(let v = 0.4; v <= 1.0001; v += 0.1) g += `<line x1="${pl}" x2="${W - pr}" y1="${y(v)}" y2="${y(v)}" stroke="rgba(var(--fg-rgb),.05)"/><text x="${pl - 6}" y="${y(v) + 4}" text-anchor="end">${num(100 * v, 0)}%</text>`;
  ys.forEach((r, i) => {
    const v = r.close_in.rate;
    g += `<rect x="${pl + i * bw + bw * 0.15}" y="${y(v)}" width="${Math.max(1, bw * 0.7)}" height="${y(lo) - y(v)}" rx="1.5" fill="var(--pos)" fill-opacity="${r.year === B.end.slice(0, 4) || r.year === B.start.slice(0, 4) ? 0.45 : 0.85}"/>`;
    if(ys.length < 16 || i % Math.ceil(ys.length / 9) === 0) g += `<text x="${pl + i * bw + bw / 2}" y="${H - 8}" text-anchor="middle">${r.year}</text>`;
  });
  g += `<line x1="${pl}" x2="${W - pr}" y1="${y(0.6827)}" y2="${y(0.6827)}" stroke="var(--prompt)" stroke-width="1.5" stroke-dasharray="5 3"/>`;
  svg.setAttribute("width", W); svg.setAttribute("height", H); svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.innerHTML = g;
  const full = ys.filter(r => r.year !== B.end.slice(0, 4) && r.year !== B.start.slice(0, 4)), best = (full.length ? full : ys).reduce((a, r) => r.close_in.rate < a.close_in.rate ? r : a, (full.length ? full : ys)[0]);
  $("btYearSub").textContent = `Lowest full year: ${best.year} (${pct(best.close_in.rate)}, avg ${B.vol_index} ${num(best.avg_vol, 1)})`;
  const tip = $("btYearTip");
  svg.onmousemove = e => {
    const i = Math.max(0, Math.min(ys.length - 1, Math.floor((e.clientX - svg.getBoundingClientRect().left - pl) / bw))), r = ys[i];
    tip.innerHTML = `<b>${r.year}</b> · ${r.n} sessions<br>Close inside <b>${pct(r.close_in.rate)}</b> · whole range ${pct(r.range_in.rate)}<br>Broke up ${pct(r.up_break.rate)} · down ${pct(r.down_break.rate)} · avg ${esc(B.vol_index)} ${num(r.avg_vol, 1)}`;
    tipAt(tip, Math.min(pl + i * bw + 12, W - 250), 14);
  };
  svg.onmouseleave = () => { tip.classList.remove("on"); };
  // distribution of moves vs the normal curve
  const hst = B.hist, dw = $("btDistWrap"), ds = $("btDist"), DW = Math.max(dw.clientWidth, 280), DH = 260, nb = hst.counts.length;
  const top = Math.max(...hst.counts, ...hst.normal) * 1.08, bx = i => pl + i / nb * (DW - pl - pr), by = v => pt + (1 - v / top) * (DH - pt - pb);
  let d = `<rect x="${bx((hst.edge - 1) / hst.bin)}" y="${pt}" width="${bx((hst.edge + 1) / hst.bin) - bx((hst.edge - 1) / hst.bin)}" height="${DH - pt - pb}" fill="rgba(var(--fg-rgb),.035)"/>`;
  hst.counts.forEach((c, i) => { d += `<rect x="${bx(i) + 1}" y="${by(c)}" width="${Math.max(1, bx(1) - bx(0) - 2)}" height="${by(0) - by(c)}" rx="1.5" fill="var(--pos)" fill-opacity=".8"/>`; });
  d += `<polyline fill="none" stroke="var(--ink2)" stroke-width="1.6" points="${hst.normal.map((v, i) => `${(bx(i) + bx(i + 1)) / 2},${by(v)}`).join(" ")}"/>`;
  for(let s = -hst.edge; s <= hst.edge; s += 1) d += `<text x="${bx((s + hst.edge) / hst.bin)}" y="${DH - 8}" text-anchor="middle">${s === 0 ? "0" : signed(s, 0) + "σ"}</text>`;
  ds.setAttribute("width", DW); ds.setAttribute("height", DH); ds.setAttribute("viewBox", `0 0 ${DW} ${DH}`); ds.innerHTML = d;
  const tails = hst.counts[0] + hst.counts[nb - 1], ntails = hst.normal[0] + hst.normal[nb - 1];
  $("btDistSub").textContent = `Beyond ±3σ: ${tails} sessions vs ${num(ntails, 0)} on a normal curve`;
  const dt = $("btDistTip");
  ds.onmousemove = e => {
    const i = Math.max(0, Math.min(nb - 1, Math.floor((e.clientX - ds.getBoundingClientRect().left - pl) / (bx(1) - bx(0))))), a = -hst.edge + i * hst.bin;
    dt.innerHTML = `${i === 0 ? "below " + signed(a + hst.bin, 2) : i === nb - 1 ? "above " + signed(a, 2) : `${signed(a, 2)} to ${signed(a + hst.bin, 2)}`}σ<br>Actual <b>${hst.counts[i]}</b> · normal ${num(hst.normal[i], 0)}`;
    tipAt(dt, Math.min(bx(i) + 12, DW - 190), 14);
  };
  ds.onmouseleave = () => { dt.classList.remove("on"); };
  // by vol level
  $("btVolSub").textContent = `${B.vol_index} the evening before, in five equal groups`;
  $("btVol").innerHTML = `<table class="trk-table"><tr><th>${esc(B.vol_index)} level</th><th>Sessions</th><th>Close inside</th><th>Whole range inside</th><th>Broke above</th><th>Broke below</th><th>Avg |move|</th></tr>${B.by_vol.map(r =>
    `<tr><td class="m">${num(r.lo, 1)} to ${num(r.hi, 1)}</td><td class="m">${r.n.toLocaleString("en-US")}</td><td class="m"><b>${pct(r.close_in.rate)}</b></td><td class="m">${pct(r.range_in.rate)}</td><td class="m">${pct(r.up_break.rate)}</td><td class="m">${pct(r.down_break.rate)}</td><td class="m">${num(r.mean_abs_move_em, 2)}σ</td></tr>`).join("")}</table>
    ${B.by_vol.length > 1 && B.by_vol[0].close_in.rate > B.by_vol.at(-1).close_in.rate ? `<div class="expl">When implied vol is low the band is generous; in high-vol regimes realized moves catch up with it and breaks become more common.</div>` : ""}`;
}


// ---------- GEX live table: net DEX / GEX / OI / volume by strike, for the expirations you pick
// two expirations can share a date (the AM-settled monthly and the PM-settled weekly root): the tooltip says which
const ldSettle = tag => tag == null ? "" : /AM/.test(tag) ? ", AM-settled monthly (settles on the opening prints)" : ", PM-settled (settles on the close)";   // gexsys/ladder.py: no " AM" = PM
let ldSel = (() => { try { return new Set(JSON.parse(store.get("gex.ldsel", "[]"))); } catch(e){ return new Set(); } })();
let ldRowsN = Number(store.get("gex.ldrows", "51"));
const MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
const ldDate = d => d === "other" ? "LATER" : `${MON[Number(d.slice(5, 7)) - 1]} ${Number(d.slice(8, 10))}`;
const compact = x => x == null || !isFinite(x) ? "-" : (x < 0 ? "-" : "+") + "$" + (Math.abs(x) >= 1e9 ? num(Math.abs(x) / 1e9, 2) + "B" : Math.abs(x) >= 1e6 ? num(Math.abs(x) / 1e6, 1) + "M" : num(Math.abs(x) / 1e3, 0) + "K");
function renderLiveTable(){
  const w = curW();
  if(!w || !w.result){ $("ldRows").innerHTML = `<div>${stateHtml("empty", "No table yet", "The live table is built from the options chain. It appears with the first calculation, within a minute.")}</div>`; return; }
  const r = w.result, s = r.summary, L = r.mapped || s, LD = r.ladder;
  if(!LD || !LD.rows || !LD.rows.length){ $("ldRows").innerHTML = `<div class="expl">The live table appears after the next refresh.</div>`; return; }
  const m = r.mapped && r.mapped.mapping, fac = m ? m.factor : 1, off = m ? m.offset || 0 : 0;
  const fut = k => Math.round((k * fac + off) * 4) / 4;
  const ref = L.futures_equiv_of_ref || s.ref_price;
  const E = LD.expirations;
  [...ldSel].forEach(i => { if(!E[i]) ldSel.delete(i); });
  const all = ldSel.size === 0, on = i => all || ldSel.has(i);
  // expiration strip
  const emax = Math.max(1, ...E.map(e => Math.abs(e.net)));
  // settled since this reading: AM monthlies at the open, the rest at the close (marketcal's times, via data.calendar)
  const cal = data && data.calendar, ses = d => [...((cal && cal.past_sessions) || []), ...((cal && cal.sessions) || [])].find(x => x.date === d);
  const expired = e => { const x = e.date !== "other" && ses(e.date); return !!x && Date.now() >= Date.parse(/AM/.test(e.tag || "") ? x.open : x.close); };
  $("ldStrip").innerHTML = E.map((e, i) => {
    const h = Math.max(3, Math.round(Math.abs(e.net) / emax * 34)), pos = e.net >= 0;
    return `<button class="ld-exp${on(i) ? " on" : ""}" data-i="${i}" type="button" title="${esc(e.date === "other" ? "Every later expiration in the basket" : e.date + ldSettle(e.tag))}: net GEX ${esc(money(e.net))}, net DEX ${esc(compact(e.dex))}">
      <span class="ld-d">${ldDate(e.date)}</span><span class="ld-dte">${e.dte == null ? "rest" : expired(e) ? "expired" : num(e.dte, 1) + " DTE"}</span><span class="ld-tag">${esc(e.tag || "")}</span>
      <i class="ld-dot" style="background:${pos ? "var(--pos)" : "var(--neg)"}"></i>
      <span class="ld-mini"><i style="height:${h}px;background:${pos ? "var(--pos)" : "var(--neg)"}"></i></span><span class="ld-v ${pos ? "pos" : "neg"}">${compact(e.net)}</span></button>`;
  }).join("");
  [...$("ldStrip").children].forEach(b => b.onclick = () => { const i = Number(b.dataset.i); ldSel.has(i) ? ldSel.delete(i) : ldSel.add(i); if(ldSel.size === E.length) ldSel.clear(); store.set("gex.ldsel", JSON.stringify([...ldSel])); renderLiveTable(); });
  $("ldAll").onclick = () => { ldSel.clear(); store.set("gex.ldsel", "[]"); renderLiveTable(); };
  $("ldAll").classList.toggle("on", all);
  $("ldStripSub").textContent = all ? "all expirations" : `${ldSel.size} selected · click to add or remove`;
  // rows: sums over the selected expirations
  const sum = row => { const t = [0, 0, 0, 0, 0, 0]; for(const [i, v] of Object.entries(row.x)) if(on(Number(i))) v.forEach((x, j) => t[j] += x); return t; };
  let rows = LD.rows.map(row => ({k: row.k, f: fut(row.k), v: sum(row)}));
  const near = rows.reduce((b, x, i) => Math.abs(x.f - ref) < Math.abs(rows[b].f - ref) ? i : b, 0);
  const half = Math.floor(ldRowsN / 2);
  rows = rows.slice(Math.max(0, near - half), Math.max(0, near - half) + ldRowsN);
  $("ldZoom").innerHTML = [[21, "Tight"], [35, "Normal"], [51, "Wide"]].map(([n, t]) => `<button role="tab" aria-selected="${ldRowsN === n}" data-n="${n}">${t}</button>`).join("");
  [...$("ldZoom").children].forEach(b => b.onclick = () => { ldRowsN = Number(b.dataset.n); store.set("gex.ldrows", String(ldRowsN)); renderLiveTable(); });
  const col = j => Math.max(1, ...rows.map(x => Math.abs(j === 2 ? x.v[2] - x.v[3] : j === 4 ? x.v[4] - x.v[5] : x.v[j])));
  const mx = {dex: col(1), gex: col(0), oi: col(2), vol: col(4)};
  // levels, in futures prices, placed on the nearest row
  const lv = [];
  const addL = (p, code, name, cls, share) => { if(p != null && isFinite(p)) lv.push({p, code, name, cls, share}); };
  addL(pickP(L.zero_gamma), "ZG", "Zero gamma", "zg"); addL(pickP(L.call_wall), "CW", "Call wall", "pos"); addL(pickP(L.put_wall), "PW", "Put wall", "neg");
  const rk = s.ranked || {};
  // strikes ranked near price over every expiry: named apart from the indicator's first-expiry C1 / P1 / Ab1
  (rk.call || []).forEach((x, i) => addL(fut(x.price), "+G" + (i + 1), `Most +GEX near price${i ? " #" + (i + 1) : ""}`, "pos", x.share));
  (rk.put || []).forEach((x, i) => addL(fut(x.price), "−G" + (i + 1), `Most −GEX near price${i ? " #" + (i + 1) : ""}`, "neg", x.share));
  (rk.abs || []).forEach((x, i) => addL(fut(x.price), "AG" + (i + 1), `Most gamma near price${i ? " #" + (i + 1) : ""}`, "ag", x.share));
  const X = (L.extras || {}).expected_move || {};
  const emd = X.daily_points_fut || X.daily_points, ema = X.anchor_fut || X.anchor;
  if(emd && ema){ addL(ema + emd, "EM+", "Expected high", "em"); addL(ema - emd, "EM-", "Expected low", "em"); }
  const at = new Map();
  lv.forEach(l => { const i = rows.reduce((b, x, j) => Math.abs(x.f - l.p) < Math.abs(rows[b].f - l.p) ? j : b, 0);
    if(Math.abs(rows[i].f - l.p) <= LD.width * fac * 0.75) (at.get(i) || at.set(i, []).get(i)).push(l); });
  const zgRow = [...at.entries()].find(([, ls]) => ls.some(l => l.code === "ZG"));
  const priceRow = rows.reduce((b, x, i) => Math.abs(x.f - ref) < Math.abs(rows[b].f - ref) ? i : b, 0);
  const bar = (v, max) => { const p = Math.min(50, Math.abs(v) / max * 50); return `<i class="${v >= 0 ? "p" : "n"}" style="${v >= 0 ? "left:50%" : `left:${50 - p}%`};width:${p}%"></i>`; };
  $("ldRows").innerHTML = rows.map((x, i) => {
    const ls = at.get(i) || [], v = x.v;
    return `<div class="ld-row${i === priceRow ? " px" : ""}${zgRow && zgRow[0] === i ? " zgr" : ""}" data-i="${i}">
      <span class="ld-lv">${ls.map(l => `<b class="ld-chip ${l.cls}">${esc(l.code)}</b>`).join("")}${i === priceRow ? `<b class="ld-chip now">${num(ref, 2)}</b>` : ""}</span>
      <span class="ld-bar">${bar(v[1], mx.dex)}</span>
      <span class="ld-bar ld-gex">${bar(v[0], mx.gex)}<em class="${v[0] >= 0 ? "p" : "n"}">${Math.abs(v[0]) >= mx.gex * 0.08 ? compact(v[0]) : ""}</em></span>
      <span class="ld-bar">${bar(v[2] - v[3], mx.oi)}</span>
      <span class="ld-k">${num(x.f, 0)}</span>
      <span class="ld-bar">${bar(v[4] - v[5], mx.vol)}</span></div>`;
  }).join("");
  const tip = $("ldTip");
  [...$("ldRows").children].forEach(el => {
    el.onmouseenter = () => {
      const x = rows[Number(el.dataset.i)], v = x.v, ls = at.get(Number(el.dataset.i)) || [];
      tip.innerHTML = `<b>${num(x.f, 2)}</b> <span class="c-ink3">(${esc(s.options_source || w.source)} ${num(x.k, 0)})</span>
        <br>Net GEX <b class="${v[0] >= 0 ? "c-pos" : "c-neg"}">${money(v[0])}</b> per 1% · net DEX ${compact(v[1])}
        <br>OI calls ${num(v[2], 0)} / puts ${num(v[3], 0)} · ${s.backup ? "no volume (OCC open interest only)" : `volume calls ${num(v[4], 0)} / puts ${num(v[5], 0)}`}${ls.length ? `<br>${ls.map(l => esc(l.code + " " + l.name + (l.share ? ` (${num(100 * l.share, 1)}% of gamma)` : ""))).join("<br>")}` : ""}`;
      tipAt(tip, 170, (el.offsetTop + el.offsetHeight + 40));
    };
    el.onmouseleave = () => { tip.classList.remove("on"); };
  });
  $("ldSub").textContent = `${num(LD.width * fac, 1)}-pt rows in ${w.market} prices · ${all ? "all expirations" : `${ldSel.size} expiration${ldSel.size === 1 ? "" : "s"}`} · ${liveVol(s) ? `OCC open interest, today's live smile${s.smile.credit ? ` · ${s.smile.credit}` : ""}` : s.chain === "occ+lse" ? `OCC open interest, previous session's smile${s.smile && s.smile.credit ? ` · ${s.smile.credit}` : ""}` : s.backup ? "OCC open interest, one vol per expiry" : s.chain === "tradier" ? `Tradier full chain, quotes ${quoteWord(s)}` : "15-min delayed"}`;
  // side panel
  const T = LD.rows.reduce((t, row) => { sum(row).forEach((x, j) => t[j] += x); return t; }, [0, 0, 0, 0, 0, 0]);
  const gT = E.reduce((a, e, i) => a + (on(i) ? e.net : 0), 0), dT = E.reduce((a, e, i) => a + (on(i) ? e.dex : 0), 0);
  $("ldPrice").innerHTML = `<div class="eyebrow">${esc(w.market)} · ${esc((s.options_source || w.source) + (s.etf ? "+" + s.etf : ""))}${refAt(s.ref_time)}</div>
    <div class="big">${num(ref, 2)}</div>
    <div class="ld-cards"><div><div class="eyebrow">Net GEX</div><b class="${gT >= 0 ? "c-pos" : "c-neg"}">${money(gT)}</b><span>per 1% move</span></div>
      <div><div class="eyebrow">Net DEX</div><b class="${dT >= 0 ? "c-pos" : "c-neg"}">${compact(dT)}</b><span>modeled dealer delta, $</span></div></div>
    <div class="expl mt-2">${all ? "All expirations" : "Selected expirations only"}. Regime (all expirations): <b>${esc((s.regime || "").toLowerCase())}</b>.</div>`;
  const lvs = lv.filter((l, i, a) => a.findIndex(z => z.code === l.code) === i).sort((a, b) => b.p - a.p);
  $("ldLevels").innerHTML = `<div class="ld-list">${lvs.map(l => `<div><b class="ld-chip ${l.cls}">${esc(l.code)}</b><span${l.share ? ` title="${num(100 * l.share, 1)}% of gamma"` : ""}>${esc(l.name)}</span><em>${num(l.p, 2)}</em><i class="${l.p >= ref ? "c-pos" : "c-neg"}">${signed((l.p / ref - 1) * 100, 2)}%</i></div>`).join("")}
    <div class="now"><b class="ld-chip now">PX</b><span>${esc(w.market)} ${w.result.mapped ? "equiv. of " + esc(w.source) : "price"}</span><em>${num(ref, 2)}</em><i></i></div></div>`;
  // put/call over every strike of the selected expirations (the ladder's per-expiration totals: over all of them, the
  // Levels page's ratios); a reading saved before those totals sums only its rows near price, and says so
  const F = E.every(e => e.oi && e.vol) ? E.reduce((t, e, i) => { if(on(i)){ t[0] += e.oi[0]; t[1] += e.oi[1]; t[2] += e.vol[0]; t[3] += e.vol[1]; } return t; }, [0, 0, 0, 0]) : null;
  const pcOI = F ? (F[0] ? F[1] / F[0] : null) : T[2] ? T[3] / T[2] : null, pcV = F ? (F[2] ? F[3] / F[2] : null) : T[4] ? T[5] / T[4] : null;
  const pcWhere = F ? `Put/call: every strike of ${all ? "all expirations (the Levels page's ratios)" : "the selected expirations"}.`
    : "Put/call: only the strikes near price that the table holds (this reading has no whole-chain totals).";
  const act = rows.reduce((b, x) => x.v[4] + x.v[5] > b.v[4] + b.v[5] ? x : b, rows[0]);
  // before the open, overnight and on days without a session the chain's volume is the last session's, not today's
  const vPh = sessionPhase(new Date(), data && data.calendar).phase, vDay = vPh === "cash session" || vPh === "after the close" ? "today" : "in the last session";
  const vLag = /TRADIER/i.test(s.provider || "") ? "from your Tradier quotes" : "15-min delayed";
  $("ldActivity").innerHTML = `<div class="metrics">
    <div class="metric"><div class="eyebrow">Put/call OI</div><div class="v">${pcOI == null ? "-" : num(pcOI, 2)}</div><div class="s">${pcOI == null ? "" : pcOI > 1 ? "more puts open" : "more calls open"}</div></div>
    <div class="metric"><div class="eyebrow">Put/call volume</div><div class="v">${s.backup || pcV == null ? "-" : num(pcV, 2)}</div><div class="s">${s.backup ? NO_VOLUME : pcV == null ? "" : pcV > 1 ? `puts traded more ${vDay}` : `calls traded more ${vDay}`}</div></div>
    <div class="metric"><div class="eyebrow">Most traded strike</div><div class="v">${s.backup ? "-" : num(act.f, 0)}</div><div class="s">${s.backup ? NO_VOLUME : num(act.v[4] + act.v[5], 0) + ` contracts ${vDay}`}</div></div>
    <div class="metric"><div class="eyebrow">Biggest net GEX strike</div><div class="v">${num(rows.reduce((b, x) => Math.abs(x.v[0]) > Math.abs(b.v[0]) ? x : b, rows[0]).f, 0)}</div><div class="s">in the rows shown</div></div></div>
    <div class="expl">${pcWhere} ${s.backup ? "Open interest from OCC as of the last close; no volume (OCC has none)." : `Open interest is as of the previous close; volume is ${vDay === "today" ? "today's" : "the last session's"}, ${vLag}.`}</div>`;
}

// ---------- market tape: real quotes (Yahoo, exchange data delayed), scrolling across the top
let quotes = null;
async function loadQuotes(){
  try { quotes = await (await fetchFresh(API.quotes)).json(); } catch(e){ return; }
  renderTape();
}
function renderTape(){
  const qs = (quotes && quotes.quotes) || [];
  if(!qs.length){ $("mqTrack").innerHTML = ""; return; }
  const one = qs.map(q => {
    const pc = Math.round(q.pct * 100) / 100, up = pc > 0, dn = pc < 0, cls = up ? "up" : dn ? "dn" : "";
    // like a trading desk tape: $ on every price, whole dollars from 1,000 up, cents below
    const px = q.kind === "yield" ? num(q.price, 2) + "%" : "$" + num(q.price, q.price >= 1000 ? 0 : 2);
    const when = new Date(q.time).toLocaleString("en-US", {...ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
    return `<span class="mq-i${q.stale ? " stale" : ""}" title="${esc(q.symbol)} · last ${esc(when)} ET${q.stale ? " (could not refresh)" : ""}"><b>${esc(q.label)}</b><em>${px}</em><i class="${cls}">${up ? "▲ " : dn ? "▼ " : ""}${pc === 0 ? "+0.00" : signed(pc, 2)}%</i></span>`;
  }).join("");
  $("mqTrack").innerHTML = `<div class="mq-run">${one}</div><div class="mq-run" aria-hidden="true">${one}</div>`;
  $("mqTrack").style.setProperty("--mq-dur", Math.max(40, qs.length * 4.5) + "s");
}

// ---------- GEX heatmap: futures candles (Lightweight Charts) with the gamma history painted underneath
let hm = null;            // the heatmap data, shared by every chart that draws it (Heatmap, Cockpit)
let hmSpan = store.get("gex.hmspan2", "2d");        // visible range: today's session, two sessions (default), or everything loaded
let hmTf = store.get("gex.hmtf", "5m"), hmOpacity = Number(store.get("gex.hmop", "50")), hmShowLv = store.get("gex.hmlv", "1") === "1", hmShowVw = store.get("gex.hmvw", "1") === "1";
const hmUrl = () => STATIC ? `data/heatmap-${market}-${hmTf}.json` : `/api/heatmap?market=${encodeURIComponent(market)}&tf=${hmTf}`;
// a chart tooltip: shown (class "on") at x, y inside its chart; hidden by removing "on"
const tipAt = (el, x, y) => { el.classList.add("on"); Object.assign(el.style, {left: x + "px", top: y + "px"}); };
const cssVar = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
// any CSS colour (hex, rgb() or the OKLCH tokens) as [r, g, b]: painted on a 1-pixel canvas and read back, because
// getComputedStyle returns OKLCH as OKLCH and the chart library (lightweight-charts 4.2) cannot parse it
const RGB_PX = document.createElement("canvas").getContext("2d", {willReadFrequently: true});
function rgbOf(c){ RGB_PX.clearRect(0, 0, 1, 1); RGB_PX.fillStyle = "#000"; RGB_PX.fillStyle = c; RGB_PX.fillRect(0, 0, 1, 1); return [...RGB_PX.getImageData(0, 0, 1, 1).data.slice(0, 3)]; }
// a token for the chart library: always rgb()
const lcVar = n => `rgb(${rgbOf(cssVar(n)).join(",")})`;
// the chart library (164 KB) loads only when a chart opens, off the first screen's critical path (decision 001, C2)
let lcPending = null;
function needCharts(){
  if(window.LightweightCharts) return Promise.resolve(true);
  return lcPending = lcPending || new Promise(done => {
    const s = document.createElement("script");
    s.src = "assets/lightweight-charts-4.2.0.js";
    const fail = () => { lcPending = null; s.remove(); done(false); };   // a later try can load it again
    s.onload = () => window.LightweightCharts ? done(true) : fail();     // a 200 that is not the library (a Wi-Fi login page)
    s.onerror = fail;
    document.head.appendChild(s);
  });
}
const LC_FAIL = "The chart library could not load. Check your connection and refresh.";
async function loadHeatmap(){
  if(!(await needCharts())){ $("hmMsg").textContent = LC_FAIL; $("hmMsg").hidden = false; return; }
  const want = market + hmTf;
  let got;
  try { got = await (await fetchFresh(hmUrl())).json(); }
  catch(e){ $("hmMsg").textContent = offline(); $("hmMsg").hidden = false; return; }
  if(want !== market + hmTf) return;                       // the market or timeframe changed while loading
  hm = got; hm._key = want;                                 // which market and timeframe this data is for
  renderHeatmap();
}
// a level's path through the snapshots without short flickers: median of 7, then a change only
// counts once it holds for two snapshots in a row (walls often hop between two strikes and back)
function hmSteady(vals){
  const med = vals.map((v, i) => { const w = vals.slice(Math.max(0, i - 3), i + 4).filter(x => x != null).sort((a, b) => a - b); return v == null || !w.length ? null : w[w.length >> 1]; });
  const out = []; let cur = null;
  med.forEach((v, i) => { if(cur == null || (v != null && v !== cur && med[i + 1] === v)) cur = v; out.push(v == null ? null : cur); });
  return out;
}
// New York time for the heatmap's axis and crosshair (the chart library would show UTC)
const hmFmt = {
  hm: new Intl.DateTimeFormat("en-US", {...ET, hour: "2-digit", minute: "2-digit", hourCycle: "h23"}),   // matching only ("09:30")
  hm12: new Intl.DateTimeFormat("en-US", {...ET, hour: "numeric", minute: "2-digit"}),                 // what the axis shows
  day: new Intl.DateTimeFormat("en-US", {timeZone: "UTC", month: "short", day: "numeric"}),      // the chart's day marks are UTC midnights
  full: new Intl.DateTimeFormat("en-US", {...ET, weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}),
  wd: new Intl.DateTimeFormat("en-US", {...ET, weekday: "short", month: "short", day: "numeric"}),   // "Fri Dec 11 open", month-first
};
// a column's price k (index points) in futures with the mapping saved with its snapshot (gexsys/heatmap.py: f, o), never
// a later ratio; a column saved before that carries none and takes the file's (factor, offset). The heat image's bands
// (25-40 points) and the hover's band lookup keep the file's factor: the gap stays under one band
function colFut(c, k, factor, offset){
  const v = c && c[k];
  if(v == null) return null;
  const f = c.f != null ? c.f : factor, o = c.f != null ? c.o || 0 : offset;
  return Math.round((v * f + o) * 4) / 4;
}
// a wall's path, one [from bar, to bar, futures price, strike] per column: steadied in index points, so one strike stays
// one run while the basis drifts, and each column sits at its own map's price
function hmLevelRuns(C, k, factor, offset){
  const st = hmSteady(C.map(c => c[k] == null ? null : c[k]));
  return C.map((c, i) => [c._bar, C[i + 1] ? C[i + 1]._bar : null, st[i] == null ? null : colFut({...c, [k]: st[i]}, k, factor, offset), st[i]]);
}
// the card's "as of": the newest GEX snapshot and the newest candle in the file, not the time it was loaded
// live: say when the newest snapshot or bar is older than its limit (gexsys/freshness.py); not in a replay
function hmAsOf(h, tf, live = true){
  const s = h.columns[h.columns.length - 1], c = h.candles[h.candles.length - 1], n = h.columns.length;
  const k = h.counts, split = k && k.hosted ? ` (${k.local} from this PC, ${k.hosted} from the hosted build)` : "";
  const tfS = (parseInt(tf, 10) || 1) * 60;                // a bar counts from its end: one still forming is not old
  const sOld = live && s ? overAge(s.t * 1000, "levels") : "", cOld = live && c ? overAge((c[0] + tfS) * 1000, "candles") : "";
  return `${n} GEX snapshot${n === 1 ? "" : "s"}${split}${s ? `, latest ${hmFmt.full.format(new Date(s.t * 1000))} ET` : ""}${sOld ? ` (${sOld})` : ""}`
    + ` · candles ${tf}, delayed${c ? `, last ${tmET(c[0] * 1000)} ET` : ""}${cOld ? ` (${cOld})` : ""}`;
}
function hmTimeOpts(){
  return {localization: {timeFormatter: t => hmFmt.full.format(new Date(t * 1000)) + " ET", priceFormatter: p => num(p, 2)},
    timeScale: {tickMarkFormatter: (t, type) => type < 3 ? hmFmt.day.format(new Date(t * 1000)) : hmFmt.hm12.format(new Date(t * 1000))}};
}
// cash opens (9:30 AM ET, a marker each day) and futures-session starts (the first bar after 18:00 ET or after a gap)
function hmSessions(times){
  const opens = [], starts = [];
  times.forEach((t, i) => {
    const clock = hmFmt.hm.format(new Date(t * 1000));
    if(clock === "09:30"){ const q = Object.fromEntries(hmFmt.wd.formatToParts(new Date(t * 1000)).map(x => [x.type, x.value])); opens.push([t, `${q.weekday} ${q.month} ${q.day}`]); }
    if(i === 0 || clock === "18:00" || t - times[i - 1] > 3600) starts.push(i);
  });
  return {opens, starts};
}
// one column per candle: snapshots that fall in the same bar are averaged band by band (several 2 px
// slivers drawn on top of each other stacked their colour into stripes)
function hmPerBar(cols, times){
  const out = [];
  for(const c of cols){
    const bar = hmSnap(times, c.t), prev = out[out.length - 1];
    if(prev && prev._bar === bar && !!prev.rel === !!c.rel && prev.w === c.w && prev.base === c.base && prev.v.length === c.v.length){
      prev._n++; prev.v = prev.v.map((v, b) => v + (c.v[b] - v) / prev._n);   // running mean
      Object.assign(prev, {zg: c.zg, cw: c.cw, pw: c.pw, t: c.t});
    } else out.push({...c, v: c.v.slice(), _bar: bar, _n: 1});
  }
  return out;
}
// each band averaged with the same price band in the snapshots around it (same kind only), so
// back-to-back snapshots that differ slightly don't paint as stripes; the tooltip keeps the raw values
function hmSmooth(cols, k = 3){
  return cols.map((c, i) => {
    const sum = new Map(), n = [];
    for(let j = Math.max(0, i - k); j <= Math.min(cols.length - 1, i + k); j++){
      const o = cols[j];
      if(!!o.rel !== !!c.rel || o.w !== c.w) continue;
      n.push(j);
      o.v.forEach((v, b) => { const key = Math.round((o.base + b * o.w) * 100); sum.set(key, (sum.get(key) || 0) + v); });
    }
    return {...c, v: c.v.map((_, b) => (sum.get(Math.round((c.base + b * c.w) * 100)) || 0) / n.length)};
  });
}
// the heat as one image over the whole chart: a pixel per candle across, and 4 per price band down (top = highest).
// Each candle shows the latest snapshot at or before it. A band's middle rows keep its own value and only its edge
// rows blend a quarter of the neighbouring band, so bands stay crisp with soft edges when the image is stretched
const HM_ROWS = 4, HM_FLOOR = 0.18;
// a candle more than 90 minutes after the newest saved snapshot has no GEX: it gets the hatched "no saved GEX" ground
// instead of an old snapshot's colour (the hosted build runs every few minutes while futures trade, hourly when closed)
const HM_GAP_S = 5400;
// the runs of candles with no saved GEX, as [first, last] candle indexes
function hmGaps(times, cols){
  const out = []; let ci = -1;
  for(let k = 0; k < times.length; k++){
    while(ci + 1 < cols.length && (cols[ci + 1]._bar == null || cols[ci + 1]._bar <= times[k])) ci++;
    if(ci < 0 || times[k] - cols[ci].t <= HM_GAP_S) continue;
    const last = out[out.length - 1];
    last && last[1] === k - 1 ? last[1] = k : out.push([k, k]);
  }
  return out;
}
// the runs of candles drawn from a snapshot whose options were not trading (NDX after the close), as [first, last,
// moved]: moved = the close's chain priced at the futures' price (it moves with them), else held at the close
function hmHeld(times, cols){
  const out = []; let ci = -1;
  for(let k = 0; k < times.length; k++){
    while(ci + 1 < cols.length && (cols[ci + 1]._bar == null || cols[ci + 1]._bar <= times[k])) ci++;
    if(ci < 0 || !cols[ci].held || times[k] - cols[ci].t > HM_GAP_S) continue;
    const last = out[out.length - 1], mv = !!cols[ci].moved;
    last && last[1] === k - 1 && last[2] === mv ? last[1] = k : out.push([k, k, mv]);
  }
  return out;
}
// the futures VWAP from each session start (the 6:00 PM ET reopen, or the first bar after an hour's break): the running
// sum of typical price x volume over the running volume. A session's first bar is a break in the line, not a jump
// from the last session's value; bars before the session's first traded volume have no VWAP yet
function hmVwap(candles, starts){
  const out = [], st = new Set(starts); let pv = 0, vol = 0;
  candles.forEach((c, i) => {
    if(st.has(i)){ pv = 0; vol = 0; if(i > 0){ out.push({time: c[0]}); } }
    const v = c[5] || 0;
    pv += (c[2] + c[3] + c[4]) / 3 * v; vol += v;
    if(vol > 0 && !(st.has(i) && i > 0)) out.push({time: c[0], value: Math.round(pv / vol * 100) / 100});
    else if(vol <= 0 && !(st.has(i) && i > 0)) out.push({time: c[0]});
  });
  return out;
}
function hmAtlas(hm, pos, neg, maxA){
  const C = hm._cols, times = hm._times, N = times.length;
  if(!C.length || !N) return null;
  const ws = {}; C.forEach(c => ws[c.w] = (ws[c.w] || 0) + 1);
  const w = Number(Object.keys(ws).sort((a, b) => ws[b] - ws[a])[0]);        // the usual band width
  const lo = Math.min(...C.map(c => c.base)), hi = Math.max(...C.map(c => c.base + (c.v.length - 1) * c.w));
  const B = Math.min(500, Math.round((hi - lo) / w) + 1), H = B * HM_ROWS;
  const cv = document.createElement("canvas"); cv.width = N; cv.height = H;
  const g = cv.getContext("2d"), img = g.createImageData(N, H), d = img.data;
  const band = new Float64Array(B + 2);                    // this candle's values per band, with an empty band each side
  let ci = -1, done = -1;
  for(let k = 0; k < N; k++){
    while(ci + 1 < C.length && (C[ci + 1]._bar == null || C[ci + 1]._bar <= times[k])) ci++;
    if(ci < 0) continue;                                   // before the first snapshot: no heat
    const c = C[ci], scale = c.rel ? 99 : hm._scale;
    if(times[k] - c.t > HM_GAP_S) continue;                // no saved GEX this late: the hatched ground, not old colour
    if(done !== ci){ for(let b = 0; b < B; b++) band[b + 1] = c.v[Math.round((hi - b * w - c.base) / c.w)] || 0; done = ci; }
    for(let r = 0; r < H; r++){
      const b = Math.floor(r / HM_ROWS) + 1, sub = r % HM_ROWS;
      const v = sub === 0 ? .75 * band[b] + .25 * band[b - 1] : sub === HM_ROWS - 1 ? .75 * band[b] + .25 * band[b + 1] : band[b];
      const a0 = Math.min(1, Math.abs(v) / scale);
      if(a0 < HM_FLOOR) continue;                          // noise floor: only bands with real gamma get colour
      const a = Math.pow((a0 - HM_FLOOR) / (1 - HM_FLOOR), 0.8) * maxA, rgb = v > 0 ? pos : neg, q = (r * N + k) * 4;
      d[q] = rgb[0]; d[q + 1] = rgb[1]; d[q + 2] = rgb[2]; d[q + 3] = Math.round(a * 255);
    }
  }
  g.putImageData(img, 0, 0);
  return {cv, lo: hi - (B - 1) * w, hi, w, N, H};            // lo as drawn (the band count is capped)
}
// bar time at or before t (columns snap to the candle they fall in)
function hmSnap(times, t){ let lo = 0, hi = times.length - 1; if(hi < 0 || t < times[0]) return null; while(lo < hi){ const m = (lo + hi + 1) >> 1; times[m] <= t ? lo = m : hi = m - 1; } return times[lo]; }
class HeatPrimitive {
  constructor(cfg){ this.cfg = cfg; this._view = {zOrder: () => "bottom", renderer: () => ({draw: target => this.draw(target)})}; }
  attached(p){ this.chart = p.chart; this.series = p.series; this.requestUpdate = p.requestUpdate; }
  detached(){ this.chart = null; }
  updateAllViews(){}
  paneViews(){ return [this._view]; }
  draw(target){
    const hm = this.cfg.data();
    if(!this.chart || !hm || !hm._cols || !hm._cols.length) return;
    const ts = this.chart.timeScale(), times = hm._times, fac = hm.factor, off = hm.offset;
    const pos = rgbOf(cssVar("--pos")), neg = rgbOf(cssVar("--neg")), maxA = hmOpacity / 100;
    target.useBitmapCoordinateSpace(sc => {
      const ctx = sc.context, hr = sc.horizontalPixelRatio, vr = sc.verticalPixelRatio, W = sc.bitmapSize.width;
      // a snapshot before the first candle has no bar: it sits at the left edge
      const xOf = bt => bt == null ? 0 : ts.timeToCoordinate(bt);
      // the clear space right of the last candle holds the latest profile (the heat image ends at the last bar)
      const lastX = times.length ? ts.timeToCoordinate(times[times.length - 1]) : null, bar = ts.options().barSpacing || 6;
      const key = [hmOpacity, pos, neg].join(), heat = !this.cfg.heat || this.cfg.heat();   // cfg.heat(): false draws no heat image
      if(heat && hm._atlasKey !== key){ hm._atlas = hmAtlas(hm, pos, neg, maxA); hm._atlasKey = key; }
      const A = heat ? hm._atlas : null;
      if(A){
        // first and last bar centres (the library returns 0 for half-bar positions), widened by half a bar
        const x0 = ts.logicalToCoordinate(0), xn = ts.logicalToCoordinate(A.N - 1), half = A.N > 1 ? (xn - x0) / (A.N - 1) / 2 : bar / 2;
        const xa = x0 == null ? null : x0 - half, xb = xn == null ? null : xn + half;
        const ya = this.series.priceToCoordinate((A.hi + A.w / 2) * fac + off), yb = this.series.priceToCoordinate((A.lo - A.w / 2) * fac + off);
        if(xa != null && xb != null && ya != null && yb != null){
          ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = "high";
          ctx.drawImage(A.cv, 0, 0, A.N, A.H, xa * hr, ya * vr, (xb - xa) * hr, (yb - ya) * vr);
        }
        // the stretches with no saved GEX: a hatched ground that says so, never an old snapshot's colour
        if(x0 != null && xn != null){
          const Hb = sc.bitmapSize.height, pc = document.createElement("canvas"), st = Math.max(6, Math.round(8 * hr));
          pc.width = pc.height = st;
          const pg = pc.getContext("2d"); pg.strokeStyle = `rgba(${cssVar("--fg-rgb")},.16)`; pg.lineWidth = Math.max(1, hr);
          pg.beginPath(); pg.moveTo(0, st); pg.lineTo(st, 0); pg.stroke();
          ctx.save(); ctx.fillStyle = ctx.createPattern(pc, "repeat");
          ctx.font = `600 ${Math.round((parseFloat(cssVar("--fs-xs")) || 10.5) * vr)}px ${cssVar("--mono") || "monospace"}`;
          for(const [k0, k1] of hm._gaps){
            const ga = (x0 + (xn - x0) * k0 / Math.max(1, A.N - 1) - half) * hr, gb = (x0 + (xn - x0) * k1 / Math.max(1, A.N - 1) + half) * hr;
            ctx.fillRect(ga, 0, gb - ga, Hb);
            const txt = ["no saved GEX", "no GEX"].find(s => gb - ga > ctx.measureText(s).width + 16 * hr);
            if(txt){
              ctx.fillStyle = `rgba(${cssVar("--fg-rgb")},.6)`; ctx.fillText(txt, ga + 8 * hr, Hb - 10 * vr); ctx.fillStyle = ctx.createPattern(pc, "repeat"); }
          }
          // the runs held from the close: a label at their start, where the gap label goes
          ctx.fillStyle = `rgba(${cssVar("--fg-rgb")},.6)`;
          for(const [k0, k1, mv] of hm._held){
            const ga = (x0 + (xn - x0) * k0 / Math.max(1, A.N - 1) - half) * hr, gb = (x0 + (xn - x0) * k1 / Math.max(1, A.N - 1) + half) * hr;
            const fit = (mv ? ["options closed: the close's chain at the futures' price", "options closed", "closed"]
                            : ["held from the close: these options are not trading now", "held from the close", "held"])
              .find(s => gb - ga > ctx.measureText(s).width + 16 * hr);
            if(fit) ctx.fillText(fit, ga + 8 * hr, Hb - 10 * vr);
          }
          ctx.restore();
        }
      }
      // session markers: a faint line at each 9:30 AM ET cash open, with the day on top
      const Hpx = sc.bitmapSize.height, fs = Math.round((parseFloat(cssVar("--fs-xs")) || 10.5) * vr);
      ctx.font = `600 ${fs}px ${cssVar("--mono") || "monospace"}`;
      ctx.fillStyle = ctx.strokeStyle = `rgba(${cssVar("--fg-rgb")},.28)`;
      ctx.lineWidth = Math.max(1, Math.round(vr)); ctx.setLineDash([3 * hr, 4 * hr]);
      // a day's label is drawn only where it clears the previous one and the GEX label on the right (phones, 2 days)
      const gx0 = lastX == null ? null : lastX + bar * 2;        // where the GEX label goes, when it is drawn (below)
      const gexX = gx0 != null && hm._profile && W / hr - gx0 - 6 >= 50 ? gx0 * hr : Infinity;
      let labEnd = -Infinity;
      for(const [t, lbl] of hm._opens || []){
        const x = ts.timeToCoordinate(t); if(x == null) continue;
        const X = Math.round(x * hr) + .5;
        ctx.beginPath(); ctx.moveTo(X, fs + 6 * vr); ctx.lineTo(X, Hpx); ctx.stroke();
        const txt = lbl + " open", x0 = X + 4 * hr, x1 = x0 + ctx.measureText(txt).width;
        if(x0 >= 0 && x0 >= labEnd + 8 * hr && x1 <= gexX - 8 * hr){ ctx.fillText(txt, x0, fs + 2 * vr); labEnd = x1; }
      }
      ctx.setLineDash([]);
      // the latest GEX profile and today's key levels, in the space right of the last candle
      const px0 = lastX == null ? null : lastX + bar * 2, pw = px0 == null ? 0 : W / hr - px0 - 6;
      if(hm._profile && pw >= 50){
        const P = hm._profile, mx = Math.max(1e-9, ...P.v.map(Math.abs)), len = pw * .5;
        ctx.globalAlpha = .9;
        P.v.forEach((v, j) => {
          if(!v) return;
          const p = (P.base + j * P.w) * fac + off, ya = this.series.priceToCoordinate(p + P.w * fac * .4), yb = this.series.priceToCoordinate(p - P.w * fac * .4);
          if(ya == null || yb == null) return;
          const rgb = v > 0 ? pos : neg;
          ctx.fillStyle = `rgba(${rgb[0]},${rgb[1]},${rgb[2]},.75)`;
          ctx.fillRect(Math.round(px0 * hr), Math.round(ya * vr), Math.max(1, Math.round(Math.abs(v) / mx * len * hr)), Math.max(1, Math.round((yb - ya) * vr)));
        });
        ctx.globalAlpha = 1;
        ctx.fillStyle = `rgba(${cssVar("--fg-rgb")},.45)`;
        const pt = new Date(P.t * 1000);       // the profile's own time: after a source outage it is not "now"
        ctx.fillText(`GEX ${pt.toLocaleDateString("en-US", {...ET, weekday: "short"})} ${hmFmt.hm12.format(pt)}`, Math.round(px0 * hr), fs + 2 * vr);
        if(this.cfg.showLv()) for(const m of hm._marks || []){
          const y = this.series.priceToCoordinate(m.p); if(y == null) continue;
          const Y = Math.round(y * vr) + .5;
          ctx.strokeStyle = m.col; ctx.fillStyle = m.col; ctx.lineWidth = Math.max(1, Math.round(1.5 * vr));
          ctx.beginPath(); ctx.moveTo(Math.round(px0 * hr), Y); ctx.lineTo(Math.round((px0 + pw * .54) * hr), Y); ctx.stroke();
          ctx.fillText(m.label, Math.round((px0 + pw * .56) * hr), Y + fs * .35);
        }
      }
      // walls: one solid line per stretch where the wall held for at least 12 bars (an hour on 5m); shorter
      // stays and zero gamma (an estimate that moves every snapshot) only show as axis labels
      if(!this.cfg.showLv() || !hm._lv) return;
      const MIN_BARS = 12;
      ctx.lineWidth = Math.max(1, Math.round(vr)); ctx.globalAlpha = .75;
      for(const [k, col] of [["cw", cssVar("--pos")], ["pw", cssVar("--neg")]]){
        ctx.strokeStyle = col;
        // a run is one strike (its index value); its pieces sit at each column's own futures price (a tick apart at most)
        let run = null;
        const flush = () => {
          if(run && run.n >= MIN_BARS){
            ctx.beginPath(); let on = false;
            for(const [a, b, v] of run.seg){
              const y = this.series.priceToCoordinate(v);
              if(y == null) continue;
              const Y = Math.round(y * vr) + .5;
              if(on) ctx.lineTo(Math.round(a * hr), Y); else { ctx.moveTo(Math.round(a * hr), Y); on = true; }
              ctx.lineTo(Math.round(b * hr), Y);
            }
            if(on) ctx.stroke();
          }
          run = null; };
        hm._lv[k].forEach(([x0t, x1t, v, key], i, all) => {
          const x0 = xOf(x0t), x1 = i === all.length - 1 ? W / hr : xOf(x1t);
          if(v == null || x0 == null){ flush(); return; }
          if(run && run.key === key){ run.seg.push([x0, x1 ?? x0, v]); run.n++; } else { flush(); run = {key, seg: [[x0, x1 ?? x0, v]], n: 1}; }
        });
        flush();
      }
      ctx.globalAlpha = 1;
    });
  }
}
window.__chartMark = chartSetMark; chartSetMark();     // set once lcVar exists (the theme is set earlier in this file)
function hmColors(){
  const g = chartSet.grid, gl = a => ({visible: true, color: `rgba(${cssVar("--fg-rgb")},${a})`});
  return {layout: {background: {type: "solid", color: chBg()}, textColor: lcVar("--ink3"), fontFamily: cssVar("--mono"), fontSize: parseFloat(cssVar("--fs-xs")) || 10.5},
    grid: {vertLines: g === "lines" ? gl(.05) : {visible: false}, horzLines: g === "off" ? {visible: false} : gl(g === "lines" ? .06 : .035)},
    rightPriceScale: {borderColor: `rgba(${cssVar("--fg-rgb")},.1)`}, timeScale: {borderColor: `rgba(${cssVar("--fg-rgb")},.1)`, timeVisible: true, secondsVisible: false},
    crosshair: {mode: 0, vertLine: {color: `rgba(${cssVar("--fg-rgb")},.3)`}, horzLine: {color: `rgba(${cssVar("--fg-rgb")},.3)`}}};
}
// the derived fields of the heatmap data (bar times, smoothed columns, gaps, sessions, today's marks): computed once,
// read by every chart that draws it
function hmPrep(hm){
  hm._times = hm.candles.map(c => c[0]);
  const vals = hm.columns.filter(c => !c.rel).flatMap(c => c.v.map(Math.abs)).filter(v => v > 0).sort((a, b) => a - b);
  hm._scale = vals.length ? vals[Math.floor(vals.length * 0.97)] || 1 : 1;
  const tf = hm.tf || hmTf;                               // the data's own timeframe (the Cockpit draws 1m)
  hm._cols = hmSmooth(hmPerBar(hm.columns, hm._times), tf === "1m" ? 3 : tf === "5m" ? 2 : 1);
  hm._gaps = hmGaps(hm._times, hm._cols);
  hm._held = hmHeld(hm._times, hm._cols);
  hm._atlasKey = null;                                     // the heat image is rebuilt from these columns on the next draw
  const ses = hmSessions(hm._times);
  hm._opens = ses.opens; hm._starts = ses.starts;
  hm._profile = [...hm.columns].reverse().find(c => !c.rel) || null;
  // today's key levels from the latest calculation: the first expiry's C / P / Ab (index + ETF, as the indicator ranks them) and its flip
  const wk = data && data.workers.find(x => x.market === market && x.result), nr = wk && ((wk.result.summary.extras || {}).nearest || {});
  const rk = nr && (nr.ranked || nr.ranked_etf);
  const fut = p => Math.round((p * hm.factor + hm.offset) * 4) / 4;
  hm._marks = !rk ? [] : [
    ...(rk.call || []).slice(0, 2).map((x, i) => ({p: fut(x.price), label: "C" + (i + 1), col: cssVar("--pos")})),
    ...(rk.put || []).slice(0, 2).map((x, i) => ({p: fut(x.price), label: "P" + (i + 1), col: cssVar("--neg")})),
    ...(rk.abs || []).slice(0, 1).map(x => ({p: fut(x.price), label: "Ab1", col: cssVar("--ag")})),
    ...(nr.zero_gamma && nr.zero_gamma.price != null ? [{p: fut(nr.zero_gamma.price), label: "0D flip", col: cssVar("--zg")}] : [])];
  // merge marks at the same price into one label (C1 · Ab1)
  hm._marks = hm._marks.reduce((a, m) => { const o = a.find(x => Math.abs(x.p - m.p) < 0.5); if(o) o.label += " · " + m.label; else a.push({...m}); return a; }, []);
}
// one heatmap chart in a box: the Heatmap tab and the Cockpit each own one, drawing the same data with their own settings
// cfg: data() the heatmap data it draws, span() "today" | "2d" | "all", showLv(), showVw(), optional heat() (false: no heat image), redraw() (the owner's full
// redraw after a real resize), and optional lens(price, col): more lines for the hover readout
function heatChart(el, tip, msg, cfg){
  let hmChart = null, hmCandles = null, hmLines = {}, hmPrim = null, hmMarket = null, hmVw = null, hmWait = null;
  let hmReset = true;          // next draw starts at the latest candles with auto-scaled prices (open, market or timeframe change)
  // the plot's real width (the chart minus its price axis); the old 300 px floor overstated a phone's plot, and the
  // profile then took nearly half of it (final audit 2026-11-21: "2 days" squeezed on a 375 px phone)
  const hmPlotW = () => (hmChart && hmChart.timeScale().width()) || Math.max(100, el.clientWidth - 80);
  const hmGexW = () => { const p = hmPlotW(); return Math.min(190, Math.round(p * (p < 400 ? 0.28 : 0.38))); };
  function draw(){
  const LC = window.LightweightCharts, hm = cfg.data();
    const fresh = !hmChart;
    if(fresh){
      hmChart = LC.createChart(el, Object.assign({autoSize: true, handleScale: {axisPressedMouseMove: true}}, hmColors()));
      hmChart.applyOptions(hmTimeOpts());
      // two days of 1-minute bars (~2,700) must fit the width: below the library's default minimum bar spacing
      // (0.5 px) it ignores the requested range and falls back to its default zoom
      hmChart.applyOptions({timeScale: {minBarSpacing: 0.05}});
      // a real width change (window resize, phone rotation) re-frames the chosen span; the library alone keeps the old
      // bar spacing, so a wider window showed empty days on the left (sweep 2026-11-21)
      let hmW = el.clientWidth, hmRT = 0;
      new ResizeObserver(() => { const w = el.clientWidth;
        if(w >= 100 && Math.abs(w - hmW) > 40){ hmW = w; clearTimeout(hmRT); hmRT = setTimeout(() => { hmReset = true; cfg.redraw(); }, 200); } }).observe(el);
      hmCandles = hmChart.addCandlestickSeries({upColor: lcVar("--good"), downColor: lcVar("--bad"), borderVisible: false, wickUpColor: lcVar("--good"), wickDownColor: lcVar("--bad"),
        priceLineVisible: true, priceLineStyle: LC.LineStyle.Dotted, priceLineWidth: 1});
      hmPrim = new HeatPrimitive(cfg); hmCandles.attachPrimitive(hmPrim);
      hmVw = hmChart.addLineSeries({lineWidth: 2, priceLineVisible: false, lastValueVisible: true, title: "VWAP", crosshairMarkerVisible: false});
      hmChart.subscribeCrosshairMove(hmHover);
      let roTimer = null;
      hmChart.timeScale().subscribeVisibleLogicalRangeChange(() => { clearTimeout(roTimer); roTimer = setTimeout(() => {
        const want = Math.max(16, Math.ceil(hmGexW() / (hmChart.timeScale().options().barSpacing || 6)));
        if(Math.abs(want - hmChart.timeScale().options().rightOffset) > 2) hmChart.timeScale().applyOptions({rightOffset: want}); }, 150); });
      el.appendChild(tip); el.appendChild(msg);   // keep them above the chart's canvases
    } else { hmChart.applyOptions(hmColors()); hmChart.applyOptions(hmTimeOpts()); }
    hmCandles.applyOptions({upColor: chUp(), downColor: chDn(), wickUpColor: chUp(), wickDownColor: chDn()});
    // room right of the last candle for the latest profile: about 190 px (less on a phone), whatever the zoom
    const ro = Math.max(16, Math.ceil(hmGexW() / (hmChart.timeScale().options().barSpacing || 6)));
    hmChart.timeScale().applyOptions({rightOffset: ro});
    // keep the user's zoom only for a redraw of the same data's market and timeframe (a range picked while
    // another timeframe loads applies when that data arrives)
    const keep = !hmReset && hmMarket === hm._key ? hmChart.timeScale().getVisibleLogicalRange() : null;
    hmCandles.setData(hm.candles.map(c => ({time: c[0], open: c[1], high: c[2], low: c[3], close: c[4]})));
    hmVw.applyOptions({color: chVw(), visible: cfg.showVw()});
    hmVw.setData(hmVwap(hm.candles, hm._starts || [0]));
    // level paths (steadied) as [from bar, to bar, price] per snapshot; today's values as axis labels only
    hm._lv = {};
    const C = hm._cols;
    for(const k of ["cw", "pw"]) hm._lv[k] = hmLevelRuns(C, k, hm.factor, hm.offset);
    (hmLines.tags || []).forEach(l => hmCandles.removePriceLine(l));
    const lastCol = hm.columns[hm.columns.length - 1];
    hmLines.tags = !cfg.showLv() || !lastCol ? [] : [["zg", "ZG", cssVar("--zg")], ["cw", "CW", cssVar("--pos")], ["pw", "PW", cssVar("--neg")]]
      .filter(([k]) => lastCol[k] != null)
      .map(([k, title, color]) => hmCandles.createPriceLine({price: colFut(lastCol, k, hm.factor, hm.offset), color, title, lineVisible: false, axisLabelVisible: true}));
    if(keep) hmChart.timeScale().setVisibleLogicalRange(keep);
    else if(el.clientWidth < 100){                 // not laid out yet (a hidden tab): set the view once it has a size
      hmReset = true;
      // one waiting observer, however many redraws come while it is hidden (each used to add one, and showing the page
      // then ran one redraw per refresh missed: verify-all 3.2, 13 Dec 2026)
      if(!hmWait){ hmWait = new ResizeObserver(() => { if(el.clientWidth >= 100){ hmWait.disconnect(); hmWait = null; cfg.redraw(); } }); hmWait.observe(el); }
    } else {
      hmCandles.priceScale().applyOptions({autoScale: true}); hmReset = false;
      const n = hm.candles.length, st = hm._starts || [0];
      // a session under 3 hours old (just after the 18:00 reopen) is too short to count as one of the days shown
      const young = st.length > 1 && n && hm._times[n - 1] - hm._times[st[st.length - 1]] < 3 * 3600 ? 1 : 0;
      const from = Math.max(0, (cfg.span() === "all" ? 0 : st[Math.max(0, st.length - (cfg.span() === "2d" ? 2 : 1) - young)] || 0) - 2);
      // pick the right offset so the profile space is hmGexW() once the candles fill the rest of the width
      const plot = hmPlotW(), bars = Math.max(1, n - from), gw = hmGexW();
      const ro2 = Math.max(16, Math.round(gw * bars / Math.max(100, plot - gw)));
      hmChart.timeScale().applyOptions({rightOffset: ro2});
      hmChart.timeScale().setVisibleLogicalRange({from, to: n + ro2});
      // autoSize measures the box a frame later and then keeps its default zoom: set the span again once it has
      requestAnimationFrame(() => requestAnimationFrame(() => hmChart.timeScale().setVisibleLogicalRange({from, to: n + ro2})));
    }
    if(hm._key === market + hmTf) hmMarket = hm._key;
  }
  function hmHover(p){
    const hm = cfg.data(), until = cfg.until && cfg.until();
    // a replay: nothing after its time, not even the hover (a bar counts once it has closed by then)
    if(!p || !p.time || !p.point || !hm || (until != null && p.time + 60 > until)){ tip.classList.remove("on"); return; }
    const price = hmCandles.coordinateToPrice(p.point.y);
    let col = null; for(const c of hm.columns){ if(hmSnap(hm._times, c.t) <= p.time) col = c; else break; }
    if(price == null || !col){ tip.classList.remove("on"); return; }
    if(p.time - col.t > HM_GAP_S){
      tip.innerHTML = `<b>${num(price, 2)}</b> · no GEX saved for this time<br><span class="c-ink3">the newest saved snapshot is ${esc(new Date(col.t * 1000).toLocaleString("en-US", {...ET, weekday: "short", hour: "numeric", minute: "2-digit"}))} ET</span>`;
      tipAt(tip, Math.min(p.point.x + 16, el.clientWidth - 260), Math.max(8, p.point.y - 60)); return; }
    const j = Math.round(((price - hm.offset) / hm.factor - col.base) / col.w), v = col.v[j];
    const when = new Date(col.t * 1000).toLocaleString("en-US", {...ET, weekday: "short", hour: "numeric", minute: "2-digit"});
    const from = col.src ? ` · ${esc(col.src)}` : "";        // the local heatmap names each column's source
    const held = !col.held ? "" : col.moved
      ? `<br><span class="c-ink3">options not trading: the close's open interest and vols, priced at the futures' price</span>`
      : `<br><span class="c-ink3">held from the last close: these options are not trading now, so the levels move again when they reopen</span>`;
    tip.innerHTML = `<b>${num(price, 2)}</b> · snapshot ${esc(when)} ET${from}${held}<br>${v == null ? "outside the saved range" : col.rel ? `relative gamma ${signed(v, 0)} (older snapshot)` : `net GEX <b class="${v >= 0 ? "c-pos" : "c-neg"}">${money(v * 1e6)}</b> per 1%`}`
      + `<br><span class="c-ink3">ZG ${num(colFut(col, "zg", hm.factor, hm.offset), 0)} · CW ${num(colFut(col, "cw", hm.factor, hm.offset), 0)} · PW ${num(colFut(col, "pw", hm.factor, hm.offset), 0)}</span>`
      + (cfg.lens ? cfg.lens(price, col) : "");
    tipAt(tip, Math.min(p.point.x + 16, el.clientWidth - 260), Math.max(8, p.point.y - 60));
  }
  return {draw, update: () => hmPrim && hmPrim.requestUpdate && hmPrim.requestUpdate(), reset: () => { hmReset = true; },
    get key(){ return hmMarket; }, get chart(){ return hmChart; }, get series(){ return hmCandles; }, get vwSeries(){ return hmVw; },
    vwap: on => { if(hmVw) hmVw.applyOptions({visible: on}); }};
}
const HMC = heatChart($("hmChart"), $("hmTip"), $("hmMsg"), {data: () => hm, span: () => hmSpan, showLv: () => hmShowLv, showVw: () => hmShowVw, redraw: () => renderHeatmap()});
function renderHeatmap(){
  $("hmSpan").innerHTML = [["today", "Today"], ["2d", "2 days"], ["all", "All"]].map(([k, t]) => `<button role="tab" aria-selected="${hmSpan === k}" data-k="${k}">${t}</button>`).join("");
  [...$("hmSpan").children].forEach(b => b.onclick = () => { hmSpan = b.dataset.k; store.set("gex.hmspan2", hmSpan); HMC.reset(); renderHeatmap(); });
  $("hmTf").innerHTML = [["1m", "1m"], ["5m", "5m"], ["15m", "15m"]].map(([k, t]) => `<button role="tab" aria-selected="${hmTf === k}" data-k="${k}">${t}</button>`).join("");
  [...$("hmTf").children].forEach(b => b.onclick = () => { hmTf = b.dataset.k; store.set("gex.hmtf", hmTf); HMC.reset(); loadHeatmap(); });
  $("hmOpacity").value = hmOpacity; $("hmLevels").checked = hmShowLv; $("hmVwap").checked = hmShowVw;
  if(!hm || !window.LightweightCharts) return;
  if(!hm.candles.length && !hm.columns.length){ $("hmMsg").textContent = "No candles or GEX history yet. They appear after the next refresh."; $("hmMsg").hidden = false; return; }
  $("hmMsg").hidden = true;
  hmPrep(hm);
  HMC.draw();
  const rel = hm.columns.filter(c => c.rel).length;
  $("hmSub").textContent = `${market} futures · ${hmAsOf(hm, hmTf)}`;
  $("hmNote").textContent = rel ? `${rel} older snapshot${rel === 1 ? "" : "s"} shown at relative strength` : "";
  $("hmScale").innerHTML = `<i class="hm-ramp"></i>brightest ≈ ±${money(hm._scale * 1e6).replace(/^[+-]/, "")} of gamma per 1% move`;
  HMC.update();
}
// both charts take the theme's colours: the Cockpit's was left in the old theme until its next refresh, and its opaque
// replay curtain (the new theme's background) then stood out as a block
window.__hmTheme = () => { if(HMC.chart) renderHeatmap(); if(CKC.chart && $("cockpitView") && !$("cockpitView").hidden) renderCockpit(); };
window.__hmOpen = () => { HMC.reset(); if(data) loadHeatmap(); };
$("hmOpacity").addEventListener("input", e => { hmOpacity = Number(e.target.value); store.set("gex.hmop", String(hmOpacity)); HMC.update(); });
$("hmVwap").addEventListener("change", e => { hmShowVw = e.target.checked; store.set("gex.hmvw", hmShowVw ? "1" : "0"); HMC.vwap(hmShowVw); });
$("hmLevels").addEventListener("change", e => { hmShowLv = e.target.checked; store.set("gex.hmlv", hmShowLv ? "1" : "0"); renderHeatmap(); });

// ---------- screener: the stocks that move NQ and ES (index weights x today's move, in futures points)
let scr = null, scrSort = store.get("gex.drvsort", "impact"), scrDir = Number(store.get("gex.drvdir", "-1")) || -1;
const extAt = e => `${e.session === "pre" ? "Pre-market" : "After-hours"} trade${e.time ? ", " + tmET(Date.parse(e.time)) + " ET" : ""}`;
// which extended session the summary's points come from, with the newest print's time (site sweep, 14 Dec 2026: Friday
// evening's prints read "PRE" on Monday at 1 AM)
function extLabel(rows){
  const ex = rows.map(r => r.ext).filter(Boolean), kinds = new Set(ex.map(e => e.session));
  const t = Math.max(...ex.map(e => Date.parse(e.time || "")).filter(isFinite));
  const what = kinds.size > 1 ? "Pre / after-hours moves" : kinds.has("pre") ? "Pre-market moves" : "After-hours moves";
  return `${what}${isFinite(t) ? ` (to ${tmET(t)} ET)` : ""} imply`;
}
const SCR_COLS = [["symbol", "Stock"], ["spark", "20 days"], ["price", "Price"], ["pct", "Today"], ["ext", "Pre / after"],
  ["weight", "Weight"], ["impact", "Index pts"], ["rel_volume", "Rel vol"], ["earnings", "Earnings"]];
// right after the app starts the first Screener download takes about 30 s: until a page with stocks arrives, ask
// again every 5 s instead of waiting for the 2-minute timer
let scrRetry = null;
async function loadScreener(){
  let got = null;
  try { got = await (await fetchFresh(STATIC ? "data/screener.json" : "/api/screener")).json(); }
  catch(e){ if(!scr) $("drvRows").innerHTML = `<tr><td colspan="9" class="expl">${esc(offline())}</td></tr>`; }
  if(got && got.stocks && got.stocks.length) scr = got;
  // an old page served while the app builds a new one behind it: ask again shortly
  if(got && got.refreshing && !scrRetry && page === "screener") scrRetry = setTimeout(() => { scrRetry = null; loadScreener(); }, 4000);
  if(!(scr && scr.stocks && scr.stocks.length)){
    if(!scrRetry && page === "screener") scrRetry = setTimeout(() => { scrRetry = null; loadScreener(); }, 5000);
    return;
  }
  renderScreener();
}
function spark(v){
  if(!v || v.length < 2) return "";
  const lo = Math.min(...v), hi = Math.max(...v), W = 64, H = 18, x = i => (i / (v.length - 1) * W).toFixed(1), y = p => (H - 1 - (hi > lo ? (p - lo) / (hi - lo) : .5) * (H - 2)).toFixed(1);
  return `<svg class="drv-spark" viewBox="0 0 ${W} ${H}" aria-hidden="true"><polyline fill="none" stroke="var(${v[v.length - 1] >= v[0] ? "--good" : "--bad"})" stroke-width="1.2" points="${v.map((p, i) => x(i) + "," + y(p)).join(" ")}"/></svg>`;
}
const earnSoon = e => e && (Date.parse(e.date + "T12:00:00Z") - Date.now()) / 864e5 <= 7;
const earnTxt = e => e ? new Date(e.date + "T12:00:00Z").toLocaleDateString("en-US", {weekday: "short", month: "short", day: "numeric", timeZone: "UTC"}) + (e.when ? " · " + (e.when === "before open" ? "BMO" : "AMC") : "") : "-";
// how far the earnings calendar reaches: "none by Jan 12" only inside it, "unavailable" (and why) outside it. This PC's
// copy stopped at Dec 1 while the page said "No driver reports in the next 30 days" (site sweep, 13 Dec 2026)
const ymdShort = d => new Date(d + "T12:00:00Z").toLocaleDateString("en-US", {month: "short", day: "numeric", timeZone: "UTC"});
function earnReach(today){
  const th = scr && scr.earnings_through, ok = !!th && th >= today;
  const why = th ? `the earnings calendar ends ${ymdShort(th)}${scr.earnings_error ? ": " + scr.earnings_error : ""}` : (scr && scr.earnings_error) || "no earnings calendar";
  return {ok, th, why};
}
function earnCell(r, today){
  const R = earnReach(today);
  // "last:" only while the calendar reaches today: past its end a later report may be missing (code review)
  if(r.earnings) return esc((r.earnings.date < today ? (R.ok ? "last: " : "reported ") : "") + earnTxt(r.earnings));
  if(R.ok && r.earn_known !== false) return `<span class="dim" title="No report in the calendar through ${esc(ymdShort(R.th))}">none by ${esc(ymdShort(R.th))}</span>`;
  return `<span class="dim" title="${esc(R.ok ? "Not in the hosted site's calendar" : R.why)}">unavailable</span>`;
}
function renderScreener(){
  if(!scr || !scr.stocks){ return; }
  const k = market === "ES" ? "es" : "nq", T = (scr.totals || {})[market] || {}, F = T.futures;
  let rows = scr.stocks.filter(r => r["w_" + k]);
  if(!rows.length){ $("drvRows").innerHTML = `<tr><td colspan="9" class="expl">No ${market} drivers yet. They appear after the next refresh.</td></tr>`; return; }
  const key = {impact: r => r["pts_" + k], weight: r => r["w_" + k], ext: r => r.ext && r.ext.pct, spark: r => r.spark && r.spark.length > 1 ? r.spark[r.spark.length - 1] / r.spark[0] : null,
               earnings: r => r.earnings ? Date.parse(r.earnings.date) : null}[scrSort] || (r => r[scrSort]);
  rows = rows.slice().sort((a, b) => { let x = key(a), y = key(b);
    if(scrSort === "impact"){ x = x == null ? null : Math.abs(x); y = y == null ? null : Math.abs(y); }
    if(x == null) return 1; if(y == null) return -1;
    return (typeof x === "string" ? x.localeCompare(y) : x - y) * (scrSort === "earnings" ? -scrDir : scrDir); });
  // summary: what the biggest names are doing to the future right now
  const pts = T.pts || 0, ext = T.ext_pts || 0, by = scr.stocks.filter(r => r["pts_" + k] != null).sort((a, b) => b["pts_" + k] - a["pts_" + k]);
  const top = by[0], bot = by[by.length - 1], up = T.up || 0, dn = T.down || 0;
  const sg = (x, d = 1) => `<b class="${x > 0 ? "good" : x < 0 ? "bad" : ""}">${signed(x, d)}</b>`;
  // every price carries its own time, not the fetch time: on a Sunday Friday's close read "fetched 4:28 PM ET" and the
  // future's change "0.00 pts" (Yahoo's day had no trade yet), next to Friday's stock move (site sweep, 13 Dec 2026)
  const scrPh = sessionPhase(new Date(), data && data.calendar).phase, scrLive = scrPh === "cash session" || scrPh === "after the close";
  const fAt = F && F.time ? ` · ${tmET(Date.parse(F.time))} ET` : scr.fetched ? ` · fetched ${tmET(Date.parse(scr.fetched))} ET` : "";
  $("drvSum").innerHTML = `
    <div class="drv-fut"><div class="eyebrow">${market} future${fAt}</div><div class="big">${F ? num(F.price, 2) : "-"}</div>
      <div class="drv-chg">${F ? (F.change == null ? `<span class="dim">${esc(F.note || "change unavailable")}</span>` : sg(F.change, 2) + ` pts · ${signed(F.pct, 2)}%`) : ""}</div></div>
    <div class="drv-kv"><span>Top ${T.names || 0} stocks' move${scrLive ? "" : ", last session"}</span>${sg(pts)} <em>pts of ${market}</em></div>
    <div class="drv-kv"><span>They make up</span><b>${num(T.weight, 1)}%</b> <em>of the ${market === "ES" ? "S&P 500" : "Nasdaq-100"}</em></div>
    ${ext ? `<div class="drv-kv"><span>${extLabel(scr.stocks)}</span>${sg(ext)} <em>pts</em></div>` : ""}
    <div class="drv-breadth" title="${up} up, ${dn} down"><i class="good" style="flex:${up}"></i><i class="bad" style="flex:${dn}"></i></div>
    <div class="drv-kv sm"><span>${up} up · ${dn} down</span>${top && top["pts_" + k] > 0 ? `<em>lifting most: <b>${esc(top.symbol)}</b> ${signed(top["pts_" + k], 1)}</em>` : ""}${bot && bot["pts_" + k] < 0 ? `<em>dragging most: <b>${esc(bot.symbol)}</b> ${signed(bot["pts_" + k], 1)}</em>` : ""}</div>`;
  // contribution bars, biggest push at the top
  const mx = Math.max(1e-9, ...by.map(r => Math.abs(r["pts_" + k])));
  $("drvBars").innerHTML = by.map(r => { const v = r["pts_" + k], w = (Math.abs(v) / mx * 50).toFixed(1);
    return `<div class="drv-bar" title="${esc(r.name)}: ${signed(r.pct, 2)}% × ${num(r["w_" + k], 2)}% weight"><span class="s">${esc(r.symbol)}</span>
      <span class="t"><i class="${v >= 0 ? "good" : "bad"}" style="${v >= 0 ? "left:50%" : "right:50%"};width:${w}%"></i></span><span class="v ${v >= 0 ? "good" : "bad"}">${signed(v, 1)}</span></div>`; }).join("");
  // earnings coming up among the drivers
  // reports still ahead (today or later, ET), plus last night's report until the session it moves opens
  const todayET = new Date().toLocaleDateString("en-CA", ET);
  const soon = scr.stocks.filter(r => r["w_" + k] && r.earnings && (r.earnings.date >= todayET || r.earn_move))
    .sort((a, b) => a.earnings.date.localeCompare(b.earnings.date)).slice(0, 8);
  $("drvEarn").innerHTML = soon.length ? soon.map(r => `<span class="drv-e${earnSoon(r.earnings) ? " hot" : ""}"${r.earn_move ? ` title="Options price ±${num(r.earn_move.pct, 1)}% through the ${esc(r.earn_move.expiry.slice(5))} expiry (at-the-money straddle)"` : ""}><b>${esc(r.symbol)}</b>${esc(earnTxt(r.earnings))}${r.earn_move ? `<i>±${num(r.earn_move.pct, 1)}% · ±${num(Math.abs(r["earn_pts_" + k] || 0), 0)} ${esc(market)} pts</i>` : ""}</span>`).join("")
    : earnReach(todayET).ok ? `<span class="expl">No driver reports through ${esc(ymdShort(scr.earnings_through))}.</span>`
    : `<span class="expl">Earnings dates unavailable: ${esc(earnReach(todayET).why)}.</span>`;
  // table
  const lastDay = scr.prices_asof ? new Date(scr.prices_asof).toLocaleDateString("en-US", {...ET, weekday: "short", month: "short", day: "numeric"}) : "last session";
  if($("drvBarsH")) $("drvBarsH").textContent = scrLive ? "Points contribution today" : `Points contribution, ${lastDay}`;
  $("drvHead").innerHTML = SCR_COLS.map(([c, t]) => `<th data-k="${c}" class="${scrSort === c ? "on" : ""}" aria-sort="${scrSort === c ? (scrDir > 0 ? "ascending" : "descending") : "none"}">${c === "pct" && !scrLive ? "Last session" : t}${scrSort === c ? (scrDir > 0 ? " ▲" : " ▼") : ""}</th>`).join("");
  [...$("drvHead").children].forEach(th => th.onclick = () => { const c = th.dataset.k;
    if(scrSort === c) scrDir = -scrDir; else { scrSort = c; scrDir = c === "symbol" ? 1 : -1; }
    store.set("gex.drvsort", scrSort); store.set("gex.drvdir", String(scrDir)); renderScreener(); });
  // the 15 biggest weights in this index open a chart when clicked; the rest link to TradingView
  const top15 = new Set(rows.slice().sort((a, b) => b["w_" + k] - a["w_" + k]).slice(0, 15).map(r => r.symbol));
  $("drvRows").innerHTML = rows.map(r => { const v = r["pts_" + k], cls = x => x > 0 ? "good" : x < 0 ? "bad" : "", ch = top15.has(r.symbol);
    const sym = ch ? `<span class="scr-sym">${esc(r.symbol)}</span>` : `<a class="scr-sym" href="https://www.tradingview.com/chart/?symbol=${encodeURIComponent(r.symbol.replace("-", "."))}" target="_blank" rel="noopener" title="Open ${esc(r.symbol)} on TradingView">${esc(r.symbol)}</a>`;
    // a price older than its limit (gexsys/freshness.py) is marked like one that could not refresh, with its age
    const old = r.time ? overAge(Date.parse(r.time), "stocks") : "", st = r.stale || !!old;
    const stT = r.stale ? "Could not refresh: last known price" : old ? `Price from ${tmET(Date.parse(r.time))} ET, ${old}` : "";
    return `<tr class="${ch ? "clk" : ""}${st ? " stale" : ""}"${ch ? ` data-sym="${esc(r.symbol)}" role="button" tabindex="0" title="${stT ? esc(stT) + " · " : ""}Click for ${esc(r.symbol)}'s chart"` : stT ? ` title="${esc(stT)}"` : ""}><td title="${esc(r.name)}">${sym}${ch ? '<svg class="scr-ic" viewBox="0 0 16 16" aria-hidden="true"><path d="M2 13h12M4 10l3-3 2 2 4-5"/></svg>' : ""}</td>
      <td>${spark(r.spark)}</td>
      <td class="m">${num(r.price, 2)}</td>
      <td class="m ${cls(r.pct)}">${signed(r.pct, 2)}%</td>
      <td class="m ${r.ext ? cls(r.ext.pct) : ""}"${r.ext ? ` title="${esc(extAt(r.ext))}"` : ` title="No pre-market or after-hours trade"`}>${r.ext ? `<span class="drv-tag">${r.ext.session === "pre" ? "PRE" : "AH"}</span>${signed(r.ext.pct, 2)}%` : "-"}</td>
      <td class="m">${num(r["w_" + k], 2)}%</td>
      <td class="m drv-imp ${cls(v)}">${v == null ? "-" : signed(v, 1)}</td>
      <td class="m${r.rel_volume >= 1.5 ? " hot" : ""}">${r.rel_volume == null ? "-" : num(r.rel_volume, 1) + "×"}</td>
      <td class="m${earnSoon(r.earnings) ? " hot" : ""}${r.earnings && r.earnings.date < todayET ? " c-ink3" : ""}">${earnCell(r, todayET)}</td></tr>`; }).join("");
  const when = tmET(Date.parse(scr.prices_asof || scr.fetched));
  const wd = scr.weights_asof ? new Date(scr.weights_asof).toLocaleDateString("en-US", {...ET, month: "short", day: "numeric"}) : "?";
  const scrOld = scr.prices_asof ? overAge(Date.parse(scr.prices_asof), "stocks") : "";
  const nOld = rows.filter(r => r.time && overAge(Date.parse(r.time), "stocks")).length;
  $("scrSub").textContent = `${rows.length} biggest ${market === "ES" ? "S&P 500" : "Nasdaq-100"} weights · newest price ${when} ET${scrOld ? ` (${scrOld})` : nOld ? ` (${nOld} older than ${ageLimit("stocks")} minutes, marked)` : ""}${scr.refreshing ? " (updating)" : ""} · weights ${wd} · click a stock for its chart`;
  [...$("drvRows").querySelectorAll("tr[data-sym]")].forEach(tr => tr.onclick = () => openStockChart(tr.dataset.sym));
}

// ---------- screener: a chart for each of the top 15 drivers, from the bars the screener already downloads
let scCharts = null, scSym = "", scRange = store.get("gex.scrange", "intraday"), scChart = null, scSeries = null, scPrev = null;
// unix seconds -> the same wall-clock time in New York, as the chart's (UTC) time, so the axis reads ET
function chartTimeET(t){
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", {...ET, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit"})
    .formatToParts(new Date(t * 1000)).map(x => [x.type, x.value]));
  return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute, +p.second) / 1000;
}
async function openStockChart(sym){
  scSym = sym; dlgShow("scChart", true); $("scMsg").hidden = false; $("scMsg").textContent = "…";
  let c = null;
  try {
    if(STATIC){ scCharts = scCharts || await (await fetchFresh("data/screener-charts.json")).json(); c = scCharts[sym]; }
    else c = await (await fetchFresh(`/api/screener/chart?symbol=${encodeURIComponent(sym)}`)).json();
  } catch(e){ if(sym === scSym) $("scMsg").textContent = offline(); return; }
  if(!(await needCharts())){ if(sym === scSym) $("scMsg").textContent = LC_FAIL; return; }
  if(sym !== scSym) return;                              // another stock was clicked while this one loaded
  if(!c || !c.symbol){ $("scMsg").textContent = "No chart data for this stock yet."; return; }
  renderStockChart(c);
}
function renderStockChart(c){
  const LC = window.LightweightCharts, k = market === "ES" ? "es" : "nq", r = ((scr && scr.stocks) || []).find(x => x.symbol === c.symbol) || {};
  $("scTitle").textContent = `${c.symbol} · ${c.name}`;
  $("scTv").href = `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(c.symbol.replace("-", "."))}`;
  const cls = x => x > 0 ? "good" : x < 0 ? "bad" : "";
  $("scInfo").innerHTML = `<b class="m">${num(r.price, 2)}</b><span class="m ${cls(r.pct)}">${r.pct == null ? "" : signed(r.pct, 2) + "%"}</span>`
    + (r.ext ? `<span class="m ${cls(r.ext.pct)}"><span class="drv-tag">${r.ext.session === "pre" ? "PRE" : "AH"}</span>${signed(r.ext.pct, 2)}%</span>` : "")
    + (r["w_" + k] ? `<span>${num(r["w_" + k], 2)}% of the ${market === "ES" ? "S&P 500" : "Nasdaq-100"}</span>` : "")
    + (r["pts_" + k] != null ? `<span class="m ${cls(r["pts_" + k])}">${signed(r["pts_" + k], 1)} ${market} pts</span>` : "")
    + (r.earnings ? `<span>earnings ${esc(earnTxt(r.earnings))}</span>` : "");
  $("scTf").innerHTML = [["intraday", "Last session · 5m"], ["daily", "3 months · daily"]].map(([v, t]) => `<button role="tab" aria-selected="${scRange === v}" data-k="${v}">${t}</button>`).join("");
  [...$("scTf").children].forEach(b => b.onclick = () => { scRange = b.dataset.k; store.set("gex.scrange", scRange); renderStockChart(c); });
  if(!LC){ $("scMsg").textContent = LC_FAIL; return; }
  const bars = (scRange === "daily" ? c.daily : c.intraday) || [];
  if(!bars.length){ $("scMsg").hidden = false; $("scMsg").textContent = scRange === "daily" ? "No daily bars yet." : "No bars today yet (they start with the pre-market)."; return; }
  $("scMsg").hidden = true;
  const tl = bars[bars.length - 1][0] * 1000;
  const tDay = new Date(tl).toLocaleDateString("en-US", {...ET, weekday: "short", month: "short", day: "numeric"});
  $("scInfo").insertAdjacentHTML("beforeend", `<span class="dim">as of ${esc(scRange === "daily" ? tDay : tDay + ", " + etTime(tl) + " ET")}</span>`);
  if(!scChart){
    // the bars carry New York wall-clock time as UTC (chartTimeET), so the labels read them in UTC, 12-hour
    const u12 = new Intl.DateTimeFormat("en-US", {timeZone: "UTC", hour: "numeric", minute: "2-digit"}),
      uDay = new Intl.DateTimeFormat("en-US", {timeZone: "UTC", weekday: "short", month: "short", day: "numeric"});
    scChart = LC.createChart($("scBox"), Object.assign({autoSize: true}, hmColors()));
    scChart.applyOptions({localization: {timeFormatter: t => uDay.format(new Date(t * 1000)) + (scRange === "daily" ? "" : ", " + u12.format(new Date(t * 1000)) + " ET")},
      timeScale: {tickMarkFormatter: (t, type) => type < 3 ? null : u12.format(new Date(t * 1000))}});   // deep-merged: hmColors keeps its timeScale
    scSeries = scChart.addCandlestickSeries({borderVisible: false, priceLineVisible: true});
    $("scBox").appendChild($("scMsg"));
  } else scChart.applyOptions(hmColors());
  const up = chUp(), dn = chDn(), ext = `rgba(${cssVar("--fg-rgb")},.35)`, [s0, s1] = c.session || [];
  scSeries.applyOptions({upColor: up, downColor: dn, wickUpColor: up, wickDownColor: dn});
  // pre-market and after-hours candles in grey, so the cash session stands out
  scSeries.setData(bars.map(([t, o, h, l, cl]) => {
    const out = scRange === "intraday" && s0 && s1 && (t < s0 || t >= s1);
    return Object.assign({time: scRange === "daily" ? chartTimeET(t) - chartTimeET(t) % 86400 : chartTimeET(t), open: o, high: h, low: l, close: cl}, out ? {color: ext, wickColor: ext} : {});
  }));
  if(scPrev){ scSeries.removePriceLine(scPrev); scPrev = null; }
  if(scRange === "intraday" && c.prev) scPrev = scSeries.createPriceLine({price: c.prev, color: lcVar("--ink3"), lineStyle: LC.LineStyle.Dashed, lineWidth: 1, title: "prev close"});
  scChart.timeScale().applyOptions({timeVisible: scRange === "intraday", secondsVisible: false});
  // dragging the price axis turns auto-fit off for good; every new stock or range starts fitted to its own prices
  scSeries.priceScale().applyOptions({autoScale: true});
  scChart.timeScale().fitContent();
  $("scFoot").textContent = scRange === "intraday" ? "5-minute candles in ET, Yahoo Finance (delayed). Gray candles: pre-market and after-hours. Dashed line: yesterday's close."
    : "Daily candles for the last 3 months, Yahoo Finance.";
}
function closeStockChart(){ dlgShow("scChart", false); }
$("scClose").onclick = closeStockChart;
$("scChart").onclick = e => { if(e.target === $("scChart")) closeStockChart(); };



// ---------- Levels page: today's plan and what changed since the session began
let planScr = null, planScrAt = 0;
function planEarnings(k){
  // drivers reporting before the next open, with the move their options price in (from the screener data)
  if(Date.now() - planScrAt > 5 * 60 * 1000){
    planScrAt = Date.now();
    fetchFresh(STATIC ? "data/screener.json" : "/api/screener").then(r => r.json()).then(d => { planScr = d; if(page === "levels" && data) renderPlan(curW()); }).catch(() => {});
  }
  return ((planScr && planScr.stocks) || []).filter(r => r["w_" + k] && r.earn_move && r.earnings)
    .sort((a, b) => Math.abs(b["earn_pts_" + k] || 0) - Math.abs(a["earn_pts_" + k] || 0)).slice(0, 4);
}
// ---------- level history (Levels page): each past session's levels from the last calculation before its 9:30 AM ET
// open, frozen by the track record, with how that day traded. Index levels are converted with today's basis, so
// they line up with a back-adjusted continuous chart (NQ1! / ES1!) the same way the indicator's past levels do
// Each session comes from the first record that froze a plan for it: on this PC the Tradier record (the levels this
// site showed), the public full-chain record, then the two estimates (smile, then OCC + VIX); the hosted site has the
// public record and the OCC estimate. Before 12 Dec 2026 only the public record was read, and it has no plan since 20 Nov
const LH_ORDER = ["tradier", "main", "smile", "occ"], LH_TAG = {tradier: "Tradier", smile: "estimate", occ: "estimate"};
const lhMerge = (recs, mk) => { const by = {}; for(const [src, r] of recs) for(const s of (r && r.sessions) || []) if(s.market === mk && !(by[s.session] && by[s.session].plan) && (s.plan || !by[s.session])) by[s.session] = Object.assign({}, s, {src}); const all = Object.values(by).sort((a, b) => b.session.localeCompare(a.session)), rows = all.filter(s => s.plan); return {rows, gaps: all.filter(s => !s.plan && s.status !== "pending" && (!rows.length || s.session >= rows[rows.length - 1].session))}; };
let lhAt = 0, lhRecs = {};
const lhGet = u => fetchFresh(u).then(r => r.ok ? r.json() : null).catch(() => null);
function loadLevelHistory(){
  if(trk && trk.sessions && Date.now() - lhAt < 10 * 60e3) return renderLevelHistory();
  lhAt = Date.now();
  const others = Promise.all([STATIC ? null : lhGet("/api/trackrecord-tradier"), STATIC ? null : lhGet("/api/trackrecord-smile"), lhGet(API.trackOcc)])
    .then(([tradier, smile, occ]) => { lhRecs = {tradier, smile, occ}; });
  Promise.all([fetchFresh(API.track).then(r => r.json()), others]).then(([d]) => { trk = d; renderLevelHistory(); if(page === "track") renderTrack(); if(page === "bias" || page === "briefings") render(); })
    .catch(() => { lhAt = 0; if(!trk || !trk.sessions) $("lhTable").innerHTML = `<div class="expl">Level history unavailable: the saved sessions did not load. It tries again with the next data refresh.</div>`; });
}
function renderLevelHistory(){
  const w = curW(), mp = w && w.result && w.result.mapped && w.result.mapped.mapping;
  if(!trk || !trk.sessions){ $("lhTable").innerHTML = `<div class="expl"><span class="skeleton sk-line">Loading the saved sessions</span></div>`; return; }
  const f = (mp && mp.factor) || 1, o = (mp && mp.offset) || 0, fut = p => p == null ? null : Math.round((p * f + o) * 4) / 4;
  const {rows: ss, gaps} = lhMerge(LH_ORDER.map(k => [k, k === "main" ? trk : lhRecs[k]]), market);
  const day = s => new Date(s + "T12:00:00Z").toLocaleDateString("en-US", {weekday: "short", month: "short", day: "numeric", timeZone: "UTC"});
  // the days no record saved a plan for: counted here, the dates on hover, the why in the "?" help
  $("lhSub").innerHTML = ss.length ? esc(`${market} · ${ss.length} session${ss.length === 1 ? "" : "s"}, ${sday(ss[ss.length - 1].session)} – ${sday(ss[0].session)}`)
    + (gaps.length ? ` · <span title="${esc(`No calculation from before the open was saved for ${gaps.map(s => day(s.session)).join(", ")}`)}">${gaps.length} not saved</span>` : "") : "";
  const tag = s => !LH_TAG[s.src] ? "" : ` <span class="trk-tag" title="${esc([(lhRecs[s.src] || {}).label, s.plan.rebuilt ? "rebuilt after the session from the responses saved before the open" : ""].filter(Boolean).join("; "))}">${LH_TAG[s.src]}</span>`;
  if(!ss.length){ $("lhTable").innerHTML = `<div>${stateHtml("empty", `No ${market} sessions saved yet`, "The 9:30 AM ET paste of each session is saved here once that session has opened.")}</div>`; $("lhChart").innerHTML = ""; return; }
  const wl = x => !x ? `<span class="dim">-</span>` : x.held ? `<span class="trk-tag good">held</span>` : x.closed_beyond ? `<span class="trk-tag bad">broke</span>` : `<span class="dim">not reached</span>`;
  const px = v => v == null ? "-" : num(fut(v), 2);
  $("lhTable").innerHTML = `<table class="trk-table"><tr><th>Session</th><th>Regime</th><th>Zero gamma</th><th>Call wall</th><th>Put wall</th><th>Abs gamma</th><th>±1σ band</th><th>Range</th><th>Close</th></tr>${ss.map(s => {
    const p = s.plan, oc = s.outcome, reg = (p.regime || "").toLowerCase(), col = p.regime === "POSITIVE" ? "var(--pos)" : p.regime === "NEGATIVE" ? "var(--neg)" : "var(--zg)";
    return `<tr><td>${esc(day(s.session))}${tag(s)}</td><td><span style="color:${col}">${esc(reg || "-")}</span></td><td class="m">${px(p.zg)}</td>
      <td class="m">${px(p.cw)} ${oc ? wl(oc.cw) : ""}</td><td class="m">${px(p.pw)} ${oc ? wl(oc.pw) : ""}</td><td class="m">${px(p.ag)}</td>
      <td class="m">${p.ref && p.em ? `${px(p.ref - p.em)} – ${px(p.ref + p.em)}` : "-"}</td>
      <td class="m">${oc ? `${px(oc.low)} – ${px(oc.high)}` : `<span class="dim">${esc(s.status === "pending" ? "waiting for the close" : s.status)}</span>`}</td>
      <td class="m">${oc ? px(oc.close) : "-"}</td></tr>`; }).join("")}</table>`;
  renderLevelHistoryChart(ss.slice(0, 20).reverse(), fut);
}
// oldest left: a column per session with its ±1σ band, the day's range and close, and dashes at its levels
function renderLevelHistoryChart(ss, fut){
  const svg = $("lhChart"), W = Math.max(280, $("lhWrap").clientWidth || 600), H = 230, pl = 8, pr = 64, pt = 10, pb = 26;
  const done = ss.filter(s => s.outcome);
  const ranges = done.flatMap(s => [s.outcome.low, s.outcome.high]).concat(ss.flatMap(s => [s.plan.ref - s.plan.em, s.plan.ref + s.plan.em]));
  if(!ranges.length){ svg.innerHTML = ""; return; }
  // the y range covers every day's range and band; a level far outside it (a wall 9% away) is left off
  let lo = Math.min(...ranges), hi = Math.max(...ranges); const padY = (hi - lo) * 0.06; lo -= padY; hi += padY;
  const bw = (W - pl - pr) / ss.length, x = i => pl + bw * (i + 0.5), y = v => pt + (hi - v) / (hi - lo) * (H - pt - pb);
  const inside = v => v != null && v >= lo && v <= hi;
  const ticks = [0, 1, 2, 3, 4].map(k => lo + (hi - lo) * k / 4);
  let g = ticks.map(t => `<line x1="${pl}" x2="${W - pr}" y1="${y(t)}" y2="${y(t)}" stroke="rgba(var(--fg-rgb),.06)"/><text x="${W - pr + 6}" y="${y(t) + 4}" fill="var(--ink4)" font-size="10.5" font-family="var(--mono)">${num(fut(t), 0)}</text>`).join("");
  ss.forEach((s, i) => {
    const p = s.plan, oc = s.outcome, cx = x(i), half = Math.max(3, Math.min(14, bw * 0.32));
    const tip = `${day0(s.session)} · ZG ${num(fut(p.zg), 0)} · CW ${num(fut(p.cw), 0)} · PW ${num(fut(p.pw), 0)}` + (oc ? ` · range ${num(fut(oc.low), 0)}-${num(fut(oc.high), 0)} · close ${num(fut(oc.close), 0)}` : "");
    g += `<g><title>${esc(tip)}</title><rect x="${cx - half - 3}" y="${y(p.ref + p.em)}" width="${2 * half + 6}" height="${Math.max(1, y(p.ref - p.em) - y(p.ref + p.em))}" fill="rgba(var(--fg-rgb),.07)"/>`;
    if(oc) g += `<line x1="${cx}" x2="${cx}" y1="${y(oc.high)}" y2="${y(oc.low)}" stroke="var(--ink3)" stroke-width="2"/><line x1="${cx - 4}" x2="${cx + 4}" y1="${y(oc.close)}" y2="${y(oc.close)}" stroke="var(--ink)" stroke-width="2"/>`;
    for(const [k, c] of [["cw", "var(--pos)"], ["pw", "var(--neg)"], ["zg", "var(--zg)"]])
      if(inside(p[k])) g += `<line x1="${cx - half}" x2="${cx + half}" y1="${y(p[k])}" y2="${y(p[k])}" stroke="${c}" stroke-width="2.5"${k === "zg" ? ` stroke-dasharray="3 2"` : ""}/>`;
    g += `<rect x="${cx - bw / 2}" y="${pt}" width="${bw}" height="${H - pt - pb}" fill="transparent"/></g>`;
    // counted back from the newest day, so it always has its date and the last two labels never touch (12/1012/11)
    if((ss.length - 1 - i) % Math.max(1, Math.ceil(ss.length / Math.max(2, Math.floor((W - pl - pr) / 70)))) === 0)
      g += `<text x="${Math.max(cx, pl + 16)}" y="${H - 8}" text-anchor="middle" fill="var(--ink4)" font-size="10.5" font-family="var(--mono)">${esc(new Date(s.session + "T12:00:00Z").toLocaleDateString("en-US", {month: "numeric", day: "numeric", timeZone: "UTC"}))}</text>`;
  });
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("width", W); svg.setAttribute("height", H);
  svg.innerHTML = g;
}
// ---------- the level map: where price sits among today's levels, on one price scale (the price ± 3.3 expected moves).
// Above zero gamma is shaded blue, below orange; the grey band is the day's ±1σ; the bars behind are gamma by price.
// A level beyond the scale is pinned to the edge with an arrow, so the scale never lies about distance.
const MAP_SPAN = 3.3;
function niceStep(raw){ const e = 10 ** Math.floor(Math.log10(raw)); return [1, 2, 2.5, 5, 10].map(m => m * e).find(x => x >= raw); }
const PROBE_HINT = "Point at the field for the gamma at any price; tap or click to measure from the price.";
// the tape's words: the distance from the price in points, percent and expected moves (σ), signed (+ = above)
const tapeText = (name, v, ref, d) => `${name ? name + " " : ""}${num(v)} is ${signed(v - ref, 0) || "0"} pts · ${signed((v - ref) / ref * 100, 2) || "0.00"}% · ${d ? (signed((v - ref) / d, 1) || "0.0") + "σ" : "σ unavailable"} from the price ${num(ref)}`;
// the total curve at a price, straight between its two nearest points; off its range: null (never extrapolated)
function fieldAt(curve, at){
  for(let i = 1; i < curve.length; i++){ const [p0, n0] = curve[i - 1], [p1, n1] = curve[i];
    if(at >= Math.min(p0, p1) && at <= Math.max(p0, p1)) return p1 === p0 ? n0 : n0 + (n1 - n0) * (at - p0) / (p1 - p0); }
  return null;
}
function renderLevelMap(w, L, X, ref){
  const box = $("lvMap"), lv = (w.result.session || {}).levels || {}, em = X.expected_move || {};
  const d = em.daily_points_fut ?? em.daily_points, a = em.anchor_fut ?? em.anchor ?? ref, p = v => v && typeof v === "object" ? v.price : v;
  if(ref == null || !d){ box.innerHTML = `<div class="expl">No map in this update: it needs the price and the day's expected move.</div>`; $("lvMapSub").textContent = ""; return; }
  const lines = [];
  for(const [k, v, c] of [["CW", p(L.call_wall), "pos"], ["C1", lv.C1, "pos"], ["Flip", lv.flip, "zg"], ["ZG", p(L.zero_gamma), "zg"], ["Ab1", lv.Ab1, "ag"], ["P1", lv.P1, "neg"], ["PW", p(L.put_wall), "neg"]]){
    if(v == null || !isFinite(v)) continue;
    const same = lines.find(l => Math.abs(l.v - v) < 0.01);          // the same price twice is one line with both names
    same ? same.k += " · " + k : lines.push({k, v, c});
  }
  const W = Math.max(300, Math.round(box.clientWidth) || 560), H = W < 420 ? 290 : 300, top = 14, bot = H - 14, xr = W < 420 ? 112 : 168, xe = W - 2;
  const lo = ref - MAP_SPAN * d, hi = ref + MAP_SPAN * d, y = v => bot - (v - lo) / (hi - lo) * (bot - top);
  const zg = p(L.zero_gamma), yz = zg == null ? null : Math.max(top, Math.min(bot, y(zg)));
  let g = yz == null ? "" : `<rect x="${xr}" y="${top}" width="${xe - xr}" height="${yz - top}" class="m-posz"/><rect x="${xr}" y="${yz}" width="${xe - xr}" height="${bot - yz}" class="m-negz"/>`;
  g += `<rect x="${xr}" y="${y(a + d)}" width="${xe - xr}" height="${y(a - d) - y(a + d)}" class="m-band"/>`;
  // The field (Meridian). On the meridian, the strike tone: the model's net gamma at each strike bin, deepest where the
  // walls are. Across it, the total curve: the model's net gamma if the price were at each level (result.profile, index
  // prices times the frozen basis the other levels use), right of the axis positive and left negative, so it crosses
  // the axis at zero gamma. The price is the bead on the meridian.
  const xm = Math.round(xr + (xe - xr) / 2), half = (xe - xr) * 0.42;
  const pr = X.profile, base = pr && (pr.base_fut ?? pr.base), step = pr && (pr.width_fut ?? pr.width);
  const bins = pr && pr.values && base != null && step && pr.max_abs ? pr.values.map((v, i) => [base + i * step, v / 99 * pr.max_abs, v]) : [];
  for(const [pv, , v] of bins){ if(!v || pv - step / 2 > hi || pv + step / 2 < lo) continue;
    const y0 = Math.max(top, y(pv + step / 2)), y1 = Math.min(bot, y(pv - step / 2));
    g += `<rect x="${xm - 7}" y="${y0.toFixed(1)}" width="14" height="${Math.max(0.5, y1 - y0).toFixed(1)}" fill-opacity="${(0.15 + 0.85 * Math.abs(v) / 99).toFixed(2)}" class="m-tone ${v < 0 ? "neg" : "pos"}"/>`; }
  const f = w.result.mapped && w.result.mapped.mapping ? w.result.mapped.mapping.factor : 1;
  const curve = (w.result.profile || []).map(q => [q.price * f, q.net]).filter(([pp, n]) => pp >= lo && pp <= hi && isFinite(n));
  const cmax = Math.max(0, ...curve.map(c => Math.abs(c[1])));
  g += `<line x1="${xm}" x2="${xm}" y1="${top}" y2="${bot}" class="m-axis"/><text x="${xm - 5}" y="${top - 3}" text-anchor="end" class="m-t">− gamma</text><text x="${xm + 5}" y="${top - 3}" class="m-t">+ gamma</text>`;
  if(curve.length > 1 && cmax > 0) g += `<path d="${curve.map(([pp, n], i) => `${i ? "L" : "M"}${(xm + n / cmax * half).toFixed(1)} ${y(pp).toFixed(1)}`).join("")}" class="m-curve"/>`;
  const tk = niceStep(MAP_SPAN * d / 3), ticks = [];
  for(let t = Math.ceil(lo / tk) * tk; t <= hi; t += tk){ g += `<line x1="${xr}" x2="${xe}" y1="${y(t)}" y2="${y(t)}" class="m-grid"/>`; ticks.push(t); }
  const pins = lines.map(l => ({...l, yy: Math.max(top + 6, Math.min(bot - 6, y(l.v))), off: l.v > hi ? "↑ " : l.v < lo ? "↓ " : ""}));
  pins.push({k: market, v: ref, px: true, yy: y(ref)});
  pins.sort((u, v) => u.yy - v.yy);
  pins.forEach((l, i) => { l.ly = i ? Math.max(l.yy, pins[i - 1].ly + 28) : l.yy; });   // labels never overlap
  const shift = Math.max(0, pins.at(-1).ly - (bot - 4)); pins.forEach(l => { l.ly -= shift; });
  for(const l of pins){
    if(l.px){ g += `<line x1="${xr}" x2="${xe}" y1="${l.yy}" y2="${l.yy}" class="m-px"/><circle cx="${xm}" cy="${l.yy}" r="6" class="m-bead"/><path d="M${xr - 10} ${l.ly} L${xr} ${l.yy}" class="m-lead px"/>
      <rect x="0" y="${l.ly - 11}" width="${xr - 10}" height="22" rx="5" class="m-pill"/><text x="8" y="${l.ly + 4}" class="m-pillt">${W < 420 ? "" : esc(market) + (w.result.mapped ? " eq. " : " ")}${num(ref)}</text>`; continue; }
    g += `<line x1="${xr}" x2="${xe}" y1="${l.yy}" y2="${l.yy}" class="m-lv ${l.c}${l.off ? " off" : ""}${l.k.startsWith("ZG") || l.k.startsWith("Flip") ? " dash" : ""}"/>
      <path d="M${xr - 10} ${l.ly} L${xr} ${l.yy}" class="m-lead ${l.c}"/>
      <text x="0" y="${l.ly - 2}" class="m-k ${l.c}">${l.off}${esc(l.k)} <tspan class="m-v">${num(l.v)}</tspan></text>
      <text x="0" y="${l.ly + 11}" class="m-d">${signed(l.v - ref, 0)} pts · ${signed((l.v - ref) / d, 1)}σ</text>`;
  }
  for(const t of ticks) g += `<text x="${xe - 4}" y="${y(t) - 3}" text-anchor="end" class="m-t">${num(t, 0)}</text>`;
  if(yz != null){ g += `<text x="${xr + 6}" y="${top + 12}" class="m-z pos">POSITIVE GAMMA</text><text x="${xr + 6}" y="${bot - 5}" class="m-z neg">NEGATIVE GAMMA</text>`; }
  // the same picture in words, for screen readers
  const here = fieldAt(curve, ref), deep = bins.filter(b => b[0] >= lo && b[0] <= hi).sort((u, v) => Math.abs(v[2]) - Math.abs(u[2]))[0];
  const words = `${market} ${num(ref)}. ${here == null ? "Total modeled gamma at the price: unavailable." : `Total modeled gamma at the price: ${money(here)} per 1% move.`} `
    + `${zg == null ? "The model found no zero-gamma crossing in its range." : `It crosses zero at ${num(zg)}.`} `
    + `${deep ? `Deepest strike tone: ${num(deep[0], 0)}, ${deep[1] < 0 ? "negative" : "positive"}.` : ""} `
    + lines.map(l => `${l.k} ${num(l.v)}, ${signed(l.v - ref, 0)} pts.`).join(" ");
  g += `<line x1="${xr}" x2="${xe}" y1="0" y2="0" class="m-probe-ln" visibility="hidden"/><g class="m-tape" visibility="hidden"></g>`;
  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(market)} price ${num(ref)} in the gamma field among today's levels">${g}</svg>
    <p class="vh">${esc(words)}</p>
    <div class="m-probe">${PROBE_HINT}</div><div class="m-tapeout" aria-live="polite"></div>
    <div class="legend"><span><i class="sw m-sw-band"></i>Day ±1σ ${num(a - d, 0)} – ${num(a + d, 0)}</span><span><i class="sw m-sw-tone"></i>Strike gamma</span><span><i class="sw m-sw-curve ln"></i>Total if price were there</span><span>↑ ↓ beyond ±${MAP_SPAN}σ</span></div>`;
  // the probe: point or tap anywhere on the field for the exact numbers at that price
  const svg = box.querySelector && box.querySelector("svg"), out = svg && box.querySelector(".m-probe"), ln = svg && svg.querySelector(".m-probe-ln");
  // the tape (from Signal): a tap or click measures from the price to a level (it snaps to one within 10 px) or to that
  // price, and stays drawn until the next tap
  const tape = svg && svg.querySelector(".m-tape"), xt = xm + 24;
  const at = yy => hi - (yy - top) / (bot - top) * (hi - lo);
  if(svg) svg.onpointermove = e => {
    const r = svg.getBoundingClientRect(), yy = (e.clientY - r.top) * H / r.height;
    if(yy < top || yy > bot){ ln.setAttribute("visibility", "hidden"); return; }
    const v = at(yy), b = bins.find(q => Math.abs(q[0] - v) <= step / 2), tot = fieldAt(curve, v);
    ln.setAttribute("y1", yy); ln.setAttribute("y2", yy); ln.setAttribute("visibility", "visible");
    out.textContent = `${num(v, 0)} · ${signed(v - ref, 0)} pts · strike gamma ${!b ? "none saved here" : b[2] ? "about " + money(b[1]) : "under 1% of the largest"} · total if price were here ${tot == null ? "unavailable" : money(tot)} (per 1% move)`;
  };
  if(svg) svg.onpointerdown = e => {
    const r = svg.getBoundingClientRect(), yy = (e.clientY - r.top) * H / r.height;
    if(yy < top || yy > bot) return;
    const near = lines.filter(l => l.v >= lo && l.v <= hi && Math.abs(y(l.v) - yy) <= 10).sort((u, v) => Math.abs(y(u.v) - yy) - Math.abs(y(v.v) - yy))[0];
    const v = near ? near.v : at(yy), y0 = y(ref), y1 = y(v);
    tape.innerHTML = `<line x1="${xt}" x2="${xt}" y1="${y0}" y2="${y1}"/><line x1="${xt - 5}" x2="${xt + 5}" y1="${y0}" y2="${y0}"/><line x1="${xt - 5}" x2="${xt + 5}" y1="${y1}" y2="${y1}"/>`;
    tape.setAttribute("visibility", "visible");
    box.querySelector(".m-tapeout").textContent = "Tape: " + tapeText(near ? near.k : "", v, ref, d);
    const was = oldDay(w.result.summary.asof);          // measured from an earlier session's price: said so, in the past tense
    if(was) box.querySelector(".m-tapeout").textContent = "Tape: " + tapeText(near ? near.k : "", v, ref, d).replace(" is ", " was ") + ` (the ${was} price)`;
  };
  $("lvMapSub").textContent = `${w.result.mapped ? market + " equiv. of " + w.source : w.source + " prices"} · ±${MAP_SPAN}σ around the price`;
}
// the two folded sections remember whether this viewer left them open; a chart drawn while folded is redrawn at its real width
const foldAuto = new Set();                                 // a fold opened by the page, not the viewer, is not remembered
for(const id of ["lvMore", "lvHist"]){
  const el = $(id); el.open = store.get("gex." + id, "0") === "1";
  el.addEventListener("toggle", () => { if(!foldAuto.delete(id)) store.set("gex." + id, el.open ? "1" : "0"); if(id === "lvHist" && el.open && data) loadLevelHistory(); });
}
const openFold = id => { if($(id).open) return; foldAuto.add(id); $(id).open = true; };     // toggle fires later, once
// ---------- Levels: density (Glance / Work / Study) and the order of the day
// Both are set once, at load, before anything is drawn, so nothing jumps. The phase comes from the market calendar the
// last visit saved (data.calendar, from marketcal); a first visit keeps the session order. The nav never changes.
const DENSITY = ["glance", "work", "study"];
function setDensity(d, save = true){
  if(!DENSITY.includes(d)) d = "work";
  if(save) store.set("gex.density", d);
  document.body.classList.remove(...DENSITY.map(x => "dens-" + x)); document.body.classList.add("dens-" + d);
  document.querySelectorAll("#density button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.d === d)));
  if(d === "study") ["lvMore", "lvHist"].forEach(openFold);
}
document.querySelectorAll("#density button").forEach(b => b.onclick = () => setDensity(b.dataset.d));
setDensity(EMBED ? "work" : store.get("gex.density", "work"), false);
const LV_LEAD = {"before the open": ["lvHead", "planRow"], "after the close": ["lvHead", "lvHist"], "no cash session today": ["lvHead", "lvHist"]};
const LV_PHASE = {"before the open": "Before the open: the plan leads", "cash session": "Cash session",
  "after the close": "After the close: how the levels held leads", "no cash session today": "No cash session today: how the levels held leads"};
let phaseBase = "";
function orderLevels(phase){
  const v = $("levelsView"), lead = LV_LEAD[phase] || [];
  [...lead].reverse().forEach(id => v.prepend($(id)));
  if(lead.includes("lvHist") && !document.body.classList.contains("dens-glance")) openFold("lvHist");
  $("phaseLab").textContent = phaseBase = LV_PHASE[phase] || "";
}
// today's session (or, with none today, the next one): an early close and the roll week, in words, from marketcal
function calNotes(d, cal){
  const sp = sessionPhase(d, cal), s = sp.session || sp.next, out = [];
  if(!s) return out;
  const t = new Date(s.close).toLocaleTimeString("en-US", {...ET, hour: "numeric", minute: "2-digit"});
  if(s.early) out.push(`${sp.session ? "Early close today" : "Next session closes early"}, ${t} ET`);
  if(s.roll_week) out.push("Futures roll week: levels use the frozen 9:30 AM basis");
  return out;
}
const cal0 = (() => { try { return JSON.parse(store.get("gex.cal", "null")); } catch(e){ return null; } })();
orderLevels(cal0 ? sessionPhase(new Date(), cal0).phase : null);        // a first visit: the usual order and no label
document.querySelectorAll("#tabs button").forEach(b => b.setAttribute("aria-selected", String(b.dataset.m === market)));   // the saved market, before data
// heights reserved and the order set: show the area. A first visit has no saved heights for the banner and the
// headline, so it waits for the first data draw (render) instead; the head script shows it after 1.5 s regardless
if(Object.keys(cardH).length) document.documentElement.classList.remove("booting");
const day0 = s => new Date(s + "T12:00:00Z").toLocaleDateString("en-US", {weekday: "short", month: "short", day: "numeric", timeZone: "UTC"});
// the one plan zone price is in. The flip decides the side first: when C1 sits below the flip (or P1 above it) the
// zones would overlap, and price can only be in one ("above C1" also needs price above the flip, "below P1" below it)
function planHere(ref, C1, P1, F){
  if(ref == null) return null;
  if(F == null) return C1 != null && ref >= C1 ? "above" : P1 != null && ref < P1 ? "below" : null;
  if(ref >= F) return C1 != null && C1 > F && ref < C1 ? "upper" : C1 != null ? "above" : null;
  return P1 != null && P1 < F && ref >= P1 ? "lower" : P1 != null ? "below" : null;
}
// the outer zones' edges: C1 and P1, or the flip when C1 sits below it (P1 above it), so no two zones overlap
const planEdges = (C1, P1, F) => [F == null || C1 > F ? C1 : F, F == null || P1 < F ? P1 : F];
// the three levels nearest above and below price (first expiry's C / P / Ab, zero gamma, the walls), in futures prices
function nearLevels(w, ref){
  const M = (w.result.mapped || w.result.summary), n = ((M.extras || {}).nearest || {}), rk = n.ranked || {};
  const pr = x => x == null ? null : typeof x === "number" ? x : x.price;
  const all = [["ZG", pr(M.zero_gamma)], ["CW", pr(M.call_wall)], ["PW", pr(M.put_wall)]];
  [["call", "C"], ["put", "P"], ["abs", "Ab"]].forEach(([k, c]) => (rk[k] || []).forEach((x, i) => all.push([c + (i + 1), pr(x)])));
  if(ref == null) return "";
  const lv = all.filter(([, p]) => p != null && isFinite(p));
  const up = lv.filter(([, p]) => p > ref).sort((a, b) => a[1] - b[1]).slice(0, 3).reverse(), dn = lv.filter(([, p]) => p <= ref).sort((a, b) => b[1] - a[1]).slice(0, 3);
  if(!up.length && !dn.length) return "";
  const row = ([nm, p]) => `<div><b class="${nm[0] === "C" || nm === "CW" ? "c-pos" : nm[0] === "P" ? "c-neg" : ""}">${esc(nm)}</b><span class="m">${num(p, 2)}</span><span class="m">${signed(p - ref, 0)} pts</span></div>`;
  return `<div class="plan-near"><span class="eyebrow">Levels near price${n.label ? " · " + esc(n.label) : ""}</span>${up.map(row).join("")}<div class="here"><b>Price</b><span class="m">${num(ref, 2)}</span><span></span></div>${dn.map(row).join("")}</div>`;
}
function renderPlan(w){
  const S = w && w.result && w.result.session;
  if(!S || !S.levels){ const why = !w || !w.result ? (w && w.health && w.health.last_error ? "the options source failed: see Data health" : "the first calculation has not finished")
      : w.result.summary && w.result.summary.status === "UNAVAILABLE" ? "the last calculation was unavailable: see Data health" : "this reading has no first-expiry levels";
    $("planCard").innerHTML = `<div class="eyebrow">Today's plan</div><div class="expl">No plan: no pre-open reading (${esc(why)}).</div>`; $("chgFeed").innerHTML = ""; return; }
  const lv = S.levels, s = w.result.summary, X = (w.result.mapped || s).extras || {}, em = X.expected_move || {};
  const ref = (w.result.mapped || {}).futures_equiv_of_ref ?? s.ref_price, k = market === "ES" ? "es" : "nq";
  const p = x => x == null ? "-" : num(x, 0), d = (em.daily_points_fut ?? em.daily_points), a = em.anchor_fut ?? em.anchor;
  const now = new Date(), phase = sessionPhase(now, data && data.calendar).phase;
  // where price sits, and what each side of it means
  const C1 = lv.C1, P1 = lv.P1, F = lv.flip ?? lv.ZG;
  // levels are numbered by strength, not price: only name a "next" level that lies beyond C1 / P1
  const C2 = lv.C2 != null && lv.C2 > C1 ? lv.C2 : null, P2 = lv.P2 != null && lv.P2 < P1 ? lv.P2 : null;
  const here = planHere(ref, C1, P1, F);
  const [hiE, loE] = planEdges(C1, P1, F);
  // the outer zones start at their edge (C1 or the flip): a "next" level must lie beyond that edge, not just beyond C1 / P1
  const C2o = C2 != null && C2 > hiE ? C2 : null, P2o = P2 != null && P2 < loE ? P2 : null;
  // the zones use the first expiry's flip; the Regime row counts every expiry, so the zones name their own scope
  const fl = lv.flip != null ? "the flip" : "zero gamma", g0 = lv.flip != null ? "0DTE " : "";
  const [hi, lo] = planEdges(C1, P1, F), top = hi === C1 ? `C1 ${p(C1)}` : `${fl} ${p(F)}`, bot = lo === P1 ? `P1 ${p(P1)}` : `${fl} ${p(F)}`;
  const rows = [
    C1 != null && [`Above ${top}`, "positive-gamma extension: rallies tend to slow" + (C2o != null ? `; next call level ${p(C2o)}` : ""), here === "above"],
    C1 != null && F != null && C1 > F && [`Between ${fl} ${p(F)} and C1 ${p(C1)}`, `positive ${g0}gamma: expect two-way trade and fades back toward the middle`, here === "upper"],
    P1 != null && F != null && P1 < F && [`Between P1 ${p(P1)} and ${fl} ${p(F)}`, `negative ${g0}gamma: moves can extend` + (P2 != null ? `; a break of P1 opens ${p(P2)}` : ""), here === "lower"],
    P1 != null && [`Below ${bot}`, "hedging adds to selling" + (P2o != null ? `; next put level ${p(P2o)}` : ""), here === "below"],
  ].filter(Boolean);
  const old = oldDay(s.asof), rs = sessionOf(Date.parse(s.asof), data && data.calendar);
  // a reading made after its session's close prices the next session's expirations: that session's plan, in preview
  // until the open freezes it (13 Dec 2026: Sunday's readings were titled "Plan for Fri, Dec 11, in review")
  // (before today's open, today's session is that next one: "Today's plan", as before)
  const nx0 = !old && rs && rs.close && Date.parse(s.asof) > Date.parse(rs.close)
    ? ((data.calendar.sessions || []).find(x => x.date > rs.date) || null) : null;
  const nx = nx0 && nx0.date !== etDay(now) ? nx0 : null;
  // the plan's own session: an earlier one, today's after its close (a review), the last one on a day without a session
  const review = !old && !nx && (phase === "after the close" || phase === "no cash session today");
  const day = old || (nx ? dayName(nx.date) : phase === "no cash session today" && rs ? dayName(rs.date) : now.toLocaleDateString("en-US", {...ET, weekday: "short", month: "short", day: "numeric"}));
  const title = old ? `Plan from ${old}` : nx ? `Plan for ${day}, preview` : phase === "no cash session today" ? `Plan for ${day}, in review` : review ? "Today's plan, in review" : "Today's plan";
  const evDay = nx ? nx.date : etDay(now);
  const usd = old ? [] : ((news && news.events) || []).filter(e => e.country === "USD" && (e.impact === "High" || e.impact === "Medium")
    && etDay(new Date(e.time)) === evDay && Date.parse(e.time) > Date.now() - 3600e3);
  const earn = planEarnings(k);
  const R = {POSITIVE: ["positive", "var(--pos)"], NEGATIVE: ["negative", "var(--neg)"]}[lv.regime] || ["balanced", "var(--zg)"];
  $("planCard").innerHTML = `<div class="head"><h2>${esc(title)}</h2><span class="sub">${old ? `${esc(market)} · <b class="c-warn">an earlier session</b>` : nx ? `${esc(market)} · from the latest reading, until the open freezes it` : `${esc(day)} · ${esc(market)} · ${esc(phase)}`}${esc(refAt(s.asof))}</span></div>
    <div class="plan-kv"><span>Regime</span><b style="color:${R[1]}">${R[0]} gamma</b><span>Price${refAt(s.ref_time)}</span><b class="m">${num(ref, 2)}</b>
      <span>${em.anchor_label ? "Day ±1σ from " + esc(em.anchor_label) : "Day range ±1σ"}</span><b class="m">${d && a ? p(a - d) + " – " + p(a + d) + (bandNote(em) ? " · " + bandNote(em) : "") : "-"}</b><span>Ab1 (magnet)</span><b class="m">${lv.Ab1 != null ? p(lv.Ab1) : s.backup ? "not in the backup" : "-"}</b></div>
    <div class="plan-sc">${rows.map(([when, what, here]) => `<div class="${here ? "here" : ""}"><b>${esc(when)}</b><span>${esc(what)}</span>${here ? `<em>price ${old || review ? "was" : "is"} here</em>` : ""}</div>`).join("")}</div>
    ${usd.length ? `<div class="plan-ev"><span class="eyebrow">Data today (ET)</span>${usd.map(e => `<span class="${e.impact === "High" ? "hi" : ""}">${esc(new Date(e.time).toLocaleTimeString("en-US", {...ET, hour: "numeric", minute: "2-digit"}))} ${esc(e.title)}</span>`).join("")}</div>` : ""}
    ${earn.length ? `<div class="plan-ev"><span class="eyebrow">Earnings ahead</span>${earn.map(r => `<span>${esc(r.symbol)} ${esc(earnTxt(r.earnings))}: ±${num(r.earn_move.pct, 1)}% ≈ ±${num(Math.abs(r["earn_pts_" + k]), 0)} ${esc(market)} pts</span>`).join("")}</div>` : ""}
    ${P1 != null && P1 > ref ? `<div class="expl">${old || review ? `P1 ${p(P1)} was above the price: the first expiry's most negative-gamma strike was above it.` : `P1 ${p(P1)} is above the price: the first expiry's most negative-gamma strike is now above it.`}</div>` : ""}${C1 != null && C1 < ref ? `<div class="expl">${old || review ? `C1 ${p(C1)} was below the price: the first expiry's most positive-gamma strike was below it.` : `C1 ${p(C1)} is below the price: the first expiry's most positive-gamma strike is now below it.`}</div>` : ""}
    ${nearLevels(w, ref)}
    <div class="expl">Levels and zones from the first expiry, the same as the indicator's C / P / Ab; the regime counts every expiry. A plan, not a prediction: news can override any level.</div>`;
  // the change feed
  const nm = {C1: "C1", C2: "C2", P1: "P1", P2: "P2", Ab1: "Ab1", flip: "0DTE flip", ZG: "Zero gamma", CW: "Call wall", PW: "Put wall", regime: "Regime"};
  const ch = S.changes || [];
  const at = x => tmET(Date.parse(x));
  const since = S.since ? `${tmET(Date.parse(S.since))} ET` : "the session start";
  $("chgFeed").innerHTML = (S.open ? `<div class="chg-open"><span class="eyebrow">At the 9:30 AM open</span>${["C1", "P1", "Ab1", "flip"].filter(x => S.open[x] != null).map(x => `<span>${nm[x]} <b class="m">${p(S.open[x])}</b></span>`).join("")}</div>` : "")
    + (ch.length ? ch.map(c => { const reg = c.what === "regime", dv = reg ? 0 : c.to - c.frm;
        return `<div class="chg-row"><span class="m t">${esc(at(c.t))}</span><b>${esc(nm[c.what] || c.what)}</b>
          <span class="m">${reg ? esc(String(c.frm).toLowerCase()) + " → " + esc(String(c.to).toLowerCase()) : p(c.frm) + " → " + p(c.to)}</span>
          ${reg ? "" : `<span class="m ${dv > 0 ? "good" : "bad"}">${signed(dv, 0)}</span>`}</div>`; }).join("")
      : `<div class="expl">No level has moved since ${esc(since)}.</div>`);
  $("chgSub").textContent = ch.length ? `${ch.length} change${ch.length === 1 ? "" : "s"} since ${since}` : "";
}

// ---------- Cockpit: one screen for the session. Every number is one the engine already computes, except the regime line
// (ckRegimeLine: its own test and an independent recount). Levels, σ and the plan come from the latest calculation; price
// is the newest delayed 1-minute futures candle (Yahoo), with its time.
const CK_TOUCH = 0.01, CK_MOVE = 0.25, CK_HZ = 15;   // the track record's first-touch rule (trackrecord/reactions.py TOUCH, MOVE) at 15 minutes
const CK_NEAR = 0.25, CK_FAR = 2;                   // a level within 0.25σ lifts, beyond 2σ dims
const CK_FRESH_S = 900;                             // a candle that closed over 15 minutes before a snapshot is too old to plot against it
// σ to zero gamma at each saved snapshot: (close of the last candle that had closed by the snapshot − that snapshot's ZG in
// futures) ÷ today's σ. candles [[open time s, o, h, l, c]], tfS their length; columns [{t, zg (index)}], only from..to
function ckRegimeLine(candles, columns, factor, offset, sigma, tfS, from, to){
  if(!(sigma > 0) || !candles.length) return [];
  const out = []; let i = -1;
  for(const c of [...columns].sort((a, b) => a.t - b.t)){
    if(c.zg == null || c.t < from || c.t > to) continue;
    while(i + 1 < candles.length && candles[i + 1][0] + tfS <= c.t) i++;
    if(i < 0 || c.t - (candles[i][0] + tfS) > CK_FRESH_S) continue;
    out.push([c.t, (candles[i][4] - colFut(c, "zg", factor, offset)) / sigma]);   // its own map
  }
  return out;
}
// the first touch of each level after the cash open, on 1-minute futures bars [[minute after the open, high, low, close]]
// (the rule of trackrecord/reactions.py react): a level above the open is tested from below, the first bar within 1% of σ
// touches it; 15 minutes later a close past it by a quarter of the 15-minute move (σ × √(15 / session minutes)) is a break,
// back by as much a bounce, else a stall. "pending" until that minute has a bar; not judged when it would run past the close.
function ckTouches(bars, open, levels, sigma, closeMin){
  const out = {}, tol = CK_TOUCH * sigma, th = CK_MOVE * sigma * Math.sqrt(CK_HZ / closeMin);
  if(!bars.length || !(sigma > 0)) return out;
  const lastM = bars[bars.length - 1][0];
  for(const [name, L] of levels){
    if(L == null || Math.abs(L - open) <= tol) continue;
    const side = L > open ? 1 : -1, k = bars.findIndex(b => side > 0 ? b[1] >= L - tol : b[2] <= L + tol);
    if(k < 0) continue;
    const t0 = bars[k][0], r = out[name] = {minute: t0, side, out: null, broke: null};
    if(t0 + CK_HZ >= closeMin) continue;
    if(lastM < t0 + CK_HZ){ r.out = "pending"; continue; }
    const prior = bars.filter(b => b[0] <= t0 + CK_HZ), through = (prior[prior.length - 1][3] - L) * side;
    r.out = through >= th ? "break" : through <= -th ? "bounce" : "stall";
    if(r.out === "break") r.broke = t0 + CK_HZ;
  }
  return out;
}
// the ladder: each level with its distance from price in points and σ and its state; levels at one price merge ("P1 · PW")
function ckLadder(levels, price, sigma, touches){
  const rows = [];
  for(const [name, p] of levels){
    if(p == null || !isFinite(p)) continue;
    const o = rows.find(r => Math.abs(r.p - p) < 0.5);
    if(o){ o.name += " · " + name; o.names.push(name); } else rows.push({name, names: [name], p});
  }
  for(const r of rows){
    r.pts = price == null ? null : r.p - price; r.sig = r.pts != null && sigma > 0 ? r.pts / sigma : null;
    const t = r.names.map(n => (touches || {})[n]).find(x => x && x.broke != null);
    r.broke = t ? t.broke : null;
    r.state = t ? "broken" : r.sig == null ? "" : Math.abs(r.sig) <= CK_NEAR ? "near" : Math.abs(r.sig) > CK_FAR ? "dim" : "";
  }
  return rows.sort((a, b) => b.p - a.p);
}
// which state the screen is in, from the market calendar only: before the open, the session, after the close, or a closed day
function ckPhase(nowMs, cal, asofIso){
  const ph = sessionPhase(new Date(nowMs), cal), old = oldDay(asofIso, nowMs), s = ph.session, at = x => tmET(Date.parse(x));
  if(ph.phase === "no cash session today") return {key: "closed", label: `Market closed today · next open ${ph.next ? dayName(ph.next.date) + " " + at(ph.next.open) + " ET" : "unavailable"}`, old, plan: "last"};
  if(!s) return {key: "unknown", label: "Session times unavailable", old, plan: "last"};
  if(ph.phase === "before the open") return {key: "pre", label: `Pre-open · the plan freezes at ${at(s.open)} ET`, old, plan: "pre", open: s.open, close: s.close, roll: s.roll_week};
  if(ph.phase === "cash session") return {key: "rth", label: `Cash session · until ${at(s.close)} ET`, old, plan: "frozen", open: s.open, close: s.close, roll: s.roll_week};
  return {key: "post", label: "After the close: today in review", old, plan: "frozen", open: s.open, close: s.close, roll: s.roll_week};
}
// a time on another New York day than today carries its day ("Fri 5:00 PM"; "Dec 4 5:00 PM" beyond six days): on a
// Sunday, Friday's last candle read as a bare "5:00 PM", later today (site sweep, 13 Dec 2026)
const tmET = ms => {
  const d = new Date(ms), t = d.toLocaleTimeString("en-US", {...ET, hour: "numeric", minute: "2-digit"});
  if(etDay(d) === etDay(new Date())) return t;
  const far = Math.abs(Date.now() - ms) > 6 * 864e5;
  return `${d.toLocaleDateString("en-US", far ? {...ET, month: "short", day: "numeric"} : {...ET, weekday: "short"})} ${t}`;
};
const ckSg = (x, d) => x == null || !isFinite(x) ? "-" : (x > 0 ? "+" : x < 0 ? "−" : "") + num(Math.abs(x), d);
let ckHm = null, ckView = null, ckLines = [], ckPulseT = null;          // ckView: ckHm, or ckHm as it stood at the replay time
const ckUrl = () => STATIC ? `data/heatmap-${market}-1m.json` : `/api/heatmap?market=${encodeURIComponent(market)}&tf=1m`;
const CKC = heatChart($("ckChart"), $("ckTip"), $("ckMsg"), {data: () => ckHm, span: () => "today", showLv: () => false, showVw: () => true, heat: () => false,   // a clean chart (owner, 9 Dec 2026)
  redraw: () => renderCockpit(), lens: (price, col) => ckLens(price), until: () => ckReplay});
async function loadCockpit(){
  if(data) renderCockpit();
  if(!(await needCharts())){ $("ckMsg").textContent = LC_FAIL; $("ckMsg").hidden = false; return; }
  const want = market;
  if(ckHm && ckHm._key !== want) ckReplay = null;   // a replay belongs to the market it was started on
  try { const got = await (await fetchFresh(ckUrl())).json(); if(want !== market) return; ckHm = got; ckHm._key = want; }
  catch(e){ $("ckMsg").textContent = "Chart unavailable: " + offline(); $("ckMsg").hidden = false; }
  if(want === market && data) renderCockpit();
}
// everything the cockpit shows, from the latest calculation and the 1-minute data: null fields are "unavailable"
function ckState(){
  const w = curW(), r = w && w.result, s = r && r.summary, M = r && (r.mapped || s), S = r && r.session;
  const em = M && (M.extras || {}).expected_move || {}, sigma = em.daily_points_fut ?? em.daily_points ?? null;
  const H = ckView || ckHm, c = H && H._key === market && H.candles.length ? H.candles[H.candles.length - 1] : null;
  // in a replay: every level of the newest snapshot this PC saved by then (/api/levels-at, with that snapshot's own
  // mapping and σ); the public site keeps only zero gamma and the walls for past times (the heatmap's columns)
  // (futures prices only: a snapshot saved without a futures mapping has index levels, which the chart can't show)
  // while a new minute's answer loads, an answer already had stays (no ladder collapsing to three levels at every step
  // of a drag: owner, 18 Dec 2026): the newest snapshot among them saved by the new minute, never a later one (ckRpHeld)
  const exact = ckReplay != null && ckRpLv && ckRpLv.t === ckReplay && ckRpLv.market === market;
  const held = ckReplay != null && !exact ? ckRpHeld(ckRpSeen, ckReplay, market, Date.now()) : null;
  if(held) ckRpLv = held;
  const rpHeld = !!held, rpOk = rpHeld || (exact && ckRpLv.levels && ckRpLv.space === "futures");
  const rpOld = rpOk ? ckRpOld(Date.parse(ckRpLv.asof), ckReplay * 1000) : "";
  const lv = rpOk ? {regime: ckRpLv.regime, ...ckRpLv.levels} : ckReplay != null && H ? ckSavedLevels(H.columns[H.columns.length - 1], H.factor, H.offset) : S && S.levels || {}, zg = lv.ZG ?? (ckReplay != null ? null : pickP(M && M.zero_gamma));
  const why = !w ? "no calculation for " + market : !r ? (w.health && w.health.last_error ? "the options source failed: see Data health" : "the first calculation has not finished")
    : s.status === "UNAVAILABLE" ? "the last calculation was unavailable: see Data health" : "";
  // the newest price there is: the 1-minute candle's close, or the quote tape's futures last when that is newer
  const q = quotes && (quotes.quotes || []).find(x => x.symbol === market + "=F" && !x.stale && x.price != null), qT = q ? Date.parse(q.time) : 0;
  const useQ = q && ckReplay == null && (!c || qT > (c[0] + 60) * 1000);
  return {w, s, M, S, lv, sigma: rpOk && ckRpLv.sigma != null ? ckRpLv.sigma : sigma, zg, why, rpOk, rpHeld, rpOld, price: useQ ? q.price : c ? c[4] : null, priceT: useQ ? qT : c ? (c[0] + 60) * 1000 : null, priceSrc: useQ ? "quote, delayed" : "1-minute candle, delayed",
    ph: ckPhase(Date.now(), data && data.calendar, s && s.asof)};
}
function ckLevels(lv){ return [["CW", lv.CW], ["C1", lv.C1], ["C2", lv.C2], ["ZG", lv.ZG], ["0DTE flip", lv.flip], ["Ab1", lv.Ab1], ["P1", lv.P1], ["P2", lv.P2], ["PW", lv.PW]]; }
function ckLens(price){
  const k = ckState(); if(k.sigma == null) return "";
  const rows = ckLadder(ckLevels(k.lv), price, k.sigma), n = rows.reduce((a, b) => Math.abs(b.pts) < Math.abs(a.pts) ? b : a, rows[0]);
  return n ? `<br><span class="c-ink3">σ lens · nearest ${esc(n.name)} ${ckSg(n.pts, 0)} pts (${ckSg(n.sig, 2)}σ) · σ ${num(k.sigma, 0)} as of ${esc(tmET(Date.parse(k.rpOk ? ckRpLv.asof : k.s.asof)))} ET</span>` : "";
}
// the replay's levels: fetched for the slider's minute (at most one request in flight per pause while dragging)
let ckRpLv = null, ckRpTimer = 0;
// the answers had, by market and minute, for CK_RP_KEEP_MS (a cloud capture pulled later can add a snapshot to a past
// minute); a minute seen again is shown at once, without a request
const ckRpSeen = new Map(), CK_RP_KEEP_MS = 10 * 60 * 1000, CK_RP_MAX = 600;
// the answer to show while minute t (unix s) loads: of those had for market mk, with futures levels, the newest snapshot
// saved by t (never a snapshot saved after t: no look-ahead); null when there is none
// a replay snapshot older, at the slider's minute, than the loosest limit any writer of levels has then (the cloud
// captures': every 15 minutes in the session; the answer does not say who saved it): "5 h 29 min old: over its
// 35-minute limit overnight", else "". The PC asleep or a pass that saved nothing leaves such a hole
function ckRpOld(asofMs, tMs, d = data){
  const F = d && d.freshness, lv = F && F.levels && (F.levels.cloud || F.levels.pc);
  return lv ? overAge(asofMs, "levels", tMs, {...d, freshness: {...F, levels: {pc: lv, hosted: lv}}}) : "";
}
function ckRpHeld(seen, t, mk, now){
  let best = null;
  for(const a of seen.values()){
    if(a.market !== mk || !a.levels || a.space !== "futures" || !a.asof || now - a.got > CK_RP_KEEP_MS) continue;
    const at = Date.parse(a.asof);
    if(at <= t * 1000 && (!best || at > Date.parse(best.asof))) best = a;
  }
  return best;
}
function ckRpWant(t){
  if(STATIC || t == null || (ckRpLv && ckRpLv.t === t && ckRpLv.market === market && !(ckRpLv.retry && Date.now() > ckRpLv.retry))) return;
  const mk = market, had = ckRpSeen.get(mk + "|" + t);
  if(had && Date.now() - had.got <= CK_RP_KEEP_MS){ ckRpLv = had; return; }
  clearTimeout(ckRpTimer);
  ckRpTimer = setTimeout(async () => {
    let got, failed = false;
    try { got = await (await fetch(`/api/levels-at?market=${encodeURIComponent(mk)}&t=${t}`)).json(); }
    catch(e){ got = {unavailable: offline()}; failed = true; }
    if(!got.levels && !got.unavailable){ got = {unavailable: got.error || "no answer from this PC"}; failed = true; }
    else if(got.levels && got.space !== "futures") got = {unavailable: "the snapshot saved by then has no futures mapping"};
    // a failure is shown, and asked again at a render 15 s later (an answer, even "unavailable", is kept for the minute)
    const a = {...got, t, market: mk, got: Date.now(), retry: failed ? Date.now() + 15000 : 0};
    if(!failed){ ckRpSeen.set(mk + "|" + t, a); if(ckRpSeen.size > CK_RP_MAX) ckRpSeen.delete(ckRpSeen.keys().next().value); }
    if(ckReplay !== t || market !== mk) return;
    ckRpLv = a;
    if(page === "cockpit") renderCockpit();
  }, ckDrag ? 150 : 0);
}
// replay: the 1-minute data as it stood at t (unix s): only candles that had closed and snapshots saved by then
function ckAt(hm, t, tfS = 60){
  return {...hm, candles: hm.candles.filter(c => c[0] + tfS <= t), columns: hm.columns.filter(c => c.t <= t),
    _key: hm._key, _cols: null, _times: null, _starts: null, _atlas: null, _atlasKey: null, _replay: t};
}
// the levels a past moment can show: only zero gamma and the walls are saved with each snapshot (in futures)
function ckSavedLevels(col, factor, offset){
  return col ? {ZG: colFut(col, "zg", factor, offset), CW: colFut(col, "cw", factor, offset), PW: colFut(col, "pw", factor, offset)} : {};
}
// the gauges, from the latest calculation's own totals (unit: $ of dealer gamma per 1% move)
function ckGauges(s, sz){
  const g = [];
  g.push({key: "sz", label: "σ to zero gamma", val: sz == null ? null : sz, text: sz == null ? "-" : (sz > 0 ? "+" : sz < 0 ? "−" : "") + num(Math.abs(sz), 2) + "σ",
    frac: sz == null ? 0 : Math.min(1, Math.abs(sz) / 3), tone: sz == null ? "" : sz >= 0 ? "pos" : "neg", note: sz == null ? "unavailable: no price" : "of ±3σ"});
  const pc = s.call_total > 0 && s.put_total != null ? Math.abs(s.put_total) / s.call_total : null;
  g.push({key: "pc", label: "Put / call gamma", text: pc == null ? "-" : num(pc, 2), frac: pc == null ? 0 : Math.min(1, pc / 2), tone: pc == null ? "" : pc > 1 ? "neg" : "pos",
    note: pc == null ? "unavailable" : pc > 1 ? "put gamma larger · all expiries" : "call gamma larger · all expiries"});
  const b = s.by_dte_bucket || {}, k0 = Object.keys(b)[0], sh = k0 && s.gross > 0 ? Math.abs(b[k0].abs) / s.gross : null;
  g.push({key: "near", label: (k0 || "Nearest") + " share", text: sh == null ? "-" : num(sh * 100, 1) + "%", frac: sh || 0, tone: "zg",
    note: sh == null ? "unavailable" : "of gross gamma, nearest expiry bucket"});
  const hf = s.net != null && s.gross > 0 ? Math.abs(s.net) / s.gross : null;
  g.push({key: "hedge", label: "Hedging per 1% move", text: s.net == null ? "-" : money(s.net), frac: hf || 0, tone: s.net == null ? "" : s.net >= 0 ? "pos" : "neg",
    note: s.net == null ? "unavailable" : s.net >= 0 ? "net: modeled dealers long gamma" : "net: modeled dealers short gamma"});
  return g;
}
function ckGaugeHtml(g, asof){
  return `<div class="ck-g"><span class="eyebrow">${esc(g.label)}</span><div class="ck-gv"><svg class="ck-arc" viewBox="0 0 64 36" aria-hidden="true">
    <path d="M4 32a28 28 0 0 1 56 0" class="trk" pathLength="100"/><path d="M4 32a28 28 0 0 1 56 0" class="fil ${g.tone}" pathLength="100" stroke-dasharray="${(g.frac * 100).toFixed(0)} 100"/></svg>
    <b class="ck-gn">${esc(g.text)}</b></div><span class="ck-tag">${esc(g.note)} · as of ${esc(asof)} ET</span></div>`;
}
let vixCk = null, vixCkAsked = false;
function ckVixGauge(){                                   // the hosted site only: data/vix-spx.json (owner, 8 Dec 2026)
  if(!STATIC) return "";
  if(!vixCkAsked){ vixCkAsked = true; fetchFresh(API.vixspx).then(r => r.json()).then(j => { vixCk = j; if(page === "cockpit") renderCockpit(); }).catch(() => { vixCk = {unavailable: offline()}; }); }
  const st = vixCk && vixCk.stats;
  if(!st) return `<div class="ck-g"><span class="eyebrow">VIX, 5-year percentile</span><span class="ck-tag">${vixCk && vixCk.unavailable ? "unavailable: " + esc(vixCk.unavailable) : "loading"}</span></div>`;
  return ckGaugeHtml({label: "VIX, 5-year percentile", text: num(st.vix_pct, 1) + "th", frac: st.vix_pct / 100, tone: st.vix_pct >= 50 ? "neg" : "pos",
    note: `VIX ${num(st.vix_last, 2)} · n ${vixCk.n} days`}, dayName(st.vix_last_date));
}
// the session ribbon: events, first touches and zero-gamma crossings from the session start to now; drag to replay
let ckReplay = null, ckMode = "", ckRpEnd = null;
// where the ribbon and the replay slider end (unix s): now while the futures trade; while they are shut (CLOSED or
// HOLIDAY, marketcal's states) the newest 1-minute bar's end, so the range stops growing after the halt. Over a weekend
// it grew to "now", and the thumb of a replay crept left (owner, 19 Dec 2026)
function ckRibEnd(nowS, state, lastBarS){
  return (state === "CLOSED" || state === "HOLIDAY") && lastBarS != null ? Math.min(nowS, lastBarS + 60) : nowS;
}
function ckRibbon(from, to, now, events, touches, openIso, line){       // to: the cash close when it is ahead, so coming releases show
  if(from == null || !(to > from)) return `<div class="expl">Ribbon unavailable: no session start in the loaded candles.</div>`;
  const W = 1000, X = t => ((t - from) / (to - from) * W).toFixed(1), o = openIso ? Date.parse(openIso) / 1000 : null;
  const ev = events.filter(e => { const t = Date.parse(e.time) / 1000; return t >= from && t <= to; });
  const tc = Object.entries(touches).filter(() => o != null).map(([n, r]) => [n, o + r.minute * 60, r.out]);
  const fl = line.filter((x, i) => i && Math.sign(x[1]) !== Math.sign(line[i - 1][1]) && x[1] !== 0);
  const mk = (t, cls, label) => `<g class="ck-mk ${cls}" data-t="${t}" tabindex="0" role="button" aria-label="${esc(label)}"><title>${esc(label)}</title><line x1="${X(t)}" x2="${X(t)}" y1="4" y2="30"/><circle cx="${X(t)}" cy="${cls === "ev" ? 8 : cls === "rg" ? 26 : 17}" r="4"/></g>`;
  return `<svg class="ck-rib" viewBox="0 0 ${W} 34" preserveAspectRatio="none" role="group" aria-label="Session ribbon"><rect x="0" y="15" width="${W}" height="4" rx="2" class="bed"/>
    ${o != null && o > from && o < to ? `<line x1="${X(o)}" x2="${X(o)}" y1="0" y2="34" class="open"/>` : ""}
    ${now < to ? `<rect x="${X(now)}" y="15" width="${(W - X(now)).toFixed(1)}" height="4" class="ahead"/><line x1="${X(now)}" x2="${X(now)}" y1="2" y2="32" class="now"/>` : ""}
    ${ev.map(e => mk(Date.parse(e.time) / 1000, "ev", `${tmET(Date.parse(e.time))} ET ${e.title}`)).join("")}
    ${tc.map(([n, t, out]) => mk(t, "tc " + (out || ""), `${tmET(t * 1000)} ET first touch of ${n}${out ? ": " + out : ""}`)).join("")}
    ${fl.map(x => mk(x[0], "rg", `${tmET(x[0] * 1000)} ET price crossed zero gamma (${x[1] > 0 ? "above" : "below"})`)).join("")}</svg>
    <div class="ck-rib-ctl"><input type="range" id="ckRp" min="${from}" max="${Math.floor(now)}" step="60" value="${ckReplay ?? Math.floor(now)}" aria-label="Replay the session: drag to a time; arrow keys step a minute, Shift 15 minutes">
      <span class="ck-rpt" id="ckRpT">${ckReplay == null ? "" : esc(tmET(ckReplay * 1000)) + " ET"}</span><button class="btn ghost${ckReplay == null ? " ck-off" : ""}" id="ckLive">Back to live</button>
      <span class="ck-tag">${ev.length} high-impact release${ev.length === 1 ? "" : "s"} · ${tc.length} first touch${tc.length === 1 ? "" : "es"} (delayed 1-minute bars) · ${fl.length} zero-gamma crossing${fl.length === 1 ? "" : "s"}</span></div>`;
}
let ckRpRaf = 0;
function ckWire(){
  document.querySelectorAll(".ck-mk").forEach(g => g.onclick = () => { const t = Number(g.dataset.t), ch = CKC.chart; if(ch) ch.timeScale().setVisibleRange({from: t - 3600, to: t + 3600}); });
  // the slider is kept while in use (renderCockpit skips rebuilding the ribbon): rebuilt under the pointer, it dropped
  // the drag after one step, so it only jumped on click (owner, 11 Dec 2026). One render per frame while dragging.
  const rp = $("ckRp"); if(rp){
    // while dragging only the thumb and its time label move; the full redraw waits for a pause or the release, so
    // the drag stays smooth (a whole Cockpit render per step made it stutter: owner, 11 Dec 2026)
    // each frame of a drag re-renders the cards and moves the chart's curtain (no chart rebuild, no zoom change)
    const full = () => { cancelAnimationFrame(ckRpRaf); ckRpRaf = 0; ckDrag = false; if(ckReplay == null) CKC.reset(); renderCockpit(); };
    rp.oninput = () => { ckReplay = Number(rp.value) >= Number(rp.max) - 60 ? null : Number(rp.value);
      // the button keeps its space: showing or hiding it resized the slider under the pointer at the live end
      const lv = $("ckLive"); if(lv) lv.classList.toggle("ck-off", ckReplay == null);
      const tl = $("ckRpT"); if(tl) tl.textContent = ckReplay == null ? "" : tmET(ckReplay * 1000) + " ET";
      $("ckTip").classList.remove("on");
      if(!ckRpRaf) ckRpRaf = requestAnimationFrame(() => { ckRpRaf = 0; ckDrag = true; renderCockpit(); ckDrag = false; }); };
    rp.onchange = full;
    rp.onblur = () => renderCockpit();
    // ← → step a minute (the slider's own step); Shift steps 15 minutes; End is live
    rp.onkeydown = e => { if(!e.shiftKey || (e.key !== "ArrowLeft" && e.key !== "ArrowRight")) return;
      e.preventDefault(); rp.value = Math.max(+rp.min, Math.min(+rp.max, +rp.value + (e.key === "ArrowRight" ? 900 : -900))); rp.oninput(); full(); };
  }
  const lv = $("ckLive"); if(lv) lv.onclick = () => { ckReplay = null; CKC.reset(); renderCockpit(); };   // back to the latest candles
}
// what changed since the session start, newest first (the engine's session.changes)
function ckChanges(S){
  const nm = {C1: "C1", C2: "C2", P1: "P1", P2: "P2", Ab1: "Ab1", flip: "0DTE flip", ZG: "Zero gamma", CW: "Call wall", PW: "Put wall", regime: "Regime"};
  const ch = [...(S && S.changes || [])].sort((a, b) => Date.parse(b.t) - Date.parse(a.t)), p = x => num(x, 0);
  return ch.length ? ch.map(c => { const reg = c.what === "regime", dv = reg ? 0 : c.to - c.frm;
    return `<div class="ck-chg"><span class="m">${esc(tmET(Date.parse(c.t)))}</span><b>${esc(nm[c.what] || c.what)}</b><span class="m">${reg ? esc(String(c.frm).toLowerCase()) + " → " + esc(String(c.to).toLowerCase()) : p(c.frm) + " → " + p(c.to)}</span>${reg ? "<span></span>" : `<span class="m ${dv > 0 ? "good" : "bad"}">${signed(dv, 0)}</span>`}</div>`; }).join("")
    : `<div class="expl">No level has moved since the session start.</div>`;
}
function ckSetMode(m){
  ckMode = ckMode === m ? "" : m;
  if(ckMode === "mc" && innerWidth < 1366){ ckMode = ""; toast("Mission control needs a window 1366 px or wider"); }
  const v = $("cockpitView"); v.classList.toggle("ck-focus", ckMode === "focus"); v.classList.toggle("ck-mc", ckMode === "mc");
  if(page !== "cockpit") setPage("cockpit"); else renderCockpit();
}
// mission control: NQ and ES side by side, each with its regime, σ to zero gamma and the nearest levels
function ckMission(){
  return ["NQ", "ES"].map(m => {
    const w = data && (data.workers.find(x => x.market === m && x.result)), r = w && w.result;
    if(!r) return `<div class="ck-mcm"><h2>${m}</h2><div class="expl">Unavailable: no calculation for ${m}.</div></div>`;
    const M = r.mapped || r.summary, em = (M.extras || {}).expected_move || {}, sg = em.daily_points_fut ?? em.daily_points, lv = r.session && r.session.levels || {};
    const q = quotes && (quotes.quotes || []).find(x => x.symbol === m + "=F" && !x.stale && x.price != null), px = q ? q.price : M.futures_equiv_of_ref ?? M.ref_price;
    const rows = ckLadder(ckLevels(lv), px, sg, {}).sort((a, b) => Math.abs(a.pts) - Math.abs(b.pts)).slice(0, 5).sort((a, b) => b.p - a.p);
    const sz = lv.ZG != null && sg ? (px - lv.ZG) / sg : null;
    return `<div class="ck-mcm"><h2>${m} <span class="ck-tag">${q ? `quote, delayed · ${esc(tmET(Date.parse(q.time)))} ET` : "reference price"}</span></h2>
      <div class="ck-mcn"><b class="ck-big">${num(px, 2)}</b><b class="ck-big ${(lv.regime || M.regime) === "NEGATIVE" ? "neg" : "pos"}">${(lv.regime || M.regime) === "NEGATIVE" ? "−γ" : "+γ"} ${sz == null ? "" : ckSg(sz, 2) + "σ"}</b></div>
      ${rows.map(x => `<div class="ck-row ${x.state}"><span class="ck-n">${esc(x.name)}</span><span class="ck-d">${ckSg(x.pts, 0)} pts · ${ckSg(x.sig, 2)}σ</span><b class="ck-p">${num(x.p, 0)}</b></div>`).join("")}
      <span class="ck-tag">levels as of ${esc(tmET(Date.parse(r.summary.asof)))} ET</span></div>`;
  }).join("");
}

// the charm clock (gexsys/clock.py): one column per later time today; prices in this market's units (mapped)
function ckClock(c, replay){
  if(replay) return `<div class="expl">The clock shows the latest calculation; it is not saved for past times.</div>`;
  if(!c) return `<div class="expl">Unavailable: this calculation has no clock yet (the engine computes it from the next snapshot after a restart).</div>`;
  if(c.status !== "ok") return `<div class="expl">Unavailable: ${esc(c.reason || "no clock")}.</div>`;
  const H = c.horizons, pct = x => { if(x == null) return "-"; const r = Math.round(x * 100); return (r > 0 ? "+" : r < 0 ? "−" : "") + Math.abs(r) + "%"; };   // never "−0%"
  // levels on the same strike have the same strength change: one row per strike, its names joined
  const byK = {}; Object.keys(c.levels_at || {}).filter(n => H.some(h => h.levels[n] != null)).forEach(n => (byK[c.levels_at[n]] = byK[c.levels_at[n]] || []).push(n));
  const names = Object.entries(byK).sort((x, y) => y[0] - x[0]).map(([, ns]) => ns);
  const row = (lab, f, cls = "") => `<tr class="${cls}"><th>${lab}</th>${H.map(h => `<td>${f(h)}</td>`).join("")}</tr>`;
  return `<div class="ck-clkw"><table class="ck-clkt"><thead><tr><th>${esc(tmET(Date.parse(c.asof)))} ET →</th>${H.map(h => `<th>${esc(tmET(Date.parse(h.t)))}</th>`).join("")}</tr></thead><tbody>`
    + row("Zero gamma", h => num(h.zero_gamma, 0), "lead")
    + row("Call wall", h => num(h.call_wall, 0)) + row("Put wall", h => num(h.put_wall, 0))
    + names.map(ns => row(`${esc(ns.join(" · "))} <i>${num(c.levels_at[ns[0]], 0)}</i>`, h => { const v = h.levels[ns[0]]; return `<span class="${v > 0.05 ? "pos" : v < -0.05 ? "neg" : ""}">${pct(v)}</span>`; })).join("")
    // the hedge flow, + = demand (dealers' purchases): the engine's number is their delta change, the opposite sign, so
    // the clock read -$88M in red beside a positive charm flow on Levels and Bias for the same hour (sweep, 14 Dec 2026)
    + row(`<span title="Modeled dealers' hedge flow from time decay alone: + is demand (their purchases), − is supply (their sales)">Charm flow / h</span>`, h => { const f = h.flow_per_hour == null ? null : -h.flow_per_hour; return `<span class="${f >= 0 ? "pos" : "neg"}">${money(f)}</span>`; })
    + `</tbody></table></div><div class="ck-clkf">${c.pin_candidate != null ? `Pin candidate <b>${num(c.pin_candidate, 0)}</b> · ` : ""}as of ${esc(tmET(Date.parse(c.asof)))} ET · ${H[0].contracts.toLocaleString()} contracts at the first time</div>`;
}

// the level bands (gexsys/bands.py): the 80% range of each level when open interest, IV and the ETF ratio move
const CK_BAND_KEY = {"0DTE flip": "flip"}, CK_GROUP = {oi: "OI", iv: "IV", ratio: "ETF ratio"};
function ckBandsOf(k){
  const w = curW(), b = w && w.result && w.result.bands;
  return b && b.status === "ok" && b.units === "futures" && k.s && b.chain === k.s.chain ? b : null;
}
function ckBandFor(bands, r){
  if(!bands) return null;
  for(const n of r.names){ const v = bands.levels[CK_BAND_KEY[n] || n]; if(v) return v; }
  return null;
}
function ckBandLine(bands, r, sigma){
  const v = ckBandFor(bands, r);
  if(!v) return "";
  const wide = sigma > 0 && v.p90 - v.p10 > 0.5 * sigma, by = Object.entries(v.width_by_group || {});
  const tip = `80% band from ${bands.draws} draws (model) · as of ${tmET(Date.parse(bands.asof))} ET · width when only one input moves: `
    + (by.length ? by.map(([g, x]) => `${CK_GROUP[g] || g} ${num(x, 0)} pts`).join(", ") : "none")
    + Object.entries(bands.groups || {}).filter(([, g]) => !g.on).map(([n, g]) => ` · ${CK_GROUP[n] || n} not drawn: ${g.why}`).join("");
  const nc = v.no_crossing ? ` · no crossing in ${Math.round(v.no_crossing * 100)}% of draws` : "";
  return `<span class="ck-bd${wide ? " wide" : ""}" title="${esc(tip)}">band ${num(v.p10, 0)}–${num(v.p90, 0)}${v.most ? ` · most: ${esc(CK_GROUP[v.most] || v.most)}` : ""}${nc}</span>`;
}
// the chart keeps its clean look: each band is a translucent stripe at the pane's right edge, not more lines
class BandStripe {
  constructor(){ this.bands = []; this._view = {zOrder: () => "top", renderer: () => ({draw: t => this.draw(t)})}; }
  attached(p){ this.series = p.series; this.requestUpdate = p.requestUpdate; }
  detached(){ this.series = null; }
  updateAllViews(){}
  paneViews(){ return [this._view]; }
  draw(target){
    if(!this.series || !this.bands.length) return;
    target.useBitmapCoordinateSpace(sc => {
      const ctx = sc.context, hr = sc.horizontalPixelRatio, vr = sc.verticalPixelRatio, W = sc.bitmapSize.width;
      for(const b of this.bands){
        const y1 = this.series.priceToCoordinate(b.hi), y2 = this.series.priceToCoordinate(b.lo);
        if(y1 == null || y2 == null) continue;
        ctx.fillStyle = b.color; ctx.globalAlpha = .35;
        ctx.fillRect(W - 7 * hr, Math.round(y1 * vr), 5 * hr, Math.max(1, Math.round((y2 - y1) * vr)));
      }
      ctx.globalAlpha = 1;
    });
  }
}
let ckStripe = null;
function ckBandStripe(bands, rows){
  const se = CKC.series;
  if(!se) return;
  if(!ckStripe || ckStripe.series !== se){ ckStripe = new BandStripe(); se.attachPrimitive(ckStripe); }
  ckStripe.bands = (bands ? rows : []).map(r => { const v = ckBandFor(bands, r);
    return v && {lo: v.p10, hi: v.p90, color: cssVar(r.names.some(n => /^(C|CW)/.test(n)) ? "--pos" : r.names.some(n => /^(P|PW)/.test(n)) ? "--neg" : "--zg")}; }).filter(Boolean);
  if(ckStripe.requestUpdate) ckStripe.requestUpdate();
}

// the replay curtain: covers the chart right of the replay time, with a line at that time
class ReplayCurtain {
  constructor(){ this.t = null; this._view = {zOrder: () => "top", renderer: () => ({draw: x => this.draw(x)})}; }
  attached(p){ this.chart = p.chart; this.series = p.series; this.requestUpdate = p.requestUpdate; }
  detached(){ this.series = null; }
  updateAllViews(){}
  paneViews(){ return [this._view]; }
  draw(target){
    const hm = ckHm;
    if(this.t == null || !this.chart || !hm || !hm._times || !hm._times.length) return;
    const ts = this.chart.timeScale(), xb = ts.logicalToCoordinate(ckBarAt(this.t));   // whole bars only: half-bar positions read 0
    const x = xb == null ? null : xb - (ts.options().barSpacing || 6) / 2;
    if(x == null) return;
    target.useBitmapCoordinateSpace(sc => {
      const ctx = sc.context, hr = sc.horizontalPixelRatio, W = sc.bitmapSize.width, H = sc.bitmapSize.height, X = Math.max(0, Math.round(x * hr));
      if(X >= W) return;
      ctx.fillStyle = chBg(); ctx.globalAlpha = 1; ctx.fillRect(X, 0, W - X, H);      // opaque: no candle after it shows
      ctx.globalAlpha = 1; ctx.fillStyle = lcVar("--zg"); ctx.fillRect(X, 0, Math.max(1, Math.round(hr)), H);
    });
  }
}
let ckCurtain = null, ckDrag = false;
// the price range of the bars closed by the replay time t that are in view: the axis never scales to a later bar
function ckRange(t){
  const ts = CKC.chart && CKC.chart.timeScale(), r = ts && ts.getVisibleRange();
  let lo = Infinity, hi = -Infinity;
  for(const c of (ckHm && ckHm.candles) || []){
    if(c[0] + 60 > t) break;
    if(r && (c[0] < r.from || c[0] > r.to)) continue;
    if(c[3] < lo) lo = c[3]; if(c[2] > hi) hi = c[2];
  }
  return hi >= lo ? {priceRange: {minValue: lo, maxValue: hi}} : null;
}
function ckBarAt(t){                                   // the first bar that ends after time t
  const T = ckHm._times; let lo = 0, hi = T.length;
  while(lo < hi){ const m = (lo + hi) >> 1; if(T[m] + 60 <= t) lo = m + 1; else hi = m; }
  return lo;
}
function ckCurtainAt(t){
  const se = CKC.series;
  if(!se) return;
  if(!ckCurtain || ckCurtain.series !== se){ ckCurtain = new ReplayCurtain(); se.attachPrimitive(ckCurtain); }
  ckCurtain.t = t;
  // keep the replay time in view: a time left of the chart's window scrolls it, the zoom stays
  const ts = CKC.chart && CKC.chart.timeScale(), r = ts && ts.getVisibleLogicalRange();
  if(t != null && r && ckHm && ckHm._times && ckHm._times.length){
    const i = ckBarAt(t), w = r.to - r.from;
    if(i < r.from + w * 0.1 || i > r.to - w * 0.1) ts.setVisibleLogicalRange({from: i - w * 0.7, to: i + w * 0.3});
  }
  if(ckCurtain.requestUpdate) ckCurtain.requestUpdate();
}

// the replay slider stays under the pointer (owner, 18 Dec 2026: it moved while dragging). Cards above it changed height
// (the replay badge, the gauges' note) and cards below it too, which moved the page's scroll near its end. So: during a
// replay the page and the gauges keep at least their live heights, and after each render the scroll is moved by however
// far the slider moved, while the slider is in use or a replay is on
let ckFrozen = false;
function ckFreeze(on){
  // the browser's own scroll anchoring is off meanwhile: it moved the page after this correction (11 px at a time)
  // held: the page, the gauges and the block above the slider (ladder, chart, gauges)
  const v = $("cockpitView"), sc = v.closest("main"), held = [v, $("ckGau"), v.querySelector(".ck-main")].filter(Boolean);
  if(on && !ckFrozen){ ckFrozen = true; held.forEach(e => e.style.minHeight = e.offsetHeight + "px"); if(sc) sc.classList.add("ck-noanchor"); }
  else if(!on && ckFrozen){ ckFrozen = false; held.forEach(e => e.style.minHeight = ""); if(sc) sc.classList.remove("ck-noanchor"); }
}
function renderCockpit(){
  const rp = $("ckRp"), keep = rp && (ckReplay != null || document.activeElement === rp), y0 = keep ? rp.getBoundingClientRect().top : 0;
  ckFreeze(ckReplay != null);
  ckRender();
  // while frozen the block above the slider only grows: the scroll follows a growth, but nothing can follow a shrink at
  // the page's top (900 px wide it went 1416 to 1306 px in a replay: owner, 19 Dec 2026), so it keeps its tallest height
  const m = ckFrozen && $("cockpitView").querySelector(".ck-main"); if(m) m.style.minHeight = m.offsetHeight + "px";
  const rp2 = $("ckRp"), sc = rp2 && rp2.closest("main");
  if(keep && rp2 && sc){
    const d = rp2.getBoundingClientRect().top - y0; if(Math.abs(d) >= 0.5) sc.scrollTop += d;
    // at the page's end there may be no room left to scroll: the frozen page grows by what is missing, then scrolls
    const left = rp2.getBoundingClientRect().top - y0, v = $("cockpitView");
    if(left >= 0.5 && ckFrozen){ v.style.minHeight = (parseFloat(v.style.minHeight) || v.offsetHeight) + Math.ceil(left) + "px"; sc.scrollTop += left; }
  }
}
function ckRender(){
  ckView = ckHm && ckReplay != null ? ckAt(ckHm, ckReplay) : ckHm;
  ckRpWant(ckReplay);
  const k = ckState(), ph = k.ph;
  if(k.why){ ["ckBan", "ckLad", "ckPlan"].forEach(id => $(id).innerHTML = `<div class="expl">Unavailable: ${esc(k.why)}.</div>`); return; }
  const asof = tmET(Date.parse(k.rpOk ? ckRpLv.asof : k.s.asof)), dayOld = ph.old && ckReplay == null ? ` (${esc(ph.old)})` : "";
  const sz = k.price != null && k.zg != null && k.sigma ? (k.price - k.zg) / k.sigma : null;
  const reg = ckReplay != null ? (k.rpOk ? k.lv.regime : "") : k.lv.regime || k.M.regime, R = {POSITIVE: ["+γ", "positive gamma", "pos"], NEGATIVE: ["−γ", "negative gamma", "neg"]}[reg] || (ckReplay != null ? ["", STATIC ? "regime not saved for past times" : "regime loading", "zg"] : ["0γ", "balanced", "zg"]);
  // the touches: today's 1-minute bars from the cash open, in minutes after it
  let touches = {}, tNote = ph.open ? `first touches from the ${tmET(Date.parse(ph.open))} open` : "first touches after the open";
  const cs = ckView && ckView._key === market ? ckView.candles : [];
  if(ph.open && (ph.key === "rth" || ph.key === "post")){
    const o = Date.parse(ph.open) / 1000, cm = (Date.parse(ph.close) - Date.parse(ph.open)) / 60000;
    const day = cs.filter(c => c[0] >= o && (c[0] - o) / 60 < cm), bars = day.map(c => [Math.floor((c[0] - o) / 60), c[2], c[3], c[4]]);
    if(bars.length && bars[0][0] === 0) touches = ckTouches(bars, day[0][1], ckLevels(k.lv), k.sigma, cm);
    else tNote = "first touches unavailable: no 1-minute bar at the open";
  }
  let rows = ckLadder(ckLevels(k.lv), k.price, k.sigma, touches);
  if(ckMode === "focus" && k.price != null) rows = rows.filter(r => r.pts != null).sort((a, b) => Math.abs(a.pts) - Math.abs(b.pts)).slice(0, 3).sort((a, b) => b.p - a.p);
  const ev = (news && news.events || []).find(e => e.country === "USD" && e.impact === "High" && Date.parse(e.time) > Date.now());
  const cd = ev ? (m => m >= 1440 ? `${Math.floor(m / 1440)}d ${Math.floor(m % 1440 / 60)}h` : `${Math.floor(m / 60)}h ${m % 60}m`)(Math.round((Date.parse(ev.time) - Date.now()) / 60000)) : null;
  // the banner: regime, σ to ZG, price, the state, the next high-impact US release; then the regime line and the σ strip
  // from the current futures session's start, found in the candles (hmSessions), not a fixed time
  const ok = ckView && ckView._key === market && ckView.candles.length;
  // a replayed view needs only its bar times and session starts here (the chart draws the whole day under a curtain)
  if(ok && !ckView._starts){ if(ckView === ckHm) hmPrep(ckView); else { ckView._times = ckView.candles.map(c => c[0]); ckView._starts = hmSessions(ckView._times).starts; } }
  const from = ok && ckView._starts && ckView._starts.length ? ckView._times[ckView._starts[ckView._starts.length - 1]] : null;
  const line = ok && from != null ? ckRegimeLine(ckView.candles, ckView.columns, ckView.factor, ckView.offset, k.sigma, 60, from, Date.now() / 1000) : [];
  $("ckBan").innerHTML = `<div class="ck-ro ck-reg"><span class="eyebrow">Regime (model)</span><b class="ck-big ${R[2]}">${R[0]} ${R[1]}</b><span class="ck-tag">all expiries · as of ${esc(asof)} ET${dayOld}</span></div>
    <div class="ck-ro"><span class="eyebrow">σ to zero gamma</span><b class="ck-big">${sz == null ? "-" : ckSg(sz, 2) + "σ"}</b><span class="ck-tag">${k.price != null && k.zg != null ? `${ckSg(k.price - k.zg, 0)} pts · ZG ${num(k.zg, 0)} · σ ${num(k.sigma, 0)}` : "unavailable: no price"}</span></div>
    <div class="ck-ro"><span class="eyebrow">${esc(market)} futures</span><b class="ck-big">${k.price != null ? num(k.price, 2) : "-"}</b><span class="ck-tag">${k.priceT ? `Yahoo ${k.priceSrc} · ${esc(tmET(k.priceT))} ET` : "unavailable: the 1-minute bars have not loaded"}</span></div>
    <div class="ck-ro"><span class="eyebrow">Session</span><b class="ck-mid">${esc(ph.label)}</b>${ph.roll ? `<span class="ck-tag c-warn">Roll week: two contracts trade</span>` : ""}</div>
    <div class="ck-ro ck-ev"><span class="eyebrow">Next high-impact US</span><b class="ck-big ${ev ? "c-warn" : ""}">${cd || (news && news.fetched_at ? "none ahead" : "unavailable")}</b><span class="ck-tag">${ev ? `${esc(ev.title)} · ${esc(tmET(Date.parse(ev.time)))} ET` : news && news.fetched_at ? "in the loaded calendar" : "calendar unavailable"}</span></div>
    <div class="ck-wide"><span class="eyebrow">Regime line · σ to ZG at each saved snapshot since the session start${from != null ? ` (${esc(tmET(from * 1000))} ET)` : ""}</span>${ckLineSvg(line)}</div>
    <div class="ck-wide">${ckStrip(rows, k)}</div>`;
  // the field ladder
  const col = ckView && ckView.columns && ckView.columns[ckView.columns.length - 1];
  const gAt = p => col && ckView.factor ? col.v[Math.round(((p - ckView.offset) / ckView.factor - col.base) / col.w)] ?? 0 : 0;
  const mx = Math.max(1e-9, ...rows.map(r => Math.abs(gAt(r.p))));
  const pcol = ckView && ckView.columns && ckView.columns[ckView.columns.length - 2], fresh = col && ckReplay == null && col.t !== ckPulseT && ckPulseT != null && !REDUCED;
  const gPrev = p => pcol ? pcol.v[Math.round(((p - ckView.offset) / ckView.factor - pcol.base) / pcol.w)] ?? 0 : 0;
  if(ckReplay == null) ckPulseT = col ? col.t : ckPulseT;
  const near = rows.filter(r => r.pts != null).reduce((a, b) => !a || Math.abs(b.pts) < Math.abs(a.pts) ? b : a, null);
  const fill = near && k.sigma ? Math.max(0, 1 - Math.abs(near.pts) / (0.5 * k.sigma)) : 0;
  const all = k.price != null ? [...rows, {price: true, p: k.price}].sort((a, b) => b.p - a.p) : rows;
  const bands = ckReplay == null ? ckBandsOf(k) : null;      // the bands are the latest pass only, never a past time
  $("ckLad").innerHTML = all.map((r, i) => {
    const gap = i && col ? (() => { const a = all[i - 1].p, b = r.p; let sum = 0; col.v.forEach((x, j) => { const p = (col.base + j * col.w) * ckView.factor + ckView.offset; if(p < a && p >= b) sum += x; });
      return `<i class="ck-gap ${sum >= 0 ? "pos" : "neg"} g${Math.min(4, Math.round(Math.abs(sum) / mx * 2))}" title="net gamma between: ${esc(money(sum * 1e6))} per 1%"></i>`; })() : "";
    if(r.price) return gap + `<div class="ck-row ck-px"><span class="ck-n">${esc(market)}</span><svg class="ck-ring" viewBox="0 0 20 20" aria-label="${near ? `${Math.round(fill * 100)}% of the way to ${esc(near.name)} within 0.5σ` : ""}"><circle cx="10" cy="10" r="7" class="trk"/><circle cx="10" cy="10" r="7" class="fil" pathLength="100" stroke-dasharray="${(fill * 100).toFixed(0)} 100"/></svg><b class="ck-p">${num(r.p, 2)}</b></div>`;
    const g = gAt(r.p), wd = Math.max(3, Math.abs(g) / mx * 100);
    const grew = fresh && Math.abs(g) > Math.abs(gPrev(r.p)) * 1.1 && Math.abs(g) > 0;
    return gap + `<div class="ck-row ${r.state}${grew ? " moved" : ""}"${grew ? ` title="gamma here grew since the previous snapshot"` : ""}><span class="ck-n">${esc(r.name)}</span><span class="ck-mid2"><svg class="ck-bar" viewBox="0 0 100 4" preserveAspectRatio="none"><rect width="${wd.toFixed(1)}" height="4" rx="2" class="${g >= 0 ? "pos" : "neg"}"/></svg>
      <span class="ck-d">${r.broke != null ? `broke ${esc(tmET(Date.parse(ph.open) + r.broke * 60000))} ET · ` : ""}${ckSg(r.pts, 0)} pts · ${ckSg(r.sig, 2)}σ</span>${ckBandLine(bands, r, k.sigma)}</span><b class="ck-p">${num(r.p, 0)}</b></div>`;
  }).join("") || `<div class="expl">No levels in this reading.</div>`;
  $("ckLadSub").classList.toggle("c-warn", ckReplay != null && !!k.rpOld);
  $("ckLadSub").textContent = ckReplay != null ? `replay at ${tmET(ckReplay * 1000)} ET · ${k.rpOk ? `${k.rpHeld ? "loading; meanwhile the " : ""}levels of the snapshot saved ${asof} ET, ${k.rpOld ? k.rpOld + "; nothing was saved in between" : Math.round((ckReplay * 1000 - Date.parse(ckRpLv.asof)) / 60000) + " min before"}`
      : STATIC ? "zero gamma and the walls only: the public site keeps no other levels for past times"
      : ckRpLv && ckRpLv.t === ckReplay && ckRpLv.market === market && ckRpLv.unavailable ? "levels unavailable: " + ckRpLv.unavailable : "loading the levels saved by then"}` : `${ph.key === "pre" ? "pre-open · " : ""}levels as of ${asof} ET${ph.old ? " (" + ph.old + ")" : ""} · ${tNote}, delayed bars`;
  // the plan: frozen at the open (the one the track record grades), else the pre-open reading
  const fr = ph.plan === "frozen" && k.S.open, P = fr ? k.S.open : k.lv, F = P.flip ?? P.ZG ?? k.lv.ZG, here = planHere(k.price, P.C1, P.P1, F);
  const p0 = x => x == null ? "-" : num(x, 0);
  // the outer zones' edges are C1 and P1, or the flip when C1 sits below it (P1 above it), as the Levels plan has them:
  // "Below P1" with P1 above the flip overlapped the flip-C1 zone (sweep, 14 Dec 2026); zero gamma is named as itself
  const [hiE, loE] = planEdges(P.C1, P.P1, F), fl = P.flip != null ? "Flip" : "ZG", g0 = P.flip != null ? "0DTE " : "";
  const zones = [[P.C1 != null, "above", `Above ${hiE === P.C1 ? "C1" : fl} ${p0(hiE)}`, "positive-gamma extension: rallies tend to slow"],
    [P.C1 != null && F != null && P.C1 > F, "upper", `${fl} ${p0(F)} – C1 ${p0(P.C1)}`, `positive ${g0}gamma: two-way trade`],
    [P.P1 != null && F != null && P.P1 < F, "lower", `P1 ${p0(P.P1)} – ${fl} ${p0(F)}`, `negative ${g0}gamma: moves can extend`],
    [P.P1 != null, "below", `Below ${loE === P.P1 ? "P1" : fl} ${p0(loE)}`, "hedging adds to selling"]].filter(z => z[0]);
  $("ckPlan").innerHTML = `<div class="head"><h2>${ph.old ? `Plan from ${esc(ph.old)}` : fr ? "Plan · frozen at the open" : ph.plan === "pre" ? `Plan · ${esc(ph.label.split(" · ")[1] || "")}` : "Plan"}</h2>
      <span class="sub">${esc(market)} · ${fr ? "the levels the track record grades" : "the latest reading, until the open"}</span></div>
    <div class="ck-zones">${zones.map(z => `<div class="${z[1] === here ? "here" : ""}"><b>${esc(z[2])}</b><span>${esc(z[3])}${z[1] === here ? ` · <em>price ${ph.key === "post" || ph.old ? "was" : "is"} here</em>` : ""}</span></div>`).join("") || `<div class="expl">No zones: this reading has no C1 / P1.</div>`}</div>`;
  // replay badge, gauges, the ribbon, what changed, mission control
  $("ckBadge").hidden = ckReplay == null; if(ckReplay != null) $("ckBadge").textContent = `REPLAY · ${tmET(ckReplay * 1000)} ET`;
  $("ckGau").innerHTML = ckReplay != null ? `<div class="expl">Gauges show the latest calculation; they are not saved for past times.</div>`
    : ckGauges(k.s, sz).map(g => ckGaugeHtml(g, asof)).join("") + ckVixGauge();
  let fullFrom = null;                                     // the ribbon spans the whole session so far, even during a replay
  if(ckHm && ckHm._key === market && ckHm.candles.length){ if(!ckHm._starts) hmPrep(ckHm); fullFrom = ckHm._times[ckHm._starts[ckHm._starts.length - 1]]; }
  // the ribbon and the slider end at ckRibEnd; during a replay at the end they had when it started, so the thumb stays put
  const end = ckReplay != null && ckRpEnd != null ? ckRpEnd
    : (ckRpEnd = ckRibEnd(Date.now() / 1000, stateAt(Date.now()), ckHm && ckHm._key === market && ckHm.candles.length ? ckHm.candles[ckHm.candles.length - 1][0] : null));
  if(document.activeElement !== $("ckRp")) $("ckRib").innerHTML = ckRibbon(fullFrom, Math.max(end, ph.close ? Date.parse(ph.close) / 1000 : 0), end, (news && news.events || []).filter(e => e.country === "USD" && e.impact === "High"), touches, ph.open, line);
  ckWire();
  const chg = ckReplay != null && k.S ? {changes: (k.S.changes || []).filter(c => Date.parse(c.t) / 1000 <= ckReplay)} : k.S;
  $("ckChg").innerHTML = ckChanges(chg);
  $("ckClk").innerHTML = ckClock(ckReplay != null ? null : k.M && k.M.clock, ckReplay != null);
  if(ckMode === "mc") $("ckMc").innerHTML = ckMission();
  // the chart, with a σ grid from the price and today's levels
  $("ckChSub").textContent = ckView && ckView._key === market ? `${market} futures · 1-minute candles, delayed · ${hmAsOf(ckView, "1m", ckReplay == null)}` : "";
  if(ckHm && ckHm._key === market && window.LightweightCharts){
    if(!ckHm.candles.length && !ckHm.columns.length){ $("ckMsg").textContent = "No candles or GEX history yet."; $("ckMsg").hidden = false; return; }
    // the chart keeps the whole day's data and its zoom; a replay only moves the curtain over what came after it, so
    // dragging the ribbon redraws nothing heavy (owner, 11 Dec 2026: the chart lagged and jumped while dragging)
    if(!ckDrag){ $("ckMsg").hidden = true; hmPrep(ckHm); CKC.draw(); CKC.update(); }
    const se = CKC.series;
    ckCurtainAt(ckReplay);
    // the live price is not shown on a past time, nor does a later bar set the price axis (the provider reads the replay
    // time when the chart asks; the library ignores an undefined option, so it is never unset, it returns its own range live)
    se.applyOptions({priceLineVisible: ckReplay == null, lastValueVisible: ckReplay == null,
      autoscaleInfoProvider: own => ckReplay == null ? own() : ckRange(ckReplay)});
    if(CKC.vwSeries) CKC.vwSeries.applyOptions({lastValueVisible: ckReplay == null, autoscaleInfoProvider: own => ckReplay == null ? own() : null});
    // the last draw's level lines go before this draw's: 12 Dec 2026 this line sat inside the comment above, every
    // refresh added a full set and the price axis filled with P1 / P2 tags (owner, 13 Dec 2026)
    ckLines.forEach(l => se.removePriceLine(l)); ckLines = [];
    if(k.price != null && k.sigma) for(const q of [-2, -1, 1, 2]) ckLines.push(se.createPriceLine({price: k.price + q * k.sigma, color: `rgba(${cssVar("--fg-rgb")},.10)`, lineWidth: 1, lineStyle: 3, axisLabelVisible: false, title: ""}));
    for(const r of rows) if(r.sig == null || Math.abs(r.sig) <= 3) ckLines.push(se.createPriceLine({price: r.p, color: lcVar(r.names.some(n => /^(C|CW)/.test(n)) ? "--pos" : r.names.some(n => /^(P|PW)/.test(n)) ? "--neg" : "--zg"), lineWidth: r.state === "near" ? 2 : 1, lineStyle: r.state === "broken" ? 2 : 0, axisLabelVisible: true, title: r.names[0]}));
    ckBandStripe(bands, rows);
  }
}
function ckLineSvg(line){
  if(line.length < 2) return `<div class="expl">Unavailable: fewer than two snapshots with a candle since the session start.</div>`;
  const W = 1000, H = 40, t0 = line[0][0], t1 = line[line.length - 1][0], mx = Math.max(1, ...line.map(x => Math.abs(x[1])));
  const X = t => ((t - t0) / Math.max(1, t1 - t0) * W).toFixed(1), Y = s => (H / 2 - s / mx * (H / 2 - 3)).toFixed(1);
  const flips = line.filter((x, i) => i && Math.sign(x[1]) !== Math.sign(line[i - 1][1]) && x[1] !== 0);
  const last = line[line.length - 1];
  return `<svg class="ck-line" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="σ to zero gamma from ${esc(ckSg(line[0][1], 2))} to ${esc(ckSg(last[1], 2))}σ, ${line.length} snapshots, ${flips.length} crossing${flips.length === 1 ? "" : "s"}">
    <line x1="0" x2="${W}" y1="${H / 2}" y2="${H / 2}" class="zero"/>${flips.map(x => `<line x1="${X(x[0])}" x2="${X(x[0])}" y1="0" y2="${H}" class="flip"/>`).join("")}
    <polyline points="${line.map(x => X(x[0]) + "," + Y(x[1])).join(" ")}" class="${last[1] >= 0 ? "pos" : "neg"}"/></svg>
    <span class="ck-tag">${line.length} snapshots · now ${ckSg(last[1], 2)}σ · ${flips.length ? `crossed zero gamma ${flips.length}×, last ${esc(tmET(flips[flips.length - 1][0] * 1000))} ET` : "no crossing"} · ±${num(mx, 1)}σ scale</span>`;
}
function ckStrip(rows, k){
  if(k.price == null || !k.sigma) return `<div class="expl">σ strip unavailable: no price yet.</div>`;
  const W = 1000, X = s => ((s + 3) / 6 * W).toFixed(1), shown = rows.filter(r => Math.abs(r.sig) <= 3);
  return `<svg class="ck-strip" viewBox="0 0 ${W} 34" preserveAspectRatio="none" role="img" aria-label="Levels within ±3σ of the price">
    ${[-3, -2, -1, 1, 2, 3].map(s => `<line x1="${X(s)}" x2="${X(s)}" y1="26" y2="34" class="tick"/>`).join("")}
    ${shown.map(r => `<line x1="${X(r.sig)}" x2="${X(r.sig)}" y1="4" y2="34" class="lv ${r.names.some(n => /^(C|CW)/.test(n)) ? "pos" : r.names.some(n => /^(P|PW)/.test(n)) ? "neg" : "zg"}"/>`).join("")}
    <line x1="${X(0)}" x2="${X(0)}" y1="0" y2="34" class="px"/></svg>
    <div class="ck-strip-lab">${shown.map(r => `<span>${esc(r.name)} <b>${ckSg(r.sig, 2)}σ</b></span>`).join("")}<span class="ck-tag">−3σ … +3σ around ${esc(market)} ${num(k.price, 0)} · ${rows.length - shown.length} beyond</span></div>`;
}

// ---------- glossary: every term the site and the indicator use, searchable, by topic or A to Z
let glTopic = "All", glFocus = "";
const glKey = t => t.replace(/^[^A-Za-z0-9]+/, "").toUpperCase();
function renderGlossary(){
  const G = LIB.glossary.slice().sort((a, b) => glKey(a[0]).localeCompare(glKey(b[0])));
  const topics = ["All", ...new Set(LIB.glossary.map(g => g[3]))];
  $("glTopics").innerHTML = topics.map(k => `<button role="tab" aria-selected="${glTopic === k}" data-k="${esc(k)}">${esc(k)}</button>`).join("");
  [...$("glTopics").children].forEach(b => b.onclick = () => { glTopic = b.dataset.k; renderGlossary(); });
  const q = $("glSearch").value.trim().toLowerCase();
  const rows = G.filter(g => (glTopic === "All" || g[3] === glTopic) && (!q || (g[0] + " " + g[1] + " " + g[4]).toLowerCase().includes(q)));
  const letters = [...new Set(rows.map(g => glKey(g[0])[0]))];
  $("glAz").innerHTML = "ABCDEFGHIJKLMNOPQRSTUVWXYZ".split("").map(L => letters.includes(L) ? `<button data-l="${L}">${L}</button>` : `<span>${L}</span>`).join("")
    + (letters.some(L => /[0-9]/.test(L)) ? `<button data-l="0">#</button>` : "");
  [...$("glAz").querySelectorAll("button")].forEach(b => b.onclick = () => {
    const el = document.querySelector(`#glList [data-letter="${b.dataset.l === "0" ? letters.find(L => /[0-9]/.test(L)) : b.dataset.l}"]`);
    el && el.scrollIntoView({behavior: "auto", block: "start"}); });
  let last = "";
  $("glList").innerHTML = rows.map(([t, d, lesson, topic, where]) => {
    const L = glKey(t)[0], head = L !== last ? `<div class="gl-letter" data-letter="${L}">${/[0-9]/.test(L) ? "#" : L}</div>` : "";
    last = L;
    return head + `<div class="gl-row${t === glFocus ? " focus" : ""}" id="gl-${esc(glKey(t).replace(/[^A-Z0-9]+/g, "-"))}">
      <b>${esc(t)}</b><div><span>${esc(d)}</span><em>${esc(topic)} · seen in ${esc(where)}</em></div>
      ${lesson ? `<button class="linkbtn" data-l="${esc(lesson)}">Lesson →</button>` : "<i></i>"}</div>`;
  }).join("") || `<div class="expl">No term matches "${esc(q)}".</div>`;
  [...$("glList").querySelectorAll("[data-l]")].forEach(b => b.onclick = () => openLesson(b.dataset.l));
  $("glSub").textContent = `${rows.length} of ${G.length} terms`;
  if(glFocus){ const el = $("gl-" + glKey(glFocus).replace(/[^A-Z0-9]+/g, "-")); glFocus = ""; el && setTimeout(() => el.scrollIntoView({behavior: "auto", block: "center"}), 30); }
}
// open the glossary on one term (from the Explain drawer)
function openGlossary(term){ if(EMBED){ if(TILE) TILE.glossary(term); return; } glTopic = "All"; $("glSearch").value = ""; glFocus = term; closeExplain(); if(page === "glossary") renderGlossary(); else setPage("glossary"); }
$("glSearch").addEventListener("input", renderGlossary);
// glossary terms named in a piece of help text (the part before " (" or " /", whole words), for the Explain drawer
function glTermsIn(text){
  const low = " " + text.toLowerCase().replace(/<[^>]+>/g, " ") + " ";
  return LIB.glossary.filter(([t]) => { const n = t.split(/ \(| \//)[0].toLowerCase(); return n.length > 2 && new RegExp("[^a-z0-9]" + n.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "[^a-z0-9]").test(low); }).map(g => g[0]).slice(0, 10);
}

// =====================================================================================================
// Sandbox (owner, 19 Dec 2026): your own terminal. Any card from any page, NQ and ES side by side, in a grid you
// arrange. Each tile is this page in embed mode (?embed=<card>&m=), so it is the same card, with the same data and
// times, as on its page. Layouts are saved in this browser (localStorage intraq.sandbox.v1) and move as text.
// =====================================================================================================
// ---------- Sandbox: the layout rules (no page here: tests/test_sandbox.py runs them in node)
const SBX_KEY = "intraq.sandbox.v1", SBX_MAX = 16, SBX_COLS = 12, SBX_ROW = 32, SBX_GAP = 12, SBX_STRIP = 30, SBX_NAMES = 20;
const SBX_NOT = /^(settings|library|glossary|indicator|sandbox)\.|^cockpit\.both$/;   // the site's own controls and reading, and a card that is both markets already
const SBX_NO_M = ["news", "briefings", "health"];                                   // pages with no market of their own
const sbxInt = (x, lo, hi, d) => { const n = Math.round(Number(x)); return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : d; };
// a layout name: printable, up to 24 characters; "__proto__" would replace the layouts object's prototype, so it is no name
const sbxName = n => { const s = String(n ?? "").replace(/[\u0000-\u001f<>"]/g, "").trim().slice(0, 24); return s === "__proto__" ? "" : s; };
const sbxHas = (o, k) => Object.prototype.hasOwnProperty.call(o, k);     // a layout of that name (not "toString" and the like)
const sbxId = t => t.card + "|" + t.m;
// a saved or pasted layout, checked: cards this site has, a market where the page has one, sizes on the grid, each
// card and market once, at most SBX_MAX tiles. What does not pass is left out and named.
function sbxClean(list, known){
  const tiles = [], bad = [], seen = new Set();
  for(const raw of Array.isArray(list) ? list : []){
    const t = raw && typeof raw === "object" ? raw : {}, card = String(t.card || ""), free = SBX_NO_M.includes(card.split(".")[0]);
    const m = free ? null : t.m === "NQ" || t.m === "ES" ? t.m : null, id = card + "|" + m;
    if(!known.has(card) || SBX_NOT.test(card) || (!free && !m) || seen.has(id) || tiles.length >= SBX_MAX){ bad.push(card || "?"); continue; }
    seen.add(id);
    tiles.push(Object.assign({card, m, w: sbxInt(t.w, 2, SBX_COLS, 6), h: sbxInt(t.h, 3, 40, 8)}, t.fit === true ? {fit: true} : {}, t.fixed === true ? {fixed: true} : {}));
  }
  return {tiles, bad};
}
// the templates: one market, or both side by side. Heights in rows, measured at 1366 px (19 Dec 2026); each tile fits
// its card once on the first visit (fit), so they suit the screen they open on. The calendar is a list: it keeps its
// height and scrolls (fixed, as if sized by hand).
const sbxRowsOf = (m, rows) => rows.map(([card, w, h, fit = true]) => Object.assign({card, m: SBX_NO_M.includes(card.split(".")[0]) ? null : m, w, h}, fit ? {fit} : {fixed: true}));
const sbxPair = (card, w, h) => sbxRowsOf("NQ", [[card, w, h]]).concat(sbxRowsOf("ES", [[card, w, h]]));
const SBX_ONE = [["cockpit.banner", 12, 9], ["levels.plan", 6, 18], ["levels.level-map", 6, 13], ["bias.verdict", 6, 10], ["cockpit.gauges", 6, 8],
  ["ladder.key-levels", 6, 17], ["quant.odds", 6, 12], ["news.calendar", 12, 10, false]];
const SBX_TPL = {"NQ": sbxRowsOf("NQ", SBX_ONE), "ES": sbxRowsOf("ES", SBX_ONE),
  "NQ + ES": [...sbxPair("cockpit.banner", 6, 13), ...sbxPair("levels.level-map", 6, 13), ...sbxPair("levels.plan", 6, 18), ...sbxPair("bias.verdict", 6, 10),
    ...sbxPair("quant.odds", 6, 12), ...sbxRowsOf(null, [["news.calendar", 12, 10, false]])]};
// the saved state: the templates always there (first), then the layouts made here; a broken save falls back to them
function sbxRead(raw, known){
  let s = null; try { s = JSON.parse(raw || "null"); } catch(e){ s = null; }
  const layouts = {}, ok = !!(s && s.v === 1 && s.layouts && typeof s.layouts === "object" && !Array.isArray(s.layouts));
  for(const n of Object.keys(SBX_TPL)) layouts[n] = sbxClean(SBX_TPL[n], known).tiles;
  if(ok) for(const [k, L] of Object.entries(s.layouts)){ const n = sbxName(k); if(n && (sbxHas(layouts, n) || Object.keys(layouts).length < SBX_NAMES)) layouts[n] = sbxClean(L, known).tiles; }
  return {current: ok && typeof s.current === "string" && sbxHas(layouts, s.current) ? s.current : "NQ + ES", layouts};
}
const sbxWrite = st => JSON.stringify({v: 1, current: st.current, layouts: st.layouts});
const sbxExport = (name, tiles) => JSON.stringify({intraq: "sandbox", v: 1, name, tiles: tiles.map(({card, m, w, h}) => ({card, m, w, h}))});
function sbxImport(text, known, names){
  let j; try { j = JSON.parse(String(text || "").trim()); } catch(e){ return {error: "This is not a layout: paste the whole text that Copy as text gave you."}; }
  const list = Array.isArray(j) ? j : j && j.intraq === "sandbox" && j.v === 1 ? j.tiles : null;
  if(!Array.isArray(list)) return {error: "This is not an INTRAQ layout."};
  const {tiles, bad} = sbxClean(list, known);
  if(!tiles.length) return {error: "None of its cards is on this site."};
  const base = sbxName(Array.isArray(j) ? "" : j.name) || "Imported";
  let name = base;
  for(let i = 2; names.includes(name); i++) name = sbxName(base.slice(0, 20) + " " + i);
  return {name, tiles, bad};
}
function sbxMove(tiles, from, to){ const t = tiles.slice(), [x] = t.splice(from, 1); t.splice(Math.max(0, Math.min(t.length, to)), 0, x); return t; }
const sbxSpan = (w, gridW) => Math.min(SBX_COLS, gridW < 760 ? Math.max(6, w) : w);          // a narrow window: no tile under half the width
const sbxRows = px => sbxInt(Math.ceil((px + SBX_GAP) / (SBX_ROW + SBX_GAP)), 3, 40, 8);       // a height in px, as grid rows
// ---------- Sandbox: the page
let sbx = null, sbxEditing = false, sbxUndoT = 0, sbxPickM = "NQ", sbxAskOk = null, SBX_CARDS = [];
const sbxFrames = new Map();          // tile id -> its element, kept while the tile is in the layout (moving an iframe in the page reloads it)
// every card the picker offers, read from the page itself: its name, page, title and the first line of its help
function sbxCards(){
  const order = [...document.querySelectorAll("#pages button[data-p]")].map(b => b.dataset.p), seen = new Set();   // the sidebar's order, then each page's as written
  const site = STATIC ? "hosted" : "local";       // a few cards belong to one site only (data-card-site)
  return [...document.querySelectorAll("[id$=View] [data-card]")].filter(c => !SBX_NOT.test(c.dataset.card) && (c.dataset.cardSite || site) === site)
    .sort((a, b) => order.indexOf(a.dataset.card.split(".")[0]) - order.indexOf(b.dataset.card.split(".")[0]) || a.dataset.ci - b.dataset.ci).map(c => {
    const pg = c.dataset.card.split(".")[0], h = c.querySelector("h2, .eyebrow"), hk = c.dataset.help ? c : c.querySelector("[data-help]");
    const own = h ? [...h.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join("").trim() : "";
    const help = hk && !seen.has(hk.dataset.help) && HELP[hk.dataset.help];       // a help line once, on the first card that has it
    if(help) seen.add(hk.dataset.help);
    return {card: c.dataset.card, page: pg, pageName: (PAGES.find(p => p[0] === pg) || ["", pg])[1], title: c.dataset.cardTitle || own || pg,
      tldr: help ? help.tldr.replace(/<[^>]+>/g, "") : "", free: SBX_NO_M.includes(pg), view: c.closest("[id$=View]").id, ci: c.dataset.ci};
  });
}
const sbxTiles = () => sbx.layouts[sbx.current];
const sbxSave = () => store.set(SBX_KEY, sbxWrite(sbx));
const sbxCard = card => SBX_CARDS.find(c => c.card === card);
const sbxLabel = t => (sbxCard(t.card) || {title: t.card}).title + (t.m ? ", " + t.m : "");
const sbxVar = k => getComputedStyle(document.documentElement).getPropertyValue(k).trim();
const sbxShift = (el, x, y) => { el.style.transform = x || y ? `translate(${x}px,${y}px)` : ""; };
function sbxOpen(){
  if(!sbx){ SBX_CARDS = sbxCards(); sbx = sbxRead(store.get(SBX_KEY, ""), new Set(SBX_CARDS.map(c => c.card))); }
  sbxDraw();
  for(const el of sbxFrames.values()){ try { const w = el.querySelector("iframe").contentWindow; if(w && w.tileWake) w.tileWake(); } catch(e){} }
}
// the tiles glide to their new places (the motion tokens: none when the system asks for less motion)
function sbxFlip(change){
  const els = [...$("sbxGrid").children], before = new Map(els.map(el => [el, el.getBoundingClientRect()]));
  change();
  const dur = parseFloat(sbxVar("--t-std")) || 0;
  if(!dur) return;
  els.forEach(el => { if(!el.isConnected || el.classList.contains("lift")) return;
    const a = before.get(el), b = el.getBoundingClientRect(), dx = a.left - b.left, dy = a.top - b.top;
    if(dx || dy) el.animate([{transform: `translate(${dx}px,${dy}px)`}, {transform: "none"}], {duration: dur, easing: sbxVar("--ease")}); });
}
function sbxPlace(){
  const gw = $("sbxGrid").clientWidth;
  sbxTiles().forEach((t, i) => { const el = sbxFrames.get(sbxId(t)); if(el){ el.dataset.i = i; el.style.gridColumn = "span " + sbxSpan(t.w, gw); el.style.gridRow = "span " + t.h; el.style.order = i; } });
}
function sbxDraw(){
  const tiles = sbxTiles(), grid = $("sbxGrid");
  $("sbxLays").innerHTML = Object.keys(sbx.layouts).map(n => `<button role="tab" aria-selected="${n === sbx.current}" data-n="${esc(n)}"${sbxHas(SBX_TPL, n) ? ' class="tpl"' : ""}>${esc(n)}<i>${sbx.layouts[n].length}</i></button>`).join("")
    + `<button class="sbx-new" id="sbxNew" type="button" title="New layout" aria-label="New layout">+</button>`;
  [...$("sbxLays").querySelectorAll("[data-n]")].forEach(b => b.onclick = () => { if(sbx.current === b.dataset.n) return; sbx.current = b.dataset.n; sbxSave(); sbxDraw(); });
  $("sbxNew").onclick = () => sbxMenu("new");
  $("sbxCount").textContent = `${tiles.length} of ${SBX_MAX} tiles`;
  $("sbxAdd").disabled = tiles.length >= SBX_MAX;
  const want = new Set(tiles.map(sbxId));
  for(const [k, el] of sbxFrames) if(!want.has(k)){ el.remove(); sbxFrames.delete(k); }
  tiles.forEach(t => { if(!sbxFrames.has(sbxId(t))){ const el = sbxTile(t); sbxFrames.set(sbxId(t), el); grid.appendChild(el); } });
  sbxPlace();
  // a frame kept from the last layout has its card's height already and reports again only if the card resizes: a
  // tile of this layout still waiting to fit fits now, and once more if the new width changes its card
  tiles.forEach(t => { const el = sbxFrames.get(sbxId(t));
    if(!t.fit || !el._ok || !el._h) return;
    if(el.classList.contains("fill")){ delete t.fit; sbxSave(); return; }
    delete t.fit; el._refit = true; sbxSetH(t, sbxRows(el._h + SBX_STRIP)); });
  $("sbxEmpty").hidden = tiles.length > 0;
  grid.classList.toggle("editing", sbxEditing);
  $("sbxEdit").setAttribute("aria-pressed", String(sbxEditing));
  $("sbxEditT").textContent = sbxEditing ? "Done" : "Edit layout";
}
// one tile: a top bar (market, when it last got data, its page) over the card itself
function sbxTile(t){
  const c = sbxCard(t.card) || {title: t.card, page: t.card.split(".")[0], pageName: t.card.split(".")[0]}, lab = sbxLabel(t);
  const el = document.createElement("div"), id = sbxId(t);
  el.className = "sbx-tile"; el.dataset.id = id;
  el.innerHTML = `<div class="sbx-strip">`
    + `<button class="sbx-grip" type="button" title="Drag to move" aria-label="Move ${esc(lab)}: arrow keys move it, Shift and arrow keys resize it, Delete removes it"><svg viewBox="0 0 12 12" aria-hidden="true"><path d="M4 2.5h.01M8 2.5h.01M4 6h.01M8 6h.01M4 9.5h.01M8 9.5h.01"/></svg></button>`
    + (t.m ? `<span class="sbx-m">${t.m}</span>` : "") + `<span class="sbx-t">${esc(c.title)}</span>`
    + `<span class="sbx-at" title="When this tile last got its data. Each number's own time is on the card."></span><span class="spacer"></span>`
    + `<button class="sbx-b sbx-open" type="button" title="Open the ${esc(c.pageName)} page${t.m ? " for " + t.m : ""}">${esc(c.pageName)}<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M4.5 3h4.5v4.5M9 3L3.5 8.5"/></svg></button>`
    + `<button class="sbx-b sbx-fit" type="button" title="Fit the height to the card" aria-label="Fit the height of ${esc(lab)}"><svg viewBox="0 0 12 12" aria-hidden="true"><path d="M6 1.5v9M3.5 4L6 1.5 8.5 4M3.5 8L6 10.5 8.5 8"/></svg></button>`
    + `<button class="sbx-b sbx-x" type="button" title="Remove" aria-label="Remove ${esc(lab)}">×</button></div>`
    + `<div class="sbx-body"><div class="skeleton sbx-sk">Loading the card</div>`
    + `<iframe title="${esc(lab)}" loading="lazy" src="./?embed=${encodeURIComponent(t.card)}${t.m ? "&m=" + t.m : ""}"></iframe></div>`
    + `<span class="sbx-size" title="Drag to resize"></span>`;
  const tile = () => sbxTiles().find(x => sbxId(x) === id);
  el.querySelector("iframe").addEventListener("load", () => el.classList.add("ready"));
  el.querySelector(".sbx-open").onclick = () => { if(t.m && t.m !== market) setMarket(t.m); setPage(c.page); };
  el.querySelector(".sbx-fit").onclick = () => { const x = tile(); if(x && el._h){ delete x.fit; delete x.fixed; sbxSetH(x, sbxRows(el._h + SBX_STRIP)); } };
  el.querySelector(".sbx-x").onclick = () => sbxRemove(+el.dataset.i);
  el.querySelector(".sbx-strip").addEventListener("pointerdown", e => sbxDrag(e, el));
  el.querySelector(".sbx-size").addEventListener("pointerdown", e => sbxResize(e, el));
  el.querySelector(".sbx-grip").addEventListener("keydown", e => sbxGripKeys(e, el));
  return el;
}
// what a tile says (embed side: tileTell): its card's height, whether it is still loading, its last data pull
function sbxReport(frame, o){
  const el = [...sbxFrames.values()].find(x => x.querySelector("iframe") === frame); if(!el || !sbx) return;
  if(o.h) el._h = o.h;
  if(o.ok != null){ el._ok = el._ok || o.ok; const at = el.querySelector(".sbx-at"); at.textContent = o.ok ? (o.asof ? etTime(o.asof) : "") : "offline, retrying"; at.classList.toggle("c-warn", !o.ok); }
  // a new tile fits its card once the card has its data; after that it only grows (a part that loads later, a longer
  // list), never shrinks, until you size it yourself. Fit goes back to fitting. A card that fills its tile (the heatmap's
  // chart takes the tile's height) never fits.
  const t = sbxTiles().find(x => sbxId(x) === el.dataset.id);
  if(o.fill){ el.classList.add("fill"); if(t && t.fit){ delete t.fit; sbxSave(); } return; }
  if(!t || !el._ok || !o.h || o.busy) return;
  const h = sbxRows(o.h + SBX_STRIP);
  if(t.fit){ delete t.fit; sbxSetH(t, h); }
  else if(!t.fixed && (h > t.h || el._refit)){ el._refit = false; sbxSetH(t, h); }
}
// a tile's height from its card; the same card's NQ and ES tiles side by side keep one height (the taller), so the
// rows under them stay level
function sbxSetH(t, h){
  const L = sbxTiles(), i = L.indexOf(t), mate = [L[i - 1], L[i + 1]].find(x => x && x.card === t.card && x.m !== t.m && x.w === t.w && !x.fit && !x.fixed);
  const me = mate && sbxFrames.get(sbxId(mate)), to = Math.max(h, mate ? (me && me._h ? sbxRows(me._h + SBX_STRIP) : mate.h) : 0);
  if(to === t.h && (!mate || mate.h === to)) return;
  sbxFlip(() => { t.h = to; if(mate) mate.h = to; sbxPlace(); }); sbxSave();
}
function sbxUndo(msg, undo){
  $("sbxUndoT").textContent = msg; $("sbxUndo").hidden = false;
  $("sbxUndoB").onclick = () => { $("sbxUndo").hidden = true; clearTimeout(sbxUndoT); undo(); };
  clearTimeout(sbxUndoT); sbxUndoT = setTimeout(() => { $("sbxUndo").hidden = true; }, 8000);
}
function sbxRemove(i){
  const name = sbx.current, tiles = sbxTiles(), t = tiles[i]; if(!t) return;
  tiles.splice(i, 1); sbxSave(); sbxFlip(sbxDraw);
  sbxUndo(`Removed ${sbxLabel(t)}`, () => { const L = sbx.layouts[name];
    if(L && L.length < SBX_MAX && !L.some(x => sbxId(x) === sbxId(t))){ L.splice(Math.min(i, L.length), 0, t); sbx.current = name; sbxSave(); sbxFlip(sbxDraw); } });
}
// edit mode: drag a tile by its top bar; the others make room as it passes over them
function sbxDrag(e, el){
  if(!sbxEditing || e.button !== 0 || e.target.closest(".sbx-b")) return;
  e.preventDefault();
  const grid = $("sbxGrid"), area = document.querySelector(".area"), strip = e.currentTarget, r0 = el.getBoundingClientRect();
  const ox = e.clientX - r0.left, oy = e.clientY - r0.top;
  let tx = 0, ty = 0, lx = e.clientX, ly = e.clientY, cool = 0;
  grid.classList.add("dragging"); el.classList.add("lift"); strip.setPointerCapture(e.pointerId);
  const follow = () => { const r = el.getBoundingClientRect(); tx += lx - ox - r.left; ty += ly - oy - r.top; sbxShift(el, tx, ty); };
  const move = ev => {
    lx = ev.clientX; ly = ev.clientY;
    const ar = area.getBoundingClientRect();
    if(ly < ar.top + 40) area.scrollTop -= 16; else if(ly > ar.bottom - 40) area.scrollTop += 16;
    const over = Date.now() < cool ? null : [...grid.children].find(x => { if(x === el) return false; const r = x.getBoundingClientRect(); return lx >= r.left && lx <= r.right && ly >= r.top && ly <= r.bottom; });
    if(over){
      sbx.layouts[sbx.current] = sbxMove(sbxTiles(), +el.dataset.i, +over.dataset.i);
      sbxFlip(sbxPlace); cool = Date.now() + (parseFloat(sbxVar("--t-std")) || 0) + 60;    // no swapping back while the others glide
    }
    follow();
  };
  const up = () => {
    strip.removeEventListener("pointermove", move); strip.removeEventListener("pointerup", up); strip.removeEventListener("pointercancel", up);
    grid.classList.remove("dragging"); el.classList.remove("lift");
    const dur = parseFloat(sbxVar("--t-std")) || 0;
    if(dur && (tx || ty)) el.animate([{transform: `translate(${tx}px,${ty}px)`}, {transform: "none"}], {duration: dur, easing: sbxVar("--ease")});
    sbxShift(el, 0, 0); sbxSave();
  };
  strip.addEventListener("pointermove", move); strip.addEventListener("pointerup", up); strip.addEventListener("pointercancel", up);
}
// edit mode: drag the corner to resize, in whole columns and rows
function sbxResize(e, el){
  if(!sbxEditing || e.button !== 0) return;
  e.preventDefault(); e.stopPropagation();
  const grid = $("sbxGrid"), handle = e.currentTarget, t = sbxTiles()[+el.dataset.i], r0 = el.getBoundingClientRect(); if(!t) return;
  const colW = (grid.clientWidth - (SBX_COLS - 1) * SBX_GAP) / SBX_COLS, x0 = e.clientX, y0 = e.clientY;
  grid.classList.add("dragging"); el.classList.add("sizing"); handle.setPointerCapture(e.pointerId);
  const move = ev => {
    const w = sbxInt((r0.width + ev.clientX - x0 + SBX_GAP) / (colW + SBX_GAP), 2, SBX_COLS, t.w), h = sbxInt((r0.height + ev.clientY - y0 + SBX_GAP) / (SBX_ROW + SBX_GAP), 3, 40, t.h);
    if(w !== t.w || h !== t.h) sbxFlip(() => { if(h !== t.h) t.fixed = true; t.w = w; t.h = h; delete t.fit; sbxPlace(); });
  };
  const up = () => {
    handle.removeEventListener("pointermove", move); handle.removeEventListener("pointerup", up); handle.removeEventListener("pointercancel", up);
    grid.classList.remove("dragging"); el.classList.remove("sizing"); sbxSave();
  };
  handle.addEventListener("pointermove", move); handle.addEventListener("pointerup", up); handle.addEventListener("pointercancel", up);
}
// edit mode with the keyboard, on a tile's handle: arrows move it, Shift and arrows resize it, Delete removes it
function sbxGripKeys(e, el){
  const i = +el.dataset.i, tiles = sbxTiles(), t = tiles[i]; if(!t) return;
  const dir = {ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1}[e.key];
  if(e.key === "Delete" || e.key === "Backspace"){ e.preventDefault(); sbxRemove(i); return; }
  if(!dir) return;
  e.preventDefault();
  if(e.shiftKey){
    const across = e.key === "ArrowLeft" || e.key === "ArrowRight";
    sbxFlip(() => { if(across) t.w = sbxInt(t.w + dir, 2, SBX_COLS, t.w); else { t.h = sbxInt(t.h + dir, 3, 40, t.h); t.fixed = true; } delete t.fit; sbxPlace(); });
  } else if(i + dir >= 0 && i + dir < tiles.length){ sbx.layouts[sbx.current] = sbxMove(tiles, i, i + dir); sbxFlip(sbxPlace); }
  sbxSave();
}
// Add card: every card by page, for NQ, ES or both side by side
function sbxPick(on){
  dlgShow("sbxPick", on); if(!on) return;
  $("sbxQ").value = ""; sbxPickDraw(); $("sbxQ").focus();
}
const sbxWant = c => c.free ? [null] : sbxPickM === "NQ+ES" ? ["NQ", "ES"] : [sbxPickM];
function sbxPickDraw(){
  const q = $("sbxQ").value.trim().toLowerCase(), tiles = sbxTiles(), has = new Set(tiles.map(sbxId));
  document.querySelectorAll("#sbxPM button").forEach(b => { b.setAttribute("aria-checked", String(b.dataset.m === sbxPickM)); b.tabIndex = b.dataset.m === sbxPickM ? 0 : -1; });
  let html = "", last = "";
  for(const c of SBX_CARDS.filter(c => !q || (c.title + " " + c.pageName + " " + c.tldr).toLowerCase().includes(q))){
    if(c.page !== last){ html += `<div class="sbx-grp">${esc(c.pageName)}</div>`; last = c.page; }
    const miss = sbxWant(c).filter(m => !has.has(c.card + "|" + m)), full = !miss.length;
    html += `<button type="button" class="sbx-it${full ? " added" : ""}" data-c="${esc(c.card)}"${full ? ' aria-disabled="true"' : ""}><b>${esc(c.title)}</b>`
      + (c.tldr ? `<span>${esc(c.tldr)}</span>` : "") + `<i>${full ? "Added" : c.free ? "Add" : "Add " + miss.join(" + ")}</i></button>`;
  }
  $("sbxList").innerHTML = html || `<div class="expl">No card matches “${esc(q)}”.</div>`;
  $("sbxPickN").textContent = `${tiles.length} of ${SBX_MAX} tiles in ${sbx.current}`;
  [...$("sbxList").querySelectorAll(".sbx-it")].forEach(b => b.onclick = () => sbxAdd(b.dataset.c));
}
function sbxAdd(card){
  const c = sbxCard(card), tiles = sbxTiles(); if(!c) return;
  const has = new Set(tiles.map(sbxId)), want = sbxWant(c).filter(m => !has.has(card + "|" + m));
  if(!want.length) return;
  if(tiles.length + want.length > SBX_MAX){ toast(`A layout holds ${SBX_MAX} tiles: remove one first`); return; }
  const px = (DEFAULT_H.wide[c.view] || [])[c.ci];
  want.forEach(m => tiles.push({card, m, w: 6, h: sbxRows((px || 300) + SBX_STRIP), fit: true}));   // the usual height first, then the card's own once it has drawn
  sbxSave(); sbxDraw(); sbxPickDraw();
  want.forEach(m => { const el = sbxFrames.get(card + "|" + m); if(el){ el.classList.add("moved"); el.scrollIntoView({block: "nearest"}); } });
}
// a name or a pasted layout: one small box (never prompt())
function sbxAsk(o){
  $("sbxAskT").textContent = o.title; $("sbxAskHint").textContent = o.hint; $("sbxAskErr").textContent = "";
  $("sbxAskIn").hidden = !!o.area; $("sbxAskTa").hidden = !o.area;
  const f = o.area ? $("sbxAskTa") : $("sbxAskIn"); f.value = o.value || "";
  sbxAskOk = () => { const err = o.ok(f.value); if(err) $("sbxAskErr").textContent = err; else dlgShow("sbxAsk", false); };
  dlgShow("sbxAsk", true); f.focus(); f.select();
}
function sbxNewName(v){
  const n = sbxName(v);
  if(!n) return [null, "Give it a name."];
  if(sbxHas(sbx.layouts, n)) return [null, `There is a layout called ${n} already.`];
  if(Object.keys(sbx.layouts).length >= SBX_NAMES) return [null, `That is ${SBX_NAMES} layouts, the most this keeps: delete one first.`];
  return [n, ""];
}
function sbxMenu(a){
  sbxMenuShow(false);
  const name = sbx.current, tiles = sbxTiles(), known = new Set(SBX_CARDS.map(c => c.card));
  const go = n => { sbx.current = n; sbxSave(); sbxDraw(); };
  if(a === "new" || a === "dup") sbxAsk({title: a === "new" ? "New layout" : "Duplicate this layout", hint: "A name for it, up to 24 characters.", value: a === "new" ? "My layout" : sbxName(name.slice(0, 19) + " copy"),
    ok: v => { const [n, err] = sbxNewName(v); if(err) return err; sbx.layouts[n] = a === "new" ? [] : tiles.map(t => Object.assign({}, t)); go(n); }});
  else if(a === "rename" && !sbxHas(SBX_TPL, name)) sbxAsk({title: "Rename this layout", hint: "A new name, up to 24 characters.", value: name,
    ok: v => { if(sbxName(v) === name) return; const [n, err] = sbxNewName(v); if(err) return err;
      sbx.layouts = Object.fromEntries(Object.entries(sbx.layouts).map(([k, L]) => [k === name ? n : k, L])); go(n); }});
  else if(a === "reset" && sbxHas(SBX_TPL, name)){ const was = tiles; sbx.layouts[name] = sbxClean(SBX_TPL[name], known).tiles; sbxSave(); sbxFlip(sbxDraw);
    sbxUndo(`Reset ${name} to the template`, () => { sbx.layouts[name] = was; go(name); }); }
  else if(a === "delete" && !sbxHas(SBX_TPL, name)){ const was = tiles, order = Object.keys(sbx.layouts);
    delete sbx.layouts[name]; go("NQ + ES");
    sbxUndo(`Deleted the layout ${name}`, () => { if(sbxHas(sbx.layouts, name) || Object.keys(sbx.layouts).length >= SBX_NAMES) return;
      sbx.layouts[name] = was; sbx.layouts = Object.fromEntries(order.filter(k => sbxHas(sbx.layouts, k)).map(k => [k, sbx.layouts[k]])); go(name); }); }
  else if(a === "export") copyText(sbxExport(name, tiles), `Copied the ${name} layout as text: Import it on the other PC or site`);
  else if(a === "import") sbxAsk({title: "Import a layout", hint: "Paste the text that Copy as text gave you. It becomes a new layout.", area: true,
    ok: v => { const r = sbxImport(v, known, Object.keys(sbx.layouts)); if(r.error) return r.error;
      if(Object.keys(sbx.layouts).length >= SBX_NAMES) return `That is ${SBX_NAMES} layouts, the most this keeps: delete one first.`;
      sbx.layouts[r.name] = r.tiles; go(r.name);
      if(r.bad.length) toast(`Imported ${r.name}: left out ${r.bad.length} tile${r.bad.length === 1 ? "" : "s"} this site cannot show (${r.bad.slice(0, 3).join(", ")})`); }});
}
function sbxMenuShow(on){
  if(!sbx) return;
  $("sbxMenu").hidden = !on; $("sbxMore").setAttribute("aria-expanded", String(on));
  if(!on) return;
  const tpl = sbxHas(SBX_TPL, sbx.current);
  $("sbxMenu").querySelectorAll("[data-a]").forEach(b => { b.hidden = (b.dataset.a === "reset" && !tpl) || ((b.dataset.a === "rename" || b.dataset.a === "delete") && tpl); });
  $("sbxMenu").querySelector("[data-a]:not([hidden])").focus();
}
function sbxEscape(){ dlgShow("sbxPick", false); dlgShow("sbxAsk", false); sbxMenuShow(false); }
$("sbxEdit").onclick = () => { sbxEditing = !sbxEditing; sbxDraw(); };
$("sbxAdd").onclick = () => sbxPick(true);
$("sbxMore").onclick = e => { e.stopPropagation(); sbxMenuShow($("sbxMenu").hidden); };
$("sbxMenu").querySelectorAll("[data-a]").forEach(b => b.onclick = () => sbxMenu(b.dataset.a));
$("sbxMenu").addEventListener("keydown", e => {
  const bs = [...$("sbxMenu").querySelectorAll("[data-a]:not([hidden])")], i = bs.indexOf(document.activeElement);
  if(e.key === "ArrowDown" || e.key === "ArrowUp"){ e.preventDefault(); bs[(i + (e.key === "ArrowDown" ? 1 : -1) + bs.length) % bs.length].focus(); }
});
document.addEventListener("click", e => { if(!$("sbxMenu").hidden && !e.target.closest(".sbx-more")) sbxMenuShow(false); });
document.querySelectorAll("#sbxEmpty [data-tpl]").forEach(b => b.onclick = () => { sbx.layouts[sbx.current] = sbxClean(SBX_TPL[b.dataset.tpl], new Set(SBX_CARDS.map(c => c.card))).tiles; sbxSave(); sbxDraw(); });
$("sbxEmptyAdd").onclick = () => sbxPick(true);
$("sbxPickX").onclick = $("sbxPickDone").onclick = () => sbxPick(false);
$("sbxPick").onclick = e => { if(e.target === $("sbxPick")) sbxPick(false); };
$("sbxQ").addEventListener("input", sbxPickDraw);
$("sbxQ").addEventListener("keydown", e => { if(e.key === "ArrowDown"){ const b = $("sbxList").querySelector(".sbx-it"); if(b){ e.preventDefault(); b.focus(); } } });
$("sbxList").addEventListener("keydown", e => {
  if(e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
  const bs = [...$("sbxList").querySelectorAll(".sbx-it")], i = bs.indexOf(document.activeElement); e.preventDefault();
  if(e.key === "ArrowUp" && i <= 0) $("sbxQ").focus(); else (bs[Math.min(bs.length - 1, i + (e.key === "ArrowDown" ? 1 : -1))] || bs[0]).focus();
});
document.querySelectorAll("#sbxPM button").forEach(b => b.onclick = () => { sbxPickM = b.dataset.m; sbxPickDraw(); });
radioKeys($("sbxPM"), b => { sbxPickM = b.dataset.m; sbxPickDraw(); });
$("sbxAskOk").onclick = () => sbxAskOk && sbxAskOk();
$("sbxAskNo").onclick = $("sbxAskX").onclick = () => dlgShow("sbxAsk", false);
$("sbxAsk").onclick = e => { if(e.target === $("sbxAsk")) dlgShow("sbxAsk", false); };
$("sbxAskIn").addEventListener("keydown", e => { if(e.key === "Enter"){ e.preventDefault(); if(sbxAskOk) sbxAskOk(); } });
// a real change of width (the window, the sidebar) lets each tile you have not sized by hand fit its card again, once
let sbxGW = 0;
new ResizeObserver(() => {
  if(!sbx || page !== "sandbox") return;
  const w = $("sbxGrid").clientWidth; sbxPlace();
  if(sbxGW && Math.abs(w - sbxGW) > 40) for(const el of sbxFrames.values()) el._refit = true;
  sbxGW = w;
}).observe($("sbxGrid"));
// the page that holds the tiles: one request answers every tile that asks for the same address within 10 s, so eight
// tiles cost about what one page costs; a tile's "?", links and keys act in this window
const sbxShare = new Map();
function sbxFetch(url, fresh){
  const now = Date.now(), c = sbxShare.get(url);
  if(c && now - c.t < 10000) return c.p;
  for(const [k, v] of sbxShare) if(now - v.t >= 10000) sbxShare.delete(k);
  const p = (fresh ? fetchOwn(url) : fetch(url)).then(async r => ({status: r.status, text: await r.text(), type: r.headers.get("content-type") || ""}));
  sbxShare.set(url, {t: now, p});
  p.catch(() => { if(sbxShare.get(url) && sbxShare.get(url).p === p) sbxShare.delete(url); });
  return p;
}
if(!EMBED) window.__intraq = {v: 1, fetch: sbxFetch, report: sbxReport, shown: () => page === "sandbox",
  explain: (k, m, p) => exKey === k && exTile === (m || "") + "|" + (p || "") ? closeExplain() : openExplain(k, m, p),
  open: (p, m) => { if(m && m !== market) setMarket(m); setPage(p); },
  lesson: id => openLesson(id), glossary: t => openGlossary(t), key: k => onKeys(Object.assign({preventDefault(){}}, k))};
// ---------- Sandbox: inside a tile (?embed=): the card alone
let emCard = null, emQuiet = null;
const EM_FILL = ["heatmap.heatmap"];       // cards whose chart height follows the window: in a tile it follows the tile
function tileTell(o){
  if(!TILE || !emCard) return;
  const off = emCard.hidden || !!emCard.closest(".em-path[hidden]");       // hidden by its page, itself or a part around it
  try { TILE.report(window.frameElement, Object.assign({h: Math.ceil((off ? emQuiet : emCard).getBoundingClientRect().height), fill: emCard.classList.contains("em-fill"),
    busy: [...emCard.querySelectorAll(".skeleton")].some(k => k.offsetParent), asof: data && data.now}, o)); } catch(e){}
}
function embedStart(){
  document.documentElement.classList.add("embed");
  const card = document.querySelector(`[data-card="${EMBED.card}"]`), v = $(EMBED.page + "View");
  if(!card || !v || !v.contains(card)){
    document.querySelector(".term").classList.add("em-hide");
    document.body.insertAdjacentHTML("beforeend", `<div class="em-gone">${stateHtml("empty", "This card is not on its page any more", "Remove the tile, or add the card again from Add card.")}</div>`);
    return;
  }
  // every element beside the path from the shell to the card is hidden; a closed fold on the path opens
  for(let el = card; el.parentElement && el !== document.body; el = el.parentElement){
    if(el.tagName === "DETAILS") el.open = true;
    if(el !== card) el.classList.add("em-path");
    [...el.parentElement.children].forEach(s => { if(s !== el) s.classList.add("em-hide"); });
    if(el.parentElement.classList.contains("term")) break;
  }
  card.classList.add("em-card"); emCard = card;
  if(EM_FILL.includes(EMBED.card)) card.classList.add("em-fill");     // its chart takes the tile's height
  // a card its page shows only when it has something (a record that has not started, no flow today, the calendar
  // beside a weekly recap) says so in the tile
  card.insertAdjacentHTML("afterend", `<div class="em-quiet">${stateHtml("empty", "Nothing to show yet", "Its page shows this card only when it has something to show. The tile fills in by itself when it does.")}</div>`);
  emQuiet = card.nextElementSibling;
  if(TILE){ const ro = new ResizeObserver(() => tileTell({})); ro.observe(card); ro.observe(emQuiet); }
  addEventListener("storage", e => {            // the main window's theme, look, notes and chart colours follow into the tile
    if(e.key === "gex.theme" && e.newValue) setTheme(e.newValue);
    else if(e.key === "gex.ui" && e.newValue) setUi(e.newValue);
    else if(e.key === "gex.notes") setNotes(e.newValue === "1");
    else if(e.key === "gex.chart"){ try { chartSet = Object.assign({}, CHART_DEF, JSON.parse(e.newValue || "{}")); } catch(err){} chartSetApply(); }
  });
}

// the app window (gexpro/window.py): the local service stops a few minutes after the last window closes
if(!STATIC && !EMBED){ const beat = () => fetch("/api/heartbeat", {cache: "no-store"}).catch(() => {}); beat(); setInterval(beat, 15000); }

// installable app: the service worker (network first) lets phones add INTRAQ to the home screen
if(!EMBED && "serviceWorker" in navigator && (location.protocol === "https:" || /^(127\.0\.0\.1|localhost)$/.test(location.hostname)))
  navigator.serviceWorker.register("sw.js").catch(() => {});

setPage(EMBED ? EMBED.page : page);
if(EMBED) embedStart();
load();
loadNews();
loadPosts();
loadQuotes();
// coming back to the tab (or waking the laptop) pulls everything at once instead of waiting for the timers
let lastPull = Date.now();
function refreshAll(){
  lastPull = Date.now();
  load(); loadQuotes(); loadNews(); loadPosts();
  if(page === "screener") loadScreener();
  if(page === "heatmap") loadHeatmap();
  if(page === "cockpit") loadCockpit();
  if(page === "briefings") loadBriefings();
  if(page === "track") loadTrack();
}
document.addEventListener("visibilitychange", () => { if(!document.hidden && Date.now() - lastPull > 30000) refreshAll(); });
if(TILE) window.tileWake = () => { tickClock(); if(Date.now() - lastPull > 30000) refreshAll(); };     // the Sandbox is on screen again
setInterval(loadQuotes, STATIC ? 5 * 60 * 1000 : 60 * 1000);   // the hosted copy refreshes with each site build
setInterval(load, STATIC ? 60000 : 20000);
{ const draw = render; render = function(){ draw(); showChanges(); settle(); }; }      // every render: what changed, then the heights
setInterval(loadPosts, 2 * 60 * 1000);                     // the service itself re-fetches at most every 5 min
setInterval(loadNews, 10 * 60 * 1000);                      // the service itself re-fetches at most every 30 min
loadSources(); setInterval(loadSources, 5 * 60 * 1000);   // keeps the red dot on Data health current
setInterval(() => { if(page === "news") renderNews(); }, 60000);   // keep countdowns current
setInterval(() => { if(page === "briefings") loadBriefings(); }, STATIC ? 5 * 60 * 1000 : 60000);
setInterval(() => { if(page === "indicator") loadIndicator(); }, STATIC ? 5 * 60 * 1000 : 15000);   // pick up code edits
window.addEventListener("resize", () => { if(data) render(); if(page === "track") renderTrack(); });
setInterval(() => { if(page === "track") loadTrack(); }, 5 * 60 * 1000);
setInterval(() => { if(page === "screener") loadScreener(); }, STATIC ? 5 * 60 * 1000 : 2 * 60 * 1000);
setInterval(() => { if(page === "heatmap") loadHeatmap(); }, STATIC ? 5 * 60 * 1000 : 60 * 1000);
setInterval(() => { if(page === "cockpit") loadCockpit(); }, STATIC ? 5 * 60 * 1000 : 15 * 1000);   // as live as the free data gets: Yahoo refreshes about every minute
setInterval(() => { if(page === "cockpit" && !STATIC) loadQuotes().then(() => data && renderCockpit()); }, 15 * 1000);
