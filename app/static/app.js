(function () {
  "use strict";

  var COMPANIES = ["OpenAI", "Google", "xAI", "Anthropic"];
  var COLORS = { OpenAI: "#10a37f", Google: "#4285f4", xAI: "#111111", Anthropic: "#d97757" };
  var PAGE = 50;
  var MAX_HASH_PAGES = 10;

  var $ = function (id) { return document.getElementById(id); };
  var feed = $("feed"), sentinel = $("sentinel"), feedEnd = $("feed-end");

  // ---- localStorage (모든 접근을 try/catch로 감싼다) ----
  function lsGet(k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { window.localStorage.setItem(k, v); } catch (e) { /* ignore */ } }

  var lastVisit = (function () {
    var v = parseInt(lsGet("lastVisit"), 10);
    return isNaN(v) ? null : v;
  })();
  lsSet("lastVisit", String(Date.now()));

  var state = { company: "all", q: "" };
  (function () {
    try {
      var saved = JSON.parse(lsGet("filter") || "null");
      if (saved && (saved.company === "all" || COMPANIES.indexOf(saved.company) >= 0)) state.company = saved.company;
      if (saved && typeof saved.q === "string") state.q = saved.q;
    } catch (e) { /* ignore */ }
  })();

  // ---- KST 포맷 ----
  var partsFmt = new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul", year: "numeric", month: "numeric", day: "numeric",
    hour: "2-digit", minute: "2-digit", hour12: false, weekday: "short"
  });
  function kstParts(d) {
    var o = {};
    partsFmt.formatToParts(d).forEach(function (p) { o[p.type] = p.value; });
    if (o.hour === "24") o.hour = "00";
    return o;
  }
  function pad(n) { return String(n).length < 2 ? "0" + n : String(n); }
  function fmtShort(iso) {
    if (!iso) return "-";
    var d = new Date(iso);
    if (isNaN(d)) return "-";
    var p = kstParts(d);
    return p.month + "/" + p.day + " " + p.hour + ":" + p.minute;
  }
  function fmtPost(post) {
    if (post.precision === "date") return "날짜만 공개";
    return fmtShort(post.published_at) + " KST";
  }
  function dayKey(iso) {
    var p = kstParts(new Date(iso));
    return p.year + "-" + pad(p.month) + "-" + pad(p.day);
  }
  function dayLabel(iso) {
    var p = kstParts(new Date(iso));
    return p.month + "월 " + p.day + "일 (" + p.weekday + ")";
  }

  // ---- DOM 헬퍼 ----
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function isHttps(u) { return typeof u === "string" && u.indexOf("https://") === 0; }

  // ---- 카드 ----
  function buildCard(post) {
    var a = el("article", "post");
    a.id = "p-" + post.id;
    a.dataset.id = String(post.id);
    a.dataset.pub = String(new Date(post.published_at).getTime());
    a.dataset.company = post.company;

    var meta = el("div", "meta");
    var comp = el("span", "company");
    var dot = el("span", "dot");
    dot.style.setProperty("--cc", COLORS[post.company] || "#888");
    comp.appendChild(dot);
    comp.appendChild(el("span", null, post.company));
    meta.appendChild(comp);
    meta.appendChild(el("span", "when", fmtPost(post)));
    if (lastVisit != null && new Date(post.detected_at).getTime() > lastVisit) {
      meta.appendChild(el("span", "badge-new", "새 글"));
    }
    a.appendChild(meta);

    var hasKo = !!post.title_ko;
    a.appendChild(el("h2", null, hasKo ? post.title_ko : post.title));
    if (hasKo && post.title_ko !== post.title) a.appendChild(el("p", "orig", post.title));

    if (post.summary_status === "failed" || post.summary_status === "skipped") {
      // 요약 실패·생략: 블록 없음
    } else if (Array.isArray(post.summary) && post.summary.length) {
      var ul = el("ul", "summary");
      post.summary.forEach(function (line) { ul.appendChild(el("li", null, line)); });
      a.appendChild(ul);
    } else if (post.summary_status !== "done") {
      a.appendChild(el("p", "pending", "요약 중…"));
    }

    var actions = el("div", "actions");
    if (isHttps(post.url)) {
      var link = el("a", "btn", "원문 보기");
      link.href = post.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      actions.appendChild(link);
    }
    var ask = el("button", "btn ask", "Claude에게 물어보기");
    ask.type = "button";
    ask.addEventListener("click", function () { onAsk(ask, a, post); });
    actions.appendChild(ask);
    a.appendChild(actions);
    return a;
  }

  function onAsk(btn, card, post) {
    var prompt = post.ask_prompt || "";
    var p;
    try {
      p = navigator.clipboard && navigator.clipboard.writeText
        ? navigator.clipboard.writeText(prompt) : Promise.reject(new Error("no clipboard"));
    } catch (e) { p = Promise.reject(e); }
    p.then(function () {
      btn.textContent = "복사됨";
      clearTimeout(btn._t);
      btn._t = setTimeout(function () { btn.textContent = "Claude에게 물어보기"; }, 1500);
    }, function () {
      if (card.querySelector(".fallback")) return;
      var ta = el("textarea", "fallback");
      ta.readOnly = true;
      ta.value = prompt;
      card.appendChild(ta);
      ta.focus();
      ta.select();
    });
  }

  // ---- 날짜 그룹 + 정렬 삽입 ----
  function newer(aPub, aId, bPub, bId) { return aPub > bPub || (aPub === bPub && aId > bId); }

  function insertCard(post) {
    var old = $("p-" + post.id);
    if (old) { replaceCard(old, post); return old; }
    var card = buildCard(post);
    var key = dayKey(post.published_at);
    var groups = feed.querySelectorAll(":scope > section.day");
    var group = null, before = null;
    for (var i = 0; i < groups.length; i++) {
      var k = groups[i].dataset.day;
      if (k === key) { group = groups[i]; break; }
      if (k < key) { before = groups[i]; break; }
    }
    if (!group) {
      group = el("section", "day");
      group.dataset.day = key;
      group.appendChild(el("h2", "day-head", dayLabel(post.published_at)));
      feed.insertBefore(group, before);
    }
    var pub = Number(card.dataset.pub), id = post.id;
    var cards = group.querySelectorAll(":scope > article.post");
    var ref = null;
    for (var j = 0; j < cards.length; j++) {
      if (newer(pub, id, Number(cards[j].dataset.pub), Number(cards[j].dataset.id))) { ref = cards[j]; break; }
    }
    group.insertBefore(card, ref);
    return card;
  }

  function replaceCard(old, post) {
    var fresh = buildCard(post);
    // 같은 날 그룹 안에서 제자리 교체 (게시 시각이 바뀌는 경우는 없다고 본다)
    var hadNew = old.querySelector(".badge-new");
    if (hadNew && !fresh.querySelector(".badge-new")) {
      fresh.querySelector(".meta").appendChild(el("span", "badge-new", "새 글"));
    }
    if (old.classList.contains("hl")) fresh.classList.add("hl");
    old.replaceWith(fresh);
  }

  // ---- 피드 로딩 ----
  var loadSeq = 0, loading = null, exhausted = false, pagesLoaded = 0;

  function query(extra) {
    var p = new URLSearchParams();
    p.set("limit", String(PAGE));
    if (state.company !== "all") p.set("company", state.company);
    if (state.q) p.set("q", state.q);
    Object.keys(extra || {}).forEach(function (k) { p.set(k, extra[k]); });
    return "/api/posts?" + p.toString();
  }

  function lastId() {
    var cards = feed.querySelectorAll("article.post");
    if (!cards.length) return null;
    // DOM 순서상 마지막 카드 (서버의 정렬 기준과 같음)
    return cards[cards.length - 1].dataset.id;
  }

  function renderStats(s) {
    if (!s) return;
    $("m-today").textContent = String(s.today);
    $("m-week").textContent = String(s.week);
    $("m-top").textContent = s.top_company || "-";
    $("m-last").textContent = fmtShort(s.last_checked);
    var per = s.per_company_week || {};
    $("company-counts").textContent = COMPANIES.map(function (c) { return c + " " + (per[c] || 0); }).join(" · ");
  }

  var failed = null;  // null | "first" | "more": 실패하면 재시도 버튼을 누를 때까지 멈춘다

  function showError(kind) {
    failed = kind;
    feedEnd.hidden = false;
    feedEnd.textContent = "불러오기 실패 · ";
    var b = el("button", "btn retry", "다시 시도");
    b.type = "button";
    b.addEventListener("click", function () {
      failed = null;
      feedEnd.hidden = true;
      if (kind === "first") loadFirst(); else loadMore();
    });
    feedEnd.appendChild(b);
  }

  function setEnd() {
    if (failed) return;
    if (!exhausted) { feedEnd.hidden = true; return; }
    feedEnd.hidden = false;
    feedEnd.textContent = feed.querySelector("article.post") ? "여기까지야." : "표시할 발표가 없어.";
  }

  function fetchPage(extra, seq) {
    return fetch(query(extra)).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (data) {
      if (seq !== loadSeq) return null;
      return data;
    });
  }

  function loadFirst() {
    var seq = ++loadSeq;
    feed.textContent = "";
    exhausted = false; pagesLoaded = 0; failed = null;
    feedEnd.hidden = true;
    loading = fetchPage({}, seq).then(function (data) {
      if (!data) return;
      renderStats(data.stats);
      data.posts.forEach(insertCard);
      pagesLoaded = 1;
      exhausted = data.posts.length < PAGE;
      setEnd();
    }).catch(function () { if (seq === loadSeq) showError("first"); })
      .then(function () { if (seq === loadSeq) loading = null; });
    return loading;
  }

  function loadMore() {
    if (loading) return loading;
    if (exhausted || failed) return Promise.resolve();
    var id = lastId();
    if (!id) return Promise.resolve();
    var seq = loadSeq;
    loading = fetchPage({ before: id }, seq).then(function (data) {
      if (!data) return;
      data.posts.forEach(insertCard);
      pagesLoaded++;
      exhausted = data.posts.length < PAGE;
      setEnd();
      rearm();
    }).catch(function () { if (seq === loadSeq) showError("more"); })
      .then(function () { if (seq === loadSeq) loading = null; });
    return loading;
  }

  var io = null;
  function rearm() {
    if (!io) return;
    io.unobserve(sentinel);
    io.observe(sentinel);
  }

  function scrollToHash() {
    var m = /^#p-(\d+)$/.exec(window.location.hash);
    if (!m) return Promise.resolve();
    function step() {
      var target = $("p-" + m[1]);
      if (target) {
        target.classList.add("hl");
        target.scrollIntoView({ block: "start" });
        return Promise.resolve();
      }
      if (failed || exhausted || pagesLoaded >= MAX_HASH_PAGES) return Promise.resolve();
      return loadMore().then(step);
    }
    return step();
  }

  // ---- 필터 ----
  function saveFilter() { lsSet("filter", JSON.stringify(state)); }

  function syncChips() {
    var chips = document.querySelectorAll("#chips .chip");
    for (var i = 0; i < chips.length; i++) {
      chips[i].setAttribute("aria-pressed", chips[i].dataset.company === state.company ? "true" : "false");
    }
  }

  document.querySelectorAll("#chips .chip").forEach(function (b) {
    b.addEventListener("click", function () {
      state.company = b.dataset.company;
      syncChips(); saveFilter(); loadFirst();
    });
  });

  var qTimer = null;
  $("q").value = state.q;
  $("q").addEventListener("input", function () {
    clearTimeout(qTimer);
    qTimer = setTimeout(function () {
      var v = $("q").value.trim();
      if (v === state.q) return;
      state.q = v; saveFilter(); loadFirst();
    }, 300);
  });

  // ---- 상태·통계 갱신 ----
  function renderStatus(s) {
    var box = $("status");
    box.textContent = "";
    (s.sources || []).forEach(function (src) {
      var item = el("span", "src");
      item.appendChild(el("span", "dot " + (src.ok ? "ok" : "bad")));
      item.appendChild(el("span", null, src.name + " " + fmtShort(src.last_success_at)));
      box.appendChild(item);
    });
    $("paused-banner").hidden = !s.summary_paused;
  }

  function refreshStatus() {
    fetch("/api/status").then(function (r) { return r.json(); }).then(renderStatus).catch(function () {});
    fetch("/api/posts?limit=1").then(function (r) { return r.json(); })
      .then(function (d) { renderStats(d.stats); }).catch(function () {});
  }

  // ---- SSE ----
  function matchesFilter(post) {
    if (state.company !== "all" && post.company !== state.company) return false;
    if (state.q) {
      var hay = [post.title, post.title_ko].concat(Array.isArray(post.summary) ? post.summary : [])
        .filter(Boolean).join("\n").toLowerCase();
      if (hay.indexOf(state.q.toLowerCase()) < 0) return false;
    }
    return true;
  }

  function onSse(kind) {
    return function (ev) {
      var post;
      try { post = JSON.parse(ev.data); } catch (e) { return; }
      if (kind === "post_updated") {
        var old = $("p-" + post.id);
        if (old) replaceCard(old, post);
        return;
      }
      if (!matchesFilter(post)) return;
      insertCard(post);
      setEnd();
    };
  }

  function connectSse() {
    if (!window.EventSource) return;
    var es = new EventSource("/api/stream");  // 끊기면 브라우저가 자동 재연결
    es.addEventListener("post_added", onSse("post_added"));
    es.addEventListener("post_updated", onSse("post_updated"));
  }

  // ---- 시작 ----
  syncChips();
  loadFirst().then(scrollToHash).then(function () {
    if ("IntersectionObserver" in window) {
      io = new IntersectionObserver(function (entries) {
        if (entries.some(function (e) { return e.isIntersecting; })) loadMore();
      }, { rootMargin: "400px" });
      io.observe(sentinel);
    }
  });
  refreshStatus();
  setInterval(refreshStatus, 60000);
  connectSse();
})();
