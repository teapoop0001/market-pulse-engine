/* Market Pulse app: reads data/feed.json (written by market_pulse.py every 30 minutes) and shows four views:
   Live (top + newest stories), Sections (each report's latest brief, stories and deals), Deals (partnerships, mergers,
   contracts, funding across all sections) and Markets (live quotes). Refreshes itself every 5 minutes. */
(function () {
  "use strict";
  var FEED_URL = "data/feed.json";
  var REFRESH_MS = 5 * 60 * 1000;
  var APP_VERSION = "mp-shell-138";                  // kept equal to sw.js VERSION (publish_app.py syncs it)
  var TYPE_LABEL = { ma: "Mergers & acquisitions", partner: "Partnerships & collaborations", contract: "Contracts & awards",
                     funding: "Funding & listings", other: "Other deals" };
  var TYPE_SHORT = { ma: "M&A", partner: "Partnerships", contract: "Contracts", funding: "Funding", other: "Other" };
  var S = { feed: null, error: null, loading: false, view: "live", sec: null, period: null, liveSec: "all",
            dealType: "all", dealSec: "all", subTab: {}, liveShown: 40, openTypes: {}, investList: "ideas" };
  var app = document.getElementById("app");

  // ---------- helpers
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function ago(iso) {
    if (!iso) return "";
    var m = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
    if (m < 1) return "just now"; if (m < 60) return m + " min ago";
    var h = Math.round(m / 60); if (h < 24) return h + " h ago";
    var d = Math.round(h / 24); return d < 30 ? d + " d ago" : new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" });
  }
  function clock(iso) { return new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }); }
  function secById(id) { return (S.feed && S.feed.sections.filter(function (s) { return s.id === id; })[0]) || null; }
  function secLabel(id) { var s = secById(id); return s ? s.label : (id === "main" ? "Markets" : id); }
  function secTag(id) { return '<span class="sec-tag"><span class="dot" style="--sec:var(--sec-' + esc(id) + ')"></span>' + esc(secLabel(id)) + "</span>"; }
  function pct(v) {
    if (v == null) return '<span class="flat">–</span>';
    var cls = v > 0 ? "up" : v < 0 ? "down" : "flat", arrow = v > 0 ? "▲" : v < 0 ? "▼" : "";
    return '<span class="' + cls + '">' + arrow + " " + Math.abs(v).toFixed(2) + "%</span>";
  }
  function price(v) {
    if (v == null) return "–";
    var a = Math.abs(v);
    if (a === 0) return "0";
    if (a >= 1000) return v.toLocaleString(undefined, { maximumFractionDigits: 0 });
    if (a >= 1) return v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    var dec = Math.min(14, Math.max(2, 3 - Math.floor(Math.log10(a))));   // 4 significant digits under $1
    return v.toFixed(dec).replace(/(\.\d*?[1-9])0+$/, "$1");
  }

  // ---------- brief markdown (headings, lists, tables, bold, links, status tags)
  function inline(s) {
    s = esc(s);
    s = s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    s = s.replace(/\[(confirmed[^\]]*|reported[^\]]*|claimed[^\]]*)\]/gi, function (m, t) {
      var k = /^confirmed/i.test(t) ? "confirmed" : /^claimed/i.test(t) ? "claimed" : "reported";
      return '<span class="st ' + k + '">' + t + "</span>"; });
    s = s.replace(/^(Speculation|Claimed|Unverified|Unconfirmed):/, '<span class="lab">$1:</span>');
    return s;
  }
  function md(text) {
    var out = [], list = null, table = [];
    function closeList() { if (list) { out.push("</" + list + ">"); list = null; } }
    function flushTable() {
      var rows = table.filter(function (r) { return !/^\|?[\s:|-]+\|?$/.test(r); });
      if (rows.length) {
        var cells = rows.map(function (r) { return r.trim().replace(/^\||\|$/g, "").split("|").map(function (c) { return inline(c.trim()); }); });
        out.push('<div class="tbl"><table><tr>' + cells[0].map(function (c) { return "<th>" + c + "</th>"; }).join("") + "</tr>" +
          cells.slice(1).map(function (r) { return "<tr>" + r.map(function (c) { return "<td>" + c + "</td>"; }).join("") + "</tr>"; }).join("") + "</table></div>");
      }
      table = [];
    }
    String(text || "").split(/\r?\n/).forEach(function (line) {
      var t = line.trim(), m;
      if (/^\|/.test(t)) { closeList(); table.push(t); return; }
      if (table.length) flushTable();
      if ((m = t.match(/^(#{1,4})\s+(.*)/))) {
        closeList();
        if (m[1].length === 1) return;                       // the brief's own title; the view has one
        out.push(m[1].length === 2 ? "<h3>" + inline(m[2]) + "</h3>" : "<h4>" + inline(m[2]) + "</h4>"); return;
      }
      if ((m = t.match(/^[-*]\s+(.*)/)) || (m = t.match(/^\d+[.)]\s+(.*)/))) {
        var kind = /^\d/.test(t) ? "ol" : "ul";
        if (list !== kind) { closeList(); out.push("<" + kind + ">"); list = kind; }
        out.push("<li>" + inline(m[1]) + "</li>"); return;
      }
      closeList();
      if (t) out.push("<p>" + inline(t) + "</p>");
    });
    if (table.length) flushTable();
    closeList();
    return out.join("");
  }

  // ---------- pieces
  function storyLi(s, showSec) {
    var meta = [];
    if (showSec) meta.push(secTag(s.sec));
    (s.tk || []).forEach(function (t) { meta.push('<span class="tk">' + esc(t) + "</span>"); });
    meta.push("<span>" + esc(s.s) + "</span>");
    if (s.p) meta.push("<span>" + ago(s.p) + "</span>");
    if (s.n > 1) meta.push("<span>" + s.n + " outlets</span>");
    if (s.niche) meta.push('<span class="badge niche">niche</span>');
    if (s.rumor) meta.push('<span class="badge rumor">unverified</span>');
    return '<li><a class="story-t" href="' + esc(s.u) + '" target="_blank" rel="noopener">' + esc(s.t) + "</a>" +
      (s.sum ? '<div class="story-sum">' + esc(s.sum) + "</div>" : "") + '<div class="meta">' + meta.join("") + "</div></li>";
  }
  function dealLi(d, secId) {
    var meta = [];
    if (secId) meta.push(secTag(secId));
    meta.push('<span class="badge ' + (d.kind === "talk" ? "talk" : "deal") + '">' + (d.kind === "talk" ? "TALK" : "DEAL") + "</span>");
    meta.push('<span class="type">' + esc(TYPE_SHORT[d.type] || d.type) + "</span>");
    (d.tickers || []).slice(0, 3).forEach(function (t) { meta.push('<span class="tk">' + esc(t) + "</span>"); });
    meta.push("<span>" + esc(d.source) + "</span>");
    if (d.date) meta.push("<span>" + esc(new Date(d.date + "T12:00:00").toLocaleDateString([], { month: "short", day: "numeric" })) + "</span>");
    if (d.outlets > 1) meta.push("<span>" + d.outlets + " outlets</span>");
    var title = d.link ? '<a class="story-t" href="' + esc(d.link) + '" target="_blank" rel="noopener">' + esc(d.title) + "</a>"
                       : '<span class="story-t">' + esc(d.title) + "</span>";
    return '<li class="deal-row">' + title + '<div class="meta">' + meta.join("") + "</div></li>";
  }
  function chip(key, label, pressed, extra, n) {
    return '<button type="button" class="chip-btn" data-' + key + '="' + esc(extra) + '" aria-pressed="' + pressed + '">' + label +
      (n != null ? ' <span class="n">' + n + "</span>" : "") + "</button>";
  }

  // ---------- category ring (3D carousel: drag / swipe to rotate, the front card pops out, the rest fade around the back;
  // tap a side card to bring it forward, tap the front card to open that section). Cards come from the feed's
  // sections, so a new Market Pulse section appears on the ring automatically.
  var WHEEL_SHORT = { main: "Markets", crypto_market: "Crypto", crypto_gaming: "Crypto Gaming", take_two: "Take-Two", frontier: "Frontier",
                      magnets: "Magnets", cyber: "Cyber", quantum: "Quantum", banks: "Banks", global: "Important" };
  var CARD_W = 118;
  var W = { angle: 0, vel: 0, raf: 0, spinning: false, drag: null };
  // the Invest screen's data (data/invest.json) loads the first time Invest is opened, and again when it changes
  function investData() {
    if (S.feed && S.feed.invest) return S.feed.invest;          // older feed format carried it inline
    var at = S.feed && S.feed.invest_at;
    if (S.invest && S.investAt === at) return S.invest;
    if (!S.investLoading && at) {
      S.investLoading = true;
      fetch("data/invest.json", { cache: "no-cache" }).then(function (r) { if (!r.ok) throw new Error("server said " + r.status); return r.json(); })
        .then(function (j) { S.invest = j; S.investAt = at; }).catch(function () { S.investAt = at; })
        .then(function () { S.investLoading = false; if (S.view === "invest") render(); });
    }
    return S.invest || null;
  }
  function investCounts() {
    var c = {}, v = investData();
    (v && v.all || []).forEach(function (r) { (r.secs || [r.sec]).forEach(function (x) { c[x] = (c[x] || 0) + 1; }); });
    if (v && v.crypto && v.crypto.length) c.crypto = v.crypto.length;
    return c;
  }
  function ringMode() { return S.view === "invest" ? "invest" : "live"; }
  function ringSel() { return ringMode() === "invest" ? (S.investSec || "all") : (S.liveSec || "all"); }
  function wheelItems() {
    var inv = ringMode() === "invest", counts = inv ? investCounts() : null;
    var items = [{ id: "all", label: inv ? "All sections" : "All news", full: inv ? "All sections" : "All news" }];
    (S.feed ? S.feed.sections : []).forEach(function (s) {
      if (inv && !counts[s.id]) return;                 // only sections that have screened companies
      items.push({ id: s.id, label: WHEEL_SHORT[s.id] || s.label.split(/[ :&-]+/).slice(0, 2).join(" "), full: s.label });
      if (!inv && s.money && s.money.series && s.money.series.length)   // the bank section's own sub-section
        items.push({ id: "bankmoney", color: "banks", label: "Money & BSI", full: "Money & BSI",
                     rc: "BSI · 13F", sub: true });
      if (!inv && s.bis)
        items.push({ id: "bankbis", color: "banks", label: "BIS & tokens", full: "BIS & tokenisation", rc: "BIS · CBDC", sub: true });
    });
    if (inv && counts.crypto) items.splice(1, 0, { id: "crypto", label: "Crypto", full: "Crypto" });   // crypto on its own
    return items;
  }
  function ringAngleForSelection() {
    var i = wheelItems().map(function (x) { return x.id; }).indexOf(ringSel());
    return (i < 0 ? 0 : i) * seg();
  }
  function seg() { return 360 / wheelItems().length; }
  function radius() { var n = wheelItems().length; return Math.round((CARD_W + 8) / (2 * Math.tan(Math.PI / n))); }
  function wheelIndex() { var n = wheelItems().length; return ((Math.round(W.angle / seg()) % n) + n) % n; }
  function wheelHtml(counts, unit, total) {
    var items = wheelItems();
    return '<div class="ring-wrap"><div class="ring-stage" id="ring-stage" role="listbox" aria-label="Sections. Drag sideways to rotate; tap the front card to open it.">' +
      '<div class="ring3d" id="ring3d">' + items.map(function (it, i) {
        var n = it.id === "all" ? total : (counts[it.id] || 0);
        return '<div class="rcard' + (it.sub ? " rsub" : "") + '" role="option" data-card="' + i + '" style="--sec:var(--sec-' + (it.color || it.id) + ')"><span class="band"></span>' +
          '<span class="rl">' + esc(it.label) + '</span><span class="rc">' + (it.rc || n + " " + unit) + "</span></div>";
      }).join("") + "</div></div>" +
      '<div class="ring-keys"><button type="button" class="icon-btn" data-step="-1" aria-label="Previous section">‹</button>' +
      '<button type="button" class="icon-btn" data-step="1" aria-label="Next section">›</button></div></div>';
  }
  function wheelSet(a) {
    W.angle = a;
    var ring = document.getElementById("ring3d");
    if (!ring) return;
    var s = seg(), R = radius(), cards = ring.children;
    ring.style.transform = "translateZ(" + (-R) + "px) rotateY(" + (-a) + "deg)";
    for (var i = 0; i < cards.length; i++) {
      var d = ((i * s - a) % 360 + 540) % 360 - 180;            // this card's angle from the front, -180..180
      var near = Math.max(0, 1 - Math.abs(d) / s);              // 1 at the front, 0 one card away
      var c = Math.cos(d * Math.PI / 180), depth = (c + 1) / 2;  // 1 front .. 0 back
      cards[i].style.transform = "rotateY(" + (i * s) + "deg) translateZ(" + (R + 22 * near) + "px) scale(" + (0.82 + 0.24 * near).toFixed(3) + ")";
      cards[i].style.opacity = (0.08 + 0.92 * Math.pow(depth, 2.2)).toFixed(3);
      cards[i].classList.toggle("front", Math.abs(d) < s / 2);
      cards[i].setAttribute("aria-selected", Math.abs(d) < s / 2 ? "true" : "false");
    }
  }
  function wheelSettle() {
    W.spinning = false;
    var it = wheelItems()[wheelIndex()], id = it ? it.id : "all";
    if (ringMode() === "invest") { S.investSec = id; S.investShown = 15; }
    else { S.liveSec = id; S.liveShown = 40; }
    render();
  }
  function wheelAnimateTo(target, ms) {
    cancelAnimationFrame(W.raf);
    var start = W.angle, t0 = performance.now();
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) ms = 1;
    W.spinning = true;
    (function step(now) {
      var p = Math.min(1, (now - t0) / ms), e = 1 - Math.pow(1 - p, 3);
      wheelSet(start + (target - start) * e);
      if (p < 1) W.raf = requestAnimationFrame(step); else wheelSettle();
    })(t0);
  }
  function wheelGoTo(i) {                               // shortest way round to card i
    var target = i * seg(), d = ((target - W.angle) % 360 + 540) % 360 - 180;
    wheelAnimateTo(W.angle + d, 520);
  }
  function wheelCoast() {
    W.spinning = true;
    (function step() {
      W.vel *= 0.94;
      wheelSet(W.angle + W.vel);
      if (Math.abs(W.vel) > 0.15) W.raf = requestAnimationFrame(step);
      else wheelAnimateTo(Math.round(W.angle / seg()) * seg(), 320);
    })();
  }
  app.addEventListener("pointerdown", function (e) {
    var stage = e.target.closest && e.target.closest("#ring-stage");
    if (!stage) return;
    cancelAnimationFrame(W.raf);
    W.drag = { x: e.clientX, t: performance.now(), moved: 0, stage: stage, card: e.target.closest(".rcard") };
    W.vel = 0;
    stage.setPointerCapture(e.pointerId);
  });
  app.addEventListener("pointermove", function (e) {
    if (!W.drag) return;
    var dx = e.clientX - W.drag.x, now = performance.now(), da = -dx * seg() / (CARD_W + 8);
    W.drag.moved += Math.abs(dx);
    W.vel = da / Math.max(8, now - W.drag.t) * 16;
    W.drag.x = e.clientX; W.drag.t = now;
    if (W.drag.moved > 4) W.spinning = true;
    wheelSet(W.angle + da);
  });
  function endDrag() {
    if (!W.drag) return;
    var dr = W.drag; W.drag = null;
    if (dr.moved <= 4) {                                  // a tap
      W.spinning = false;
      if (!dr.card) return;
      var i = +dr.card.dataset.card;
      if (i === wheelIndex()) { var it = wheelItems()[i]; if (ringMode() === "live") location.hash = it.id === "all" ? "#live" : it.id === "bankmoney" ? "#s-banks/money" : it.id === "bankbis" ? "#s-banks/bis" : "#s-" + it.id; }
      else wheelGoTo(i);
      return;
    }
    if (Math.abs(W.vel) > 0.8) wheelCoast(); else wheelAnimateTo(Math.round(W.angle / seg()) * seg(), 260);
  }
  app.addEventListener("pointerup", endDrag);
  app.addEventListener("pointercancel", endDrag);
  app.addEventListener("lostpointercapture", function () { if (W.drag) endDrag(); });   // the wheel re-rendered under the finger
  window.addEventListener("orientationchange", function () { W.drag = null; });

  // ---------- views
  function viewLive() {
    var f = S.feed, sec = S.liveSec;
    var counts = {};
    f.live.stream.forEach(function (s) { counts[s.sec] = (counts[s.sec] || 0) + 1; });
    var chips = chip("live", "All", sec === "all", "all", f.live.stream.length) +
      f.sections.filter(function (s) { return counts[s.id]; }).map(function (s) {
        return chip("live", '<span class="dot" style="--sec:var(--sec-' + s.id + ')"></span>' + esc(s.label), sec === s.id, s.id, counts[s.id]); }).join("");
    var pick = function (arr) { return sec === "all" ? arr : arr.filter(function (s) { return s.sec === sec; }); };
    var top = pick(f.live.top), stream = pick(f.live.stream);
    var cur = wheelItems()[wheelIndex()] || { id: "all", label: "All news" };
    var banks = secById("banks");
    var bankTabs = banks && banks.money && banks.money.series && banks.money.series.length && (sec === "banks" || sec === "bankmoney" || sec === "bankbis") ?
      '<div class="subtabs" role="tablist" aria-label="Bank Collapses & Breaches sub-sections">' +
      [["banks", "Collapses & breaches"], ["bankmoney", "Money & BSI"]].concat(banks.bis ? [["bankbis", "BIS & tokenisation"]] : []).map(function (t) {
        return '<button type="button" role="tab" class="chip-btn" data-live="' + t[0] + '" aria-selected="' + (sec === t[0]) + '" aria-pressed="' + (sec === t[0]) + '">' + t[1] + "</button>";
      }).join("") + "</div>" : "";
    if (sec === "bankbis" && banks && banks.bis) {
      return wheelHtml(counts, "today", f.live.stream.length) +
        '<div class="wheel-pick"><p class="wheel-now" aria-live="polite"><span class="dot" style="--sec:var(--sec-banks)"></span>BIS &amp; tokenisation' +
        ' <span class="n">' + (banks.bis.projects || []).filter(function (p) { return p.chain; }).length + " blockchain projects</span></p>" +
        '<button type="button" class="open-sec" data-go="#s-banks/bis">Open in Bank Collapses &amp; Breaches ›</button></div>' + bankTabs + bisHtml(banks.bis);
    }
    if (sec === "bankmoney" && banks && banks.money) {
      var fm = banks.money.f13 || {};
      return wheelHtml(counts, "today", f.live.stream.length) +
        '<div class="wheel-pick"><p class="wheel-now" aria-live="polite"><span class="dot" style="--sec:var(--sec-banks)"></span>Money &amp; BSI' +
        ' <span class="n">' + banks.money.series.length + " data series" + (fm.managers ? " · " + fm.managers.length + " bank filings" : "") + "</span></p>" +
        '<button type="button" class="open-sec" data-go="#s-banks/money">Open in Bank Collapses &amp; Breaches ›</button></div>' +
        bankTabs + moneyHtml(banks.money);
    }
    return wheelHtml(counts, "today", f.live.stream.length) +
      '<div class="wheel-pick"><p class="wheel-now" aria-live="polite"><span class="dot" style="--sec:var(--sec-' + esc(cur.id) + ')"></span>' + esc(cur.full) +
      ' <span class="n">' + (cur.id === "all" ? f.live.stream.length : (counts[cur.id] || 0)) + " stories today</span></p>" +
      (cur.id !== "all" ? '<button type="button" class="open-sec" data-go="#s-' + esc(cur.id) + '">Open ' + esc(cur.full) + " ›</button>" : "") + "</div>" +
      bankTabs +
      "<section><h3 class=\"k\">Most important right now</h3>" +
      (top.length ? '<ol class="list">' + top.map(function (s) { return storyLi(s, sec === "all"); }).join("") + "</ol>" : '<p class="empty">Nothing ranked here in the last 24 hours.</p>') +
      "</section><section><h3 class=\"k\">Newest first</h3>" +
      (stream.length ? '<ol class="list">' + stream.slice(0, S.liveShown).map(function (s) { return storyLi(s, sec === "all"); }).join("") + "</ol>" +
        (stream.length > S.liveShown ? '<button type="button" class="more" data-more="1">Show ' + Math.min(40, stream.length - S.liveShown) + " more</button>" : "")
        : '<p class="empty">No stories in the last 24 hours.</p>') + "</section>";
  }

  function viewSections() {
    return '<div><h2 class="v">Sections</h2><p class="lede">Each section has its own report, written after every run. Tap one for its latest brief, stories and deals.</p></div>' +
      '<div class="cards">' + S.feed.sections.map(function (s) {
        var dates = Object.keys(s.briefs).map(function (p) { return s.briefs[p].date; }).sort().reverse();
        var q = s.quotes.filter(function (x) { return x.last != null; }).slice(0, 3);
        return '<a class="card" href="#s-' + esc(s.id) + '"><div class="card-h"><span class="dot" style="--sec:var(--sec-' + s.id + ')"></span>' + esc(s.label) +
          '<span class="go" aria-hidden="true">›</span></div><p>' + esc(s.subtitle) + "</p>" +
          (q.length ? '<div class="mini">' + q.map(function (x) { return "<span><b>" + esc(x.symbol) + "</b> " + pct(x.chg) + "</span>"; }).join("") + "</div>" : "") +
          '<p class="note">' + (dates.length ? "Latest brief " + esc(dates[0]) : "No brief yet") + " · " + s.stories.length + " stories · " + s.deals.length + " deals tracked</p></a>";
      }).join("") + '<a class="card" href="#hearings"><div class="card-h"><span class="dot" style="--sec:#8fd3ff"></span>Congress &amp; Macro' +
      '<span class="go" aria-hidden="true">›</span></div><p>Fed meetings, CPI, jobs and GDP dates, congressional hearings, and live hearing video you can watch here.</p>' +
      '<p class="note">' + (HR.d ? HR.d.events.length + " upcoming · " + HR.d.live.length + " live now" : "Calendar and live video") + "</p></a></div>";
  }


  // ---------- bank money tracker (Banks section): BSI, money moves, what the big banks are buying
  function bigMoney(v, cur) {
    if (v == null) return "–";
    var a = Math.abs(v), sym = cur === "EUR" ? "€" : "$", sg = v < 0 ? "-" : "";
    return sg + sym + (a >= 1e12 ? (a / 1e12).toFixed(2) + "T" : a >= 1e9 ? (a / 1e9).toFixed(1) + "B" : a >= 1e6 ? (a / 1e6).toFixed(0) + "M" : a.toFixed(0));
  }
  function spark(pts) {
    if (!pts || pts.length < 2) return "";
    var lo = Math.min.apply(null, pts), hi = Math.max.apply(null, pts), w = 120, h = 30, r = hi - lo || 1;
    var d = pts.map(function (v, i) { return (i ? "L" : "M") + (i / (pts.length - 1) * w).toFixed(1) + "," + (h - 2 - (v - lo) / r * (h - 4)).toFixed(1); }).join("");
    var up = pts[pts.length - 1] >= pts[0];
    return '<svg class="spark" viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none" aria-hidden="true"><path d="' + d + '" class="' + (up ? "up" : "down") + '"/></svg>';
  }
  function mchg(r, k, label) {
    var v = r[k];
    if (v == null) return "";
    var txt = r.rate ? (v > 0 ? "+" : "") + v.toFixed(2) + " pt" : (v > 0 ? "+" : "") + bigMoney(v, r.cur);
    var p = r[k + "_pct"];
    return "<span><i>" + label + '</i> <b class="' + (v > 0 ? "up" : v < 0 ? "down" : "flat") + '">' + txt + "</b>" +
      (p != null ? " <em>" + (p > 0 ? "+" : "") + p.toFixed(1) + "%</em>" : "") + "</span>";
  }
  function mTile(r) {
    var per = { day: "day", week: "week", month: "month", quarter: "quarter" }[r.freq] || "release";
    return '<li class="mtile"><div class="mt-l">' + esc(r.label) + '</div><div class="mt-v">' +
      (r.rate ? r.value.toFixed(2) + "%" : bigMoney(r.value, r.cur)) + "</div>" + spark(r.spark) +
      '<div class="mt-c">' + mchg(r, "chg", "1 " + per) + mchg(r, "chg_1m", "4 wk") + mchg(r, "chg_1y", "1 yr") + "</div>" +
      '<div class="mt-w">' + esc(r.why) + " · " + esc(new Date(r.date + "T12:00:00").toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" })) + "</div></li>";
  }
  function f13Row(x) {
    var tag = { "new": "NEW", exit: "SOLD OUT", add: "ADD", cut: "CUT" }[x.kind] || "";
    return "<li>" + (x.tk ? "<b>" + esc(x.tk) + "</b> " : "") + '<span class="fn">' + esc(x.name) + '</span><span class="badge' + (x.kind === "new" || x.kind === "exit" ? " rumor" : "") + '">' + tag +
      '</span><span class="' + (x.flow > 0 ? "up" : "down") + '">' + (x.flow > 0 ? "+" : "") + bigMoney(x.flow) + "</span></li>";
  }
  // ---------- Banks > BIS & tokenisation (pulse/bis.py): the BIS, central banks, and the banks building on blockchain
  function bisHtml(b) {
    if (!b) return '<p class="empty">BIS data loads with the next update.</p>';
    var st = b.stats || {}, out = '<p class="note">The Bank for International Settlements (BIS) is the central banks’ bank: it runs their research, sets the Basel bank rules (through the Basel Committee it hosts) and builds tokenisation and CBDC prototypes with central and commercial banks in its Innovation Hub. Here’s what it’s reporting and building, and what the central banks it serves are doing.</p>';
    function dt(d) { return esc(String(d || "").replace(/^(\d{4})-(\d{2})-(\d{2}).*$/, "$1-$2-$3")); }
    function feedLi(f) {
      return '<li class="story"><a href="' + esc(f.u) + '" target="_blank" rel="noopener"><span class="t">' + esc(f.t) + '</span></a><span class="meta">' +
        (f.chain ? '<span class="lbadge found">TOKENISATION / CRYPTO</span> ' : "") + esc(f.kind) + " · " + dt(f.d) + "</span></li>";
    }
    // ---- tokenisation in depth: what it is, how big it is right now, and what's in the news
    if (b.explain && b.explain.length) out += '<section><h3 class="k">Tokenisation explained</h3><div class="tokx">' + b.explain.map(function (x, i) {
      return '<details' + (i === 0 ? " open" : "") + '><summary>' + esc(x[0]) + "</summary><p>" + esc(x[1]) + "</p></details>"; }).join("") + "</div></section>";
    var tk = b.tok || {}, bn = function (v) { return v >= 1e12 ? "$" + (v / 1e12).toFixed(2) + " tn" : "$" + (v / 1e9).toFixed(v >= 1e10 ? 0 : 1) + " bn"; };
    if (tk.stable || tk.rwa) {
      out += '<section><h3 class="k">Tokenised money right now</h3><div class="dstats">';
      if (tk.stable) out += "<div><b>" + bn(tk.stable.total) + "</b><small>stablecoins in circulation" + (tk.stable.m1 != null ? ' \u00b7 <span class="' + (tk.stable.m1 >= 0 ? "up" : "down") + '">' + (tk.stable.m1 >= 0 ? "+" : "") + tk.stable.m1 + "% in a month</span>" : "") + "</small></div>";
      if (tk.rwa) out += "<div><b>" + bn(tk.rwa.total) + "</b><small>in the best-known tokenised Treasury funds and tokenised gold</small></div>";
      out += "</div>";
      if (tk.stable && tk.stable.top) out += '<p class="note" style="margin:10px 0 6px">Biggest stablecoins</p><ol class="ptrs">' + tk.stable.top.slice(0, 5).map(function (r) {
        return '<li class="ptr"><div class="pt1"><b>' + esc(r.n) + ' <small class="lbl">' + esc(r.sym) + '</small></b><span class="pamt">' + bn(r.usd) + '</span></div>' +
          (r.m1 != null ? '<div class="pt2"><span class="' + (r.m1 >= 0 ? "up" : "down") + '">' + (r.m1 >= 0 ? "+" : "") + r.m1 + "% in a month</span></div>" : "") + "</li>"; }).join("") + "</ol>";
      if (tk.rwa && tk.rwa.top) out += '<p class="note" style="margin:10px 0 6px">Tokenised funds and gold</p><ol class="ptrs">' + tk.rwa.top.map(function (r) {
        return '<li class="ptr"><div class="pt1"><b>' + esc(r.n) + ' <small class="lbl">' + esc(r.sym) + '</small></b><span class="pamt">' + bn(r.usd) + '</span></div><div class="pt2"><span>' + esc(r.kind) + "</span></div></li>"; }).join("") + "</ol>";
      out += '<p class="note">Stablecoin supply: DefiLlama; tokenised funds and gold: market value from CoinGecko. Updated four times a day' + (tk.at ? " \u00b7 last " + esc(String(tk.at).slice(0, 16).replace("T", " ")) + " UTC" : "") + ".</p></section>";
    }
    if (b.news && b.news.length) out += '<section><h3 class="k">Tokenisation in the news \u00b7 last 14 days</h3><p class="note" style="margin:-6px 0 10px">Tokenised deposits and funds, CBDCs, stablecoins and real-world assets, from every news source the app follows, most important first.</p><ol class="list">' +
      b.news.slice(0, 12).map(function (st) { return storyLi(st, true); }).join("") + "</ol></section>";
    var chain = (b.feeds || []).filter(function (f) { return f.chain; });
    out += '<section><h3 class="k">Blockchain watch · BIS and central bankers</h3>' + (chain.length ? '<ol class="list">' + chain.slice(0, 12).map(feedLi).join("") + "</ol>"
      : '<p class="empty">No tokenisation, CBDC, stablecoin or crypto items in the latest BIS releases and speeches.</p>') + "</section>";
    var ag = b.agora;
    if (ag) out += '<section><h3 class="k">Project Agorá · tokenised deposits on one ledger</h3><ul class="ledu">' + ag.facts.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul>" +
      '<p class="note">Central banks that tested real money:</p><div class="pt3">' + ag.central_banks.map(function (x) { return '<span class="ptk">' + esc(x) + "</span>"; }).join("") + "</div>" +
      '<p class="note">Commercial banks that settled real transactions:</p><div class="pt3">' + ag.banks.map(function (x) { return '<span class="ptk">' + esc(x) + "</span>"; }).join("") + "</div>" +
      '<p class="note"><a href="' + esc(ag.url) + '" target="_blank" rel="noopener">Project Agorá on bis.org ›</a> (' + esc(ag.as_of) + ")</p></section>";
    var pr = b.projects || [], pc = pr.filter(function (p) { return p.chain; });
    if (pr.length) {
      var showAll = S.openTypes.bisproj, list = showAll ? pr : pc;
      out += '<section><h3 class="k">BIS Innovation Hub · ' + pc.length + " blockchain / CBDC projects of " + pr.length + '</h3><ol class="ptrs">' + list.map(function (p) {
        var cls = p.status === "Ongoing" ? "good" : p.status === "Closed" ? "bad" : "found";
        return '<li class="ptr"><div class="pt1"><b><a href="' + esc(p.u) + '" target="_blank" rel="noopener">' + esc(p.n) + "</a></b>" + (p.status ? '<span class="lbadge ' + cls + '">' + esc(p.status.toUpperCase()) + "</span>" : "") +
          (p.chain ? '<span class="lbadge found">TOKENISATION / CBDC</span>' : "") + '</div><div class="pt2"><span>' + esc(p.tag) + "</span>" + (p.centre ? "<span>" + esc(p.centre) + " centre</span>" : "") +
          (p.updated ? "<span>updated " + esc(p.updated) + "</span>" : "") + "</div>" +
          (p.centres && p.centres.length > 1 ? '<div class="pt3">' + p.centres.map(function (c) { return '<span class="ptk">' + esc(c) + "</span>"; }).join("") + "</div>" : "") +
          (p.sum ? '<details class="psum"><summary>What it is</summary><p>' + esc(p.sum) + "</p></details>" : "") + "</li>"; }).join("") + "</ol>" +
        (showAll ? "" : '<button type="button" class="more" data-open="bisproj">Show all ' + pr.length + " projects</button>") + "</section>";
    }
    if (st.rates && st.rates.length) out += '<section><h3 class="k">Central bank policy rates</h3><ol class="ptrs">' + st.rates.map(function (r) {
      return '<li class="ptr"><div class="pt1"><b>' + esc(r.name) + '</b><span class="pamt">' + r.rate.toFixed(2) + '%</span></div><div class="pt2"><span>' + esc(r.date) + "</span>" +
        (r.chg_1y != null ? '<span class="' + (r.chg_1y > 0 ? "up" : r.chg_1y < 0 ? "down" : "") + '">' + (r.chg_1y > 0 ? "+" : "") + r.chg_1y.toFixed(2) + " pts in a year</span>" : "") + "</div></li>"; }).join("") + "</ol></section>";
    if (st.assets && st.assets.length) out += '<section><h3 class="k">What central banks hold · total assets</h3><p class="note" style="margin:-6px 0 10px">Growing = buying bonds and other assets (easing); shrinking = letting them run off or selling (tightening). The Fed’s own balance sheet is in Money &amp; BSI.</p><ol class="ptrs">' +
      st.assets.sort(function (a, c) { return c.usd - a.usd; }).map(function (r) {
        return '<li class="ptr"><div class="pt1"><b>' + esc(r.name) + '</b><span class="pamt">$' + (r.usd / 1e12).toFixed(2) + ' tn</span></div><div class="pt2"><span>' + esc(r.date) + "</span>" +
          (r.chg_1y_pct != null ? '<span class="' + (r.chg_1y_pct >= 0 ? "up" : "down") + '">' + (r.chg_1y_pct >= 0 ? "+" : "") + r.chg_1y_pct + "% in a year (in dollars)</span>" : "") + "</div></li>"; }).join("") + "</ol></section>";
    if (st.gaps && st.gaps.length) out += '<section><h3 class="k">Banking-crisis early warning · credit-to-GDP gap</h3><p class="note" style="margin:-6px 0 10px">How far lending has run ahead of its long-run trend. The BIS uses it to set bank capital buffers: above 2 points is a watch, above 10 points has preceded most banking crises.</p><ol class="ptrs">' +
      st.gaps.sort(function (a, c) { return c.gap - a.gap; }).map(function (r) {
        var lv = r.gap > 10 ? ["bad", "WARNING"] : r.gap > 2 ? ["found", "WATCH"] : ["good", "CALM"];
        return '<li class="ptr"><div class="pt1"><b>' + esc(r.name) + '</b><span class="pamt">' + (r.gap > 0 ? "+" : "") + r.gap.toFixed(1) + ' pts</span><span class="lbadge ' + lv[0] + '">' + lv[1] + '</span></div><div class="pt2"><span>' + esc(r.date) + "</span></div></li>"; }).join("") + "</ol></section>";
    if (st.gli) out += '<section><h3 class="k">Global dollar liquidity</h3><div class="dstats"><div><b>$' + (st.gli.usd / 1e12).toFixed(1) + ' tn</b><small>US dollar credit to borrowers outside the US · ' + esc(st.gli.date) + "</small></div>" +
      (st.gli.chg_1y_pct != null ? '<div><b class="' + (st.gli.chg_1y_pct >= 0 ? "up" : "down") + '">' + (st.gli.chg_1y_pct >= 0 ? "+" : "") + st.gli.chg_1y_pct + '%</b><small>in a year: faster growth = easier dollar funding worldwide</small></div>' : "") + "</div></section>";
    var rest = (b.feeds || []).slice(0, 15);
    if (rest.length) out += '<section><h3 class="k">Latest from the BIS</h3><ol class="list">' + rest.map(feedLi).join("") + "</ol></section>";
    return out + '<p class="note">Sources: BIS statistics (stats.bis.org: policy rates, central bank total assets, credit-to-GDP gaps, global liquidity), BIS press releases and speeches, BIS Innovation Hub project pages. Updated ' + esc((b.updated || "").replace("T", " ").slice(0, 16)) + " UTC.</p>";
  }
  function moneyHtml(m) {
    if (!m || !m.series || !m.series.length) return "";
    var moves = (m.moves || []).map(function (x) { return '<li class="mv ' + esc(x.tone) + '">' + esc(x.t) + "</li>"; }).join("");
    var groups = m.groups.map(function (g) {
      var rows = m.series.filter(function (r) { return r.group === g.id; });
      if (!rows.length) return "";
      return '<section><h3 class="k">' + esc(g.label) + '</h3><p class="note" style="margin:-6px 0 10px">' + esc(g.sub) + '</p><ul class="mgrid">' + rows.map(mTile).join("") + "</ul></section>";
    }).join("");
    var f = m.f13 || {}, f13 = "";
    if (f.managers && f.managers.length) {
      var crowd = function (rows, who) { return rows.slice(0, 8).map(function (c) {
        return '<span class="cchip"><b>' + esc(c.tk) + '</b> <span class="' + (c.flow > 0 ? "up" : "down") + '">' + (c.flow > 0 ? "+" : "") + bigMoney(c.flow) +
          "</span> <i>" + c[who].length + " " + (who === "buyers" ? "buying" : "selling") + "</i></span>"; }).join(""); };
      f13 = '<section><h3 class="k">What the big banks are buying · ' + esc(f.quarter) + " 13F</h3>" +
        '<p class="note" style="margin:-6px 0 10px">Stock and ETF positions filed with the SEC each quarter (about 45 days late), vs the quarter before. Flow = change in shares × quarter-end price. Bank filings include client and trust accounts.</p>' +
        (f.consensus_buys.length ? '<p class="crowd-h">Bought by 3+ of them</p><div class="crowd">' + crowd(f.consensus_buys, "buyers") + "</div>" : "") +
        (f.consensus_sells.length ? '<p class="crowd-h">Sold by 3+ of them</p><div class="crowd">' + crowd(f.consensus_sells, "sellers") + "</div>" : "") +
        f.managers.map(function (b) {
          var dv = b.value - b.value_prev;
          return '<details class="f13"><summary><b>' + esc(b.name) + "</b><span>" + bigMoney(b.value) + ' · <span class="' + (dv >= 0 ? "up" : "down") + '">' + (dv >= 0 ? "+" : "") + bigMoney(dv) +
            "</span> · " + b.n_new + " new, " + b.n_exit + ' sold out</span></summary><div class="f13-b"><div><p class="crowd-h">Biggest buys</p><ol class="f13l">' + b.buys.slice(0, 8).map(f13Row).join("") +
            '</ol></div><div><p class="crowd-h">Biggest sells</p><ol class="f13l">' + b.sells.slice(0, 8).map(f13Row).join("") + '</ol></div></div><p class="note">' + esc(b.quarter) + " vs " + esc(b.vs) +
            ' · <a href="' + esc(b.url) + '" target="_blank" rel="noopener">Full filing</a></p></details>';
        }).join("") +
        ((f.splits && f.splits.length) || (f.gone && f.gone.length) ? '<p class="note" style="margin-top:10px">' +
          (f.splits && f.splits.length ? "Adjusted for splits: " + esc(f.splits.join(", ")) + ". " : "") +
          (f.gone && f.gone.length ? "Left every portfolio (buyout, merger or delisting), not counted as selling: " + esc(f.gone.slice(0, 15).join(", ")) + (f.gone.length > 15 ? " and " + (f.gone.length - 15) + " more" : "") + "." : "") + "</p>" : "") +
        "</section>";
    }
    return '<div class="money"><div><h2 class="v" style="font-size:21px">Money &amp; BSI</h2><p class="lede">Balance sheet items (BSI), money moves and what the big banks are buying. Fed H.8 &amp; H.4.1, ECB BSI, SEC 13F.</p></div>' +
      (moves ? '<section><h3 class="k">Money moves right now</h3><ul class="moves">' + moves + "</ul></section>" : "") + groups + f13 + "</div>";
  }
  function viewSection() {
    var s = secById(S.sec);
    if (!s) { location.hash = "#sections"; return ""; }
    var periods = s.periods, have = Object.keys(s.briefs);
    if (!S.period || have.indexOf(S.period) < 0) S.period = periods.filter(function (p) { return have.indexOf(p) >= 0; })[0] || null;
    var seg = '<div class="seg" role="group" aria-label="Report period">' + periods.map(function (p) {
      var ok = have.indexOf(p) >= 0;
      return '<button type="button" data-period="' + p + '" aria-pressed="' + (p === S.period) + '"' + (ok ? "" : " disabled title=\"Not run yet\"") + ">" + p.charAt(0).toUpperCase() + p.slice(1) + "</button>";
    }).join("") + "</div>";
    var b = S.period ? s.briefs[S.period] : null;
    var byType = {};
    s.deals.forEach(function (d) { (byType[d.type] = byType[d.type] || []).push(d); });
    var deals = ["ma", "partner", "contract", "funding", "other"].filter(function (k) { return byType[k]; }).map(function (k) {
      var open = S.openTypes[s.id + k], rows = byType[k];
      return "<section><h3 class=\"k\">" + esc(TYPE_LABEL[k]) + " · " + rows.length + '</h3><ol class="list">' +
        rows.slice(0, open ? rows.length : 5).map(function (d) { return dealLi(d); }).join("") + "</ol>" +
        (rows.length > 5 && !open ? '<button type="button" class="more" data-open="' + esc(s.id + k) + '">Show all ' + rows.length + "</button>" : "") + "</section>";
    }).join("");
    return '<button type="button" class="back" data-go="#sections">‹ All sections</button>' +
      '<div><h2 class="v"><span class="dot" style="--sec:var(--sec-' + s.id + ');display:inline-block;margin-right:8px;vertical-align:4px"></span>' + esc(s.label) + "</h2>" +
      '<p class="lede">' + esc(s.subtitle) + "</p></div>" + (s.money || s.coins ? subTabs(s) : "") +
      (s.bis && S.subTab[s.id] === "bis" ? bisHtml(s.bis) : s.money && S.subTab[s.id] === "money" ? moneyHtml(s.money) : s.coins && S.subTab[s.id] === "coins" ? coinsHtml(s) : seg +
      (b ? '<article class="brief"><p class="brief-date">' + esc(b.title) + " · " + esc(b.date) + "</p>" + md(b.md) + "</article>"
         : '<p class="empty">This section has no brief yet. It appears after the section\'s next scheduled run.</p>') +
      "<section><h3 class=\"k\">Top stories · last 3 days</h3>" +
      (s.stories.length ? '<ol class="list">' + s.stories.map(function (x) { return storyLi(x, false); }).join("") + "</ol>" : '<p class="empty">No stories in the last 3 days.</p>') + "</section>" +
      (s.deals.length ? '<div><h2 class="v" style="font-size:21px">Partnerships, mergers & deals</h2><p class="lede">Last 90 days. DEAL = announced or done; TALK = in talks or unconfirmed.</p></div>' + deals : ""));
  }
  function subTabs(s) {                                 // sub-sections inside a section (Banks: news vs money & BSI)
    var cur = S.subTab[s.id] || "news";
    var tabs = s.coins ? [["news", "News & deals"], ["coins", "Top 500 coins"]] : [["news", "Collapses & breaches"], ["money", "Money & BSI"]].concat(s.bis ? [["bis", "BIS & tokenisation"]] : []);
    return '<div class="subtabs" role="tablist" aria-label="' + esc(s.label) + ' sub-sections">' +
      tabs.map(function (t) {
        return '<button type="button" role="tab" class="chip-btn" data-subtab="' + t[0] + '" aria-selected="' + (cur === t[0]) + '" aria-pressed="' + (cur === t[0]) + '">' + t[1] + "</button>";
      }).join("") + "</div>";
  }

  function viewDeals() {
    var all = [], seen = {};
    S.feed.sections.forEach(function (s) { s.deals.forEach(function (d) {
      var k = d.title.toLowerCase(); if (seen[k]) return; seen[k] = 1; all.push({ d: d, sec: s.id }); }); });
    all.sort(function (a, b) { return (b.d.date || "").localeCompare(a.d.date || ""); });
    var rows = all.filter(function (x) { return (S.dealType === "all" || x.d.type === S.dealType) && (S.dealSec === "all" || x.sec === S.dealSec); });
    var tcount = {}; all.forEach(function (x) { tcount[x.d.type] = (tcount[x.d.type] || 0) + 1; });
    var types = chip("dtype", "All types", S.dealType === "all", "all", all.length) + ["ma", "partner", "contract", "funding"].map(function (k) {
      return chip("dtype", esc(TYPE_SHORT[k]), S.dealType === k, k, tcount[k] || 0); }).join("");
    var secs = chip("dsec", "All sections", S.dealSec === "all", "all") + S.feed.sections.filter(function (s) { return s.deals.length; }).map(function (s) {
      return chip("dsec", '<span class="dot" style="--sec:var(--sec-' + s.id + ')"></span>' + esc(s.label), S.dealSec === s.id, s.id); }).join("");
    return '<div><h2 class="v">Deals</h2><p class="lede">Partnerships, collaborations, mergers, acquisitions, contracts and funding from every section, last 90 days, newest first. Includes companies\' own press releases.</p></div>' +
      '<div class="chips" role="group" aria-label="Deal type">' + types + '</div><div class="chips" role="group" aria-label="Section">' + secs + "</div>" +
      (rows.length ? '<ol class="list">' + rows.slice(0, 120).map(function (x) { return dealLi(x.d, x.sec); }).join("") + "</ol>"
                   : '<p class="empty">No deals match these filters.</p>');
  }

  function money(v) {
    if (v == null) return "–";
    var a = Math.abs(v);
    return a >= 1e12 ? "$" + (v / 1e12).toFixed(2) + "T" : a >= 1e9 ? "$" + (v / 1e9).toFixed(1) + "B" : a >= 1e6 ? "$" + (v / 1e6).toFixed(0) + "M" : "$" + v.toFixed(0);
  }
  function sgn(v, d) { return v == null ? "–" : (v > 0 ? "+" : "") + v.toFixed(d == null ? 0 : d) + "%"; }
  function eps(v) { return v == null ? "–" : (v < 0 ? "-$" : "$") + Math.abs(v).toFixed(2); }
  function colored(v, txt) { return v == null ? "–" : '<span class="' + (v >= 0 ? "up" : "down") + '">' + txt + "</span>"; }
  // ---------- who owns it: top 10 institutions / funds (tap a row for shares, value and the last quarter's change),
  // plus a deep layer (data/h shards): every big holder's last 5 quarters from 13F filings, new buyers and sellers, and
  // insider trades from Form 4.
  function nfmt(v) { if (v == null) return "–"; var a = Math.abs(v); return a >= 1e9 ? (v / 1e9).toFixed(2) + "B" : a >= 1e6 ? (v / 1e6).toFixed(1) + "M" : a >= 1e3 ? (v / 1e3).toFixed(1) + "K" : String(Math.round(v)); }
  function holderRows(list, kind, t) {
    var max = Math.max.apply(null, list.map(function (x) { return x[1] || 0; }).concat([1]));
    return '<ol class="holders">' + list.map(function (x, i) {
      var key = t + ":" + kind + ":" + i, open = S.hopen === key;
      var chg = x[5];
      return '<li class="hrow' + (open ? " open" : "") + '"><button type="button" class="hbtn" data-hopen="' + esc(key) + '"><span class="hn">' + esc(x[0]) +
        '</span><span class="hb"><i style="width:' + Math.max(4, (x[1] || 0) / max * 100).toFixed(0) + '%"></i></span><span class="hp">' +
        (x[1] == null ? "–" : x[1].toFixed(2) + "%") + "</span></button>" +
        (open ? '<div class="hdetail"><div><b>' + nfmt(x[3]) + "</b><small>shares</small></div><div><b>" + money(x[4]) + "</b><small>value</small></div>" +
          "<div><b>" + (chg == null ? "–" : colored(chg, sgn(chg, 2))) + "</b><small>change last quarter</small></div><div><b>" + esc(x[2] || "–") +
          "</b><small>filing date</small></div>" + (kind === "inst" ? '<button type="button" class="deep-btn hinst" data-instname="' + esc(x[0]) + '">Everything ' + esc(x[0]) + " owns ›</button>" : "") + "</div>" : "") + "</li>";
    }).join("") + "</ol>";
  }
  function holdersHtml(h, r) {
    var t = r ? r.t : "";
    var deepBtn = r && (r.deep || (h && h.deep)) ? '<button type="button" class="deep-btn" data-deep="' + esc(t) + '">' +
      (S.deep === t ? "Hide full holder history" : "Full holder history, buyers & sellers, insider trades \u203A") + "</button>" + (S.deep === t ? deepHtml(t) : "") : "";
    if (!h) return '<div class="owners">' + (deepBtn ? deepBtn : '<p class="note">No shareholder data for this listing.</p>') + "</div>";
    var tab = S.htab === "funds" && h.funds && h.funds.length ? "funds" : "inst";
    var list = tab === "funds" ? h.funds : (h.top10 && h.top10.length ? h.top10 : h.top.map(function (x) { return [x[0], x[1], x[2]]; }));
    return '<div class="owners"><div class="owners-h"><b>Who owns it</b><span>Institutions ' + (h.inst == null ? "–" : h.inst.toFixed(1) + "%") +
      " · Insiders " + (h.insider == null ? "–" : h.insider.toFixed(1) + "%") + (h.n ? " · " + h.n.toLocaleString() + " institutions" : "") + "</span></div>" +
      (h.funds && h.funds.length ? '<div class="htabs"><button type="button" data-htab="inst" class="' + (tab === "inst" ? "on" : "") + '">Top institutions</button>' +
        '<button type="button" data-htab="funds" class="' + (tab === "funds" ? "on" : "") + '">Top funds</button></div>' : "") +
      holderRows(list, tab, t) + '<p class="note">Tap a holder for shares, value and last quarter\u2019s change.</p>' + deepBtn + "</div>";
  }
  var DX = { shards: {}, loading: {} };
  function deepRec(t) { var sh = DX.shards[shardOf("h:" + t)]; return sh ? sh["h:" + t] : null; }
  function loadDeep(t) {
    var n = shardOf("h:" + t);
    if (DX.shards[n] || DX.loading[n]) return;
    DX.loading[n] = 1;
    fetch("data/h/" + n + ".json", { cache: "no-cache" }).then(function (x) { return x.json(); })
      .then(function (j) { DX.shards[n] = j; }).catch(function () { DX.shards[n] = {}; })
      .then(function () { DX.loading[n] = 0; if (S.deep && shardOf("h:" + S.deep) === +n) render(); });   // redraw only if it's on screen
  }
  function deepHtml(t) {
    var d = deepRec(t);
    if (!d) { loadDeep(t); return '<div class="deep deep-wait"><p class="note">Loading holder history\u2026</p></div>'; }
    var q = d.quarters || [], sm = d.summary, ins = d.insiders, out = '<div class="deep">';
    if (sm) out += '<div class="dstats">' + [["Holders", nfmt(sm.holders)], ["Increased", sm.increased ? nfmt(sm.increased[0]) : "–"],
      ["Decreased", sm.decreased ? nfmt(sm.decreased[0]) : "–"], ["New positions", sm.new ? nfmt(sm.new[0]) : "–"], ["Sold out", sm.sold_out ? nfmt(sm.sold_out[0]) : "–"],
      ["Owned by institutions", sm.inst_pct == null ? "–" : sm.inst_pct.toFixed(1) + "%"]].map(function (x) { return "<div><b>" + x[1] + "</b><small>" + x[0] + "</small></div>"; }).join("") + "</div>";
    out += '<h4>Biggest holders \u00B7 shares by quarter (' + esc(q[q.length - 1] || "") + " \u2192 " + esc(q[0] || "") + ")</h4><ol class=\"dh\">" + (d.holders || []).map(function (h, i) {
      var key = "d:" + t + ":" + i, open = S.hopen === key, mx = Math.max.apply(null, h.shares.concat([1]));
      var bars = h.shares.slice().reverse().map(function (v) { return '<i style="height:' + Math.max(v > 0 ? 8 : 2, v / mx * 100).toFixed(0) + '%"></i>'; }).join("");
      return '<li class="' + (open ? "open" : "") + '"><button type="button" class="hbtn" data-hopen="' + key + '"><span class="hn">' + esc(h.name) + '<small>holding since ' + esc(h.since) +
        "</small></span><span class=\"spark-q\">" + bars + '</span><span class="hp">' + nfmt(h.shares[0]) + "<small>" + (h.chg ? colored(h.chg, (h.chg > 0 ? "+" : "") + nfmt(h.chg)) : "no change") + "</small></span></button>" +
        (open ? '<table class="qhist"><tr><th>Quarter</th><th>Shares</th><th>Change</th></tr>' + h.shares.map(function (v, k) {
          var c = k + 1 < h.shares.length ? v - h.shares[k + 1] : null;
          return "<tr><td>" + esc(q[k]) + "</td><td>" + (v ? nfmt(v) : "–") + "</td><td>" + (c == null ? "" : c === 0 ? "held" : colored(c, (c > 0 ? (h.shares[k + 1] ? "bought " : "NEW +") : "sold ") + nfmt(Math.abs(c)))) + "</td></tr>";
        }).join("") + "</table>" + '<p class="note">' + money(h.value) + " position \u00B7 last 13F report " + esc(h.date) + "</p>" : "") + "</li>";
    }).join("") + "</ol>";
    var mv = function (rows, title) {
      return rows && rows.length ? "<h4>" + title + '</h4><ol class="dm">' + rows.map(function (m) {
        return "<li><span>" + esc(m[0]) + (m[3] ? ' <span class="badge deal">new</span>' : "") + "</span>" + colored(m[1], (m[1] > 0 ? "+" : "\u2212") + nfmt(Math.abs(m[1])) + " sh") + "</li>"; }).join("") + "</ol>" : "";
    };
    out += mv(d.buyers, "Biggest buyers last quarter") + mv(d.sellers, "Biggest sellers last quarter");
    if (ins && ins.trades && ins.trades.length) {
      out += '<h4>Insider trades (Form 4) \u00B7 12 months: ' + (ins.buys_12m == null ? "–" : ins.buys_12m) + " buys, " + (ins.sells_12m == null ? "–" : ins.sells_12m) + ' sells</h4><div class="tblwrap"><table class="itab"><tr><th>Date</th><th>Insider</th><th>Trade</th><th>Shares</th><th>Price</th><th>Holds after</th></tr>' +
        ins.trades.map(function (x) {
          var ty = (x[3] || "").replace(/\s*\(Non Open Market\)/i, " (not on market)");
          var cls = /buy|purchase/i.test(ty) ? "up" : /sell|sale/i.test(ty) ? "down" : "flat";   // grants / awards / gifts: neutral
          return "<tr><td>" + esc(x[0]) + "</td><td>" + esc(x[1]) + "<small>" + esc(x[2] || "") + "</small></td><td class=\"" + cls + "\">" + esc(ty) +
            "</td><td>" + nfmt(x[4]) + "</td><td>" + (x[5] ? "$" + price(x[5]) : "–") + "</td><td>" + nfmt(x[6]) + "</td></tr>";
        }).join("") + "</table></div>";
    }
    return out + '<p class="note">' + (d.filers || 0).toLocaleString() + " largest 13F positions tracked \u00B7 13F filings via 13f.info" + (sm ? ", holder counts and insider trades via Nasdaq" : "") + " \u00B7 updated " + esc(d.fetched || "") + "</p></div>";
  }
  // ---------- Dividends: yield, yearly rate, schedule, per-payment amount, dates and history (pulse/dividends.py)
  function dmoney(v) { return v == null ? "–" : "$" + (v >= 100 ? v.toFixed(0) : v >= 1 ? v.toFixed(2) : v.toFixed(v < 0.1 ? 4 : 3).replace(/0+$/, "").replace(/\.$/, ".00")); }
  function ddate(s) { if (!s) return "–"; var p = String(s).split("-"); return MON[+p[1] - 1] + " " + (+p[2]) + ", " + p[0]; }
  function divHtml(r) {
    var d = r.div;
    if (!d) return r.dy != null ? '<div class="owners divs"><div class="owners-h"><b>Dividend</b><span>' + r.dy.toFixed(2) + "% yield</span></div></div>" : "";
    if (d.none || (!d.rate && d.freq !== "Stopped")) return '<div class="owners divs"><div class="owners-h"><b>Dividend</b><span>Doesn’t pay a dividend</span></div></div>';
    if (d.freq === "Stopped") return '<div class="owners divs"><div class="owners-h"><b>Dividend</b><span>No regular dividend now</span></div><p class="note">Last paid ' +
      dmoney(d.each) + " (ex-dividend " + ddate(d.last_ex) + "); nothing since, so it looks suspended or stopped.</p></div>";
    var freq = d.freq || "", each = d.each, per100 = d.rate ? d.rate * 100 : null;
    var head = '<div class="owners-h"><b>Dividend</b><span>' + (d.yield != null ? d.yield.toFixed(2) + "% yield · " : "") + esc(freq) + "</span></div>";
    var stats = [
      ["Yield", d.yield != null ? d.yield.toFixed(2) + "%" : "–", d.t_yield != null && Math.abs(d.t_yield - (d.yield || 0)) > 0.05 ? d.t_yield.toFixed(2) + "% on the last 12 months" : "at today’s price"],
      ["Per year", dmoney(d.rate), "per share" + (d.t_rate && Math.abs(d.t_rate - d.rate) / d.rate > 0.02 ? " · last 12 mo. " + dmoney(d.t_rate) : "")],
      ["Pays", esc(freq), each != null ? dmoney(each) + " each time" : ""],
      ["Last ex-dividend", ddate(d.last_ex), "own it before this day to get paid"],
      d.pay ? [d.pay >= new Date().toISOString().slice(0, 10) ? "Next payment" : "Last payment", ddate(d.pay), d.next_ex_est ? "next ex-date ~" + ddate(d.next_ex_est) + " (est.)" : ""]
        : ["Next ex-date", d.next_ex_est ? "~" + ddate(d.next_ex_est) : "–", d.next_ex_est ? "estimated from the usual schedule" : ""],
      ["Growth", d.growth == null ? "–" : colored(d.growth, sgn(d.growth, 1)), "this payment vs a year ago"],
      ["Raised", d.streak ? d.streak + (d.streak_max ? "+" : "") + " yr" + (d.streak > 1 ? "s" : "") : "–", d.streak ? "in a row" : "no recent raise"],
      ["Payout ratio", d.payout == null ? "–" : d.payout + "%", d.payout == null ? "" : d.payout > 100 ? "of earnings (REITs and funds pay from cash flow)" : "of earnings"]
    ];
    if (r.etf) stats.splice(6, 2, ["Paid, last 12 mo.", dmoney(d.last12 || d.t_rate), "per share · fund payouts vary"], ["History since", esc(d.since || "–"), ""]);
    var out = '<dl class="stats dstats2">' + stats.map(function (s) { return "<div><dt>" + s[0] + "</dt><dd>" + s[1] + (s[2] ? "<small>" + s[2] + "</small>" : "") + "</dd></div>"; }).join("") + "</dl>";
    if (per100) out += '<p class="lsum">100 shares pay about <b>' + money(per100) + "</b> a year" + (d.n > 1 ? ", about " + money(per100 / d.n) + " " + ({ 12: "a month", 4: "a quarter", 3: "every 4 months", 2: "every 6 months" }[d.n] || "each time") : "") + ".</p>";
    var open = S.divOpen === r.t;
    out += '<button type="button" class="deep-btn" data-divopen="' + esc(r.t) + '">' + (open ? "Hide payment history" : "Payment history ›") + "</button>";
    if (open) {
      if (d.years && d.years.length) {
        var mx = Math.max.apply(null, d.years.map(function (y) { return y[1]; }).concat([1e-9]));
        out += '<h4>Paid per share by year</h4><div class="dyears">' + d.years.map(function (y) {
          return '<div><span>' + y[0] + '</span><i style="width:' + Math.max(3, y[1] / mx * 100).toFixed(0) + '%"></i><b>' + dmoney(y[1]) + "</b></div>"; }).join("") + "</div>";
      }
      out += '<h4>Recent payments · ex-dividend date</h4><ol class="lpath">' + (d.recent || []).map(function (x) {
        var sp = (d.special || []).some(function (s) { return s[0] === x[0]; });
        return "<li><span>" + ddate(x[0]) + (sp ? ' <span class="lbadge found">special</span>' : "") + "</span><small>" + dmoney(x[1]) + " per share</small></li>"; }).join("") + "</ol>";
      out += '<p class="note">Payments from Yahoo Finance (adjusted for splits), history since ' + esc(d.since || "") + ". The ex-dividend date is the day you must already own the shares to get that payment. " +
        "Yield = yearly rate ÷ today’s price. Next ex-date is estimated from the usual schedule until the company announces it. Dividends can be cut at any time.</p>";
      out = out.replace('<h4>Paid per share', '<div class="deep"><h4>Paid per share').replace(/(<h4>Recent payments)/, out.indexOf("<h4>Paid per share") >= 0 ? "$1" : '<div class="deep">$1') + "</div>";
    }
    return '<div class="owners divs">' + head + out + "</div>";
  }
  // ---------- Leadership: the CEO, where they came from, and how the companies they came from did (pulse/leaders.py)
  var LX = { shards: {}, loading: {} };
  function leadRec(t) { var sh = LX.shards[shardOf("c:" + t)]; return sh ? (sh["c:" + t] || false) : null; }
  function loadLead(t) {
    var n = shardOf("c:" + t);
    if (LX.shards[n] || LX.loading[n]) return;
    LX.loading[n] = 1;
    fetch("data/ceo/" + n + ".json", { cache: "no-cache" }).then(function (x) { return x.json(); })
      .then(function (j) { LX.shards[n] = j; }).catch(function () { LX.shards[n] = {}; })
      .then(function () { LX.loading[n] = 0; if (S.lead && shardOf("c:" + S.lead) === +n) render(); });
  }
  function pctBig(v) {                       // +38.9%  ·  +2,120%  ·  3,600x
    if (v == null) return "–";
    if (v >= 1000) return (1 + v / 100).toLocaleString(undefined, { maximumFractionDigits: 0 }) + "×";
    return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: Math.abs(v) >= 100 ? 0 : 1 }) + "%";
  }
  function vsMarket(v, spy) {
    if (v == null) return "";
    var beat = spy == null ? null : v - spy;
    return '<span class="lv"><b class="' + (v >= 0 ? "up" : "down") + '">' + pctBig(v) + "</b>" + (spy == null ? "" : "<small>S&amp;P 500 " + pctBig(spy) + "</small>") +
      (beat == null ? "" : '<span class="lbadge ' + (beat >= 0 ? "good" : "bad") + '">' + (beat >= 0 ? "beat the market" : "trailed the market") + "</span>") + "</span>";
  }
  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function ym(v) { return esc(String(v).replace(/^(\d{4})-(\d{2})$/, function (m, y, mo) { return MON[+mo - 1] + " " + y; })); }
  function yrs(a, b) { return a || b ? esc(a || "?") + "–" + esc(b || "?") : ""; }
  function leadHtml(r) {
    var t = r.t, open = S.lead === t;
    var btn = '<button type="button" class="deep-btn lead-btn" data-lead="' + esc(t) + '">' + (open ? "Hide leadership" : "Leadership · who runs it, where they came from ›") + "</button>";
    if (!open) return '<div class="owners lead">' + btn + "</div>";
    var d = leadRec(t);
    if (d === null) { loadLead(t); return '<div class="owners lead">' + btn + '<p class="note">Loading leadership…</p></div>'; }
    if (!d) return '<div class="owners lead">' + btn + '<p class="note">Leadership background for this company is being researched now. Every listed company is being filled in, biggest first; check back shortly.</p></div>';
    var out = '<div class="lhead"><div><b class="lname">' + esc(d.name) + "</b><small>" + esc(d.title || "CEO") + (d.age ? " · age " + d.age : "") + "</small></div>" +
      (d.founder ? '<span class="lbadge found">Founder</span>' : "") + "</div>";
    if (d.origin) out += '<p class="note lorigin">From: ' + esc(d.origin) + "</p>";
    var nCo = Object.keys((d.prior || []).reduce(function (a, p) { a[p.company] = 1; return a; }, {})).length;
    var facts = [["CEO since", d.since ? ym(d.since) : "–"], ["Total pay", d.pay ? money(d.pay) : "–"], ["Earlier employers", String(nCo)]];
    out += '<div class="dstats">' + facts.map(function (f) { return "<div><b>" + f[1] + "</b><small>" + f[0] + "</small></div>"; }).join("") + "</div>";
    if (d.summary) out += '<p class="lsum">' + esc(d.summary) + "</p>";
    if (d.highlights && d.highlights.length)
      out += '<h4>Track record &amp; notable work</h4><ul class="ledu">' + d.highlights.map(function (h) { return "<li>" + esc(h) + "</li>"; }).join("") + "</ul>";
    if (d.here && d.here.during != null)
      out += "<h4>The stock since they took over" + (d.here.from ? " (listed " + ym(d.here.from) + ")" : "") + '</h4><div class="lrow">' + vsMarket(d.here.during, d.here.spy) + "</div>";
    if (d.inside && d.inside.length)
      out += "<h4>Path inside " + esc(r.name || t) + '</h4><ol class="lpath">' + d.inside.map(function (x) { return "<li><span>" + esc(x.role) + "</span><small>" + (x.from ? "from " + esc(x.from) : "") + "</small></li>"; }).join("") + "</ol>";
    var groups = [], byCo = {};
    (d.prior || []).forEach(function (p) {
      if (!byCo[p.company]) { byCo[p.company] = { company: p.company, t: p.t, perf: p.perf, roles: [] }; groups.push(byCo[p.company]); }
      var g = byCo[p.company]; if (!g.perf && p.perf) { g.perf = p.perf; g.t = p.t; } g.roles.push(p);
    });
    if (groups.length) {
      out += '<h4>Where they came from</h4><ol class="lprior">' + groups.map(function (g) {
        var roles = g.roles.map(function (p) { var y = yrs(p.from, p.to); return "<li>" + esc(p.role || "Role not stated") + (y ? " <small>" + y + "</small>" : "") + "</li>"; }).join("");
        var outs = g.roles.map(function (p) { return p.outcome; }).filter(function (o, i, a) { return o && a.indexOf(o) === i; });
        var pf = g.perf, body = outs.length ? '<p class="note lout">What happened: ' + outs.map(esc).join("; ") + "</p>" : "";
        if (pf) {
          if (pf.during != null) body += '<div class="lrow"><span class="lk">While they were there' + (pf.from ? " (from listing, " + ym(pf.from) + ")" : "") + "</span>" + vsMarket(pf.during, pf.spy) + "</div>";
          if (pf.after != null) body += '<div class="lrow"><span class="lk">After they left</span>' + vsMarket(pf.after, pf.spy_after) + "</div>";
        } else if (g.t) body += '<p class="note">Listed as ' + esc(g.t) + ", but the years there aren’t stated, so the stock can’t be lined up with their time.</p>";
        else if (!outs.length) body = '<p class="note">Not a US-listed company today (private, foreign or acquired), so there’s no stock record to compare.</p>';
        return '<li><div class="lco"><b>' + esc(g.company) + "</b>" + (g.t ? '<button type="button" class="tick" data-pick="s:' + esc(g.t) + '">' + esc(g.t) + " ›</button>" : "") + "</div><ul>" + roles + "</ul>" + body + "</li>";
      }).join("") + "</ol>";
    } else out += '<p class="note">' + (d.founder ? "Founded the company; no earlier employers are named in the sources." : "No earlier employers are named in the sources (often a long career inside this company).") + "</p>";
    if (d.edu && d.edu.length) out += '<h4>Education</h4><ul class="ledu">' + d.edu.map(function (e) { return "<li>" + esc(e) + "</li>"; }).join("") + "</ul>";
    if (d.boards && d.boards.length) out += '<h4>Other public boards</h4><ul class="ledu">' + d.boards.map(function (e) { return "<li>" + esc(e) + "</li>"; }).join("") + "</ul>";
    if (d.team && d.team.length) {                       // the rest of management, each with their own background
      out += '<h4>Management team</h4><ol class="lteam">' + d.team.map(function (m) {
        var prior = (m.prior || []).map(function (p) { var y = yrs(p.from, p.to);
          return "<li><b>" + esc(p.company) + "</b>" + (p.t ? ' <button type="button" class="tick" data-pick="s:' + esc(p.t) + '">' + esc(p.t) + " ›</button>" : "") +
            (p.role ? " · " + esc(p.role) : "") + (y ? " <small>" + y + "</small>" : "") + "</li>"; }).join("");
        var inside = (m.inside || []).map(function (x) { return esc(x.role) + (x.from ? " (from " + esc(x.from) + ")" : ""); }).join(" → ");
        return '<li><div class="lhead"><div><b class="lname">' + esc(m.name) + "</b><small>" + esc(m.title || "") + (m.age ? " · age " + m.age : "") +
          (m.joined ? " · joined " + esc(m.joined) : "") + "</small></div></div>" +
          (m.summary ? '<p class="lsum">' + esc(m.summary) + "</p>" : m.bio ? '<p class="note">' + esc(m.bio) + (m.bio.length >= 700 ? "…" : "") + "</p>" : "") +
          (inside ? '<p class="note"><b>Path here:</b> ' + inside + "</p>" : "") +
          (prior ? '<p class="note"><b>Before:</b></p><ul class="ledu">' + prior + "</ul>" : "") +
          (m.edu && m.edu.length ? '<p class="note"><b>Education:</b> ' + m.edu.map(esc).join("; ") + "</p>" : "") +
          (!m.summary && !m.bio && !prior ? '<p class="note">No biography found in the company’s filings yet.</p>' : "") + "</li>"; }).join("") + "</ol>";
    } else if (d.others && d.others.length) out += '<h4>Rest of the top team</h4><ol class="lpath">' + d.others.map(function (o) { return "<li><span>" + esc(o[0]) + "</span><small>" + esc(o[1] || "") + (o[2] ? " · " + o[2] : "") + "</small></li>"; }).join("") + "</ol>";
    var docName = d.doc_form === "20-F" || d.doc_form === "40-F" ? "annual report (" + d.doc_form + ", SEC, " : d.doc_form === "10-K" ? "annual report (10-K, SEC, " : "proxy statement (SEC, ";
    out += '<p class="note">Biography from the company’s ' + (d.proxy ? '<a href="' + esc(d.proxy) + '" target="_blank" rel="noopener">' + docName + esc(d.proxy_date || "") + ")</a>" : "filings") +
      (d.wiki && d.wiki.url ? ' and <a href="' + esc(d.wiki.url) + '" target="_blank" rel="noopener">Wikipedia</a>' : "") +
      (d.how === "ai" || d.how === "ai2" ? "; career facts read from those texts by AI, nothing added" : "") +
      ". Officers from Yahoo Finance. Stock returns are monthly closes with dividends, by calendar year when only years are given; S&amp;P 500 = SPY over the same months. Past results don’t predict the future. Updated " + esc(d.fetched || "") + ".</p>";
    return '<div class="owners lead">' + btn + '<div class="deep">' + out + "</div></div>";
  }
  // ---------- Politician trades: House and Senate buys and sells of this stock (pulse/congress.py)
  var PLX = { shards: {}, loading: {} };
  function polRec(t) { var sh = PLX.shards[shardOf("p:" + t)]; return sh ? (sh["p:" + t] || false) : null; }
  function loadPol(t) {
    var n = shardOf("p:" + t);
    if (PLX.shards[n] || PLX.loading[n]) return;
    PLX.loading[n] = 1;
    fetch("data/pol/" + n + ".json", { cache: "no-cache" }).then(function (x) { return x.json(); })
      .then(function (j) { PLX.shards[n] = j; }).catch(function () { PLX.shards[n] = {}; })
      .then(function () { PLX.loading[n] = 0; if (S.pol && shardOf("p:" + S.pol) === +n) render(); });
  }
  function kfmt(v) { return v == null ? "" : v >= 1e6 ? "$" + (v / 1e6).toFixed(v % 1e6 ? 1 : 0).replace(/\.0$/, "") + "M" : "$" + Math.round(v / 1e3) + "K"; }
  function rangeTxt(lo, hi) { return hi == null ? (lo ? "over " + kfmt(lo - 1) : "–") : kfmt(lo - (lo > 1000 ? 1 : 0)) + "–" + kfmt(hi); }
  function partyTag(p, st, ch) {
    var cls = p === "D" ? "pd" : p === "R" ? "pr" : "pi";
    return '<span class="ptag ' + cls + '">' + esc((p || "?") + (st ? "-" + st : "")) + "</span>" + (ch ? '<span class="pch">' + (ch === "S" ? "Senate" : "House") + "</span>" : "");
  }
  // what happened after a trade, late reports, committee overlap (pulse/congress_plus.py: row + [stock %, S&P %, overlap])
  function pctS(v) { return v == null ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(Math.abs(v) >= 100 ? 0 : 1) + "%"; }
  function polExtra(ty, gap, ret, spy, over) {
    var b = "", t = "";
    if (gap != null && gap > 45) b += '<span class="lbadge bad">LATE · ' + gap + " days</span>";
    if (over) { b += '<span class="lbadge warn">COMMITTEE OVERLAP</span>'; t += '<span class="pover">sits on ' + esc(over) + "</span>"; }
    if (ret != null) {
      var good = ty === "buy" ? ret - (spy || 0) >= 0 : ret - (spy || 0) <= 0;
      t += '<span class="pperf">' + (ty === "buy" ? "since the buy: " : "since the sale: ") + '<b class="' + (ret >= 0 ? "up" : "down") + '">' + pctS(ret) + "</b> · S&amp;P 500 " + pctS(spy) +
        ' <span class="lbadge ' + (good ? "good" : "bad") + '">' + (ty === "buy" ? (good ? "beat the market" : "trailed the market") : (good ? "good time to sell" : "kept rising")) + "</span></span>";
    }
    return { badges: b, text: t };
  }
  function memBtn(name, id) { return id ? '<button type="button" class="pmem" data-pmem="' + esc(id) + '">' + esc(name) + "</button>" : "<b>" + esc(name) + "</b>"; }
  function polRow(x) {     // [txDate, filed, member, party, state, chamber, type, lo, hi, owner, url, shares, price, days to report, id, option, stock %, S&P %, overlap]
    var big = (x[7] || 0) > 100000, ty = x[6], ex = polExtra(ty, x[13], x[16], x[17], x[18]);
    return '<li class="ptr' + (big ? " big" : "") + '"><div class="pt1"><span class="pty ' + (ty === "buy" ? "up" : ty === "sell" ? "down" : "flat") + '">' + esc(ty === "buy" ? "BUY" : ty === "sell" ? "SELL" : (ty || "").toUpperCase()) + "</span>" +
      (x[15] ? '<span class="lbadge found">' + esc(x[15]) + " OPTIONS</span>" : "") +
      memBtn(x[2], x[14]) + partyTag(x[3], x[4], x[5]) + (big ? '<span class="lbadge bad pbig">BIG</span>' : "") + ex.badges + "</div>" +
      '<div class="pt2"><span class="pamt">' + rangeTxt(x[7], x[8]) + "</span><span>traded " + esc(x[0] || "?") + "</span><span>reported " + esc(x[1] || "?") +
      (x[13] != null ? " (" + x[13] + " days later)" : "") + "</span>" + (x[9] && x[9] !== "self" && !/disclosed/.test(x[9]) ? "<span>owner: " + esc(x[9]) + "</span>" : "") +
      (x[10] ? '<a href="' + esc(x[10]) + '" target="_blank" rel="noopener">filing ›</a>' : "") + "</div>" + (ex.text ? '<div class="pt2 pt4">' + ex.text + "</div>" : "") + "</li>";
  }
  function polHtml(r) {
    var t = r.t, open = S.pol === t;
    var btn = '<button type="button" class="deep-btn lead-btn" data-pol="' + esc(t) + '">' + (open ? "Hide politician trades" : "Politician trades · Congress buys & sells ›") + "</button>";
    if (!open) return '<div class="owners lead">' + btn + "</div>";
    var d = polRec(t);
    if (d === null) { loadPol(t); return '<div class="owners lead">' + btn + '<p class="note">Loading politician trades…</p></div>'; }
    if (!d) return '<div class="owners lead">' + btn + '<p class="note">No member of Congress has reported a trade in ' + esc(t) + " in the records (they go back to 2023).</p></div>";
    var y = d.y, net = y.buy_v - y.sell_v, out = "";
    out += '<div class="dstats">' + [[String(y.buys), "buys, 12 months"], [String(y.sells), "sells, 12 months"], [String(y.members), "members trading"],
      [kfmt(y.buy_v) || "$0", "bought (est.)"], [kfmt(y.sell_v) || "$0", "sold (est.)"], [String(y.big_buys + y.big_sells), "big trades ($100K+)"]]
      .map(function (s) { return "<div><b>" + s[0] + "</b><small>" + s[1] + "</small></div>"; }).join("") + "</div>";
    if (y.buys + y.sells) out += '<p class="lsum">' + (net > 0 ? '<span class="up">Net buying</span>' : net < 0 ? '<span class="down">Net selling</span>' : "Even") +
      " by Congress over the last 12 months" + (d.q.buys + d.q.sells ? ", with " + d.q.buys + " buys and " + d.q.sells + " sells in the last 90 days." : "; nothing in the last 90 days.") + "</p>";
    if (d.big && d.big.length) out += '<h4>Big trades · $100K or more</h4><ol class="ptrs">' + d.big.slice(0, 8).map(polRow).join("") + "</ol>";
    if (d.who && d.who.length) out += '<h4>Who’s trading it · 12 months</h4><ol class="lpath">' + d.who.map(function (m) {
      return "<li><span>" + esc(m.n) + " " + partyTag(m.p, m.s, m.c) + "</span><small>" + (m.b ? '<span class="up">' + m.b + " buy" + (m.b > 1 ? "s" : "") + "</span>" : "") + (m.b && m.x ? " · " : "") +
        (m.x ? '<span class="down">' + m.x + " sell" + (m.x > 1 ? "s" : "") + "</span>" : "") + "</small></li>"; }).join("") + "</ol>";
    var rest = (d.trades || []).slice(0, S.polAll === t ? 40 : 10);
    out += '<h4>Latest trades · ' + d.total + " on record since " + esc(d.first || "") + '</h4><ol class="ptrs">' + rest.map(polRow).join("") + "</ol>";
    if ((d.trades || []).length > 10 && S.polAll !== t) out += '<button type="button" class="deep-btn" data-polall="' + esc(t) + '">Show more trades</button>';
    out += '<p class="note">Members of Congress must report stock trades within 45 days (STOCK Act) as a dollar range, not an exact amount; estimates use each range’s midpoint. ' +
      "Trades by spouses and children are included (owner shown). Data from the official House and Senate filings via Capitol Trades; each trade links to its filing. A disclosed trade isn’t a signal by itself. Updated " + esc(d.fetched || "") + ".</p>";
    return '<div class="owners lead">' + btn + '<div class="deep">' + out + "</div></div>";
  }
  // ---------- About: what it does, its use case, specialty and what sets it apart (pulse/profiles.py), shown on an opened card
  var AX = { shards: {}, loading: {} };
  function aboutRec(key) { var sh = AX.shards[shardOf(key)]; return sh ? (sh[key] || false) : null; }
  function loadAbout(key) {
    var n = shardOf(key);
    if (AX.shards[n] || AX.loading[n]) return;
    AX.loading[n] = 1;
    fetch("data/about/" + n + ".json", { cache: "no-cache" }).then(function (x) { return x.json(); })
      .then(function (j) { AX.shards[n] = j; }).catch(function () { AX.shards[n] = {}; })
      .then(function () { AX.loading[n] = 0; if (S.pick && shardOf(S.pick) === +n) render(); });
  }
  function aboutHtml(key, name) {
    if (!S.pick || S.pick !== key) return "";                  // only on the opened search result, not in the ranking lists
    var d = aboutRec(key);
    if (d === null) { loadAbout(key); return '<div class="owners about"><div class="owners-h"><b>About</b></div><p class="note">Loading…</p></div>'; }
    if (!d || !d.d) return '<div class="owners about"><div class="owners-h"><b>About</b></div><p class="note">A description of ' + esc(name || "this one") + " is being gathered now; every stock, fund and coin is being filled in, biggest first.</p></div>";
    var a = d.ai, coin = key[0] === "c", out = "";
    var tags = [d.industry && !coin ? d.industry : "", d.sector && !coin && d.sector !== d.industry ? d.sector : ""].concat(coin ? (d.cats || []).slice(0, 3) : []).filter(Boolean);
    var facts = [];
    if (d.country) facts.push(esc((d.city ? d.city + ", " : "") + d.country));
    if (d.emp) facts.push(Number(d.emp).toLocaleString("en-US") + " employees");
    if (d.launched) facts.push("launched " + esc(d.launched.slice(0, 4)));
    if (d.algo) facts.push(esc(d.algo));
    var head = '<div class="owners-h"><b>About</b><span>' + (tags.length ? tags.map(esc).join(" · ") : coin ? "Coin" : "Company") + "</span></div>";
    if (a && a.what) {
      out += '<p class="lsum">' + esc(a.what) + "</p>";
      if (a.use) out += '<h4>Use case</h4><p class="abp">' + esc(a.use) + "</p>";
      if (a.niche) out += '<h4>Its specialty</h4><p class="abp">' + esc(a.niche) + "</p>";
      if (a.edge && a.edge.length) out += "<h4>What sets it apart</h4><ul class=\"ledu abedge\">" + a.edge.map(function (e) { return "<li>" + esc(e) + "</li>"; }).join("") + "</ul>";
      if (a.thin) out += '<p class="note">Its own descriptions say little about how it differs from others in its field, so only what they state is shown.</p>';
      if (a.peers && a.peers.length) out += '<p class="note">Competitors it names: ' + a.peers.map(esc).join(", ") + "</p>";
      var open = S.aboutOpen === key;
      out += '<button type="button" class="deep-btn" data-aboutopen="' + esc(key) + '">' + (open ? "Hide full description" : "Full description ›") + "</button>";
      if (open) out += '<div class="deep"><p class="abp">' + esc(d.d) + "</p></div>";
    } else {
      out += '<p class="abp">' + esc(d.d) + "</p>" + '<p class="note">“What sets it apart” is being written for this one; the biggest are done first.</p>';
    }
    if (facts.length) out += '<p class="note">' + facts.join(" · ") + "</p>";
    var links = [];
    if (d.web) links.push('<a href="' + esc(/^https?:/.test(d.web) ? d.web : "https://" + d.web) + '" target="_blank" rel="noopener">Website</a>');
    if (d.wp) links.push('<a href="' + esc(d.wp) + '" target="_blank" rel="noopener">Whitepaper</a>');
    if (d.sec) links.push('<a href="' + esc(d.sec) + '" target="_blank" rel="noopener">Annual report</a>');
    out += '<p class="note">From ' + esc((d.srcs && d.srcs.length ? d.srcs : [d.src || ""]).join(", ")) + (d.sec ? " and the company’s latest annual report (SEC)" : "") + (a ? "; summarised by AI from those texts only" : "") + (links.length ? " · " + links.join(" · ") : "") + "</p>";
    return '<div class="owners about">' + head + out + "</div>";
  }
  // ---------- Stock splits: every split since the stock first traded, one announced but not done yet, and tap-to-learn
  // bubbles for each kind of split (pulse/splits.py; Yahoo chart split events + Nasdaq's splits calendar)
  var SPL_INFO = {
    fwd: ["Forward split", "The company cuts every share into more shares. In a 4-for-1 split, 1 share at $400 becomes 4 shares at $100. What you own is worth exactly the same; only the share count and price change. Companies do it when the price has climbed high, so shares are easier to buy and trade. It's often read as confidence after a long run, but on its own it adds no value."],
    rev: ["Reverse (inverse) split", "The opposite: shares are merged. In a 1-for-10 reverse split, 10 shares at $0.50 become 1 share at $5. Your total value is the same at that moment. It's usually done to lift the price back above an exchange's $1 minimum (Nasdaq and NYSE can delist a stock that stays under $1) or to stop looking like a penny stock. Treat it as a warning sign: many stocks keep falling after one, and repeated reverse splits usually mean shareholders keep getting diluted by new shares."],
    odd: ["Uneven split (3-for-2, 5-for-4)", "A smaller forward split: every 2 shares become 3 (50% more shares), or every 4 become 5. The price drops by the same proportion, so your value doesn't change. Leftover fractions of a share are usually paid out in cash."],
    adj: ["Spin-off or special adjustment", "Not a real split. When a company spins off part of its business (GE spinning off GE HealthCare and GE Vernova) or pays a very large special dividend, price-history providers adjust old prices by a small factor such as x1.281 so the chart lines up. Your share count doesn't change; you get shares of the new company, or the cash, instead."],
    stk: ["Stock dividend", "A dividend paid in new shares instead of cash: a 10% stock dividend gives 11 shares for every 10 you own. It works like a small split; the price adjusts down and your total value stays the same."],
    you: ["What a split means for you", "Nothing to do: your broker adjusts your shares and your cost per share automatically on the split date (the effective date). Charts and past prices are adjusted so they compare fairly, options contracts are adjusted too, and fractional shares left over are paid in cash. A split never changes what the company is worth."]
  };
  function bigWords(v) {                         // 2.25e19 -> "22.5 quintillion"
    var u = [[1e18, "quintillion"], [1e15, "quadrillion"], [1e12, "trillion"]];
    for (var i = 0; i < u.length; i++) if (v >= u[i][0]) { var x = v / u[i][0]; return (x >= 1000 ? Math.round(x).toLocaleString("en-US") : x.toFixed(x < 10 ? 1 : 0)) + " " + u[i][1]; }
    return Math.round(v).toLocaleString("en-US");
  }
  function splKind(n, o) {
    var whole = n === Math.round(n) && o === Math.round(o);
    if (!whole || n > 100 || o > 1000) return "adj";
    if (n < o) return "rev";
    if (o === 1) return "fwd";
    return n <= 20 && o <= 20 ? "odd" : "adj";
  }
  function splRatio(n, o, k) {
    var f = function (v) { return (+v).toLocaleString("en-US", { maximumFractionDigits: 3 }); };
    return k === "adj" ? "\u00D7" + (n / o).toFixed(3).replace(/0+$/, "").replace(/\.$/, "") + " adjustment" : f(n) + "-for-" + f(o);
  }
  function splChips(kinds, t) {
    var keys = ["rev", "fwd", "odd", "adj", "stk", "you"].sort(function (a, b) { return (kinds[b] ? 1 : 0) - (kinds[a] ? 1 : 0); });
    var open = S.splInfo && S.splInfo[0] === t ? S.splInfo[1] : null;
    var out = '<div class="splchips" role="group" aria-label="Learn the kinds of splits">' + keys.map(function (k) {
      return '<button type="button" class="splchip' + (open === k ? " on" : "") + (kinds[k] ? " here" : "") + '" data-splinfo="' + esc(t) + "|" + k + '" aria-expanded="' + (open === k) + '">' + (k === "you" ? "" : "? ") + SPL_INFO[k][0] + "</button>"; }).join("") + "</div>";
    if (open) out += '<div class="splexp"><b>' + SPL_INFO[open][0] + "</b><p>" + SPL_INFO[open][1] + "</p></div>";
    return out;
  }
  function splitHtml(r, coin) {
    var t = (coin ? "c:" : "s:") + (r.t || r.tk || "");
    if (coin) return '<div class="owners spl"><div class="owners-h"><b>Stock splits</b><span>Not used by coins</span></div><p class="note">Coins and tokens don\u2019t split. A few projects have swapped old tokens for new ones at a fixed rate (a redenomination or token migration); when that happened it shows in the project\u2019s own history and news, not here.</p>' + splChips({}, t) + "</div>";
    var d = r.spl;
    if (!d) return '<div class="owners spl"><div class="owners-h"><b>Stock splits</b><span>Being checked</span></div><p class="note">Split history for this stock is being filled in; every listed stock is being checked, biggest first.</p>' + splChips({}, t) + "</div>";
    var rows = d.s || [], kinds = {}, real = 1, nReal = 0;
    rows.forEach(function (x) { var k = splKind(x[1], x[2]); kinds[k] = 1; if (k !== "adj") { real *= x[1] / x[2]; nReal++; } });
    var nRev = rows.filter(function (x) { return splKind(x[1], x[2]) === "rev"; }).length;
    var head = '<div class="owners-h"><b>Stock splits</b><span>' + (nReal ? nReal + " split" + (nReal > 1 ? "s" : "") : "Never split") + (d.first ? " \u00B7 trading since " + esc(d.first.slice(0, 4)) : "") + "</span></div>";
    var out = "";
    if (d.up) { var ku = splKind(d.up[1], d.up[2]); kinds[ku] = 1;
      out += '<div class="splup ' + ku + '"><span class="lbadge ' + (ku === "rev" ? "warn" : "found") + '">Coming up</span> <b>' + splRatio(d.up[1], d.up[2], ku) + " " + (ku === "rev" ? "reverse split" : "split") + "</b> effective " + ddate(d.up[0]) + "</div>"; }
    if (rows.length) {
      out += '<ol class="lpath spllist">' + rows.map(function (x) {
        var k = splKind(x[1], x[2]);
        return "<li><span>" + ddate(x[0]) + '</span><small><span class="lbadge ' + (k === "rev" ? "bad" : k === "adj" ? "" : "good") + '">' + (k === "rev" ? "Reverse" : k === "adj" ? "Adjustment" : "Split") + "</span> " + splRatio(x[1], x[2], k) + "</small></li>"; }).join("") + "</ol>";
      var firstReal = rows.filter(function (x) { return splKind(x[1], x[2]) !== "adj"; }).pop();
      if (nReal) out += '<p class="lsum">1 share owned before the first split (' + esc(firstReal[0].slice(0, 4)) + ") is <b>" +
        (real >= 1 ? real.toLocaleString("en-US", { maximumFractionDigits: 2 }) + " shares" : real >= 0.0001 ? real.toLocaleString("en-US", { maximumFractionDigits: 4 }) + " of a share" : "almost nothing") + "</b> today" +
        (real < 1 ? ": it takes " + (1 / real >= 1e12 ? "about " + bigWords(1 / real) : Math.round(1 / real).toLocaleString("en-US")) + " old shares to make one share now." : ".") + "</p>";
      if (nRev >= 2) out += '<p class="note warnnote">' + nRev + " reverse splits: a pattern that usually comes with heavy dilution and a long falling price.</p>";
    } else if (!d.up) out += '<p class="note">' + esc(r.name || r.t) + " has never split its shares" + (d.first ? " since it started trading in " + esc(d.first.slice(0, 4)) : "") + ".</p>";
    out += splChips(kinds, t) + '<p class="note">Splits since the stock first traded, from Yahoo Finance; announced splits from Nasdaq\u2019s split calendar. Tap a bubble to learn what each kind means.</p>';
    return '<div class="owners spl">' + head + out + "</div>";
  }
  function etfLi(r) {
    var lpE = livePx(r.t, "s");
    var stats = [lpE ? ["Price", price(lpE[2]), (lpE[3] != null ? colored(lpE[3], sgn(lpE[3], 2)) + " today \u00B7 " : "") + "as of " + pxWhen()]
      : ["Price", r.price != null ? price(r.price) : "–", r.chg != null ? colored(r.chg, sgn(r.chg, 2)) + " today" : ""],
      ["1-year change", colored(r.chg52, sgn(r.chg52)), r.lo52 != null && r.hi52 != null ? "52-wk " + price(r.lo52) + "–" + price(r.hi52) : ""],
      ["Dividend yield", r.yield == null ? "–" : r.yield.toFixed(2) + "%", ""], ["Expense ratio", r.er == null ? "–" : r.er.toFixed(2) + "%", "per year"],
      ["Assets", money(r.aum), ""], ["YTD return", colored(r.ytd, sgn(r.ytd, 1)), ""], ["3-year avg", colored(r.r3, sgn(r.r3, 1)), "per year"],
      ["5-year avg", colored(r.r5, sgn(r.r5, 1)), "per year"]].concat(rangeRows(r.t, r.price));
    var mx = Math.max.apply(null, (r.top || []).map(function (x) { return x[2] || 0; }).concat([1]));
    return '<li class="idea"><div class="idea-h"><span class="rank">ETF</span><div class="idea-t"><b class="sym">' + esc(r.t) + "</b> " + esc(r.name) +
      '<div class="meta"><span>' + esc(r.family || "") + "</span>" + (r.category ? "<span>" + esc(r.category) + "</span>" : "") + "</div></div></div>" + aboutHtml("s:" + r.t, r.name) +
      '<dl class="stats">' + stats.map(function (x) { return "<div><dt>" + x[0] + "</dt><dd>" + x[1] + (x[2] ? "<small>" + x[2] + "</small>" : "") + "</dd></div>"; }).join("") + "</dl>" +
      (r.top && r.top.length ? '<div class="owners"><div class="owners-h"><b>What it holds</b><span>top 10 \u00B7 tap one to open it</span></div><ol class="holders">' + r.top.map(function (x) {
        var us = /^[A-Z][A-Z.\-]{0,5}$/.test(x[0] || ""), tag = us ? 'button type="button" class="hbtn" data-pick="s:' + esc(x[0]) + '"' : 'div class="hbtn" style="cursor:default"';   // foreign / swap-only holdings: no US page to open
        return "<li><" + tag + '><span class="hn"><b>' + esc(x[0] || "") + "</b> " + esc(x[1] || "") + '</span><span class="hb"><i style="width:' +
          Math.max(4, (x[2] || 0) / mx * 100).toFixed(0) + '%"></i></span><span class="hp">' + (x[2] == null ? "–" : x[2].toFixed(2) + "%") + "</span></" + (us ? "button" : "div") + "></li>"; }).join("") + "</ol>" +
        (r.sectors && r.sectors.length ? '<p class="note">Sectors: ' + r.sectors.map(function (x) { return esc(x[0].replace(/_/g, " ")) + " " + x[1].toFixed(1) + "%"; }).join(" \u00B7 ") + "</p>" : "") + "</div>" : "") +
      divHtml(r) + splitHtml(r) + holdersHtml(null, r) + "</li>";
  }
  function ideaLi(r, i) {
    var today = new Date().toISOString().slice(0, 10);
    var stats = [
      ["Revenue next FY", colored(r.fwd, sgn(r.fwd)), r.y0_rev && r.y1_rev ? money(r.y0_rev) + " → " + money(r.y1_rev) : ""],
      ["Analyst target", colored(r.up, sgn(r.up)), r.t_low != null && r.t_high != null ? "range " + price(r.t_low) + "–" + price(r.t_high) : ""],
      ["Estimates, 90 days", colored(r.revs, sgn(r.revs)), "this year's EPS"],
      ["EPS this → next FY", eps(r.y0_eps) + " → " + eps(r.y1_eps), r.y0_end ? "FY ends " + esc(r.y0_end) : ""],
      ["Revenue growth, TTM", colored(r.ttm, sgn(r.ttm)), "last 12 months"],
      ["Analysts", String(r.analysts || "–"), esc(r.rating || "")],
      ["Deals, 90 days", String(r.deals_90d || 0), "headlines"],
      [r.earnings && r.earnings < today ? "Last earnings" : "Next earnings", esc(r.earnings || "–"), ""],
      (function () {                                    // the newest price (prices.json) over the one this card was built with
        var lp = r.cur && r.cur !== "USD" ? null : livePx(r.t, "s");
        if (lp) return ["Price", price(lp[2]), (lp[3] != null ? colored(lp[3], sgn(lp[3], 2)) + " today \u00B7 " : "") + "as of " + pxWhen()];
        return ["Price", r.price != null ? price(r.price) + (r.cur && r.cur !== "USD" ? " " + esc(r.cur === "GBp" ? "pence" : r.cur) : "") : "–",
          (r.cur && r.cur !== "USD" ? "home listing \u00B7 targets in " + esc(r.cur === "GBp" ? "pence" : r.cur) + " \u00B7 " : "") + (r.as_of ? "as of " + esc(r.as_of) : (r.exch ? esc(r.exch) : ""))];
      })(),
      ["Market cap", money(r.mcap), ""],
      ["1-year change", colored(r.chg52, sgn(r.chg52)), r.lo52 != null && r.hi52 != null ? "52-wk " + price(r.lo52) + "–" + price(r.hi52) : ""]
    ];
    if (r.light) { stats[0][0] = "EPS growth next FY"; stats[0][2] = ""; stats = [stats[8], stats[9], stats[10], stats[3], stats[0], stats[1], stats[5]]; }   // basic data: what we have
    if (r.otc) stats = [["Price", r.price != null ? price(r.price) : "–", r.as_of ? "last trade " + esc(r.as_of) : ""], ["Market", esc(r.otc_tier || "OTC"), "over the counter"],
      ["1-year change", colored(r.chg52, sgn(r.chg52)), r.lo52 != null && r.hi52 != null ? "52-wk " + price(r.lo52) + "–" + price(r.hi52) : ""]];
    if (!(r.cur && r.cur !== "USD")) stats = stats.concat(rangeRows(r.t, r.price));   // 7-day and 30-day high / low
    return '<li class="idea"><div class="idea-h"><span class="rank">' + (i + 1) + '</span><div class="idea-t"><b class="sym">' + esc(r.t) +
      "</b> " + esc(r.name) + '<div class="meta">' + ((r.secs && r.secs.length) ? r.secs.map(secTag).join("") :
        '<span class="sec-tag"><span class="dot" style="--sec:var(--sec-sp500)"></span>' + (r.sec === "sp500" ? "S&amp;P index" : r.otc ? "OTC stock" : "US stock") + "</span>") +
        (r.industry ? "<span>" + esc(r.industry) + "</span>" : r.sector ? "<span>" + esc(r.sector) + "</span>" : "") + "</div></div>" +
      (r.otc ? "" : '<span class="score tappable ' + r.tier + '" role="button" tabindex="0" data-rate="s:' + esc(r.t) + '" title="Signal score out of 100: tap to see how it is worked out">' + Math.round(r.score) + "</span>") + "</div>" +
      (r.former && r.former.length ? '<p class="note formerly">Formerly ' + r.former.slice(0, 3).map(function (f) { return esc(f[0]) + (f[1] ? " (until " + esc(f[1].slice(0, 4)) + ")" : ""); }).join(", ") + "</p>" : "") +
      '<div class="vrow">' + verdictPill(r.verdict, r.otc ? null : "s:" + r.t) + '<span class="note">' + (r.otc ? "Over-the-counter stock: no analyst coverage or Bag Benders HQ rating. Prices can be stale and trading thin." :
        "Analysts: " + esc(r.rating || "no consensus") + (r.light ? "" : " (" + (r.analysts || 0) + ")") + " · Signals " + Math.round(r.score) + "/100" +
      (r.light ? " · full report fills in within a few hours" : "")) + "</span></div>" + aboutHtml("s:" + r.t, r.name) +
      '<dl class="stats">' + stats.map(function (s) {
        return "<div><dt>" + s[0] + "</dt><dd>" + s[1] + (s[2] ? "<small>" + s[2] + "</small>" : "") + "</dd></div>"; }).join("") + "</dl>" +
      (r.flags.length ? '<div class="meta">' + r.flags.map(function (f) { return '<span class="badge rumor">' + esc(f) + "</span>"; }).join("") + "</div>" : "") +
      divHtml(r) + splitHtml(r) + leadHtml(r) + polHtml(r) + holdersHtml(r.holders, r) + "</li>";
  }
  // ---------- Invest search: every US-listed stock and ~2,500 coins. data/search-index.json (small) loads when the search
  // box is used; the full card comes from data/s/<shard>.json only for the result that's opened. Live headlines come from
  // Google News (via rss2json, which lets a web page read the feed) the moment a result opens.
  var SX = { idx: null, loading: false, error: null, shards: {}, news: {} };
  function shardOf(key) { var h = 0; for (var i = 0; i < key.length; i++) h = (h + (i + 1) * key.charCodeAt(i)) % 100003; return h % 40; }
  function verdictPill(v, key) {
    if (!v) return "";
    var label = typeof v === "string" ? v : v.label, strong = typeof v === "string" ? /^Strong Buy/.test(v) : v.strong;
    var cls = strong ? "strong" : /^(Buy|Positive)/.test(label) ? "good" : /^Hold/.test(label) ? "hold" : /^Not rated/.test(label) ? "hold" : "no";
    return '<span class="verdict ' + cls + (key ? " tappable" : "") + '"' + (key ? ' role="button" tabindex="0" data-rate="' + esc(key) + '"' : "") + ' title="Bag Benders HQ rating: a screen, not advice' + (key ? " (tap to see how it is worked out)" : "") + '">' + (strong ? "★ " : "") + esc(label) + (key ? ' <small aria-hidden="true">ⓘ</small>' : "") + "</span>";
  }
  // "How it's rated": tap a rating or score on an Invest card to see the signal score worked out and the rating rules
  function rateRec(key) {
    var v = investData() || {}, t = key.slice(2);
    if (key[0] === "c") return (v.crypto || []).filter(function (r) { return r.t === t; })[0] || null;
    return (v.all || []).concat(v.growth || [], v.rising || []).filter(function (r) { return r && r.t === t; })[0] || null;
  }
  function rateHtml(key) {
    var r = rateRec(key); if (!r) return '<p class="note">The numbers for this one are not loaded yet.</p>';
    var coin = key[0] === "c", sb = r.sb || null, ok = function (b) { return '<b class="' + (b ? "up" : "down") + '">' + (b ? "✓" : "✗") + "</b> "; };
    var F = coin ? [["30-day price change", 30, colored(r.r30, sgn(r.r30, 1))], ["7-day price change", 15, colored(r.r7, sgn(r.r7, 1))], ["200-day price change", 15, colored(r.r200, sgn(r.r200))],
                    ["News, last 30 days", 20, String(r.news30 || 0) + " headlines"], ["Trading activity (24h volume / market cap)", 20, r.turnover == null ? "–" : r.turnover.toFixed(1) + "%"]]
      : [["Forward revenue growth", 30, colored(r.fwd, sgn(r.fwd))], ["Upside to analysts’ average target", 25, colored(r.up, sgn(r.up))], ["Analysts’ estimate changes, 90 days", 20, colored(r.revs, sgn(r.revs, 1))],
         ["Analyst consensus", 15, esc(r.rating || "none") + (r.analysts ? " (" + r.analysts + ")" : "")], ["Deal news, 90 days", 10, String(r.deals_90d || 0) + " headlines"]];
    var rows = F.map(function (f, i) { var rk = sb ? sb[i] : null, pts = rk == null ? null : f[1] * rk / 100;
      return "<tr><td>" + f[0] + "<small>" + f[2] + "</small></td><td>" + f[1] + "%</td><td>" + (rk == null ? "–" : "beats " + rk + "%") + "</td><td><b>" + (pts == null ? "–" : pts.toFixed(1)) + "</b></td></tr>"; }).join("");
    var out = '<h3 class="rt-h">Signal score <b class="score ' + esc(r.tier || "") + '">' + Math.round(r.score) + "</b> / 100</h3>" +
      '<p class="note">' + (coin ? "Crypto has no analysts, so the score is momentum, news and trading activity." : "Five signals, each ranked against every stock in the screen.") +
      " Each signal’s rank (0 = lowest of all, 100 = highest) times its weight gives its points; the points add up to the score.</p>" +
      '<table class="rt-t"><thead><tr><th>Signal</th><th>Weight</th><th>Rank</th><th>Points</th></tr></thead><tbody>' + rows + "</tbody></table>" +
      (sb ? "" : '<p class="note">Each signal’s rank shows here from the next update.</p>');
    var sc = r.score || 0, L = (r.verdict && r.verdict.label) || "";
    var li = function (on, html) { return "<li" + (on ? ' class="on"' : "") + ">" + html + "</li>"; };
    if (coin) {
      var big = (r.mcap || 0) >= 1e8, clean = !(r.flags || []).some(function (f) { return /check price data|thin trading/.test(f); });
      out += '<h3 class="rt-h">The rating: ' + verdictPill(r.verdict) + '</h3><ul class="rt-rules">' +
        li(L === "Strong Buy signal", "<b>Strong Buy signal</b> needs all three: " + ok(sc >= 70) + "score 70+ " + ok(big) + "market cap $100M+ (" + money(r.mcap) + ") " + ok(clean) + "clean price and trading data") +
        li(L === "Positive signal", "<b>Positive signal</b>: " + ok(sc >= 55) + "score 55+") +
        li(L === "Not a strong buy", "<b>Not a strong buy</b>: anything below") + "</ul>";
    } else {
      var n = r.analysts || 0, rt = (r.rating || "").toLowerCase();
      out += '<h3 class="rt-h">The rating: ' + verdictPill(r.verdict) + '</h3><ul class="rt-rules">' +
        li(L === "Strong Buy", "<b>Strong Buy</b> needs all three: " + ok(n >= 3) + "3+ analysts (" + n + ") " + ok(rt === "strong buy") + "consensus Strong Buy " + ok(sc >= 70) + "score 70+") +
        li(L === "Buy", "<b>Buy</b>: " + ok(n >= 3) + "3+ analysts " + ok(rt === "strong buy" || rt === "buy") + "consensus Buy or better " + ok(sc >= 55) + "score 55+") +
        li(L === "Not a buy", "<b>Not a buy</b>: analysts’ consensus is Underperform or Sell") +
        li(L === "Not rated", "<b>Not rated</b>: fewer than 3 analysts cover it") +
        li(L === "Hold", "<b>Hold</b>: everything else") + "</ul>";
    }
    return out + '<p class="note">Bag Benders HQ’s screen, not advice. The score compares this ' + (coin ? "coin with the others in the crypto screen" : "stock with the others in the screen") + ", so it moves as they do." + (r.as_of ? " Data as of " + esc(r.as_of) + "." : "") + "</p>";
  }
  function rateOpen(key) {
    var r = rateRec(key), old = document.getElementById("ratePop"); if (old) old.remove();
    var el = document.createElement("div"); el.id = "ratePop"; el.className = "ratepop";
    el.innerHTML = '<div class="ratebg" data-rateclose="1"></div><section class="ratecard" role="dialog" aria-label="How the rating is worked out"><div class="ratehd"><b>How ' + esc(r ? (r.tk || r.t) : "it") + " is rated</b>" +
      '<button type="button" class="fpop-x" data-rateclose="1" aria-label="Close">✕</button></div>' + rateHtml(key) + "</section>";
    document.body.appendChild(el);
  }
  document.addEventListener("click", function (e) {
    var c = e.target.closest && e.target.closest("[data-rateclose]"); if (c) { var p_ = document.getElementById("ratePop"); if (p_) p_.remove(); return; }
    var b = e.target.closest && e.target.closest("[data-rate]"); if (!b) return;
    e.preventDefault(); e.stopPropagation(); rateOpen(b.getAttribute("data-rate"));
  }, true);
  function loadSearch() {
    if (SX.idx || SX.loading) return;
    SX.loading = true;
    fetch("data/search-index.json?t=" + Math.floor(Date.now() / 600000), { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("server said " + r.status);
      return r.json();
    }).then(function (j) { SX.idx = j; SX.error = null; }).catch(function (e) { SX.error = e.message || "network error"; })
      .then(function () { SX.loading = false; showResults(); if (S.sheet && !S.sheet.key) render(); });
  }
  // everyday names people search by that aren't the listed name (Ripple is listed as XRP, Google as Alphabet...)
  var ALIAS = { ripple: ["XRP", "XRP-USD"], "ripple xrp": ["XRP", "XRP-USD"], "binance coin": ["BNB", "BNB-USD"], binance: ["BNB", "BNB-USD"],
    polygon: ["POL"], matic: ["POL"], ether: ["ETH", "ETH-USD"], tron: ["TRX", "TRX-USD"], "usd coin": ["USDC"], google: ["GOOGL", "GOOG"],
    facebook: ["META"], instagram: ["META"], microstrategy: ["MSTR"], "s&p 500": ["SPY", "^GSPC", "ES=F"], "s&p": ["SPY", "^GSPC", "ES=F"],
    sp500: ["SPY", "^GSPC", "ES=F"], "dow jones": ["^DJI", "YM=F", "DIA"], "nasdaq 100": ["QQQ", "^NDX", "NQ=F"], bitcoin: ["BTC", "BTC-USD"],
    "e-mini": ["NQ=F", "ES=F", "YM=F"], emini: ["NQ=F", "ES=F", "YM=F"], "e mini": ["NQ=F", "ES=F", "YM=F"], futures: ["NQ=F", "ES=F", "YM=F"],
    "index futures": ["NQ=F", "ES=F", "YM=F"], nq: ["NQ=F"], es: ["ES=F"], ym: ["YM=F"], mnq: ["NQ=F"], mes: ["ES=F"], mym: ["YM=F"],
    "nasdaq futures": ["NQ=F"], "nasdaq e-mini": ["NQ=F"], "s&p futures": ["ES=F"], "s&p 500 futures": ["ES=F"], "dow futures": ["YM=F"], "mini dow": ["YM=F"],
    ethereum: ["ETH", "ETH-USD"], solana: ["SOL", "SOL-USD"], dogecoin: ["DOGE", "DOGE-USD"], cardano: ["ADA", "ADA-USD"],
    avalanche: ["AVAX", "AVAX-USD"], chainlink: ["LINK", "LINK-USD"], litecoin: ["LTC", "LTC-USD"], stellar: ["XLM", "XLM-USD"],
    "shiba inu": ["SHIB", "SHIB-USD"], shiba: ["SHIB", "SHIB-USD"], hyperliquid: ["HYPE"], toncoin: ["TON11419-USD"], gold: ["GC=F"], "gold futures": ["GC=F"],
    oil: ["CL=F"], "crude oil": ["CL=F"], "oil futures": ["CL=F"], wti: ["CL=F"], silver: ["SI=F"], "silver futures": ["SI=F"], "berkshire": ["BRK-B", "BRK-A"] };
  function aliasSyms(q) {                              // tickers the query names by nickname (also while it's still being typed)
    var out = {};
    Object.keys(ALIAS).forEach(function (k) { if (k === q || (q.length >= 3 && k.indexOf(q) === 0)) ALIAS[k].forEach(function (t) { out[t] = 1; }); });
    return out;
  }
  function searchMatches(q) {
    q = q.trim().toLowerCase();
    if (!q || !SX.idx) return [];
    var out = [];
    var al = aliasSyms(q);
    SX.idx.stocks.forEach(function (r) {        // [ticker, name, verdict, strong, score, tracked, former names "a|b", otc]
      var t = r[0].toLowerCase(), n = r[1].toLowerCase(), f = (r[6] || "").toLowerCase(), rank, was = "";
      if (t === q) rank = 0; else if (al[r[0]]) rank = 0.4; else if (n === q) rank = 0.5; else if (t.indexOf(q) === 0) rank = 1; else if (n.indexOf(q) === 0) rank = 2; else if (n.indexOf(q) >= 0) rank = 3;
      else if (q.length >= 3 && f.indexOf(q) >= 0) {                    // an old company name: "mullen" -> BINI (formerly Mullen Automotive)
        rank = f.split("|").some(function (x) { return x.indexOf(q) === 0; }) ? 2.2 : 3.2;
        was = (r[6].split("|").filter(function (x) { return x.toLowerCase().indexOf(q) >= 0; })[0]) || "";
      } else return;
      if (r[7]) rank += 0.05;                                            // a listed stock with the same name comes first
      out.push({ kind: "stock", id: r[0], sym: r[0], name: r[1] + (was ? " (formerly " + was + ")" : ""), v: r[2], score: r[4], tag: r[7] ? "OTC" : r[5] ? "Tracked" : "Stock", rank: rank });
    });
    SX.idx.coins.forEach(function (r) {         // [id, ticker, name, verdict, strong, score, mcap rank]
      var t = r[1].toLowerCase(), n = r[2].toLowerCase(), rank;
      if (t === q) rank = 0; else if (al[r[1]] && (r[6] || 9999) <= 300) rank = 0.4; else if (n === q) rank = 0.5; else if (t.indexOf(q) === 0) rank = 1; else if (n.indexOf(q) === 0) rank = 2; else if (n.indexOf(q) >= 0) rank = 3; else return;
      out.push({ kind: "coin", id: r[0], sym: r[1], name: r[2], v: r[3], score: r[5], tag: "Crypto" + (r[6] ? " #" + r[6] : ""), rank: rank + (r[6] ? Math.min(r[6], 3000) / 10000 : 0.3) });
    });
    out.sort(function (a, b) { return a.rank - b.rank || b.score - a.score; });
    return out.slice(0, 25);
  }
  function resultsHtml(q) {
    q = q == null ? (S.q || "") : q;
    if (!q.trim()) return "";
    if (!SX.idx) return '<p class="note">' + (SX.error ? "Couldn't load the search list (" + esc(SX.error) + ")." : "Loading the search list…") + "</p>";
    var m = searchMatches(q), inst = instResultsHtml(q);
    if (!m.length) return inst || '<p class="empty">No match for "' + esc(q) + '". Search covers every stock on Nasdaq, NYSE and NYSE American, about 2,500 OTC stocks that file with the SEC, old company names, about 2,500 coins, and every institution that files a 13F (type 3+ letters of its name).</p>';
    return (inst && m[0].rank >= 2 ? inst : "") + '<ol class="sres">' + m.map(function (x) {
      return '<li><button type="button" data-pick="' + (x.kind === "coin" ? "c:" : "s:") + esc(x.id) + '"><b class="sym">' + esc(x.sym) + "</b><span class=\"sn\">" + esc(x.name) + "</span>" +
        '<span class="sk">' + esc(x.tag) + "</span>" + verdictPill(x.v) + "</button></li>";
    }).join("") + "</ol>" + (inst && m[0].rank < 2 ? inst : "");
  }
  // ---------- Institutions (13F filers): search any manager, see everything it holds, bought and sold (pulse/managers.py)
  var I13 = (function () { try { var q = new URLSearchParams(location.search).get("i13"); if (q && /^https?:\/\/(127\.0\.0\.1|localhost)[:/]/.test(q)) return q; } catch (e) {}
    return "https://teapoop0001.github.io/market-pulse-13f/"; })();   // its own small site, updated once a quarter (pulse/managers.py); ?i13= only for local testing
  var IX = { d: null, loading: false, err: false, recs: {}, busy: {} };
  function loadInst(cb) {
    if (IX.d) { cb && cb(); return; }
    if (IX.loading) return;
    IX.loading = true;
    fetch(I13 + "index.json?t=" + Math.floor(Date.now() / 3600000), { cache: "no-store" }).then(function (x) { return x.json(); })
      .then(function (j) { IX.d = j; IX.d.f = j.m.map(function (r) { return " " + instFold(r[1]) + " "; }); }).catch(function () { IX.err = true; })
      .then(function () { IX.loading = false; showResults(); if (cb) cb(); else if (S.inst) render(); });
  }
  function instFold(x) { return String(x || "").toLowerCase().replace(/&/g, " and ").replace(/[^a-z0-9 ]+/g, " ").replace(/\s+/g, " ").trim(); }
  function instMatches(q, n) {
    var words = instFold(q).split(" ").filter(Boolean); if (!words.length || !IX.d) return [];
    var out = [];
    for (var i = 0; i < IX.d.m.length && out.length < (n || 8); i++) {         // the index is biggest first, so the big names lead
      var f = IX.d.f[i];
      if (words.every(function (w) { return f.indexOf(" " + w) >= 0; })) out.push(IX.d.m[i]);
    }
    return out;
  }
  function instResultsHtml(q) {
    if (instFold(q).replace(/ /g, "").length < 3) return "";
    if (!IX.d) { loadInst(); return IX.err ? "" : '<p class="note">Looking through institutions…</p>'; }
    var m = instMatches(q, 8); if (!m.length) return "";
    return '<p class="note ihead">Institutions · 13F holdings, ' + esc(qtrName(IX.d.q)) + '</p><ol class="sres">' + m.map(function (r) {
      return '<li><button type="button" data-inst="' + esc(r[0]) + '"><b class="sym">13F</b><span class="sn">' + esc(r[1]) + '<small class="isz">' + money(r[2]) + " · " + r[3].toLocaleString() + " positions" + (r[4] ? " · " + esc(r[4]) : "") +
        "</small></span></button></li>"; }).join("") + "</ol>";
  }
  function qtrName(q) { if (!q) return ""; var e = { 1: "Mar 31", 2: "Jun 30", 3: "Sep 30", 4: "Dec 31" }[q.charAt(5)]; return e + ", " + q.slice(0, 4); }
  function loadInstRec(cik) {
    if (IX.recs[cik] || IX.busy[cik]) return;
    IX.busy[cik] = 1;
    fetch(I13 + "m/" + encodeURIComponent(cik) + ".json?t=" + Math.floor(Date.now() / 3600000), { cache: "no-store" }).then(function (x) { return x.json(); })
      .then(function (j) { IX.recs[cik] = j; }).catch(function () { IX.recs[cik] = false; })
      .then(function () { IX.busy[cik] = 0; if (S.inst === cik) render(); });
  }
  function stockRow(t) {                               // the search list's record for a ticker: [ticker, name, verdict, strong, score, ...]
    if (!SX.idx) return null;
    if (!SX.byT) { SX.byT = {}; SX.idx.stocks.forEach(function (r) { SX.byT[r[0]] = r; }); }
    return SX.byT[t] || null;
  }
  function instTk(t, issuer) {                         // a ticker that opens its full card, with its Market Pulse rating
    var r = t ? stockRow(t) : null;
    if (!r) return '<span class="ptk nt">' + esc(t || "no ticker") + "</span>";
    return '<button type="button" class="ptk" data-pick="s:' + esc(t) + '">' + esc(t) + "</button>";
  }
  function instRating(t) {
    var r = t ? stockRow(t) : null;
    return r && r[2] ? verdictPill({ label: r[2], strong: !!r[3] }) + (r[4] ? '<span class="iscore">' + r[4] + "</span>" : "") : "";
  }
  function qLabel(q) { return q ? "Q" + q.charAt(5) + " " + q.slice(0, 4) : ""; }
  function instHist(d, h, nowVal, pct) {             // h = shares per quarter, newest first (null = no 13F filed that quarter)
    if (!h || !h.length) return "";
    var qs = d.qs || [d.q, d.pq], mx = Math.max.apply(null, h.map(function (v) { return v || 0; }).concat([1]));
    var k = 0; while (k + 1 < h.length && h[k + 1]) k++;
    var since = !h[0] ? "" : k === h.length - 1 && h[k] ? "held since before " + qLabel(qs[k]) : "first reported " + qLabel(qs[k]);
    var bars = h.slice().reverse().map(function (v) { return '<i style="height:' + Math.max(v ? 8 : 2, (v || 0) / mx * 100).toFixed(0) + '%"></i>'; }).join("");
    var rows = h.map(function (v, i) {
      var p0 = h[i + 1], c = v == null || p0 == null ? null : v - p0, tag;
      if (v == null) tag = '<span class="muted">no filing</span>';
      else if (c == null) tag = "";
      else if (c === 0) tag = v ? "held" : "–";
      else if (!p0) tag = colored(1, "NEW +" + nfmt(v));
      else if (!v) tag = colored(-1, "sold all " + nfmt(p0));
      else tag = colored(c, (c > 0 ? "bought " : "sold ") + nfmt(Math.abs(c)) + " (" + (c > 0 ? "+" : "−") + Math.abs(c / p0 * 100).toFixed(c / p0 > -0.1 && c / p0 < 0.1 ? 1 : 0) + "%)");
      return "<tr><td>" + qLabel(qs[i]) + "</td><td>" + (v == null ? "–" : v ? nfmt(v) : "0") + "</td><td>" + tag + "</td></tr>";
    }).join("");
    return '<div class="ihist"><div class="ihist-h"><span class="spark-q">' + bars + "</span><span>" + (since ? esc(since) : "") +
      (nowVal != null ? "<br><b>" + money(nowVal) + "</b>" + (pct != null ? " · " + pct.toFixed(2) + "% of the portfolio" : "") : "") + "</span></div>" +
      '<table class="qhist"><tr><th>Quarter end</th><th>Shares</th><th>Change</th></tr>' + rows + "</table>" +
      '<p class="note">From its 13F filings: shares held at each quarter end. The exact days it bought or sold aren’t reported, only the quarter.</p></div>';
  }
  function instFind(d, r) {                          // the holding (or sold-out position) a Buying / Selling row refers to
    var f = function (L) { return (L || []).filter(function (p) { return p[0] === r[0] && p[1] === r[1]; })[0]; };
    var p = f(d.pos); if (p) return { h: p[7], v: p[2], pct: p[4] };
    var q = f(d.sold); if (q) return { h: q[4], v: 0, pct: null };
    return null;
  }
  function viewInst(cik) {
    var back = '<button type="button" class="deep-btn" data-instback="1">' + instBackLabel() + "</button>";
    var d = IX.recs[cik];
    if (!SX.idx) loadSearch();
    if (d === undefined) { loadInstRec(cik); return back + '<p class="empty">Loading the portfolio…</p>'; }
    if (!d) return back + '<p class="empty">Couldn’t load this institution. Try again in a moment.</p>';
    var c = d.c || {}, tab = S.itab || "hold", sort = S.isort || "size";
    var out = back + searchBar() + '<div class="ihead2"><h2 class="v">' + esc(d.n) + '</h2><p class="lede">' + (d.st ? esc(d.st) + " · " : "") + "13F holdings as of " + esc(qtrName(d.q)) +
      " (filed " + esc(d.filed) + ")" + (d.pq ? ", compared with " + esc(qtrName(d.pq)) : ", its first report") + ". Tap a ticker for its full card.</p></div>" +
      '<div class="dstats">' + [[money(d.v), "in US stocks & funds"], [d.np.toLocaleString(), "positions"], ['<span class="up">' + (c.new || 0) + "</span>", "new"], ['<span class="up">' + (c.add || 0) + "</span>", "added to"],
        ['<span class="down">' + (c.trim || 0) + "</span>", "trimmed"], ['<span class="down">' + (c.sold || 0) + "</span>", "sold out"]]
        .map(function (x) { return "<div><b>" + x[0] + "</b><small>" + x[1] + "</small></div>"; }).join("") + "</div>";
    var tabs = [["hold", "Holdings"], ["buy", "Buying"], ["sell", "Selling"], ["sold", "Sold out"]];
    out += '<div class="chips" role="group" aria-label="Portfolio view">' + tabs.map(function (x) { return chip("itab", x[1], tab === x[0], x[0]); }).join("") + "</div>";
    var shown = S.iShown || 50;
    if (tab === "hold") {
      var rows = (d.pos || []).map(function (r, i) { return { r: r, i: i }; });
      if (sort === "rated") rows.sort(function (a, b) { var x = stockRow(a.r[0]), y = stockRow(b.r[0]); return ((y && y[4]) || -1) - ((x && x[4]) || -1) || a.i - b.i; });
      out += '<div class="seg" role="group" aria-label="Order"><button type="button" data-isort="size" aria-pressed="' + (sort === "size") + '">Biggest positions</button>' +
        '<button type="button" data-isort="rated" aria-pressed="' + (sort === "rated") + '">Best Bag Benders HQ rating</button></div>';
      var mx = d.pos && d.pos.length ? d.pos[0][4] : 1;
      out += '<ol class="ptrs ipos">' + rows.slice(0, shown).map(function (o) {
        var r = o.r, st = r[5], badge = st === "N" ? '<span class="lbadge found">NEW</span>' : st === "A" ? '<span class="up">+' + (r[6] > 999 ? ">999" : r[6]) + "% shares</span>" :
          st === "T" ? '<span class="down">' + r[6] + "% shares</span>" : st === "H" ? "<span>held</span>" : "";
        var key = "h:" + o.i, open = S.iopen === key;
        return '<li class="ptr' + (open ? " open" : "") + '"><div class="pt1"><span class="prk">' + (o.i + 1) + "</span>" + instTk(r[0]) +
          '<button type="button" class="iname" data-iopen="' + key + '" aria-expanded="' + open + '">' + esc(r[1]) + (r[7] ? ' <span class="ichev">' + (open ? "▴" : "▾") + "</span>" : "") + "</button>" + instRating(r[0]) + "</div>" +
          '<div class="pt2"><span class="ibar"><i style="width:' + Math.max(2, r[4] / mx * 100).toFixed(0) + '%"></i></span><span class="pamt">' + r[4].toFixed(2) + "% · " + money(r[2]) + "</span><span>" + nfmt(r[3]) + " sh</span>" + badge + "</div>" +
          (open ? instHist(d, r[7], r[2], r[4]) : "") + "</li>"; }).join("") + "</ol>";
      if ((d.pos || []).length > shown) out += '<button type="button" class="more" data-imore="1">Show more</button>';
      if (d.np > (d.pos || []).length) out += '<p class="note">The ' + (d.pos || []).length + " biggest of " + d.np.toLocaleString() + " positions are listed.</p>";
    } else {
      var L = tab === "buy" ? d.buys : tab === "sell" ? d.sells : d.sold, empty = d.pq ? "Nothing here this quarter." : "This is its first 13F report, so there’s nothing to compare.";
      var note = tab === "buy" ? "New positions and positions it added to, ranked by dollars put in (shares bought × the quarter-end price)." :
        tab === "sell" ? "Positions it trimmed or sold completely, ranked by dollars taken out." : "Everything it held at " + qtrName(d.pq) + " and no longer reports.";
      out += '<p class="note">' + note + "</p>" + (L && L.length ? '<ol class="ptrs">' + L.map(function (r, i) {
        var tag = tab === "buy" ? ((d.pos || []).some(function (p) { return p[0] === r[0] && p[1] === r[1] && p[5] === "N"; }) ? '<span class="lbadge found">NEW</span>' : '<span class="up">added</span>') :
          tab === "sell" ? (r[3] === "S" ? '<span class="lbadge bad">SOLD OUT</span>' : '<span class="down">trimmed</span>') : "";
        var key = tab + ":" + i, open = S.iopen === key, hit = tab === "sold" ? { h: r[4], v: 0, pct: null } : instFind(d, r);
        return '<li class="ptr' + (open ? " open" : "") + '"><div class="pt1"><span class="prk">' + (i + 1) + "</span>" + instTk(r[0]) +
          '<button type="button" class="iname" data-iopen="' + key + '" aria-expanded="' + open + '">' + esc(r[1]) + (hit && hit.h ? ' <span class="ichev">' + (open ? "▴" : "▾") + "</span>" : "") + "</button>" + instRating(r[0]) + "</div>" +
          '<div class="pt2"><span class="pamt ' + (tab === "buy" ? "up" : "down") + '">' + (tab === "buy" ? "+" : tab === "sell" ? "−" : "") + money(r[2]) + "</span>" + (tab === "sold" ? "<span>" + nfmt(r[3]) + " sh last quarter</span>" : "") + tag + "</div>" +
          (open && hit ? instHist(d, hit.h, hit.v || null, hit.pct) : "") + "</li>"; }).join("") + "</ol>"
        : '<p class="empty">' + empty + "</p>");
    }
    return out + '<p class="note">From the SEC’s Form 13F data: managers with $100M+ report their US-listed stock and fund positions 45 days after each quarter ends, so this is a snapshot, not today’s portfolio. ' +
      "Shares only (options not included). Tap a company for its quarter-by-quarter history. Ratings are Bag Benders HQ’s screen, not advice.</p>";
  }
  // where you came from, so "‹ Back" returns to the exact asset card (stack: asset -> institution -> asset -> institution...)
  function instRemember() {
    var pb = document.querySelector(".fpop-body");
    (S.instStack = S.instStack || []).push({ view: S.view, hash: location.hash, inst: S.inst, itab: S.itab, pick: S.pick, pickIn: S.pickIn, sheet: S.sheet, fpop: S.fpop,
      page: S.investPage, hopen: S.hopen, deep: S.deep, htab: S.htab, y: window.scrollY, py: pb ? pb.scrollTop : 0 });
    if (S.instStack.length > 12) S.instStack.shift();
  }
  function instBackLabel() {
    var o = (S.instStack || [])[(S.instStack || []).length - 1];
    if (!o) return "‹ Invest";
    var key = o.sheet ? (o.sheet.key || o.sheet.sym || "") : o.pick || "";
    if (key) { var r = key.indexOf("c:") === 0 && SX.idx ? (SX.idx.coins.filter(function (c) { return c[0] === key.slice(2); })[0] || [])[1] : null;
      return "‹ Back to " + esc(r || key.replace(/^[sc]:/, "").toUpperCase()); }
    if (o.inst && IX.recs[o.inst]) return "‹ Back to " + esc(IX.recs[o.inst].n);
    return "‹ Back";
  }
  function instGoBack() {
    var o = (S.instStack || []).pop();
    if (!o) { S.inst = null; S.pick = null; render(); window.scrollTo(0, 0); return; }
    function apply() {
      S.inst = o.inst; S.itab = o.itab || "hold"; S.pick = o.pick; S.pickIn = o.pickIn; S.sheet = o.sheet; S.fpop = o.fpop; S.investPage = o.page;
      S.hopen = o.hopen; S.deep = o.deep; S.htab = o.htab;
      if (o.pick && !SX.shards[shardOf(o.pick)]) openPick(o.pick); else render();
      setTimeout(function () { window.scrollTo(0, o.y); var pb = document.querySelector(".fpop-body"); if (pb) pb.scrollTop = o.py; }, 40);
    }
    if (o.hash !== location.hash) { window.addEventListener("hashchange", function () { setTimeout(apply, 0); }, { once: true }); location.hash = o.hash || "#live"; }
    else apply();
  }
  function instOpen(cik) {
    S.inst = cik; S.itab = "hold"; S.iShown = 50; S.investPage = null; S.fpop = false; S.pick = null; S.sheet = null; S.q = ""; S.fq = "";
    if (S.view !== "invest") location.hash = "#invest"; else { render(); window.scrollTo(0, 0); }
  }
  // a holder on a stock's card -> that institution's whole portfolio (matched by name in the 13F list)
  function openInstByName(name) {
    instRemember();
    loadInst(function () {
      var m = instMatches(String(name).replace(/\b(inc|llc|lp|ltd|corp|co|company|the|n a|na|plc)\b\.?/gi, " "), 1);
      if (!m.length) { S.instStack.pop(); S.q = name; S.inst = null; render(); window.scrollTo(0, 0); return; }   // no exact match: show the search for that name
      instOpen(m[0][0]);
    });
  }
  function showResults() {
    var el = document.getElementById("sresults"); if (el) el.innerHTML = resultsHtml();
    var fl = document.getElementById("fresults"); if (fl) fl.innerHTML = fresultsHtml();
  }
  function pickedRecord() { var sh = S.pick ? SX.shards[shardOf(S.pick)] : null; return sh ? sh[S.pick] : null; }
  function histBlock(key) {                            // 5-year price history on a search result card
    var hs = histFor(key);
    if (hs === undefined) { loadHist([key], function () { if (S.pick === key || (S.sheet && S.sheet.key === key)) render(); }); return ""; }
    if (!hs) return "";
    var cell = function (label, v, sub) {
      return "<div><dt>" + label + "</dt><dd>" + (v == null ? "–" : colored(v, sgn(v, 1))) + (sub ? "<small>" + sub + "</small>" : "") + "</dd></div>"; };
    return '<div class="hist5"><h3 class="k">Price history · ' + (hs.yrs >= 4.9 ? "5 years" : "since " + hs.s) + "</h3>" + sparkHtml(hs.m) +
      '<dl class="stats">' + cell("1 year", hs.r1) + cell("3 years", hs.r3, "per year") + cell("5 years", hs.r5, "per year") +
      "<div><dt>Worst drop</dt><dd>" + colored(hs.mdd, sgn(hs.mdd)) + "</dd></div>" +
      "<div><dt>Swings</dt><dd>±" + Math.round(hs.vol) + "%<small>a year (volatility)</small></dd></div>" +
      (hs.beta != null ? "<div><dt>Moves with market</dt><dd>" + hs.beta.toFixed(2) + "×<small>beta to the S&amp;P 500</small></dd></div>" : "") + "</dl></div>";
  }
  function openPick(key) {
    S.pick = key;
    var n = shardOf(key);
    if (SX.shards[n]) { render(); scrollToPick(); loadNews(); return; }
    render();
    fetch("data/s/" + n + ".json?t=" + Math.floor(Date.now() / 600000), { cache: "no-store" }).then(function (r) { return r.json(); })
      .then(function (j) { SX.shards[n] = j; }).catch(function () { SX.shards[n] = {}; })
      .then(function () { render(); scrollToPick(); loadNews(); });
  }
  function scrollToPick() {
    if (S.pickIn === "pop") { var pb = document.querySelector(".fpop-body"); if (pb) pb.scrollTop = 0; return; }   // stay put: the card opens in the bubble
    var pk = document.querySelector(".picked"); if (pk) pk.scrollIntoView({ block: "start", behavior: "smooth" });
  }

  // live headlines + plans & moves for the opened result
  var PLAN_RE = /\b(plans?|planning|to launch|launch(es|ed)?|unveil(s|ed)?|partner(s|ship|ed)?|collaborat\w*|acquir\w*|acquisition|merg(er|es|ed|ing)|expan(d|ds|ded|sion)|files? for|filed|etf|listing|lists? on|contract|deal|agreement|joint venture|raises?|funding|roadmap|upgrade|mainnet|integrat\w*|approv\w*|buyback|guidance|offering|spin-?off|rebrand\w*|pilot|rollout|roll out|deploy\w*|signs?|inks?|lease[sd]?|sells?|letter of intent|wins?|awarded|order)\b/i;
  function newsQuery(kind, r) {
    if (kind === "q") return '"' + r.name + '"' + (r.fut ? " price OR market" : "");          // futures, indexes, other markets
    return kind === "c" ? '"' + r.name + '" crypto OR "' + r.tk + ' token"' : '"' + r.name + '" OR "' + r.t + ' stock"';
  }
  // headlines that carry no news: predictions, buying guides, listicles
  var JUNK_RE = /price prediction|predictions? for 20|how to buy|where to buy|should you buy|should i buy|is it too late|buy now or|to buy (now|today|right now|before)|best (stocks?|coins?|cryptos?|altcoins?|etfs?) to buy|top \d+ (stocks?|coins?|cryptos?|altcoins?) to|millionaire|could make you|price forecast|forecast 20\d\d|price analysis|technical analysis|chart of the day|next \d+x|100x|1000x|could soar|is it a buy|buy the dip\?|vs\.? .{1,40}: which/i;
  function goodNews(items) { return (items || []).filter(function (x) { return x.t && !JUNK_RE.test(x.t); }); }
  // Market Pulse's own stories (verified feeds, ranked) that name this asset: live stream, sections and the header tape
  // Market Pulse's news index (data/news-index.json): the week's top 5,000 ranked stories, loaded the first time an
  // asset's details open; [title, link ("" = Google News story), source, published, outlets, section, rumor]
  var NI = { rows: null, loading: false };
  function loadNewsIndex() {
    if (NI.rows || NI.loading) return;
    NI.loading = true;
    fetch("data/news-index.json", { cache: "no-cache" }).then(function (r) { if (!r.ok) throw 0; return r.json(); })
      .then(function (j) { NI.rows = j.rows.filter(function (x) { return !x[6]; }).map(function (x) { return { t: x[0], u: x[1], s: x[2], p: x[3] ? x[3] + "Z" : null, n: x[4], sec: x[5] }; }); })
      .catch(function () { NI.rows = []; })
      .then(function () {
        NI.loading = false;
        var sn = document.getElementById("snews"), pn = document.getElementById("pnews");
        if (sn || pn) render();
      });
  }
  function ownStories(key, r) {
    if (!S.feed) return [];
    loadNewsIndex();
    var tk = key[0] === "c" ? r.tk : key[0] === "s" ? r.t : key.slice(2), name = (r.name || "").replace(/ \(.*\)$/, "");
    var nameRe = name.length >= 4 ? new RegExp("\\b" + name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\b", "i") : null;
    var tkRe = tk && tk.length >= 3 && /^[A-Z0-9.\-=^]+$/.test(tk) && key[0] !== "q" ? new RegExp("(^|[^A-Za-z0-9])\\$?" + tk.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "([^A-Za-z0-9]|$)") : null;
    var pool = [], seen = {}, out = [];
    var add = function (list) { (list || []).forEach(function (x) { pool.push(x); }); };
    add(S.feed.live && S.feed.live.top); add(S.feed.live && S.feed.live.stream);
    S.feed.sections.forEach(function (sec) { add(sec.stories); });
    var tn = S.feed.tape_news && S.feed.tape_news[key[0] === "q" ? key.slice(2) : (r.sym || "")];
    if (tn) add(tn.news);
    add(NI.rows);
    pool.forEach(function (x) {
      var id = x.u || x.t;
      if (seen[id]) return;
      // the headline itself must name the asset (story tags can come from a passing mention in the summary)
      var hit = (nameRe && nameRe.test(x.t)) || (tkRe && tkRe.test(x.t)) || (!nameRe && x.tk && tk && x.tk.indexOf(tk) >= 0) ||
        (tn && tn.news.indexOf(x) >= 0);
      if (hit && !JUNK_RE.test(x.t)) { seen[id] = 1; out.push(x); }
    });
    // most-covered first, but recent news ahead of big stories that are days old
    var now = Date.now(), score = function (x) { var age = x.p ? (now - new Date(x.p).getTime()) / 86400000 : 7; return Math.log(1 + (x.n || 1)) - age * 0.35; };
    out.sort(function (a, b) { return score(b) - score(a); });
    return out.slice(0, 8);
  }
  function ownHtml(key, r) {
    var own = ownStories(key, r);
    if (!own.length) return "";
    return '<h3 class="k">From Bag Benders HQ sources · last 7 days</h3><ol class="list">' + own.map(function (x) {
      var href = x.u || "https://news.google.com/search?q=" + encodeURIComponent('"' + x.t + '"');
      return '<li><a class="story-t" href="' + esc(href) + '" target="_blank" rel="noopener">' + esc(x.t) + '</a><div class="meta">' +
        (x.sec ? secTag(x.sec) : "") + "<span>" + esc(x.s || "") + "</span>" + (x.p ? "<span>" + ago(x.p) + "</span>" : "") +
        (x.n > 1 ? "<span>" + x.n + " outlets</span>" : "") + "</div></li>";
    }).join("") + "</ol>";
  }
  function loadNews() {
    var key = S.pick;
    fetchNews(key, pickedRecord(), function (k, r) { var el = document.getElementById("pnews"); if (el && S.pick === k) el.innerHTML = newsHtml(k, r); });
  }
  function fetchNews(key, r, done) {
    if (!r || SX.news[key]) return;
    SX.news[key] = { loading: true };
    var feed = "https://news.google.com/rss/search?q=" + encodeURIComponent(newsQuery(key[0], r) + " when:30d") + "&hl=en-US&gl=US&ceid=US:en";
    fetch("https://api.rss2json.com/v1/api.json?rss_url=" + encodeURIComponent(feed)).then(function (x) { return x.json(); })
      .then(function (j) {
        if (j.status !== "ok") throw new Error(j.message || "news unavailable");
        SX.news[key] = { items: (j.items || []).map(function (it) {
          var ta = document.createElement("textarea"); ta.innerHTML = it.title; var title = ta.value;   // decode &amp; etc.
          var m = title.match(/^(.*) - ([^-]+)$/);
          return { t: m ? m[1] : title, src: m ? m[2] : "", u: it.link, d: it.pubDate };
        }) };
      }).catch(function (e) { SX.news[key] = { error: e.message || "news unavailable" }; })
      .then(function () { done(key, r); });
  }
  function newsHtml(key, r) {
    var n = SX.news[key], gq = "https://news.google.com/search?q=" + encodeURIComponent(newsQuery(key[0], r));
    var ledger = (r.plans || []).map(function (p) {
      return "<li>" + (p.url ? '<a class="story-t" href="' + esc(p.url) + '" target="_blank" rel="noopener">' + esc(p.plan) + "</a>" : '<span class="story-t">' + esc(p.plan) + "</span>") +
        '<div class="meta"><span class="badge niche">tracked plan</span>' + (p.target ? "<span>target " + esc(p.target) + "</span>" : "") + "<span>" + esc((p.status || "").replace("_", " ")) + "</span></div></li>";
    });
    var own = ownHtml(key, r);
    if (!n || n.loading) return own + '<h3 class="k">Latest news</h3><p class="note">Loading the latest headlines…</p>' + (ledger.length ? '<h3 class="k">Plans &amp; moves</h3><ol class="list">' + ledger.join("") + "</ol>" : "");
    if (n.error) return own + '<h3 class="k">Latest news</h3><p class="note">Couldn\'t load live headlines (' + esc(n.error) + '). <a href="' + gq + '" target="_blank" rel="noopener">Open in Google News</a></p>' +
      (ledger.length ? '<h3 class="k">Plans &amp; moves</h3><ol class="list">' + ledger.join("") + "</ol>" : "");
    var items = goodNews(n.items);
    var li = function (x) {
      var d = x.d ? new Date(x.d.replace(" ", "T") + "Z") : null;
      return '<li><a class="story-t" href="' + esc(x.u) + '" target="_blank" rel="noopener">' + esc(x.t) + '</a><div class="meta">' +
        (PLAN_RE.test(x.t) ? '<span class="badge deal">plan / move</span>' : "") + "<span>" + esc(x.src) + "</span>" + (d && !isNaN(d) ? "<span>" + ago(d.toISOString()) + "</span>" : "") + "</div></li>";
    };
    var moves = items.filter(function (x) { return PLAN_RE.test(x.t); });
    return own + '<h3 class="k">Plans &amp; moves · last 30 days</h3>' +
      ((ledger.length || moves.length) ? '<ol class="list">' + ledger.join("") + moves.slice(0, 6).map(li).join("") + "</ol>"
        : '<p class="note">No announced plans, deals or launches in the last 30 days\' headlines.</p>') +
      '<h3 class="k" style="margin-top:14px">Latest news · last 30 days</h3>' +
      (items.length ? '<ol class="list">' + items.slice(0, 10).map(li).join("") + "</ol>" : '<p class="note">No headlines in the last 30 days.</p>') +
      '<p class="note"><a href="' + gq + '" target="_blank" rel="noopener">More on Google News ›</a></p>';
  }
  // ---------- price chart for any asset: 1 day / 1 week / 1 year (TradingView's free embed; stocks ~15 min delayed)
  var TV_FUT = { "ES=F": "CME_MINI:ES1!", "NQ=F": "CME_MINI:NQ1!", "YM=F": "CBOT_MINI:YM1!", "RTY=F": "CME_MINI:RTY1!", "GC=F": "COMEX:GC1!",
    "SI=F": "COMEX:SI1!", "HG=F": "COMEX:HG1!", "CL=F": "NYMEX:CL1!", "NG=F": "NYMEX:NG1!", "PL=F": "NYMEX:PL1!", "PA=F": "NYMEX:PA1!",
    "^GSPC": "SP:SPX", "^IXIC": "NASDAQ:IXIC", "^NDX": "NASDAQ:NDX", "^DJI": "DJ:DJI", "^RUT": "TVC:RUT", "^VIX": "CBOE:VIX", "^TNX": "TVC:TNX", "DX-Y.NYB": "TVC:DXY" };
  function tvSym(key, sym, r) {
    if (key && key[0] === "c") return "CRYPTO:" + String((r && r.tk) || sym || key.slice(2)).toUpperCase() + "USD";
    var t = key && key[0] === "s" ? key.slice(2) : sym || "";
    if (!t) return null;
    if (TV_FUT[t]) return TV_FUT[t];
    if (/=F$/.test(t)) return t.replace("=F", "1!");
    if (/-USD$/.test(t)) return "CRYPTO:" + t.replace(/\d*-USD$/, "") + "USD";
    if (/^\^/.test(t)) return null;
    if (r && r.otc) return "OTC:" + t;
    return t.replace(/-/g, ".");                       // BRK-B -> BRK.B
  }
  function chartBlock(tv) {
    if (!tv) return "";
    var rng = S.chartRng || "1D", cfg = { "1D": ["5", "1D"], "1W": ["30", "5D"], "1Y": ["D", "12M"] }[rng];
    var dark = !(document.documentElement.dataset.theme === "light");
    return '<div class="tvbox"><div class="seg tvseg" role="group" aria-label="Chart range">' + [["1D", "1 day"], ["1W", "1 week"], ["1Y", "1 year"]].map(function (x) {
        return '<button type="button" data-crng="' + x[0] + '" aria-pressed="' + (rng === x[0]) + '">' + x[1] + "</button>"; }).join("") + "</div>" +
      '<iframe class="tv" loading="lazy" title="Price chart" referrerpolicy="no-referrer-when-downgrade" src="https://s.tradingview.com/widgetembed/?symbol=' + encodeURIComponent(tv) +
      "&interval=" + cfg[0] + "&range=" + cfg[1] + "&theme=" + (dark ? "dark" : "light") + "&style=1&locale=en&hidesidetoolbar=1&hidetoptoolbar=1&saveimage=0&withdateranges=0" +
      '&allow_symbol_change=0&details=0&hideideas=1&timezone=America%2FNew_York"></iframe><p class="note tvnote">Live chart by TradingView · US stocks can be delayed about 15 minutes</p></div>';
  }
  function pickedHtml(where) {
    if (!S.pick || (S.pickIn === "pop") !== (where === "pop")) return "";
    var r = pickedRecord(), kind = S.pick[0];
    var head = '<div class="picked-h"><h3 class="k">Search result</h3><button type="button" class="back" data-unpick="1">Close ✕</button></div>';
    if (!r) return '<section class="picked">' + head + '<p class="note">' + (SX.shards[shardOf(S.pick)] ? "No details for this one yet." : "Loading the report…") + "</p></section>";
    return '<section class="picked">' + head + chartBlock(tvSym(S.pick, null, r)) + '<ol class="list ideas">' + (kind === "c" ? cryptoLi(r, 0) : r.etf ? etfLi(r) : ideaLi(r, 0)) + "</ol>" +
      histBlock(S.pick) + '<div class="pnews" id="pnews">' + newsHtml(S.pick, r) + "</div></section>";
  }
  function searchBar() {
    return '<div class="search"><label class="sbox"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">' +
      '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg><input id="isearch" type="search" autocomplete="off" spellcheck="false" ' +
      'placeholder="Search any stock, coin or institution: NVDA, Bitcoin, BlackRock…" value="' + esc(S.q || "") + '" aria-label="Search any stock, coin or institution"></label>' +
      '<div id="sresults">' + resultsHtml() + "</div></div>" + pickedHtml();
  }
  // floating search bubble (Invest): a small search that pops up by the corner button, so you never leave your place
  var FPOP_VIEWS = { invest: 1, deals: 1, portfolio: 1 };
  function fresultsHtml() {                            // what the quick-search bubble lists depends on the screen
    var q = S.fq || "";
    if (S.view === "deals") return dealSearchHtml(q);
    if (S.view === "portfolio") return portfolioMatchesHtml(q);
    if (S.view === "invest" && S.investPage === "pol") return polSearchHtml(q);
    return resultsHtml(q);
  }
  // Deals: every deal in the last 90 days that names a ticker (exact) or a company / word in its headline
  function dealSearchHtml(q) {
    q = (q || "").trim(); if (!q) return '<p class="note" style="padding:4px 6px">Type a ticker or company to see its partnerships, mergers, contracts and funding.</p>';
    var up = q.toUpperCase(), low = q.toLowerCase(), seen = {}, hits = [];
    S.feed.sections.forEach(function (sec) { (sec.deals || []).forEach(function (d) {
      var k = d.title.toLowerCase(); if (seen[k]) return;
      var tk = (d.tickers || []).map(function (t) { return String(t).toUpperCase(); });
      if (tk.indexOf(up) >= 0 || (low.length >= 3 && k.indexOf(low) >= 0)) { seen[k] = 1; hits.push({ d: d, sec: sec.id, exact: tk.indexOf(up) >= 0 }); } }); });
    hits.sort(function (a, b) { return (b.exact - a.exact) || (b.d.date || "").localeCompare(a.d.date || ""); });
    if (!hits.length) return '<p class="empty">No deals for "' + esc(q) + '" in the last 90 days.</p>';
    return '<p class="note" style="padding:2px 6px">' + hits.length + " deal" + (hits.length > 1 ? "s" : "") + ' for "' + esc(q) + '"</p><ol class="list">' + hits.slice(0, 40).map(function (x) { return dealLi(x.d, x.sec); }).join("") + "</ol>";
  }
  // The quick-search bubble always sits inside the part of the screen you can see: when the keyboard opens it moves to
  // the top of the visible area and its results get exactly the room above the keyboard (nothing covered or cut off).
  function fpopFit() {
    var el = app.querySelector(".fpop"); if (!el) return;
    var vv = window.visualViewport, kb = vv ? Math.max(0, window.innerHeight - vv.height - vv.offsetTop) : 0;
    if (vv && kb > 80) {
      el.style.top = (vv.offsetTop + 10) + "px"; el.style.bottom = "auto";
      el.style.maxHeight = Math.max(160, vv.height - 20) + "px"; el.classList.add("kb");
    } else { el.style.top = el.style.bottom = el.style.maxHeight = ""; el.classList.remove("kb"); }
  }
  if (window.visualViewport) { visualViewport.addEventListener("resize", fpopFit); visualViewport.addEventListener("scroll", fpopFit); }
  app.addEventListener("focusin", function (e) { if (e.target.id === "fsearch") { setTimeout(fpopFit, 60); setTimeout(fpopFit, 350); } });
  app.addEventListener("focusout", function (e) { if (e.target.id === "fsearch") setTimeout(fpopFit, 300); });
  function fpopHtml() {
    var polPg = S.view === "invest" && S.investPage === "pol";
    var picked = S.view === "invest" && !polPg ? pickedHtml("pop") : "", ph = polPg ? "Politician: Pelosi, Tuberville, Texas, senator…" : S.view === "deals" ? "Ticker or company: NVDA, Microsoft…" : S.view === "portfolio" ? "Add a holding: VOO, NVDA, Bitcoin…" : "Stock, coin or institution: TSLA, Bitcoin, Berkshire…";
    return '<div class="fpop" role="dialog" aria-label="Quick search"><div class="fpop-h"><label class="sbox">' + ICONS.search +
      '<input id="fsearch" type="search" autocomplete="off" spellcheck="false" placeholder="' + ph + '" value="' + esc(S.fq || "") +
      '" aria-label="Quick search"></label><button type="button" class="fpop-x" data-fclose="1" aria-label="Close quick search">✕</button></div>' +
      '<div class="fpop-body">' + (picked || '<div id="fresults">' + fresultsHtml() + "</div>") + "</div></div>";
  }
  app.addEventListener("input", function (e) {
    if (e.target.id !== "isearch") return;
    S.q = e.target.value;
    loadSearch();
    showResults();
  });
  app.addEventListener("focusin", function (e) { if (e.target.id === "isearch") loadSearch(); });
  app.addEventListener("input", function (e) {
    if (e.target.id !== "fsearch") return;
    S.fq = e.target.value;
    if (S.pickIn === "pop" && S.pick) { S.pick = null; render(); return; }   // typing again goes back to the result list
    loadSearch();
    showResults();
  });

  // ---------- who holds a coin: public companies (treasuries) and institutions through spot ETFs (pulse/coinholders.py)
  var CH = { d: null, loading: false };
  function loadCoinHold() {
    if (CH.d || CH.loading) return; CH.loading = true;
    fetch("data/coinhold.json?t=" + Math.floor(Date.now() / 3600000), { cache: "no-store" }).then(function (x) { return x.json(); })
      .then(function (j) { CH.d = j.coins || {}; }).catch(function () { CH.d = {}; }).then(function () { CH.loading = false; if (S.choh) render(); });
  }
  function coinHoldHtml(r) {
    var open = S.choh === r.t;
    var btn = '<button type="button" class="deep-btn lead-btn" data-choh="' + esc(r.t) + '">' + (open ? "Hide who holds it" : "Who holds it · companies & institutions ›") + "</button>";
    if (!open) return '<div class="owners lead">' + btn + "</div>";
    if (!CH.d) { loadCoinHold(); return '<div class="owners lead">' + btn + '<p class="note">Loading…</p></div>'; }
    var c = CH.d[r.t], out = '<div class="owners lead">' + btn;
    if (!c) return out + '<p class="note">No public-company or spot-ETF holdings on record for ' + esc(r.name) + ". Most coins are held by individuals and exchanges, which don’t report.</p></div>";
    var nf = function (v) { return v == null ? "–" : v >= 1e6 ? (v / 1e6).toFixed(v >= 1e7 ? 0 : 1) + "M" : v >= 1e3 ? (v / 1e3).toFixed(v >= 1e4 ? 0 : 1) + "K" : String(Math.round(v)); };
    if (c.tr) {
      out += "<h4>Public companies holding " + esc(r.tk) + " · " + nf(c.tr.total) + " " + esc(r.tk) + " (" + money(c.tr.value) + ")</h4><ol class=\"ptrs\">" + c.tr.cos.slice(0, 15).map(function (x, i) {
        var tk = x[1] && stockRow(x[1]) ? '<button type="button" class="ptk" data-pick="s:' + esc(x[1]) + '">' + esc(x[1]) + "</button>" : x[1] ? '<span class="ptk nt">' + esc(x[1]) + "</span>" : "";
        return '<li class="ptr"><div class="pt1"><span class="prk">' + (i + 1) + "</span>" + tk + "<b>" + esc(x[0]) + "</b>" + (x[2] ? '<span class="pch">' + esc(x[2]) + "</span>" : "") + "</div>" +
          '<div class="pt2"><span class="pamt">' + nf(x[3]) + " " + esc(r.tk) + "</span><span>" + money(x[4]) + "</span>" + (x[5] != null ? "<span>" + (+x[5]).toFixed(x[5] < 0.1 ? 3 : 2) + "% of supply</span>" : "") + "</div></li>"; }).join("") + "</ol>";
    }
    if (c.etf && c.etf.inst && c.etf.inst.length) {
      out += "<h4>Institutions holding it through spot ETFs · " + esc(c.etf.q || "") + "</h4><ol class=\"ptrs\">" + c.etf.inst.slice(0, 15).map(function (x, i) {
        return '<li class="ptr"><div class="pt1"><span class="prk">' + (i + 1) + '</span><button type="button" class="iname" data-instname="' + esc(x[0]) + '">' + esc(x[0]) + ' <span class="ichev">›</span></button></div>' +
          '<div class="pt2"><span class="pamt">' + money(x[1]) + "</span><span>via " + x[2].map(esc).join(", ") + "</span></div></li>"; }).join("") + "</ol>";
    }
    return out + '<p class="note">Companies: CoinGecko’s public-treasury list (what each company reports holding). Institutions: 13F filings of the spot ETFs ' +
      (c.etf ? esc(c.etf.etfs.join(", ")) : "") + ", added up by holder; tap one for everything it owns. Exchanges and individuals don’t report, so this is only the disclosed part.</p></div>";
  }
  function cryptoLi(r, i) {
    var stats = [
      (function () { var lc = livePx(r.tk || r.sym || "", "c");
        return lc ? ["Price", "$" + price(lc[2]), (r.rank ? "#" + r.rank + " by market cap \u00B7 " : "") + "as of " + pxWhen()]
          : ["Price", r.price != null ? "$" + price(r.price) : "–", r.rank ? "#" + r.rank + " by market cap" : ""]; })(),
      ["24 hours", colored(r.r1, sgn(r.r1, 1)), ""],
      ["7 days", colored(r.r7, sgn(r.r7, 1)), ""],
      ["30 days", colored(r.r30, sgn(r.r30, 1)), ""],
      ["200 days", colored(r.r200, sgn(r.r200)), ""],
      ["1 year", colored(r.r365, sgn(r.r365)), ""],
      ["From all-time high", colored(r.from_ath, sgn(r.from_ath)), r.ath_date ? "high on " + esc(r.ath_date) : ""],
      ["Market cap", money(r.mcap), ""],
      ["24h volume", money(r.vol24), ""],
      ["Turnover", r.turnover == null ? "–" : r.turnover.toFixed(1) + "%", "24h volume / market cap"],
      ["News, 30 days", String(r.news30 || 0), "headlines"],
      ["Type", r.gaming ? "Gaming token" : r.tracked ? "Major coin" : "Altcoin", ""]
    ].concat(rangeRows(coinYsym(r.tk || r.sym), r.price, true));
    return '<li class="idea"><div class="idea-h"><span class="rank">' + (i + 1) + '</span><div class="idea-t"><b class="sym">' + esc(r.tk) +
      "</b> " + esc(r.name) + '<div class="meta">' + (r.gaming ? secTag("crypto_gaming") : '<span class="sec-tag"><span class="dot" style="--sec:var(--sec-crypto)"></span>Crypto</span>') +
      "</div></div>" + '<span class="score tappable ' + r.tier + '" role="button" tabindex="0" data-rate="c:' + esc(r.t) + '" title="Signal score out of 100: tap to see how it is worked out">' + Math.round(r.score) + "</span></div>" +
      '<div class="vrow">' + verdictPill(r.verdict, "c:" + r.t) + '<span class="note">Momentum and news based: crypto has no analysts.</span></div>' + aboutHtml("c:" + r.t, r.name) + coinHoldHtml(r) +
      '<dl class="stats">' + stats.map(function (s) {
        return "<div><dt>" + s[0] + "</dt><dd>" + s[1] + (s[2] ? "<small>" + s[2] + "</small>" : "") + "</dd></div>"; }).join("") + "</dl>" +
      (r.flags.length ? '<div class="meta">' + r.flags.map(function (f) { return '<span class="badge rumor">' + esc(f) + "</span>"; }).join("") + "</div>" : "") +
      (S.pick === "c:" + r.t ? splitHtml(r, true) : "") + "</li>";
  }
  function viewCrypto(v, counts) {
    var all = v.crypto || [], which = S.cryptoList || "signals";
    var list = which === "major" ? all.filter(function (r) { return (r.mcap || 0) >= 1e9; })
             : which === "gaming" ? all.filter(function (r) { return r.gaming; }) : all;
    var shown = S.investShown || 15;
    var seg = '<div class="seg" role="group" aria-label="Which ranking">' + [["signals", "Top signals"], ["major", "Major coins $1B+"], ["gaming", "Gaming tokens"]].map(function (x) {
      return '<button type="button" data-clist="' + x[0] + '" aria-pressed="' + (which === x[0]) + '">' + x[1] + "</button>"; }).join("") + "</div>";
    return '<div><h2 class="v">Invest</h2></div>' + searchBar() + '<div><p class="lede">Crypto on its own: ' + all.length + " coins: every coin worth $250M+ plus the majors and gaming tokens Bag Benders HQ tracks. Search covers about 1,000 more.</p></div>" +
      wheelHtml(counts, "cos.", v.all.length) +
      '<div class="wheel-pick"><p class="wheel-now" aria-live="polite"><span class="dot" style="--sec:var(--sec-crypto)"></span>Crypto <span class="n">' + all.length + " coins</span></p></div>" +
      '<p class="banner">A research screen, not advice. Crypto has no analyst forecasts and no fund filings, so this ranks price momentum ' +
      "(7, 30 and 90 days), news activity and trading-volume trend. Small tokens can swing 50% in days; check market cap and the flags.</p>" + seg +
      '<p class="note">' + list.length + (which === "major" ? " coins worth $1 billion or more." : which === "gaming" ? " gaming tokens." : " coins, ranked by score.") + "</p>" +
      (list.length ? '<ol class="list ideas">' + list.slice(0, shown).map(cryptoLi).join("") + "</ol>" +
        (list.length > shown ? '<button type="button" class="more" data-imore="1">Show ' + Math.min(15, list.length - shown) + " more</button>" : "")
        : '<p class="empty">No coins in this list yet.</p>') +
      '<details class="how"><summary>How the crypto score works</summary><ul><li>30-day price change <b>30%</b></li><li>7-day price change <b>15%</b></li>' +
      "<li>200-day price change <b>15%</b></li><li>News mentions with crypto context, 30 days <b>20%</b></li><li>Turnover (24h volume / market cap) <b>20%</b></li></ul>" +
      '<p class="note">Each signal is ranked among the coins (0 to 1), weighted and scaled to 100. Prices, market caps and volume from CoinGecko, ' +
      "refreshed every 2 hours; news from Bag Benders HQ's sources. Shareholder data doesn't exist for tokens: there are no 13F filings for crypto holdings.</p></details>";
  }

  // ---------- Invest > Politicians (swipe left): what Congress is buying and selling, stocks and crypto (pulse/congress.py tracker.json)
  var TRK = { d: null, loading: false, err: false };
  function loadTracker() {
    if (TRK.d || TRK.loading) return;
    TRK.loading = true;
    fetch("data/pol/tracker.json?t=" + Math.floor(Date.now() / 600000), { cache: "no-store" }).then(function (x) { return x.json(); })
      .then(function (j) { TRK.d = j; }).catch(function () { TRK.err = true; })
      .then(function () { TRK.loading = false; if (S.view === "invest" && S.investPage === "pol") render(); });
  }
  function tkBtn(t, coin, ck) {        // a ticker that opens its full card in Invest (coins open their coin card)
    if (t && t.charAt(0) === "#") return '<span class="ptk nt">' + esc(t.slice(1)) + "</span>";   // muni bond, Treasury, private fund...
    var key = ck === 2 ? (coin ? "c:" + coin : "") : "s:" + t;
    return key ? '<button type="button" class="ptk' + (ck ? " cr" : "") + '" data-polpick="' + esc(key) + '">' + esc(t) + "</button>" : '<span class="ptk cr">' + esc(t) + "</span>";
  }
  function trkRow(x) {   // [ticker, issuer, coin id, crypto kind] + [txDate, filed, member, party, state, chamber, type, lo, hi, owner, url, shares, price, days, id]
    var y = x.slice(4), big = (y[7] || 0) > 100000, ty = y[6], ex = polExtra(ty, y[13], y[16], y[17], y[18]);
    return '<li class="ptr' + (big ? " big" : "") + '"><div class="pt1">' + tkBtn(x[0], x[2], x[3]) + '<span class="pty ' + (ty === "buy" ? "up" : "down") + '">' + (ty === "buy" ? "BUY" : "SELL") + "</span>" +
      memBtn(y[2], y[14]) + partyTag(y[3], y[4], y[5]) + (big ? '<span class="lbadge bad pbig">BIG</span>' : "") + (x[3] === 2 ? '<span class="lbadge found">CRYPTO</span>' : "") + (y[15] ? '<span class="lbadge found">' + esc(y[15]) + " OPTIONS</span>" : "") + ex.badges + "</div>" +
      '<div class="pt2"><span class="pnm">' + esc(x[1]) + '</span><span class="pamt">' + rangeTxt(y[7], y[8]) + "</span><span>traded " + esc(y[0] || "?") + "</span><span>reported " + esc(y[1] || "?") +
      (y[13] != null ? " (" + y[13] + " days later)" : "") + "</span>" + (y[9] && y[9] !== "self" && !/disclosed/.test(y[9]) ? "<span>owner: " + esc(y[9]) + "</span>" : "") +
      (y[10] ? '<a href="' + esc(y[10]) + '" target="_blank" rel="noopener">filing ›</a>' : "") + "</div>" + (ex.text ? '<div class="pt2 pt4">' + ex.text + "</div>" : "") + "</li>";
  }
  var COINLIKE = /^(BTC|ETH|LTC|SOL|XRP|SUI|GRT|AERO|VIRTUAL|VELO|SKI|USDC|DOGE|ADA|AVAX|LINK|DOT)$/;
  function trkMost(rows, kind) {     // [ticker, name, trades, members, est $, last, some members]
    if (!rows.length) return '<p class="empty">Nothing reported in the last 90 days.</p>';
    return '<ol class="ptrs">' + rows.map(function (a, i) {
      return '<li class="ptr"><div class="pt1"><span class="prk">' + (i + 1) + "</span>" + tkBtn(a[0], "", COINLIKE.test(a[0]) ? 2 : 0) + "<b>" + esc(a[1]) + "</b></div>" +
        '<div class="pt2"><span class="' + (kind === "buy" ? "up" : "down") + '">' + a[2] + " " + (kind === "buy" ? "buy" : "sell") + (a[2] > 1 ? "s" : "") + "</span><span>" + a[3] + " member" + (a[3] > 1 ? "s" : "") +
        '</span><span class="pamt">~' + (kfmt(a[4]) || "$0") + "</span><span>latest " + esc(a[5]) + "</span><span>" + a[6].map(esc).join(", ") + (a[3] > a[6].length ? " +" + (a[3] - a[6].length) : "") + "</span></div></li>"; }).join("") + "</ol>";
  }
  var PM = { list: null, loading: false, recs: {}, busy: {} };
  function loadMembers() {
    if (PM.list || PM.loading) return;
    PM.loading = true;
    fetch("data/pol/members.json?t=" + Math.floor(Date.now() / 600000), { cache: "no-store" }).then(function (x) { return x.json(); })
      .then(function (j) { PM.list = j.members || []; PM.others = j.others || []; PM.since = j.since || ""; PM.people = null; }).catch(function () { PM.list = []; })
      .then(function () { PM.loading = false; if (S.investPage === "pol") { if (S.fpop) showResults(); else render(); } });
  }
  function loadMember(id) {
    if (PM.recs[id] || PM.busy[id]) return;
    PM.busy[id] = 1;
    fetch("data/pol/m/" + encodeURIComponent(id) + ".json?t=" + Math.floor(Date.now() / 600000), { cache: "no-store" }).then(function (x) { return x.json(); })
      .then(function (j) { PM.recs[id] = j; }).catch(function () { PM.recs[id] = false; })
      .then(function () { PM.busy[id] = 0; if (S.pmem === id) render(); });
  }
  function memStats(m) {
    var pf = m.perf;
    return [[String(m.b + m.x), "trades on record"], ['<span class="up">' + m.b1 + "</span> / " + '<span class="down">' + m.x1 + "</span>", "buys / sells, 12 mo"],
      [kfmt(m.v1) || "$0", "traded, 12 mo (est.)"], [m.gap == null ? "–" : m.gap + " d", "typical days to report"],
      [m.late_pct == null ? "–" : '<span class="' + (m.late_pct > 10 ? "down" : "") + '">' + m.late_pct + "%</span>", "reported late (45+ days)"],
      [String(m.over || 0), "trades in industries their committees oversee"],
      [pf ? '<span class="' + (pf.avg_ex >= 0 ? "up" : "down") + '">' + pctS(pf.avg_ex) + "</span>" : "–", "buys vs S&amp;P 500, avg"],
      [pf ? pf.win + "%" : "–", "buys that beat the market"]];
  }
  // Politician search (the quick-search bubble on this page): every member who trades, plus everyone else serving now
  var US_STATES = { AL: "Alabama", AK: "Alaska", AZ: "Arizona", AR: "Arkansas", CA: "California", CO: "Colorado", CT: "Connecticut", DE: "Delaware", FL: "Florida", GA: "Georgia",
    HI: "Hawaii", ID: "Idaho", IL: "Illinois", IN: "Indiana", IA: "Iowa", KS: "Kansas", KY: "Kentucky", LA: "Louisiana", ME: "Maine", MD: "Maryland", MA: "Massachusetts",
    MI: "Michigan", MN: "Minnesota", MS: "Mississippi", MO: "Missouri", MT: "Montana", NE: "Nebraska", NV: "Nevada", NH: "New Hampshire", NJ: "New Jersey", NM: "New Mexico",
    NY: "New York", NC: "North Carolina", ND: "North Dakota", OH: "Ohio", OK: "Oklahoma", OR: "Oregon", PA: "Pennsylvania", RI: "Rhode Island", SC: "South Carolina",
    SD: "South Dakota", TN: "Tennessee", TX: "Texas", UT: "Utah", VT: "Vermont", VA: "Virginia", WA: "Washington", WV: "West Virginia", WI: "Wisconsin", WY: "Wyoming",
    DC: "District of Columbia", PR: "Puerto Rico", GU: "Guam", VI: "Virgin Islands", AS: "American Samoa", MP: "Northern Mariana Islands" };
  function fold(x) { return String(x || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9 ]+/g, " "); }
  function polPeople() {
    if (PM.people) return PM.people;
    var L = (PM.list || []).map(function (m) { return { m: m, trades: m.b + m.x }; });
    (PM.others || []).forEach(function (o) { L.push({ m: { id: o[0], n: o[1], p: o[2], s: o[3], c: o[4], d: o[5], cur: true, b: 0, x: 0, b1: 0, x1: 0 }, trades: 0 }); });
    L.forEach(function (e) {
      var m = e.m, party = { D: "democrat democratic", R: "republican gop", I: "independent" }[m.p] || "";
      e.h = " " + fold(m.n + " " + (US_STATES[m.s] || "") + " " + party + " " + (m.c === "S" ? "senator senate" : "representative house congressman congresswoman") +
        (m.cur ? "" : " former")) + " ";
      e.st = fold(m.s).trim();
    });
    return (PM.people = L);
  }
  function polSearchHtml(q) {
    if (!PM.list) { loadMembers(); return '<p class="note" style="padding:4px 6px">Loading members of Congress…</p>'; }
    var words = fold(q).split(/\s+/).filter(Boolean), all = polPeople();
    if (!words.length) return '<p class="note" style="padding:4px 6px">Search any member of Congress by name, state or party (' + all.length + " people: " + PM.list.length +
      " who trade, " + (PM.others || []).length + " more serving now with no trades reported). Tap a name to see everything they’ve bought and sold.</p>";
    // a two-letter word is a state code (TX) or the start of a name; longer words match anywhere in the name, state or party
    var hits = all.filter(function (e) { return words.every(function (w) { return w.length === 2 ? (w === e.st || e.h.indexOf(" " + w) >= 0) : e.h.indexOf(w) >= 0; }); });
    hits.sort(function (a, b) {                          // a name that matches what you typed first, then the busiest traders
      var an = fold(a.m.n).indexOf(words[0]) >= 0, bn = fold(b.m.n).indexOf(words[0]) >= 0;
      return (bn - an) || (b.trades - a.trades) || a.m.n.localeCompare(b.m.n);
    });
    if (!hits.length) return '<p class="empty">No member of Congress matches “' + esc(q) + "”.</p>";
    return '<p class="note" style="padding:2px 6px">' + hits.length + " match" + (hits.length > 1 ? "es" : "") + '</p><ol class="ptrs">' + hits.slice(0, 40).map(function (e) {
      var m = e.m;
      return '<li class="ptr"><div class="pt1">' + memBtn(m.n, m.id) + partyTag(m.p, m.s, m.c) + (m.cur ? "" : '<span class="pch">former</span>') + "</div>" +
        '<div class="pt2">' + (e.trades ? '<span class="up">' + m.b + ' buys</span><span class="down">' + m.x + " sells</span><span>on record</span>" + (m.last ? "<span>last filed " + esc(m.last) + "</span>" : "")
          : "<span>No trades reported since " + esc((PM.since || "").slice(0, 4) || "2023") + "</span>") + "</div>" +
        (m.top && m.top.length ? '<div class="pt3">' + m.top.map(function (t) { return tkBtn(t, "", COINLIKE.test(t) ? 2 : 0); }).join("") + "</div>" : "") + "</li>"; }).join("") + "</ol>";
  }
  function viewPolMembers() {
    if (!PM.list) { loadMembers(); return '<p class="empty">Loading members…</p>'; }
    var sort = S.pmsort || "active", L = PM.list.slice();
    var sorts = [["active", "Most active"], ["beat", "Best vs market"], ["trail", "Worst vs market"], ["late", "Late filers"], ["over", "Committee overlap"]];
    if (sort === "beat" || sort === "trail") L = L.filter(function (m) { return m.perf && m.perf.n >= 5; }).sort(function (a, b) { return sort === "beat" ? b.perf.avg_ex - a.perf.avg_ex : a.perf.avg_ex - b.perf.avg_ex; });
    else if (sort === "late") L = L.filter(function (m) { return m.late > 0; }).sort(function (a, b) { return b.late - a.late; });
    else if (sort === "over") L = L.filter(function (m) { return m.over > 0; }).sort(function (a, b) { return b.over - a.over; });
    var shown = S.pmShown || 25;
    return '<div class="chips" role="group" aria-label="Sort members">' + sorts.map(function (s) { return chip("pmsort", s[1], sort === s[0], s[0]); }).join("") + "</div>" +
      '<p class="note">' + PM.list.length + " members of Congress with reported trades. Tap a name for their profile, committees and full trading record.</p>" +
      '<ol class="ptrs">' + L.slice(0, shown).map(function (m) {
        var pf = m.perf;
        return '<li class="ptr"><div class="pt1">' + memBtn(m.n, m.id) + partyTag(m.p, m.s, m.c) + (m.cur ? "" : '<span class="pch">former</span>') +
          (m.late_pct > 10 ? '<span class="lbadge bad">LATE ' + m.late_pct + "%</span>" : "") + (m.over ? '<span class="lbadge warn">' + m.over + " OVERLAP</span>" : "") + "</div>" +
          '<div class="pt2"><span class="up">' + m.b1 + ' buys</span><span class="down">' + m.x1 + " sells</span><span>12 months</span>" + (m.v1 ? '<span class="pamt">~' + kfmt(m.v1) + "</span>" : "") +
          (pf ? '<span>buys vs S&amp;P 500: <b class="' + (pf.avg_ex >= 0 ? "up" : "down") + '">' + pctS(pf.avg_ex) + "</b> avg, " + pf.win + "% beat it</span>" : "") + "<span>last filed " + esc(m.last || "") + "</span></div>" +
          (m.top && m.top.length ? '<div class="pt3">' + m.top.map(function (t) { return tkBtn(t, "", COINLIKE.test(t) ? 2 : 0); }).join("") + "</div>" : "") + "</li>"; }).join("") + "</ol>" +
      (L.length > shown ? '<button type="button" class="more" data-pmmore="1">Show more</button>' : "") +
      '<p class="note">“vs S&amp;P 500” compares each stock buy from its trade price to today with SPY over the same months (buys from the last 3 years; options and crypto not scored). ' +
      "“Committee overlap” = a trade in an industry overseen by a committee the member sat on at the time; it’s context, not proof of anything.</p>";
  }
  // a member's trade is [ticker, issuer] + trade fields; the tracker rows have [ticker, issuer, coin id, crypto kind] first
  function memTradeRow(x) { return trkRow([x[0], x[1], "", COINLIKE.test(x[0]) ? 2 : 0].concat(x.slice(2))); }
  function viewPolMember(id) {
    var d = PM.recs[id];
    var back = '<button type="button" class="deep-btn" data-pmback="1">‹ All members</button>';
    if (d === undefined) { loadMember(id); return back + '<p class="empty">Loading profile…</p>'; }
    if (!d) return back + '<p class="empty">Couldn’t load this profile. Try again in a moment.</p>';
    var where = (d.c === "S" ? "Senator" : "Representative") + ", " + esc(d.s || "") + (d.c === "H" && d.d != null ? (d.d === 0 ? " at-large" : " district " + d.d) : "");
    var out = back + '<div class="pmhead"><div class="pmphoto" style="background-image:url(https://unitedstates.github.io/images/congress/225x275/' + esc(d.id) + '.jpg)"></div><div>' +
      '<b class="lname">' + esc(d.n) + "</b> " + partyTag(d.p, "", "") + "<small>" + where + "</small>" +
      "<small>" + (d.cur ? "" : "Former member · ") + (d.house_since ? "House since " + esc(d.house_since) : "") + (d.house_since && d.senate_since ? " · " : "") + (d.senate_since ? "Senate since " + esc(d.senate_since) : "") +
      (d.age ? " · age " + d.age : "") + "</small>" + (d.lead && d.lead.length ? '<small class="pmlead">' + d.lead.map(esc).join(" · ") + "</small>" : "") + "</div></div>";
    out += '<div class="dstats">' + memStats(d).map(function (s) { return "<div><b>" + s[0] + "</b><small>" + s[1] + "</small></div>"; }).join("") + "</div>";
    if (d.committees && d.committees.length)
      out += '<h4>Committees</h4><ul class="ledu pmcom">' + d.committees.map(function (c) {
        return "<li>" + esc(c.n) + (c.role ? ' <span class="lbadge found">' + esc(c.role) + "</span>" : "") + (c.sub && c.sub.length ? "<small>" + c.sub.map(esc).join(" · ") + "</small>" : "") + "</li>"; }).join("") + "</ul>";
    function calls(rows, title) {
      return rows && rows.length ? "<h4>" + title + '</h4><ol class="ptrs">' + rows.map(function (b) {
        return '<li class="ptr"><div class="pt1">' + tkBtn(b[0], "", 0) + "<b>" + esc(b[1]) + '</b></div><div class="pt2"><span>bought ' + esc(b[2]) + '</span><span>since: <b class="' + (b[3] >= 0 ? "up" : "down") + '">' + pctS(b[3]) +
          "</b> · S&amp;P 500 " + pctS(b[4]) + "</span></div></li>"; }).join("") + "</ol>" : "";
    }
    out += calls(d.best, "Best calls · vs the market") + calls(d.worst, "Worst calls · vs the market");
    var shown = S.pmTrades || 25;
    if (!d.total) out += '<h4>Trading record</h4><p class="empty">No stock, bond or fund trades reported in the filings on record (since ' + esc((PM.since || "").slice(0, 4) || "2023") + "). Members only report trades over $1,000.</p>";
    else out += "<h4>Trading record · " + d.total + " trades since " + esc((d.first || "").slice(0, 4)) + "</h4>" + (d.nt ? '<p class="note">' + d.nt + " of these are bonds, Treasuries or funds without a ticker (marked by kind).</p>" : "") +
      '<ol class="ptrs">' + (d.trades || []).slice(0, shown).map(memTradeRow).join("") + "</ol>";
    if ((d.trades || []).length > shown) out += '<button type="button" class="more" data-pmtrades="1">Show more trades</button>';
    out += '<p class="note">Profile from the official congress-legislators records (committees and leadership as of now; the overlap check uses the committees they sat on when each trade was made). ' +
      (d.url ? '<a href="' + esc(d.url) + '" target="_blank" rel="noopener">Official website ›</a> ' : "") + "Trades from the House and Senate filings via Capitol Trades. Updated " + esc(d.fetched || "") + ".</p>";
    return out;
  }
  function viewPolTracker() {
    if (S.pmem) return '<div><h2 class="v">Politicians</h2></div>' + viewPolMember(S.pmem);
    var d = TRK.d;
    if (!d) { loadTracker(); return '<p class="empty">' + (TRK.err ? "Couldn’t load politician trades. Try again in a moment." : "Loading politician trades…") + "</p>"; }
    var tab = S.ptab || "latest", n = d.n30;
    var tabs = [["latest", "Latest filings"], ["big", "Biggest"], ["bought", "Most bought"], ["sold", "Most sold"], ["crypto", "Crypto"], ["members", "Members"]];
    var out = '<div><h2 class="v">Politicians</h2><p class="lede">Stock, bond and crypto trades by members of the US House and Senate, as they’re filed. Tap a ticker for its full card, or the search button to find a politician.</p></div>' +
      '<div class="dstats">' + [[String(n.trades), "trades, 30 days"], ['<span class="up">' + n.buys + "</span>", "buys"], ['<span class="down">' + n.sells + "</span>", "sells"],
        [String(n.members), "members trading"], [kfmt(n.buy_v) || "$0", "bought (est.)"], [kfmt(n.sell_v) || "$0", "sold (est.)"]]
        .map(function (x) { return "<div><b>" + x[0] + "</b><small>" + x[1] + "</small></div>"; }).join("") + "</div>" +
      '<div class="chips" role="group" aria-label="Politician trades view">' + tabs.map(function (t) { return chip("ptab", t[1], tab === t[0], t[0]); }).join("") + "</div>";
    var shown = S.ptShown || 30;
    function list(rows) {
      return rows.length ? '<ol class="ptrs">' + rows.slice(0, shown).map(trkRow).join("") + "</ol>" + (rows.length > shown ? '<button type="button" class="more" data-ptmore="1">Show more</button>' : "")
        : '<p class="empty">Nothing here yet.</p>';
    }
    if (tab === "latest") out += '<p class="note">Newest filings first (last filed ' + esc(d.last_filed) + "). Members have up to 45 days to report a trade.</p>" + list(d.latest);
    else if (tab === "big") out += "<h4>Biggest buys · last 90 days</h4>" + list(d.big_buys.slice(0, 15)) + "<h4>Biggest sells · last 90 days</h4>" + list(d.big_sells.slice(0, 15));
    else if (tab === "bought") out += '<p class="note">Last 90 days, ranked by how many different members bought it.</p>' + trkMost(d.most_bought, "buy");
    else if (tab === "sold") out += '<p class="note">Last 90 days, ranked by how many different members sold it.</p>' + trkMost(d.most_sold, "sell");
    else if (tab === "crypto") out += '<p class="note">Coins bought or sold directly (' + d.crypto_n.coins + " on record) and crypto stocks and funds such as spot bitcoin ETFs, MicroStrategy, Coinbase and Robinhood (" +
      d.crypto_n.linked_365 + " in the last 12 months).</p>" + list(d.crypto);
    else out += viewPolMembers();
    return out + '<p class="note">The STOCK Act makes members of Congress report trades over $1,000 within 45 days, as a dollar range; estimates use each range’s midpoint, so totals are rough. ' +
      "Spouse and child accounts are included. Data from the official House and Senate filings via Capitol Trades (" + d.total.toLocaleString() + " trades on record); each trade links to its filing. Updated " + esc(d.fetched) +
      ". A disclosed trade isn’t a signal by itself, and it can be weeks old by the time it’s filed.</p>";
  }
  function invPager() {
    var pol = S.investPage === "pol";
    return '<div class="ipager" role="tablist" aria-label="Invest pages"><button type="button" role="tab" data-ipage="main" aria-selected="' + !pol + '">Stocks &amp; coins</button>' +
      '<button type="button" role="tab" data-ipage="pol" aria-selected="' + pol + '">Politicians</button><span class="ihint">' + (pol ? "swipe → back" : "swipe ← politicians") + "</span></div>";
  }
  function setInvestPage(pg, dir) {
    if ((S.investPage || "main") === pg) return;
    S.investPage = pg === "pol" ? "pol" : null; S.ipAnim = dir || (pg === "pol" ? "l" : "r");
    render(); window.scrollTo(0, 0);
  }
  // swipe sideways anywhere on the Invest page to switch pages (not on rows that scroll sideways, the wheel, inputs or pop-ups)
  var SW = null;
  document.addEventListener("touchstart", function (e) {
    SW = null;
    if (S.view !== "invest" || S.sheet || S.fpop || e.touches.length !== 1) return;
    var t = e.target;
    if (t.closest && t.closest(".chips, .ring-wrap, input, textarea, select, .fpop, .sheet, .seg, table, .holders, .dyears, [data-noswipe]")) return;
    SW = { x: e.touches[0].clientX, y: e.touches[0].clientY, t: Date.now() };
  }, { passive: true });
  document.addEventListener("touchend", function (e) {
    var s0 = SW; SW = null;
    if (!s0 || S.view !== "invest") return;
    var c = e.changedTouches[0], dx = c.clientX - s0.x, dy = c.clientY - s0.y;
    if (Math.abs(dx) < 70 || Math.abs(dy) > Math.abs(dx) * 0.55 || Date.now() - s0.t > 900) return;
    if (dx < 0 && S.investPage !== "pol") setInvestPage("pol", "l");
    else if (dx > 0 && S.investPage === "pol") setInvestPage("main", "r");
  }, { passive: true });
  function viewInvest() {
    var anim = S.ipAnim; S.ipAnim = null;
    return invPager() + '<div class="ipage' + (anim ? " from-" + anim : "") + '">' + (S.investPage === "pol" ? viewPolTracker() : viewInvestMain()) + "</div>";
  }
  function viewInvestMain() {
    if (S.inst) return viewInst(S.inst);
    var v = investData();
    if (!v || !v.all) return '<p class="empty">' + (S.investLoading ? "Loading the investment screen…" : "The investment screen appears after the next update.") + "</p>";
    var sec = S.investSec || "all";
    if (sec === "crypto") return viewCrypto(v, investCounts());
    var inSec = function (r) { return sec === "all" || (r.secs || [r.sec]).indexOf(sec) >= 0; };
    var all = v.all.filter(inSec);
    var list = S.investList === "steady" ? all.filter(function (r) { return r.steady; }) : all;
    var byT = {}; v.all.forEach(function (r) { byT[r.t] = r; });
    var counts = {}; v.all.forEach(function (r) { (r.secs || [r.sec]).forEach(function (s) { counts[s] = (counts[s] || 0) + 1; }); });
    var chips = chip("isec", "All sections", sec === "all", "all", v.all.length) + S.feed.sections.filter(function (s) { return counts[s.id]; }).map(function (s) {
      return chip("isec", '<span class="dot" style="--sec:var(--sec-' + s.id + ')"></span>' + esc(s.label), sec === s.id, s.id, counts[s.id]); }).join("");
    var seg = '<div class="seg" role="group" aria-label="Which ranking">' +
      '<button type="button" data-ilist="ideas" aria-pressed="' + (S.investList !== "steady") + '">Top signals</button>' +
      '<button type="button" data-ilist="steady" aria-pressed="' + (S.investList === "steady") + '">Steadier names</button></div>';
    var shown = S.investShown || 15;
    var ahead = v.ahead.filter(function (d) { return sec === "all" || d.sec === sec; });
    var growth = v.growth.map(function (t) { return byT[t]; }).filter(function (r) { return r && inSec(r); }).slice(0, 12);
    var rising = v.rising.map(function (t) { return byT[t]; }).filter(function (r) { return r && inSec(r); }).slice(0, 12);
    var w = Object.keys(v.weights).map(function (k) { return "<li>" + esc(k) + " <b>" + v.weights[k] + "%</b></li>"; }).join("");
    return '<div><h2 class="v">Invest</h2></div>' + searchBar() + '<div><p class="lede">Where the numbers point across ' + v.n_covered + " companies with analyst coverage: projected revenue, " +
      "targets, rising estimates, deal activity and who owns them. Pick a section to narrow it down.</p></div>" +
      wheelHtml(investCounts(), "cos.", v.all.length) +
      '<div class="wheel-pick"><p class="wheel-now" aria-live="polite"><span class="dot" style="--sec:var(--sec-' + esc(sec) + ')"></span>' +
      esc(sec === "all" ? "All sections" : secLabel(sec)) + ' <span class="n">' + all.length + " companies</span></p></div>" +
      '<p class="banner">A research screen, not advice. Scores rank companies against each other on analyst data; they are not buy or sell calls. ' +
      "Check the flags and the target range, and research before investing.</p>" + seg +
      '<p class="note">' + (S.investList === "steady" ? "Profitable companies covered by 10 or more analysts, ranked by the same score. " :
        "Every company with 3 or more analysts, ranked by score. Fast growers are often still loss-making: see the flags. ") + list.length + " companies.</p>" +
      (list.length ? '<ol class="list ideas">' + list.slice(0, shown).map(ideaLi).join("") + "</ol>" +
        (list.length > shown ? '<button type="button" class="more" data-imore="1">Show ' + Math.min(15, list.length - shown) + " more</button>" : "")
        : '<p class="empty">No companies in this section qualify for this ranking yet.</p>') +
      '<section><h3 class="k">Deals ahead · pending or in talks</h3><p class="note" style="margin-bottom:10px">Mergers, partnerships, contracts and ' +
      "funding that are announced but not finished, or still being discussed. TALK = unconfirmed.</p>" +
      (ahead.length ? '<ol class="list">' + ahead.slice(0, 25).map(function (d) { return dealLi(d, d.sec); }).join("") + "</ol>" : '<p class="empty">None in this section right now.</p>') + "</section>" +
      (growth.length ? '<section><h3 class="k">Fastest projected revenue growth · next fiscal year</h3><table class="qtable"><tbody>' +
        growth.map(function (r) {
          return '<tr><td class="sym">' + esc(r.t) + '</td><td class="nm">' + esc(r.name) + (r.flags.length ? ' <span class="badge rumor">' + esc(r.flags[0]) + "</span>" : "") +
            '</td><td class="num">' + money(r.y1_rev) + '</td><td class="num"><span class="up">' + sgn(r.fwd) + "</span></td></tr>";
        }).join("") + "</tbody></table></section>" : "") +
      (rising.length ? '<section><h3 class="k">Estimates rising fastest · last 90 days</h3><table class="qtable"><tbody>' +
        rising.map(function (r) {
          return '<tr><td class="sym">' + esc(r.t) + '</td><td class="nm">' + esc(r.name) + '</td><td class="num">' + esc(r.rating || "") +
            '</td><td class="num"><span class="up">' + sgn(r.revs) + "</span></td></tr>";
        }).join("") + "</tbody></table></section>" : "") +
      '<details class="how"><summary>How the score works</summary><p class="note">Each signal is ranked among the screened companies (0 to 1), ' +
      "weighted, and scaled to 100. Strong = 70+, moderate = 55-69.</p><ul>" + w + "</ul><p class=\"note\">Analyst data from Yahoo Finance consensus; " +
      "deal activity from Bag Benders HQ's 90-day deals tracker; shareholders from the latest 13F filings via Yahoo Finance (refreshed weekly; for " +
      "foreign companies listed in the US this covers the US-traded shares only). Targets of 4x the price or more are treated as bad data and ignored.</p></details>";
  }

  // ---------- Markets price search: every asset in the app, price and change only
  var PX = { rows: null, loading: false, error: null, gen: null };
  setInterval(function () {                             // live: re-read prices every 5 minutes while Invest or Portfolio is open
    if (document.hidden || PX.loading || !(S.view === "invest" || (S.view === "portfolio" && FAV.length))) return;
    PX.rows = null; if (S.view === "invest") PX.drawn = 0; loadPrices();
  }, 5 * 60 * 1000);
  function loadPrices() {
    if (PX.rows || PX.loading) return;
    PX.loading = true;
    fetch("data/prices.json", { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status); return r.json();
    }).then(function (j) { PX.rows = j.rows; PX.gen = j.generated; PX.map = null; PX.error = null; })
      .catch(function (e) { PX.error = e.message || "network error"; })
      .then(function () { PX.loading = false; showPrices(); });
  }
  function quickRows() {                                 // prices the app already has: header tape + section quotes
    var rows = [], seen = {};
    var add = function (sym, name, last, chg) { if (!seen[sym] && last != null) { seen[sym] = 1; rows.push([sym, name, last, chg, /-USD$/.test(sym) ? "c" : /=F$|^\^/.test(sym) ? "m" : "s"]); } };
    if (S.feed) {
      (S.feed.tape || []).forEach(function (q) { add(q.symbol, q.label, q.last, q.chg); });
      S.feed.sections.forEach(function (sec) { sec.quotes.forEach(function (q) { add(q.symbol, q.name, q.last, q.chg); }); });
    }
    return rows;
  }
  function priceMatches(q) {
    q = q.trim().toLowerCase();
    if (!q) return [];
    var out = [], al = aliasSyms(q);
    (PX.rows || quickRows()).forEach(function (r) {                       // [symbol, name, price, chg %, kind]
      var sym = String(r[0]).toLowerCase(), nm = String(r[1]).toLowerCase(), rank;
      if (r[4] === "m" && (nm === q || sym === q || nm.indexOf(q + " ") === 0)) rank = -1;   // "gold", "dow": the market itself first
      else if (al[r[0]] && !/token|wrapped|bridged|\(.*\)/i.test(r[1])) rank = 0;        // nickname: "ripple" -> XRP
      else if (sym === q) rank = 0; else if (nm === q) rank = 1; else if (sym.indexOf(q) === 0) rank = 2;
      else if (nm.indexOf(q) === 0) rank = 3; else if (nm.indexOf(" " + q) >= 0) rank = 4; else if (q.length > 2 && nm.indexOf(q) >= 0) rank = 5; else return;
      out.push({ r: r, rank: rank * 10 + (r[4] === "m" ? 0 : r[4] === "s" ? 1 : 2) });
    });
    out.sort(function (a, b) { return a.rank - b.rank || a.r[0].length - b.r[0].length; });
    return out.slice(0, 25);
  }
  function pricesHtml() {
    var q = (S.pq || "").trim();
    if (!q) return "";
    if (PX.error) return '<p class="note">Couldn\'t load prices (' + esc(PX.error) + ").</p>";
    var m = priceMatches(q);                             // instant matches from on-screen prices while the full list loads
    if (!m.length) return '<p class="note">' + (PX.rows ? "Nothing in the app matches “" + esc(q) + "”." : "Loading every price…") + "</p>";
    var kind = { s: "Stock", c: "Coin", m: "Market" };
    return (PX.rows ? "" : '<p class="note">Loading every price… showing the ones already on screen.</p>') + '<table class="qtable ptable"><tbody>' + m.map(function (x) {
      var r = x.r;
      return '<tr data-sheet="" data-skind="' + r[4] + '" data-ssym="' + esc(r[0]) + '" data-sname="' + esc(r[1]) + '" data-slast="' + (r[2] == null ? "" : r[2]) + '" data-schg="' + (r[3] == null ? "" : r[3]) +
        '" tabindex="0"><td class="sym">' + esc(r[0]) + '</td><td class="nm">' + esc(r[1]) + ' <span class="pk">' + kind[r[4]] + '</span></td><td class="num">' +
        price(r[2]) + '</td><td class="num">' + pct(r[3]) + "</td></tr>";
    }).join("") + '</tbody></table><p class="note">Prices as of ' + (PX.gen ? esc(clock(PX.gen)) + " " + esc(ago(PX.gen)) : "the last update") +
      ". Change is on the day (coins: last 24 hours).</p>";
  }
  // the newest price the app has for a ticker (prices.json: refreshed by the cloud every 15 minutes) -> [sym, name, price, day %, kind]
  // 7-day and 30-day high / low for any ticker, from the tape worker's /range (Yahoo daily candles, cached 30 min).
  // Asked for in batches as cards render; shown only when Yahoo's price agrees with the card's (within 15%), so a coin
  // never shows another coin's range that shares its ticker.
  var RANGE_URL = "https://market-pulse-tape.bagbenders.workers.dev/range", RG = {}, RGQ = [], RGT = null, RGR = null;
  function rangeFlush() {
    RGT = null; var q = RGQ.splice(0, 40); if (!q.length) return; if (RGQ.length) RGT = setTimeout(rangeFlush, 80);
    fetch(RANGE_URL + "?s=" + q.map(encodeURIComponent).join(","), { cache: "no-store" }).then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (j) { (j.rows || []).forEach(function (x) { RG[x.s] = x; }); q.forEach(function (x) { if (RG[x] === 0) RG[x] = null; }); })
      .catch(function () { q.forEach(function (x) { RG[x] = null; }); })
      .then(function () { if (!RGR) RGR = setTimeout(function () { RGR = null; render(); }, 150); });
  }
  function rangeOf(sym, ref) {
    if (!sym) return null; sym = String(sym).toUpperCase();
    if (!/^[A-Z0-9.\-=^]{1,20}$/.test(sym)) return null;
    var v = RG[sym];
    if (v === undefined) { RG[sym] = 0; RGQ.push(sym); if (!RGT) RGT = setTimeout(rangeFlush, 80); return null; }
    if (!v || v.last == null || !v.w || !v.m || (v.cur && v.cur !== "USD")) return null;
    if (ref && Math.abs(v.last / ref - 1) > 0.15) return null;
    return v;
  }
  function rangeRows(sym, ref, dollar) {          // [[label, value, note], ...] for a card's stats grid
    var v = rangeOf(sym, ref); if (!v) return [];
    var f = function (x) { return (dollar ? "$" : "") + price(x); };
    var note = function (a) { var lo = a[0], hi = a[1], pc = hi > 0 ? (1 - v.last / hi) * 100 : 0;
      return v.last >= hi * 0.999 ? "now at the high" : v.last <= lo * 1.001 ? "now at the low" : "now " + (pc < 10 ? pc.toFixed(1) : Math.round(pc)) + "% below the high"; };
    return [["7-day range", f(v.w[0]) + " – " + f(v.w[1]), note(v.w)], ["30-day range", f(v.m[0]) + " – " + f(v.m[1]), note(v.m)]];
  }
  function rangeDl(rows) { return rows.map(function (s) { return "<div><dt>" + s[0] + "</dt><dd>" + s[1] + (s[2] ? "<small>" + s[2] + "</small>" : "") + "</dd></div>"; }).join(""); }
  function coinYsym(t) { t = String(t || "").toUpperCase(); return t ? (/-USD$/.test(t) ? t : t + "-USD") : ""; }
  function livePx(t, kind) {
    if (!t) return null;
    if (!PX.rows) { loadPrices(); return null; }
    if (!PX.map) { PX.map = {}; PX.rows.forEach(function (x) { if (x[4] === "s" || x[4] === "c") PX.map[x[4] + ":" + x[0]] = x; });
      PX.rows.forEach(function (x) { if (x[4] === "m" && !/^\^|=F$|=X$|^DX-|-USD$/.test(x[0]) && !PX.map["s:" + x[0]]) PX.map["s:" + x[0]] = x; }); }   // older data filed section stocks (IONQ...) as markets
    return PX.map[(kind || "s") + ":" + t] || null;
  }
  function pxWhen() {
    if (!PX.gen) return "";
    var d = new Date(PX.gen); if (isNaN(d)) return "";
    var same = d.toDateString() === new Date().toDateString();
    return (same ? "today " : MON[d.getMonth()] + " " + d.getDate() + ", ") + d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }
  function showPrices() {
    if ((S.view === "invest" || S.view === "portfolio") && PX.rows && !PX.drawn) { PX.drawn = 1; render(); }
    var el = S.view === "markets" && document.getElementById("presults"); if (el) el.innerHTML = pricesHtml();
    if (S.view === "portfolio") { trackDaily(); var tk = document.getElementById("ftrack"); if (tk) tk.outerHTML = trackHtml(); refreshFavBadges(); }
  }
  app.addEventListener("input", function (e) {
    if (e.target.id !== "psearch") return;
    S.pq = e.target.value; loadPrices(); showPrices();
  });
  app.addEventListener("focusin", function (e) { if (e.target.id === "psearch") loadPrices(); });

  // ---------- Taxes: the Trading Tax Calculator (copied into app/taxes with the Market Pulse skin by packaging/build_taxes.py).
  // Same site, so the frame grows to the calculator's full height and the page scrolls as one.
  // ---------- Hearings (Congress & Macro): economic calendar, hearings, live + recent video played in the app, news (pulse/hearings.py)
  var HR = { d: null, loading: false, err: false };
  function loadHearings(force) {                         // a copy older than 5 minutes is re-read whenever the tab is opened
    if (HR.loading || (!force && HR.at && Date.now() - HR.at < 5 * 60 * 1000)) return; HR.loading = true;   // (a failed load retries after a minute)
    fetch("data/hearings.json?t=" + Math.floor(Date.now() / 300000), { cache: "no-store" }).then(function (x) { return x.json(); })
      .then(function (j) { HR.d = j; HR.at = Date.now(); HR.err = false; }).catch(function () { HR.err = true; HR.at = Date.now() - 4 * 60 * 1000; }).then(function () { HR.loading = false; if (S.view === "hearings" || S.view === "sections") render(); });
  }
  setInterval(function () { if (!document.hidden && S.view === "hearings") loadHearings(true); }, 5 * 60 * 1000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden && (S.view === "hearings" || S.view === "sections")) loadHearings(); });   // back in the app: fresh calendar
  var HKIND = { jolts: "JOLTS", cpi: "CPI", ppi: "PPI", jobs: "Jobs", gdp: "GDP", pce: "PCE", retail: "Retail", fomc: "Fed", hearing: "Hearing" };
  function hDate(d) { var x = new Date(d + "T12:00:00"); return isNaN(x) ? d : ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][x.getDay()] + " " + MON[x.getMonth()] + " " + x.getDate(); }
  function hTime(t) { if (!t) return ""; var p = t.split(":"), h = +p[0]; return (h % 12 || 12) + ":" + p[1] + (h < 12 ? " am" : " pm") + " ET"; }
  function ytEmbed(id, title) {
    return '<div class="ytbox"><iframe class="yt" src="https://www.youtube-nocookie.com/embed/' + esc(id) + '?rel=0&modestbranding=1&playsinline=1" title="' + esc(title || "Video") +
      '" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; fullscreen" allowfullscreen loading="lazy"></iframe></div>' +
      // keep listening with the phone locked or the app closed: the same video in the YouTube app (background play with
      // YouTube Premium), or C-SPAN's own free live audio (their app / page keeps playing locked). Official routes only.
      '<div class="ytlisten"><a class="ytl-btn" href="https://www.youtube.com/watch?v=' + encodeURIComponent(id) + '" target="_blank" rel="noopener">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21.6 7.2a2.7 2.7 0 0 0-1.9-1.9C18 4.8 12 4.8 12 4.8s-6 0-7.7.5a2.7 2.7 0 0 0-1.9 1.9C2 8.9 2 12 2 12s0 3.1.4 4.8a2.7 2.7 0 0 0 1.9 1.9c1.7.5 7.7.5 7.7.5s6 0 7.7-.5a2.7 2.7 0 0 0 1.9-1.9c.4-1.7.4-4.8.4-4.8s0-3.1-.4-4.8zM10 15.1V8.9l5.2 3.1z" fill="currentColor"/></svg>Open in YouTube</a>' +
      '<a class="ytl-btn" href="https://www.c-span.org/c-span-radio/" target="_blank" rel="noopener">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 13v-1a8 8 0 0 1 16 0v1M4 13a2 2 0 0 1 2-2h1v7H6a2 2 0 0 1-2-2zm16 0a2 2 0 0 0-2-2h-1v7h1a2 2 0 0 0 2-2z" stroke="currentColor" stroke-width="2" fill="none" stroke-linejoin="round"/></svg>Listen on C-SPAN (free audio)</a></div>' +
      '<p class="note ytl-note">Phone locked or app closed? The YouTube app keeps playing with YouTube Premium; C-SPAN\u2019s free live audio (C-SPAN Radio, C-SPAN 1\u20133) keeps playing in its app or page.</p>';
  }
  // ---------- Hearings > Calendar (swipe left): the trading calendar - every high-volatility news day for this year and next
  // dots in each day's corner: two = extreme (Fed decision, CPI, jobs, quad witching), one = moderate (PCE, PPI, GDP, retail
  // sales, monthly options expiration, Fed testimony), hollow = lighter (JOLTS, hearings, half-days)
  function hearPager() {
    var cal = S.hpage === "cal";
    return '<div class="ipager" role="tablist" aria-label="Hearings pages"><button type="button" role="tab" data-hpage="main" aria-selected="' + !cal + '">Hearings</button>' +
      '<button type="button" role="tab" data-hpage="cal" aria-selected="' + cal + '">Calendar</button><span class="ihint">' + (cal ? "swipe → back" : "swipe ← calendar") + "</span></div>";
  }
  function setHearPage(pg, dir) {
    if ((S.hpage || "main") === pg) return;
    S.hpage = pg === "cal" ? "cal" : null; S.ipAnim = dir || (pg === "cal" ? "l" : "r"); render(); window.scrollTo(0, 0);
  }
  var HSW = null;
  document.addEventListener("touchstart", function (e) {
    HSW = null;
    if (S.view !== "hearings" || S.sheet || e.touches.length !== 1) return;
    var t = e.target; if (t.closest && t.closest(".chips, input, .seg, .ytbox, .vids, [data-noswipe]")) return;
    HSW = { x: e.touches[0].clientX, y: e.touches[0].clientY, t: Date.now() };
  }, { passive: true });
  document.addEventListener("touchend", function (e) {
    var s0 = HSW; HSW = null; if (!s0 || S.view !== "hearings") return;
    var c = e.changedTouches[0], dx = c.clientX - s0.x, dy = c.clientY - s0.y;
    if (Math.abs(dx) < 70 || Math.abs(dy) > Math.abs(dx) * 0.55 || Date.now() - s0.t > 900) return;
    if (S.hpage === "cal" && e.target.closest && e.target.closest(".tcal")) {            // on the grid itself: swipe = change month
      calStep(dx < 0 ? 1 : -1); return;
    }
    if (dx < 0 && S.hpage !== "cal") setHearPage("cal", "l"); else if (dx > 0 && S.hpage === "cal") setHearPage("main", "r");
  }, { passive: true });
  function calStep(k) {
    var cal = HR.d && HR.d.cal; if (!cal) return;
    var m = S.calM || new Date().toISOString().slice(0, 7), y = +m.slice(0, 4), mo = +m.slice(5, 7) - 1 + k;
    y += Math.floor(mo / 12); mo = ((mo % 12) + 12) % 12;
    var nm = y + "-" + String(mo + 1).padStart(2, "0");
    if (nm < cal.from.slice(0, 7) || nm > cal.to.slice(0, 7)) return;
    S.calM = nm; S.calD = null; render();
  }
  // what each calendar event is and why it moves markets (shown when a day is tapped, and in "Explained")
  var CALX = {
    fomc: ["FED", "Fed rate decision (FOMC)", "The Federal Reserve's committee decides interest rates eight times a year. The decision comes at 2:00 pm ET, the Fed chair's press conference at 2:30; four meetings a year add new projections (the 'dot plot').",
      "Rates set the price of money for everything: a surprise hike or a hawkish tone (rates staying high longer) usually hits stocks, bonds and crypto and lifts the dollar; a cut or dovish tone does the opposite. Even with no change, the wording and the press conference can move markets hard.",
      "Whether the decision matches what futures priced in, changes in the statement's wording, the dot plot, and what the chair says about inflation and jobs."],
    cpi: ["CPI", "CPI inflation report", "The Consumer Price Index from the Bureau of Labor Statistics: how much prices of everyday goods and services changed in the last month and year. Out at 8:30 am ET, around the middle of each month.",
      "Inflation decides what the Fed does next. Hotter than expected = rates stay high longer, so stocks and bonds usually fall and the dollar rises; cooler = relief rally. It's often the biggest scheduled mover of the month.",
      "Core CPI (without food and energy) month over month versus the forecast. A 0.1-point miss either way is enough to move the market."],
    jobs: ["JOBS", "Jobs report (Employment Situation)", "Usually the first Friday of the month at 8:30 am ET: how many jobs the economy added (nonfarm payrolls), the unemployment rate and wage growth.",
      "The Fed's other mandate is employment. Strong jobs and hot wages can mean higher rates for longer; weak jobs can mean cuts but also recession fears - so the reaction depends on what the market is worried about that month.",
      "Payrolls versus the forecast, revisions to earlier months, the unemployment rate and average hourly earnings."],
    pce: ["PCE", "PCE inflation (Personal Income & Outlays)", "The Personal Consumption Expenditures price index from the Bureau of Economic Analysis, near the end of each month - the Fed's preferred inflation measure.",
      "Usually less of a surprise than CPI (much of it can be estimated from CPI and PPI), so moves are smaller - unless it breaks the trend.", "Core PCE month over month versus the forecast; consumer spending and income in the same report."],
    ppi: ["PPI", "PPI (producer prices)", "Prices businesses receive for their goods and services - inflation earlier in the supply chain. Out mid-month at 8:30 am ET, often right before or after CPI.",
      "A hot PPI can warn that consumer prices will follow; parts of it feed into the PCE estimate.", "Core PPI versus the forecast, especially when it lands the day before CPI."],
    gdp: ["GDP", "GDP", "Gross Domestic Product: the total size and growth of the economy for a quarter, released as an advance estimate about a month after the quarter, then revised twice.",
      "Shows whether the economy is growing or shrinking. The first (advance) estimate moves markets most; a big miss feeds recession or overheating fears.", "The headline growth rate versus the forecast, consumer spending inside it, and the price index in the report."],
    retail: ["RETAIL", "Retail sales", "How much Americans spent at stores and online last month, mid-month at 8:30 am ET.",
      "Consumers are about two-thirds of the economy: strong spending supports earnings but can keep inflation (and rates) up; weak spending raises slowdown fears.", "The 'control group' (excluding autos, gas, building materials and food services) versus the forecast."],
    jolts: ["JOLTS", "JOLTS job openings", "The Job Openings and Labor Turnover Survey: how many jobs are open, how many people quit and were hired. It describes the month before last.",
      "A softer read on the labor market than the jobs report, so it usually moves markets less - more when the job market is the main worry.", "Openings versus the forecast and the quits rate (people quit when they're confident of finding work)."],
    opex: ["OPEX", "Monthly options expiration", "Stock and index options expire on the third Friday of each month.",
      "Big option positions can 'pin' prices near popular strikes in the days before, and that pressure releases after expiration - volume is high and moves can be jumpy.", "Large open-interest strikes on SPY, QQQ and big stocks, and whether price breaks away from them after expiration."],
    quad: ["QUAD", "Quad witching", "Four times a year (third Friday of March, June, September, December) stock options, index options, index futures and single-stock futures all expire the same day; the S&P index rebalancing takes effect at the close too.",
      "Some of the heaviest volume of the year, especially in the last hour - prices can jump around as huge positions are closed or rolled.", "The closing auction, and whether the market trends differently once the expiring positions are gone the next week."],
    fedtest: ["FED", "Fed officials testifying to Congress", "Fed leaders (above all the chair, twice a year for the Monetary Policy Report) answer lawmakers' questions in hearings.",
      "Every answer about rates, inflation or the economy is read for hints about the next decision - live, unscripted, so it can surprise.", "Comments on the timing of rate changes and on inflation versus the job market."],
    hearing: ["HEAR", "Congressional hearing", "A Senate or House committee hearing: lawmakers question officials, CEOs or experts, or consider nominations.",
      "Most hearings don't move the market. They matter when they touch money directly: the Fed, the Treasury, bank or crypto regulators, a company's CEO, or a sector under investigation.", "Who is testifying and which companies or sectors are mentioned - then check those tickers."],
    half: ["HALF", "Early close (half day)", "The stock market closes at 1:00 pm ET (around holidays like Thanksgiving and Christmas Eve).",
      "Light volume: moves can be thin and quiet - or exaggerated when few traders are around.", "Lower liquidity: wider spreads and fewer reliable breakouts."],
    closed: ["SHUT", "Market holiday", "US stock exchanges are closed (some futures trade on a shortened schedule).", "No regular trading; news still happens, so the next session can open with a gap.", "Gaps at the next open, especially after a long weekend."]
  };
  function calTag(e) {                                   // the short label shown in a day's square: its biggest event
    if (!e) return "";
    if (e.closed) return "SHUT";
    var top = (e.x || [])[0]; return top && CALX[top[2]] ? CALX[top[2]][0] : "";
  }
  function calExplain(kind, open) {
    var x = CALX[kind]; if (!x) return "";
    return '<details class="tcx2"' + (open ? " open" : "") + "><summary>What is " + esc(x[1]) + "?</summary><p>" + esc(x[2]) + "</p><p><b>Why it moves markets.</b> " + esc(x[3]) + "</p><p><b>What to watch.</b> " + esc(x[4]) + "</p></details>";
  }
  function calDots(lv) {
    return lv === 2 ? '<i class="dot2"></i><i class="dot2"></i>' : lv === 1 ? '<i class="dot2"></i>' : lv === 0 ? '<i class="doto"></i>' : "";
  }
  function viewTradeCal() {
    loadHearings();                                       // newer copy if this one is over 5 minutes old
    var d = HR.d;
    if (!d || !d.cal) { loadHearings(); return '<div><h2 class="v">Trading calendar</h2></div><p class="empty">Loading the calendar…</p>'; }
    var cal = d.cal, days = cal.days, today = new Date().toISOString().slice(0, 10);
    var m = S.calM || today.slice(0, 7), y = +m.slice(0, 4), mo = +m.slice(5, 7) - 1;
    var first = new Date(y, mo, 1), nd = new Date(y, mo + 1, 0).getDate(), lead = first.getDay();
    var out = '<div><h2 class="v">Trading calendar</h2><p class="lede">Every day the market is likely to move hard, this year and next — filled in as the Fed and the data agencies publish their dates.</p></div>' +
      '<div class="tclegend"><span><i class="dot2"></i><i class="dot2"></i> extreme</span><span><i class="dot2"></i> moderate</span><span><i class="doto"></i> lighter</span><span><b class="tcx">×</b> market closed</span></div>' +
      '<div class="tchead"><button type="button" class="ibtn" data-calstep="-1" aria-label="Previous month"' + (m <= cal.from.slice(0, 7) ? " disabled" : "") + '>‹</button><b>' + ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"][mo] + " " + y +
      '</b><button type="button" class="ibtn" data-calstep="1" aria-label="Next month"' + (m >= cal.to.slice(0, 7) ? " disabled" : "") + ">›</button></div>";
    var cells = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map(function (w) { return '<div class="tcw">' + w + "</div>"; }).join("");
    for (var i = 0; i < lead; i++) cells += '<div class="tcd empty"></div>';
    for (var dd = 1; dd <= nd; dd++) {
      var iso = y + "-" + String(mo + 1).padStart(2, "0") + "-" + String(dd).padStart(2, "0"), e = days[iso], wk = new Date(y, mo, dd).getDay() % 6 === 0;
      var cls = "tcd" + (wk ? " wkend" : "") + (iso === today ? " today" : "") + (S.calD === iso ? " sel" : "") + (e && e.closed ? " closed" : "") + (e && e.lv === 2 ? " ext" : "");
      var tg = calTag(e);
      cells += '<button type="button" class="' + cls + '" data-cald="' + iso + '"' + (tg ? ' aria-label="' + esc(dd + " " + tg) + '"' : "") + '><span class="n">' + dd + '</span><span class="dots">' + (e ? calDots(e.lv) : "") + "</span>" +
        (tg ? '<span class="tg tg-' + (e.closed ? "closed" : (e.x[0] || [])[2]) + '">' + tg + "</span>" : "") + "</button>";
    }
    out += '<div class="tcal" data-noswipe-x="1">' + cells + "</div>";
    var sel = S.calD, list = [];
    if (sel) list = [sel];
    else Object.keys(days).forEach(function (k) { if (k.slice(0, 7) === m && (days[k].lv >= 1 || days[k].closed)) list.push(k); });
    out += "<h4>" + (sel ? esc(hDate(sel)) : "This month’s big days") + "</h4>";
    out += list.length ? '<ol class="tclist">' + list.map(function (k) {
      var e = days[k] || { x: [] };
      return '<li><div class="tcl-h"><b>' + esc(hDate(k)) + '</b><span class="dots">' + calDots(e.lv) + "</span></div>" + (e.closed ? '<p class="down">Market closed: ' + esc(e.closed) + "</p>" : "") +
        (e.x || []).slice(0, sel ? 40 : 4).map(function (x) { return '<p><span class="dots">' + calDots(x[1]) + "</span>" + esc(x[0]) + "</p>" + (sel && x[1] >= 0 && x[2] !== "hearing" ? calExplain(x[2], false) : ""); }).join("") +
        (sel && e.closed ? calExplain("closed", false) : "") + (sel && (e.x || []).some(function (x) { return x[2] === "hearing"; }) ? calExplain("hearing", false) : "") +
        (!sel && (e.x || []).length > 4 ? '<p class="note">+' + (e.x.length - 4) + " more — tap the day</p>" : "") + (!e.x.length && !e.closed ? '<p class="note">Nothing scheduled.</p>' : "") + "</li>"; }).join("") + "</ol>"
      : '<p class="empty">No big scheduled days this month (yet). Dates are added as they’re published.</p>';
    out += '<h4 id="tcexp">Explained: what each event tells you</h4><div class="tcexp">' + ["fomc", "cpi", "jobs", "pce", "ppi", "gdp", "retail", "jolts", "opex", "quad", "fedtest", "hearing", "half", "closed"].map(function (k) {
      return '<div class="tcxrow"><span class="tg tg-' + k + '">' + CALX[k][0] + "</span>" + calExplain(k, false) + "</div>"; }).join("") + "</div>";
    return out + '<p class="note">Fed decisions from the Federal Reserve’s calendar; CPI, jobs, PCE, PPI, GDP, retail sales and JOLTS from the St. Louis Fed (FRED) release calendar; options expirations and market holidays from the exchange rules; hearings from senate.gov and docs.house.gov. Swipe the grid to change months. Times are Eastern.</p>';
  }
  function viewHearings() {
    var anim = S.ipAnim; S.ipAnim = null;
    return hearPager() + '<div class="ipage' + (anim ? " from-" + anim : "") + '">' + (S.hpage === "cal" ? viewTradeCal() : viewHearingsMain()) + "</div>";
  }
  function viewHearingsMain() {
    loadHearings();                                       // newer copy if this one is over 5 minutes old
    var d = HR.d;
    if (!d) { loadHearings(); return '<div><h2 class="v">Hearings</h2></div><p class="empty">' + (HR.err ? "Couldn’t load the calendar. Try again in a moment." : "Loading the calendar…") + "</p>"; }
    var tab = S.htab2 || "watch", today = new Date().toISOString().slice(0, 10);
    var out = '<div><h2 class="v">Hearings</h2><p class="lede">Congress &amp; Macro: what moves markets next. Fed decisions, inflation and jobs data, and congressional hearings, with the video right here.</p></div>';
    var nxt = d.events.filter(function (e) { return e.kind !== "hearing"; })[0], nh = d.events.filter(function (e) { return e.kind === "hearing"; }).length;
    out += '<div class="dstats">' + [[d.live.length ? '<span class="down">● ' + d.live.length + "</span>" : "0", "live now"],
      [nxt ? esc(HKIND[nxt.kind] || "") + " · " + esc(hDate(nxt.date)) : "–", "next big release"], [String(nh), "hearings scheduled"]]
      .map(function (x) { return "<div><b>" + x[0] + "</b><small>" + x[1] + "</small></div>"; }).join("") + "</div>";
    out += '<div class="chips" role="group" aria-label="Hearings view">' + [["watch", "Watch"], ["calendar", "Calendar"], ["news", "News"]].map(function (t) { return chip("htab2", t[1], tab === t[0], t[0]); }).join("") + "</div>";
    if (tab === "watch") {
      var cur = S.hvid || (d.live[0] && d.live[0].id) || (d.videos[0] && d.videos[0].id), curV = d.live.concat(d.videos).filter(function (v) { return v.id === cur; })[0];
      if (cur) out += ytEmbed(cur, curV && curV.title) + (curV ? '<p class="note ytcap"><b>' + esc(curV.title) + "</b> · " + esc(curV.ch) + (d.live.some(function (v) { return v.id === cur; }) ? ' · <span class="down">● LIVE</span>' : "") + "</p>" : "");
      if (cur) out += '<p class="note pipnote">Keep listening after you leave the app: tap the video’s full-screen button, then picture-in-picture (on iPhone, the small two-box icon). The hearing keeps playing in a floating window over other apps and the home screen. YouTube itself pauses embedded videos when the screen locks.</p>';
      if (d.live.length) out += "<h4>Live now</h4>" + vidList(d.live, cur, true);
      else out += '<p class="note">Nothing is streaming live right now. Live hearings and Fed events show up here automatically (checked every 15 minutes) — meanwhile, the latest from official channels:</p>';
      out += "<h4>Latest from the Fed, C-SPAN and committees</h4>" + vidList(d.videos.slice(0, 24), cur, false);
    } else if (tab === "calendar") {
      var by = {}; d.events.forEach(function (e) { (by[e.date] = by[e.date] || []).push(e); });
      out += Object.keys(by).sort().map(function (day) {
        return '<h4 class="hday">' + (day === today ? "Today · " : "") + esc(hDate(day)) + '</h4><ol class="hcal">' + by[day].map(function (e) {
          var macro = e.kind !== "hearing";
          return '<li class="' + (macro ? "macro" : "") + '"><span class="htime">' + esc(hTime(e.time)) + '</span><div><span class="hk ' + esc(e.kind) + '">' + esc(macro ? HKIND[e.kind] : e.chamber) + "</span>" +
            (e.committee ? "<b>" + esc(e.committee) + "</b>" : "<b>" + esc(e.title) + "</b>") + (e.committee ? "<p>" + esc(e.title) + "</p>" : "") +
            (e.room ? '<small>' + esc(e.room) + "</small>" : "") + '<div class="hlinks">' + (e.yt && /youtu/.test(e.yt) ? '<button type="button" class="deep-btn" data-hvid="' + esc((e.yt.match(/(?:v=|youtu\.be\/|live\/)([\w-]{11})/) || [])[1] || "") + '">Watch here ›</button>' : "") +
            (e.url ? '<a href="' + esc(e.url) + '" target="_blank" rel="noopener">' + (macro ? "release calendar" : "hearing page / video") + " ›</a>" : "") + "</div></div></li>"; }).join("") + "</ol>";
      }).join("") || '<p class="empty">Nothing scheduled in the next few weeks.</p>';
    } else {
      out += '<ol class="list hnews">' + d.news.map(function (n) {
        return '<li><a href="' + esc(n.u) + '" target="_blank" rel="noopener"><b>' + esc(n.t) + "</b></a><small>" + esc(n.s || "") + (n.at ? " · " + esc(ago(n.at)) : "") + "</small></li>"; }).join("") + "</ol>";
    }
    return out + '<p class="note">Sources: FRED release calendar (St. Louis Fed), senate.gov and docs.house.gov committee schedules, official YouTube channels, Google News. Updated ' + esc(ago(d.generated)) + ".</p>";
  }
  function vidList(L, cur, live) {
    return '<ol class="vids">' + L.map(function (v) {
      return '<li class="' + (v.id === cur ? "on" : "") + '"><button type="button" data-hvid="' + esc(v.id) + '"><img loading="lazy" alt="" src="https://i.ytimg.com/vi/' + esc(v.id) + '/mqdefault.jpg">' +
        "<span><b>" + esc(v.title) + "</b><small>" + (live ? '<span class="down">● LIVE</span> · ' : "") + esc(v.ch) + (v.at ? " · " + esc(ago(v.at)) : "") + "</small></span></button></li>"; }).join("") + "</ol>";
  }
  function viewTaxes() {
    return '<div><h2 class="v">Taxes</h2><p class="lede">Federal + California tax estimate for prop-firm payouts, futures and day trading. ' +
      "Type your numbers in the boxes; results update as you go. Your numbers stay on this device.</p></div>" +
      '<iframe id="taxframe" class="taxframe" src="taxes/index.html" title="Trading Tax Calculator" loading="eager"></iframe>';
  }
  function fitTaxFrame() {
    var f = document.getElementById("taxframe");
    if (!f || f._fit) return;
    f._fit = true;
    var show = function () { f.classList.add("ready"); };
    setTimeout(show, 1500);                               // never stay hidden, even if the load event is missed
    f.addEventListener("load", function () {
      show();
      try {
        // size the frame to its content: only when the height really changed, a frame later (no resize feedback loop),
        // and the watcher stops once the frame is gone (leaving the Taxes tab)
        var d = f.contentDocument, pend = 0, ro = null, fit = function () {
          if (pend) return;
          pend = requestAnimationFrame(function () {
            pend = 0;
            if (!document.contains(f)) { if (ro) ro.disconnect(); return; }
            var h = Math.max(600, d.documentElement.scrollHeight);
            if (Math.abs(h - (f._h || 0)) > 2) { f._h = h; f.style.height = h + "px"; }
          });
        };
        fit();
        if (window.ResizeObserver) { ro = new ResizeObserver(fit); ro.observe(d.body); f._ro = ro; }
        else { var iv = setInterval(function () { if (!document.contains(f)) clearInterval(iv); else fit(); }, 1000); }
      } catch (e) { f.style.height = "80vh"; }          // not same-site (e.g. opened from a file): scroll inside the frame
    });
  }

  // ---------- Portfolio simulator: a practice portfolio, an estimated yearly gain and a 1-10 year projection.
  // Each holding gets an expected yearly return and a volatility from the data the app already has:
  //  stocks  - analysts' average 12-month target (counted at half: targets run optimistic), next year's earnings or
  //            revenue growth (partly priced in), estimate revisions and the Market Pulse signal score, blended with
  //            the long-run stock market return and fading back to it over the years; volatility from company size and
  //            how far apart the analysts' targets are.
  //  ETFs    - their own 5-year (else 3-year) yearly return, blended half and half with the long-run market.
  //  crypto  - no forecasts exist: a base rate by size plus a small momentum tilt, with very high volatility.
  // Holdings move together (stocks ~0.4 correlated, crypto ~0.7 with each other), the portfolio is rebalanced yearly,
  // and 2,000 simulated paths give the bad case (1 in 10), typical (median) and good case (1 in 10).
  var MKT = 0.09;                                       // long-run US stock market, about 9-10% a year before inflation
  var P = { holdings: [], monthly: 0, years: 5, freq: "month" };
  var FREQS = [["day", "day", "each trading day", 21], ["week", "week", "each week", 52 / 12], ["2week", "2 weeks", "every 2 weeks", 26 / 12], ["month", "month", "each month", 1]];
  function freqOf(k) { return FREQS.filter(function (x) { return x[0] === k; })[0] || FREQS[3]; }
  function perMonth() { return (P.monthly || 0) * freqOf(P.freq)[3]; }   // contributions as dollars a month, for the projection
  try { var savedP = JSON.parse(localStorage.getItem("mp-portfolio") || "null"); if (savedP && savedP.holdings) P = savedP; } catch (err) { }
  // Favorites: named portfolios saved on this device. The one that's open saves itself on every change.
  var FAV = [];
  try { FAV = JSON.parse(localStorage.getItem("mp-favs") || "[]") || []; } catch (err) { FAV = []; }
  function favById(id) { return FAV.filter(function (f) { return f.id === id; })[0] || null; }
  function saveFavs() { try { localStorage.setItem("mp-favs", JSON.stringify(FAV)); } catch (err) { } }
  function savePortfolio() {
    var f = P.fav && favById(P.fav);
    if (f) {
      f.holdings = JSON.parse(JSON.stringify(P.holdings)); f.monthly = P.monthly; f.freq = P.freq || "month"; f.years = P.years; f.updated = Date.now();
      if (f.track) { baseline(f); var tk = document.getElementById("ftrack"); if (tk) tk.outerHTML = trackHtml(); }
      saveFavs();
    }
    else if (P.fav) P.fav = null;                    // its favorite was deleted
    try { localStorage.setItem("mp-portfolio", JSON.stringify(P)); } catch (err) { }
  }
  function openFav(id) {
    var f = favById(id); if (!f) return;
    P = { holdings: JSON.parse(JSON.stringify(f.holdings || [])), monthly: f.monthly || 0, freq: f.freq || "month", years: f.years || 5, fav: f.id };
    S.fname = null; S.fdelArm = null; S.pclearArm = false;
    savePortfolio();
  }
  // live tracking: a favorite remembers each holding's price when it was saved (or added), then follows real prices
  function today() { var d = new Date(); return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"); }
  function priceRow(h) {                               // [price, day change %] from the app's price list, or null
    if (!PX.rows) return null;
    var kind = h.key[0] === "c" ? "c" : "s", nm = (h.name || "").toLowerCase(), best = null;
    PX.rows.forEach(function (r) {
      if (r[0] !== h.sym || (r[4] !== kind && !(kind === "s" && r[4] === "m"))) return;
      if (!best || (kind === "c" && String(r[1]).toLowerCase() === nm)) best = r;
    });
    if (!best) { var rec = recordFor(h.key); if (rec && rec.price) return [rec.price, null]; return null; }
    return [best[2], best[3]];
  }
  function baseline(f) {                               // set entry prices for holdings that don't have one yet
    if (!PX.rows) return false;
    f.track = f.track || { since: today(), base: {}, hist: {} };
    var changed = false;
    (f.holdings || []).forEach(function (h) {
      if (f.track.base[h.key] == null) { var pr = priceRow(h); if (pr && pr[0]) { f.track.base[h.key] = pr[0]; changed = true; } }
    });
    return changed;
  }
  function trackNow(f) {                               // {value, cost, day, rows} at today's prices, contributions included
    var rows = [], value = 0, cost = 0, dayBase = 0, adds = (f.track && f.track.adds) || [];
    (f.holdings || []).forEach(function (h) {
      var b = f.track && f.track.base[h.key], pr = priceRow(h);
      if (!b || !pr || !h.amt) return;
      var v = h.amt * pr[0] / b, chg = pr[1], put = h.amt;
      adds.forEach(function (a) { var w = a.w && a.w[h.key], px = a.px && a.px[h.key]; if (w && px) { v += a.amt * w * pr[0] / px; put += a.amt * w; } });
      var prev = chg == null ? v : v / (1 + chg / 100);
      value += v; cost += put; dayBase += prev;
      rows.push({ h: h, v: v, tot: v / put - 1, day: chg == null ? null : chg / 100 });
    });
    return { value: value, cost: cost, day: value - dayBase, dayPct: dayBase ? value / dayBase - 1 : 0, rows: rows };
  }
  // scheduled contributions: on each due date (every trading day / week / 2 weeks / month since tracking began) the amount
  // is added, split by the holdings' weights, at the price when Market Pulse next sees it (a missed day buys at that price)
  function dueDates(f, upto) {
    var fr = f.freq || "month", amt = +f.monthly || 0, out = [], last = (f.track && (f.track.lastAdd || f.track.since)) || upto;
    if (!amt) return out;
    var d = new Date(last + "T12:00:00"), end = new Date(upto + "T12:00:00");
    for (var guard = 0; guard < 800; guard++) {
      if (fr === "day") { do { d.setDate(d.getDate() + 1); } while (d.getDay() === 0 || d.getDay() === 6); }
      else if (fr === "week") d.setDate(d.getDate() + 7); else if (fr === "2week") d.setDate(d.getDate() + 14); else d.setMonth(d.getMonth() + 1);
      if (d > end) break;
      out.push(d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"));
    }
    return out;
  }
  function addContributions(f) {
    var due = dueDates(f, today()); if (!due.length) return false;
    var tot = 0, w = {}, px = {};
    (f.holdings || []).forEach(function (h) { var pr = priceRow(h); if (pr && pr[0] && h.amt) { tot += h.amt; px[h.key] = pr[0]; } });
    if (!tot) return false;
    (f.holdings || []).forEach(function (h) { if (px[h.key]) w[h.key] = h.amt / tot; });
    f.track.adds = f.track.adds || [];
    due.forEach(function (dd) { f.track.adds.push({ d: dd, amt: +f.monthly, w: w, px: px }); });
    if (f.track.adds.length > 900) f.track.adds = f.track.adds.slice(-900);
    f.track.lastAdd = due[due.length - 1];
    return true;
  }
  function trackDaily() {                              // one value point per day for every favorite
    if (!PX.rows) return;
    var d = today(), dirty = false;
    FAV.forEach(function (f) {
      if (!(f.holdings || []).length) return;
      if (baseline(f)) dirty = true;
      if (addContributions(f)) dirty = true;
      var t = trackNow(f);
      if (t.cost && (!f.track.hist || f.track.hist[d] !== Math.round(t.value))) { f.track.hist = f.track.hist || {}; f.track.hist[d] = Math.round(t.value); dirty = true; }
      var keys = Object.keys(f.track.hist || {}).sort(); if (keys.length > 400) keys.slice(0, keys.length - 400).forEach(function (k) { delete f.track.hist[k]; });
    });
    if (dirty) saveFavs();
  }
  function sgnMoney(v) { return (v >= 0 ? "+" : "−") + usd(Math.abs(v)); }
  function trackHtml() {
    var f = P.fav && favById(P.fav);
    if (!f || !(f.holdings || []).length) return '<div id="ftrack"></div>';
    if (!PX.rows) return '<div id="ftrack" class="track"><p class="note">Loading live prices…</p></div>';
    var t = trackNow(f);
    if (!t.cost) return '<div id="ftrack" class="track"><p class="note">Tracking starts once these holdings have a live price.</p></div>';
    var gain = t.value - t.cost, gp = t.cost ? gain / t.cost : 0, hist = f.track.hist || {}, keys = Object.keys(hist).sort();
    var days = Math.max(0, Math.round((new Date(today()) - new Date(f.track.since)) / 864e5));
    var line = keys.length >= 2 ? sparkHtml(keys.map(function (k) { return hist[k]; })) :
      '<p class="note">Your daily line fills in as the days go by: one point for every day you open Bag Benders HQ.</p>';
    return '<div id="ftrack" class="track"><div class="tr-head"><span class="lbl">Live tracking · since ' + esc(f.track.since) + (days ? " · day " + (days + 1) : " · day 1") + "</span>" +
      '<span class="live-pill"><i></i>LIVE</span></div>' + (+f.monthly ? '<p class="note" style="margin:2px 0 6px">Adds ' + usd(+f.monthly) + " " + esc(freqOf(f.freq || "month")[2]) + " automatically · prices as of " + esc(String(PX.gen || "").replace("T", " ").slice(0, 16)) + "</p>" : '<p class="note" style="margin:2px 0 6px">Prices as of ' + esc(String(PX.gen || "").replace("T", " ").slice(0, 16)) + " · refreshed every 5 minutes while open</p>") +
      '<div class="tr-main"><div><span class="lbl">Worth now</span><b class="tr-val">' + usd(t.value) + "</b><small>you put in " + usd(t.cost) +
      ((f.track.adds || []).length ? " (" + f.track.adds.length + " contribution" + (f.track.adds.length > 1 ? "s" : "") + " added)" : "") + "</small></div>" +
      '<div class="tr-today ' + (t.day >= 0 ? "up" : "down") + '"><span class="lbl">Today</span><b>' + sgnMoney(t.day) + "</b><small>" + sgn(t.dayPct * 100, 2) + "</small></div></div>" +
      '<div class="tr-since ' + (gain >= 0 ? "up" : "down") + '">' + (gain >= 0 ? "▲ " : "▼ ") + sgnMoney(gain) + " (" + sgn(gp * 100, 2) + ") since you saved it</div>" + line +
      '<ol class="tr-rows">' + t.rows.sort(function (a, b) { return b.v - a.v; }).map(function (r) {
        return '<li><b class="sym">' + esc(r.h.sym) + '</b><span class="trv">' + usd(r.v) + '</span><span class="' + (r.day == null ? "" : r.day >= 0 ? "up" : "down") + '">' +
          (r.day == null ? "–" : sgn(r.day * 100, 2)) + '</span><span class="' + (r.tot >= 0 ? "up" : "down") + '">' + sgn(r.tot * 100, 1) + "</span></li>";
      }).join("") + '</ol><p class="note tr-note">Today = each holding\'s move on the day (coins: last 24 h). Since saved = from the price when you saved or added it. Practice money only.</p></div>';
  }
  function refreshFavBadges() {
    document.querySelectorAll("[data-fbadge]").forEach(function (el) {
      var f = favById(el.dataset.fbadge); if (!f || !f.track) return;
      var t = trackNow(f); if (!t.cost) return;
      el.className = "fbadge " + (t.day >= 0 ? "up" : "down"); el.textContent = sgn(t.dayPct * 100, 2); el.title = "Today";
    });
  }
  function favsHtml() {
    var cur = P.fav && favById(P.fav);
    var naming = S.fname != null ? '<div class="fname"><label class="sbox"><input id="fnamein" type="text" maxlength="40" autocomplete="off" ' +
        'placeholder="Name this portfolio, e.g. Retirement, Tech bets" value="' + esc(S.fname) + '" aria-label="Portfolio name"></label>' +
        '<button type="button" class="fbtn primary" data-fnameok="1">Save</button><button type="button" class="fbtn" data-fnamecancel="1">Cancel</button></div>' : "";
    var head = '<div class="fhead"><div class="fnow"><span>' + (cur ? "Editing favorite" : "Not saved yet") + "</span><b>" + esc(cur ? cur.name : "New portfolio") + "</b>" +
      (cur ? "<small>Changes save automatically</small>" : "") + '</div><div class="factions">' +
      (cur ? '<button type="button" class="fbtn" data-fren="1">Rename</button><button type="button" class="fbtn" data-fnew="1">+ New</button>'
           : (P.holdings.length ? '<button type="button" class="fbtn primary" data-fsave="1">★ Save to favorites</button>' : "") +
             (P.holdings.length ? '<button type="button" class="fbtn" data-fnew="1">+ New</button>' : "")) + "</div></div>";
    var list = FAV.length ? '<ol class="flist">' + FAV.slice().sort(function (a, b) { return b.updated - a.updated; }).map(function (f) {
      var n = (f.holdings || []).length, tot = (f.holdings || []).reduce(function (t, h) { return t + (h.amt || 0); }, 0), on = f.id === P.fav;
      return '<li class="' + (on ? "on" : "") + '"><button type="button" class="fopen" data-fopen="' + esc(f.id) + '"><span class="fstar">★</span><span class="ft"><b>' + esc(f.name) +
        "</b><small>" + n + " holding" + (n === 1 ? "" : "s") + " · " + usd(tot) + ((f.holdings || []).length ? " · " + esc(f.holdings.slice(0, 4).map(function (h) { return h.sym; }).join(", ")) + (n > 4 ? "…" : "") : "") +
        "</small></span>" + '<span class="fbadge" data-fbadge="' + esc(f.id) + '"></span></button>' + '<button type="button" class="fdel' + (S.fdelArm === f.id ? " arm" : "") + '" data-fdel="' + esc(f.id) + '" aria-label="Delete ' + esc(f.name) + '">' +
        (S.fdelArm === f.id ? "Delete?" : "✕") + "</button></li>";
    }).join("") + "</ol>" : '<p class="note">Save a portfolio with ★ to keep it here. Tap one to open and edit it.</p>';
    return '<section class="favs"><h3 class="k">★ Favorites</h3>' + list + head + naming + (cur ? trackHtml() : "") + "</section>";
  }
  function recordFor(key) { var sh = SX.shards[shardOf(key)]; return sh ? sh[key] || null : undefined; }
  // 5-year price history (pulse/history.py -> data/p/<shard>.json, key "p:" + s:/c: key)
  var HX = { shards: {}, loading: {} };
  function histFor(key) { var sh = HX.shards[shardOf("p:" + key)]; return sh ? sh["p:" + key] || null : undefined; }
  function loadHist(keys, done) {
    var miss = {};
    keys.forEach(function (k) { var n = shardOf("p:" + k); if (!HX.shards[n]) miss[n] = 1; });
    Object.keys(miss).forEach(function (n) {
      if (HX.loading[n]) return;
      HX.loading[n] = 1;
      fetch("data/p/" + n + ".json?t=" + Math.floor(Date.now() / 3600000), { cache: "no-store" }).then(function (r) { if (!r.ok) throw 0; return r.json(); })
        .then(function (j) { HX.shards[n] = j; }).catch(function () { HX.shards[n] = {}; })
        .then(function () { delete HX.loading[n]; if (done) done(); });
    });
  }
  function needShards() {                              // load the detail shards the holdings need, then redraw once
    var miss = {};
    loadHist(P.holdings.map(function (h) { return h.key; }), function () { if (S.view === "portfolio") updatePortfolio(); });
    P.holdings.forEach(function (h) { var n = shardOf(h.key); if (!SX.shards[n]) miss[n] = 1; });
    Object.keys(miss).forEach(function (n) {
      if (SX.loadingShard && SX.loadingShard[n]) return;
      SX.loadingShard = SX.loadingShard || {}; SX.loadingShard[n] = 1;
      fetch("data/s/" + n + ".json?t=" + Math.floor(Date.now() / 600000), { cache: "no-store" }).then(function (r) { return r.json(); })
        .then(function (j) { SX.shards[n] = j; }).catch(function () { SX.shards[n] = {}; })
        .then(function () { delete SX.loadingShard[n]; if (S.view === "portfolio") updatePortfolio(true); });
    });
  }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  // the real 5-year record adjusts the estimate: volatility comes mostly from actual price swings (more so the longer
  // the record), and the past yearly return gets a small say in the outlook (past returns predict little on their own)
  function modelFor(key, r) {
    var m = modelBase(key, r), hs = histFor(key);
    if (!m || !hs || hs.vol == null) return m;
    m.hist = hs;
    var wv = hs.yrs >= 2 ? 0.75 : hs.yrs >= 1 ? 0.5 : 0.25;
    m.sigma = wv * hs.vol / 100 + (1 - wv) * m.sigma;
    var past = hs.r5 != null ? hs.r5 : hs.r3 != null ? hs.r3 : hs.yrs >= 1 ? hs.all : null;
    if (past != null) {
      var crypto = m.kind === "crypto", pr = clamp(past / 100, crypto ? -0.5 : -0.3, crypto ? 0.6 : 0.4);
      if (m.kind === "etf") {
        m.mu1 = clamp(0.5 * MKT + 0.5 * pr, -0.05, 0.16);
        m.why = m.why.filter(function (w) { return !/-year average/.test(w); });
      } else m.mu1 = clamp(0.85 * m.mu1 + 0.15 * pr, -0.3, 0.45);
      m.why.unshift("Past " + (hs.r5 != null ? "5 years" : hs.r3 != null ? "3 years" : hs.yrs + " years") + " " + sgn(past, 1) + "/yr" +
        (m.kind === "etf" ? ", blended with the long-run market" : " (counted at 15%)") + ", worst drop " + sgn(hs.mdd));
    } else m.why.unshift("Only " + hs.yrs + " year" + (hs.yrs === 1 ? "" : "s") + " of trading history");
    return m;
  }
  function modelBase(key, r) {                          // -> { mu1, sigma, kind, why[] } from forecasts and size alone
    var why = [];
    if (!r) return null;
    if (key[0] === "c") {
      var base = r.rank && r.rank <= 2 ? 0.12 : r.rank && r.rank <= 20 ? 0.08 : 0.02;
      var mom = r.r365 != null ? clamp(r.r365 / 100 * 0.08, -0.04, 0.06) : 0;
      why.push(r.rank && r.rank <= 20 ? "Large coin (#" + r.rank + "): base rate " + Math.round(base * 100) + "%/yr" : "Smaller coin: most fade over a few years, base rate " + Math.round(base * 100) + "%/yr");
      if (r.r365 != null) why.push("Past year " + sgn(r.r365) + " (small momentum tilt)");
      return { mu1: base + mom, sigma: r.rank && r.rank <= 2 ? 0.6 : r.rank && r.rank <= 20 ? 0.8 : 1.0, kind: "crypto", fade: 0.85, why: why };
    }
    if (r.etf) {
      var hist = r.r5 != null ? r.r5 : r.r3;
      var mu = hist != null ? clamp(0.5 * MKT + 0.5 * hist / 100, -0.05, 0.16) : MKT;
      if (hist != null) why.push((r.r5 != null ? "5" : "3") + "-year average " + sgn(hist, 1) + "/yr, blended with the long-run market");
      if (r.yield) why.push("Pays about " + r.yield.toFixed(1) + "% a year in dividends (included)");
      var es = /Large|Total|S&P|Blend|Value/i.test(r.category || "") ? 0.16 : 0.22;
      return { mu1: mu, sigma: hist != null && hist > 15 ? Math.max(es, 0.22) : es, kind: "etf", fade: 1, why: why };
    }
    var cap = r.mcap || 0, sigma = cap >= 2e11 ? 0.30 : cap >= 1e10 ? 0.35 : cap >= 2e9 ? 0.45 : 0.6;
    if (r.price && r.t_high && r.t_low) sigma += clamp(((r.t_high - r.t_low) / r.price - 0.4) * 0.15, 0, 0.15);   // wide target range: a bit jumpier
    if (!r.t_mean || !r.price) {
      why.push("No analyst coverage: assumes a bit under the market's long-run return");
      return { mu1: MKT - 0.01, sigma: Math.max(sigma, 0.5), kind: "stock", fade: 0.6, why: why };
    }
    var a = clamp((r.t_mean / r.price - 1) * 0.5, -0.4, 0.4);
    var g = r.y0_eps > 0 && r.y1_eps > 0 ? r.y1_eps / r.y0_eps - 1 : r.fwd != null ? r.fwd / 100 : 0;
    g = clamp(g, -0.3, 0.5);
    var tilt = clamp((r.revs || 0) / 100 * 0.1, -0.02, 0.02) + clamp(((r.score || 50) - 50) / 50 * 0.02, -0.02, 0.02);
    var mu1 = clamp(0.5 * MKT + 0.3 * (MKT + a) + 0.2 * (MKT + 0.35 * g) + tilt, -0.25, 0.45);
    why.push("Analysts' average target " + sgn((r.t_mean / r.price - 1) * 100) + " (" + (r.analysts || "some") + " analysts; counted at half)");
    why.push((r.y0_eps > 0 && r.y1_eps > 0 ? "Earnings growth next year " : "Revenue growth next year ") + sgn(g * 100));
    if (r.revs) why.push("Analysts' estimates " + (r.revs > 0 ? "rising " : "falling ") + sgn(r.revs, 1) + " in 90 days");
    why.push("Bag Benders HQ signal " + Math.round(r.score || 0) + "/100 (news, deals, momentum)");
    return { mu1: mu1, sigma: sigma, kind: "stock", fade: 0.6, why: why };
  }
  function muAt(m, year) { return MKT + (m.mu1 - MKT) * Math.pow(m.fade, year); }   // year 0 = the coming year
  function corr(a, b) {                                // real monthly correlation (2+ shared years) blended with a simple model
    var c = { stock: 0.65, etf: 0.9, crypto: 0.5 };
    var f = c[a.kind] * c[b.kind] + (a.kind === "crypto" && b.kind === "crypto" ? 0.45 : 0);
    var real = a.hist && b.hist ? realCorr(a.hist, b.hist) : null;
    return real == null ? f : clamp(0.7 * real + 0.3 * f, -0.5, 0.98);
  }
  function monthIdx(ym) { var p = ym.split("-"); return +p[0] * 12 + (+p[1] - 1); }
  function monthlyReturns(h) {                         // {monthIndex: log return}
    var out = {}, s0 = monthIdx(h.s);
    for (var i = 1; i < h.m.length; i++) if (h.m[i - 1] > 0 && h.m[i] > 0) out[s0 + i] = Math.log(h.m[i] / h.m[i - 1]);
    return out;
  }
  function realCorr(ha, hb) {
    var ra = ha._r || (ha._r = monthlyReturns(ha)), rb = hb._r || (hb._r = monthlyReturns(hb)), xs = [], ys = [];
    Object.keys(ra).forEach(function (k) { if (rb[k] != null) { xs.push(ra[k]); ys.push(rb[k]); } });
    if (xs.length < 24) return null;
    var mx = xs.reduce(function (s, v) { return s + v; }, 0) / xs.length, my = ys.reduce(function (s, v) { return s + v; }, 0) / ys.length;
    var sxy = 0, sxx = 0, syy = 0;
    for (var i = 0; i < xs.length; i++) { sxy += (xs[i] - mx) * (ys[i] - my); sxx += (xs[i] - mx) * (xs[i] - mx); syy += (ys[i] - my) * (ys[i] - my); }
    return sxx > 0 && syy > 0 ? sxy / Math.sqrt(sxx * syy) : null;
  }
  // what this exact mix would have done over the months every holding has traded (rebalanced monthly)
  function backtest(rows) {
    var hs = rows.map(function (x) { return x.m.hist; });
    if (hs.some(function (h) { return !h || !h.m || h.m.length < 13; })) return null;
    var from = Math.max.apply(null, hs.map(function (h) { return monthIdx(h.s); }));
    var to = Math.min.apply(null, hs.map(function (h) { return monthIdx(h.e); }));
    if (to - from < 12) return null;
    var v = 1, peak = 1, mdd = 0, series = [1];
    for (var k = from + 1; k <= to; k++) {
      var g = 0;
      rows.forEach(function (x) { var h = x.m.hist, i = k - monthIdx(h.s); g += x.w * (h.m[i] / h.m[i - 1]); });
      v *= g; series.push(v); peak = Math.max(peak, v); mdd = Math.min(mdd, v / peak - 1);
    }
    var yrs = (to - from) / 12, yy = Math.floor(from / 12), mm = from % 12 + 1;
    return { cagr: Math.pow(v, 1 / yrs) - 1, total: v - 1, mdd: mdd, yrs: yrs, from: (mm < 10 ? "0" : "") + mm + "/" + yy, series: series };
  }
  function sparkHtml(series) {
    var W = 300, H = 60, mn = Math.min.apply(null, series), mx = Math.max.apply(null, series), n = series.length - 1;
    var d = series.map(function (v, i) { return (i ? "L" : "M") + (W * i / n).toFixed(1) + " " + (H - 4 - (H - 8) * (v - mn) / ((mx - mn) || 1)).toFixed(1); }).join(" ");
    return '<svg class="spark" viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="none" aria-hidden="true"><path d="' + d + '" class="' +
      (series[n] >= series[0] ? "sp-up" : "sp-down") + '" vector-effect="non-scaling-stroke"/></svg>';
  }
  function simulate(rows, years, start, monthly) {
    var total = rows.reduce(function (s, x) { return s + x.amt; }, 0);
    rows.forEach(function (x) { x.w = x.amt / total; });
    var varP = 0;
    rows.forEach(function (a) { rows.forEach(function (b) { varP += a.w * b.w * a.m.sigma * b.m.sigma * (a === b ? 1 : corr(a.m, b.m)); }); });
    var sig = Math.sqrt(varP), mus = [];
    for (var y = 0; y < years; y++) mus.push(rows.reduce(function (s, x) { return s + x.w * muAt(x.m, y); }, 0));
    var seed = 12345, rnd = function () { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; };
    var gauss = function () { var u = 1 - rnd(), v = rnd(); return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v); };
    var N = 2000, ends = [], paths = [];
    for (var y2 = 0; y2 <= years; y2++) paths.push([]);
    for (var i = 0; i < N; i++) {
      var v = start;
      paths[0].push(v);
      for (var yr = 0; yr < years; yr++) {
        var drift = (Math.log(1 + mus[yr]) - sig * sig / 2) / 12, sd = sig / Math.sqrt(12);
        for (var mo = 0; mo < 12; mo++) v = v * Math.exp(drift + sd * gauss()) + monthly;
        paths[yr + 1].push(v);
      }
    }
    var q = function (arr, p) { var s = arr.slice().sort(function (a, b) { return a - b; }); return s[Math.floor(p * (s.length - 1))]; };
    var out = paths.map(function (arr, y) {
      return { y: y, lo: q(arr, 0.1), mid: q(arr, 0.5), hi: q(arr, 0.9), put: start + monthly * 12 * y };
    });
    var avg = mus.reduce(function (s, m) { return s + m; }, 0) / years;
    return { pts: out, avg: avg, sigma: sig, typical: Math.exp(mus.reduce(function (s, m) { return s + Math.log(1 + m) - sig * sig / 2; }, 0) / years) - 1 };
  }
  function usd(v) { return "$" + Math.round(v).toLocaleString(); }
  function usdShort(v) { var a = Math.abs(v); return a >= 1e6 ? "$" + (v / 1e6).toFixed(a >= 1e7 ? 0 : 1) + "M" : a >= 1e3 ? "$" + (v / 1e3).toFixed(a >= 1e4 ? 0 : 1) + "k" : "$" + Math.round(v); }
  function chartHtml(pts) {
    var mainW = (app.querySelector("main") || {}).clientWidth || 360;   // draw at the real width so labels stay readable
    var W = Math.round(clamp(mainW - 50, 280, 720)), H = Math.round(clamp(W * 0.55, 200, 300)), L = 50, R = 14, T = 12, B = 26, n = pts.length - 1;
    S.pgeo = { W: W, L: L, R: R };
    var max = Math.max.apply(null, pts.map(function (p) { return p.hi; })) * 1.05, step = Math.pow(10, Math.floor(Math.log10(max / 4)));
    step = [1, 2, 2.5, 5, 10].map(function (m) { return m * step; }).filter(function (s) { return max / s <= 5; })[0] || step * 10;
    var top = Math.ceil(max / step) * step, x = function (i) { return L + (W - L - R) * i / n; }, y = function (v) { return T + (H - T - B) * (1 - v / top); };
    var grid = "", ax = "";
    for (var g = 0; g <= top + 1e-9; g += step) grid += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + y(g) + '" y2="' + y(g) + '"/><text x="' + (L - 8) + '" y="' + (y(g) + 4) + '" text-anchor="end">' + usdShort(g) + "</text>";
    pts.forEach(function (p, i) { ax += '<text x="' + x(i) + '" y="' + (H - 8) + '" text-anchor="middle">' + (i === 0 ? "Now" : i + "y") + "</text>"; });
    var line = function (k) { return pts.map(function (p, i) { return (i ? "L" : "M") + x(i).toFixed(1) + " " + y(p[k]).toFixed(1); }).join(" "); };
    var band = line("hi") + " " + pts.slice().reverse().map(function (p, j) { return "L" + x(n - j).toFixed(1) + " " + y(p.lo).toFixed(1); }).join(" ") + " Z";
    var last = pts[n];
    return '<div class="pchart"><svg viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="Projected portfolio value over ' + n + ' years">' +
      '<g class="pc-grid">' + grid + "</g><g class=\"pc-ax\">" + ax + "</g>" +
      '<path class="pc-band" d="' + band + '"/><path class="pc-put" d="' + line("put") + '"/><path class="pc-mid" d="' + line("mid") + '"/>' +
      '<circle class="pc-dot" cx="' + x(n) + '" cy="' + y(last.mid) + '" r="4.5"/>' +
      '<line class="pc-cross" x1="0" x2="0" y1="' + T + '" y2="' + (H - B) + '" style="display:none"/></svg>' +
      '<div class="pc-tip" hidden></div>' +
      '<div class="pc-legend"><span><i class="k-mid"></i>Typical (median)</span><span><i class="k-band"></i>Bad to good case (1 in 10 each way)</span>' +
      '<span><i class="k-put"></i>Money you put in</span></div></div>';
  }
  function portfolioResultsHtml() {
    var rows = [], missing = [], loading = false;
    P.holdings.forEach(function (h) {
      var r = recordFor(h.key);
      if (r === undefined || histFor(h.key) === undefined) { loading = true; return; }
      var m = modelFor(h.key, r);
      if (!m) { missing.push(h.sym); return; }
      if (h.amt > 0) rows.push({ h: h, r: r, m: m, amt: h.amt });
    });
    if (!P.holdings.length) return '<p class="empty">Add a few stocks, ETFs or coins above to see the estimate.</p>';
    if (loading) return '<p class="note">Loading the data for your holdings…</p>';
    if (!rows.length) return '<p class="empty">Give each holding a dollar amount to see the estimate.</p>';
    var start = rows.reduce(function (s, x) { return s + x.amt; }, 0), sim = simulate(rows, P.years, start, perMonth()), end = sim.pts[P.years];
    S.pchart = sim.pts;
    var crypto = rows.filter(function (x) { return x.m.kind === "crypto"; }).reduce(function (s, x) { return s + x.w; }, 0);
    var biggest = rows.slice().sort(function (a, b) { return b.w - a.w; })[0];
    var warns = [];
    if (rows.length < 5 && !rows.some(function (x) { return x.m.kind === "etf"; })) warns.push("Only " + rows.length + " holding" + (rows.length > 1 ? "s" : "") + ": one bad stock can swing the whole portfolio.");
    if (biggest.w > 0.4 && rows.length > 1) warns.push(biggest.h.sym + " is " + Math.round(biggest.w * 100) + "% of the portfolio.");
    if (crypto > 0.25) warns.push(Math.round(crypto * 100) + "% crypto: expect very large swings both ways.");
    if (missing.length) warns.push("No data yet for " + missing.join(", ") + "; left out.");
    var bt = backtest(rows);
    var past = bt ? '<div class="ptile past"><span>This mix over the past ' + (bt.yrs >= 4.9 ? "5 years" : bt.yrs.toFixed(1) + " years (since " + bt.from + ")") + "</span>" +
      '<div class="past-row"><div><b class="' + (bt.cagr >= 0 ? "up" : "down") + '">' + sgn(bt.cagr * 100, 1) + "</b><small>a year (real prices)</small></div>" +
      '<div><b class="down">' + sgn(bt.mdd * 100) + "</b><small>worst drop along the way</small></div>" +
      "<div><b>" + usd(start * (1 + bt.total)) + "</b><small>what " + usd(start) + " became</small></div></div>" + sparkHtml(bt.series) + "</div>"
      : '<p class="note">Past performance shows once every holding has at least a year of price history.</p>';
    var tiles = '<div class="ptiles">' +
      '<div class="ptile hero"><span>Estimated average yearly gain</span><b class="' + (sim.avg >= 0 ? "up" : "down") + '">' + sgn(sim.avg * 100, 1) + "</b>" +
        "<small>The typical (median) path grows about " + sgn(sim.typical * 100, 1) + " a year: ups and downs eat into the average.</small></div>" +
      '<div class="ptile"><span>Typical value in ' + P.years + " year" + (P.years > 1 ? "s" : "") + "</span><b>" + usd(end.mid) + "</b><small>you put in " + usd(end.put) + "</small></div>" +
      '<div class="ptile"><span>Bad case · good case</span><b class="range">' + usdShort(end.lo) + " – " + usdShort(end.hi) + "</b><small>1 in 10 outcomes land below / above</small></div>" +
      '<div class="ptile"><span>Expected swings</span><b>±' + Math.round(sim.sigma * 100) + "%</b><small>in a normal year (volatility)</small></div></div>";
    var table = '<div class="ytable-wrap"><table class="ytable"><thead><tr><th>Year</th><th>Bad case</th><th>Typical</th><th>Good case</th><th>Put in</th></tr></thead><tbody>' +
      sim.pts.slice(1).map(function (p) { return "<tr><td>" + (new Date().getFullYear() + p.y) + "</td><td>" + usd(p.lo) + "</td><td><b>" + usd(p.mid) + "</b></td><td>" + usd(p.hi) + "</td><td>" + usd(p.put) + "</td></tr>"; }).join("") +
      "</tbody></table></div>";
    var hold = '<ol class="pwhy">' + rows.slice().sort(function (a, b) { return b.w - a.w; }).map(function (x) {
      var mu = muAt(x.m, 0);
      return '<li><div class="pwhy-h"><b class="sym">' + esc(x.h.sym) + "</b><span class=\"sn\">" + esc(x.h.name) + "</span>" +
        '<span class="pw">' + Math.round(x.w * 100) + "%</span><span class=\"pmu " + (mu >= 0 ? "up" : "down") + '">' + sgn(mu * 100, 1) + "/yr</span></div>" +
        '<p class="note">' + x.m.why.map(esc).join(" · ") + " · expected swings ±" + Math.round(x.m.sigma * 100) + "% a year" + (x.m.hist ? " (mostly from real prices)" : "") + "</p></li>";
    }).join("") + "</ol>";
    return tiles + past + (warns.length ? '<ul class="pwarn">' + warns.map(function (w) { return "<li>" + esc(w) + "</li>"; }).join("") + "</ul>" : "") +
      chartHtml(sim.pts) + table +
      '<h3 class="k">Why each holding is expected to do what it does</h3>' + hold +
      '<p class="banner">A simulation, not a prediction or advice. It uses 5 years of real prices plus today\'s analyst targets, growth estimates and news signals, ' +
      "which change every day and are often wrong; real results can land outside the range. Before taxes, fees and inflation.</p>";
  }
  function viewPortfolio() {
    needShards(); loadSearch();
    if (FAV.length) { loadPrices(); trackDaily(); setTimeout(refreshFavBadges, 0); }
    var q = S.pfq || "";
    var holdings = P.holdings.length ? '<ol class="pholds">' + P.holdings.map(function (h, i) {
      return '<li><div class="ph-t"><b class="sym">' + esc(h.sym) + "</b><span class=\"sn\">" + esc(h.name) + "</span></div>" +
        '<label class="pamt"><span>$</span><input id="pamt-' + i + '" data-pamt="' + i + '" type="number" inputmode="decimal" min="0" step="100" value="' + (h.amt || "") +
        '" aria-label="Dollars in ' + esc(h.sym) + '"></label><button type="button" class="pdel" data-pdel="' + i + '" aria-label="Remove ' + esc(h.sym) + '">✕</button></li>';
    }).join("") + "</ol>" : "";
    return '<div><h2 class="v">Portfolio</h2><p class="lede">Build a practice portfolio and see an estimated yearly gain and where it could be in 1 to 10 years, ' +
      "from analyst targets, growth estimates and Bag Benders HQ's news signals. Nothing is bought; it's saved on this device.</p></div>" +
      favsHtml() + '<section class="pbuild"><div class="search"><label class="sbox">' + ICONS.search +
      '<input id="pfind" type="search" autocomplete="off" spellcheck="false" placeholder="Add a stock, ETF or coin: VOO, NVDA, Bitcoin…" value="' + esc(q) + '" aria-label="Add a holding"></label>' +
      '<div id="pfres">' + portfolioMatchesHtml() + "</div></div>" + holdings +
      '<div class="psettings"><label class="pamt wide"><span>Add $</span><input id="pmonthly" type="number" inputmode="decimal" min="0" step="10" value="' + (P.monthly || "") + '" placeholder="0">' +
      '<button type="button" class="pfreq" data-pfreq="1" aria-haspopup="listbox">' + esc(freqOf(P.freq)[2]) + ' <span aria-hidden="true">▾</span></button></label>' +
      (S.pfreqOpen ? freqWheelHtml() : "") +
      '<div class="seg" role="group" aria-label="Years">' + [1, 3, 4, 5, 10].map(function (y) {
        return '<button type="button" data-pyears="' + y + '" aria-pressed="' + (P.years === y) + '">' + y + (y === 1 ? " yr" : " yrs") + "</button>"; }).join("") + "</div>" +
      (P.holdings.length ? '<button type="button" class="back' + (S.pclearArm ? " arm" : "") + '" data-pclear="1">' + (S.pclearArm ? "Tap again to clear" : "Clear all") + "</button>" : "") +
      "</div></section>" +
      '<section class="presults" id="portres">' + portfolioResultsHtml() + "</section>";
  }
  function portfolioMatchesHtml(qq) {
    var q = (qq != null ? qq : S.pfq || "").trim();
    if (!q) return "";
    if (!SX.idx) return '<p class="note">Loading the search list…</p>';
    var m = searchMatches(q).slice(0, 8);
    if (!m.length) return '<p class="empty">No match for "' + esc(q) + '".</p>';
    return '<ol class="sres">' + m.map(function (x) {
      var key = (x.kind === "coin" ? "c:" : "s:") + x.id;
      return '<li><button type="button" data-padd="' + esc(key) + '" data-psym="' + esc(x.sym) + '" data-pname="' + esc(x.name) + '"><b class="sym">' + esc(x.sym) +
        '</b><span class="sn">' + esc(x.name) + '</span><span class="sk">' + esc(x.tag) + "</span><span class=\"padd\">+ Add</span></button></li>";
    }).join("") + "</ol>";
  }
  function pwCenter() { var t = document.getElementById("pwTrack"); if (!t) return; var i = FREQS.map(function (x) { return x[0]; }).indexOf(P.freq); t.scrollTop = Math.max(0, i) * 50; }
  var pwTimer = null;                                  // the wheel picks whatever stops in the middle
  app.addEventListener("scroll", function (e) {
    if (!e.target || e.target.id !== "pwTrack") return;
    clearTimeout(pwTimer); var t = e.target;
    pwTimer = setTimeout(function () {
      var i = Math.max(0, Math.min(FREQS.length - 1, Math.round(t.scrollTop / 50))), k = FREQS[i][0];
      if (k === P.freq) return;
      P.freq = k; savePortfolio();
      t.querySelectorAll(".pw-item").forEach(function (b) { var on = b.dataset.pfset === k; b.classList.toggle("on", on); b.setAttribute("aria-selected", String(on)); });
      var fb = app.querySelector(".pfreq"); if (fb) fb.firstChild.nodeValue = freqOf(k)[2] + " ";
      var el = document.getElementById("portres"); if (el) el.innerHTML = portfolioResultsHtml();
    }, 140);
  }, true);
  function freqWheelHtml() {                          // a vertical scroll wheel: day, week, 2 weeks, month
    return '<div class="pwheel" role="listbox" aria-label="How often you add money"><div class="pw-track" id="pwTrack">' +
      '<div class="pw-pad"></div>' + FREQS.map(function (x) { return '<button type="button" role="option" class="pw-item' + (P.freq === x[0] ? " on" : "") + '" data-pfset="' + x[0] + '" aria-selected="' + (P.freq === x[0]) + '">' + x[2] + "</button>"; }).join("") +
      '<div class="pw-pad"></div></div><div class="pw-lens" aria-hidden="true"></div><button type="button" class="pw-done" data-pfreq="0">Done</button></div>';
  }
  function updatePortfolio(all) {                      // redraw only the results (keeps the keyboard up while typing)
    if (all) needShards();
    var el = document.getElementById("portres"); if (el) el.innerHTML = portfolioResultsHtml();
    var fr = document.getElementById("pfres"); if (fr) fr.innerHTML = portfolioMatchesHtml();
  }
  app.addEventListener("input", function (e) {
    var t = e.target;
    if (t.id === "pfind") { S.pfq = t.value; loadSearch(); var fr = document.getElementById("pfres"); if (fr) fr.innerHTML = portfolioMatchesHtml(); return; }
    if (t.dataset.pamt != null) { var h = P.holdings[+t.dataset.pamt]; if (h) { h.amt = Math.max(0, +t.value || 0); savePortfolio(); updatePortfolio(); } return; }
    if (t.id === "pmonthly") { P.monthly = Math.max(0, +t.value || 0); savePortfolio(); updatePortfolio(); }
  });
  function saveFavName() {
    var name = (S.fname || "").trim() || "My portfolio", cur = P.fav && favById(P.fav);
    if (cur) cur.name = name;
    else {
      var id = "f" + Date.now().toString(36);
      FAV.push({ id: id, name: name, holdings: [], monthly: 0, freq: "month", years: 5, updated: Date.now(), track: { since: today(), base: {}, hist: {} } });
      P.fav = id;
    }
    S.fname = null; saveFavs(); savePortfolio(); loadPrices(); trackDaily(); render();
  }
  app.addEventListener("input", function (e) { if (e.target.id === "fnamein") S.fname = e.target.value; });
  app.addEventListener("keydown", function (e) {
    if (e.target.id === "fnamein" && e.key === "Enter") { e.preventDefault(); S.fname = e.target.value; saveFavName(); }
    if (e.target.id === "fnamein" && e.key === "Escape") { S.fname = null; render(); }
  });
  app.addEventListener("pointermove", function (e) {   // chart hover: crosshair + values for the nearest year
    var c = e.target.closest && e.target.closest(".pchart");
    if (!c || !S.pchart) {                             // pointer left the chart: hide the crosshair
      var oc = app.querySelector(".pchart"); if (!oc) return;
      var ocr = oc.querySelector(".pc-cross"), otip = oc.querySelector(".pc-tip"); if (ocr) ocr.style.display = "none"; if (otip) otip.hidden = true;
      return;
    }
    var svg = c.querySelector("svg"), b = svg.getBoundingClientRect(), n = S.pchart.length - 1;
    var G = S.pgeo, span = G.W - G.L - G.R;
    var fx = (e.clientX - b.left) / b.width * G.W, i = Math.round(clamp((fx - G.L) / span * n, 0, n)), p = S.pchart[i];
    var cx = G.L + span * i / n, cr = svg.querySelector(".pc-cross"), tip = c.querySelector(".pc-tip");
    cr.setAttribute("x1", cx); cr.setAttribute("x2", cx); cr.style.display = "";
    tip.hidden = false;
    tip.innerHTML = "<b>" + (i === 0 ? "Now" : "In " + i + " year" + (i > 1 ? "s" : "")) + "</b><span>Good case " + usd(p.hi) + "</span><span>Typical <b>" + usd(p.mid) +
      "</b></span><span>Bad case " + usd(p.lo) + "</span><span>Put in " + usd(p.put) + "</span>";
    var left = cx / G.W * b.width;
    tip.style.left = Math.min(Math.max(left - 80, 0), b.width - 170) + "px";
  });

  // ---------- Practice: Setup Rush, a candlestick game on real market data. The site refuses to load inside other
  // pages (X-Frame-Options: SAMEORIGIN), so this tab launches it in its own tab instead of framing it.
  var PRACTICE_URL = "https://setuprush.com/";
  // Phantom's "browse" deeplink (docs.phantom.com/phantom-deeplinks/other-methods/browse) opens the game inside Phantom's
  // own browser, where the wallet is already connected: no bouncing between apps to approve the connection
  // iPhone home-screen apps open links in a small in-app browser window with toolbars, which squeezes the game.
  // "x-safari-https://" (iOS 17+) opens the full Safari app instead, where Setup Rush fits the screen as designed.
  var IOS_APP = /iP(hone|ad|od)/.test(navigator.userAgent) && (navigator.standalone || (window.matchMedia && matchMedia("(display-mode: standalone)").matches));
  var PLAY_URL = IOS_APP ? PRACTICE_URL.replace(/^https:\/\//, "x-safari-https://") : PRACTICE_URL;
  var PHANTOM_URL = "https://phantom.com/ul/browse/" + encodeURIComponent(PRACTICE_URL) + "?ref=" + encodeURIComponent("https://teapoop0001.github.io/market-pulse/");
  function viewPractice() {                           // Practice = Moneyline (folder still wickline/): our trading game, in its launch-screen colors
    if (!S.wkWarm && navigator.onLine !== false) {     // warm Wickline in the background so Play opens at once
      S.wkWarm = 1; setTimeout(function () { fetch("wickline/", { credentials: "same-origin" }).catch(function () {}); }, 1200);
    }
    setTimeout(wkBgStart, 0);                         // the live chart behind the hero (same as Moneyline's home screen)
    var rots = [-7, 5, -4, 6, -5, 4, -6, 5, -3];
    var modes = [["Sprint", "two-minute long-only race"], ["Pro Desk", "long and short with leverage"], ["Options Desk", "buy calls and puts: day, swing, LEAP"],
                 ["Swing Desk", "futures swings on the daily chart"], ["Personal Account", "your own $10,000 account"], ["Lessons", "ICT, options and more, with drills"]];
    return '<section class="wkhero"><canvas class="wk-bg" aria-hidden="true"></canvas>' +
      '<h2 class="wk-name" aria-label="Moneyline">' + "Moneyline".split("").map(function (ch, i) { return '<span style="--k:' + i + ";--rot:" + rots[i] + 'deg"><i style="--k:' + i + '">' + ch + "</i></span>"; }).join("") + "</h2>" +
      '<p class="wk-tag">Practice trading on real market data. No money at risk.</p>' +
      '<a class="wk-play" href="wickline/"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z" fill="currentColor"/></svg>Play</a>' +
      '<ul class="wk-modes">' + modes.map(function (m) { return "<li><b>" + m[0] + "</b><span>" + m[1] + "</span></li>"; }).join("") + "</ul></section>";
  }
  // ---------- Practice hero background: candles form tick by tick like a real chart (random walk with momentum), looping
  var WKB = { bars: [], cur: null, tick: 0, px: 100, drift: 0, vol: 0.55, raf: 0, last: 0 };
  function wkStep() {
    var u = 0, v = 0; while (!u) u = Math.random(); while (!v) v = Math.random();
    var n = Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
    if (Math.random() < 0.035) WKB.drift = (Math.random() - 0.5) * 0.7;
    WKB.drift *= 0.985; WKB.vol = Math.max(0.25, Math.min(1.4, WKB.vol * (0.97 + Math.random() * 0.06) + (Math.random() < 0.02 ? 0.5 : 0)));
    WKB.px += WKB.drift + n * WKB.vol + (100 - WKB.px) * 0.004; return WKB.px;
  }
  function wkNewBar(max) { var o = WKB.cur ? WKB.cur.c : WKB.px; WKB.cur = { o: o, h: o, l: o, c: o }; WKB.bars.push(WKB.cur); if (WKB.bars.length > max) WKB.bars.splice(0, WKB.bars.length - max); WKB.tick = 0; }
  function wkBgDraw(cv) {
    var b = cv.getBoundingClientRect(), dpr = Math.min(2, window.devicePixelRatio || 1), W = b.width, H = b.height, CW = 12;
    if (!W || !H) return;
    if (cv.width !== Math.round(W * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    var x2 = cv.getContext("2d"); x2.setTransform(dpr, 0, 0, dpr, 0, 0); x2.clearRect(0, 0, W, H);
    var max = Math.ceil(W / CW) + 2;
    if (!WKB.bars.length) for (var i = 0; i < max - 4; i++) { wkNewBar(max); for (var k = 0; k < 9; k++) { var p = wkStep(); WKB.cur.c = p; WKB.cur.h = Math.max(WKB.cur.h, p); WKB.cur.l = Math.min(WKB.cur.l, p); } }
    var hi = -Infinity, lo = Infinity; WKB.bars.forEach(function (q) { hi = Math.max(hi, q.h); lo = Math.min(lo, q.l); });
    var pad = (hi - lo) * 0.18 + 1; hi += pad; lo -= pad;
    var Y = function (v) { return H * 0.08 + (hi - v) / (hi - lo) * H * 0.84; }, x0 = W - WKB.bars.length * CW - CW * 2;
    WKB.bars.forEach(function (q, i) {
      var x = Math.round(x0 + i * CW + CW / 2), col = q.c >= q.o ? "#34e0a2" : "#ff5d7c", y0 = Y(Math.max(q.o, q.c)), y1 = Y(Math.min(q.o, q.c));
      x2.fillStyle = col; x2.fillRect(x - 0.5, Y(q.h), 1, Math.max(1, Y(q.l) - Y(q.h))); x2.fillRect(x - 3.5, y0, 7, Math.max(1.5, y1 - y0));
    });
  }
  function wkBgStart() {
    if (WKB.raf) return;
    var still = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
    (function frame() {
      WKB.raf = 0;
      var cv = S.view === "practice" && document.querySelector(".wk-bg"); if (!cv || document.hidden) return;
      wkWatch(cv);
      if (WKB.off) return;                                // scrolled out of view: the observer restarts it
      if (!WKB.bars.length) wkBgDraw(cv);                 // first time: fill the chart with history before the first tick
      if (!still) {
        var max = Math.ceil(cv.getBoundingClientRect().width / 12) + 2;
        if (!WKB.cur || WKB.tick >= 9) wkNewBar(max);
        var p = wkStep(); WKB.cur.c = p; WKB.cur.h = Math.max(WKB.cur.h, p); WKB.cur.l = Math.min(WKB.cur.l, p); WKB.tick++;
      }
      requestAnimationFrame(function () { wkBgDraw(cv); });   // draw in step with the screen, once per new tick
      if (!still) WKB.raf = setTimeout(frame, 95);
    })();
  }
  function wkWatch(cv) {                                 // pause the hero's chart and title animations while it's off screen
    if (!window.IntersectionObserver || cv === WKB.cv) return;
    if (WKB.io) WKB.io.disconnect();
    WKB.cv = cv; WKB.off = false;
    var hero = cv.closest(".wkhero") || cv;
    WKB.io = new IntersectionObserver(function (es) {
      var vis = es[0] && es[0].isIntersecting; WKB.off = !vis; hero.classList.toggle("wk-off", !vis);
      if (vis && !WKB.raf) wkBgStart();
    });
    WKB.io.observe(hero);
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden && S.view === "practice") wkBgStart(); });
  // ---------- asset sheet: tap a stock or coin anywhere in Markets or the Crypto table for its value and liquidity stats
  function assetKey(sym, kind, name) {                  // symbol -> the app's s:/c: key (null for futures and indexes)
    if (!SX.idx || !sym) return null;
    if (/-USD$/.test(sym) || kind === "c") {
      var tk = sym.replace(/\d*-USD$/, ""), best = null, nm = (name || "").toLowerCase();
      SX.idx.coins.forEach(function (r) {
        if (r[1] !== tk) return;
        if (kind === "c" && nm && r[2].toLowerCase() === nm) { best = r; return; }                 // same ticker, this exact coin
        if (!best || (best[2].toLowerCase() !== nm && (r[6] || 1e9) < (best[6] || 1e9))) best = r;
      });
      return best ? "c:" + best[0] : null;
    }
    return SX.idx.stocks.some(function (r) { return r[0] === sym; }) ? "s:" + sym : null;
  }
  function openSheet(info) {
    S.sheet = info;
    loadSearch();
    render();
  }
  function sheetRecord() {
    var sh = S.sheet;
    if (!sh) return null;
    if (!sh.key && SX.idx) sh.key = assetKey(sh.sym, sh.kind, sh.name) || "none";
    if (!sh.key || sh.key === "none") return null;
    var n = shardOf(sh.key);
    if (!SX.shards[n]) {
      if (!(SX.loadingShard && SX.loadingShard[n])) {
        SX.loadingShard = SX.loadingShard || {}; SX.loadingShard[n] = 1;
        fetch("data/s/" + n + ".json?t=" + Math.floor(Date.now() / 600000), { cache: "no-store" }).then(function (r) { return r.json(); })
          .then(function (j) { SX.shards[n] = j; }).catch(function () { SX.shards[n] = {}; })
          .then(function () { delete SX.loadingShard[n]; if (S.sheet) render(); });
      }
      return undefined;
    }
    if (histFor(sh.key) === undefined) loadHist([sh.key], function () { if (S.sheet) render(); });
    return SX.shards[n][sh.key] || null;
  }
  function qKey(sh) { return "q:" + (sh.sym || sh.name || ""); }              // news key for assets without a record
  function qRec(sh) { return { name: sh.name || sh.sym, t: sh.sym, fut: /=F$|^\^/.test(sh.sym || "") }; }
  function sheetHtml() {
    var sh = S.sheet;
    if (!sh) return "";
    var r = sheetRecord(), key = sh.key && sh.key !== "none" ? sh.key : null, rows = [];
    if (r && sh.sym && !r.sym) r.sym = sh.sym;
    var row = function (label, v, sub) { if (v != null && v !== "–") rows.push("<div><dt>" + label + "</dt><dd>" + v + (sub ? "<small>" + sub + "</small>" : "") + "</dd></div>"); };
    var nf = function (v) { return v == null ? null : v >= 1e9 ? (v / 1e9).toFixed(2) + "B" : v >= 1e6 ? (v / 1e6).toFixed(1) + "M" : v >= 1e3 ? (v / 1e3).toFixed(0) + "K" : String(Math.round(v)); };
    var last = r && r.price != null ? r.price : sh.last;
    if (r && key && key[0] === "c") {
      row("Market cap", money(r.mcap), r.rank ? "#" + r.rank + " by size" : "");
      row("24h trading volume", money(r.vol24), "how much changed hands");
      row("Liquidity (turnover)", r.turnover == null ? null : r.turnover.toFixed(1) + "%", "a day's volume / market cap");
      row("24 hours", colored(r.r1, sgn(r.r1, 1))); row("7 days", colored(r.r7, sgn(r.r7, 1))); row("30 days", colored(r.r30, sgn(r.r30, 1)));
      row("1 year", r.r365 == null ? null : colored(r.r365, sgn(r.r365)));
      row("From all-time high", r.from_ath == null ? null : colored(r.from_ath, sgn(r.from_ath)), r.ath_date ? "high on " + esc(r.ath_date) : "");
      var hc = histFor(key);
      if (hc && hc.r5 != null) row("Avg. yearly gain, 5 yrs", colored(hc.r5, sgn(hc.r5, 1)), "real prices");
      else if (hc && hc.all != null) row("Avg. yearly gain", colored(hc.all, sgn(hc.all, 1)), "since " + hc.s);
      rangeRows(coinYsym(r.tk || sh.sym), last, true).forEach(function (x) { row(x[0], x[1], x[2]); });
    } else if (r && r.etf) {
      row("Assets", money(r.aum)); row("Expense ratio", r.er == null ? null : r.er.toFixed(2) + "%", "a year");
      row("Dividend yield", r.yield == null ? null : r.yield.toFixed(2) + "%"); row("Year to date", colored(r.ytd, sgn(r.ytd, 1)));
      row("3 years", colored(r.r3, sgn(r.r3, 1)), "per year"); row("5 years", colored(r.r5, sgn(r.r5, 1)), "per year");
      row("52-week range", r.lo52 != null && r.hi52 != null ? "$" + price(r.lo52) + " – $" + price(r.hi52) : null);
      rangeRows(r.t || sh.sym, last, true).forEach(function (x) { row(x[0], x[1], x[2]); });
    } else if (r) {
      var dvol = r.avgvol && last ? r.avgvol * last : null;
      row("Market cap", money(r.mcap));
      row("Avg. daily volume", r.avgvol ? nf(r.avgvol) + " shares" : null, dvol ? "about " + money(dvol) + " a day" : "");
      row("Liquidity (turnover)", dvol && r.mcap ? (dvol / r.mcap * 100).toFixed(2) + "%" : null, "a day's volume / market cap");
      row("Shares outstanding", r.shares ? nf(r.shares) : null);
      row("P/E", r.pe != null ? r.pe.toFixed(1) + "×" : null, "price / last 12 months' earnings");
      row("Forward P/E", r.fpe != null ? r.fpe.toFixed(1) + "×" : null, "price / next year's earnings");
      row("Price / book", r.pb != null ? r.pb.toFixed(1) + "×" : null);
      row("Dividend yield", r.dy != null ? r.dy.toFixed(2) + "%" : null);
      row("52-week range", r.lo52 != null && r.hi52 != null ? "$" + price(r.lo52) + " – $" + price(r.hi52) : null);
      rangeRows(r.t || sh.sym, last, true).forEach(function (x) { row(x[0], x[1], x[2]); });
      row("Analyst target", r.t_mean ? "$" + price(r.t_mean) : null, r.analysts ? r.analysts + " analysts · " + esc(r.rating || "") : "");
      var hs5 = histFor(key), fy = function (e) { return e ? "FY ending " + esc(String(e).slice(0, 7)) : ""; };
      row("Revenue this year", r.y0_rev ? money(r.y0_rev) : null, fy(r.y0_end));
      row("Revenue next year", r.y1_rev ? money(r.y1_rev) : null, r.fwd == null ? fy(r.y1_end) : colored(r.fwd, sgn(r.fwd)) + " growth");
      row("Revenue growth, last 12 mo.", r.ttm == null ? null : colored(r.ttm, sgn(r.ttm)), "vs the year before");
      row("Earnings per share", r.y0_eps != null ? "$" + r.y0_eps.toFixed(2) + (r.y1_eps != null ? " → $" + r.y1_eps.toFixed(2) : "") : null, "this year → next year");
      row("Analysts' estimates", r.revs == null ? null : colored(r.revs, sgn(r.revs, 1)), "change in the last 90 days");
      row("Next earnings", r.earnings ? esc(r.earnings) : null);
      row("Avg. yearly gain, 5 yrs", hs5 && hs5.r5 != null ? colored(hs5.r5, sgn(hs5.r5, 1)) : null, "stock price, real history");
      row("Sector", r.sector ? esc(r.sector) : null, r.industry ? esc(r.industry) : "");
    }
    var body = r === undefined || (!SX.idx && !SX.error) ? '<p class="note">Loading the numbers…</p>'
      : !r ? chartBlock(tvSym(null, sh.sym, null)) + '<p class="note">' + (/=F$|^\^/.test(sh.sym || "") ? "A futures contract or index: there's no company or coin behind it, so the price and news are shown."
                                  : "No detailed numbers for this one yet.") + "</p>" + (function () { var rr = rangeRows(sh.sym, sh.last, true); return rr.length ? '<dl class="stats sheet-stats">' + rangeDl(rr) + "</dl>" : ""; })() + '<div class="pnews" id="snews">' + newsHtml(qKey(sh), qRec(sh)) + "</div>"
      : chartBlock(tvSym(key, sh.sym, r)) + '<dl class="stats sheet-stats">' + rows.join("") + "</dl>" + histBlock(key) +
        '<div class="pnews" id="snews">' + newsHtml(key, r) + "</div>";
    var nk = r ? key : r === null && (SX.idx || SX.error) ? qKey(sh) : null, nr = r ? r : nk ? qRec(sh) : null;
    if (nk) fetchNews(nk, nr, function (k, rr) { var el = document.getElementById("snews"); if (el && S.sheet && (S.sheet.key === k || qKey(S.sheet) === k)) el.innerHTML = newsHtml(k, rr); });
    var chg = r && key && key[0] === "c" ? r.r1 : sh.chg;
    return '<div class="sheet-bg" data-sheetclose="1"></div><section class="sheet" role="dialog" aria-label="' + esc(sh.name || sh.sym) + '">' +
      '<div class="sheet-grip" aria-hidden="true"></div><div class="sheet-h"><div><b class="sym">' + esc((r && (r.tk || r.t)) || sh.sym) + "</b> " +
      esc((r && r.name) || sh.name || "") + '<div class="sheet-px">' + (last != null ? "$" + price(last) : "") + " " + pct(chg) + "</div></div>" +
      '<button type="button" class="fpop-x" data-sheetclose="1" aria-label="Close">✕</button></div><div class="sheet-body">' + body + "</div></section>";
  }

  // ---------- Crypto section: the top 500 coins by market cap (from feed section "coins")
  function coinsHtml(s) {
    var rows = s.coins || [], q = (S.cq || "").trim().toLowerCase(), sort = S.csort || "rank";
    var list = q ? rows.filter(function (r) { return r[1].toLowerCase().indexOf(q) === 0 || (r[2] || "").toLowerCase().indexOf(q) >= 0; }) : rows.slice();
    if (sort !== "rank") {
      var k = sort === "d1" ? 5 : 6;
      list.sort(function (a, b) { var x = a[k], y = b[k]; if (x == null || y == null) return x == null ? 1 : -1; return y - x; });
    }
    var shown = S.cshown || 50;
    return '<div class="coins"><div class="search"><label class="sbox">' + ICONS.search +
      '<input id="csearch" type="search" autocomplete="off" spellcheck="false" placeholder="Find a coin in the top 500" value="' + esc(S.cq || "") + '" aria-label="Find a coin"></label></div>' +
      '<div class="seg" role="group" aria-label="Sort coins">' + [["rank", "By size"], ["d1", "24h best"], ["d7", "7-day best"]].map(function (x) {
        return '<button type="button" data-csort="' + x[0] + '" aria-pressed="' + (sort === x[0]) + '">' + x[1] + "</button>"; }).join("") + "</div>" +
      '<div id="ctable">' + coinTable(list, shown) + "</div></div>";
  }
  function coinTable(list, shown) {
    if (!list.length) return '<p class="empty">No coin matches.</p>';
    return '<table class="qtable ctable"><thead><tr><th>#</th><th>Coin</th><th class="num">Price</th><th class="num">24h</th><th class="num">7d</th><th class="num mc">Mkt cap</th></tr></thead><tbody>' +
      list.slice(0, shown).map(function (r) {
        return '<tr data-sheet="c:' + esc(r[0]) + '" data-ssym="' + esc(r[1]) + '" data-sname="' + esc(r[2]) + '" tabindex="0"><td class="rk">' + r[3] + '</td><td class="nm"><b class="sym">' + esc(r[1]) +
          "</b><small>" + esc(r[2]) + '</small></td><td class="num">' + price(r[4]) + '</td><td class="num">' + pct(r[5]) + '</td><td class="num">' + pct(r[6]) +
          '</td><td class="num mc">' + money(r[7]) + "</td></tr>";
      }).join("") + "</tbody></table>" +
      (list.length > shown ? '<button type="button" class="more" data-cmore="1">Show more (' + (list.length - shown) + " left)</button>" : "");
  }
  app.addEventListener("input", function (e) {
    if (e.target.id !== "csearch") return;
    S.cq = e.target.value; S.cshown = 50;
    var s = secById("crypto_market"), el = document.getElementById("ctable");
    if (s && el) {
      var q = S.cq.trim().toLowerCase();
      el.innerHTML = coinTable(q ? s.coins.filter(function (r) { return r[1].toLowerCase().indexOf(q) === 0 || (r[2] || "").toLowerCase().indexOf(q) >= 0; }) : s.coins, 50);
    }
  });

  function viewMarkets() {
    loadPrices();                                        // start the full price list now, not when the box is tapped
    return '<div><h2 class="v">Markets</h2><p class="lede">Last price and change on the day for each section\'s key names, refreshed with every update.</p></div>' +
      '<div class="search"><label class="sbox"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">' +
      '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg><input id="psearch" type="search" autocomplete="off" spellcheck="false" ' +
      'placeholder="Price check: NVDA, gold, Chainlink, Dow…" value="' + esc(S.pq || "") + '" aria-label="Look up a price"></label>' +
      '<div id="presults">' + pricesHtml() + "</div></div>" +
      S.feed.sections.filter(function (s) { return s.quotes.length; }).map(function (s) {
        var mode = (S.msort || {})[s.id] || "", qs = s.quotes.slice();
        if (mode) qs.sort(function (a, b) {                 // missing changes always go last
          var x = a.chg == null ? null : a.chg, y = b.chg == null ? null : b.chg;
          if (x == null || y == null) return x == null ? (y == null ? 0 : 1) : -1;
          return mode === "up" ? y - x : x - y;
        });
        var lbl = mode === "up" ? "Top gainers" : mode === "down" ? "Top losers" : "Sort by % change";
        return '<section><div class="qhead"><h3 class="k">' + secTag(s.id) + '</h3><button type="button" class="qsort' + (mode ? " on" : "") +
          '" data-msort="' + esc(s.id) + '" aria-label="' + lbl + '">' + (mode === "up" ? "\u25BC " : mode === "down" ? "\u25B2 " : "\u21C5 ") + lbl +
          '</button></div><table class="qtable"><tbody>' + qs.map(function (q) {
          return '<tr data-sheet="" data-ssym="' + esc(q.symbol) + '" data-sname="' + esc(q.name) + '" data-slast="' + (q.last == null ? "" : q.last) + '" data-schg="' + (q.chg == null ? "" : q.chg) +
            '" tabindex="0"><td class="sym">' + esc(q.symbol) + '</td><td class="nm">' + esc(q.name) + '</td><td class="num">' + price(q.last) + '</td><td class="num">' + pct(q.chg) + "</td></tr>";
        }).join("") + "</tbody></table></section>";
      }).join("");
  }

  // ---------- shell
  var ICONS = {
    live: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h4l2.5-6 5 12 2.5-6H21"/></svg>',
    sections: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><rect x="3.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.5"/></svg>',
    deals: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M8 7h11l-3-3M16 17H5l3 3"/></svg>',
    invest: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="8.5"/><path d="M14.8 9.2c-.5-.9-1.6-1.4-2.8-1.4-1.6 0-2.8.8-2.8 2s1.2 1.7 2.8 2 2.8.8 2.8 2.1-1.2 2.1-2.8 2.1c-1.3 0-2.4-.6-2.9-1.5M12 6.3v1.5M12 16v1.6"/></svg>',
    markets: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19V5M4 19h16M8 15l3-4 3 2 5-6"/></svg>',
    practice: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="7" width="19" height="11" rx="5.5"/><path d="M7.5 10.5v4M5.5 12.5h4"/><circle cx="15.5" cy="11.5" r=".6" fill="currentColor"/><circle cx="17.5" cy="13.8" r=".6" fill="currentColor"/></svg>',
    hearings: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 20h18M5 20v-8M9.5 20v-8M14.5 20v-8M19 20v-8M3.5 12h17L12 5z"/></svg>',
    taxes: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="2.5" width="14" height="19" rx="2.5"/><path d="M8.5 7h7M8.5 11h1M12 11h1M15.5 11h0M8.5 14.5h1M12 14.5h1M8.5 18h1M12 18h1M15.5 14.5v3.5"/></svg>',
    portfolio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a9 9 0 1 0 9 9h-9z"/><path d="M15 2.6A9 9 0 0 1 21.4 9H15z"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>',
    refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a8 8 0 1 1-2.3-5.6M20 4v5h-5"/></svg>'
  };
  // ---------- live header prices: the Cloudflare Worker in market-pulse/worker reads Yahoo for the header symbols
  // (browsers can't), shared by every visitor for 10 s. Polled every 15 s while the app is on screen; the feed's
  // prices (every 15 min) are only the fallback when the worker can't be reached.
  var TAPE_LIVE_URL = "https://market-pulse-tape.bagbenders.workers.dev/", TAPE_LIVE_MS = 15000;
  var LT = { map: {}, busy: false, flash: {} };
  function tapeQ(q) {                                  // a header quote with its newest live price, if there is one
    var L = LT.map[q.symbol];
    return L && L.last != null ? { symbol: q.symbol, label: q.label, last: L.last, chg: L.chg != null ? L.chg : q.chg } : q;
  }
  function tapeLive() {
    if (LT.busy || document.hidden || !S.feed || !S.feed.tape || /WORKERS_SUBDOMAIN/.test(TAPE_LIVE_URL)) return;
    if (LT.wait && Date.now() < LT.wait) return;          // backing off after failures (e.g. the free plan's daily limit): feed prices meanwhile
    LT.busy = true;
    fetch(TAPE_LIVE_URL, { cache: "no-store" }).then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (j) {
        var changed = false;
        (j.rows || []).forEach(function (r) {
          if (r.last == null) return;
          var old = LT.map[r.symbol];
          if (old && old.last !== r.last) LT.flash[r.symbol] = r.last > old.last ? "flu" : "fld";
          if (!old || old.last !== r.last || old.chg !== r.chg) changed = true;
          LT.map[r.symbol] = r;
        });
        if (changed) paintTape();                         // nothing moved: leave the screen alone
        LT.fails = 0; LT.wait = 0;
      }).catch(function () { LT.fails = (LT.fails || 0) + 1; LT.wait = Date.now() + Math.min(300000, 30000 * Math.pow(2, LT.fails - 1)); })   // 30 s, 1, 2, 4, then 5 min
      .then(function () { LT.busy = false; });
  }
  function paintTape() {                               // swap the quotes in place: no page redraw, scroll position kept
    var tp = app.querySelector(".tape");
    if (tp && !tp.classList.contains("dragging")) {
      // update each ticker's price and change inside its own button: the buttons stay put, so a tap that's under way
      // never loses its target or lands on a different ticker
      var btns = tp.querySelectorAll(".tq[data-tq]"), inPlace = btns.length > 0;
      [].forEach.call(btns, function (b) {
        var q0 = S.feed.tape.filter(function (x) { return x.symbol === b.dataset.tq; })[0]; if (!q0) { inPlace = false; return; }
        var q = tapeQ(q0), px = b.querySelector(".px"), ch = px && px.nextElementSibling, fl = LT.flash[q.symbol];
        if (!px || !ch) { inPlace = false; return; }
        px.textContent = price(q.last); ch.outerHTML = pct(q.chg);
        if (fl) { b.classList.remove("flu", "fld"); b.classList.add(fl); }
      });
      if (!inPlace) { var x = tp.scrollLeft; tp.innerHTML = tapeFor(); tp.scrollLeft = x; }
      setTimeout(function () { [].forEach.call(tp.querySelectorAll(".flu,.fld"), function (e) { e.classList.remove("flu", "fld"); }); }, 1100);
    }
    var tn = app.querySelector(".tape-news .tn-px"), q = S.tq && S.feed.tape.filter(function (x) { return x.symbol === S.tq; })[0];
    if (tn && q) { q = tapeQ(q); tn.innerHTML = price(q.last) + " " + pct(q.chg); }
    LT.flash = {};
  }
  setInterval(tapeLive, TAPE_LIVE_MS);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) tapeLive(); });
  function tapeFor() {
    var tape = S.feed && S.feed.tape && S.feed.tape.map(tapeQ);
    if (tape && tape.some(function (q) { return q.last != null; }))
      return tape.filter(function (q) { return q.last != null; }).map(function (q) {
        var tn = S.feed.tape_news && S.feed.tape_news[q.symbol], n = tn ? tn.news.length + tn.rumors.length + (tn.fresh || []).length : 0, fl = LT.flash[q.symbol],
          hot = tn && (tn.fresh || []).some(function (st) { return st.p && Date.now() - new Date(st.p).getTime() < 3600000; });   // news in the last hour
        return '<button type="button" class="tq' + (S.tq === q.symbol ? " on" : "") + (fl ? " " + fl : "") + '" data-tq="' + esc(q.symbol) + '" aria-expanded="' + (S.tq === q.symbol) +
          '" aria-label="' + esc(q.label) + ' news"><b>' + esc(q.label) + '</b><span class="px">' + price(q.last) + "</span> " + pct(q.chg) +
          (n ? '<i class="tq-dot' + (hot ? " hot" : "") + '" aria-hidden="true"></i>' : "") + "</button>"; }).join("");
    var s = (S.view === "section" && secById(S.sec)) || (S.feed && S.feed.sections[0]);
    if (!s) return "";
    return s.quotes.filter(function (q) { return q.last != null; }).map(function (q) {
      return "<span><b>" + esc(q.symbol) + "</b>" + price(q.last) + " " + pct(q.chg) + "</span>"; }).join("");
  }
  // tap a header price: breaking posts of the last 3 hours (newest first), its most important news of the last 3 days,
  // plus rumours that carry real weight
  function tapeNewsHtml() {
    if (!S.tq || !S.feed || !S.feed.tape) return "";
    var q = S.feed.tape.filter(function (x) { return x.symbol === S.tq; })[0];
    if (!q) return "";
    q = tapeQ(q);
    var tn = (S.feed.tape_news || {})[q.symbol] || { news: [], rumors: [] }, fresh = tn.fresh || [];
    function item(st, rumor) {
      var chips = [];
      if (st.n > 1) chips.push('<span class="chip">' + st.n + " outlets</span>");
      if (st.niche) chips.push('<span class="chip">specialist</span>');
      if (rumor || (rumor == null && st.rumor)) chips.push('<span class="chip rumor">unconfirmed</span>');
      if (st.p && Date.now() - new Date(st.p).getTime() < 3600000) chips.unshift('<span class="chip new">NEW</span>');
      return '<li><a href="' + esc(st.u) + '" target="_blank" rel="noopener">' + esc(st.t) + "</a>" +
        '<div class="tn-meta">' + esc(st.s) + (st.p ? " \u00B7 " + ago(st.p) : "") + " " + chips.join("") + "</div></li>";
    }
    var body = "";
    if (fresh.length) body += '<h4 class="fresh-h">Breaking \u00B7 last 3 hours</h4><ol class="tn-list">' + fresh.map(function (st) { return item(st, null); }).join("") + "</ol>";
    if (tn.news.length) body += '<h4>Important news</h4><ol class="tn-list">' + tn.news.map(function (st) { return item(st, false); }).join("") + "</ol>";
    if (tn.rumors.length) body += '<h4 class="rumor-h">Rumors with weight</h4><ol class="tn-list">' + tn.rumors.map(function (st) { return item(st, true); }).join("") + "</ol>";
    if (!body) body = '<p class="note">Nothing important about ' + esc(q.label) + " in the last 3 days.</p>";
    else if (!fresh.length) body = '<p class="note">No new posts in the last 3 hours.</p>' + body;
    return '<section class="tape-news" aria-label="' + esc(q.label) + ' news"><div class="tn-head"><b>' + esc(q.label) + '</b> <span class="tn-px">' + price(q.last) + " " + pct(q.chg) + "</span>" +
      '<span class="tn-sub">breaking first \u00B7 then last 3 days by weight \u00B7 updates every 15 min</span><button type="button" class="tn-x" data-tqclose="1" aria-label="Close">\u00D7</button></div>' + body + "</section>";
  }
  // heartbeat trace across the header: flat line with an ECG beat every 200 units (rounded P and T waves). A soft glow
  // sweeps across at a steady sideways speed (a moving gradient mask, so it never stalls or jumps on the spikes).
  var PULSE_PATH = (function () {
    var d = "M0 18";
    for (var x = 0; x < 1200; x += 200) {
      d += " H" + (x + 64) + " q5 -6 10 0 h8 l3 4 l5 -26 l5 30 l3 -8 h12 q8 -9 16 0";
    }
    return d + " H1200";
  })();
  function pulseStrip(delay) {
    var d = ' style="animation-delay:-' + delay + 's"';
    return '<div class="pulse-strip" aria-hidden="true">' +
      '<svg class="ps-base" viewBox="0 0 1200 30" preserveAspectRatio="none"><path class="trace" d="' + PULSE_PATH + '" vector-effect="non-scaling-stroke"/></svg>' +
      '<div class="ps-win"' + d + '><svg class="ps-hot" viewBox="0 0 1200 30" preserveAspectRatio="none"' + d + '><defs>' +
      '<linearGradient id="pg" x1="0" x2="1"><stop offset="0" stop-color="var(--accent)"/><stop offset="1" stop-color="var(--accent-2)"/></linearGradient></defs>' +
      '<path class="blip blip-glow" d="' + PULSE_PATH + '" vector-effect="non-scaling-stroke"/>' +
      '<path class="blip" d="' + PULSE_PATH + '" vector-effect="non-scaling-stroke"/></svg></div></div>';
  }
  function stampHtml() {
    var f = S.feed;
    if (!f) return "";
    var stale = (Date.now() - new Date(f.generated).getTime()) > 90 * 60000;
    return '<span class="live-dot"' + (stale ? ' style="background:var(--warn);animation:none"' : "") + "></span><b>Updated " + clock(f.generated) + "</b><br>" + ago(f.generated);
  }
  // opening screen: the whole show plays to its end (the line, every letter, the tagline and the trademark), then it
  // dissolves once the news is ready too. It listens for the real end of those animations (they start late when the
  // font is slow), with a 7 s safety net; with "reduce motion" on there's no show to wait for.
  var splashGone = false, SPLASH = { done: false, want: false };
  (function () {
    var el = document.getElementById("splash"); if (!el) { SPLASH.done = true; return; }
    if (window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches) { SPLASH.done = true; return; }
    var need = { letter: 1, tag: 1, tm: 1 }, finish = function () { if (SPLASH.done) return; SPLASH.done = true; if (SPLASH.want) hideSplash(); };
    el.addEventListener("animationend", function (e) {
      var t = e.target;
      if (e.animationName === "sp-letter" && t === el.querySelector(".sp-word i:last-of-type")) delete need.letter;
      else if (t.classList && t.classList.contains("sp-tag")) delete need.tag;
      else if (e.animationName === "sp-tm") delete need.tm;
      if (!Object.keys(need).length) finish();
    });
    setTimeout(finish, 7000);
  })();
  function hideSplash() {
    if (splashGone) return;
    var el = document.getElementById("splash");
    if (!el) { splashGone = true; return; }
    var back = /\/wickline\//.test(document.referrer || "");     // coming back from Wickline: no opening show, straight to Practice
    if (!back && !SPLASH.done) { SPLASH.want = true; return; }     // the news is ready: dissolve the moment the show ends
    splashGone = true;
    var wait = back ? 0 : 350;                                      // a beat on the finished logo before it fades
    setTimeout(function () {
      el.className = "done";
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 700);
    }, wait);
  }
  // ---------- the quote tape on a computer: click and drag it sideways, use the ‹ › arrows, or the mouse wheel
  function tapeEnds() {
    var tp = app.querySelector(".tape"), w = tp && tp.parentNode; if (!tp) return;
    w.classList.toggle("at-start", tp.scrollLeft <= 2);
    w.classList.toggle("at-end", tp.scrollLeft + tp.clientWidth >= tp.scrollWidth - 2);
  }
  function tapeRestore() { var tp = app.querySelector(".tape"); if (tp && S.tapeX) tp.scrollLeft = S.tapeX; tapeEnds(); }
  var TDRAG = null;
  app.addEventListener("pointerdown", function (e) {
    if (e.pointerType === "touch" || e.button !== 0) return;
    var tp = e.target.closest && e.target.closest(".tape"); if (!tp) return;
    TDRAG = { tp: tp, x0: e.clientX, s0: tp.scrollLeft, moved: false };
  });
  window.addEventListener("pointermove", function (e) {
    var d = TDRAG; if (!d) return;
    var dx = e.clientX - d.x0;
    if (!d.moved && Math.abs(dx) > 5) { d.moved = true; d.tp.classList.add("dragging"); }
    if (d.moved) { d.tp.scrollLeft = d.s0 - dx; S.tapeX = d.tp.scrollLeft; tapeEnds(); e.preventDefault(); }
  });
  window.addEventListener("pointerup", function () {
    var d = TDRAG; TDRAG = null; if (!d || !d.moved) return;
    d.tp.classList.remove("dragging"); d.tp.dataset.nclick = "1"; setTimeout(function () { delete d.tp.dataset.nclick; }, 60);
  });
  app.addEventListener("click", function (e) {                     // a drag isn't a tap on a price
    var tp = e.target.closest && e.target.closest(".tape");
    if (tp && tp.dataset.nclick) { e.stopPropagation(); e.preventDefault(); return; }
    var ar = e.target.closest && e.target.closest("[data-tapego]");
    if (ar) {
      e.stopPropagation();
      var t2 = app.querySelector(".tape"); if (!t2) return;
      t2.scrollBy({ left: +ar.dataset.tapego * Math.max(160, t2.clientWidth * 0.7), behavior: "smooth" });
      setTimeout(function () { S.tapeX = t2.scrollLeft; tapeEnds(); }, 450);
    }
  }, true);
  app.addEventListener("wheel", function (e) {                     // mouse wheel over the tape scrolls it sideways
    var tp = e.target.closest && e.target.closest(".tape"); if (!tp || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
    if (tp.scrollWidth <= tp.clientWidth) return;
    tp.scrollLeft += e.deltaY; S.tapeX = tp.scrollLeft; tapeEnds(); e.preventDefault();
  }, { passive: false });
  app.addEventListener("scroll", function (e) { if (e.target.classList && e.target.classList.contains("tape")) { S.tapeX = e.target.scrollLeft; tapeEnds(); } }, true);
  window.addEventListener("resize", tapeEnds);
  function headerHtml(t) {                           // the top bar: brand, update time, refresh, heartbeat strip, quotes
    return '<header class="top"><div class="gutter"><div class="top-row">' +
      '<h1 class="brand"><button type="button" class="pulse-mark" data-go="#live" aria-label="Back to Live" title="Back to Live" style="animation-delay:-' + (t % 1.6).toFixed(2) + 's"><svg viewBox="0 0 24 24" fill="none" stroke="var(--accent)" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12h5l2.5-7 5 14 2.5-7H22"/></svg></button>Bag Benders <span class="word2">HQ<sup class="tm">™</sup></span></h1>' +
      '<div class="stamp" id="stamp">' + stampHtml() + "</div>" +
      '<button type="button" class="icon-btn' + (S.loading ? " spin" : "") + '" data-refresh="1" aria-label="Refresh now">' + ICONS.refresh + "</button></div>" +
      pulseStrip((t % 3.2).toFixed(2)) +
      '<div class="tapewrap"><button type="button" class="tape-arr l" data-tapego="-1" aria-label="Scroll the quotes left">‹</button>' +
      '<div class="tape" aria-label="Quotes">' + tapeFor() + '</div><button type="button" class="tape-arr r" data-tapego="1" aria-label="Scroll the quotes right">›</button></div>' +
      tapeNewsHtml() + "</div></header>";
  }
  // bottom tab bar: outside #app, so redraws never rebuild (or jiggle) it; only the highlighted tab changes
  var TABS = ["live", "sections", "deals", "invest", "markets", "hearings", "practice", "taxes", "portfolio"];
  function tabBar(tab) {
    var nav = document.getElementById("tabbar");
    if (!nav) {
      nav = document.createElement("nav");
      nav.id = "tabbar"; nav.className = "tabs"; nav.setAttribute("aria-label", "Views");
      nav.innerHTML = '<div class="tabs-in">' + TABS.map(function (t) {
        return '<button type="button" class="tab" data-go="#' + t + '">' + ICONS[t] + t.charAt(0).toUpperCase() + t.slice(1) + "</button>"; }).join("") + "</div>";
      document.body.appendChild(nav);
      // foldables (Galaxy Fold / Flip, Pixel Fold, Surface Duo) and any zoomed page: a fixed bar follows the layout viewport,
      // which stops matching the visible screen when the page is zoomed (unfolding can leave it zoomed) or while the
      // browser's address bar slides away - the bar then floats mid-screen. Pin it to the visible bottom instead, and tuck
      // it away while the on-screen keyboard is open.
      var vv = window.visualViewport, pinQ = 0;
      var pin = function () {
        pinQ = 0; if (!vv) return;
        // Only a real zoom moves the bar, and only real typing hides it. While scrolling, iPhone Safari's toolbar slides and
        // the page bounces at its ends: the visible area shifts for a moment, and following that made the bar float up.
        var zoomed = vv.scale > 1.01, gap = window.innerHeight - (vv.height + vv.offsetTop), ae = document.activeElement;
        var typing = ae && (/^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName) || ae.isContentEditable);
        if (!zoomed && typing && gap > 120) { nav.style.transform = "translateY(115%)"; nav.style.transformOrigin = ""; return; }   // keyboard open
        if (zoomed) {
          nav.style.transformOrigin = "0 100%";
          nav.style.transform = "translate(" + vv.offsetLeft + "px," + (-gap) + "px) scale(" + (1 / vv.scale) + ")";
        } else { nav.style.transform = ""; nav.style.transformOrigin = ""; }
      };
      var pinSoon = function () { if (!pinQ) pinQ = requestAnimationFrame(pin); };
      if (vv) { vv.addEventListener("resize", pinSoon); vv.addEventListener("scroll", pinSoon); }
      document.addEventListener("focusin", pinSoon); document.addEventListener("focusout", function () { setTimeout(pinSoon, 300); });   // keyboard opens / closes
      window.addEventListener("resize", pinSoon); window.addEventListener("orientationchange", function () { setTimeout(pin, 250); });
      pin();
      nav.addEventListener("click", function (e) {
        var b = e.target.closest("[data-go]"); if (!b) return;
        if (location.hash === b.dataset.go || (b.dataset.go === "#live" && !location.hash)) route(); else location.hash = b.dataset.go;
      });
    }
    nav.querySelectorAll(".tab").forEach(function (b) {
      var on = b.dataset.go === "#" + tab;
      if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    });
  }
  function render() {
    if (S.feed || S.error) hideSplash();
    if (W.spinning || W.drag) return;              // never redraw under a spinning wheel
    var f = S.feed, body;
    if (!f) {
      body = S.error ? '<p class="banner">Couldn\'t load the news: ' + esc(S.error) + ". Check your connection and tap refresh.</p>" : '<p class="empty">Loading the latest news…</p>';
    } else {
      body = (S.error ? '<p class="banner">Showing the last copy; the newest update couldn\'t load (' + esc(S.error) + ").</p>" : "") +
        ({ live: viewLive, sections: viewSections, section: viewSection, deals: viewDeals, invest: viewInvest, practice: viewPractice, hearings: viewHearings, taxes: viewTaxes, portfolio: viewPortfolio, markets: viewMarkets }[S.view] || viewLive)();
    }
    var tab = S.view === "section" ? "sections" : S.view;
    var viewKey = S.view + "|" + (S.sec || "") + "|" + (S.investPage || "") + "|" + (S.investList || "") + "|" + (S.investSec || "") + "|" + (S.cryptoList || "") + "|" + (f ? 1 : 0);
    var enter = viewKey !== S.lastViewKey;            // lists rise in only when the view changes, not on refreshes
    S.lastViewKey = viewKey;
    // keep the looping animations continuous across redraws: start each one where the clock says it should be
    var t = Date.now() / 1000;
    var osb = app.querySelector(".sheet-body"), sheetScroll = osb ? osb.scrollTop : 0;
    var ob = app.querySelector(".fpop-body"), popScroll = ob ? ob.scrollTop : 0, popFocus = document.activeElement && document.activeElement.id === "fsearch";
    var ae = document.activeElement, focusId = ae && ae.id && app.contains(ae) ? ae.id : null;
    var otp = app.querySelector(".tape"); if (otp) S.tapeX = otp.scrollLeft;
    // sideways chip rows (Deals filters and the like) keep where they were scrolled when a chip is tapped
    var ROWS = "main .chips, main [role=tablist], main [role=group]", rowX = enter ? [] : Array.prototype.map.call(app.querySelectorAll(ROWS), function (el) { return el.scrollLeft; });
    if (S.view === "taxes" && !enter && document.getElementById("taxframe")) {   // a refresh: update the header only, never reload the calculator
      var tmp = document.createElement("div");
      tmp.innerHTML = headerHtml(t);
      var oh = app.querySelector("header.top"); if (oh) oh.parentNode.replaceChild(tmp.firstChild, oh);
      tapeRestore();
      return;
    }
    var oldTax = document.getElementById("taxframe"); if (oldTax && oldTax._ro) { oldTax._ro.disconnect(); oldTax._ro = null; }   // leaving Taxes: stop watching the calculator first
    app.innerHTML =
      '<div class="shell">' + headerHtml(t) +
      '<main class="gutter' + (enter ? " enter" : "") + '">' + body + "</main>" +
      '<footer class="foot">© ' + new Date().getFullYear() + " Bag Benders™. All rights reserved.</footer></div>" +
      (FPOP_VIEWS[S.view] && f ? (S.fpop ? fpopHtml() : "") + '<button type="button" class="fab' + (S.fpop ? " open" : window.scrollY < 160 ? " away" : "") +
        '" data-fab="1" aria-label="' + (S.fpop ? "Close quick search" : "Quick search a stock or coin") + '">' + (S.fpop ? '<span class="fab-x">✕</span>' : ICONS.search) + "</button>" : "") +
      sheetHtml();
    if (S.sheet) { var sb = app.querySelector(".sheet-body"); if (sb) sb.scrollTop = sheetScroll; }
    if (rowX.length) Array.prototype.forEach.call(app.querySelectorAll(ROWS), function (el, i) { if (rowX[i]) el.scrollLeft = rowX[i]; });
    tapeRestore();
    document.documentElement.classList.toggle("sheet-open", !!S.sheet);
    fitTaxFrame();
    tabBar(tab);
    if (focusId && focusId !== "fsearch") {           // a redraw while typing keeps the keyboard and cursor
      var fe = document.getElementById(focusId);
      if (fe) { fe.focus({ preventScroll: true }); try { fe.setSelectionRange(fe.value.length, fe.value.length); } catch (err) { } }
    }
    if (S.fpop) {
      fpopFit();
      var fb = app.querySelector(".fpop-body"); if (fb) fb.scrollTop = popScroll;
      if (popFocus) { var fi = document.getElementById("fsearch"); if (fi) { fi.focus({ preventScroll: true }); fi.setSelectionRange(fi.value.length, fi.value.length); } }
    }
    W.angle = ringAngleForSelection();
    wheelSet(W.angle);
  }

  function route() {
    var h = (location.hash || "#live").slice(1);
    if (h.indexOf("s-") === 0) {
      var parts = h.slice(2).split("/");
      S.view = "section";
      if (S.sec !== parts[0]) { S.sec = parts[0]; S.period = null; }
      S.subTab[S.sec] = parts[1] === "money" || parts[1] === "coins" || parts[1] === "bis" ? parts[1] : "news";
    }
    else S.view = ["live", "sections", "deals", "invest", "markets", "hearings", "practice", "taxes", "portfolio"].indexOf(h) >= 0 ? h : "live";
    S.fpop = false; S.sheet = null;                    // the quick-search bubble and asset sheet close when you change screens
    if (S.pickIn === "pop") S.pick = null;
    render();
    window.scrollTo(0, 0);
  }

  function spinRefresh(on) { var b = app.querySelector("[data-refresh]"); if (b) b.classList.toggle("spin", on); }
  function load(force) {
    if (S.loading) return;
    S.loading = true; spinRefresh(true);
    fetch(FEED_URL + (force ? "?t=" + Date.now() : ""), { cache: "no-cache" }).then(function (r) {
      if (!r.ok) throw new Error("server said " + r.status);
      return r.json();
    }).then(function (j) {
      var same = S.feed && j.generated === S.feed.generated && !S.error;
      S.feed = j; S.error = null; setTimeout(tapeLive, 0);
      return same;
    }).catch(function (e) { S.error = e.message || "network error"; return false; })
      .then(function (same) {
        S.loading = false;
        if (same) { spinRefresh(false); var st = document.getElementById("stamp"); if (st) st.innerHTML = stampHtml(); return; }
        render();
      });
  }

  // start the holder-history download as soon as a finger touches the button, so it's usually there when the panel opens
  app.addEventListener("pointerdown", function (e) {
    var b = e.target.closest && e.target.closest("[data-deep]");
    if (b) loadDeep(b.dataset.deep);
    var lb = e.target.closest && e.target.closest("[data-lead]");
    if (lb) loadLead(lb.dataset.lead);
    var pb = e.target.closest && e.target.closest("[data-pol]");
    if (pb) loadPol(pb.dataset.pol);
  }, { passive: true });
  app.addEventListener("click", function (e) {
    var tr = e.target.closest && e.target.closest("tr[data-ssym]");
    if (tr) {
      var td = tr.dataset;
      openSheet({ key: td.sheet || null, kind: td.skind || null, sym: td.ssym, name: td.sname, last: td.slast === "" || td.slast == null ? null : +td.slast,
                  chg: td.schg === "" || td.schg == null ? null : +td.schg });
      return;
    }
    var el = e.target.closest("button, a.card");
    if (!el) return;
    var d = el.dataset;
    if (d.tq) { S.tq = S.tq === d.tq ? null : d.tq; render(); return; }
    if (d.hopen) { S.hopen = S.hopen === d.hopen ? null : d.hopen; render(); return; }
    if (d.htab) { S.htab = d.htab; S.hopen = null; render(); return; }
    if (d.aboutopen) { S.aboutOpen = S.aboutOpen === d.aboutopen ? null : d.aboutopen; render(); return; }
    if (d.splinfo) { var sp_ = d.splinfo.split("|"); S.splInfo = S.splInfo && S.splInfo[0] === sp_[0] && S.splInfo[1] === sp_[1] ? null : sp_; render(); return; }
    if (d.pfreq != null) { S.pfreqOpen = d.pfreq === "1" ? !S.pfreqOpen : false; render(); pwCenter(); return; }
    if (d.pfset) { P.freq = d.pfset; savePortfolio(); render(); pwCenter(); return; }
    if (d.divopen) { S.divOpen = S.divOpen === d.divopen ? null : d.divopen; render(); return; }
    if (d.pol) { loadPol(d.pol); S.pol = S.pol === d.pol ? null : d.pol; render(); return; }
    if (d.polall) { S.polAll = d.polall; render(); return; }
    if (d.lead) { loadLead(d.lead); S.lead = S.lead === d.lead ? null : d.lead; render(); return; }
    if (d.deep) { if (S.deep !== d.deep) loadDeep(d.deep); S.deep = S.deep === d.deep ? null : d.deep; S.hopen = null; render(); return; }
    if (d.msort) {                                     // default -> biggest gainers first -> biggest losers first
      S.msort = S.msort || {};
      var cur = S.msort[d.msort] || "";
      S.msort[d.msort] = cur === "" ? "up" : cur === "up" ? "down" : "";
      try { localStorage.setItem("mp-msort", JSON.stringify(S.msort)); } catch (err) { }
      render(); return;
    }
    if (d.tqclose) { S.tq = null; render(); return; }
    if (d.step) { if (!W.spinning) wheelGoTo(wheelIndex() + Number(d.step)); return; }
    if (d.go) {
      if (location.hash === d.go || (d.go === "#live" && !location.hash)) { route(); return; }   // already there: back to the top
      location.hash = d.go; return;
    }
    if (d.fab || d.fclose) {                           // open / close the quick-search bubble right where you are
      S.fpop = d.fclose ? false : !S.fpop;
      if (!S.fpop && S.pickIn === "pop") S.pick = null;
      render();
      if (S.fpop) { loadSearch(); var fi = document.getElementById("fsearch"); if (fi) fi.focus({ preventScroll: true }); }
      return;
    }
    if (d.refresh) { load(true); return; }
    if (d.live) {
      var i = wheelItems().map(function (x) { return x.id; }).indexOf(d.live);
      if (i >= 0 && !W.spinning) { wheelGoTo(i); return; }   // the wheel turns to the chip's section, then filters
      S.liveSec = d.live; S.liveShown = 40; render(); return;
    }
    if (d.more) { S.liveShown += 40; render(); return; }
    if (d.period) { S.period = d.period; render(); return; }
    if (d.subtab) { location.hash = "#s-" + S.sec + (d.subtab !== "news" ? "/" + d.subtab : ""); return; }
    if (d.csort) { S.csort = d.csort; S.cshown = 50; render(); return; }
    if (d.cmore) { S.cshown = (S.cshown || 50) + 100; render(); return; }
    if (d.sheetclose) { S.sheet = null; render(); return; }
    if (d.open) { S.openTypes[d.open] = 1; render(); return; }
    if (d.dtype) { S.dealType = d.dtype; render(); return; }
    if (d.dsec) { S.dealSec = d.dsec; render(); return; }
    if (d.ipage) { setInvestPage(d.ipage); return; }
    if (d.ptab) { S.ptab = d.ptab; S.ptShown = 30; render(); return; }
    if (d.pmem) { S.pmem = d.pmem; S.pmTrades = 25; S.fpop = false; if (S.view !== "invest" || S.investPage !== "pol") { S.investPage = "pol"; location.hash = "#invest"; } render(); window.scrollTo(0, 0); return; }
    if (d.pmback) { S.pmem = null; S.ptab = "members"; render(); return; }
    if (d.pmsort) { S.pmsort = d.pmsort; S.pmShown = 25; render(); return; }
    if (d.pmmore) { S.pmShown = (S.pmShown || 25) + 25; render(); return; }
    if (d.pmtrades) { S.pmTrades = (S.pmTrades || 25) + 50; render(); return; }
    if (d.ptmore) { S.ptShown = (S.ptShown || 30) + 30; render(); return; }
    if (d.polpick) { S.investPage = null; S.pickIn = "main"; openPick(d.polpick); return; }
    if (d.ilist) { S.investList = d.ilist; S.investShown = 15; render(); return; }
    if (d.isec) { S.investSec = d.isec; S.investShown = 15; render(); return; }
    if (d.imore) { S.investShown = (S.investShown || 15) + 15; render(); return; }
    if (d.clist) { S.cryptoList = d.clist; S.investShown = 15; render(); return; }
    if (d.padd) {                                      // portfolio: add a holding ($1,000 to start), clear the search
      if (!P.holdings.some(function (h) { return h.key === d.padd; })) P.holdings.push({ key: d.padd, sym: d.psym, name: d.pname, amt: 1000 });
      S.pfq = ""; savePortfolio(); render(); return;
    }
    if (d.pdel) { P.holdings.splice(+d.pdel, 1); savePortfolio(); render(); return; }
    if (d.pyears) {
      P.years = +d.pyears; savePortfolio();
      el.parentNode.querySelectorAll("[data-pyears]").forEach(function (b) { b.setAttribute("aria-pressed", String(b === el)); });
      updatePortfolio(); return;
    }
    if (d.pclear) {                                    // two taps (pop-up confirms don't work inside the Android app)
      if (S.pclearArm) { P.holdings = []; S.pclearArm = false; savePortfolio(); } else S.pclearArm = true;
      render(); return;
    }
    if (d.fsave) { S.fname = ""; render(); var fi = document.getElementById("fnamein"); if (fi) fi.focus(); return; }
    if (d.fren) { var cf = favById(P.fav); S.fname = cf ? cf.name : ""; render(); var fr = document.getElementById("fnamein"); if (fr) fr.focus(); return; }
    if (d.fnamecancel) { S.fname = null; render(); return; }
    if (d.fnameok) { saveFavName(); return; }
    if (d.fnew) { P = { holdings: [], monthly: 0, years: 5, fav: null }; S.fname = null; S.pclearArm = false; savePortfolio(); render(); return; }
    if (d.fopen) { openFav(d.fopen); render(); return; }
    if (d.fdel) {
      if (S.fdelArm === d.fdel) {
        FAV = FAV.filter(function (f) { return f.id !== d.fdel; }); saveFavs();
        if (P.fav === d.fdel) P.fav = null;
        S.fdelArm = null; savePortfolio();
      } else S.fdelArm = d.fdel;
      render(); return;
    }
    if (d.inst) { if (S.pick || S.sheet || S.inst) instRemember(); else S.instStack = []; instOpen(d.inst); return; }   // from a card: Back returns to it
    if (d.instback) { instGoBack(); return; }
    if (d.instname) { openInstByName(d.instname); return; }
    if (d.isort) { S.isort = d.isort; render(); return; }
    if (d.hpage) { setHearPage(d.hpage); return; }
    if (d.calstep) { calStep(+d.calstep); return; }
    if (d.cald) { S.calD = S.calD === d.cald ? null : d.cald; render(); if (S.calD) setTimeout(function () { var l = document.querySelector(".tclist"); if (l) l.scrollIntoView({ behavior: "smooth", block: "start" }); }, 30); return; }
    if (d.hvid) { S.hvid = d.hvid; S.htab2 = "watch"; render(); window.scrollTo({ top: 0, behavior: "smooth" }); return; }
    if (d.htab2) { S.htab2 = d.htab2; render(); return; }
    if (d.crng) { S.chartRng = d.crng; render(); return; }
    if (d.choh) { S.choh = S.choh === d.choh ? null : d.choh; loadCoinHold(); render(); return; }
    if (d.iopen) { S.iopen = S.iopen === d.iopen ? null : d.iopen; render(); return; }
    if (d.itab) { S.itab = d.itab; S.iShown = 50; S.iopen = null; render(); return; }
    if (d.imore) { S.iShown = (S.iShown || 50) + 50; render(); return; }
    if (d.pick) { S.pickIn = el.closest(".fpop") ? "pop" : "main"; openPick(d.pick); return; }
    if (d.unpick) { S.pick = null; render(); }
  });
  try { S.msort = JSON.parse(localStorage.getItem("mp-msort") || "{}"); } catch (err) { S.msort = {}; }
  window.addEventListener("hashchange", route);
  // Play Wickline: the app fades out, then the game's own launch animation takes over
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("a.pr-wick");
    if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    document.body.style.transition = "opacity .28s ease"; document.body.style.opacity = "0";
    setTimeout(function () { location.href = a.href; }, 280);
  });
  window.addEventListener("pageshow", function () { document.body.style.opacity = ""; });   // coming back: visible again
  window.addEventListener("scroll", function () {      // the floating search shows once the search box has scrolled away
    var b = app.querySelector(".fab");
    if (b) b.classList.toggle("away", window.scrollY < 160);
  }, { passive: true });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && e.target.matches && e.target.matches("tr[data-ssym]")) { e.target.click(); return; }
    if (e.key !== "Escape") return;
    if (S.sheet) { S.sheet = null; render(); return; }
    if (S.fpop) { S.fpop = false; if (S.pickIn === "pop") S.pick = null; render(); return; }
    if (S.tq) { S.tq = null; render(); }
  });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && S.feed && Date.now() - new Date(S.feed.generated).getTime() > REFRESH_MS) load();
  });
  setInterval(function () { if (!document.hidden) load(); }, REFRESH_MS);
  setInterval(function () {                          // keep "x min ago" current without redrawing the page
    var el = document.getElementById("stamp");
    if (el && S.feed) el.innerHTML = stampHtml();
  }, 60000);
  if ("serviceWorker" in navigator && /^https?:$/.test(location.protocol) && !window.MP_PREVIEW) {
    // no reload when a new version installs: the app's files already load fresh from the network (sw.js), so a reload
    // would only restart the opening animation
    navigator.serviceWorker.register("sw.js").then(function (reg) {
      SWREG = reg; reg.update();
      document.addEventListener("visibilitychange", function () { if (!document.hidden) reg.update(); });
    }).catch(function () {});
  }
  // self-update: a newer published version reloads the app by itself (phones, the Android app, desktop), so nobody has
  // to reinstall. Checked on open, on coming back to the app and every few minutes; the reload happens when you come
  // back to the app or after a minute without touching it, never mid-tap, at most once per version.
  var SWREG = null, NEWER = null, lastTouch = Date.now();
  ["pointerdown", "keydown", "scroll", "touchstart"].forEach(function (t) {
    window.addEventListener(t, function () { lastTouch = Date.now(); }, { passive: true, capture: true });
  });
  function reloadForUpdate() {
    var k = "mp-upd-" + NEWER;
    try { if (Date.now() - (+sessionStorage.getItem(k) || 0) < 10 * 60 * 1000) return; sessionStorage.setItem(k, Date.now()); } catch (err) { }
    var warm = ["./", "index.html", "app.js", "app.css"].map(function (u) { return fetch(u, { cache: "reload" }).catch(function () {}); });
    Promise.all(warm.concat([SWREG ? SWREG.update().catch(function () {}) : null])).then(function () {
      setTimeout(function () { location.reload(); }, 400);
    });
  }
  var lastCheck = 0;
  function checkVersion(resumed) {
    if (!/^https?:$/.test(location.protocol) || window.MP_PREVIEW || navigator.onLine === false) return;
    if (Date.now() - lastCheck < 15000) return;      // coming back fires several events at once (visibility, focus, pageshow)
    lastCheck = Date.now();
    fetch("sw.js?t=" + Date.now(), { cache: "no-store" }).then(function (r) { return r.ok ? r.text() : ""; }).then(function (t) {
      var m = /VERSION\s*=\s*"([^"]+)"/.exec(t || "");
      if (!m || m[1] === APP_VERSION) return;
      NEWER = m[1];
      if (resumed || document.hidden || Date.now() - lastTouch > 60000) reloadForUpdate();
    }).catch(function () {});
  }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { if (NEWER) reloadForUpdate(); } else checkVersion(true);
  });
  setInterval(function () { if (NEWER && Date.now() - lastTouch > 60000) reloadForUpdate(); else if (!document.hidden) checkVersion(false); }, REFRESH_MS);
  window.addEventListener("focus", function () { checkVersion(true); });
  // iPhone home-screen app / Safari: coming back can restore the page from memory without a visibility event
  window.addEventListener("pageshow", function (e) { if (e.persisted) { lastCheck = 0; checkVersion(true); } });
  checkVersion(true);
  route();
  // instant start: show the copy of the news feed this phone already has (saved by the service worker), then the
  // network fetch below replaces it within a moment. A first visit just waits for the network as before.
  try {
    if (window.caches && caches.match) caches.match(new URL(FEED_URL, location.href).href, { ignoreSearch: true }).then(function (r) { return r ? r.json() : null; })
      .then(function (j) { if (j && !S.feed && j.sections) { S.feed = j; render(); } }).catch(function () {});
  } catch (e) {}
  load();
})();
