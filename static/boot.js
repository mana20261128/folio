(function () {
  var params = new URLSearchParams(location.search);
  if (params.get("motion") === "0") document.documentElement.classList.add("no-motion");
  var hash = location.hash;
  var nav = hash === "#library" || hash === "#groups" || hash === "#select" ? "library" : hash === "#upload" ? "upload" : hash === "#account" ? "account" : "search";
  document.documentElement.dataset.nav = nav;
})();
