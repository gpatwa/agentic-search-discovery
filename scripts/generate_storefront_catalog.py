#!/usr/bin/env python3
"""Write the synthetic home-goods catalogue the sample storefront searches (stdlib only, seeded, deterministic).

    python3 scripts/generate_storefront_catalog.py            # rewrites deploy/self-run/sample-catalog.json

Every product and brand is made up. The output is committed; `scripts/self_run.sh seed` loads it.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

SEED = 20261224
OUTPUT = Path(__file__).resolve().parent.parent / "deploy" / "self-run" / "sample-catalog.json"
PER_CATEGORY = 17

BRANDS = (
    "Quillbrook", "Harrowmere", "Tindlewick", "Vellamoss", "Brisselby", "Pennyfold", "Corvelle", "Duskfern",
)
SERIES = (
    "Alder", "Birch", "Cove", "Dune", "Ember", "Fjord", "Grove", "Haven", "Isle", "Juniper", "Kestrel", "Lark",
    "Meadow", "Nook", "Orchard", "Pebble", "Quay", "Ridge", "Sable", "Tarn", "Upland", "Vale", "Willow",
)
COLOURS = ("grey", "beige", "white", "black", "navy", "green", "terracotta", "mustard", "natural", "brown")

# category -> (room, [(product type, materials, lowest price, highest price, what it is for)])
CATEGORIES: dict[str, tuple[str, list[tuple[str, tuple[str, ...], int, int, str]]]] = {
    "Sofas": ("living room", [
        ("three-seat sofa", ("linen", "velvet", "leather"), 499, 1490, "Deep seats and removable cushion covers."),
        ("two-seat sofa", ("linen", "velvet", "cotton"), 349, 990, "A compact couch for small flats."),
        ("corner sofa", ("linen", "velvet", "leather"), 899, 1890, "Room for the whole family to stretch out."),
        ("sofa bed", ("cotton", "linen"), 449, 1090, "A couch that folds out for overnight guests."),
    ]),
    "Chairs": ("dining room", [
        ("dining chair", ("oak", "beech", "steel"), 59, 189, "A supportive seat for long dinners."),
        ("armchair", ("velvet", "linen", "leather"), 179, 649, "A reading chair with a high back."),
        ("office chair", ("mesh", "leather", "steel"), 99, 379, "Height adjustable, for working at a desk."),
        ("bar stool", ("oak", "steel", "rattan"), 45, 159, "Counter height with a footrest."),
    ]),
    "Tables": ("dining room", [
        ("dining table", ("oak", "walnut", "pine"), 249, 1190, "Seats six, with a solid top."),
        ("coffee table", ("oak", "walnut", "glass", "marble"), 89, 449, "A low table with a shelf underneath."),
        ("side table", ("oak", "marble", "steel", "rattan"), 39, 199, "Fits beside a sofa or a bed."),
        ("writing desk", ("oak", "walnut", "pine"), 129, 549, "A desk with a shallow drawer."),
    ]),
    "Lamps": ("living room", [
        ("floor lamp", ("brass", "steel", "rattan"), 69, 289, "A standing reading light with a warm glow."),
        ("table lamp", ("ceramic", "brass", "glass"), 29, 149, "Soft light for a shelf or bedside."),
        ("pendant lamp", ("rattan", "glass", "steel", "paper"), 35, 229, "Hangs over a table or a kitchen island."),
        ("desk reading lamp", ("steel", "brass"), 25, 119, "An adjustable arm puts light on the page."),
    ]),
    "Rugs": ("living room", [
        ("area rug", ("wool", "cotton", "jute"), 79, 590, "A flat weave that is easy to clean."),
        ("runner rug", ("wool", "cotton", "jute"), 35, 180, "Long and narrow, for hallways."),
        ("shag rug", ("wool", "polyester"), 89, 420, "A thick, soft pile for bare floors."),
    ]),
    "Beds": ("bedroom", [
        ("double bed frame", ("oak", "pine", "steel"), 229, 890, "A slatted base with no box spring needed."),
        ("king bed frame", ("oak", "walnut", "steel"), 329, 1190, "Wide, with a solid headboard."),
        ("upholstered bed", ("linen", "velvet"), 299, 990, "A padded headboard for reading in bed."),
        ("daybed", ("pine", "rattan", "steel"), 199, 690, "A single bed that doubles as seating."),
    ]),
    "Storage": ("hallway", [
        ("bookcase", ("oak", "pine", "steel"), 69, 459, "Open shelves for books and boxes."),
        ("sideboard", ("oak", "walnut", "pine"), 199, 890, "Closed cupboards and two drawers."),
        ("storage basket", ("seagrass", "cotton", "rattan"), 15, 69, "Holds blankets, toys or magazines."),
        ("chest of drawers", ("oak", "pine"), 149, 590, "Four deep drawers that run smoothly."),
        ("shoe bench", ("oak", "steel", "pine"), 49, 189, "Sit down to lace up, store shoes below."),
    ]),
    "Kitchen": ("kitchen", [
        ("cast iron pan", ("cast iron",), 29, 89, "Holds heat well, on any hob or in the oven."),
        ("saucepan set", ("stainless steel", "copper"), 59, 249, "Three pans with lids."),
        ("chopping board", ("oak", "walnut", "bamboo"), 15, 69, "A thick board with a juice groove."),
        ("dinnerware set", ("stoneware", "porcelain"), 45, 179, "Plates and bowls for four."),
        ("storage jar set", ("glass", "ceramic"), 19, 59, "Airtight lids keep dry food fresh."),
    ]),
    "Decor": ("bedroom", [
        ("vase", ("ceramic", "glass", "stoneware"), 14, 79, "For fresh or dried flowers."),
        ("throw blanket", ("wool", "cotton", "linen"), 29, 129, "A warm layer for a sofa or bed."),
        ("wall mirror", ("oak", "brass", "rattan"), 39, 229, "Makes a small room feel larger."),
        ("cushion", ("velvet", "linen", "cotton"), 15, 49, "With a removable cover."),
        ("candle holder", ("brass", "stoneware", "glass"), 9, 39, "Fits standard dinner candles."),
    ]),
}


def build() -> list[dict[str, object]]:
    rng = random.Random(SEED)
    products: list[dict[str, object]] = []
    titles: set[str] = set()
    for category, (room, kinds) in CATEGORIES.items():
        for number in range(PER_CATEGORY):
            kind, materials, low, high, purpose = kinds[number % len(kinds)]
            while True:
                material, colour, series = rng.choice(materials), rng.choice(COLOURS), rng.choice(SERIES)
                # "cast iron cast iron pan" reads badly: leave the material out when the type already names it.
                noun = kind if material in kind else f"{material} {kind}"
                title = f"{series} {colour} {noun}"
                if title not in titles:
                    break
            titles.add(title)
            brand = rng.choice(BRANDS)
            products.append({
                "product_id": f"HG-{len(products) + 1:04d}",
                "locale": "us",
                "title": title,
                "description": f"{purpose} Made of {material} in {colour}, from the {series} range by {brand}.",
                "brand": brand,
                "color": colour,
                # brand_name and colour repeat the fields above as attributes: only attributes can be filtered.
                "attributes": {
                    "category": category,
                    "brand_name": brand,
                    "colour": colour,
                    "material": material,
                    "room": room,
                    "price": float(rng.randrange(low, high + 1)),
                },
            })
    return products


def render() -> str:
    lines = ",\n".join(json.dumps(product) for product in build())
    return '{"products": [\n' + lines + "\n]}\n"


if __name__ == "__main__":
    OUTPUT.write_text(render(), encoding="utf-8")
    print(f"wrote {len(build())} products to {OUTPUT}")
