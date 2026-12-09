// Injected into the page by read_page / find.
// Builds a compact accessibility-style tree from what the page *renders*
// (hidden elements are skipped), and tags elements with stable refs
// (data-ba-ref="ref_N") so later clicks can find them again.
// Refs live on the DOM nodes, so they stay valid until the page navigates.
(opts) => {
  const { filter, maxDepth, rootRef, maxChars } = opts;
  const allMode = filter === "all";
  const interactiveOnly = filter === "interactive";

  if (window.__baRefCounter === undefined) window.__baRefCounter = 0;
  const refOf = (el) => {
    let r = el.getAttribute("data-ba-ref");
    if (!r) {
      r = "ref_" + ++window.__baRefCounter;
      el.setAttribute("data-ba-ref", r);
    }
    return r;
  };

  const INTERACTIVE_ROLES = new Set([
    "link", "button", "textbox", "searchbox", "checkbox", "radio", "combobox",
    "listbox", "option", "slider", "spinbutton", "switch", "tab", "menuitem",
    "menuitemcheckbox", "menuitemradio", "treeitem",
  ]);
  const LANDMARK_ROLES = new Set([
    "heading", "img", "navigation", "main", "form", "dialog", "alertdialog",
    "list", "listitem", "table", "row", "cell", "columnheader", "banner",
    "contentinfo", "region", "article", "search", "alert", "status", "menu",
    "menubar", "tablist", "tabpanel", "group", "complementary",
  ]);

  const implicitRole = (el) => {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    switch (tag) {
      case "a": return el.hasAttribute("href") ? "link" : null;
      case "button": case "summary": return "button";
      case "select": return el.multiple ? "listbox" : "combobox";
      case "option": return "option";
      case "textarea": return "textbox";
      case "img": return "img";
      case "nav": return "navigation";
      case "main": return "main";
      case "form": return "form";
      case "dialog": return "dialog";
      case "ul": case "ol": return "list";
      case "li": return "listitem";
      case "table": return "table";
      case "tr": return "row";
      case "td": return "cell";
      case "th": return "columnheader";
      case "header": return "banner";
      case "footer": return "contentinfo";
      case "article": return "article";
      case "aside": return "complementary";
      case "h1": case "h2": case "h3": case "h4": case "h5": case "h6": return "heading";
      case "input":
        if (type === "hidden") return null;
        if (["button", "submit", "reset", "image"].includes(type)) return "button";
        if (type === "checkbox") return "checkbox";
        if (type === "radio") return "radio";
        if (type === "range") return "slider";
        if (type === "number") return "spinbutton";
        if (type === "search") return "searchbox";
        if (type === "file") return "button";
        return "textbox";
    }
    if (el.isContentEditable && el.getAttribute("contenteditable") !== null) return "textbox";
    return null;
  };

  const roleOf = (el) => {
    const explicit = (el.getAttribute("role") || "").trim().split(/\s+/)[0];
    if (explicit && explicit !== "presentation" && explicit !== "none" && explicit !== "generic") return explicit;
    const r = implicitRole(el);
    if (r) return r;
    // Clickable divs/spans that act like buttons.
    const ti = el.getAttribute("tabindex");
    if ((ti !== null && Number(ti) >= 0) || el.hasAttribute("onclick")) return "button";
    return null;
  };

  const clean = (s, n = 100) => {
    s = (s || "").replace(/\s+/g, " ").trim();
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  };

  const nameOf = (el, role) => {
    const aria = el.getAttribute("aria-label");
    if (aria) return clean(aria);
    const lb = el.getAttribute("aria-labelledby");
    if (lb) {
      const t = lb.split(/\s+/).map((id) => document.getElementById(id)?.innerText || "").join(" ");
      if (t.trim()) return clean(t);
    }
    if (el.id) {
      try {
        const label = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (label && label.innerText.trim()) return clean(label.innerText);
      } catch (e) {}
    }
    const wrapping = el.closest("label");
    if (wrapping && wrapping !== el && wrapping.innerText.trim()) return clean(wrapping.innerText);
    const alt = el.getAttribute("alt");
    if (alt) return clean(alt);
    if (["textbox", "searchbox", "combobox", "spinbutton"].includes(role)) {
      const ph = el.getAttribute("placeholder") || el.getAttribute("aria-placeholder");
      if (ph) return clean(ph);
    }
    if (el.tagName === "INPUT" && ["button", "submit", "reset"].includes(el.type)) return clean(el.value);
    const title = el.getAttribute("title");
    if (["link", "button", "heading", "tab", "menuitem", "option", "listitem", "cell",
         "columnheader", "checkbox", "radio", "switch", "treeitem"].includes(role)) {
      const t = el.innerText;
      if (t && t.trim()) return clean(t);
    }
    if (title) return clean(title);
    return "";
  };

  const isHidden = (el) => {
    if (el.getAttribute("aria-hidden") === "true") return true;
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden" || cs.visibility === "collapse") return true;
    if (Number(cs.opacity) === 0 && !el.matches("input,select,textarea")) return true;
    return false;
  };

  const vw = window.innerWidth, vh = window.innerHeight;
  const inViewport = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) return false;
    return r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw;
  };

  const extras = (el, role) => {
    const bits = [];
    if (["textbox", "searchbox", "combobox", "spinbutton", "slider"].includes(role)) {
      let v = el.value !== undefined ? el.value : el.innerText;
      if (el.tagName === "SELECT") v = el.options[el.selectedIndex]?.text || "";
      if (el.type === "password") v = v ? "••••" : "";
      if (v) bits.push(`value="${clean(v, 80)}"`);
    }
    if (role === "checkbox" || role === "radio" || role === "switch") {
      const c = el.checked !== undefined ? el.checked : el.getAttribute("aria-checked") === "true";
      bits.push(c ? "checked" : "unchecked");
    }
    if (role === "heading") {
      const m = el.tagName.match(/^H(\d)$/);
      bits.push(`level=${m ? m[1] : el.getAttribute("aria-level") || "?"}`);
    }
    if (role === "link") {
      const href = el.getAttribute("href") || "";
      if (href && !href.startsWith("javascript:")) bits.push(`href="${clean(href, 120)}"`);
    }
    if (el.disabled || el.getAttribute("aria-disabled") === "true") bits.push("disabled");
    if (el.getAttribute("aria-expanded")) bits.push(`expanded=${el.getAttribute("aria-expanded")}`);
    return bits.length ? " " + bits.join(" ") : "";
  };

  const lines = [];
  let chars = 0;
  let truncated = false;
  const push = (depth, text) => {
    if (truncated) return;
    const line = "  ".repeat(depth) + text;
    if (chars + line.length + 1 > maxChars) { truncated = true; return; }
    lines.push(line);
    chars += line.length + 1;
  };

  const childrenOf = (el) => {
    const kids = [];
    if (el.shadowRoot) kids.push(...el.shadowRoot.children);
    if (el.tagName === "IFRAME") {
      try { if (el.contentDocument?.body) kids.push(el.contentDocument.body); } catch (e) {}
    }
    kids.push(...el.children);
    return kids;
  };

  const walk = (el, depth) => {
    if (truncated || depth > maxDepth) return;
    if (["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "META", "LINK", "HEAD"].includes(el.tagName)) return;
    if (isHidden(el)) return;

    const role = roleOf(el);
    const interactive = role && INTERACTIVE_ROLES.has(role);
    const visibleHere = allMode || inViewport(el);
    let shown = false;

    if (role && visibleHere && (interactive || (!interactiveOnly && LANDMARK_ROLES.has(role)))) {
      const name = nameOf(el, role);
      // Skip unnamed structural noise.
      if (interactive || name || ["main", "navigation", "form", "dialog", "list", "table"].includes(role)) {
        push(depth, `${role}${name ? ` "${name.replace(/"/g, "'")}"` : ""} [${refOf(el)}]${extras(el, role)}`);
        shown = true;
      }
    }

    // Leaf text that isn't already covered by a named element.
    if (!interactiveOnly && !interactive && visibleHere) {
      let own = "";
      for (const n of el.childNodes) if (n.nodeType === 3) own += n.textContent;
      own = clean(own, 200);
      if (own && !(shown && role === "heading")) push(shown ? depth + 1 : depth, `text "${own.replace(/"/g, "'")}"`);
    }

    // Interactive leaves (buttons, links) already show their text as their name.
    if (interactive && ["button", "link", "option", "menuitem", "tab"].includes(role) && !el.querySelector("input,select,textarea,a,button")) return;

    for (const c of childrenOf(el)) walk(c, shown ? depth + 1 : depth);
  };

  let root = document.body;
  if (rootRef) {
    root = document.querySelector(`[data-ba-ref="${rootRef}"]`);
    if (!root) return { error: `${rootRef} is stale or not found on the current page. Re-read the page to get fresh references.` };
  }
  if (!root) return { text: "", truncated: false };
  walk(root, 0);
  return { text: lines.join("\n"), truncated };
}
