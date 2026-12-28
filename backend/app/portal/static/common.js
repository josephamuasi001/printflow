/* Shared helpers for the customer portal pages (Phase 7 M4; Phase 12).
   Data from the server is only ever inserted with textContent, never as HTML.
   Nothing is stored in the browser: the request's private token lives in the
   address's #fragment, which browsers never send to the server. */
"use strict";

var Portal = (function () {
  function byId(id) {
    return document.getElementById(id);
  }

  function element(tag, text, className) {
    var node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (className) node.className = className;
    return node;
  }

  function showMessage(text, ok) {
    var box = byId("message");
    box.textContent = text;
    box.className = ok ? "message ok" : "message";
    box.hidden = !text;
    if (text) box.scrollIntoView({ block: "nearest" });
  }

  function errorFrom(status, body) {
    var message = (body && body.error && body.error.message) || "Something went wrong. Please try again.";
    var error = new Error(message);
    error.status = status;
    error.code = body && body.error && body.error.code;
    error.details = (body && body.error && body.error.details) || null;
    return error;
  }

  function parse(text) {
    try {
      return text ? JSON.parse(text) : null;
    } catch (ignored) {
      return null;
    }
  }

  /* JSON request. options: {method, body, token} */
  function api(path, options) {
    options = options || {};
    var headers = { Accept: "application/json" };
    if (options.token) headers["X-Portal-Token"] = options.token;
    var init = { method: options.method || "GET", headers: headers, cache: "no-store", credentials: "omit" };
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    return fetch(path, init).then(
      function (response) {
        return response.text().then(function (text) {
          var body = parse(text);
          if (!response.ok) throw errorFrom(response.status, body);
          return body;
        });
      },
      function () {
        throw errorFrom(0, { error: { message: "Cannot reach the shop's computer. Check that you are on the shop's Wi-Fi.", code: "offline" } });
      }
    );
  }

  /* Raw file upload with progress (fetch cannot report upload progress). */
  function upload(path, file, token, onProgress) {
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open("POST", path);
      xhr.setRequestHeader("X-Portal-Token", token);
      xhr.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = function (event) {
        if (event.lengthComputable) onProgress(Math.floor((event.loaded / event.total) * 100));
      };
      xhr.onload = function () {
        var body = parse(xhr.responseText);
        if (xhr.status >= 200 && xhr.status < 300) resolve(body);
        else reject(errorFrom(xhr.status, body));
      };
      xhr.onerror = function () {
        reject(errorFrom(0, { error: { message: "The upload was interrupted. Check the Wi-Fi and try again.", code: "offline" } }));
      };
      xhr.send(file);
    });
  }

  function time(iso) {
    if (!iso) return "";
    var date = new Date(iso);
    return date.toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  function megabytes(bytes) {
    if (bytes < 1024 * 1024) return Math.max(1, Math.round(bytes / 1024)) + " KB";
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  /* S3: the shop's own name (and phone and location in the footer). The
     page works the same if this fails; it then just says PrintFlow. */
  function showShop() {
    // The online pages always arrive over HTTPS through Cloudflare; the Wi-Fi
    // portal is plain HTTP on the shop's network.
    var reach = byId("foot-reach");
    if (reach && location.protocol === "https:") reach.textContent = " · order online, collect at the shop";
    api("/api/shop").then(function (shop) {
      if (!shop) return;
      result.shop = shop;
      // D2: the shop's own colour (checked by the server: "#RRGGBB", dark
      // enough for white writing). Set through the CSS object model, which
      // the page's security policy allows (no inline style in the markup).
      if (/^#[0-9A-Fa-f]{6}$/.test(shop.colour || "")) {
        document.documentElement.style.setProperty("--brand", shop.colour);
        var meta = document.querySelector('meta[name="theme-color"]');
        if (meta) meta.setAttribute("content", shop.colour);
      }
      if (!shop.name) return;
      Array.prototype.forEach.call(document.querySelectorAll(".shop-name"), function (node) {
        node.textContent = shop.name;
      });
      document.title = shop.name + " – " + document.title;
      var contact = [shop.location, shop.phone].filter(Boolean).join(" · ");
      var box = byId("shop-contact");
      if (box && contact) {
        box.textContent = contact;
        box.hidden = false;
      }
    }, function () {});
  }

  var result = {
    byId: byId,
    element: element,
    showMessage: showMessage,
    api: api,
    upload: upload,
    time: time,
    megabytes: megabytes,
    shop: null, // D3: the shop's name, phone, location and colour once loaded
  };
  showShop();
  return result;
})();
