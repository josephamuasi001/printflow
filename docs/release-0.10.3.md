# PrintFlow 0.10.3: clearer choices on the customer page

The owner asked for a portrait / landscape option on the customer page. It existed since 0.6.2 (O-series) but was
an unlabelled list reading "Auto orientation" that customers did not notice.

## What changed since 0.10.2
- Customer page (portal.html / portal.js / portal.css, used by the Wi-Fi portal and the online portal): each file
  shows **Auto · Portrait · Landscape** as three buttons (role="radio") with a small page drawing each. They set the
  existing orientation list, now hidden, so what is saved and priced is unchanged. "Auto prints each page the way it
  is in the file" shows only while Auto is chosen.
- Colour, Sides, Copies and Page orientation have visible labels; Copies is its own row.

No backend or database change (head stays 0022).

## Verification
- Phone-sized screen (390 px), test shop's Wi-Fi portal: Landscape, Auto and Portrait were each saved and still
  chosen after reloading; an order was sent and staff saw file 1 as portrait and file 2 as automatic.
- Portal and portal-order suites passed.
