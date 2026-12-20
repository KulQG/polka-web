async function createLibraryMap(container, options) {
  const maps = await import("./maps.js");
  return maps.createLibraryMap(container, options);
}
const get = (id) => document.getElementById(id);
const form = get("search");
const results = get("results");
const titleInput = get("title");
const authorInput = get("author");

const nextButton = get("next");
const availability = get("available-only");
const sorter = new Intl.Collator("ru", { numeric: true, sensitivity: "base" });
const editions = new Map();
let selectedLibrary = null;
let libraryDirectory = [];
let pickerMap, resultMap;
let mode = "list";
let mapBookKey = null;
let resultMarkers = [];
let fitMapPending = false;
let searchRequest;
let submitted;
let nextPage;
let total = 0;
let loading = false;
let message = "";
let renderQueued = false;

function node(tag, className, label) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (label !== undefined) item.textContent = label;
  return item;
}

function normalize(value) {
  return value
    .toLocaleLowerCase("ru")
    .replaceAll("ё", "е")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

function count(value, words) {
  const rule = new Intl.PluralRules("ru").select(value);
  return `${value} ${words[rule] ?? words.many}`;
}

function editionCount(value) {
  return count(value, { one: "издание", few: "издания", many: "изданий" });
}

function groupCount(value) {
  return count(value, { one: "книга", few: "книги", many: "книг" });
}

async function json(url, signal) {
  const response = await fetch(url, { signal });
  if (!response.ok) throw new Error("Каталог не ответил");
  return response.json();
}

function getGroups() {
  const works = new Map();
  for (const edition of editions.values()) {
    const key = `${normalize(edition.workTitle)}|${normalize(edition.author)}`;
    if (!works.has(key))
      works.set(key, {
        key,
        title: edition.workTitle,
        author: edition.author,
        editions: [],
        branches: new Map(),
      });
    const work = works.get(key);
    work.editions.push(edition);
    for (const branch of edition.holdings ?? []) {
      if (!work.branches.has(branch.key))
        work.branches.set(branch.key, {
          id: branch.id,
          address: branch.address,
          district: branch.district,
          parts: [],
        });
      work.branches.get(branch.key).parts.push({ branch, edition });
    }
  }
  const query = normalize(submitted?.title ?? "");
  const relevance = (work) => {
    const title = normalize(work.title);
    if (!query || title === query) return 0;
    if (title.startsWith(query)) return 1;
    return title.includes(query) ? 2 : 3;
  };
  return [...works.values()].sort(
    (a, b) => relevance(a) - relevance(b) || sorter.compare(a.title, b.title),
  );
}

function showBranch(location) {
  const free = location.parts.reduce(
    (sum, { branch }) => sum + (branch.available ?? 0),
    0,
  );
  const knownFund = location.parts.every(
    ({ branch }) => branch.funded !== null,
  );
  const funded = location.parts.reduce(
    (sum, { branch }) => sum + (branch.funded ?? 0),
    0,
  );
  const unknown = location.parts.some(
    ({ branch }) => branch.available === null,
  );
  const line = node("details", "branch");
  const header = node("summary", "branch-summary");
  const place = node("span", "place");
  place.append(node("strong", "", location.address || "Адрес не указан"));
  if (location.district) place.append(node("span", "muted", location.district));
  const stats = node("span", "branch-stats");
  const label = free
    ? unknown
      ? `Свободно ≥ ${free}`
      : `Свободно ${free}`
    : unknown
      ? "Наличие уточняется"
      : "Свободных нет";
  stats.append(node("span", free ? "badge free" : "badge", label));
  if (knownFund) stats.append(node("span", "muted", `В фонде ${funded}`));
  header.append(place, stats);
  const body = node("ul", "branch-details");
  const parts = availability.checked
    ? location.parts.filter(({ branch }) => branch.available > 0)
    : location.parts;
  for (const { branch, edition } of parts) {
    const row = node("li");
    const link = node(
      "a",
      "",
      [edition.publisher, edition.year].filter(Boolean).join(" · ") ||
        edition.title,
    );
    link.href = edition.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const time = branch.timestamp ? ` · ${branch.timestamp}` : "";
    const status =
      branch.available === null
        ? "Нет данных о наличии"
        : `Свободно ${branch.available}${time}`;
    row.append(
      link,
      node("span", "muted", [branch.name, status].filter(Boolean).join(" · ")),
    );
    body.append(row);
  }
  line.append(header, body);
  return line;
}

function showWork(work, branches) {
  const article = node("article", "work");
  const pending = work.editions.filter(
    (item) => !item.holdings && !item.error,
  ).length;
  const failed = work.editions.filter((item) => item.error).length;
  const header = node("div", "work-header");
  const icon = node("div", "work-icon");
  icon.setAttribute("aria-hidden", "true");
  icon.append(node("i"));
  const heading = node("div");
  heading.append(node("h3", "", work.title));
  if (work.author) heading.append(node("p", "muted", work.author));
  header.append(icon, heading);
  const meta = node("details", "editions");
  meta.append(node("summary", "", editionCount(work.editions.length)));
  const list = node("ul", "editions-list");
  for (const edition of [...work.editions].sort((a, b) =>
    sorter.compare(b.year, a.year),
  )) {
    const row = node("li");
    const link = node(
      "a",
      "",
      [edition.year, edition.publisher].filter(Boolean).join(" · ") ||
        edition.title,
    );
    link.href = edition.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    row.append(link, node("span", "muted", edition.title));
    list.append(row);
  }
  meta.append(list);
  meta.dataset.detail = `editions:${work.key}`;
  article.append(header, meta);
  const extraBranches = node("details", "all-branches");
  extraBranches.dataset.detail = `all-branches:${work.key}`;
  extraBranches.append(node("summary", "", `Все адреса (${branches.length})`));
  for (const [index, [key, branch]] of branches.entries()) {
    const detail = showBranch(branch);
    detail.dataset.detail = `branch:${work.key}|${key}`;
    (index < 3 ? article : extraBranches).append(detail);
  }
  if (branches.length > 3) article.append(extraBranches);
  if (pending || failed || !branches.length) {
    let note = "Для этих изданий каталог не указал филиалы.";
    if (pending) note = `Проверяем филиалы для ${editionCount(pending)}…`;
    else if (failed)
      note = `Данные о филиалах не загрузились для ${editionCount(failed)}.`;
    article.append(node("p", "work-note", note));
  }
  return article;
}

function render() {
  renderQueued = false;
  const works = getGroups();
  get("map-mode").disabled = works.length === 0;
  get("loading-bar").hidden = !loading;
  if (mode === "map") renderMap(works.find((work) => work.key === mapBookKey));
  const open = new Set(
    [...results.querySelectorAll("details[open]")].map(
      (detail) => detail.dataset.detail,
    ),
  );
  const focused =
    document.activeElement?.closest?.("summary")?.parentElement?.dataset.detail;
  const cards = [];
  for (const work of works) {
    const branches = [...work.branches.entries()]
      .filter(
        ([, branch]) =>
          !availability.checked ||
          branch.parts.some(({ branch }) => branch.available > 0),
      )
      .sort(([, a], [, b]) => {
        const free = (branch) =>
          branch.parts.some(({ branch }) => branch.available > 0);
        return (
          Number(free(b)) - Number(free(a)) ||
          sorter.compare(a.address, b.address)
        );
      });
    if (!availability.checked || branches.length)
      cards.push(showWork(work, branches));
  }

  const visibleWorks = cards.length;
  get("results-section").classList.toggle(
    "single-column",
    mode === "list" && visibleWorks <= 1,
  );
  if (!visibleWorks && !loading && !message) {
    const blank =
      availability.checked && editions.size
        ? "Среди проверенных изданий свободных экземпляров не найдено."
        : nextPage
          ? "На этой странице совпадений нет. Можно проверить следующую."
          : "Книги по этому запросу не найдены.";
    cards.push(node("p", "empty", blank));
  }
  results.replaceChildren(...cards);
  for (const detail of results.querySelectorAll("details")) {
    if (open.has(detail.dataset.detail)) detail.open = true;
    if (focused && focused === detail.dataset.detail)
      detail.firstElementChild.focus({ preventScroll: true });
  }
  const checked = [...editions.values()].filter(
    (item) => item.holdings || item.error,
  ).length;
  const parts = [];
  if (mode === "map") {
    parts.push(
      resultMarkers.length
        ? `Библиотек со свободными экземплярами: ${resultMarkers.length}`
        : loading
          ? "Проверяем наличие выбранной книги…"
          : "Свободных экземпляров выбранной книги нет.",
    );
  }
  if (editions.size) {
    if (mode !== "map")
      parts.push(
        availability.checked
          ? `Со свободными экземплярами: ${visibleWorks} из ${works.length}`
          : `${groupCount(works.length)} · ${editionCount(editions.size)}`,
      );
    if (nextPage && total > editions.size)
      parts.push(`В выдаче каталога ${editionCount(total)}`);
  }
  if (loading)
    parts.push(
      editions.size && checked < editions.size
        ? `Проверяем наличие · ${checked} из ${editions.size}`
        : "Запрашиваем каталог…",
    );
  if (message) parts.push(message);
  const status = get("status");
  const label = parts.join(" · ");
  if (status.textContent !== label) status.textContent = label;
  status.classList.toggle("error", Boolean(message));
  get("pagination").hidden = !nextPage;
  get("map-next").hidden = !nextPage;
  get("map-next").disabled = loading;
  nextButton.disabled = loading;
}

function queueRender() {
  if (renderQueued) return;
  renderQueued = true;
  requestAnimationFrame(render);
}

function accept(event) {
  if (event.type === "results") {
    for (const edition of event.editions) {
      if (!editions.has(edition.id)) editions.set(edition.id, edition);
    }
    total = event.total;
    nextPage = event.nextPage;
  } else if (event.type === "holding") {
    const edition = editions.get(event.id);
    if (edition)
      Object.assign(edition, { holdings: event.holdings, error: event.error });
  } else if (event.type === "error") {
    message = event.message;
  }
  queueRender();
}

async function fetchPage(page) {
  searchRequest?.abort();
  const controller = new AbortController();
  searchRequest = controller;
  loading = true;
  message = "";
  queueRender();
  try {
    const response = await fetch(
      `/api/search?${new URLSearchParams({ ...submitted, page })}`,
      { signal: controller.signal },
    );
    if (!response.ok) throw new Error((await response.json()).message);
    const reader = response.body
      .pipeThrough(new TextDecoderStream())
      .getReader();
    let buffer = "";
    let finished = false;
    while (true) {
      const { value, done } = await reader.read();
      if (done || controller.signal.aborted) break;
      buffer += value;
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines) {
        if (!line) continue;
        const event = JSON.parse(line);
        finished ||= event.type === "done" || event.type === "error";
        accept(event);
      }
    }
    if (!finished && !controller.signal.aborted)
      throw new Error("Загрузка прервалась. Попробуйте ещё раз.");
  } catch (error) {
    if (!controller.signal.aborted)
      message =
        error instanceof TypeError
          ? "Сервер недоступен. Попробуйте ещё раз."
          : error.message;
  } finally {
    if (searchRequest === controller) {
      loading = false;
      queueRender();
    }
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const title = titleInput.value.trim();
  const author = authorInput.value.trim();
  if (!title && !author) {
    titleInput.setCustomValidity("Введите название книги или автора.");
    titleInput.reportValidity();
    return;
  }
  submitted = { title, author };
  if (selectedLibrary) submitted.libraryId = selectedLibrary.id;
  saveDraft();
  setFilters(false);
  document.activeElement?.blur();
  setMode("list");
  get("welcome").hidden = true;
  editions.clear();
  nextPage = null;
  get("results-section").hidden = false;
  void fetchPage(1);
});

for (const input of [titleInput, authorInput])
  input.addEventListener("input", () => titleInput.setCustomValidity(""));
availability.addEventListener("change", queueRender);
nextButton.addEventListener("click", () => {
  if (nextPage && !loading) void fetchPage(nextPage);
});

function setFilters(open) {
  get("filter-panel").classList.toggle("open", open);
  get("filter-panel").inert = !open;
  get("filter-toggle").setAttribute("aria-expanded", String(open));
  get("filter-toggle").setAttribute(
    "aria-label",
    open ? "Свернуть фильтры" : "Фильтры",
  );
}
get("filter-toggle").addEventListener("click", () =>
  setFilters(get("filter-toggle").getAttribute("aria-expanded") !== "true"),
);
function libraryName(library) {
  const name = library?.name?.trim() || "";
  return /^\d+\s*[:：]\s*ф?\d+$/iu.test(name) ? "" : name;
}
function updateLibraryLabel() {
  get("library-button").textContent = selectedLibrary
    ? [selectedLibrary.address, libraryName(selectedLibrary)]
        .filter(Boolean)
        .join(" · ")
    : "Выбрать на карте ↗";
  get("clear-library").hidden = !selectedLibrary;
  get("filter-toggle").querySelector(".filter-dot").hidden =
    !selectedLibrary && !authorInput.value.trim();
}
get("clear-library").addEventListener("click", () => {
  selectedLibrary = null;
  updateLibraryLabel();
  saveDraft();
});
authorInput.addEventListener("input", () => {
  updateLibraryLabel();
  saveDraft();
});
titleInput.addEventListener("input", saveDraft);
function saveDraft() {
  try {
    sessionStorage.setItem(
      "polka-draft",
      JSON.stringify({
        title: titleInput.value,
        author: authorInput.value,
        library: selectedLibrary,
      }),
    );
  } catch {}
}
try {
  const draft = JSON.parse(sessionStorage.getItem("polka-draft") || "null");
  if (draft) {
    titleInput.value = draft.title || "";
    authorInput.value = draft.author || "";
    selectedLibrary = draft.library || null;
    updateLibraryLabel();
  }
} catch {}
for (const dialog of document.querySelectorAll("dialog")) {
  dialog
    .querySelector(".close")
    .addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) {
      const rect = dialog.getBoundingClientRect();
      if (
        event.clientX < rect.left ||
        event.clientX > rect.right ||
        event.clientY < rect.top ||
        event.clientY > rect.bottom
      )
        dialog.close();
    }
  });
}
function choice(title, subtitle, action) {
  const button = node("button", "choice");
  button.type = "button";
  button.append(node("strong", "", title));
  if (subtitle) button.append(node("span", "", subtitle));
  button.addEventListener("click", action);
  return button;
}
function setMode(value) {
  mode = value;
  for (const name of ["list", "map"]) {
    get(`${name}-mode`).classList.toggle("active", name === value);
    get(`${name}-mode`).setAttribute("aria-pressed", String(name === value));
  }
  get("list-panel").hidden = value !== "list";
  get("map-panel").hidden = value !== "map";
  document.querySelector(".availability").hidden = value === "map";
  if (value === "map") resultMap?.resize();
}
get("list-mode").addEventListener("click", () => {
  setMode("list");
  queueRender();
});
get("map-mode").addEventListener("click", () => {
  const choices = getGroups().map((work) =>
    choice(work.title, work.author, async () => {
      get("book-dialog").close();
      mapBookKey = work.key;
      fitMapPending = true;
      setMode("map");
      get("map-title").textContent = work.title;
      if (!resultMap) {
        try {
          resultMap = await createLibraryMap(get("result-map"), {
            mode: "results",
            onSelect: (marker) => showMapAddresses([marker]),
            onError: () => {
              get("result-map").textContent =
                "Карта недоступна. Адреса доступны по кнопке ниже.";
            },
          });
        } catch {
          get("result-map").textContent =
            "Карта недоступна. Адреса доступны по кнопке ниже.";
        }
      }
      queueRender();
    }),
  );
  get("book-choices").replaceChildren(...choices);
  get("book-dialog").showModal();
});
function renderMap(work) {
  get("map-title").textContent = work?.title || "";
  const markers = new Map();
  for (const edition of work?.editions || []) {
    for (const holding of edition.holdings || []) {
      if (!(holding.available > 0)) continue;
      const directory = libraryDirectory.find((item) => item.id === holding.id);
      const previous = markers.get(holding.id);
      markers.set(holding.id, {
        ...directory,
        ...holding,
        latitude: holding.latitude ?? directory?.latitude,
        longitude: holding.longitude ?? directory?.longitude,
        count: (previous?.count || 0) + holding.available,
      });
    }
  }
  resultMarkers = [...markers.values()];
  resultMap?.setMarkers(resultMarkers);
  if (fitMapPending && !loading && resultMarkers.length && resultMap) {
    resultMap.fit(resultMarkers);
    fitMapPending = false;
  }
  get("map-addresses").textContent = resultMarkers.length
    ? `Адреса · ${resultMarkers.length}`
    : "Свободных экземпляров нет";
  get("map-addresses").disabled = !resultMarkers.length;
}
function showMapAddresses(markers = resultMarkers) {
  const single = markers.length === 1;
  const bookTitle =
    getGroups().find((work) => work.key === mapBookKey)?.title ||
    get("map-title").textContent;
  get("addresses-title").textContent = single
    ? markers[0].address
    : "Библиотеки со свободными экземплярами";
  get("address-choices").replaceChildren(
    ...markers.map((marker) =>
      choice(
        single ? bookTitle : marker.address || "Адрес не указан",
        [
          libraryName(marker),
          marker.district,
          count(marker.count, {
            one: "свободный экземпляр",
            few: "свободных экземпляра",
            many: "свободных экземпляров",
          }),
        ]
          .filter(Boolean)
          .join(" · "),
        () => {
          get("addresses-dialog").close();
          resultMap?.fit([marker]);
        },
      ),
    ),
  );
  get("addresses-dialog").showModal();
}
get("map-addresses").addEventListener("click", () => showMapAddresses());
get("map-next").addEventListener("click", () => {
  if (nextPage && !loading) void fetchPage(nextPage);
});
async function loadLibraries() {
  const data = await json("/api/libraries");
  libraryDirectory = Array.isArray(data) ? data : data.libraries;
  return libraryDirectory;
}
get("library-button").addEventListener("click", async () => {
  get("library-dialog").showModal();
  get("library-list").hidden = true;
  get("library-map").hidden = false;
  try {
    if (!libraryDirectory.length) await loadLibraries();
    const select = (library) => {
      selectedLibrary = library;
      updateLibraryLabel();
      saveDraft();
      get("library-dialog").close();
    };
    get("library-list").replaceChildren(
      ...libraryDirectory.map((library) =>
        choice(
          library.address,
          [libraryName(library), library.district].filter(Boolean).join(" · "),
          () => select(library),
        ),
      ),
    );
    get("library-status").textContent =
      "Нажмите на точку, чтобы выбрать библиотеку";
    if (!pickerMap)
      pickerMap = await createLibraryMap(get("library-map"), {
        mode: "picker",
        onSelect: select,
        onError: () => {
          get("library-status").textContent =
            "Карта недоступна. Выберите библиотеку из списка.";
          get("library-list").hidden = false;
          get("library-map").hidden = true;
        },
      });
    pickerMap.setMarkers(libraryDirectory);
    pickerMap.resize();
    pickerMap.fit(libraryDirectory);
  } catch {
    get("library-status").textContent = libraryDirectory.length
      ? "Карта недоступна. Выберите библиотеку из списка."
      : "Библиотеки не загрузились. Закройте окно и попробуйте ещё раз.";
    get("library-list").hidden = false;
    get("library-map").hidden = true;
  }
});
get("library-list-toggle").addEventListener("click", () => {
  const showList = get("library-list").hidden;
  get("library-list").hidden = !showList;
  get("library-map").hidden = showList;
  get("library-list-toggle").textContent = showList
    ? "Показать карту"
    : "Список библиотек";
  if (!showList) pickerMap?.resize();
});
void loadLibraries().catch(() => {});
let runningVersion = document.querySelector(
  'meta[name="polka-version"]',
)?.content;
let dismissedVersion = null;
async function checkVersion(manual = false) {
  const button = get("check-updates");
  try {
    const response = await fetch("/api/version", { cache: "no-store" });
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (!runningVersion || runningVersion.includes("__POLKA")) {
      runningVersion = data.version;
    }
    const changed = data.version && data.version !== runningVersion;
    get("update-notice").hidden =
      !changed || (!manual && data.version === dismissedVersion);
    if (manual)
      button.textContent = changed
        ? "Новая версия готова к обновлению"
        : "У вас последняя версия";
  } catch {
    if (manual)
      button.textContent = "Не удалось проверить. Попробовать ещё раз";
  }
}
get("check-updates").addEventListener("click", () => void checkVersion(true));
get("apply-update").addEventListener("click", () => {
  saveDraft();
  try {
    if (submitted) sessionStorage.setItem("polka-resume", "1");
  } catch {}
  location.reload();
});
get("dismiss-update").addEventListener("click", async () => {
  get("update-notice").hidden = true;
  try {
    dismissedVersion = (await json("/api/version")).version;
  } catch {}
});
setInterval(() => void checkVersion(), 300000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) void checkVersion();
});
void checkVersion();
try {
  if (sessionStorage.getItem("polka-resume")) {
    sessionStorage.removeItem("polka-resume");
    if (titleInput.value || authorInput.value) form.requestSubmit();
  }
} catch {}
function syncViewport() {
  const viewport = window.visualViewport;
  if (!viewport || viewport.scale === 1) {
    document.documentElement.style.setProperty(
      "--viewport-height",
      `${viewport?.height || innerHeight}px`,
    );
  }
}
window.visualViewport?.addEventListener("resize", syncViewport);
window.addEventListener("resize", syncViewport);
syncViewport();
