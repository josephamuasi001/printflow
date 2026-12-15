/* The upload page: details -> files and choices -> estimate -> send (Phase 7 M4).
   All prices come from the server; this page never calculates money. */
"use strict";

(function () {
  var P = Portal;
  var key = location.pathname.split("/")[2] || "";
  var base = "/p/" + encodeURIComponent(key) + "/api";
  var token = location.hash.slice(1) || null;
  var catalogue = null;
  var nodes = {}; // file id -> list item

  var UNPRICED = {
    no_service: "Choose a service to see a price.",
    pages_unknown: "Enter the number of pages to see a price.",
  };
  var DEFAULT_UNPRICED = "Staff will price this file at the counter.";

  function show(section) {
    ["start", "draft", "closed"].forEach(function (id) {
      P.byId(id).hidden = id !== section;
    });
  }

  function service(id) {
    if (!catalogue || !id) return null;
    for (var i = 0; i < catalogue.services.length; i++) {
      if (catalogue.services[i].id === id) return catalogue.services[i];
    }
    return null;
  }

  // --- metres typed by the customer -> whole millimetres, without floating point ---
  function metresToMm(text) {
    var value = String(text || "").trim();
    if (!/^\d{1,3}(\.\d{1,3})?$/.test(value)) return null;
    var parts = value.split(".");
    var decimals = ((parts[1] || "") + "000").slice(0, 3);
    var mm = parseInt(parts[0], 10) * 1000 + parseInt(decimals, 10);
    return mm > 0 ? mm : null;
  }

  function mmToMetres(mm) {
    if (mm === null || mm === undefined) return "";
    var whole = Math.floor(mm / 1000);
    var rest = String(mm % 1000);
    while (rest.length < 3) rest = "0" + rest;
    rest = rest.replace(/0+$/, "");
    return rest ? whole + "." + rest : String(whole);
  }

  // --- one file's form ---------------------------------------------------------------

  function fillServices(select, chosen) {
    select.textContent = "";
    select.appendChild(new Option("Not sure: staff will decide", ""));
    catalogue.services.forEach(function (s) {
      select.appendChild(new Option(s.name, s.id));
    });
    select.value = chosen || "";
  }

  function renderService(item, file) {
    var s = service(item.querySelector(".service").value);
    var choices = (file && file.service_id === (s && s.id) && file.choices) || {};
    var method = s ? s.pricing_method : null;

    var options = item.querySelector(".options");
    options.textContent = "";
    if (s) {
      s.options.forEach(function (option) {
        if (!option.choices.length) return;
        var label = P.element("label", option.label);
        var select = document.createElement("select");
        select.dataset.option = option.key;
        option.choices.forEach(function (choice) {
          select.appendChild(new Option(choice.label, choice.key));
        });
        var wanted = (choices.selections || {})[option.key];
        var standard = option.choices.filter(function (c) { return c.is_standard; })[0];
        select.value = wanted || (standard ? standard.key : option.choices[0].key);
        label.appendChild(select);
        options.appendChild(label);
      });
    }

    var needsPages = (method === "printing" || method === "tiered") && file.page_count === null;
    item.querySelector(".sides-row").hidden = method !== "printing";
    item.querySelector(".pages-row").hidden = !needsPages;
    item.querySelector(".size-row").hidden = method !== "area";
    item.querySelector(".quantity-row").hidden = method !== "per_unit";
    item.querySelector(".copies-row").hidden = method === "per_unit";
    if (choices.sides) item.querySelector(".sides").value = choices.sides;
    if (s && method === "per_unit") item.querySelector(".quantity-label").textContent = "Number of " + s.unit_label + "s";
    item.querySelector(".quantity").value = choices.quantity || "";
    item.querySelector(".width").value = mmToMetres(choices.width_mm);
    item.querySelector(".height").value = mmToMetres(choices.height_mm);

    var addons = item.querySelector(".addons");
    addons.textContent = "";
    if (s && s.addons.length) {
      var picked = {};
      (choices.addons || []).forEach(function (a) { picked[a.key] = a.quantity; });
      s.addons.forEach(function (addon) {
        var row = P.element("label", null, "addon");
        var box = document.createElement("input");
        box.type = "checkbox";
        box.dataset.addon = addon.key;
        box.checked = addon.key in picked;
        row.appendChild(box);
        row.appendChild(P.element("span", addon.label));
        if (addon.basis !== "flat") {
          var amount = document.createElement("input");
          amount.className = "addon-quantity";
          amount.inputMode = "decimal";
          amount.placeholder = addon.basis === "per_metre" ? "metres" : "how many";
          amount.value = picked[addon.key] || "";
          row.appendChild(amount);
        }
        addons.appendChild(row);
      });
    }
  }

  function updateEstimate(item, file) {
    var line = item.querySelector(".file-estimate");
    if (file.estimate) {
      line.textContent = "Estimate: " + file.estimate;
      line.className = "file-estimate";
    } else {
      line.textContent = UNPRICED[file.unpriced_reason] || DEFAULT_UNPRICED;
      line.className = "file-estimate unpriced";
    }
  }

  function collect(item) {
    var s = service(item.querySelector(".service").value);
    var note = item.querySelector(".note").value.trim();
    var body = { service_id: s ? s.id : null, note: note || null };
    if (!s) return body;
    var method = s.pricing_method;
    body.selections = {};
    item.querySelectorAll(".options select").forEach(function (select) {
      body.selections[select.dataset.option] = select.value;
    });
    if (method === "printing") body.sides = item.querySelector(".sides").value;
    if (!item.querySelector(".pages-row").hidden) {
      var pages = parseInt(item.querySelector(".pages").value, 10);
      if (pages > 0) body.pages = pages;
    }
    if (method === "area") {
      body.width_mm = metresToMm(item.querySelector(".width").value);
      body.height_mm = metresToMm(item.querySelector(".height").value);
      if (body.width_mm === null || body.height_mm === null) throw new Error("Enter the width and height in metres, e.g. 1.5");
    }
    if (method === "per_unit") {
      body.quantity = item.querySelector(".quantity").value.trim();
      if (!body.quantity) throw new Error("Enter the quantity.");
      body.copies = 1;
    } else {
      body.copies = parseInt(item.querySelector(".copies").value, 10) || 1;
    }
    body.addons = [];
    item.querySelectorAll(".addons .addon").forEach(function (row) {
      var box = row.querySelector("input[type=checkbox]");
      if (!box.checked) return;
      var amount = row.querySelector(".addon-quantity");
      body.addons.push({ key: box.dataset.addon, quantity: amount ? amount.value.trim() || "1" : "1" });
    });
    return body;
  }

  function buildFile(file) {
    var item = P.byId("file-template").content.firstElementChild.cloneNode(true);
    item.querySelector(".file-name").textContent = file.name;
    var facts = file.type_label + ", " + P.megabytes(file.size_bytes);
    if (file.page_count) facts += ", " + file.page_count + (file.page_count === 1 ? " page" : " pages");
    item.querySelector(".file-facts").textContent = "(" + facts + ")";
    fillServices(item.querySelector(".service"), file.service_id);
    item.querySelector(".copies").value = file.copies;
    item.querySelector(".pages").value = file.pages || "";
    item.querySelector(".note").value = file.note || "";
    renderService(item, file);
    item.querySelector(".service").addEventListener("change", function () {
      renderService(item, file);
    });
    item.querySelector(".save").addEventListener("click", function (event) {
      var body;
      try {
        body = collect(item);
      } catch (error) {
        P.showMessage(error.message);
        return;
      }
      busy(event.target, P.api(base + "/request/files/" + file.id, { method: "PUT", body: body, token: token }).then(function (draft) {
        render(draft);
        P.showMessage("Saved.", true);
      }));
    });
    item.querySelector(".remove").addEventListener("click", function (event) {
      busy(event.target, P.api(base + "/request/files/" + file.id, { method: "DELETE", token: token }).then(render));
    });
    updateEstimate(item, file);
    return item;
  }

  // --- the whole draft ---------------------------------------------------------------

  function render(draft) {
    show("draft");
    P.byId("reference").textContent = draft.reference;
    P.byId("expires").textContent = "send by " + P.time(draft.expires_at);
    P.byId("limits").textContent =
      "Up to " + catalogue.max_files + " files, " + catalogue.max_file_mb + " MB each, " +
      catalogue.max_request_mb + " MB in total. PDF, pictures (JPG, PNG), Word, Excel, PowerPoint, RTF or text files.";
    var list = P.byId("files");
    var seen = {};
    draft.files.forEach(function (file) {
      seen[file.id] = true;
      if (!nodes[file.id]) {
        nodes[file.id] = buildFile(file);
        list.appendChild(nodes[file.id]);
      } else {
        updateEstimate(nodes[file.id], file);
      }
    });
    Object.keys(nodes).forEach(function (id) {
      if (!seen[id]) {
        nodes[id].remove();
        delete nodes[id];
      }
    });
    var e = draft.estimate;
    var text;
    if (!draft.files.length) text = "Add a file to see an estimate.";
    else if (e.complete) text = e.total + " (estimate, not final)";
    else if (e.priced_files) text = e.total + " so far, plus " + e.unpriced_files + " file(s) staff will price (estimate, not final)";
    else text = "Staff will price your files at the counter.";
    P.byId("estimate").textContent = text;
    P.byId("send").disabled = !draft.files.length;
  }

  function busy(button, promise) {
    button.disabled = true;
    P.showMessage("");
    return promise.then(
      function () { button.disabled = false; },
      function (error) {
        button.disabled = false;
        handle(error);
      }
    );
  }

  function handle(error) {
    if (error.code === "already_submitted") {
      location.replace("/t/#" + token);
      return;
    }
    if (error.code === "expired" || (error.status === 404 && error.code === "not_found" && token)) {
      token = null;
      history.replaceState(null, "", location.pathname);
      nodes = {};
      P.byId("files").textContent = "";
      show("start");
    }
    P.showMessage(error.message);
  }

  function uploadFiles(files) {
    var queue = Array.prototype.slice.call(files);
    var progress = P.byId("progress");
    function next() {
      var file = queue.shift();
      if (!file) {
        progress.hidden = true;
        return Promise.resolve();
      }
      if (file.size > catalogue.max_file_mb * 1024 * 1024) {
        P.showMessage(file.name + " is larger than " + catalogue.max_file_mb + " MB.");
        return next();
      }
      progress.hidden = false;
      progress.textContent = "Uploading " + file.name + "…";
      return P.upload(base + "/request/files", file, token, function (percent) {
        progress.textContent = "Uploading " + file.name + "… " + percent + "%" + (percent === 100 ? " (checking the file)" : "");
      }).then(
        function (draft) {
          render(draft);
          return next();
        },
        function (error) {
          P.showMessage(file.name + ": " + error.message);
          if (error.code === "expired" || error.code === "already_submitted") {
            progress.hidden = true;
            handle(error);
            return null;
          }
          return next();
        }
      );
    }
    return next();
  }

  // --- start -------------------------------------------------------------------------

  P.byId("start-form").addEventListener("submit", function (event) {
    event.preventDefault();
    var button = event.target.querySelector("button");
    var body = { full_name: P.byId("full-name").value.trim(), phone: P.byId("phone").value.trim() };
    busy(button, P.api(base + "/requests", { method: "POST", body: body }).then(function (draft) {
      token = draft.token;
      history.replaceState(null, "", location.pathname + "#" + token);
      render(draft);
    }));
  });

  P.byId("file-input").addEventListener("change", function (event) {
    var input = event.target;
    P.showMessage("");
    uploadFiles(input.files).then(function () {
      input.value = "";
    });
  });

  P.byId("send").addEventListener("click", function (event) {
    var message = P.byId("send-message").value.trim();
    busy(event.target, P.api(base + "/request/submit", { method: "POST", body: { message: message || null }, token: token }).then(function () {
      location.replace("/t/#" + token);
    }));
  });

  P.api(base + "/catalogue").then(
    function (body) {
      catalogue = body;
      if (!token) {
        show("start");
        return;
      }
      return P.api(base + "/request", { token: token }).then(render, handle);
    },
    function (error) {
      if (error.status === 404) show("closed");
      else P.showMessage(error.message);
    }
  );
})();
