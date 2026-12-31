// Applies the saved colour theme before the page paints (light is the default; dark is opt-in).
(function () {
  try {
    if (localStorage.getItem("iflab-theme") === "dark") document.documentElement.dataset.theme = "dark";
  } catch (e) { /* storage blocked: stay light */ }
})();
