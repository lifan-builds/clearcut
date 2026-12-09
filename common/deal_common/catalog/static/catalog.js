"use strict";
(() => {
  const slug = document.body.dataset.catalog || "";
  const profileParam = document.body.dataset.lockerParam || "size";
  const profileLabel = document.body.dataset.profileLabel || "My Size";
  const feedBucket = document.body.dataset.feedBucket || "sizes";
  const LOCKER_KEY = "clearcut-locker";
  const PROFILE_KEY = `clearcut-my-size:${slug}`;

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

  function valueKey(raw) {
    return profileParam === "platform" ? normValue(raw).toLowerCase() : normSizeKey(raw);
  }

  function feedSlug(raw) {
    const base = profileParam === "platform" ? normValue(raw).toLowerCase() : normSizeKey(raw);
    return base.replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 64);
  }

  function parseList(raw) {
    const out = [];
    const seen = new Set();
    for (const part of String(raw || "").split(/[,|]+/)) {
      const cleaned = normValue(part);
      if (!cleaned) continue;
      const k = valueKey(cleaned);
      if (!k || seen.has(k)) continue;
      seen.add(k);
      out.push(cleaned);
      if (out.length >= 12) break;
    }
    return out;
  }

  function readStorageJson(storageKey, fallback) {
    try {
      const raw = localStorage.getItem(storageKey);
      return raw ? JSON.parse(raw) : fallback;
    } catch (err) {
      console.warn(`Unable to read ${storageKey} from storage:`, err);
      return fallback;
    }
  }

  function readProfile() {
    let values = [];
    let format = "";
    const stored = readStorageJson(PROFILE_KEY, null);
    if (stored && typeof stored === "object") {
      values = parseList(Array.isArray(stored.values) ? stored.values.join(",") : "");
      format = typeof stored.format === "string" ? normValue(stored.format) : "";
    }
    if (!values.length) {
      const locker = readStorageJson(LOCKER_KEY, {}) || {};
      if (typeof locker[slug] === "string" && locker[slug].trim()) {
        values = parseList(locker[slug]);
      }
    }
    return { values, format };
  }

  function writeProfile(profile) {
    const clean = {
      values: parseList((profile.values || []).join(",")),
      format: normValue(profile.format || ""),
    };
    try {
      if (clean.values.length || clean.format) {
        localStorage.setItem(PROFILE_KEY, JSON.stringify(clean));
      } else {
        localStorage.removeItem(PROFILE_KEY);
      }
      const locker = readStorageJson(LOCKER_KEY, {}) || {};
      if (clean.values.length) locker[slug] = clean.values.join(", ");
      else delete locker[slug];
      localStorage.setItem(LOCKER_KEY, JSON.stringify(locker));
    } catch (err) {
      console.warn("Unable to persist profile to storage:", err);
    }
    return clean;
  }

  function copyText(text, btn) {
    if (!navigator.clipboard) return;
    const abs = text.startsWith("/") ? `${location.origin}${text}` : text;
    navigator.clipboard.writeText(abs).then(() => {
      if (!btn) return;
      const original = btn.textContent;
      btn.textContent = "Copied";
      btn.classList.add("is-copied");
      setTimeout(() => {
        btn.textContent = original;
        btn.classList.remove("is-copied");
      }, 1500);
    }).catch(() => {});
  }

  document.addEventListener("click", (event) => {
    const copyBtn = event.target.closest("[data-copy-url]");
    if (copyBtn) copyText(copyBtn.dataset.copyUrl || "", copyBtn);
  });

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
  const formatGrid = document.getElementById("profile-format-grid");
  const feedsBox = document.getElementById("profile-feeds-list");

  let draft = readProfile();
  let feedManifest = null;
  let manifestLoaded = false;

  function currentUrlMatches(profile) {
    const params = new URLSearchParams(location.search);
    const activeValues = parseList(params.get(profileParam) || "");
    const activeFormat = normValue(params.get("format") || "");
    if (!profile.values.length && !profile.format) return false;
    const keysMatch =
      activeValues.length === profile.values.length &&
      profile.values.every((v) => activeValues.some((a) => valueKey(a) === valueKey(v)));
    const formatMatches = !profile.format || activeFormat === profile.format;
    return keysMatch && formatMatches;
  }

  function applyProfileNavigation(profile, enabled) {
    const params = new URLSearchParams(location.search);
    params.delete("page");
    if (enabled && (profile.values.length || profile.format)) {
      if (profile.values.length) params.set(profileParam, profile.values.join(","));
      else params.delete(profileParam);
      if (profile.format) params.set("format", profile.format);
    } else {
      params.delete(profileParam);
      if (profile.format && params.get("format") === profile.format) params.delete("format");
    }
    const qs = params.toString();
    location.href = qs ? `/?${qs}#deals` : "/#deals";
  }

  function summarizeProfile(profile) {
    const parts = [...profile.values];
    if (profile.format) parts.push(profile.format);
    if (!parts.length) return "";
    if (parts.length <= 2) return parts.join(", ");
    return `${parts[0]}, ${parts[1]} +${parts.length - 2}`;
  }

  function syncChrome() {
    const saved = readProfile();
    const summary = summarizeProfile(saved);
    const isApplied = currentUrlMatches(saved);
    if (triggerBtn && triggerLabel) {
      triggerBtn.classList.toggle("has-profile", Boolean(summary));
      triggerBtn.classList.toggle("is-active", isApplied);
      triggerLabel.textContent = summary ? `${profileLabel} · ${summary}` : profileLabel;
    }
    if (quickPill) {
      if (summary) {
        quickPill.hidden = false;
        quickPill.textContent = isApplied ? `${profileLabel}: ${summary}` : `Filter: ${summary}`;
        quickPill.classList.toggle("is-active", isApplied);
        quickPill.setAttribute("aria-pressed", String(isApplied));
      } else {
        quickPill.hidden = true;
      }
    }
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
    for (const val of draft.values) {
      const s = feedSlug(val);
      if (!s) continue;
      const entry = manifestBySlug.get(s);
      if (feedManifest && !entry) continue;
      rows.push({
        title: `${val} drops`,
        meta: entry
          ? `${entry.drop_count} drop${entry.drop_count === 1 ? "" : "s"} · ${entry.active_deals} active`
          : `Static ${val} drop feed`,
        rss: entry ? entry.rss : `/feeds/${feedBucket}/${s}.xml`,
        json: entry ? entry.json : `/feeds/${feedBucket}/${s}.json`,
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
    if (selectedCount) {
      const total = draft.values.length + (draft.format ? 1 : 0);
      selectedCount.textContent = total ? `${total} selected` : "None selected";
    }
    if (!draft.values.length) {
      const hint = document.createElement("span");
      hint.className = "profile-empty-hint";
      hint.textContent = profileParam === "platform"
        ? "Pick your battery platforms below or type one to save."
        : "Pick one or more sizes below or add your exact size.";
      selectedList.append(hint);
    } else {
      draft.values.forEach((val, idx) => {
        const pill = document.createElement("span");
        pill.className = "profile-selected-pill";
        const label = document.createElement("span");
        label.textContent = val;
        const remove = document.createElement("button");
        remove.type = "button";
        remove.setAttribute("aria-label", `Remove ${val}`);
        remove.append(makeCrossSvg());
        remove.addEventListener("click", () => {
          draft.values.splice(idx, 1);
          renderDialog();
        });
        pill.append(label, remove);
        selectedList.append(pill);
      });
    }
    if (optionsGrid) {
      const activeKeys = new Set(draft.values.map(valueKey));
      optionsGrid.querySelectorAll("[data-profile-value]").forEach((btn) => {
        const selected = activeKeys.has(valueKey(btn.dataset.profileValue));
        btn.classList.toggle("is-selected", selected);
        btn.setAttribute("aria-pressed", String(selected));
      });
    }
    if (formatGrid) {
      formatGrid.querySelectorAll("[data-format-value]").forEach((btn) => {
        const selected = (btn.dataset.formatValue || "") === draft.format;
        btn.classList.toggle("is-selected", selected);
        btn.setAttribute("aria-pressed", String(selected));
      });
    }
    renderProfileFeeds();
  }

  function addCustomValue() {
    if (!customInput) return;
    const incoming = parseList(customInput.value);
    if (!incoming.length) return;
    draft.values = parseList([...draft.values, ...incoming].join(","));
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
      const saved = readProfile();
      if (saved.values.length || saved.format) applyProfileNavigation(saved, true);
      else location.href = "/#deals";
      return;
    }
    draft = readProfile();
    renderDialog();
    loadManifestOnce();
    dialog.showModal();
  });

  quickPill?.addEventListener("click", () => {
    const saved = readProfile();
    applyProfileNavigation(saved, !currentUrlMatches(saved));
  });

  optionsGrid?.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-profile-value]");
    if (!chip) return;
    const val = normValue(chip.dataset.profileValue);
    const key = valueKey(val);
    const idx = draft.values.findIndex((item) => valueKey(item) === key);
    if (idx >= 0) draft.values.splice(idx, 1);
    else if (draft.values.length < 12) draft.values.push(val);
    renderDialog();
  });

  formatGrid?.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-format-value]");
    if (!chip) return;
    draft.format = normValue(chip.dataset.formatValue || "");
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
    draft = writeProfile({ values: [], format: "" });
    syncChrome();
    renderDialog();
    dialog?.close();
    if (currentUrlMatches(previous)) applyProfileNavigation(previous, false);
  });

  saveOnlyBtn?.addEventListener("click", () => {
    addCustomValue();
    draft = writeProfile(draft);
    syncChrome();
    dialog?.close();
  });

  profileForm?.addEventListener("submit", () => {
    addCustomValue();
    const saved = writeProfile(draft);
    syncChrome();
    applyProfileNavigation(saved, Boolean(saved.values.length || saved.format));
  });

  syncChrome();

  const button = document.getElementById("save-search");
  if (!button) return;
  const container = document.getElementById("saved-searches");
  const status = document.getElementById("save-status");
  const key = `deal-aggregator:${slug}:searches`;
  const allowed = new Set(["q", "category", "brand", "store", "size", "format", "platform", "min_reference", "max_price", "min_discount", "stock", "sort"]);
  const parsedSaved = readStorageJson(key, []);
  let saved = Array.isArray(parsedSaved)
    ? parsedSaved.filter((item) => item && typeof item.query === "string" && typeof item.label === "string").slice(0, 8)
    : [];
  function safeQuery(query) {
    const params = new URLSearchParams(query);
    for (const name of [...params.keys()]) if (!allowed.has(name)) params.delete(name);
    return params.toString();
  }
  function persist() {
    try {
      localStorage.setItem(key, JSON.stringify(saved));
      return true;
    } catch {
      status.textContent = "Browser storage is unavailable.";
      return false;
    }
  }
  function render() {
    container.replaceChildren();
    saved.forEach((item, index) => {
      const chip = document.createElement("span");
      chip.className = "saved-item";
      const link = document.createElement("a");
      link.href = `/?${safeQuery(item.query)}#deals`;
      link.textContent = item.label;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.append(makeCrossSvg());
      remove.setAttribute("aria-label", `Remove saved search: ${item.label}`);
      remove.addEventListener("click", () => {
        saved.splice(index, 1);
        persist();
        render();
      });
      chip.append(link, remove);
      container.append(chip);
    });
  }
  button.addEventListener("click", () => {
    const query = safeQuery(location.search);
    const params = new URLSearchParams(query);
    const label =
      [
        params.get("q"),
        params.get("category"),
        params.get("brand"),
        params.get("size"),
        params.get("format"),
        params.get("platform"),
        params.get("store"),
        Number(params.get("max_price")) > 0 ? `Up to $${params.get("max_price")}` : "",
        Number(params.get("min_discount")) > 0 ? `${params.get("min_discount")}%+ off` : "",
        params.get("stock") === "true" ? "In stock" : "",
        params.get("sort") === "dropped" ? "Dropped in 24h" : "",
      ]
        .filter(Boolean)
        .join(" · ") || "My deal search";
    saved = [{ query, label }, ...saved.filter((item) => item.query !== query)].slice(0, 8);
    if (persist()) status.textContent = "Saved in this browser.";
    render();
  });
  const filters = document.querySelector(".filter-panel");
  if (filters && matchMedia("(max-width: 700px)").matches) filters.open = false;
  render();
})();
