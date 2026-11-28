(function () {
  var params = new URLSearchParams(location.search);
  if (params.get("motion") === "0") document.documentElement.classList.add("no-motion");
  var hash = location.hash;
  var nav = hash === "#library" || hash === "#select" ? "library" : hash === "#upload" ? "upload" : "search";
  document.documentElement.dataset.nav = nav;
})();
