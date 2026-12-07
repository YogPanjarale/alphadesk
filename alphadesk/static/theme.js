/* Light / dark theme for every page (fund platform and Seller Sim).
 *
 * Loaded in <head> before anything paints, so a dark page never flashes white. The choice is kept in
 * localStorage ("alphadesk-theme" = "light" | "dark" | "system"); "system" (the default) follows the computer's
 * setting and changes with it.
 *
 *   AlphadeskTheme.get()        "light" | "dark" | "system"  (what the person picked)
 *   AlphadeskTheme.isDark()     true when the page is dark right now
 *   AlphadeskTheme.set(choice)  pick one; fires a window "alphadesk:theme" event ({detail: {dark, choice}})
 *
 * ?theme=light or ?theme=dark in the URL forces that theme for the page without saving it (scripts/screenshots.py
 * uses it so the slides' screenshots don't depend on the computer's setting).
 *
 * Any element with data-theme-choice="light|dark|system" becomes a button for that choice, and gets
 * aria-pressed so the current one is announced (not shown by colour alone).
 * Colours: static/theme.css maps the Tailwind classes the templates use to dark values, so templates don't need
 * dark: variants. Canvas graphs listen for "alphadesk:theme" and restyle themselves.
 */
(function () {
  "use strict";
  var KEY = "alphadesk-theme";
  var root = document.documentElement;
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function stored() {
    try {
      var v = localStorage.getItem(KEY);
      return v === "light" || v === "dark" ? v : "system";
    } catch (e) {
      return "system";
    }
  }

  function systemDark() { return !!(media && media.matches); }

  function apply(choice, announce) {
    var dark = choice === "dark" || (choice === "system" && systemDark());
    root.classList.toggle("dark", dark);
    root.dataset.theme = choice;
    root.style.colorScheme = dark ? "dark" : "light";
    syncButtons(choice);
    if (announce) {
      window.dispatchEvent(new CustomEvent("alphadesk:theme", {detail: {dark: dark, choice: choice}}));
    }
    return dark;
  }

  function syncButtons(choice) {
    if (!document.querySelectorAll) return;
    var buttons = document.querySelectorAll("[data-theme-choice]");
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].setAttribute("aria-pressed", buttons[i].dataset.themeChoice === choice ? "true" : "false");
    }
  }

  function set(choice) {
    if (choice !== "light" && choice !== "dark") choice = "system";
    try {
      if (choice === "system") localStorage.removeItem(KEY); else localStorage.setItem(KEY, choice);
    } catch (e) { /* private mode: the choice lasts for this page only */ }
    return apply(choice, true);
  }

  var forced = null;
  try {
    forced = new URLSearchParams(window.location.search).get("theme");
  } catch (e) { /* very old browser: no override */ }
  if (forced !== "light" && forced !== "dark") forced = null;

  apply(forced || stored(), false);

  if (media) {
    var onSystem = function () { if (!forced && stored() === "system") apply("system", true); };
    if (media.addEventListener) media.addEventListener("change", onSystem); else if (media.addListener) media.addListener(onSystem);
  }
  // another tab changed it
  window.addEventListener("storage", function (e) { if (e.key === KEY && !forced) apply(stored(), true); });

  document.addEventListener("click", function (e) {
    var btn = e.target.closest ? e.target.closest("[data-theme-choice]") : null;
    if (btn) set(btn.dataset.themeChoice);
  });
  document.addEventListener("DOMContentLoaded", function () { syncButtons(forced || stored()); });

  window.AlphadeskTheme = {
    get: stored,
    set: set,
    isDark: function () { return root.classList.contains("dark"); },
  };
})();
