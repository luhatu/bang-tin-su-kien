const STORAGE_READ_KEY = "bangtin_read_events_v1";
const STORAGE_THEME_KEY = "bangtin_theme_v1";
const DISPLAY_WINDOW_HOURS = 48;
const STALE_WARNING_HOURS = 18;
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
  official: "Nguồn chính thức",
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
  footerCount: document.getElementById("footerCount"),
  historyDatesBar: document.getElementById("historyDatesBar"),
  historyPagination: document.getElementById("historyPagination"),
  historyLoading: document.getElementById("historyLoading"),
  historyError: document.getElementById("historyError"),
  historyEvents: document.getElementById("historyEvents"),
};

/** Allow only http: and https: URLs to block javascript:/data: injection. */
function sanitizeUrl(rawUrl) {
  if (typeof rawUrl !== "string" || !rawUrl.trim()) {
    return null;
  }
  try {
    const parsed = new URL(rawUrl.trim(), window.location.origin);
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
  if (!isoStr || typeof isoStr !== "string") return "Không rõ thời gian";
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

/**
 * Keying read state by (event.id -> event.last_updated_at) ensures any
 * event receiving a new development automatically becomes unread again.
 */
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

  // Clean unboxed editorial kicker (Zero-pill discipline)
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
  kicker.appendChild(createEl("span", "meta-tabular", formatVnDateTime(evt.last_updated_at)));
  card.appendChild(kicker);

  // Headline & summary
  card.appendChild(createEl("h3", "card-headline", evt.headline));
  card.appendChild(createEl("p", "card-summary", evt.summary));

  // Featured detail block
  if (isFeatured && evt.detail && typeof evt.detail === "object") {
    const detailBlock = createEl("div", "detail-block");
    if (typeof evt.detail.summary === "string" && evt.detail.summary) {
      detailBlock.appendChild(createEl("p", "detail-summary", evt.detail.summary));
    }
    if (Array.isArray(evt.detail.key_points) && evt.detail.key_points.length > 0) {
      const ul = createEl("ul", "key-points");
      for (const kp of evt.detail.key_points) {
        if (typeof kp === "string" && kp.trim()) {
          ul.appendChild(createEl("li", "", kp));
        }
      }
      detailBlock.appendChild(ul);
    }
    if (typeof evt.detail.why_it_matters === "string" && evt.detail.why_it_matters) {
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
      ? `Các nguồn đưa tin (${evt.sources.length} liên kết · ${indCount} nguồn độc lập)`
      : `Các nguồn đưa tin (${evt.sources.length})`;
  srcDetails.appendChild(createEl("summary", "", srcSummaryText));

  const srcList = createEl("ul", "sources-list");
  let primaryHref = null;

  for (const s of evt.sources) {
    const li = createEl("li", "source-item");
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
      li.appendChild(a);
    } else {
      li.appendChild(createEl("span", "", s.name || "Nguồn tin"));
    }

    const tierText = TIER_LABELS[s.tier] || "Nguồn tin";
    const synText = s.syndicated_from ? ` · đăng lại (${s.syndicated_from})` : "";
    const timeText = s.published_at ? ` · ${formatVnDateTime(s.published_at)}` : "";
    li.appendChild(createEl("span", "source-meta", `${tierText}${synText}${timeText}`));
    srcList.appendChild(li);
  }
  srcDetails.appendChild(srcList);
  accordions.appendChild(srcDetails);
  card.appendChild(accordions);

  // Card footer actions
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

function renderTopicFilters() {
  els.topicFilters.textContent = "";
  for (const topic of TOPICS) {
    const btn = createEl(
      "button",
      `filter-chip${state.selectedTopic === topic ? " is-active" : ""}`,
      topic
    );
    btn.type = "button";
    btn.setAttribute("aria-pressed", String(state.selectedTopic === topic));
    btn.addEventListener("click", () => {
      state.selectedTopic = topic;
      renderTopicFilters();
      renderToday();
    });
    els.topicFilters.appendChild(btn);
  }
}

function renderStaleWarning(data) {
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

function renderToday() {
  const data = state.eventsData;
  if (!data) return;

  els.loadingState.hidden = true;
  els.errorState.hidden = true;
  els.lastUpdatedText.textContent = `Cập nhật lần cuối: ${formatVnDateTime(data.generated_at)}`;
  renderStaleWarning(data);

  const nowMs = Date.now();
  const windowMs = DISPLAY_WINDOW_HOURS * 60 * 60 * 1000;
  const readMap = loadReadMap();

  const recentEvents = data.events
    .filter((evt) => {
      const t = new Date(evt.last_updated_at || evt.first_seen_at).getTime();
      if (Number.isNaN(t)) return true;
      return nowMs - t <= windowMs;
    })
    .sort((a, b) => Number(b.score || 0) - Number(a.score || 0));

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
    const msg =
      recentEvents.length > 0 && state.unreadOnly
        ? "Bạn đã đọc hết các sự kiện phù hợp trong 48 giờ qua."
        : "Chưa có sự kiện nào đạt chuẩn trong khung thời gian hiện tại.";
    els.emptyState.appendChild(createEl("p", "", msg));
    if (recentEvents.length > 0 && state.unreadOnly) {
      const showAllBtn = createEl("button", "state-action-btn", "Hiển thị cả tin đã đọc");
      showAllBtn.type = "button";
      showAllBtn.addEventListener("click", () => {
        state.unreadOnly = false;
        els.unreadOnlyCheckbox.checked = false;
        renderToday();
      });
      els.emptyState.appendChild(showAllBtn);
    }
    els.emptyState.hidden = false;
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
}

async function loadTodayData() {
  els.loadingState.hidden = false;
  els.errorState.hidden = true;
  els.emptyState.hidden = true;
  try {
    const resp = await fetch(`./data/events.json?t=${Date.now()}`, { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    if (!validateEventsJson(data)) {
      throw new Error("Cấu trúc dữ liệu events.json không hợp lệ");
    }
    state.eventsData = data;
    renderToday();
  } catch (err) {
    els.loadingState.hidden = true;
    els.featuredSection.hidden = true;
    els.otherSection.hidden = true;
    els.errorState.textContent = `Không thể tải bảng tin: ${err instanceof Error ? err.message : "Lỗi không xác định"}`;
    els.errorState.hidden = false;
  }
}

function renderHistoryDates() {
  els.historyDatesBar.textContent = "";
  const dates = state.historyDates;
  if (!dates.length) {
    els.historyDatesBar.appendChild(createEl("p", "meta-text", "Chưa có dữ liệu lưu trữ theo ngày."));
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
  renderTopicFilters();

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
