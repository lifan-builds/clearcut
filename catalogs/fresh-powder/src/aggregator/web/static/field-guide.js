/* Progressive enhancement; links and forms remain usable without JavaScript. */
const form = document.getElementById("filters");
document.addEventListener("error", (event) => {
  const img = event.target;
  if (img instanceof HTMLImageElement && img.dataset.fallback) {
    img.hidden = true;
    if (img.nextElementSibling) img.nextElementSibling.hidden = false;
  }
}, true);
function showToast(message) {
  const box = document.getElementById("toast-container");
  if (!box) return;
  const toast = document.createElement("div");
  toast.className = "toast";
  toast.textContent = message;
  box.replaceChildren(toast);
  setTimeout(() => toast.remove(), 3500);
}
function readStorage(key) {
  try {
    return localStorage.getItem(key);
  } catch (err) {
    console.warn(`Unable to read ${key} from storage:`, err);
    return null;
  }
}
function readStorageJson(key, fallback) {
  const raw = readStorage(key);
  if (!raw) return fallback;
  try {
    return JSON.parse(raw);
  } catch (err) {
    console.warn(`Unable to parse ${key} from storage:`, err);
    return fallback;
  }
}
function writeStorage(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
    return true;
  } catch (err) {
    console.warn(`Unable to write ${key} to storage:`, err);
    return false;
  }
}
function refreshDeals() {
  if (!form.reportValidity()) return;
  if (window.htmx) htmx.trigger(form, "submit");
  else form.requestSubmit();
}
function resetAllFilters() {
  if (!form) return;
  for (const el of form.elements) {
    if (el.type === "checkbox") el.checked = false;
    else if (el.tagName === "SELECT") el.selectedIndex = 0;
    else if (el.tagName === "INPUT") el.value = "";
  }
  for (const input of form.querySelectorAll('input')) input.setCustomValidity('');
  refreshDeals();
}
document.querySelectorAll('.site-header nav a').forEach(link => {
  const path = new URL(link.href).pathname;
  if (path === location.pathname) link.setAttribute('aria-current', 'page');
  else if ((path === '/products' && /^\/(products|brands)\//.test(location.pathname)) ||
           (path === '/' && location.pathname.startsWith('/gear/')))
    link.setAttribute('aria-current', 'location');
});
document.addEventListener('click', event => {
  if (form && event.target.closest('[data-reset-filters]')) {
    event.preventDefault();
    resetAllFilters();
  }
});
if (form) {
  const clothing = form.elements.include_clothing;
  const category = form.elements.category;
  form.addEventListener('change', event => {
    if (event.target === category && category.selectedOptions[0]?.dataset.clothing)
      clothing.checked = true;
    if (event.target === clothing && !clothing.checked && category.selectedOptions[0]?.dataset.clothing)
      category.value = '';
  }, true);
  function validateRanges() {
    for (const [min, max] of [['min_price', 'max_price'], ['size_min', 'size_max']]) {
      const lower = form.elements[min], upper = form.elements[max];
      const invalid = lower.value && upper.value && Number(upper.value) > 0 && Number(lower.value) > Number(upper.value);
      upper.setCustomValidity(invalid ? 'The maximum must be at least the minimum.' : '');
    }
  }
  form.addEventListener('input', validateRanges, true);
  form.addEventListener('change', validateRanges, true);
  form.addEventListener('submit', validateRanges, true);
  document.body.addEventListener('htmx:beforeRequest', event => {
    if (event.detail.target?.id === 'deal-grid' || event.detail.elt.closest('.load-more-wrap'))
      document.getElementById('deal-grid').setAttribute('aria-busy', 'true');
  });
  document.body.addEventListener('htmx:afterRequest', () => {
    document.getElementById('deal-grid').setAttribute('aria-busy', 'false');
  });
  document.body.addEventListener("htmx:configRequest", (event) => {
    if (
      !form.contains(event.detail.elt) &&
      !event.detail.elt.closest(".load-more-wrap")
    )
      return;
    for (const [key, value] of Object.entries(event.detail.parameters)) {
      if (value === "") delete event.detail.parameters[key];
    }
    if (
      !event.detail.parameters.currency &&
      (event.detail.parameters.min_price ||
        event.detail.parameters.max_price ||
        event.detail.parameters.min_reference ||
        ["price_low", "price_high"].includes(event.detail.parameters.sort))
    ) {
      form.elements.currency.value = "USD";
      event.detail.parameters.currency = "USD";
    }
    document.getElementById("request-error").hidden = true;
  });
  document.body.addEventListener("htmx:beforeSwap", (event) => {
    if (event.detail.elt?.closest?.(".load-more-wrap") && !(event.detail.serverResponse || "").trim()) {
      event.detail.shouldSwap = false;
      document.getElementById("request-error").hidden = false;
    }
  });
  document.body.addEventListener("htmx:afterSwap", (event) => {
    if (event.detail.target.id !== "deal-grid") return;
    const params = new URLSearchParams();
    for (const [key, value] of new FormData(form)) {
      if (!value || value === "0") continue;
      if (key === "sort" && value === "discount_pct") continue;
      params.set(key, value);
    }
    history.replaceState(
      null,
      "",
      "/" + (params.size ? "?" + params.toString() : ""),
    );
    syncPresets();
    if (typeof syncSnowProfileChrome === "function") syncSnowProfileChrome();
  });
  for (const name of ["htmx:responseError", "htmx:sendError"])
    document.body.addEventListener(name, () => {
      document.getElementById("request-error").hidden = false;
    });
  document.querySelectorAll("[data-preset]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const settings = JSON.parse(btn.dataset.preset);
      const active = btn.getAttribute('aria-pressed') === 'true';
      for (const [key, value] of Object.entries(settings)) {
        const input = form.elements[key];
        if (input.type === "checkbox") input.checked = !active && Boolean(value);
        else input.value = active ? (key === 'sort' ? 'discount_pct' : key === 'min_discount' ? '0' : '') : value;
      }
      validateRanges();
      refreshDeals();
    }),
  );
  function syncPresets() {
    document.querySelectorAll("[data-preset]").forEach((btn) => {
      const active = Object.entries(JSON.parse(btn.dataset.preset)).every(
        ([key, value]) =>
          form.elements[key].type === "checkbox"
            ? form.elements[key].checked
            : form.elements[key].value === value,
      );
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    syncFilterChips();
  }
  function syncFilterChips() {
    const container = document.getElementById('active-filters');
    if (!container) return;
    const focusedFilter = container.contains(document.activeElement)
      ? document.activeElement.dataset.filter : null;
    const labels = {
      q: 'Search', category: 'Gear', brand: 'Brand', store: 'Store',
      currency: 'Currency', min_discount: 'Minimum discount',
      min_price: 'Min price', max_price: 'Max price', min_reference: 'Original price from', size: 'Size',
      year_from: 'Model year from', size_min: 'Length from', size_max: 'Length to', reviewed: 'Expert review available',
      include_clothing: 'Clothing & accessories included',
    };
    container.replaceChildren();
    for (const [name, label] of Object.entries(labels)) {
      const input = form.elements[name];
      if (!input.value || input.value === '0' || (input.type === 'checkbox' && !input.checked)) continue;
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'filter-chip';
      chip.dataset.filter = name;
      let value = input.tagName === 'SELECT' ? input.selectedOptions[0].textContent : input.value;
      if (name.startsWith('size_')) value += ' cm';
      if (name === 'min_price' || name === 'max_price' || name === 'min_reference') value += ' ' + (form.elements.currency.value || 'USD');
      const text = input.type === 'checkbox' ? label : `${label}: ${value}`;
      chip.setAttribute('aria-label', `Remove ${text}`);
      const caption = document.createElement('span');
      caption.textContent = text;
      const cross = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      cross.setAttribute('viewBox', '0 0 16 16');
      cross.setAttribute('aria-hidden', 'true');
      const path = document.createElementNS(cross.namespaceURI, 'path');
      path.setAttribute('d', 'm4 4 8 8M12 4l-8 8');
      cross.append(path);
      chip.append(caption, cross);
      chip.addEventListener('click', () => {
        if (input.type === 'checkbox') {
          input.checked = false;
          if (name === 'include_clothing' && category.selectedOptions[0]?.dataset.clothing) category.value = '';
        }
        else input.value = name === 'min_discount' ? '0' : '';
        validateRanges();
        syncPresets();
        // Removing a chip must not strand keyboard focus on the document body.
        (container.querySelector('button') || form.elements.q).focus({preventScroll: true});
        refreshDeals();
      });
      container.append(chip);
    }
    container.hidden = !container.childElementCount;
    document.getElementById('filter-summary').textContent = container.childElementCount
      ? `${container.childElementCount} selected` : '';
    if (focusedFilter) {
      const nextFocus = [...container.children].find(chip => chip.dataset.filter === focusedFilter);
      (nextFocus || container.querySelector('button') || form.elements.q).focus({preventScroll: true});
    }
  }
  syncPresets();
  const toggle = document.getElementById("view-toggle");
  toggle.addEventListener("click", () => {
    const compact = document
      .getElementById("deal-grid")
      .classList.toggle("compact-view");
    toggle.setAttribute("aria-pressed", String(compact));
    toggle.textContent = compact ? "Grid view" : "Compact view";
    writeStorage("fp-view", compact ? "compact" : "grid");
  });
  if (readStorage("fp-view") === "compact") toggle.click();
}
const siteHeader = document.querySelector(".site-header");
if (siteHeader) {
  const syncHeader = () => siteHeader.classList.toggle("is-scrolled", window.scrollY > 10);
  window.addEventListener("scroll", syncHeader, { passive: true });
  syncHeader();
}
document.addEventListener("click", async (event) => {
  const copyBtn = event.target.closest("[data-copy-url]");
  if (copyBtn) {
    const raw = copyBtn.dataset.copyUrl || "";
    const abs = raw.startsWith("/") ? `${location.origin}${raw}` : raw;
    try {
      await navigator.clipboard.writeText(abs);
      const original = copyBtn.textContent;
      copyBtn.textContent = "Copied";
      copyBtn.classList.add("is-copied");
      setTimeout(() => {
        copyBtn.textContent = original;
        copyBtn.classList.remove("is-copied");
      }, 1500);
      showToast("Feed URL copied.");
    } catch (_) {
      showToast("Copy the feed link directly.");
    }
    return;
  }
  const share = event.target.closest(".share-btn");
  if (share) {
    try {
      if (navigator.share)
        await navigator.share({
          title: share.dataset.name,
          url: share.dataset.url,
        });
      else {
        await navigator.clipboard.writeText(share.dataset.url);
        const label = share.querySelector(".share-label");
        if (label) {
          const original = label.textContent;
          share.classList.add("is-copied");
          label.textContent = "Copied";
          setTimeout(() => {
            share.classList.remove("is-copied");
            label.textContent = original;
          }, 1800);
        }
        showToast("Deal link copied.");
      }
    } catch (error) {
      if (error.name !== "AbortError")
        showToast("Use the product link to share this find.");
    }
  }
  const link = event.target.closest(".product-link");
  if (link && new URL(link.href).origin !== location.origin) {
    const card = link.closest(".deal-card, .retailer-offer");
    if (!card) return;
    window.fpTrack?.("click", {
      deal_url: card.dataset.href, deal_name: card.dataset.name,
      store: card.dataset.store, category: card.dataset.category,
    });
  }
});
const waitlist = document.getElementById("waitlist-form");
if (waitlist)
  waitlist.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = waitlist.querySelector("button");
    const feedback = waitlist.querySelector(".form-feedback");
    button.disabled = true;
    feedback.textContent = "Saving your place…";
    try {
      const response = await fetch("/waitlist", {
        method: "POST",
        body: new FormData(waitlist),
      });
      const result = await response.json().catch(() => {
        throw new Error('We could not connect. Please try again in a moment.');
      });
      if (!response.ok || !result.ok)
        throw new Error(result.error || "Please try again.");
      feedback.textContent =
        "You’re on the list. We’ll let you know when a spot opens.";
      waitlist.reset();
    } catch (error) {
      feedback.textContent =
        error.message || "Could not connect. Please try again.";
    } finally {
      button.disabled = false;
    }
  });

for (const form of document.querySelectorAll(".alert-signup")) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const feedback = form.querySelector(".form-feedback");
    const button = form.querySelector("button");
    button.disabled = true;
    feedback.textContent = "Saving your signup…";
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: { Accept: "application/json" },
      });
      const result = await response.json().catch(() => {
        throw new Error('We could not connect. Please try again in a moment.');
      });
      if (!response.ok || !result.ok)
        throw new Error(result.error || "Please try again.");
      feedback.textContent = result.message;
      if (result.removal_token) {
        const link = document.createElement("a");
        link.href =
          "/alerts/remove#" + encodeURIComponent(result.removal_token);
        link.textContent = " Save your private removal link.";
        feedback.append(link);
      }
      form.reset();
    } catch (error) {
      feedback.textContent =
        error.message || "Could not connect. Please try again.";
    } finally {
      button.disabled = false;
    }
  });
}
const removal = document.getElementById("removal-token");
if (removal && location.hash) {
  try { removal.value = decodeURIComponent(location.hash.slice(1)); }
  catch (_) { removal.value = ''; }
}


// Saved searches stay in this browser; they do not subscribe anyone to email.
if (form) {
  const savedBox = document.getElementById('saved-searches');
  const saveButton = document.getElementById('save-search');
  const storageKey = 'fp-saved-searches';
  const stored = readStorageJson(storageKey, []);
  let saved = Array.isArray(stored)
    ? stored.filter(item => item && typeof item.label === 'string'
      && typeof item.path === 'string' && item.path.startsWith('/?')).slice(0, 8)
    : [];
  function renderSaved() {
    const list = savedBox.querySelector('ul');
    list.replaceChildren();
    savedBox.hidden = saved.length === 0;
    saved.forEach((item, index) => {
      const row = document.createElement('li');
      const link = document.createElement('a');
      link.href = item.path;
      link.textContent = item.label;
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'text-link';
      remove.textContent = 'Remove';
      remove.setAttribute('aria-label', 'Remove saved search: ' + item.label);
      remove.addEventListener('click', () => {
        saved.splice(index, 1);
        writeStorage(storageKey, JSON.stringify(saved));
        renderSaved();
        saveButton.focus();
      });
      row.append(link, remove);
      list.append(row);
    });
  }
  saveButton.addEventListener('click', () => {
    if (!form.reportValidity()) return;
    const params = new URLSearchParams();
    for (const [key, value] of new FormData(form)) if (value && value !== '0') params.set(key, value);
    const path = '/?' + params.toString();
    const label = [form.elements.category.value || 'All gear', form.elements.size.value && 'Size ' + form.elements.size.value,
      form.elements.min_discount.value !== '0' && form.elements.min_discount.value + '%+ off',
      form.elements.q.value, form.elements.year_from.value && 'Model ' + form.elements.year_from.value + '+',
      form.elements.min_reference.value && 'Reference ' + form.elements.min_reference.value + '+ ' + (form.elements.currency.value || 'USD')].filter(Boolean).join(' · ');
    const next = [{path, label}, ...saved.filter(item => item.path !== path)].slice(0, 8);
    try {
      localStorage.setItem(storageKey, JSON.stringify(next));
      saved = next;
      renderSaved();
      showToast('Search saved. Find it under More filters.');
    } catch (_) { showToast('This browser could not save the search. Bookmark this page instead.'); }
  });
  renderSaved();
}

// Zero-login My Size profile persisted in localStorage + static RSS/JSON feed discovery.
let syncSnowProfileChrome = () => {};
(() => {
  const LOCKER_KEY = "clearcut-locker";
  const PROFILE_KEY = "clearcut-my-size:snow";
  const SIZE_ALIASES = {
    "xx-small": "xxs", xxsmall: "xxs", "2x-small": "xxs", "2xs": "xxs",
    "x-small": "xs", "extra-small": "xs", xsmall: "xs", extrasmall: "xs",
    small: "s", sm: "s", medium: "m", md: "m", large: "l", lg: "l",
    "extra-large": "xl", "x-large": "xl", xlarge: "xl", extralarge: "xl",
    "xx-large": "xxl", xxlarge: "xxl", "extra-extra-large": "xxl", "2x-large": "xxl", "2xl": "xxl",
    "xxx-large": "xxxl", xxxlarge: "xxxl", "3x-large": "xxxl", "3xl": "xxxl",
  };

  function normValue(raw) {
    return String(raw || "").trim().replace(/\s+/g, " ");
  }
  function normSizeKey(raw) {
    let v = normValue(raw).toLowerCase().replace(/\s+/g, "");
    v = v.replace(/^mondo(?=\d)/, "");
    v = v.replace(/(?<=\d)(?:mondopoint|mondo|mp)$/, "");
    v = v.replace(/^(\d{3})(?:(?:cm)?wide|wcm)$/, "$1w");
    v = v.replace(/(cm|mondo)$/, "");
    return SIZE_ALIASES[v] || v;
  }
  function feedSlug(raw) {
    return normSizeKey(raw).replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 64);
  }
  function parseSizes(raw) {
    const out = [];
    const seen = new Set();
    for (const part of String(raw || "").split(/[,|]+/)) {
      const cleaned = normValue(part);
      if (!cleaned) continue;
      const k = normSizeKey(cleaned);
      if (!k || seen.has(k)) continue;
      seen.add(k);
      out.push(cleaned);
      if (out.length >= 12) break;
    }
    return out;
  }
  function readProfile() {
    let values = [];
    const stored = readStorageJson(PROFILE_KEY, null);
    if (stored && Array.isArray(stored.values)) values = parseSizes(stored.values.join(","));
    if (!values.length) {
      const locker = readStorageJson(LOCKER_KEY, {}) || {};
      if (typeof locker.snow === "string" && locker.snow.trim()) values = parseSizes(locker.snow);
    }
    return values;
  }
  function writeProfile(values) {
    const clean = parseSizes((values || []).join(","));
    writeStorage(PROFILE_KEY, clean.length ? JSON.stringify({ values: clean }) : null);
    const locker = readStorageJson(LOCKER_KEY, {}) || {};
    if (clean.length) locker.snow = clean.join(", ");
    else delete locker.snow;
    writeStorage(LOCKER_KEY, JSON.stringify(locker));
    return clean;
  }
  function summarize(values) {
    if (!values.length) return "";
    if (values.length <= 2) return values.join(", ");
    return `${values[0]}, ${values[1]} +${values.length - 2}`;
  }
  function makeCrossSvg() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", "12");
    svg.setAttribute("height", "12");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", "m4 4 8 8M12 4l-8 8");
    path.setAttribute("stroke", "currentColor");
    path.setAttribute("stroke-width", "1.8");
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("fill", "none");
    svg.append(path);
    return svg;
  }

  const triggerBtn = document.getElementById("my-size-trigger");
  const triggerLabel = document.getElementById("my-size-trigger-label");
  const quickPill = document.getElementById("my-size-quick");
  const dialog = document.getElementById("my-size-dialog");
  const profileForm = document.getElementById("my-size-form");
  const closeBtn = document.getElementById("my-size-close");
  const clearBtn = document.getElementById("my-size-clear");
  const saveOnlyBtn = document.getElementById("my-size-save-only");
  const customInput = document.getElementById("profile-custom-input");
  const addBtn = document.getElementById("profile-add-btn");
  const selectedList = document.getElementById("profile-selected-list");
  const selectedCount = document.getElementById("profile-selected-count");
  const optionsGrid = document.getElementById("profile-options-grid");
  const feedsBox = document.getElementById("profile-feeds-list");

  let draft = readProfile();
  let feedManifest = null;
  let manifestLoaded = false;

  function activeSizeValue() {
    if (form?.elements.size) return form.elements.size.value || "";
    return new URLSearchParams(location.search).get("size") || "";
  }
  function isProfileApplied(values) {
    if (!values.length) return false;
    const active = parseSizes(activeSizeValue());
    return (
      active.length === values.length &&
      values.every((v) => active.some((a) => normSizeKey(a) === normSizeKey(v)))
    );
  }
  function applySizes(values, enabled) {
    const next = enabled && values.length ? values.join(",") : "";
    if (form?.elements.size) {
      form.elements.size.value = next;
      refreshDeals();
      syncSnowProfileChrome();
    } else {
      const qs = next ? `?${new URLSearchParams({ size: next }).toString()}` : "";
      location.href = `/${qs}`;
    }
  }

  syncSnowProfileChrome = () => {
    const savedValues = readProfile();
    const summary = summarize(savedValues);
    const applied = isProfileApplied(savedValues);
    if (triggerBtn && triggerLabel) {
      triggerBtn.classList.toggle("has-profile", Boolean(summary));
      triggerBtn.classList.toggle("is-active", applied);
      triggerLabel.textContent = summary ? `My Size · ${summary}` : "My Size";
    }
    if (quickPill) {
      if (summary) {
        quickPill.hidden = false;
        quickPill.textContent = applied ? `My Size: ${summary}` : `My Size · ${summary}`;
        quickPill.classList.toggle("active", applied);
        quickPill.setAttribute("aria-pressed", String(applied));
      } else {
        quickPill.hidden = true;
      }
    }
  };

  function renderProfileFeeds() {
    if (!feedsBox) return;
    feedsBox.replaceChildren();
    const rows = [
      {
        title: "All 24h price drops",
        meta: feedManifest ? `${feedManifest.all_drops?.count ?? 0} drops · ${feedManifest.new_lows?.count ?? 0} new lows` : "Full catalog drops",
        rss: "/feeds/drops.xml",
        json: "/feeds/drops.json",
      },
    ];
    const manifestBySlug = new Map();
    if (feedManifest && Array.isArray(feedManifest.profiles)) {
      for (const entry of feedManifest.profiles) manifestBySlug.set(entry.slug, entry);
    }
    for (const val of draft) {
      const s = feedSlug(val);
      if (!s) continue;
      const entry = manifestBySlug.get(s);
      if (feedManifest && !entry) continue;
      rows.push({
        title: `Size ${val} drops`,
        meta: entry
          ? `${entry.drop_count} drop${entry.drop_count === 1 ? "" : "s"} · ${entry.active_deals} active`
          : `Static size ${val} drop feed`,
        rss: entry ? entry.rss : `/feeds/sizes/${s}.xml`,
        json: entry ? entry.json : `/feeds/sizes/${s}.json`,
      });
    }
    for (const row of rows) {
      const el = document.createElement("div");
      el.className = "profile-feed-row";
      const copy = document.createElement("div");
      const strong = document.createElement("strong");
      strong.textContent = row.title;
      const sub = document.createElement("span");
      sub.textContent = row.meta;
      copy.append(strong, sub);
      const actions = document.createElement("div");
      actions.className = "feed-links";
      const rssLink = document.createElement("a");
      rssLink.className = "feed-pill";
      rssLink.href = row.rss;
      rssLink.textContent = "RSS";
      const jsonLink = document.createElement("a");
      jsonLink.className = "feed-pill";
      jsonLink.href = row.json;
      jsonLink.textContent = "JSON";
      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "feed-copy-btn";
      copyBtn.dataset.copyUrl = row.rss;
      copyBtn.textContent = "Copy";
      actions.append(rssLink, jsonLink, copyBtn);
      el.append(copy, actions);
      feedsBox.append(el);
    }
  }

  function renderDialog() {
    if (!selectedList) return;
    selectedList.replaceChildren();
    if (selectedCount) selectedCount.textContent = draft.length ? `${draft.length} selected` : "None selected";
    if (!draft.length) {
      const hint = document.createElement("span");
      hint.className = "profile-empty-hint";
      hint.textContent = "Pick one or more sizes below or add your exact ski, boot, or outerwear size.";
      selectedList.append(hint);
    } else {
      draft.forEach((val, idx) => {
        const pill = document.createElement("span");
        pill.className = "profile-selected-pill";
        const label = document.createElement("span");
        label.textContent = val;
        const remove = document.createElement("button");
        remove.type = "button";
        remove.setAttribute("aria-label", `Remove ${val}`);
        remove.append(makeCrossSvg());
        remove.addEventListener("click", () => {
          draft.splice(idx, 1);
          renderDialog();
        });
        pill.append(label, remove);
        selectedList.append(pill);
      });
    }
    if (optionsGrid) {
      const activeKeys = new Set(draft.map(normSizeKey));
      optionsGrid.querySelectorAll("[data-profile-value]").forEach((btn) => {
        const selected = activeKeys.has(normSizeKey(btn.dataset.profileValue));
        btn.classList.toggle("is-selected", selected);
        btn.setAttribute("aria-pressed", String(selected));
      });
    }
    renderProfileFeeds();
  }

  function addCustomValue() {
    if (!customInput) return;
    const incoming = parseSizes(customInput.value);
    if (!incoming.length) return;
    draft = parseSizes([...draft, ...incoming].join(","));
    customInput.value = "";
    renderDialog();
  }

  function loadManifestOnce() {
    if (manifestLoaded) return;
    manifestLoaded = true;
    fetch("/feeds/index.json", { headers: { Accept: "application/json" } })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data && typeof data === "object") {
          feedManifest = data;
          renderProfileFeeds();
        }
      })
      .catch(() => {});
  }

  triggerBtn?.addEventListener("click", () => {
    if (!dialog) {
      const savedValues = readProfile();
      applySizes(savedValues, Boolean(savedValues.length));
      return;
    }
    draft = readProfile();
    renderDialog();
    loadManifestOnce();
    dialog.showModal();
  });

  quickPill?.addEventListener("click", () => {
    const savedValues = readProfile();
    applySizes(savedValues, !isProfileApplied(savedValues));
  });

  optionsGrid?.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-profile-value]");
    if (!chip) return;
    const val = normValue(chip.dataset.profileValue);
    const key = normSizeKey(val);
    const idx = draft.findIndex((item) => normSizeKey(item) === key);
    if (idx >= 0) draft.splice(idx, 1);
    else if (draft.length < 12) draft.push(val);
    renderDialog();
  });

  addBtn?.addEventListener("click", addCustomValue);
  customInput?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      addCustomValue();
    }
  });
  closeBtn?.addEventListener("click", () => dialog?.close());
  dialog?.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  clearBtn?.addEventListener("click", () => {
    const previous = readProfile();
    draft = writeProfile([]);
    syncSnowProfileChrome();
    renderDialog();
    dialog?.close();
    if (isProfileApplied(previous)) applySizes([], false);
    showToast("My Size profile cleared.");
  });
  saveOnlyBtn?.addEventListener("click", () => {
    addCustomValue();
    draft = writeProfile(draft);
    syncSnowProfileChrome();
    dialog?.close();
    showToast("My Size profile saved in this browser.");
  });
  profileForm?.addEventListener("submit", () => {
    addCustomValue();
    const savedValues = writeProfile(draft);
    syncSnowProfileChrome();
    applySizes(savedValues, Boolean(savedValues.length));
  });

  form?.elements.size?.addEventListener("input", syncSnowProfileChrome);
  syncSnowProfileChrome();
})();
