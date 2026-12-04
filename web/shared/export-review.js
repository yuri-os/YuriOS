/* The export scrub's refusal, rendered: what matched, and where in the card.

   Both rooms that export — the dashboard drawer and the studio — open the same
   dialog for it, so this is the one place that decides what it says. A match
   arrives with `where`: the card field, the line, and the card's own words
   either side (`before` / `match` / `after`). They go into text nodes and a
   <mark>, never markup — a card is somebody's prose, and the passages under
   review are exactly the ones nobody has vetted.

   `review_required` can be overridden by the person reading this; `leak` (a
   credential) cannot, so the dialog still shows where it is and offers no
   button. */
import { element } from "./dom.js";

export function exportReview(error) {
  const overlaps = Array.isArray(error?.overlaps) ? error.overlaps : [];
  const canOverride = error?.code === "review_required";
  const hard = overlaps.some((overlap) => overlap?.hard);
  return {
    canOverride,
    title: !canOverride ? "A secret is in her card"
      : hard ? "Check these before you share her" : "Passages she learned from you",
    confirm: hard ? "Not a leak — export anyway" : "I've read them — export",
    items: overlaps.map(reviewItem),
  };
}

function reviewItem(overlap) {
  const where = Array.isArray(overlap?.where) ? overlap.where : [];
  return element("li", { className: overlap?.hard ? "review-hard" : "" },
    element("code", { text: `Matches ${overlap?.surface || "a private surface"}` }),
    where.length
      ? where.map((spot) => element("div", { className: "review-where" },
        element("span", { className: "review-field", text: `${spot.field} · line ${spot.line}` }),
        element("p", { className: "review-context" },
          spot.before || "", element("mark", { text: spot.match || "" }), spot.after || "")))
      : element("p", { text: `…${overlap?.excerpt || ""}…` }));
}
