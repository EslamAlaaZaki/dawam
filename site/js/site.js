(() => {
  const root = document.documentElement;
  const storageKey = "dawam-site-theme";

  try {
    const saved = localStorage.getItem(storageKey);
    if (saved === "light" || saved === "dark") root.dataset.theme = saved;
  } catch {
    // Theme selection also works with storage disabled.
  }

  function initTheme(button) {
    const isDark = () => root.dataset.theme === "dark";
    const updateButton = () => button.setAttribute("aria-pressed", String(isDark()));

    button.addEventListener("click", () => {
      root.dataset.theme = isDark() ? "light" : "dark";
      try {
        localStorage.setItem(storageKey, root.dataset.theme);
      } catch {
        // Keep the new theme on this page.
      }
      updateButton();
    });
    updateButton();
    button.hidden = false;
  }

  function initDemoVideo(demo) {
    const button = demo.querySelector("[data-video-play]");
    const video = demo.querySelector("video");
    const status = demo.querySelector("[data-video-status]");

    button.addEventListener("click", () => {
      const source = demo.dataset.videoSrc.trim();
      if (!source) {
        status.textContent = "Demo video coming soon. Stay tuned.";
        return;
      }

      video.src = source;
      video.hidden = false;
      video.focus();
      button.hidden = true;
      video.play().catch(() => {
        // The native controls remain available if playback is blocked.
      });
    });
    button.hidden = false;
  }

  function observeVisibility(element, threshold, onChange = () => {}) {
    let inViewport = false;

    function update() {
      const visible = inViewport && !document.hidden;
      element.classList.toggle("in-view", visible);
      onChange(visible);
    }

    const observer = new IntersectionObserver(([entry]) => {
      inViewport = entry.isIntersecting && entry.intersectionRatio >= threshold;
      update();
    }, { threshold });

    observer.observe(element);
    document.addEventListener("visibilitychange", update);
  }

  function initShowcase(showcase) {
    const tablist = showcase.querySelector("[data-tabs]");
    const tabs = Array.from(tablist.querySelectorAll("a"));
    const panels = tabs.map((tab) => document.getElementById(tab.hash.slice(1)));
    const stage = showcase.querySelector("[data-demo-window]");
    const playback = showcase.querySelector("[data-playback]");
    const playbackButton = showcase.querySelector("[data-playback-button]");
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const canObserve = "IntersectionObserver" in window;
    const hoverTargets = new Set();
    let active = 0;
    let visible = false;
    let paused = false;
    let timer;

    function schedule() {
      window.clearTimeout(timer);
      const focused = document.activeElement;
      if (!visible || paused || reducedMotion.matches || hoverTargets.size ||
          tablist.contains(focused) || stage.contains(focused)) return;
      timer = window.setTimeout(() => select((active + 1) % tabs.length), 7600);
    }

    function select(index) {
      active = index;
      tabs.forEach((tab, i) => {
        const selected = i === index;
        tab.setAttribute("aria-selected", String(selected));
        tab.tabIndex = selected ? 0 : -1;
        panels[i].hidden = !selected;
      });
      schedule();
    }

    function updatePlayback() {
      playback.hidden = !canObserve || reducedMotion.matches;
      playbackButton.textContent = paused ? "Play demos" : "Pause demos";
      stage.classList.toggle("still", paused);
      schedule();
    }

    tablist.setAttribute("role", "tablist");
    const narrow = window.matchMedia("(max-width: 52rem)");
    const setOrientation = () => tablist.setAttribute("aria-orientation", narrow.matches ? "horizontal" : "vertical");
    narrow.addEventListener("change", setOrientation);
    setOrientation();

    tabs.forEach((tab, index) => {
      const panel = panels[index];
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-controls", panel.id);
      panel.setAttribute("role", "tabpanel");
      panel.tabIndex = 0;

      tab.addEventListener("click", (event) => {
        event.preventDefault();
        select(index);
      });

      tab.addEventListener("keydown", (event) => {
        let next = index;

        switch (event.key) {
          case "ArrowDown":
          case "ArrowRight":
            next = (index + 1) % tabs.length;
            break;
          case "ArrowUp":
          case "ArrowLeft":
            next = (index + tabs.length - 1) % tabs.length;
            break;
          case "Home":
            next = 0;
            break;
          case "End":
            next = tabs.length - 1;
            break;
          case " ":
            break;
          default:
            return;
        }

        event.preventDefault();
        select(next);
        tabs[next].focus();
      });
    });

    showcase.addEventListener("focusin", schedule);
    showcase.addEventListener("focusout", (event) => {
      if (!showcase.contains(event.relatedTarget)) window.setTimeout(schedule, 0);
    });

    // Keep the current scene on screen while someone reads or chooses a demo.
    for (const target of [tablist, stage]) {
      target.addEventListener("pointerenter", (event) => {
        if (event.pointerType === "touch") return;
        hoverTargets.add(target);
        schedule();
      });
      target.addEventListener("pointerleave", (event) => {
        if (event.pointerType === "touch") return;
        hoverTargets.delete(target);
        schedule();
      });
    }

    playbackButton.addEventListener("click", () => {
      paused = !paused;
      updatePlayback();
    });

    if (canObserve) {
      observeVisibility(stage, .35, (inView) => {
        visible = inView;
        schedule();
      });
    }

    reducedMotion.addEventListener("change", updatePlayback);
    showcase.dataset.enhanced = "";
    select(Math.max(0, tabs.findIndex((tab) => tab.hash === window.location.hash)));
    updatePlayback();
  }

  document.addEventListener("DOMContentLoaded", () => {
    const theme = document.querySelector("[data-theme-toggle]");
    if (theme) initTheme(theme);

    const demoVideo = document.querySelector("[data-video-src]");
    if (demoVideo) initDemoVideo(demoVideo);

    for (const link of document.querySelectorAll("[data-contact-email]")) {
      const mailbox = ["eslam", "alaa", "zaki"].join(".");
      const domain = ["gmail", "com"].join(".");
      link.href = ["mailto:", mailbox, "@", domain].join("");
      link.hidden = false;
    }

    const legacyLink = Array.from(document.querySelectorAll("[data-legacy-path]")).find((link) =>
      new URL(link.dataset.legacyPath, document.baseURI).pathname === window.location.pathname
    );
    if (legacyLink) window.location.replace(legacyLink.href);

    const showcase = document.querySelector("[data-showcase]");
    if (showcase) initShowcase(showcase);

    const flow = document.querySelector("[data-flow]");
    if (flow && "IntersectionObserver" in window) observeVisibility(flow, .45);
  });
})();
