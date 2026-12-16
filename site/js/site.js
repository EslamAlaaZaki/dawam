(() => {
  const root = document.documentElement;
  const colorPreference = window.matchMedia("(prefers-color-scheme: dark)");
  const storageKey = "dawam-site-theme";

  try {
    const saved = localStorage.getItem(storageKey);
    if (saved === "light" || saved === "dark") root.dataset.theme = saved;
  } catch {
    // Some browsers restrict storage for pages opened from disk.
  }

  document.addEventListener("DOMContentLoaded", () => {
    const notFound = document.querySelector("[data-not-found]");

    if (notFound && window.location.protocol !== "file:") {
      // The 404 document's base points at the project root, even for nested missing URLs.
      document.querySelector(".skip-link").href = new URL("#main", window.location.href).href;
      const legacyLink = Array.from(notFound.querySelectorAll("[data-legacy-path]")).find((link) =>
        new URL(link.dataset.legacyPath, document.baseURI).pathname === window.location.pathname
      );
      if (legacyLink) window.location.replace(legacyLink.href);
    }

    const theme = document.querySelector("[data-theme-toggle]");

    if (theme) {
      const isDark = () => (root.dataset.theme || (colorPreference.matches ? "dark" : "light")) === "dark";
      const updateThemeButton = () => theme.setAttribute("aria-pressed", String(isDark()));

      theme.addEventListener("click", () => {
        root.dataset.theme = isDark() ? "light" : "dark";
        try {
          localStorage.setItem(storageKey, root.dataset.theme);
        } catch {
          // The selected theme still applies to this page.
        }
        updateThemeButton();
      });
      colorPreference.addEventListener("change", updateThemeButton);
      updateThemeButton();
      theme.hidden = false;
    }

    const menu = document.querySelector("[data-menu-toggle]");
    const navigation = document.querySelector("#site-navigation");

    if (menu && navigation) {
      const setMenu = (expanded) => menu.setAttribute("aria-expanded", String(expanded));

      menu.addEventListener("click", () => setMenu(menu.getAttribute("aria-expanded") === "false"));
      menu.closest("header").addEventListener("keydown", (event) => {
        if (event.key !== "Escape" || menu.getAttribute("aria-expanded") !== "true" || !menu.offsetWidth) return;
        setMenu(false);
        menu.focus();
      });
      navigation.addEventListener("click", (event) => {
        if (event.target.closest("a")) setMenu(false);
      });
      setMenu(false);
      menu.hidden = false;
    }

    document.querySelectorAll("[data-contact-email]").forEach((link) => {
      const mailbox = ["eslam", "alaa", "zaki"].join(".");
      const domain = ["gmail", "com"].join(".");
      link.href = ["mailto:", mailbox, "@", domain].join("");
      link.hidden = false;
    });

    if ("IntersectionObserver" in window) {
      const observer = new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          entry.target.classList.add("revealed");
          observer.unobserve(entry.target);
        });
      }, { threshold: 0.16 });

      document.querySelectorAll("[data-reveal]").forEach((section) => observer.observe(section));
    }

    document.querySelectorAll("[data-walkthrough]").forEach((capture) => {
      const caption = capture.querySelector("[data-step-caption]");
      const controls = capture.querySelector("[data-step-controls]");
      const buttons = Array.from(controls.querySelectorAll("[data-step]"));

      function selectStep(active) {
        buttons.forEach((button, index) => button.setAttribute("aria-pressed", String(index === active)));
        capture.dataset.active = String(active);
        caption.textContent = buttons[active].dataset.caption;
      }

      buttons.forEach((button, index) => button.addEventListener("click", () => {
        if (button.getAttribute("aria-pressed") === "true") return;
        selectStep(index);
        capture.classList.remove("walkthrough-moving");
        window.requestAnimationFrame(() => window.requestAnimationFrame(() => capture.classList.add("walkthrough-moving")));
      }));

      selectStep(0);
      controls.hidden = false;
    });
  });
})();
