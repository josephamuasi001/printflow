/* The tracking page (Phase 7 M4; Phase 12): the order a customer sent, using
   the private token from the address's #fragment. No file names or phone.

   For an order sent from the portal it is also the payment page: the price in
   large print, then cash or MoMo. Choosing only tells the shop how the
   customer will pay; the shop records the payment when the money arrives and
   the page then shows it as paid. */
"use strict";

(function () {
  var P = Portal;
  var token = location.hash.slice(1);
  var REFRESH_MS = 60 * 1000;
  var WAITING_REFRESH_MS = 15 * 1000; // while a payment is in process
  // "?sent": arriving straight from the upload page (not secret; dropped from
  // the address at once so a bookmark does not show the note again).
  var justSent = location.search === "?sent";
  if (justSent) history.replaceState(null, "", location.pathname + location.hash);
  var current = null;
  var changing = false; // the customer pressed "Change how I pay"
  var timer = null;
  var noteShown = false; // the "sent" pop-up opens once and stays closed after

  function set(id, text) {
    P.byId(id).textContent = text;
  }

  function renderPayment(track) {
    var payment = track.payment;
    P.byId("pay").hidden = !payment;
    if (!payment) return;
    var paid = payment.status === "paid";
    P.byId("pay-due").hidden = paid;
    P.byId("pay-done").hidden = !paid;
    if (paid) {
      set("paid-amount", payment.paid);
      return;
    }
    // The full cost; what is still to pay (after a part payment) is below it.
    set("amount", payment.total);
    set("pay-order", "Order " + track.order_number + " · Request " + track.reference);
    // W3: online orders are paid by Mobile Money only (no counter to pay at).
    var online = payment.online === true;
    var choosing = !online && (payment.status === "unpaid" || changing);
    P.byId("pay-choose").hidden = !choosing;
    P.byId("pay-processing").hidden = choosing;
    P.byId("pay-momo").hidden = !payment.momo_number;
    P.byId("pay-change").hidden = online;
    P.byId("pay-wait-badge").hidden = online && !payment.momo_claim_id; // nothing sent yet
    renderClaim(payment, online);

    var momo = (online || payment.choice === "mobile_money") && payment.momo_number;
    P.byId("momo-details").hidden = !momo;
    if (momo) {
      set("pay-instructions", "Send " + payment.balance + " by Mobile Money to the shop's number below.");
      set("momo-number", payment.momo_number);
      set("momo-name", payment.momo_name);
      set("momo-reference", track.reference);
    } else if (online) {
      set("pay-instructions", "The shop has not set up Mobile Money yet. Please contact the shop about order " + track.order_number + ".");
    } else {
      set("pay-instructions", "Pay " + payment.balance + " in cash at the counter. Give the staff your order number, " + track.order_number + ".");
    }
    var part = P.byId("pay-part");
    part.hidden = !payment.paid_pesewas;
    part.textContent = payment.paid_pesewas ? "Received so far: " + payment.paid + ". Still to pay: " + payment.balance + "." : "";
  }

  // W3: the MoMo transaction ID box (online orders, MoMo offered, not yet paid).
  function renderClaim(payment, online) {
    var form = P.byId("momo-claim");
    form.hidden = !(online && payment.momo_number);
    var done = P.byId("momo-claim-done");
    done.hidden = !payment.momo_claim_id;
    done.textContent = payment.momo_claim_id
      ? "Transaction ID " + payment.momo_claim_id + " sent. The shop checks it, then prints your order. Wrong ID? Type the right one and send again."
      : "";
  }

  var STEP_STATES = { done: "done", current: "now", waiting: "not yet" };

  // The order's five steps, worked out by the shop's system from what has
  // actually happened (built with text nodes only, never HTML).
  function renderSteps(steps) {
    var list = P.byId("steps");
    list.hidden = !steps || steps.length === 0;
    list.textContent = "";
    (steps || []).forEach(function (step) {
      var item = document.createElement("li");
      item.className = "step step-" + step.state;
      if (step.state === "current") item.setAttribute("aria-current", "step");
      var mark = document.createElement("span");
      mark.className = "step-mark";
      mark.setAttribute("aria-hidden", "true");
      mark.textContent = step.state === "done" ? "✓" : "";
      var label = document.createElement("span");
      label.className = "step-label";
      label.textContent = step.label;
      var state = document.createElement("span");
      state.className = "visually-hidden";
      state.textContent = " (" + STEP_STATES[step.state] + ")";
      item.appendChild(mark);
      item.appendChild(label);
      item.appendChild(state);
      if (step.detail) {
        var detail = document.createElement("span");
        detail.className = "step-detail";
        detail.textContent = step.detail;
        item.appendChild(detail);
      }
      list.appendChild(item);
    });
  }

  function render(track) {
    current = track;
    renderSteps(track.progress);
    P.byId("request").hidden = false;
    var ordered = track.status === "ordered";
    set("reference", track.reference);
    set("status", track.status_label);
    set("submitted", track.submitted_at ? P.time(track.submitted_at) : "Not sent");
    set("file-count", String(track.files));
    // Requests sent before ordering from phones began only had an estimate.
    set("total-label", ordered ? "Total" : "Estimate");
    var total = track.total || "Not priced yet";
    if (!ordered && track.total) total += " (not final)";
    // Office and text files: the shop prices them after checking the file.
    if (ordered && track.counter_files) {
      var files = track.counter_files === 1 ? "1 file" : track.counter_files + " files";
      total = track.total_pesewas ? track.total + " so far, " + files + " priced by the shop" : "Priced by the shop after checking your files";
    }
    set("total", total);
    var hasOrder = Boolean(track.order_number);
    document.querySelectorAll(".order-row").forEach(function (node) {
      node.hidden = !hasOrder;
    });
    set("order-number", track.order_number || "");
    var shop = P.byId("shop-message");
    shop.hidden = !track.message;
    shop.textContent = track.message ? "Message from the shop: " + track.message : "";
    var note = P.byId("sent-note");
    note.hidden = !(justSent && ordered) || noteShown;
    if (!note.hidden) {
      // D3: the order's details on the "Order sent" screen.
      set("sent-order", track.order_number || "");
      set("sent-files", String(track.files));
      set("sent-total", track.counter_files ? (track.total_pesewas ? track.total + " so far" : "Priced by the shop") : track.total || "");
      var payment = track.payment;
      set(
        "sent-pay",
        payment && payment.choice === "mobile_money" ? "Mobile Money" : payment && payment.choice === "cash" ? "Cash at the counter" : "Choose on this page"
      );
      P.byId("sent-close").focus();
    }
    var update = P.byId("price-update");
    update.hidden = !track.price_update;
    update.textContent = track.price_update
      ? "The shop edited your file and updated its price from " + track.price_update.before + " to " + track.price_update.after + "."
      : "";
    renderPayment(track);
    schedule();
  }

  function schedule() {
    clearTimeout(timer);
    var waiting = current && current.payment && current.payment.status === "processing";
    timer = setTimeout(load, waiting ? WAITING_REFRESH_MS : REFRESH_MS);
  }

  function load() {
    return P.api("/api/track", { token: token }).then(
      function (track) {
        P.showMessage("");
        render(track);
      },
      function (error) {
        P.showMessage(error.status === 404 ? "This request was not found. Ask at the counter." : error.message);
        schedule();
      }
    );
  }

  function choose(method, button) {
    button.disabled = true;
    P.showMessage("");
    P.api("/api/track/payment", { method: "POST", body: { method: method }, token: token }).then(
      function (track) {
        button.disabled = false;
        changing = false;
        render(track);
      },
      function (error) {
        button.disabled = false;
        P.showMessage(error.message);
        load();
      }
    );
  }

  if (!token) {
    P.showMessage("Open the link you received after sending your files.");
    return;
  }
  P.byId("refresh").addEventListener("click", load);
  function closeNote() {
    noteShown = true;
    P.byId("sent-note").hidden = true;
  }
  P.byId("sent-close").addEventListener("click", closeNote);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !P.byId("sent-note").hidden) closeNote();
  });
  P.byId("pay-momo").addEventListener("click", function (event) {
    choose("mobile_money", event.currentTarget);
  });
  P.byId("pay-cash").addEventListener("click", function (event) {
    choose("cash", event.currentTarget);
  });
  P.byId("momo-claim").addEventListener("submit", function (event) {
    event.preventDefault();
    var input = P.byId("momo-claim-id");
    var button = P.byId("momo-claim-send");
    if (!input.value.trim()) {
      P.showMessage("Type the transaction ID from your MoMo message.");
      return;
    }
    button.disabled = true;
    P.showMessage("");
    P.api("/api/track/momo", { method: "POST", body: { transaction_id: input.value }, token: token }).then(
      function (track) {
        button.disabled = false;
        input.value = "";
        render(track);
      },
      function (error) {
        button.disabled = false;
        P.showMessage(error.message);
      }
    );
  });
  P.byId("pay-change").addEventListener("click", function () {
    changing = true;
    if (current) renderPayment(current);
  });
  load();
})();
