/* The upload page (Phase 7 M4; Phase 12): details -> files and how each is
   printed -> price -> send. Every price comes from the server; this page never
   calculates money. Sending creates the order; if the shop's prices changed
   since the customer last saw them, the server refuses with the new prices
   and the customer confirms by pressing Send again. */
"use strict";

(function () {
  var P = Portal;
  // W-series: the online portal's address is plain (/o/); the Wi-Fi one has the access key (/p/<key>/).
  var online = location.pathname.indexOf("/o/") === 0;
  var key = online ? "" : location.pathname.split("/")[2] || "";
  var base = online ? "/o/api" : "/p/" + encodeURIComponent(key) + "/api";
  var token = location.hash.slice(1) || null;
  var options = null; // GET /options
  var draft = null; // the last request the server returned
  var nodes = {}; // file id -> list item
  var saving = {}; // file id -> {timer, inFlight, again, busy, gone}
  var invalid = {}; // file id -> true while a choice on the page cannot be saved
  var sending = false;
  var screen = "start";
  var thumbs = {}; // file id -> picture address (blob:), fetched once with the token
  var payMethod = "cash"; // D3: chosen before sending

  var TYPING_DELAY_MS = 600;
  var UNPRICED = {
    not_offered: "This choice is not available right now. Choose another, or remove the file and ask at the counter.",
    pages_unknown: "The pages of this file could not be counted. Remove it and ask at the counter.",
    colour_pages_unfit: "Check the colour pages: they do not fit this file's pages.",
  };
  // K2: "Some pages in colour" is a choice of the colour list on this page
  // only; it is sent as colour "colour" plus the typed page list.
  var SOME = "some_pages";
  var SOME_LABEL = "Some pages in colour";
  var PAGES_EXAMPLE = "for example 1, 3, 7-9";
  var DEFAULT_UNPRICED = "Prices are not available right now. Please ask at the counter.";
  var TYPE_REFUSED =
    "This kind of file cannot be sent here. Send PDF, photos (JPG, PNG), Word, Excel, PowerPoint, RTF or text files, or ask at the counter.";
  // Word, Excel, PowerPoint, RTF and text files: the shop counts the pages
  // after checking the file, then prices it (the order waits until then).
  var COUNTER = "priced_by_shop";
  var COUNTER_TEXT = "Price confirmed by the shop after checking your file.";
  // P5: the shop's computer is counting the pages of a Word, Excel or
  // PowerPoint file right now; the price follows in a few seconds.
  var COUNTING = "counting_pages";
  var COUNTING_TEXT = "Counting the pages on the shop's computer…";
  var countingTimer = null;

  var TITLES = { start: "Your details", draft: "Your files", review: "Review and pay", closed: "Send your files" };

  function show(section) {
    screen = section;
    ["start", "draft", "review", "closed"].forEach(function (id) {
      P.byId(id).hidden = id !== section;
    });
    P.byId("screen-title").textContent = TITLES[section];
    P.byId("back").hidden = section !== "review";
    journey(section === "start" ? 0 : section === "draft" ? 1 : section === "review" ? 2 : -1);
    window.scrollTo(0, 0);
  }

  /* The three steps at the top: details, files, price and send. Only marks
     where the customer is; it never decides anything. */
  function journey(current) {
    var list = P.byId("journey");
    list.hidden = current < 0;
    Array.prototype.forEach.call(list.children, function (step, index) {
      step.className = "journey-step" + (index < current ? " journey-done" : index === current ? " journey-current" : "");
      if (index === current) step.setAttribute("aria-current", "step");
      else step.removeAttribute("aria-current");
    });
  }

  function closed(text) {
    P.byId("closed-text").textContent = text || "Please ask at the counter.";
    show("closed");
  }

  function fileById(id) {
    if (!draft) return null;
    for (var i = 0; i < draft.files.length; i++) {
      if (draft.files[i].id === id) return draft.files[i];
    }
    return null;
  }

  function anySaving() {
    return Object.keys(saving).some(function (id) {
      return saving[id].busy;
    });
  }

  // --- one file ------------------------------------------------------------------------------

  function fillSelect(select, entries) {
    select.textContent = "";
    entries.forEach(function (entry) {
      select.appendChild(new Option(entry.label, entry.key));
    });
  }

  function facts(file) {
    var parts = [file.type_label];
    if (file.page_count) parts.push(file.page_count + (file.page_count === 1 ? " page" : " pages"));
    parts.push(P.megabytes(file.size_bytes));
    return parts.join(" · ");
  }

  /* D1: the first page as a small picture, fetched with the private token in a
     header (never in an address) and shown from a blob: address. */
  function loadThumb(item, file) {
    if (thumbs[file.id]) {
      showThumb(item, thumbs[file.id]);
      return;
    }
    if (!file.has_thumbnail) return;
    thumbs[file.id] = "loading";
    fetch(base + "/request/files/" + file.id + "/thumbnail", {
      headers: { "X-Portal-Token": token },
      cache: "no-store",
      credentials: "omit",
    }).then(function (response) {
      if (!response.ok) throw new Error("no picture");
      return response.blob();
    }).then(function (blob) {
      thumbs[file.id] = URL.createObjectURL(blob);
      if (nodes[file.id]) showThumb(nodes[file.id], thumbs[file.id]);
      if (screen === "review") renderReview();
    }, function () {
      delete thumbs[file.id];
    });
  }

  function showThumb(item, url) {
    if (url === "loading") return;
    var img = item.querySelector(".file-thumb-img");
    if (img.src !== url) img.src = url;
    img.hidden = false;
    item.querySelector(".file-thumb-icon").hidden = true;
    item.querySelector(".file-thumb").className = "file-thumb has-picture";
  }

  /* K2: offer "Some pages in colour" only for files that may have more
     than one page (Office files are still uncounted). */
  function fillColours(item, file) {
    var select = item.querySelector(".colour");
    var entries = options.colours.slice();
    if (options.mixed_colour && file.page_count !== 1) entries.push({ key: SOME, label: SOME_LABEL });
    var current = select.value;
    if (select.options.length === entries.length) return;
    fillSelect(select, entries);
    if (current) select.value = current;
  }

  function showColourPages(item) {
    var mixed = item.querySelector(".colour").value === SOME;
    item.querySelector(".colour-pages-field").hidden = !mixed;
    // The longer label gets a row of its own on narrow phones.
    item.classList.toggle("file--mixed", mixed);
  }

  /* Put the server's choices for this file into its controls. */
  function sync(item, file) {
    fillColours(item, file);
    var colour = item.querySelector(".colour");
    colour.value = file.colour_pages ? SOME : file.colour || options.colours[0].key;
    if (colour.selectedIndex < 0) colour.selectedIndex = 0;
    item.querySelector(".colour-pages").value = file.colour_pages || "";
    showColourPages(item);
    item.querySelector(".sides").value = file.sides || "single";
    item.querySelector(".orientation").value = file.orientation || "";
    showOrientation(item);
    item.querySelector(".copies").value = String(file.copies);
    item.querySelector(".laminate").checked = Boolean(file.laminate);
    item.querySelector(".note").value = file.note || "";
    // One page prints on one side whichever is chosen. Pages of Office
    // files are not known yet, so both choices stay open.
    item.querySelector(".sides-field").hidden = !(file.page_count > 1 || file.unpriced_reason === COUNTER || file.unpriced_reason === COUNTING);
  }

  function showOrientation(item) {
    var chosen = item.querySelector(".orientation").value;
    Array.prototype.forEach.call(item.querySelectorAll(".orient-choice"), function (button) {
      button.setAttribute("aria-checked", String(button.getAttribute("data-orientation") === chosen));
    });
    item.querySelector(".orient-hint").hidden = chosen !== "";
  }

  function showPrice(item, file) {
    var line = item.querySelector(".file-price");
    if (invalid[file.id]) return; // the field's own message stays until it is fixed
    if (saving[file.id] && saving[file.id].busy) {
      line.textContent = "Updating the price…";
      line.className = "file-price pending";
    } else if (file.price) {
      line.textContent = file.price;
      line.className = "file-price";
    } else if (file.unpriced_reason === COUNTING) {
      line.textContent = COUNTING_TEXT;
      line.className = "file-price pending";
    } else if (file.unpriced_reason === COUNTER) {
      line.textContent = COUNTER_TEXT;
      line.className = "file-price counter";
    } else {
      line.textContent = UNPRICED[file.unpriced_reason] || DEFAULT_UNPRICED;
      line.className = "file-price unpriced";
    }
  }

  function collect(item) {
    var copiesText = item.querySelector(".copies").value.trim();
    var copies = /^\d{1,6}$/.test(copiesText) ? parseInt(copiesText, 10) : NaN;
    if (!(copies >= 1 && copies <= options.max_copies)) {
      throw new Error("Enter a number of copies from 1 to " + options.max_copies + ".");
    }
    var note = item.querySelector(".note").value.trim();
    var colour = item.querySelector(".colour").value;
    var colourPages = null;
    if (colour === SOME) {
      // The shop checks the pages against the file; this only catches an empty box.
      colourPages = item.querySelector(".colour-pages").value.trim();
      if (!colourPages) throw new Error("Type the pages to print in colour, " + PAGES_EXAMPLE + ".");
      colour = "colour";
    }
    return {
      colour: colour,
      sides: item.querySelector(".sides").value,
      // O1: "" is Automatic (each page as the file has it); free either way.
      orientation: item.querySelector(".orientation").value || null,
      copies: copies,
      laminate: Boolean(options.lamination) && item.querySelector(".laminate").checked,
      note: note || null,
      colour_pages: colourPages,
    };
  }

  /* Save this file's choices after a short pause (typing) or at once.
     Only one save per file is on its way at a time: the server could handle
     two at once in either order, so a change made meanwhile is sent after
     the first save returns, and the last change always wins. */
  function schedule(id, delay) {
    var state = saving[id] || (saving[id] = { timer: null, inFlight: false, again: false, busy: false, gone: false });
    clearTimeout(state.timer);
    state.busy = true;
    hidePriceChanged();
    refresh();
    state.timer = setTimeout(function () {
      state.timer = null;
      save(id);
    }, delay);
  }

  /* After a save returns: send the newer change, or show the result. */
  function settle(id, state) {
    state.inFlight = false;
    if (state.gone) return false;
    if (state.again) {
      state.again = false;
      save(id);
      return false;
    }
    if (state.timer) return false; // a typed change will be saved shortly
    state.busy = false;
    return true;
  }

  function save(id) {
    var state = saving[id];
    var item = nodes[id];
    if (!state || !item || state.gone) return;
    if (state.inFlight) {
      state.again = true;
      return;
    }
    var body;
    try {
      body = collect(item);
    } catch (error) {
      state.busy = false;
      invalid[id] = true;
      var line = item.querySelector(".file-price");
      line.textContent = error.message;
      line.className = "file-price unpriced";
      refresh();
      return;
    }
    delete invalid[id];
    state.inFlight = true;
    P.api(base + "/request/files/" + id, { method: "PUT", body: body, token: token }).then(
      function (updated) {
        if (settle(id, state)) render(updated, false);
        else refresh();
      },
      function (error) {
        if (!settle(id, state)) return;
        if (error.status === 422 && /pages/.test(error.code || "")) {
          // K2: a page list the shop cannot use. Keep what was typed and say
          // why next to the file, until it is fixed.
          invalid[id] = true;
          var line = item.querySelector(".file-price");
          line.textContent = error.message;
          line.className = "file-price unpriced";
          refresh();
          return;
        }
        var file = fileById(id);
        if (file) sync(item, file); // back to what the shop has
        handle(error);
        refresh();
      }
    );
  }

  function removeFile(id, button) {
    button.disabled = true;
    var state = saving[id];
    if (state) {
      clearTimeout(state.timer);
      state.gone = true; // a save still on its way is ignored
      state.busy = false;
    }
    delete invalid[id];
    P.showMessage("");
    P.api(base + "/request/files/" + id, { method: "DELETE", token: token }).then(
      function (updated) {
        render(updated, false);
      },
      function (error) {
        button.disabled = false;
        if (state) state.gone = false;
        handle(error);
        refresh();
      }
    );
  }

  function buildFile(file) {
    var item = P.byId("file-template").content.firstElementChild.cloneNode(true);
    item.querySelector(".file-name").textContent = file.name;
    item.querySelector(".file-facts").textContent = facts(file);
    fillSelect(item.querySelector(".sides"), options.sides);
    item.querySelector(".copies").max = String(options.max_copies);
    if (options.lamination) {
      item.querySelector(".laminate-field").hidden = false;
      item.querySelector(".laminate-label").textContent =
        options.lamination.label + " (" + options.lamination.price + " for this file, whatever the pages or copies)";
    }
    sync(item, file);

    item.querySelector(".colour").addEventListener("change", function () {
      showColourPages(item);
      var pages = item.querySelector(".colour-pages");
      if (item.querySelector(".colour").value === SOME && !pages.value.trim()) {
        pages.focus(); // saved once the pages are typed
        return;
      }
      schedule(file.id, 0);
    });
    // The three orientation buttons set the hidden list, which is saved.
    Array.prototype.forEach.call(item.querySelectorAll(".orient-choice"), function (button) {
      button.addEventListener("click", function () {
        var list = item.querySelector(".orientation");
        if (list.value === button.getAttribute("data-orientation")) return;
        list.value = button.getAttribute("data-orientation");
        showOrientation(item);
        list.dispatchEvent(new Event("change", { bubbles: true }));
      });
    });
    [".sides", ".orientation", ".laminate"].forEach(function (selector) {
      item.querySelector(selector).addEventListener("change", function () {
        schedule(file.id, 0);
      });
    });
    [".copies", ".note", ".colour-pages"].forEach(function (selector) {
      item.querySelector(selector).addEventListener("input", function () {
        schedule(file.id, TYPING_DELAY_MS);
      });
    });
    // "−" and "+" change the copies box and save it like typing would.
    [[".step-down", -1], [".step-up", 1]].forEach(function (pair) {
      item.querySelector(pair[0]).addEventListener("click", function () {
        var box = item.querySelector(".copies");
        var now = parseInt(box.value, 10);
        if (!(now >= 1)) now = 1;
        var next = Math.min(options.max_copies, Math.max(1, now + pair[1]));
        if (next === now && String(now) === box.value) return;
        box.value = String(next);
        box.dispatchEvent(new Event("input", { bubbles: true }));
      });
    });
    item.querySelector(".remove").addEventListener("click", function (event) {
      removeFile(file.id, event.currentTarget);
    });
    return item;
  }

  // --- the whole request -----------------------------------------------------------------------

  /* Show a request from the server. resync: also reset every file's
     controls to the server's choices (not while the customer is editing). */
  function render(updated, resync) {
    draft = updated;
    if (screen !== "draft" && screen !== "review") show("draft");
    P.byId("reference").textContent = draft.reference;
    P.byId("expires").textContent = "send by " + P.time(draft.expires_at);
    var list = P.byId("files");
    var seen = {};
    draft.files.forEach(function (file) {
      seen[file.id] = true;
      if (!nodes[file.id]) {
        nodes[file.id] = buildFile(file);
        list.appendChild(nodes[file.id]);
      } else if (resync && !(saving[file.id] && saving[file.id].busy)) {
        delete invalid[file.id];
        sync(nodes[file.id], file);
      }
      nodes[file.id].querySelector(".file-facts").textContent = facts(file);
      loadThumb(nodes[file.id], file);
    });
    Object.keys(nodes).forEach(function (id) {
      if (!seen[id]) {
        nodes[id].remove();
        if (thumbs[id] && thumbs[id] !== "loading") URL.revokeObjectURL(thumbs[id]);
        delete thumbs[id];
        delete nodes[id];
        delete saving[id];
        delete invalid[id];
      }
    });
    refresh();
  }

  /* Prices, the total and whether Send can be pressed now. */
  function refresh() {
    if (!draft) return;
    draft.files.forEach(function (file) {
      if (nodes[file.id]) showPrice(nodes[file.id], file);
    });
    var quote = draft.quote;
    var busy = anySaving();
    var hasInvalid = Object.keys(invalid).length > 0;
    var total;
    if (!draft.files.length) total = "Add a file to see the price.";
    else if (busy) total = "Updating the price…";
    else if (quote.counting_files) total = "Counting the pages of your " + (quote.counting_files === 1 ? "file" : "files") + "… the price follows in a moment.";
    else if (!quote.complete) total = quote.total + " so far. " + quote.unpriced_files + " file(s) cannot be ordered here.";
    else if (!quote.counter_files) total = "Total: " + quote.total;
    else if (!quote.priced_files) total = "The shop confirms your price after checking your files.";
    else total = "Total so far: " + quote.total + ", plus " + quote.counter_files +
      (quote.counter_files === 1 ? " file" : " files") + " priced by the shop.";
    P.byId("total").textContent = total;
    var bar = quote.total;
    if (quote.counter_files) bar = quote.priced_files ? quote.total + " +" : "By the shop";
    if (quote.counting_files) bar = "…";
    P.byId("bar-total").textContent = !draft.files.length ? "—" : busy ? "…" : bar;
    P.byId("review-total").textContent = P.byId("bar-total").textContent;
    P.byId("empty-files").hidden = draft.files.length > 0;
    var count = P.byId("file-count");
    count.hidden = !draft.files.length;
    count.textContent = draft.files.length ? "(" + draft.files.length + ")" : "";

    var hint = "";
    if (!draft.files.length) hint = "Add at least one file.";
    else if (busy) hint = "Updating the price…";
    else if (hasInvalid) hint = "Check the copies and colour pages of each file.";
    else if (quote.counting_files) hint = "Wait a moment: the pages are being counted.";
    else if (!quote.complete) hint = "Remove the files that cannot be priced, or ask at the counter.";
    P.byId("send-hint").textContent = hint;
    P.byId("continue").disabled = Boolean(hint);
    P.byId("review-hint").textContent = hint;
    P.byId("send").disabled = sending || Boolean(hint);
    if (screen === "review") renderReview();
    watchCounting(quote.counting_files > 0);
  }

  /* While a file's pages are being counted, ask for the request again every
     2 seconds until every count is in (then the price shows). */
  function watchCounting(active) {
    if (!active || countingTimer || !token) return;
    countingTimer = setTimeout(function () {
      countingTimer = null;
      P.api(base + "/request", { token: token }).then(function (current) {
        render(current, true);
      }, function () {});
    }, 2000);
  }

  // --- D3: review and pay ----------------------------------------------------------------------

  function renderReview() {
    if (!draft) return;
    var pictures = P.byId("summary-thumbs");
    pictures.textContent = "";
    draft.files.slice(0, 3).forEach(function (file) {
      var url = thumbs[file.id];
      var box = document.createElement("span");
      box.className = "summary-thumb";
      if (url && url !== "loading") {
        var img = document.createElement("img");
        img.src = url;
        img.alt = "";
        box.appendChild(img);
      }
      pictures.appendChild(box);
    });
    var copies = draft.files.reduce(function (sum, file) { return sum + file.copies; }, 0);
    P.byId("summary-files").textContent =
      draft.files.length + (draft.files.length === 1 ? " file" : " files") + " · " + copies + (copies === 1 ? " copy" : " copies");
    var shop = P.shop || {};
    P.byId("collect-where").textContent = [shop.location, shop.phone].filter(Boolean).join(" · ") || "At the shop's counter";

    // Only a full price can be paid now; files priced by the shop are paid later.
    var later = draft.quote.counter_files > 0;
    P.byId("pay-later").hidden = !later;
    // Online orders pay like Wi-Fi ones: cash at the counter or Mobile Money (owner's correction).
    P.byId("choose-cash").hidden = later;
    var momoOffered = Boolean(options && options.momo_number) && !later;
    P.byId("choose-momo").hidden = !momoOffered;
    if (!momoOffered && payMethod === "mobile_money") payMethod = "cash";
    P.byId("choose-cash").setAttribute("aria-checked", String(payMethod === "cash"));
    P.byId("choose-momo").setAttribute("aria-checked", String(payMethod === "mobile_money"));
    var momo = momoOffered && payMethod === "mobile_money";
    P.byId("momo-preview").hidden = !momo;
    if (momo) {
      P.byId("momo-preview-number").textContent = options.momo_number;
      P.byId("momo-preview-name").textContent = options.momo_name || "";
      P.byId("momo-preview-reference").textContent = draft.reference;
    }
  }

  function choosePay(method) {
    payMethod = method;
    renderReview();
  }

  function hidePriceChanged() {
    P.byId("price-changed").hidden = true;
  }

  function priceChanged(error) {
    var before = draft ? draft.quote.total : "";
    var updated = error.details && error.details.request;
    if (!updated) {
      P.showMessage(error.message);
      return;
    }
    render(updated, true);
    var text = updated.quote.total === before
      ? "The shop updated its prices. Your total is still " + updated.quote.total + "."
      : "It was " + before + ", it is now " + updated.quote.total + ".";
    P.byId("price-changed-text").textContent = text;
    if (screen !== "review") show("review");
    P.byId("price-changed").hidden = false;
    P.byId("price-changed").scrollIntoView({ block: "nearest" });
  }

  function handle(error) {
    if (error.code === "already_submitted") {
      location.replace("/t/#" + token);
      return;
    }
    if (error.code === "not_available") {
      closed(error.message);
      return;
    }
    if (error.code === "expired" || (error.status === 404 && error.code === "not_found" && token)) {
      token = null;
      draft = null;
      history.replaceState(null, "", location.pathname);
      nodes = {};
      saving = {};
      invalid = {};
      P.byId("files").textContent = "";
      show("start");
    }
    P.showMessage(error.message);
  }

  function extensionAllowed(name) {
    // Before the page's settings arrive, let the server decide (it checks every file anyway).
    if (!options) return true;
    var dot = name.lastIndexOf(".");
    var extension = dot >= 0 ? name.slice(dot).toLowerCase() : "";
    return options.accepted_extensions.indexOf(extension) >= 0;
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
      if (!extensionAllowed(file.name)) {
        P.showMessage(file.name + ": " + TYPE_REFUSED);
        return next();
      }
      if (file.size > options.max_file_mb * 1024 * 1024) {
        P.showMessage(file.name + " is larger than " + options.max_file_mb + " MB.");
        return next();
      }
      progress.hidden = false;
      progress.textContent = "Uploading " + file.name + "…";
      return P.upload(base + "/request/files", file, token, function (percent) {
        progress.textContent = "Uploading " + file.name + "… " + percent + "%" + (percent === 100 ? " (checking the file)" : "");
      }).then(
        function (updated) {
          render(updated, false);
          return next();
        },
        function (error) {
          if (["expired", "already_submitted", "not_available"].indexOf(error.code) >= 0) {
            progress.hidden = true;
            handle(error);
            return null;
          }
          P.showMessage(file.name + ": " + error.message);
          return next();
        }
      );
    }
    return next();
  }

  function setUp() {
    P.byId("limits").textContent =
      "Printed on " + (options.paper || "A4") + " paper. Up to " + options.max_files + " files, " +
      options.max_file_mb + " MB each, " + options.max_request_mb + " MB in total.";
    P.byId("file-input").accept = options.accepted_extensions.join(",");
  }

  // --- start and send ----------------------------------------------------------------------------

  P.byId("start-form").addEventListener("submit", function (event) {
    event.preventDefault();
    var button = event.target.querySelector("button");
    var body = { full_name: P.byId("full-name").value.trim(), phone: P.byId("phone").value.trim() };
    button.disabled = true;
    P.showMessage("");
    P.api(base + "/requests", { method: "POST", body: body }).then(
      function (started) {
        button.disabled = false;
        token = started.token;
        history.replaceState(null, "", location.pathname + "#" + token);
        render(started, true);
      },
      function (error) {
        button.disabled = false;
        handle(error);
      }
    );
  });

  P.byId("file-input").addEventListener("change", function (event) {
    var input = event.target;
    P.showMessage("");
    uploadFiles(input.files).then(function () {
      input.value = "";
    });
  });

  P.byId("continue").addEventListener("click", function () {
    if (P.byId("continue").disabled) return;
    show("review");
    renderReview();
  });
  P.byId("back").addEventListener("click", function () {
    show("draft");
  });
  P.byId("choose-cash").addEventListener("click", function () {
    choosePay("cash");
  });
  P.byId("choose-momo").addEventListener("click", function () {
    choosePay("mobile_money");
  });

  P.byId("send").addEventListener("click", function () {
    if (!draft || anySaving()) return;
    var message = P.byId("send-message").value.trim();
    var body = {
      message: message || null,
      quoted_total_pesewas: draft.quote.total_pesewas,
      price_list_version: draft.quote.price_list_version,
    };
    sending = true;
    hidePriceChanged();
    P.showMessage("");
    refresh();
    var payable = draft.quote.counter_files === 0;
    P.api(base + "/request/submit", { method: "POST", body: body, token: token }).then(
      function () {
        // D3: tell the shop how the customer will pay (they can change it later).
        var told = payable
          ? P.api("/api/track/payment", { method: "POST", body: { method: payMethod }, token: token }).catch(function () {})
          : Promise.resolve();
        return told.then(function () {
          location.replace("/t/?sent#" + token);
        });
      },
      function (error) {
        sending = false;
        if (error.code === "price_changed") priceChanged(error);
        else handle(error);
        refresh();
      }
    );
  });

  P.api(base + "/options").then(
    function (body) {
      options = body;
      if (!options.available) {
        closed(options.message);
        if (token) P.byId("closed-text").textContent += " If you already sent your files, open the link you received to check your order.";
        return;
      }
      setUp();
      if (!token) {
        show("start");
        return;
      }
      return P.api(base + "/request", { token: token }).then(function (current) {
        render(current, true);
      }, handle);
    },
    function (error) {
      if (error.status === 404) closed();
      else P.showMessage(error.message);
    }
  );
})();
