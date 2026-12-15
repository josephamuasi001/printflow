/* The tracking page (Phase 7 M4): status of one request, using the private
   token from the address's #fragment. No file names, phone or payment. */
"use strict";

(function () {
  var P = Portal;
  var token = location.hash.slice(1);
  var REFRESH_MS = 60 * 1000;

  function set(id, text) {
    P.byId(id).textContent = text;
  }

  function render(track) {
    P.byId("request").hidden = false;
    set("reference", track.reference);
    set("status", track.status_label);
    set("submitted", track.submitted_at ? P.time(track.submitted_at) : "Not sent");
    set("file-count", String(track.files));
    var estimate = track.estimate ? track.estimate + " (not final)" : "Staff will price your files";
    if (track.estimate && track.unpriced_files) estimate += ", plus " + track.unpriced_files + " file(s) staff will price";
    set("estimate", estimate);
    var hasOrder = Boolean(track.order_number);
    document.querySelectorAll(".order-row").forEach(function (node) {
      node.hidden = !hasOrder;
    });
    set("order-number", track.order_number || "");
    set("order-status", track.order_status || "");
    var shop = P.byId("shop-message");
    shop.hidden = !track.message;
    shop.textContent = track.message ? "Message from the shop: " + track.message : "";
  }

  function load() {
    return P.api("/api/track", { token: token }).then(
      function (track) {
        P.showMessage("");
        render(track);
      },
      function (error) {
        P.showMessage(error.status === 404 ? "This request was not found. Ask at the counter." : error.message);
      }
    );
  }

  if (!token) {
    P.showMessage("Open the link you received after sending your files.");
    return;
  }
  P.byId("refresh").addEventListener("click", load);
  load();
  setInterval(load, REFRESH_MS);
})();
