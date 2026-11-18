// NOOZAIB PERFUMES — small vanilla-JS UX helpers (no frameworks, no paid APIs)

document.addEventListener("DOMContentLoaded", () => {
  const AJAX_HEADERS = { "X-Requested-With": "XMLHttpRequest" };

  // ------------------------------------------------------------------
  // Admin product form: Women's Attar is not a valid combination. This
  // is a UI convenience only — the real rule is enforced server-side in
  // app/routes/admin.py (_validate_product_form), so this can never be
  // the only thing stopping invalid data.
  // ------------------------------------------------------------------
  const genderSelect = document.querySelector("[data-gender-select]");
  const categorySelect = document.querySelector("[data-gender-aware-category]");
  if (genderSelect && categorySelect) {
    const notice = document.querySelector("[data-women-attar-notice]");
    const WOMENS_DISALLOWED = ["attar"];

    function applyGenderCategoryRule() {
      const isWomen = genderSelect.value === "Women";
      let selectedWasDisallowed = false;
      categorySelect.querySelectorAll("option").forEach((opt) => {
        const disallowed = isWomen && WOMENS_DISALLOWED.includes(opt.getAttribute("data-slug"));
        opt.disabled = disallowed;
        if (disallowed && opt.selected) selectedWasDisallowed = true;
      });
      if (selectedWasDisallowed) {
        const firstEnabled = [...categorySelect.querySelectorAll("option")].find((o) => !o.disabled);
        if (firstEnabled) firstEnabled.selected = true;
      }
      notice?.toggleAttribute("hidden", !selectedWasDisallowed);
    }

    genderSelect.addEventListener("change", applyGenderCategoryRule);
    applyGenderCategoryRule();
  }

  // ------------------------------------------------------------------
  // Mobile nav toggle
  // ------------------------------------------------------------------
  const toggle = document.querySelector(".navbar__toggle");
  const mobilePanel = document.querySelector(".navbar__mobile-panel");
  const navBackdrop = document.querySelector("[data-nav-backdrop]");

  // ------------------------------------------------------------------
  // Shared background scroll lock (menu, cart drawer, lightbox, modals).
  // Locks <html> + <body> with overflow:hidden (the page's scroll
  // position is untouched, so nothing jumps), blocks touch-dragging on
  // anything outside the element that is allowed to scroll, and
  // remembers/restores scrollY as a safety net. Counted by key so two
  // overlays can't unlock each other.
  // ------------------------------------------------------------------
  const scrollLocks = new Set();
  let lockedScrollY = 0;
  let scrollableInside = null;

  function onLockedTouchMove(e) {
    const inside = scrollableInside && scrollableInside.contains(e.target);
    if (!inside) {
      e.preventDefault();
      return;
    }
    // Inside the scrollable panel: only allow the gesture if the panel
    // actually has overflow; otherwise it would chain to the page.
    if (scrollableInside.scrollHeight <= scrollableInside.clientHeight + 1) e.preventDefault();
  }

  function lockScroll(key, scrollable) {
    if (scrollLocks.size === 0) {
      lockedScrollY = window.scrollY;
      document.documentElement.classList.add("no-scroll");
      document.body.classList.add("no-scroll");
      document.addEventListener("touchmove", onLockedTouchMove, { passive: false });
    }
    scrollLocks.add(key);
    if (scrollable) scrollableInside = scrollable;
  }

  function unlockScroll(key) {
    if (!scrollLocks.delete(key) || scrollLocks.size > 0) return;
    scrollableInside = null;
    document.removeEventListener("touchmove", onLockedTouchMove);
    document.documentElement.classList.remove("no-scroll");
    document.body.classList.remove("no-scroll");
    if (Math.abs(window.scrollY - lockedScrollY) > 1) {
      window.scrollTo({ top: lockedScrollY, left: 0, behavior: "instant" });
    }
  }

  function fitMobilePanel() {
    if (!mobilePanel || !mobilePanel.classList.contains("is-open")) return;
    // The panel overlays the page directly under the header, so its room
    // is whatever is left of the viewport below the header's bottom edge.
    const header = mobilePanel.closest(".navbar");
    const top = header ? header.getBoundingClientRect().bottom : mobilePanel.getBoundingClientRect().top;
    mobilePanel.style.maxHeight = Math.max(160, window.innerHeight - Math.max(0, top)) + "px";
  }

  function closeMobilePanel() {
    if (!mobilePanel) return;
    mobilePanel.classList.remove("is-open");
    mobilePanel.style.maxHeight = "";
    toggle?.setAttribute("aria-expanded", "false");
    if (navBackdrop) navBackdrop.hidden = true;
    unlockScroll("menu");
  }

  function openMobilePanel() {
    mobilePanel.classList.add("is-open");
    toggle.setAttribute("aria-expanded", "true");
    if (navBackdrop) navBackdrop.hidden = false;
    lockScroll("menu", mobilePanel);
    fitMobilePanel();
  }

  if (toggle && mobilePanel) {
    toggle.addEventListener("click", () => {
      if (mobilePanel.classList.contains("is-open")) closeMobilePanel();
      else openMobilePanel();
    });
    navBackdrop?.addEventListener("click", closeMobilePanel);
    window.addEventListener("resize", fitMobilePanel);
    window.addEventListener("orientationchange", fitMobilePanel);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeMobilePanel();
    });
  }

  // ------------------------------------------------------------------
  // Language switcher (outside the first-visit modal) — the buttons in
  // the hamburger panel and the compact desktop EN/اردو control both just
  // submit the real server-side language route; no client-side i18n
  // trickery, since content actually needs to re-render from the server.
  // ------------------------------------------------------------------
  document.querySelectorAll("[data-language-option]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const locale = btn.getAttribute("data-language-option");
      try {
        localStorage.setItem("noozaib-lang-modal-v2", "1");
      } catch (e) {}
      // The language route changes session state, so it is POST + CSRF only (a link/GET would not work).
      const form = document.createElement("form");
      form.method = "POST";
      form.action = "/set-language/" + encodeURIComponent(locale);
      [
        ["csrf_token", document.querySelector('meta[name="csrf-token"]')?.content || ""],
        ["next", window.location.pathname],
      ].forEach(([name, value]) => {
        const input = document.createElement("input");
        input.type = "hidden";
        input.name = name;
        input.value = value;
        form.appendChild(input);
      });
      document.body.appendChild(form);
      form.submit();
    });
  });

  // ------------------------------------------------------------------
  // Urdu text direction. The page layout stays LTR in both languages (so
  // components never move); text elements are marked dir="auto" so Urdu
  // text reads/aligns right-to-left while English, numbers and prices
  // stay left-to-right. Elements with an explicit dir are left alone.
  // ------------------------------------------------------------------
  function applyAutoDirection(root) {
    if (document.documentElement.lang !== "ur") return;
    root.querySelectorAll("p, h1, h2, h3, h4, h5, h6, li, label, legend, td, th, dt, dd, figcaption, .flash").forEach((el) => {
      if (!el.hasAttribute("dir")) el.setAttribute("dir", "auto");
    });
  }
  applyAutoDirection(document);

  // ------------------------------------------------------------------
  // Language modal — shown ONCE, ~6s after the first visit, and never
  // again once the visitor has chosen a language (here or in the menu)
  // or dismissed it. The choice/dismissal is remembered in localStorage
  // ("noozaib-lang-modal-v2"); the language itself is stored server-side by
  // the existing /set-language route.
  // ------------------------------------------------------------------
  const LANG_MODAL_DELAY_MS = 6000;
  const languageModal = document.querySelector("[data-language-modal]");
  let languageModalOpen = false;

  function rememberLanguageChoice() {
    try {
      localStorage.setItem("noozaib-lang-modal-v2", "1");
    } catch (e) {}
  }

  function closeLanguageModal() {
    if (!languageModal || !languageModalOpen) return;
    languageModalOpen = false;
    languageModal.hidden = true;
    unlockScroll("lang-modal");
    rememberLanguageChoice();
    document.dispatchEvent(new CustomEvent("noozaib:language-modal-closed"));
  }

  if (languageModal) {
    let alreadyChosen = false;
    try {
      alreadyChosen = localStorage.getItem("noozaib-lang-modal-v2") === "1";
    } catch (e) {}

    if (!alreadyChosen) {
      setTimeout(() => {
        let chosenMeanwhile = false;
        try {
          chosenMeanwhile = localStorage.getItem("noozaib-lang-modal-v2") === "1";
        } catch (e) {}
        if (chosenMeanwhile) return;
        languageModal.hidden = false;
        languageModalOpen = true;
        lockScroll("lang-modal", languageModal.querySelector(".language-modal__panel"));
        languageModal.querySelector("[data-language-modal-choice]")?.focus();
      }, LANG_MODAL_DELAY_MS);
    }

    languageModal.querySelectorAll("[data-language-modal-form]").forEach((form) => {
      form.addEventListener("submit", (e) => {
        rememberLanguageChoice();
        // Choosing the language that is already active needs no reload:
        // just close. Choosing the other one submits normally (the page
        // reloads in that language).
        const choice = form.querySelector("[data-language-modal-choice]")?.getAttribute("data-language-modal-choice");
        if (choice === document.documentElement.lang) {
          e.preventDefault();
          closeLanguageModal();
        }
      });
    });
    languageModal.querySelector("[data-language-modal-close]")?.addEventListener("click", closeLanguageModal);
    languageModal.querySelector(".language-modal__backdrop")?.addEventListener("click", closeLanguageModal);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeLanguageModal();
    });
  }

  // ------------------------------------------------------------------
  // Browser notification opt-in (Web Push). Never asks silently: the
  // banner appears ~10s after load (and only after the language modal is
  // out of the way); the browser's own permission dialog appears only
  // when the visitor clicks "Enable Notifications".
  // ------------------------------------------------------------------
  const PUSH = window.NOOZAIB_PUSH || {};
  // Per-VISIT memory only (sessionStorage = this tab's visit). Nothing is
  // stored permanently: a later visit, a new tab, or a reload asks again
  // while permission is still undecided. Once granted or denied the
  // browser's own permission state stops the prompt, so no flag is needed.
  const PUSH_SHOWN_KEY = "noozaib-push-shown-this-visit";
  const PUSH_DELAY_MS = 10000;
  const pushPrompt = document.querySelector("[data-push-prompt]");
  const pushSupported =
    !!PUSH.publicKey && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

  function urlBase64ToUint8Array(b64) {
    const padding = "=".repeat((4 - (b64.length % 4)) % 4);
    const raw = atob((b64 + padding).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from([...raw].map((c) => c.charCodeAt(0)));
  }

  async function savePushSubscription(sub) {
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
    const res = await fetch(PUSH.subscribeUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, ...AJAX_HEADERS },
      body: JSON.stringify(sub.toJSON()),
    });
    return res.ok;
  }

  async function ensurePushSubscription() {
    const reg = await navigator.serviceWorker.register(PUSH.swUrl, { scope: "/" });
    await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) {
      sub = await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(PUSH.publicKey),
      });
    }
    return savePushSubscription(sub);
  }

  function pushShownThisVisit() {
    try {
      return sessionStorage.getItem(PUSH_SHOWN_KEY) === "1";
    } catch (e) {
      return false;
    }
  }
  function markPushShown() {
    try {
      sessionStorage.setItem(PUSH_SHOWN_KEY, "1");
    } catch (e) {}
  }
  // A reload counts as a new visit (so it asks again); moving between pages
  // of the same visit does not (so it never nags page after page).
  function isReload() {
    const nav = performance.getEntriesByType && performance.getEntriesByType("navigation")[0];
    return !!nav && nav.type === "reload";
  }

  function hidePushPrompt() {
    if (!pushPrompt) return;
    pushPrompt.hidden = true;
    document.body.classList.remove("has-push-prompt");
    document.documentElement.style.removeProperty("--push-prompt-h");
  }

  function showPushPrompt() {
    if (!pushPrompt) return;
    pushPrompt.hidden = false;
    document.body.classList.add("has-push-prompt");
    document.documentElement.style.setProperty("--push-prompt-h", pushPrompt.offsetHeight + "px");
  }

  if (!pushSupported && PUSH.publicKey) {
    // Web Push needs a secure context (HTTPS or localhost) plus service
    // worker / Push API support. Plain http://<LAN-IP> on a phone is NOT a
    // secure context, so browsers hide navigator.serviceWorker entirely.
    console.info(
      "[NOOZAIB] Notification prompt not shown: " +
        (!window.isSecureContext
          ? "this page is not a secure context (use HTTPS or localhost)."
          : "this browser does not support service workers / Web Push.")
    );
  }

  if (pushSupported) {
    const permission = Notification.permission;
    if (permission === "granted") {
      // Already allowed earlier: quietly make sure this browser is registered.
      ensurePushSubscription().catch(() => {});
    } else if (permission === "default" && pushPrompt) {
      try {
        localStorage.removeItem("noozaib-push"); // old permanent-dismissal flag
      } catch (e) {}
      if (isReload()) {
        try {
          sessionStorage.removeItem(PUSH_SHOWN_KEY);
        } catch (e) {}
      }
      if (!pushShownThisVisit()) {
        const show = () => {
          if (pushShownThisVisit()) return; // at most once per visit
          markPushShown();
          showPushPrompt();
        };
        setTimeout(() => {
          // Never stack on top of the language modal: wait until it closes.
          if (languageModalOpen) {
            document.addEventListener("noozaib:language-modal-closed", () => setTimeout(show, 2000), { once: true });
          } else {
            show();
          }
        }, PUSH_DELAY_MS);
      }

      const dismiss = () => hidePushPrompt();
      pushPrompt.querySelector("[data-push-later]")?.addEventListener("click", dismiss);
      pushPrompt.querySelector("[data-push-close]")?.addEventListener("click", dismiss);

      pushPrompt.querySelector("[data-push-enable]")?.addEventListener("click", async () => {
        const text = pushPrompt.querySelector("[data-push-prompt-text]");
        const actions = pushPrompt.querySelector(".push-prompt__actions");
        const finish = (message) => {
          if (text) text.textContent = message;
          if (actions) actions.hidden = true;
          setTimeout(hidePushPrompt, 3500);
        };
        try {
          const result = await Notification.requestPermission();
          if (result === "granted") {
            const ok = await ensurePushSubscription();
            finish(ok ? window.NOOZAIB_I18N.pushThanks : window.NOOZAIB_I18N.pushError);
          } else if (result === "denied") {
            finish(window.NOOZAIB_I18N.pushBlocked);
          } else {
            dismiss();
          }
        } catch (err) {
          finish(window.NOOZAIB_I18N.pushError);
        }
      });
    }
  }

  // ------------------------------------------------------------------
  // "Same as phone" convenience checkbox (registration, checkout) — only
  // ever COPIES the value into the WhatsApp field; the WhatsApp field
  // stays a real, independently-editable input, and server-side
  // validation never trusts this checkbox — it validates whatever value
  // actually arrives in the WhatsApp field.
  // ------------------------------------------------------------------
  document.querySelectorAll("[data-same-as-phone]").forEach((checkbox) => {
    const source = document.getElementById(checkbox.getAttribute("data-source"));
    const target = document.getElementById(checkbox.getAttribute("data-target"));
    if (!source || !target) return;

    function sync() {
      if (checkbox.checked) {
        target.value = source.value;
        target.readOnly = true;
      } else {
        target.readOnly = false;
      }
    }
    checkbox.addEventListener("change", sync);
    source.addEventListener("input", () => {
      if (checkbox.checked) target.value = source.value;
    });
  });

  // ------------------------------------------------------------------
  // Password show/hide toggle — enhances every password field on the
  // page (login, register, admin login, password reset/change, and any
  // future form) the same way, with no per-template markup required.
  // Only ever flips the input's `type` attribute; never touches the
  // value, so it can't change how the password is stored or submitted.
  // ------------------------------------------------------------------
  const EYE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M1.5 12S5 5 12 5s10.5 7 10.5 7-3.5 7-10.5 7S1.5 12 1.5 12Z"/><circle cx="12" cy="12" r="3"/></svg>';
  const EYE_OFF_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M3 3l18 18"/><path d="M10.6 5.2A10.9 10.9 0 0 1 12 5c7 0 10.5 7 10.5 7a13.5 13.5 0 0 1-3.1 4.1M6.5 6.6C3.4 8.5 1.5 12 1.5 12s3.5 7 10.5 7a10.4 10.4 0 0 0 4.2-.9"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/></svg>';

  document.querySelectorAll('input[type="password"]').forEach((input) => {
    if (input.closest(".password-field")) return;

    const wrapper = document.createElement("div");
    wrapper.className = "password-field";
    input.insertAdjacentElement("beforebegin", wrapper);
    wrapper.appendChild(input);

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "password-field__toggle";
    toggleBtn.setAttribute("aria-label", "Show password");
    toggleBtn.setAttribute("title", "Show password");
    toggleBtn.innerHTML = EYE_ICON;
    wrapper.appendChild(toggleBtn);

    toggleBtn.addEventListener("click", () => {
      const willShow = input.type === "password";
      input.type = willShow ? "text" : "password";
      toggleBtn.setAttribute("aria-label", willShow ? "Hide password" : "Show password");
      toggleBtn.setAttribute("title", willShow ? "Hide password" : "Show password");
      toggleBtn.innerHTML = willShow ? EYE_OFF_ICON : EYE_ICON;
    });
  });

  // ------------------------------------------------------------------
  // Flash messages: auto-dismiss real ones, and a helper to create
  // inline ones for AJAX feedback (reuses the same .flash styles).
  // ------------------------------------------------------------------
  function dismissFlash(el) {
    // Once the visible message fades out, also collapse its wrapping
    // .container (the one carrying `padding-top`, see base.html) once no
    // .flash elements are left inside it — otherwise that empty, still-
    // padded wrapper stays in the page as a blank gap under the header
    // (most noticeable after logout, which always sets one flash message
    // and lands back on a page the visitor lingers on long enough for
    // this 5s auto-dismiss to fire).
    const wrapper = el.closest("[data-flash-wrapper]");
    el.style.transition = "opacity 400ms ease";
    el.style.opacity = "0";
    setTimeout(() => {
      el.remove();
      if (wrapper && !wrapper.querySelector(".flash")) {
        wrapper.remove();
      }
    }, 400);
  }

  document.querySelectorAll(".flash").forEach((el) => {
    setTimeout(() => dismissFlash(el), 5000);
  });

  function showInlineMessage(afterEl, message, type) {
    if (!afterEl || !message) return;
    const el = document.createElement("div");
    el.className = `flash flash--${type}`;
    el.style.marginTop = "0.6rem";
    el.textContent = message;
    afterEl.insertAdjacentElement("afterend", el);
    setTimeout(() => dismissFlash(el), 5000);
  }

  async function postForm(form) {
    const res = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: AJAX_HEADERS,
    });
    let data = {};
    try {
      data = await res.json();
    } catch (err) {
      data = {};
    }
    return { ok: res.ok, status: res.status, data };
  }

  // ------------------------------------------------------------------
  // Quantity stepper (used on cart rows + product detail page)
  // ------------------------------------------------------------------
  document.querySelectorAll("[data-qty-wrapper]").forEach((wrapper) => {
    const input = wrapper.querySelector("[data-qty-input]");
    const decBtn = wrapper.querySelector("[data-qty-dec]");
    const incBtn = wrapper.querySelector("[data-qty-inc]");
    if (!input) return;

    const clamp = (val) => {
      const max = parseInt(input.getAttribute("max"), 10) || 99;
      const min = parseInt(input.getAttribute("min"), 10) || 1;
      return Math.max(min, Math.min(max, val));
    };

    // Product detail page only: the visible quantity input belongs to the
    // Add to Cart form (via the `form="add-to-cart-form"` attribute — see
    // product_detail.html), but Buy Now is a second, separate form that
    // needs the same quantity. Rather than fight over which form a single
    // input can belong to, Buy Now carries its own hidden quantity field
    // that this keeps mirrored to the visible stepper.
    const buyNowQtyField = document.querySelector("[data-buy-now-quantity]");
    const syncBuyNowQuantity = () => {
      if (buyNowQtyField) buyNowQtyField.value = input.value;
    };

    decBtn?.addEventListener("click", () => {
      input.value = clamp((parseInt(input.value, 10) || 1) - 1);
      syncBuyNowQuantity();
    });
    incBtn?.addEventListener("click", () => {
      input.value = clamp((parseInt(input.value, 10) || 1) + 1);
      syncBuyNowQuantity();
    });
    input.addEventListener("input", syncBuyNowQuantity);
    input.addEventListener("change", syncBuyNowQuantity);
  });

  // ------------------------------------------------------------------
  // Coupon "Copy Code" buttons (announcement bar / promo widgets)
  // ------------------------------------------------------------------
  document.querySelectorAll("[data-coupon-code]").forEach((btn) => {
    const originalLabel = btn.textContent;
    btn.addEventListener("click", async () => {
      const code = btn.getAttribute("data-coupon-code");
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(code);
        } else {
          const temp = document.createElement("textarea");
          temp.value = code;
          temp.style.position = "fixed";
          temp.style.opacity = "0";
          document.body.appendChild(temp);
          temp.select();
          document.execCommand("copy");
          document.body.removeChild(temp);
        }
        btn.textContent = window.NOOZAIB_I18N?.codeCopied || "Code Copied";
        btn.classList.add("is-copied");
        btn.setAttribute("aria-live", "polite");
      } catch (err) {
        btn.textContent = code;
      }
      setTimeout(() => {
        btn.textContent = originalLabel;
        btn.classList.remove("is-copied");
      }, 2200);
    });
  });

  // ==================================================================
  // Cart drawer (mini-cart)
  // ==================================================================
  const drawer = document.querySelector("[data-cart-drawer]");
  const drawerBody = document.querySelector("[data-cart-drawer-body]");
  const drawerFooter = document.querySelector("[data-cart-drawer-footer]");
  const drawerSubtotal = document.querySelector("[data-cart-drawer-subtotal]");
  const itemTemplate = document.querySelector("[data-cart-drawer-item-template]");

  function updateCartBadge(count) {
    document.querySelectorAll("[data-cart-count]").forEach((el) => {
      el.textContent = count;
      el.hidden = !count;
    });
    document.querySelectorAll("[data-cart-count-mobile]").forEach((el) => {
      el.textContent = count;
    });
  }

  function openDrawer() {
    if (!drawer) return;
    closeMobilePanel();
    drawer.classList.add("is-open");
    drawer.setAttribute("aria-hidden", "false");
    lockScroll("drawer", drawerBody);
  }

  function closeDrawer() {
    if (!drawer) return;
    drawer.classList.remove("is-open");
    drawer.setAttribute("aria-hidden", "true");
    unlockScroll("drawer");
  }

  function renderDrawer(data) {
    if (!drawerBody || !drawerFooter) return;
    updateCartBadge(data.cart_count || 0);

    drawerBody.innerHTML = "";

    if (!data.items || data.items.length === 0) {
      const empty = document.createElement("p");
      empty.className = "cart-drawer__empty";
      empty.textContent = window.NOOZAIB_I18N?.bagEmpty || "Your bag is empty.";
      drawerBody.appendChild(empty);
      drawerFooter.hidden = true;
      return;
    }

    data.items.forEach((item) => {
      if (!itemTemplate) return;
      const node = itemTemplate.content.cloneNode(true);
      const nameEl = node.querySelector("[data-name]");
      const metaEl = node.querySelector("[data-meta]");
      const priceEl = node.querySelector("[data-price]");
      const imgEl = node.querySelector("[data-image]");

      if (nameEl) nameEl.textContent = item.name;
      if (metaEl) metaEl.textContent = [item.size, `${window.NOOZAIB_I18N?.qty || "Qty"} ${item.quantity}`].filter(Boolean).join(" · ");
      if (priceEl) priceEl.textContent = item.subtotal_display;
      if (imgEl) {
        if (item.image_url) {
          imgEl.src = item.image_url;
          imgEl.alt = item.name;
        } else {
          imgEl.style.display = "none";
          imgEl.nextElementSibling.style.display = "flex";
        }
      }
      drawerBody.appendChild(node);
    });

    if (drawerSubtotal) drawerSubtotal.textContent = data.subtotal_display;
    drawerFooter.hidden = false;
  }

  async function fetchMiniCart() {
    try {
      const res = await fetch("/cart/mini", { headers: AJAX_HEADERS });
      const data = await res.json();
      renderDrawer(data);
      return data;
    } catch (err) {
      return null;
    }
  }

  document.querySelectorAll("[data-cart-drawer-close]").forEach((el) => {
    el.addEventListener("click", closeDrawer);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeDrawer();
  });
  document.querySelectorAll("[data-cart-trigger]").forEach((link) => {
    link.addEventListener("click", (e) => {
      e.preventDefault();
      fetchMiniCart().then(() => openDrawer());
    });
  });

  // ------------------------------------------------------------------
  // AJAX add-to-cart — falls back to a normal form submit (full page
  // redirect, exactly like before) if fetch fails for any reason, so
  // the feature degrades gracefully rather than silently breaking.
  // ------------------------------------------------------------------
  document.querySelectorAll("form.js-ajax-add-to-cart").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button[type=submit]");
      const originalText = btn ? btn.textContent : null;
      if (btn) {
        btn.disabled = true;
        btn.textContent = window.NOOZAIB_I18N?.adding || "Adding…";
      }

      try {
        const { ok, data } = await postForm(form);

        if (data.redirect) {
          window.location.href = data.redirect;
          return;
        }
        if (!ok || !data.success) {
          showInlineMessage(form, data.message || window.NOOZAIB_I18N?.somethingWentWrongRetry || "Something went wrong. Please try again.", "error");
          return;
        }

        renderDrawer(data);
        openDrawer();
      } catch (err) {
        // form.submit() (unlike requestSubmit()) does not re-dispatch the
        // "submit" event, so this can't recurse back into this handler.
        form.submit();
        return;
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = originalText;
        }
      }
    });
  });

  // ------------------------------------------------------------------
  // Cart page: update / remove a line without a full page reload.
  // Falls back to a normal form submit on any fetch failure.
  // ------------------------------------------------------------------
  function refreshCartSummary(data) {
    document.querySelectorAll("[data-cart-summary-subtotal]").forEach((el) => {
      el.textContent = data.subtotal_display;
    });
    document.querySelectorAll("[data-cart-summary-total]").forEach((el) => {
      el.textContent = data.total_display || data.subtotal_display;
    });
    document.querySelectorAll("[data-cart-summary-delivery]").forEach((el) => {
      el.textContent = data.delivery_display || window.NOOZAIB_I18N?.free || "FREE";
    });
    document.querySelectorAll("[data-cart-free-delivery-note]").forEach((el) => {
      if (data.free_delivery_unlocked) {
        el.textContent = window.NOOZAIB_I18N?.freeDeliveryUnlocked || "FREE DELIVERY unlocked";
        el.style.color = "var(--color-success)";
      } else {
        el.textContent = (window.NOOZAIB_I18N?.add || "Add") + " " + (data.free_delivery_remaining_display || "") + " " + (window.NOOZAIB_I18N?.addMoreToUnlockFreeDelivery || "more to unlock FREE DELIVERY");
        el.style.color = "var(--color-text-muted-on-ivory)";
      }
    });
    updateCartBadge(data.cart_count || 0);
  }

  document.querySelectorAll(".js-cart-update, .js-cart-remove").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const row = form.closest("[data-cart-row]");
      const productIdField = form.querySelector('input[name="product_id"]');
      const productId = productIdField ? productIdField.value : null;

      try {
        const { ok, data } = await postForm(form);
        if (!ok || data.success === false) {
          showInlineMessage(form, data.message || window.NOOZAIB_I18N?.somethingWentWrong || "Something went wrong.", "error");
          return;
        }

        const updatedItem = (data.items || []).find((i) => String(i.product_id) === String(productId));

        if (!updatedItem) {
          row?.remove();
        } else if (row) {
          const subtotalEl = row.querySelector("[data-row-subtotal]");
          if (subtotalEl) subtotalEl.textContent = updatedItem.subtotal_display;
          const qtyInput = row.querySelector('input[name="quantity"]');
          if (qtyInput) qtyInput.value = updatedItem.quantity;
        }

        refreshCartSummary(data);

        if (data.is_empty) {
          window.location.reload();
        }
      } catch (err) {
        form.submit();
      }
    });
  });

  // ==================================================================
  // Wishlist heart toggle
  // ==================================================================
  document.querySelectorAll(".js-wishlist-form").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = form.querySelector("[data-wishlist-btn]");

      try {
        const { data } = await postForm(form);

        if (data.requires_login && data.login_url) {
          window.location.href = data.login_url;
          return;
        }
        if (!data.success) {
          showInlineMessage(form, data.message || window.NOOZAIB_I18N?.somethingWentWrong || "Something went wrong.", "error");
          return;
        }

        const nowActive = !!data.in_wishlist;
        if (btn) {
          btn.classList.toggle("is-active", nowActive);
          btn.setAttribute("aria-pressed", nowActive ? "true" : "false");
          btn.setAttribute("aria-label", nowActive ? (window.NOOZAIB_I18N?.removeFromWishlist || "Remove from wishlist") : (window.NOOZAIB_I18N?.saveToWishlist || "Save to wishlist"));
          const heartPath = btn.querySelector("svg path");
          if (heartPath) heartPath.setAttribute("fill", nowActive ? "currentColor" : "none");
        }
        form.action = form.action.includes("/wishlist/add")
          ? form.action.replace("/wishlist/add", "/wishlist/remove")
          : form.action.replace("/wishlist/remove", "/wishlist/add");
      } catch (err) {
        form.submit();
      }
    });
  });

  // ==================================================================
  // Out-of-stock "Notify Me" form
  // ==================================================================
  document.querySelectorAll(".js-notify-form").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button[type=submit]");
      if (btn) btn.disabled = true;

      try {
        const { data } = await postForm(form);
        const card = form.closest("[data-notify-card]");

        if (!data.success) {
          showInlineMessage(form, data.message || window.NOOZAIB_I18N?.somethingWentWrong || "Something went wrong.", "error");
          if (btn) btn.disabled = false;
          return;
        }

        if (card) {
          const successEl = document.createElement("p");
          successEl.className = "notify-me-form__success";
          successEl.textContent = data.message;
          form.replaceWith(successEl);
        }
      } catch (err) {
        form.submit();
      }
    });
  });

  // ==================================================================
  // Product gallery thumbnails
  // ==================================================================
  document.querySelectorAll("[data-gallery]").forEach((gallery) => {
    const mainImg = gallery.querySelector("[data-gallery-main-image]");
    const thumbs = gallery.querySelectorAll("[data-gallery-thumb]");

    thumbs.forEach((thumb) => {
      thumb.addEventListener("click", () => {
        const full = thumb.getAttribute("data-full");
        if (full && mainImg) {
          mainImg.src = full;
          mainImg.style.display = "";
        }
        thumbs.forEach((t) => {
          t.classList.remove("is-active");
          t.setAttribute("aria-selected", "false");
        });
        thumb.classList.add("is-active");
        thumb.setAttribute("aria-selected", "true");
      });
    });
  });

  // ==================================================================
  // Lightbox (product gallery zoom)
  // ==================================================================
  const lightbox = document.querySelector("[data-lightbox]");
  const lightboxImg = document.querySelector("[data-lightbox-image]");

  function openLightbox(src) {
    if (!lightbox || !lightboxImg || !src) return;
    lightboxImg.src = src;
    lightbox.classList.add("is-open");
    lightbox.setAttribute("aria-hidden", "false");
    lockScroll("lightbox");
  }

  function closeLightbox() {
    if (!lightbox) return;
    lightbox.classList.remove("is-open");
    lightbox.setAttribute("aria-hidden", "true");
    unlockScroll("lightbox");
  }

  document.querySelectorAll("[data-gallery-zoom]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mainImg = btn.closest("[data-gallery-main]")?.querySelector("[data-gallery-main-image]");
      openLightbox(mainImg?.src);
    });
  });
  document.querySelectorAll("[data-gallery-main-image]").forEach((img) => {
    img.addEventListener("click", () => openLightbox(img.src));
  });
  document.querySelectorAll("[data-lightbox-close]").forEach((el) => {
    el.addEventListener("click", closeLightbox);
  });
  lightbox?.addEventListener("click", (e) => {
    if (e.target === lightbox) closeLightbox();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeLightbox();
  });

  // ==================================================================
  // Live search autocomplete — queries the real Product database via
  // /search-suggestions (see app/routes/products.py). Lives only on the
  // single main-navbar search field now; nothing here is hardcoded to
  // any specific product, so anything added later through the admin
  // panel is suggestable automatically with zero JS changes.
  // ==================================================================
  document.querySelectorAll("[data-search-input]").forEach((input) => {
    const wrapper = input.closest(".navbar__search-wrap");
    const box = wrapper?.querySelector("[data-search-suggestions]");
    if (!box) return;

    const suggestionsUrl = window.NOOZAIB_I18N?.searchSuggestionsUrl || "/search-suggestions";
    const noProductsFound = window.NOOZAIB_I18N?.noProductsFound || "No products found";
    let debounceTimer;
    let activeIndex = -1;
    let currentItems = [];

    function hideSuggestions() {
      box.setAttribute("hidden", "");
      box.innerHTML = "";
      activeIndex = -1;
      currentItems = [];
    }

    function renderSuggestions(results) {
      box.innerHTML = "";
      currentItems = results;
      activeIndex = -1;

      if (results.length === 0) {
        const empty = document.createElement("div");
        empty.className = "search-suggestions__empty";
        empty.textContent = noProductsFound;
        box.appendChild(empty);
        box.removeAttribute("hidden");
        return;
      }

      results.forEach((item) => {
        const link = document.createElement("a");
        link.href = item.url;
        link.className = "search-suggestions__item";

        if (item.image_url) {
          const img = document.createElement("img");
          img.className = "search-suggestions__thumb";
          img.src = item.image_url;
          img.alt = "";
          img.loading = "lazy";
          link.appendChild(img);
        }

        const body = document.createElement("div");
        body.className = "search-suggestions__body";

        const name = document.createElement("div");
        name.className = "search-suggestions__name";
        name.textContent = item.name;
        body.appendChild(name);

        const meta = document.createElement("div");
        meta.className = "search-suggestions__meta";
        meta.textContent = (item.gender ? item.gender + " · " : "") + item.category + " · " + item.price_display;
        body.appendChild(meta);

        link.appendChild(body);
        box.appendChild(link);
      });

      box.removeAttribute("hidden");
    }

    async function fetchSuggestions(term) {
      try {
        const res = await fetch(suggestionsUrl + "?q=" + encodeURIComponent(term), {
          headers: AJAX_HEADERS,
        });
        const data = await res.json();
        renderSuggestions(data.results || []);
      } catch (err) {
        hideSuggestions();
      }
    }

    input.addEventListener("input", () => {
      const term = input.value.trim();
      clearTimeout(debounceTimer);
      if (!term) {
        hideSuggestions();
        return;
      }
      debounceTimer = setTimeout(() => fetchSuggestions(term), 220);
    });

    input.addEventListener("keydown", (e) => {
      const links = box.querySelectorAll(".search-suggestions__item");
      if (!links.length || box.hasAttribute("hidden")) return;

      if (e.key === "ArrowDown") {
        e.preventDefault();
        activeIndex = Math.min(activeIndex + 1, links.length - 1);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        activeIndex = Math.max(activeIndex - 1, 0);
      } else if (e.key === "Enter" && activeIndex >= 0) {
        e.preventDefault();
        links[activeIndex].click();
        return;
      } else {
        return;
      }
      links.forEach((el, i) => el.classList.toggle("is-active", i === activeIndex));
      links[activeIndex]?.scrollIntoView({ block: "nearest" });
    });

    document.addEventListener("click", (e) => {
      if (!wrapper.contains(e.target)) {
        hideSuggestions();
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") hideSuggestions();
    });
  });
});

/* ---- CSP-safe replacements for the old inline onerror / onsubmit / onclick attributes ---- */
(function () {
  const ON_ERROR = {
    "hide": (el) => { el.style.display = "none"; },
    "invisible": (el) => { el.style.visibility = "hidden"; },
    "hide-show-next-flex": (el) => { el.style.display = "none"; if (el.nextElementSibling) el.nextElementSibling.style.display = "flex"; },
    "hide-show-next-block": (el) => { el.style.display = "none"; if (el.nextElementSibling) el.nextElementSibling.style.display = "block"; },
    "hide-hero": (el) => { const m = el.closest(".hero__media"); if (m) m.style.display = "none"; },
  };
  function applyFallback(img) {
    const action = ON_ERROR[img.dataset.onerror];
    if (action) action(img);
  }
  // 'error' does not bubble, so listen in the capture phase.
  document.addEventListener("error", (e) => {
    const el = e.target;
    if (el && el.tagName === "IMG" && el.dataset && el.dataset.onerror) applyFallback(el);
  }, true);
  // Images that failed before this script ran never fire a second event: handle them now.
  document.querySelectorAll("img[data-onerror]").forEach((img) => {
    if (img.complete && img.naturalWidth === 0 && img.getAttribute("src")) applyFallback(img);
  });
  document.addEventListener("submit", (e) => {
    const msg = e.target && e.target.dataset ? e.target.dataset.confirm : null;
    if (msg && !window.confirm(msg)) e.preventDefault();
  }, true);
  document.addEventListener("click", (e) => {
    if (e.target.closest && e.target.closest("[data-print]")) window.print();
  });
})();
