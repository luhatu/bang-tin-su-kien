const STORAGE_READ_KEY = "bangtin_read_events_v1";
const STORAGE_THEME_KEY = "bangtin_theme_v1";
const DISPLAY_WINDOW_HOURS = 48;
const STALE_WARNING_HOURS = 24;
const HISTORY_PAGE_SIZE = 10;

const TOPICS = [
  "Tất cả",
  "Công nghệ & AI",
  "Khoa học",
  "Kinh tế & thị trường",
  "Sức khỏe cộng đồng",
  "Giáo dục",
  "Xã hội & đời sống",
  "Việt Nam",
  "Quốc tế",
];

const CONFIDENCE_LABELS = {
  primary_source: "Có nguồn gốc chính thức",
  official: "Có nguồn gốc chính thức",
  multi_source: "Nhiều nguồn độc lập",
  single_source: "Một nguồn, chưa xác nhận chéo",
};

const TIER_LABELS = {
  primary: "Nguồn gốc",
  wire: "Hãng tin",
  quality: "Báo uy tín",
  aggregator: "Tổng hợp",
  community: "Cộng đồng",
};

const STATUS_LABELS = {
  new: "Mới",
  updated: "Cập nhật",
  unchanged: "",
};

const state = {
  view: "today",
  selectedTopic: "Tất cả",
  unreadOnly: true,
  isDemoMode: new URLSearchParams(window.location.search).get("demo") === "1",
  eventsData: null,
  historyDates: [],
  historyPage: 0,
  selectedHistoryDate: null,
};

const els = {
  navToday: document.getElementById("navToday"),
  navHistory: document.getElementById("navHistory"),
  brandLink: document.getElementById("brandLink"),
  themeToggle: document.getElementById("themeToggle"),
  todayView: document.getElementById("todayView"),
  historyView: document.getElementById("historyView"),
  lastUpdatedText: document.getElementById("lastUpdatedText"),
  sampleBanner: document.getElementById("sampleBanner"),
  staleWarning: document.getElementById("staleWarning"),
  topicFilters: document.getElementById("topicFilters"),
  unreadOnlyCheckbox: document.getElementById("unreadOnlyCheckbox"),
  loadingState: document.getElementById("loadingState"),
  errorState: document.getElementById("errorState"),
  emptyState: document.getElementById("emptyState"),
  featuredSection: document.getElementById("featuredSection"),
  featuredList: document.getElementById("featuredList"),
  otherSection: document.getElementById("otherSection"),
  otherList: document.getElementById("otherList"),
  alsoNotedSection: document.getElementById("alsoNotedSection"),
  alsoNotedList: document.getElementById("alsoNotedList"),
  footerCount: document.getElementById("footerCount"),
  historyDatesBar: document.getElementById("historyDatesBar"),
  historyPagination: document.getElementById("historyPagination"),
  historyLoading: document.getElementById("historyLoading"),
  historyError: document.getElementById("historyError"),
  historyEvents: document.getElementById("historyEvents"),
};

/** Allow only https: (or http:) URLs to block javascript:/data: injection. */
function sanitizeUrl(rawUrl) {
  if (typeof rawUrl !== "string" || !rawUrl.trim()) {
    return null;
  }
  try {
    const parsed = new URL(rawUrl.trim());
    if (parsed.protocol === "https:" || parsed.protocol === "http:") {
      return parsed.href;
    }
    return null;
  } catch {
    return null;
  }
}

function createEl(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (typeof text === "string") node.textContent = text;
  return node;
}

function formatVnDateTime(isoStr) {
  if (!isoStr || typeof isoStr !== "string") return "Chưa có dữ liệu";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return "Không rõ thời gian";
  return new Intl.DateTimeFormat("vi-VN", {
    timeZone: "Asia/Ho_Chi_Minh",
    hour: "2-digit",
    minute: "2-digit",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  }).format(d);
}

function loadReadMap() {
  try {
    const raw = localStorage.getItem(STORAGE_READ_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function saveReadMap(map) {
  try {
    localStorage.setItem(STORAGE_READ_KEY, JSON.stringify(map));
  } catch {
    // Ignore storage quota errors cleanly
  }
}

function isEventRead(evt, readMap) {
  if (!evt || !evt.id || !evt.last_updated_at) return false;
  return readMap[evt.id] === evt.last_updated_at;
}

function toggleEventRead(evt) {
  const map = loadReadMap();
  if (isEventRead(evt, map)) {
    delete map[evt.id];
  } else {
    map[evt.id] = evt.last_updated_at;
  }
  saveReadMap(map);
  renderToday();
}

function validateEventsJson(data) {
  if (!data || typeof data !== "object") return false;
  if (!Array.isArray(data.events)) return false;
  if (data.also_noted !== undefined && !Array.isArray(data.also_noted)) return false;
  for (const evt of data.events) {
    if (!evt || typeof evt !== "object") return false;
    if (typeof evt.id !== "string" || typeof evt.headline !== "string" || typeof evt.summary !== "string") {
      return false;
    }
    if (!Array.isArray(evt.sources)) return false;
  }
  return true;
}

function buildEventCard(evt, isFeatured, readMap, allowReadToggle) {
  const read = allowReadToggle && isEventRead(evt, readMap);
  const card = createEl(
    "article",
    `event-card${isFeatured ? " is-featured" : ""}${read ? " is-read" : ""}`
  );

  // Clean unboxed editorial kicker (no pill enclosures, nowrap time)
  const kicker = createEl("div", "card-kicker");
  kicker.appendChild(createEl("span", "kicker-topic", evt.topic || "Tổng hợp"));

  const statusText = STATUS_LABELS[evt.status] || "";
  if (statusText) {
    kicker.appendChild(createEl("span", "", "·"));
    const statusCls = evt.status === "new" ? "kicker-status-new" : "kicker-status-updated";
    kicker.appendChild(createEl("span", statusCls, statusText));
  }

  const confText = CONFIDENCE_LABELS[evt.confidence] || CONFIDENCE_LABELS.single_source;
  kicker.appendChild(createEl("span", "", "·"));
  kicker.appendChild(
    createEl(
      "span",
      evt.confidence === "single_source" ? "kicker-confidence-single" : "",
      confText
    )
  );

  kicker.appendChild(createEl("span", "", "·"));
  kicker.appendChild(createEl("span", "kicker-time", formatVnDateTime(evt.last_updated_at)));
  card.appendChild(kicker);

  card.appendChild(createEl("h3", "card-headline", evt.headline));

  // Fix 4: Featured cards display ONLY ONE summary paragraph (preferring detail.summary when available)
  const hasDetail = isFeatured && evt.detail && typeof evt.detail === "object";
  const singleSummary =
    hasDetail && typeof evt.detail.summary === "string" && evt.detail.summary.trim()
      ? evt.detail.summary
      : evt.summary;
  card.appendChild(createEl("p", "card-summary", singleSummary));

  if (typeof evt.corroboration_note === "string" && evt.corroboration_note.trim()) {
    card.appendChild(createEl("p", "corroboration-note", evt.corroboration_note));
  }

  // Featured deep context block (key_points, background, key_facts, what_to_watch, why_it_matters)
  if (hasDetail) {
    const detailBlock = createEl("div", "detail-block");

    if (Array.isArray(evt.detail.key_points) && evt.detail.key_points.length > 0) {
      const ul = createEl("ul", "key-points");
      for (const kp of evt.detail.key_points) {
        if (typeof kp === "string" && kp.trim()) {
          ul.appendChild(createEl("li", "", kp));
        }
      }
      detailBlock.appendChild(ul);
    }

    if (typeof evt.background === "string" && evt.background.trim()) {
      const bg = createEl("p", "context-note");
      bg.appendChild(createEl("strong", "", "Bối cảnh trước đó: "));
      bg.appendChild(document.createTextNode(evt.background));
      detailBlock.appendChild(bg);
    }

    if (Array.isArray(evt.key_facts) && evt.key_facts.length > 0) {
      const dl = createEl("dl", "key-facts-list");
      for (const kf of evt.key_facts) {
        if (!kf || typeof kf.label !== "string" || typeof kf.value !== "string") continue;
        const row = createEl("div", "key-fact-row");
        row.appendChild(createEl("dt", "", kf.label));
        const dd = createEl("dd", "", kf.value);
        const safeFactUrl = sanitizeUrl(kf.source_url);
        if (safeFactUrl) {
          dd.appendChild(document.createTextNode(" "));
          const link = createEl("a", "source-link", "[nguồn]");
          link.href = safeFactUrl;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          dd.appendChild(link);
        }
        row.appendChild(dd);
        dl.appendChild(row);
      }
      if (dl.childElementCount > 0) {
        detailBlock.appendChild(dl);
      }
    }

    if (typeof evt.what_to_watch === "string" && evt.what_to_watch.trim()) {
      const watch = createEl("p", "context-note");
      watch.appendChild(createEl("strong", "", "Cần theo dõi tiếp: "));
      watch.appendChild(document.createTextNode(evt.what_to_watch));
      detailBlock.appendChild(watch);
    }

    if (typeof evt.detail.why_it_matters === "string" && evt.detail.why_it_matters.trim()) {
      const why = createEl("p", "why-matters");
      why.appendChild(createEl("strong", "", "Vì sao đáng quan tâm: "));
      why.appendChild(document.createTextNode(evt.detail.why_it_matters));
      detailBlock.appendChild(why);
    }

    card.appendChild(detailBlock);
  }

  if (typeof evt.caveats === "string" && evt.caveats.trim()) {
    card.appendChild(createEl("p", "caveat-note", `Lưu ý: ${evt.caveats}`));
  }

  // Collapsible Updates & Sources
  const accordions = createEl("div", "card-accordions");

  if (Array.isArray(evt.updates) && evt.updates.length > 0) {
    const updDetails = createEl("details", "card-details");
    updDetails.appendChild(createEl("summary", "", `Diễn biến (${evt.updates.length})`));
    const updList = createEl("ul", "updates-list");
    for (const u of evt.updates) {
      const li = createEl("li", "update-item");
      li.appendChild(createEl("span", "update-time", formatVnDateTime(u.at)));
      li.appendChild(document.createTextNode(u.note || ""));
      const safeUpdUrl = sanitizeUrl(u.source_url);
      if (safeUpdUrl) {
        li.appendChild(document.createTextNode(" "));
        const a = createEl("a", "source-link", "[nguồn]");
        a.href = safeUpdUrl;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        li.appendChild(a);
      }
      updList.appendChild(li);
    }
    updDetails.appendChild(updList);
    accordions.appendChild(updDetails);
  }

  const srcDetails = createEl("details", "card-details");
  const indCount = Number(evt.independent_source_count || 0);
  const srcSummaryText =
    indCount > 0
      ? `Các nguồn đưa tin (${evt.sources.length} bài viết · ${indCount} nguồn độc lập)`
      : `Các nguồn đưa tin (${evt.sources.length})`;
  srcDetails.appendChild(createEl("summary", "", srcSummaryText));

  const srcList = createEl("ul", "sources-list");
  let primaryHref = null;

  for (const s of evt.sources) {
    const li = createEl("li", "source-item");
    const topRow = createEl("div", "source-item-top");
    const safeHref = sanitizeUrl(s.url);
    if (s.role === "primary" && !primaryHref && safeHref) {
      primaryHref = safeHref;
    }
    if (!primaryHref && safeHref) {
      primaryHref = safeHref;
    }

    if (safeHref) {
      const a = createEl("a", "source-link", s.name || "Nguồn tin");
      a.href = safeHref;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      topRow.appendChild(a);
    } else {
      topRow.appendChild(createEl("span", "", s.name || "Nguồn tin"));
    }

    const tierText = TIER_LABELS[s.tier] || "Nguồn tin";
    const synText = s.syndicated_from ? ` · dẫn lại (${s.syndicated_from})` : "";
    const timeText = s.published_at ? ` · ${formatVnDateTime(s.published_at)}` : "";
    topRow.appendChild(createEl("span", "source-meta", `${tierText}${synText}${timeText}`));
    li.appendChild(topRow);

    if (typeof s.angle === "string" && s.angle.trim()) {
      li.appendChild(createEl("span", "source-angle", s.angle));
    }
    if (typeof s.snippet === "string" && s.snippet.trim() && s.snippet !== s.angle) {
      li.appendChild(createEl("span", "source-snippet", `“${s.snippet}”`));
    }

    srcList.appendChild(li);
  }
  srcDetails.appendChild(srcList);
  accordions.appendChild(srcDetails);
  card.appendChild(accordions);

  const footer = createEl("div", "card-footer");
  if (primaryHref) {
    const primaryLink = createEl("a", "btn-primary-link", "Đọc bài gốc");
    primaryLink.href = primaryHref;
    primaryLink.target = "_blank";
    primaryLink.rel = "noopener noreferrer";
    footer.appendChild(primaryLink);
  } else {
    footer.appendChild(createEl("span", "source-meta", "Không có liên kết hợp lệ"));
  }

  if (allowReadToggle) {
    const readBtn = createEl(
      "button",
      "btn-read-toggle",
      read ? "Đánh dấu chưa đọc" : "Đánh dấu đã đọc"
    );
    readBtn.type = "button";
    readBtn.addEventListener("click", () => toggleEventRead(evt));
    footer.appendChild(readBtn);
  }
  card.appendChild(footer);

  return card;
}

function getRecentEvents(data) {
  const nowMs = Date.now();
  const windowMs = DISPLAY_WINDOW_HOURS * 60 * 60 * 1000;
  return (data.events || [])
    .filter((evt) => {
      const t = new Date(evt.last_updated_at || evt.first_seen_at).getTime();
      if (Number.isNaN(t)) return true;
      return nowMs - t <= windowMs;
    })
    .sort((a, b) => Number(b.score || 0) - Number(a.score || 0));
}

function renderTopicFilters(recentEvents, readMap) {
  els.topicFilters.textContent = "";
  const pool = state.unreadOnly
    ? recentEvents.filter((evt) => !isEventRead(evt, readMap))
    : recentEvents;

  const counts = { "Tất cả": pool.length };
  for (const t of TOPICS) {
    if (t !== "Tất cả") counts[t] = 0;
  }
  for (const evt of pool) {
    if (evt.topic && counts[evt.topic] !== undefined) {
      counts[evt.topic] += 1;
    }
  }

  for (const topic of TOPICS) {
    const count = counts[topic] || 0;
    const isActive = state.selectedTopic === topic;
    const isEmpty = topic !== "Tất cả" && count === 0;
    const btn = createEl(
      "button",
      `filter-chip${isActive ? " is-active" : ""}${isEmpty ? " is-empty" : ""}`,
      `${topic} (${count})`
    );
    btn.type = "button";
    btn.setAttribute("aria-pressed", String(isActive));
    btn.addEventListener("click", () => {
      state.selectedTopic = topic;
      renderToday();
    });
    els.topicFilters.appendChild(btn);
  }
}

function renderStaleWarning(data) {
  if (data.last_run_status === "not_run") {
    els.staleWarning.hidden = true;
    return;
  }
  const warnings = [];
  if (data.last_run_status === "failed") {
    warnings.push("Lượt cập nhật tự động gần nhất gặp lỗi; đang giữ nguyên bản tin ổn định trước đó.");
  }
  if (data.generated_at) {
    const genMs = new Date(data.generated_at).getTime();
    if (!Number.isNaN(genMs)) {
      const ageHours = (Date.now() - genMs) / (1000 * 60 * 60);
      if (ageHours > STALE_WARNING_HOURS) {
        warnings.push(`Dữ liệu đã hơn ${Math.floor(ageHours)} giờ chưa có cập nhật mới.`);
      }
    }
  }
  if (warnings.length > 0) {
    els.staleWarning.textContent = warnings.join(" ");
    els.staleWarning.hidden = false;
  } else {
    els.staleWarning.hidden = true;
  }
}

function renderAlsoNoted(alsoNoted) {
  els.alsoNotedList.textContent = "";
  const items = Array.isArray(alsoNoted) ? alsoNoted : [];
  const filtered =
    state.selectedTopic === "Tất cả"
      ? items
      : items.filter((it) => it && it.topic === state.selectedTopic);

  if (filtered.length === 0) {
    els.alsoNotedSection.hidden = true;
    return;
  }

  for (const item of filtered) {
    if (!item || typeof item.headline !== "string") continue;
    const li = createEl("li", "also-noted-item");
    const safeUrl = sanitizeUrl(item.url);
    if (safeUrl) {
      const a = createEl("a", "source-link", item.headline);
      a.href = safeUrl;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      li.appendChild(a);
    } else {
      li.appendChild(createEl("span", "", item.headline));
    }
    const meta = createEl("div", "also-noted-meta");
    if (item.topic) meta.appendChild(createEl("span", "", item.topic));
    if (item.source_name) {
      meta.appendChild(createEl("span", "", "·"));
      meta.appendChild(createEl("span", "", item.source_name));
    }
    if (item.published_at) {
      meta.appendChild(createEl("span", "", "·"));
      meta.appendChild(createEl("span", "kicker-time", formatVnDateTime(item.published_at)));
    }
    li.appendChild(meta);
    els.alsoNotedList.appendChild(li);
  }
  els.alsoNotedSection.hidden = els.alsoNotedList.childElementCount === 0;
}

function renderToday() {
  const data = state.eventsData;
  if (!data) return;

  els.loadingState.hidden = true;
  els.errorState.hidden = true;
  els.sampleBanner.hidden = data.is_sample !== true;

  els.lastUpdatedText.textContent =
    data.last_run_status === "not_run" || !data.generated_at
      ? "Chưa chạy lượt cập nhật nào"
      : `Cập nhật lần cuối: ${formatVnDateTime(data.generated_at)}`;

  renderStaleWarning(data);

  const readMap = loadReadMap();
  const recentEvents = getRecentEvents(data);
  renderTopicFilters(recentEvents, readMap);

  const visible = recentEvents.filter((evt) => {
    if (state.selectedTopic !== "Tất cả" && evt.topic !== state.selectedTopic) {
      return false;
    }
    if (state.unreadOnly && isEventRead(evt, readMap)) {
      return false;
    }
    return true;
  });

  els.footerCount.textContent = `${visible.length} / ${recentEvents.length} sự kiện trong 48 giờ`;
  els.featuredList.textContent = "";
  els.otherList.textContent = "";

  if (visible.length === 0) {
    els.featuredSection.hidden = true;
    els.otherSection.hidden = true;
    els.emptyState.textContent = "";

    const actions = createEl("div", "state-actions");
    if (data.last_run_status === "not_run" || recentEvents.length === 0) {
      els.emptyState.appendChild(
        createEl("p", "", "Chưa có lượt cập nhật nào. Chạy GitHub Actions để lấy tin.")
      );
      if (!state.isDemoMode) {
        const demoLink = createEl("a", "state-action-btn", "Xem giao diện mẫu (?demo=1)");
        demoLink.href = "?demo=1";
        actions.appendChild(demoLink);
      }
    } else if (state.unreadOnly) {
      els.emptyState.appendChild(
        createEl("p", "", "Bạn đã đọc hết các sự kiện phù hợp trong 48 giờ qua.")
      );
      const showAllBtn = createEl("button", "state-action-btn", "Hiển thị cả tin đã đọc");
      showAllBtn.type = "button";
      showAllBtn.addEventListener("click", () => {
        state.unreadOnly = false;
        els.unreadOnlyCheckbox.checked = false;
        renderToday();
      });
      actions.appendChild(showAllBtn);
    } else {
      els.emptyState.appendChild(
        createEl("p", "", "Chưa có sự kiện nào trong chủ đề đang chọn.")
      );
    }

    if (actions.childElementCount > 0) {
      els.emptyState.appendChild(actions);
    }
    els.emptyState.hidden = false;
    renderAlsoNoted(data.also_noted);
    return;
  }

  els.emptyState.hidden = true;
  const featured = visible.filter((e) => e.detail && typeof e.detail === "object");
  const others = visible.filter((e) => !e.detail || typeof e.detail !== "object");

  if (featured.length > 0) {
    for (const evt of featured) {
      els.featuredList.appendChild(buildEventCard(evt, true, readMap, true));
    }
    els.featuredSection.hidden = false;
  } else {
    els.featuredSection.hidden = true;
  }

  if (others.length > 0) {
    for (const evt of others) {
      els.otherList.appendChild(buildEventCard(evt, false, readMap, true));
    }
    els.otherSection.hidden = false;
  } else {
    els.otherSection.hidden = true;
  }

  renderAlsoNoted(data.also_noted);
}

async function loadTodayData() {
  els.loadingState.hidden = false;
  els.errorState.hidden = true;
  els.emptyState.hidden = true;
  const endpoint = state.isDemoMode
    ? `./data/sample/events.sample.json?t=${Date.now()}`
    : `./data/events.json?t=${Date.now()}`;
  try {
    const resp = await fetch(endpoint, { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    if (!validateEventsJson(data)) {
      throw new Error("Cấu trúc dữ liệu JSON không hợp lệ");
    }
    state.eventsData = data;
    renderToday();
  } catch (err) {
    els.loadingState.hidden = true;
    els.featuredSection.hidden = true;
    els.otherSection.hidden = true;
    els.alsoNotedSection.hidden = true;
    els.errorState.textContent = `Không thể tải bảng tin: ${err instanceof Error ? err.message : "Lỗi không xác định"}`;
    els.errorState.hidden = false;
  }
}

function renderHistoryDates() {
  els.historyDatesBar.textContent = "";
  const dates = state.historyDates;
  if (!dates.length) {
    els.historyDatesBar.appendChild(
      createEl("p", "meta-text", "Chưa có dữ liệu lưu trữ theo ngày. Hãy chạy GitHub Actions để tạo ảnh chụp ngày đầu tiên.")
    );
    els.historyPagination.hidden = true;
    return;
  }

  const start = state.historyPage * HISTORY_PAGE_SIZE;
  const pageDates = dates.slice(start, start + HISTORY_PAGE_SIZE);

  for (const d of pageDates) {
    const btn = createEl(
      "button",
      `filter-chip meta-tabular${state.selectedHistoryDate === d ? " is-active" : ""}`,
      d
    );
    btn.type = "button";
    btn.addEventListener("click", () => loadHistoryDay(d));
    els.historyDatesBar.appendChild(btn);
  }

  const totalPages = Math.ceil(dates.length / HISTORY_PAGE_SIZE);
  if (totalPages > 1) {
    els.historyPagination.textContent = "";
    const prevBtn = createEl("button", "btn-read-toggle", "Mới hơn");
    prevBtn.type = "button";
    prevBtn.disabled = state.historyPage <= 0;
    prevBtn.addEventListener("click", () => {
      state.historyPage = Math.max(0, state.historyPage - 1);
      renderHistoryDates();
    });

    const nextBtn = createEl("button", "btn-read-toggle", "Cũ hơn");
    nextBtn.type = "button";
    nextBtn.disabled = state.historyPage >= totalPages - 1;
    nextBtn.addEventListener("click", () => {
      state.historyPage = Math.min(totalPages - 1, state.historyPage + 1);
      renderHistoryDates();
    });

    els.historyPagination.appendChild(prevBtn);
    els.historyPagination.appendChild(
      createEl("span", "meta-text meta-tabular", `Trang ${state.historyPage + 1}/${totalPages}`)
    );
    els.historyPagination.appendChild(nextBtn);
    els.historyPagination.hidden = false;
  } else {
    els.historyPagination.hidden = true;
  }
}

async function loadHistoryDay(dateStr) {
  state.selectedHistoryDate = dateStr;
  renderHistoryDates();
  els.historyLoading.hidden = false;
  els.historyError.hidden = true;
  els.historyEvents.textContent = "";

  try {
    const resp = await fetch(`./data/history/${encodeURIComponent(dateStr)}.json?t=${Date.now()}`, {
      cache: "no-store",
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    if (!validateEventsJson(data)) {
      throw new Error("Dữ liệu lịch sử không hợp lệ");
    }
    els.historyLoading.hidden = true;
    if (data.events.length === 0) {
      els.historyEvents.appendChild(createEl("div", "state-box", "Ngày này không có sự kiện được xuất bản."));
      return;
    }
    for (const evt of data.events) {
      const hasDetail = Boolean(evt.detail && typeof evt.detail === "object");
      els.historyEvents.appendChild(buildEventCard(evt, hasDetail, {}, false));
    }
  } catch (err) {
    els.historyLoading.hidden = true;
    els.historyError.textContent = `Không thể tải lịch sử ngày ${dateStr}: ${err instanceof Error ? err.message : "Lỗi"}`;
    els.historyError.hidden = false;
  }
}

async function loadHistoryIndex() {
  if (state.historyDates.length > 0) {
    renderHistoryDates();
    return;
  }
  els.historyLoading.hidden = false;
  els.historyError.hidden = true;
  try {
    const resp = await fetch(`./data/history/index.json?t=${Date.now()}`, { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const dates = Array.isArray(data?.dates) ? data.dates.filter((x) => typeof x === "string") : [];
    state.historyDates = dates;
    els.historyLoading.hidden = true;
    renderHistoryDates();
    if (dates.length > 0) {
      await loadHistoryDay(dates[0]);
    }
  } catch (err) {
    els.historyLoading.hidden = true;
    els.historyError.textContent = `Không thể tải danh sách ngày lưu trữ: ${err instanceof Error ? err.message : "Lỗi"}`;
    els.historyError.hidden = false;
  }
}

function switchView(viewName) {
  state.view = viewName;
  const isToday = viewName === "today";
  els.todayView.hidden = !isToday;
  els.historyView.hidden = isToday;
  els.navToday.classList.toggle("is-active", isToday);
  els.navHistory.classList.toggle("is-active", !isToday);
  if (!isToday) {
    loadHistoryIndex();
  }
}

function initTheme() {
  let saved = "light";
  try {
    saved = localStorage.getItem(STORAGE_THEME_KEY) || "light";
  } catch {
    saved = "light";
  }
  const apply = (mode) => {
    document.documentElement.classList.toggle("dark", mode === "dark");
    els.themeToggle.textContent = mode === "dark" ? "Giao diện sáng" : "Giao diện tối";
  };
  apply(saved);
  els.themeToggle.addEventListener("click", () => {
    const next = document.documentElement.classList.contains("dark") ? "light" : "dark";
    apply(next);
    try {
      localStorage.setItem(STORAGE_THEME_KEY, next);
    } catch {
      // ignore
    }
  });
}

function init() {
  initTheme();

  els.unreadOnlyCheckbox.addEventListener("change", () => {
    state.unreadOnly = els.unreadOnlyCheckbox.checked;
    renderToday();
  });

  els.navToday.addEventListener("click", () => switchView("today"));
  els.navHistory.addEventListener("click", () => switchView("history"));
  els.brandLink.addEventListener("click", (e) => {
    e.preventDefault();
    switchView("today");
  });

  loadTodayData();
}

init();
