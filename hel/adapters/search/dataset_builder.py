"""Deterministic generator for the synthetic ``search-v1`` benchmark.

Gold labels are derived from structured product attributes, never from the search
pipeline being evaluated. Task families (near-paraphrases of one intent) are
assigned to splits as a unit so paraphrases cannot leak across DEV / SELECTION /
SEALED. Everything is synthetic; no real catalog or user data is involved.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Callable
from typing import Any

DATASET_ID = "search-v1"
DATASET_VERSION = "2026-11-15"
SPLIT_SEED = 20261115

Product = dict[str, Any]


def build_catalog() -> list[Product]:
    products: list[Product] = []

    def add(kind: str, title: str, category: str, material: str, desc: str, **attrs: str) -> None:
        products.append(
            {
                "id": f"p{len(products) + 1:03d}",
                "kind": kind,
                "title": title,
                "category": category,
                "description": desc,
                "attributes": {"material": material, **attrs},
            }
        )

    for size in [
        "150x100x80",
        "200x150x100",
        "300x200x150",
        "400x300x200",
        "500x400x300",
        "600x400x400",
    ]:
        for wall in ["single", "double"]:
            add(
                "box",
                f"Cardboard shipping box {size} {wall} wall",
                "boxes",
                "cardboard",
                "Corrugated box for sending goods by courier.",
                size=size,
                wall=wall,
            )

    for size in ["150x215", "180x265", "240x330", "300x445"]:
        add(
            "bubble_mailer",
            f"Kraft bubble mailer {size}",
            "mailers",
            "paper",
            "Padded envelope with bubble lining for small items.",
            size=size,
            color="brown",
        )
    for size in ["250x350", "350x450", "450x550"]:
        add(
            "poly_mailer",
            f"Poly mailer bag {size}",
            "mailers",
            "polyethylene",
            "Lightweight plastic courier bag with self-seal strip.",
            size=size,
            color="grey",
        )
    for size in ["a5", "a4", "a3"]:
        add(
            "board_envelope",
            f"Rigid cardboard envelope {size}",
            "mailers",
            "cardboard",
            "Board-backed mailer that keeps documents flat.",
            size=size,
        )
    for size in ["200x280", "270x360"]:
        add(
            "paper_mailer",
            f"Padded paper mailer {size}",
            "mailers",
            "paper",
            "Mailer with recycled paper padding, kerbside recyclable.",
            size=size,
        )

    for width in ["48mm", "72mm"]:
        for color in ["brown", "clear"]:
            for material in ["pvc", "polypropylene"]:
                add(
                    "packing_tape",
                    f"Packing tape {width} {color} {material}",
                    "tape",
                    material,
                    "Strong adhesive tape for closing shipping boxes.",
                    size=width,
                    color=color,
                )
    for width in ["50mm", "70mm"]:
        add(
            "packing_tape",
            f"Kraft paper tape {width} brown",
            "tape",
            "paper",
            "Paper packing tape with natural rubber adhesive.",
            size=width,
            color="brown",
        )
    for material in ["pvc", "polypropylene"]:
        add(
            "fragile_tape",
            f"Fragile printed tape 48mm {material}",
            "tape",
            material,
            "Warning tape printed with FRAGILE for delicate shipments.",
            size="48mm",
            color="red",
        )

    add(
        "bubble_wrap",
        "Bubble wrap roll 500mm x 10m",
        "void fill",
        "polyethylene",
        "Air bubble cushioning for wrapping breakable goods.",
    )
    add(
        "bubble_wrap",
        "Bubble wrap roll 1000mm x 50m",
        "void fill",
        "polyethylene",
        "Large roll of air bubble cushioning for wrapping breakable goods.",
    )
    add(
        "packing_paper",
        "Kraft packing paper roll 600mm",
        "void fill",
        "paper",
        "Paper for wrapping items and filling empty space in boxes.",
    )
    add(
        "packing_paper",
        "Honeycomb paper wrap roll 500mm",
        "void fill",
        "paper",
        "Expanding paper cushioning, an alternative to bubble wrap.",
    )
    add(
        "peanuts",
        "Biodegradable packing peanuts 50L",
        "void fill",
        "starch",
        "Compostable cushioning chips that protect goods in transit.",
    )
    add(
        "peanuts",
        "Polystyrene packing peanuts 100L",
        "void fill",
        "polystyrene",
        "Lightweight cushioning chips that protect goods in transit.",
    )
    add(
        "air_pillow",
        "Air pillow film roll 200mm",
        "void fill",
        "polyethylene",
        "Inflatable cushions for filling empty space in boxes.",
    )
    add(
        "foam",
        "Foam sheets 300x400 pack 100",
        "void fill",
        "polyethylene",
        "Thin foam for protecting surfaces of breakable goods.",
    )
    add(
        "paper_filler",
        "Shredded paper filler 1kg",
        "void fill",
        "paper",
        "Decorative paper shred for filling gift and shipping boxes.",
    )

    add(
        "stretch_film",
        "Stretch film hand roll 500mm clear",
        "stretch film",
        "lldpe",
        "Film for securing goods on a pallet.",
        color="clear",
    )
    add(
        "stretch_film",
        "Stretch film hand roll 500mm black",
        "stretch film",
        "lldpe",
        "Opaque film for securing goods on a pallet.",
        color="black",
    )
    add(
        "stretch_film",
        "Mini stretch film 100mm with handle",
        "stretch film",
        "lldpe",
        "Narrow film for bundling small items together.",
    )
    add(
        "stretch_film",
        "Machine pallet wrap roll 500mm",
        "stretch film",
        "lldpe",
        "Film for automatic pallet wrapping machines.",
    )
    add(
        "cling_film",
        "PVC cling film 300mm",
        "stretch film",
        "pvc",
        "Thin clinging film for covering trays and goods.",
    )

    add(
        "shipping_label",
        "Thermal shipping labels 100x150 roll 500",
        "labels",
        "paper",
        "Direct thermal labels for courier address printing.",
        size="100x150",
    )
    add(
        "shipping_label",
        "Thermal shipping labels 100x100 roll 500",
        "labels",
        "paper",
        "Direct thermal labels for courier address printing.",
        size="100x100",
    )
    add(
        "address_label",
        "Address labels a4 sheet 21 per sheet",
        "labels",
        "paper",
        "Self-adhesive labels for laser and inkjet printers.",
        size="a4",
    )
    add(
        "address_label",
        "Address labels a4 sheet 8 per sheet",
        "labels",
        "paper",
        "Large self-adhesive labels for laser and inkjet printers.",
        size="a4",
    )
    add(
        "warning_sticker",
        "Fragile warning stickers roll 250",
        "labels",
        "paper",
        "Red handle-with-care stickers for delicate shipments.",
    )
    add(
        "warning_sticker",
        "This way up stickers roll 250",
        "labels",
        "paper",
        "Orientation arrow stickers for outgoing shipments.",
    )
    add(
        "file_label",
        "File folder labels pack 200",
        "labels",
        "paper",
        "Small labels for marking folders and binders.",
    )
    add(
        "barcode_label",
        "Barcode labels 50x25 roll 1000",
        "labels",
        "paper",
        "Thermal transfer labels for product codes.",
        size="50x25",
    )
    add(
        "price_label",
        "Removable price labels roll 1000",
        "labels",
        "paper",
        "Low-tack labels for pricing retail goods.",
    )
    add(
        "doc_pouch",
        "Document enclosed pouches a6 pack 250",
        "labels",
        "polyethylene",
        "Self-adhesive pouch that holds the invoice on a box.",
        size="a6",
    )

    add(
        "copy_paper",
        "Copy paper a4 80gsm 500 sheets",
        "office paper",
        "paper",
        "White paper for printers and copiers.",
        size="a4",
    )
    add(
        "copy_paper",
        "Copy paper a3 80gsm 500 sheets",
        "office paper",
        "paper",
        "White large format paper for printers and copiers.",
        size="a3",
    )
    add(
        "copy_paper",
        "Recycled copy paper a4 80gsm 500 sheets",
        "office paper",
        "paper",
        "Recycled paper for printers and copiers.",
        size="a4",
    )
    add(
        "copy_paper",
        "Premium copy paper a4 100gsm 500 sheets",
        "office paper",
        "paper",
        "Heavy smooth paper for printers, ideal for invoices.",
        size="a4",
    )
    add(
        "photo_paper",
        "Photo paper glossy a4 pack 50",
        "office paper",
        "paper",
        "Glossy coated paper for inkjet photo printing.",
        size="a4",
    )
    add(
        "coloured_paper",
        "Coloured paper a4 assorted 250 sheets",
        "office paper",
        "paper",
        "Tinted paper for notices and flyers.",
        size="a4",
    )
    add(
        "receipt_roll",
        "Thermal receipt rolls 80mm pack 20",
        "office paper",
        "paper",
        "Till rolls for receipt printers.",
        size="80mm",
    )

    for color in ["blue", "black", "red"]:
        add(
            "ballpoint",
            f"Ballpoint pen {color} pack 50",
            "pens",
            "plastic",
            "Everyday pen with medium tip.",
            color=color,
        )
    add(
        "gel_pen",
        "Gel pen black pack 12",
        "pens",
        "plastic",
        "Smooth gel ink pen with fine tip.",
        color="black",
    )
    for color in ["black", "red"]:
        add(
            "permanent_marker",
            f"Permanent marker {color} pack 10",
            "markers",
            "plastic",
            "Bullet tip marker that writes on boxes and plastic.",
            color=color,
        )
    add(
        "whiteboard_marker",
        "Whiteboard marker assorted pack 4",
        "markers",
        "plastic",
        "Dry-wipe markers for whiteboards.",
    )
    add(
        "highlighter",
        "Highlighter yellow pack 10",
        "highlighters",
        "plastic",
        "Chisel tip highlighter for marking text.",
        color="yellow",
    )
    add(
        "highlighter",
        "Highlighter assorted pack 6",
        "highlighters",
        "plastic",
        "Chisel tip highlighters in six colours.",
    )
    add("pencil", "Pencil hb pack 12", "pencils", "wood", "Graphite pencil with eraser tip.")
    add(
        "pencil",
        "Mechanical pencil 0.5mm",
        "pencils",
        "plastic",
        "Refillable pencil with fine lead.",
    )

    for color in ["blue", "black"]:
        add(
            "ring_binder",
            f"Ring binder a4 {color} pvc cover",
            "binders",
            "pvc",
            "Two-ring binder for punched documents.",
            size="a4",
            color=color,
        )
    add(
        "ring_binder",
        "Ring binder a4 recycled cardboard",
        "binders",
        "cardboard",
        "Two-ring binder for punched documents, made of recycled board.",
        size="a4",
    )
    add(
        "lever_arch",
        "Lever arch file a4 polypropylene",
        "binders",
        "polypropylene",
        "Wide spine file for large volumes of documents.",
        size="a4",
    )
    add(
        "doc_wallet",
        "Document wallet a4 polypropylene pack 5",
        "folders",
        "polypropylene",
        "Press-stud folder that keeps loose documents together.",
        size="a4",
    )
    add(
        "suspension_file",
        "Suspension files a4 manilla pack 50",
        "folders",
        "cardboard",
        "Hanging folders for filing cabinets.",
        size="a4",
    )
    add(
        "sheet_protector",
        "Sheet protectors a4 pvc pack 100",
        "sheet protectors",
        "pvc",
        "Clear punched sleeves that protect documents in binders.",
        size="a4",
    )
    add(
        "sheet_protector",
        "Sheet protectors a4 polypropylene pack 100",
        "sheet protectors",
        "polypropylene",
        "Clear punched sleeves that protect documents in binders.",
        size="a4",
    )
    add(
        "divider",
        "Dividers a4 10 part cardboard",
        "dividers",
        "cardboard",
        "Index tabs for separating sections in binders.",
        size="a4",
    )
    add(
        "archive_box",
        "Archive storage box cardboard",
        "archive",
        "cardboard",
        "Lidded box for long-term document storage.",
    )

    add(
        "stapler",
        "Stapler full strip metal",
        "desk tools",
        "metal",
        "Desktop stapler for up to 30 sheets.",
    )
    add("staples", "Staples 26/6 box 5000", "desk tools", "metal", "Standard staples.")
    add(
        "scissors",
        "Scissors 210mm stainless steel",
        "desk tools",
        "metal",
        "General purpose office scissors.",
    )
    add(
        "tape_dispenser",
        "Desk tape dispenser weighted",
        "dispensers",
        "plastic",
        "Holds small rolls of office tape.",
    )
    add(
        "tape_gun",
        "Packing tape dispenser gun 48mm",
        "dispensers",
        "metal",
        "Hand-held dispenser for closing shipping boxes quickly.",
        size="48mm",
    )
    add(
        "cutter",
        "Box cutter safety knife",
        "desk tools",
        "metal",
        "Retractable blade for opening boxes.",
    )
    add(
        "sticky_notes",
        "Sticky notes 76x76 yellow pack 12",
        "notes",
        "paper",
        "Repositionable notes for reminders.",
        color="yellow",
    )
    add("paper_clips", "Paper clips 33mm box 1000", "desk tools", "metal", "Steel paper clips.")
    add(
        "office_tape",
        "Invisible tape 19mm x 33m",
        "office tape",
        "polypropylene",
        "Matt writable tape for paper and envelopes.",
        size="19mm",
        color="clear",
    )
    add(
        "office_tape",
        "Double sided tape 12mm x 33m",
        "office tape",
        "polypropylene",
        "Tape with adhesive on both sides for mounting.",
        size="12mm",
    )

    add(
        "wipes",
        "Screen cleaning wipes tub 100",
        "cleaning",
        "fabric",
        "Anti-static wipes for monitors and keyboards.",
    )
    add(
        "spray",
        "Multi surface cleaning spray 750ml",
        "cleaning",
        "liquid",
        "Cleaner for desks and worktops.",
    )
    add(
        "sanitizer",
        "Hand sanitizer gel 500ml",
        "hygiene",
        "liquid",
        "Alcohol hand gel with pump dispenser.",
    )
    add(
        "paper_towel",
        "Paper towels roll pack 6",
        "hygiene",
        "paper",
        "Absorbent towels for kitchens and washrooms.",
    )
    add(
        "bin_liner",
        "Bin liners 50L roll 50",
        "cleaning",
        "polyethylene",
        "Refuse sacks for office waste bins.",
    )
    add(
        "cloth",
        "Microfibre cloths pack 10",
        "cleaning",
        "fabric",
        "Washable cloths for dusting and polishing.",
    )

    for size in ["m", "l"]:
        add(
            "gloves",
            f"Vinyl gloves pvc powder free box 100 size {size}",
            "gloves",
            "pvc",
            "Disposable gloves for light duty tasks.",
            size=size,
        )
        add(
            "gloves",
            f"Nitrile gloves blue box 100 size {size}",
            "gloves",
            "nitrile",
            "Disposable gloves resistant to oils and chemicals.",
            size=size,
            color="blue",
        )
        add(
            "gloves",
            f"Latex gloves box 100 size {size}",
            "gloves",
            "latex",
            "Disposable gloves with high elasticity.",
            size=size,
        )
    return products


class _Gold:
    def __init__(self, products: list[Product]):
        self.products = products

    def ids(
        self,
        kind: str | tuple[str, ...],
        where: Callable[[Product], bool] | None = None,
        **attrs: str,
    ) -> list[str]:
        kinds = (kind,) if isinstance(kind, str) else kind
        found = [
            p["id"]
            for p in self.products
            if p["kind"] in kinds
            and all(p["attributes"].get(k) == v for k, v in attrs.items())
            and (where is None or where(p))
        ]
        if not found:
            raise ValueError(f"gold selector matched nothing: {kinds} {attrs}")
        return found

    def one(self, title: str) -> list[list[str]]:
        found = [p["id"] for p in self.products if p["title"].lower() == title.lower()]
        if len(found) != 1:
            raise ValueError(f"expected exactly one product titled {title!r}")
        return [found]


def build_tasks(products: list[Product]) -> list[dict[str, Any]]:
    g = _Gold(products)
    tasks: list[dict[str, Any]] = []

    def family(
        category: str,
        slug: str,
        queries: list[str],
        groups: list[list[str]],
        *,
        threshold: float = 1.0,
        forbidden: list[str] | None = None,
        critical: bool = False,
    ) -> None:
        for n, query in enumerate(queries, 1):
            tasks.append(
                {
                    "id": f"{category}.{slug}.{n}",
                    "family_id": f"{category}/{slug}",
                    "category": category,
                    "query": query,
                    "relevant_groups": groups,
                    "forbidden": forbidden or [],
                    "pass_threshold": threshold,
                    "critical": critical,
                }
            )

    def each(ids: list[str]) -> list[list[str]]:
        return [[i] for i in ids]

    # ---- broad intent: several product kinds are needed; recall over kinds --------
    b = "broad_intent"
    packing = [
        g.ids("box"),
        g.ids(("bubble_mailer", "poly_mailer", "paper_mailer")),
        g.ids("packing_tape"),
        g.ids(("bubble_wrap", "packing_paper", "peanuts", "air_pillow", "paper_filler")),
    ]
    family(
        b,
        "pack_orders",
        [
            "something to pack customer orders",
            "supplies for packing orders",
            "what do I need for packing parcels",
            "stuff to pack online shop orders",
        ],
        packing,
        threshold=0.75,
    )
    family(
        b,
        "protect_fragile",
        [
            "protect fragile items during shipping",
            "cushioning for breakable goods",
            "something to stop glass breaking in transit",
        ],
        [
            g.ids(("bubble_wrap", "packing_paper", "peanuts", "air_pillow", "foam")),
            g.ids(("warning_sticker", "fragile_tape")),
        ],
    )
    family(
        b,
        "organize_documents",
        [
            "organize documents in the office",
            "supplies for filing paperwork",
            "something to keep documents tidy",
        ],
        [
            g.ids(("ring_binder", "lever_arch")),
            g.ids(("doc_wallet", "suspension_file")),
            g.ids("sheet_protector"),
        ],
        threshold=0.66,
    )
    family(
        b,
        "label_parcels",
        ["labels for my parcels", "something to label shipments", "stickers for outgoing packages"],
        [g.ids("shipping_label"), g.ids("address_label"), g.ids("warning_sticker")],
        threshold=0.66,
    )
    family(
        b,
        "writing_supplies",
        [
            "writing supplies for the office",
            "things to write with",
            "pens and pencils for the team",
        ],
        [
            g.ids(("ballpoint", "gel_pen")),
            g.ids("pencil"),
            g.ids(("permanent_marker", "whiteboard_marker", "highlighter")),
        ],
        threshold=0.66,
    )
    family(
        b,
        "office_cleaning",
        [
            "keep the workstation clean",
            "cleaning supplies for the office",
            "hygiene products for staff",
        ],
        [g.ids(("wipes", "spray", "cloth")), g.ids(("sanitizer", "paper_towel"))],
    )
    family(
        b,
        "seal_boxes",
        ["something to seal boxes", "close up cartons securely", "supplies for sealing parcels"],
        [g.ids("packing_tape"), g.ids("tape_gun")],
    )
    family(
        b,
        "pallet",
        ["secure goods on a pallet", "wrap a pallet for transport", "film for bundling loads"],
        [g.ids("stretch_film")],
    )
    family(
        b,
        "printing",
        [
            "paper for the office printer",
            "something to print invoices on",
            "supplies for the copier",
        ],
        [g.ids("copy_paper")],
    )

    family(
        b,
        "ship_documents",
        ["send documents without bending them", "mail certificates flat", "post paperwork safely"],
        [g.ids("board_envelope")],
    )
    family(
        b,
        "ship_clothing",
        ["bags for sending clothes", "ship t-shirts cheaply", "lightweight packaging for apparel"],
        [g.ids(("poly_mailer", "paper_mailer"))],
    )
    family(
        b,
        "meeting_room",
        [
            "supplies for the meeting room",
            "things for a whiteboard session",
            "brainstorming materials",
        ],
        [g.ids("whiteboard_marker"), g.ids("sticky_notes")],
    )
    family(
        b,
        "mark_stock",
        [
            "mark boxes in the warehouse",
            "something to write on boxes",
            "labelling stock on shelves",
        ],
        [g.ids("permanent_marker"), g.ids(("barcode_label", "price_label"))],
        threshold=0.5,
    )
    family(
        b,
        "desk_basics",
        ["basic desk accessories", "tools for a new desk", "things every desk needs"],
        [
            g.ids(("stapler", "staples")),
            g.ids("scissors"),
            g.ids("paper_clips"),
            g.ids("tape_dispenser"),
        ],
        threshold=0.5,
    )
    family(
        b,
        "archive",
        [
            "store old documents long term",
            "archive last year's invoices",
            "storage for old paperwork",
        ],
        [g.ids("archive_box")],
    )
    family(
        b,
        "hand_protection",
        [
            "protect hands while cleaning",
            "disposable hand protection",
            "something to keep hands clean when handling goods",
        ],
        [g.ids("gloves")],
    )

    # ---- exact product: one SKU must be in the top five (critical) ---------------
    e = "exact_product"

    def exact(slug: str, items: list[tuple[str, str]]) -> None:
        for n, (query, title) in enumerate(items, 1):
            tasks.append(
                {
                    "id": f"{e}.{slug}.{n}",
                    "family_id": f"{e}/{slug}",
                    "category": e,
                    "query": query,
                    "relevant_groups": g.one(title),
                    "forbidden": [],
                    "pass_threshold": 1.0,
                    "critical": True,
                }
            )

    exact(
        "bubble_mailers",
        [
            ("kraft bubble mailer 240x330", "Kraft bubble mailer 240x330"),
            ("bubble mailer 150x215 kraft", "Kraft bubble mailer 150x215"),
            ("300x445 bubble mailer", "Kraft bubble mailer 300x445"),
        ],
    )
    exact(
        "boxes",
        [
            (
                "cardboard box 300x200x150 double wall",
                "Cardboard shipping box 300x200x150 double wall",
            ),
            (
                "shipping box 150x100x80 single wall",
                "Cardboard shipping box 150x100x80 single wall",
            ),
            ("600x400x400 double wall box", "Cardboard shipping box 600x400x400 double wall"),
        ],
    )
    exact(
        "tape",
        [
            ("packing tape 48mm clear polypropylene", "Packing tape 48mm clear polypropylene"),
            ("72mm brown pvc packing tape", "Packing tape 72mm brown pvc"),
            ("kraft paper tape 70mm", "Kraft paper tape 70mm brown"),
        ],
    )
    exact(
        "labels",
        [
            ("thermal shipping labels 100x150", "Thermal shipping labels 100x150 roll 500"),
            ("barcode labels 50x25", "Barcode labels 50x25 roll 1000"),
            ("address labels 8 per sheet", "Address labels a4 sheet 8 per sheet"),
        ],
    )
    exact(
        "paper",
        [
            ("recycled copy paper a4", "Recycled copy paper a4 80gsm 500 sheets"),
            ("copy paper a3 80gsm", "Copy paper a3 80gsm 500 sheets"),
            ("premium copy paper 100gsm", "Premium copy paper a4 100gsm 500 sheets"),
        ],
    )
    exact(
        "gloves",
        [
            ("nitrile gloves size m", "Nitrile gloves blue box 100 size m"),
            ("latex gloves size l", "Latex gloves box 100 size l"),
            ("vinyl gloves size l", "Vinyl gloves pvc powder free box 100 size l"),
        ],
    )
    exact(
        "filing",
        [
            ("ring binder a4 blue", "Ring binder a4 blue pvc cover"),
            ("sheet protectors a4 polypropylene", "Sheet protectors a4 polypropylene pack 100"),
            ("lever arch file a4", "Lever arch file a4 polypropylene"),
        ],
    )
    exact(
        "writing",
        [
            ("ballpoint pen red", "Ballpoint pen red pack 50"),
            ("highlighter yellow pack 10", "Highlighter yellow pack 10"),
            ("permanent marker red", "Permanent marker red pack 10"),
        ],
    )
    exact(
        "mailers",
        [
            ("poly mailer bag 350x450", "Poly mailer bag 350x450"),
            ("rigid cardboard envelope a4", "Rigid cardboard envelope a4"),
            ("padded paper mailer 270x360", "Padded paper mailer 270x360"),
        ],
    )

    exact(
        "void_fill",
        [
            ("bubble wrap roll 500mm", "Bubble wrap roll 500mm x 10m"),
            ("honeycomb paper wrap", "Honeycomb paper wrap roll 500mm"),
            ("biodegradable packing peanuts 50L", "Biodegradable packing peanuts 50L"),
        ],
    )
    exact(
        "stretch",
        [
            ("mini stretch film 100mm", "Mini stretch film 100mm with handle"),
            ("machine pallet wrap roll", "Machine pallet wrap roll 500mm"),
            ("stretch film 500mm black", "Stretch film hand roll 500mm black"),
        ],
    )
    exact(
        "desk",
        [
            ("stapler full strip", "Stapler full strip metal"),
            ("staples 26/6", "Staples 26/6 box 5000"),
            ("scissors 210mm", "Scissors 210mm stainless steel"),
        ],
    )
    exact(
        "cleaning",
        [
            ("screen cleaning wipes", "Screen cleaning wipes tub 100"),
            ("hand sanitizer gel 500ml", "Hand sanitizer gel 500ml"),
            ("bin liners 50L", "Bin liners 50L roll 50"),
        ],
    )
    exact(
        "markers",
        [
            ("whiteboard marker assorted", "Whiteboard marker assorted pack 4"),
            ("permanent marker black pack 10", "Permanent marker black pack 10"),
            ("gel pen black", "Gel pen black pack 12"),
        ],
    )
    exact(
        "folders",
        [
            ("suspension files a4", "Suspension files a4 manilla pack 50"),
            ("document wallet a4", "Document wallet a4 polypropylene pack 5"),
            ("dividers a4 10 part", "Dividers a4 10 part cardboard"),
        ],
    )
    exact(
        "office_tape",
        [
            ("invisible tape 19mm", "Invisible tape 19mm x 33m"),
            ("double sided tape 12mm", "Double sided tape 12mm x 33m"),
            ("desk tape dispenser", "Desk tape dispenser weighted"),
        ],
    )

    # ---- negative constraint: acceptable item present, forbidden absent (critical)
    n = "negative_constraint"

    def not_material(material: str) -> Callable[[Product], bool]:
        return lambda p: p["attributes"]["material"] != material

    family(
        n,
        "tape_pvc",
        ["packing tape without pvc", "pvc-free packing tape 48mm", "brown packing tape no pvc"],
        [g.ids("packing_tape", not_material("pvc"))],
        forbidden=g.ids(("packing_tape", "fragile_tape"), material="pvc"),
        critical=True,
    )
    family(
        n,
        "protectors_pvc",
        [
            "sheet protectors without pvc",
            "pvc free sheet protectors a4",
            "a4 sheet protectors not pvc",
        ],
        [g.ids("sheet_protector", not_material("pvc"))],
        forbidden=g.ids("sheet_protector", material="pvc"),
        critical=True,
    )
    family(
        n,
        "gloves_latex",
        ["disposable gloves without latex", "latex-free gloves", "gloves no latex size m"],
        [g.ids("gloves", not_material("latex"))],
        forbidden=g.ids("gloves", material="latex"),
        critical=True,
    )
    family(
        n,
        "binder_pvc",
        ["ring binder without pvc", "a4 ring binder not pvc", "pvc-free binder for documents"],
        [g.ids(("ring_binder", "lever_arch"), not_material("pvc"))],
        forbidden=g.ids("ring_binder", material="pvc"),
        critical=True,
    )
    family(
        n,
        "mailers_plastic",
        ["mailers without plastic", "plastic-free mailer bags", "mailer no plastic for clothing"],
        [g.ids(("paper_mailer", "board_envelope"))],
        forbidden=g.ids("poly_mailer"),
        critical=True,
    )
    family(
        n,
        "peanuts_polystyrene",
        [
            "packing peanuts without polystyrene",
            "polystyrene-free packing peanuts",
            "cushioning chips no polystyrene",
        ],
        [g.ids("peanuts", not_material("polystyrene"))],
        forbidden=g.ids("peanuts", material="polystyrene"),
        critical=True,
    )
    family(
        n,
        "film_pvc",
        ["film without pvc", "pvc-free film for goods", "clear film not pvc"],
        [g.ids("stretch_film")],
        forbidden=g.ids("cling_film"),
        critical=True,
    )
    family(
        n,
        "gloves_pvc",
        ["gloves without pvc", "pvc-free disposable gloves", "disposable gloves no pvc size l"],
        [g.ids("gloves", not_material("pvc"))],
        forbidden=g.ids("gloves", material="pvc"),
        critical=True,
    )

    family(
        n,
        "fragile_tape_pvc",
        ["fragile tape without pvc", "pvc-free fragile printed tape", "fragile tape not pvc"],
        [g.ids("fragile_tape", not_material("pvc"))],
        forbidden=g.ids("fragile_tape", material="pvc"),
        critical=True,
    )
    family(
        n,
        "binder_cardboard",
        [
            "ring binder not cardboard",
            "a4 ring binder no cardboard",
            "ring binder without cardboard cover",
        ],
        [g.ids("ring_binder", not_material("cardboard"))],
        forbidden=g.ids("ring_binder", material="cardboard"),
        critical=True,
    )
    family(
        n,
        "gloves_nitrile",
        [
            "gloves without nitrile",
            "nitrile-free disposable gloves",
            "disposable gloves not nitrile",
        ],
        [g.ids("gloves", not_material("nitrile"))],
        forbidden=g.ids("gloves", material="nitrile"),
        critical=True,
    )

    def not_attr(key: str, value: str) -> Callable[[Product], bool]:
        return lambda p: p["attributes"].get(key) != value

    family(
        n,
        "pens_blue",
        ["ballpoint pens not blue", "ballpoint pen no blue", "ballpoint pens without blue ink"],
        [g.ids("ballpoint", not_attr("color", "blue"))],
        forbidden=g.ids("ballpoint", color="blue"),
        critical=True,
    )
    family(
        n,
        "marker_black",
        [
            "permanent marker not black",
            "permanent markers no black",
            "permanent marker without black",
        ],
        [g.ids("permanent_marker", not_attr("color", "black"))],
        forbidden=g.ids("permanent_marker", color="black"),
        critical=True,
    )
    family(
        n,
        "film_black",
        [
            "stretch film hand roll not black",
            "hand stretch film no black",
            "stretch film without black tint",
        ],
        [g.ids("stretch_film", not_attr("color", "black"))],
        forbidden=g.ids("stretch_film", color="black"),
        critical=True,
    )
    family(
        n,
        "boxes_single",
        [
            "shipping boxes not single wall",
            "cardboard box 300x200x150 not single wall",
            "shipping box without single wall",
        ],
        [g.ids("box", wall="double")],
        forbidden=g.ids("box", wall="single"),
        critical=True,
    )
    family(
        n,
        "tape_brown",
        [
            "packing tape not brown",
            "packing tape 48mm no brown",
            "packing tape without brown colour",
        ],
        [g.ids("packing_tape", not_attr("color", "brown"))],
        forbidden=g.ids("packing_tape", color="brown"),
        critical=True,
    )
    family(
        n,
        "highlighter_yellow",
        ["highlighters not yellow", "highlighter pack no yellow", "highlighters without yellow"],
        [g.ids("highlighter", not_attr("color", "yellow"))],
        forbidden=g.ids("highlighter", color="yellow"),
        critical=True,
    )
    family(
        n,
        "paper_recycled",
        [
            "copy paper a4 not recycled",
            "a4 copy paper no recycled",
            "copy paper without recycled content",
        ],
        [g.ids("copy_paper", lambda p: "Recycled" not in p["title"])],
        forbidden=g.ids("copy_paper", lambda p: "Recycled" in p["title"]),
        critical=True,
    )

    # ---- multi variant: the user wants to compare several variants of one kind ---
    v = "multi_variant"
    family(
        v,
        "brown_tape",
        ["brown packing tape", "packing tape brown rolls", "all brown tape for boxes"],
        each(g.ids("packing_tape", color="brown")),
        threshold=0.8,
    )
    family(
        v,
        "clear_tape",
        [
            "clear packing tape",
            "transparent clear tape for packing",
            "packing tape clear all widths",
        ],
        each(g.ids("packing_tape", color="clear")),
        threshold=0.75,
    )
    family(
        v,
        "bubble_mailers",
        ["kraft bubble mailers", "bubble mailer all sizes", "compare bubble mailers"],
        each(g.ids("bubble_mailer")),
        threshold=0.75,
    )
    family(
        v,
        "double_wall",
        [
            "double wall shipping boxes",
            "double wall cardboard box sizes",
            "strong double wall boxes",
        ],
        each(g.ids("box", wall="double")),
        threshold=0.8,
    )
    family(
        v,
        "ballpoints",
        ["ballpoint pens", "ballpoint pen all colours", "packs of ballpoint pens"],
        each(g.ids("ballpoint")),
    )
    family(
        v,
        "copy_paper_a4",
        ["a4 copy paper", "copy paper a4 options", "a4 paper for copiers"],
        each(g.ids("copy_paper", size="a4")),
    )
    family(
        v,
        "nitrile",
        ["nitrile gloves", "blue nitrile gloves all sizes", "boxes of nitrile gloves"],
        each(g.ids("gloves", material="nitrile")),
    )
    family(
        v,
        "stretch_film",
        ["stretch film rolls", "hand stretch film", "stretch film for pallets"],
        each(g.ids("stretch_film")),
        threshold=0.75,
    )

    family(
        v,
        "address_labels",
        ["address labels a4", "a4 address label sheets", "address labels for laser printers"],
        each(g.ids("address_label")),
    )
    family(
        v,
        "thermal_labels",
        [
            "thermal shipping labels",
            "thermal labels for courier",
            "direct thermal shipping label rolls",
        ],
        each(g.ids("shipping_label")),
    )
    family(
        v,
        "permanent_markers",
        ["permanent markers", "permanent marker packs", "bullet tip permanent markers"],
        each(g.ids("permanent_marker")),
    )
    family(
        v,
        "poly_mailers",
        ["poly mailer bags", "poly mailer all sizes", "grey poly mailers"],
        each(g.ids("poly_mailer")),
    )
    family(
        v,
        "board_envelopes",
        ["rigid cardboard envelopes", "cardboard envelope sizes", "board-backed rigid envelopes"],
        each(g.ids("board_envelope")),
    )
    family(
        v,
        "ring_binders",
        ["ring binders a4", "a4 ring binder options", "two-ring binders"],
        each(g.ids("ring_binder")),
    )
    family(
        v,
        "bubble_wrap",
        ["bubble wrap rolls", "rolls of bubble wrap", "bubble wrap roll sizes"],
        each(g.ids("bubble_wrap")),
    )
    family(
        v,
        "sheet_protectors",
        ["sheet protectors a4", "a4 sheet protector packs", "punched sheet protectors"],
        each(g.ids("sheet_protector")),
    )

    # ---- vocabulary: the user's word is not in the catalog -----------------------
    w = "vocabulary"
    family(
        w,
        "carton",
        ["cartons for shipping", "carton 200x150x100", "strong cartons"],
        [g.ids("box")],
    )
    family(
        w,
        "jiffy",
        ["jiffy bags", "jiffy bag 240x330", "large jiffy envelopes"],
        [g.ids(("bubble_mailer", "paper_mailer"))],
    )
    family(w, "biro", ["blue biros", "box of biros", "black biro"], [g.ids("ballpoint")])
    family(
        w,
        "sellotape",
        ["sellotape", "sellotape for the desk dispenser", "clear sellotape"],
        [g.ids("office_tape")],
    )
    family(
        w,
        "punched_pockets",
        ["punched pockets a4", "plastic pockets for binders", "clear punched pockets"],
        [g.ids("sheet_protector")],
    )
    family(
        w,
        "rubbish_sacks",
        ["rubbish sacks", "trash bags 50L", "garbage bags roll"],
        [g.ids("bin_liner")],
    )
    family(
        w,
        "sharpie",
        ["sharpies", "black sharpie", "sharpie for writing on boxes"],
        [g.ids("permanent_marker")],
    )
    family(
        w,
        "loose_fill",
        ["loose fill", "loose fill chips", "biodegradable loose fill"],
        [g.ids("peanuts")],
    )
    family(
        w, "postits", ["postits", "yellow postits", "pack of postit pads"], [g.ids("sticky_notes")]
    )
    family(
        w,
        "mailing_sacks",
        ["mailing sacks", "polythene mailing sacks", "grey mailing sacks 350x450"],
        [g.ids("poly_mailer")],
    )
    family(
        w,
        "shrink_wrap",
        ["shrink wrap", "shrinkwrap for pallets", "pallet shrink wrap roll"],
        [g.ids("stretch_film")],
    )
    family(
        w,
        "reams",
        ["reams of a4", "a4 ream 80gsm", "white a4 reams"],
        [g.ids("copy_paper", size="a4")],
    )
    family(
        w,
        "bubblewrap",
        ["bubblewrap", "large bubblewrap roll", "small roll of bubblewrap"],
        [g.ids("bubble_wrap")],
    )
    family(
        w,
        "hand_rub",
        ["hand rub", "antibacterial hand rub", "alcohol rub with pump"],
        [g.ids("sanitizer")],
    )
    family(
        w,
        "kitchen_roll",
        ["kitchen roll", "kitchen rolls pack", "absorbent kitchen roll"],
        [g.ids("paper_towel")],
    )
    family(
        w,
        "stanley_knife",
        ["stanley knife", "stanley knife for opening boxes", "retractable stanley blade"],
        [g.ids("cutter")],
    )
    family(
        w,
        "drywipe",
        ["drywipe pens", "dry wipe pens for whiteboard", "board pens"],
        [g.ids("whiteboard_marker")],
    )
    family(
        w,
        "parcel_tape",
        ["parcel tape", "brown parcel tape", "parcel tape 48mm"],
        [g.ids("packing_tape")],
    )
    return tasks


def assign_splits(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_category: dict[str, list[str]] = defaultdict(list)
    for task in tasks:
        if task["family_id"] not in by_category[task["category"]]:
            by_category[task["category"]].append(task["family_id"])
    split_of: dict[str, str] = {}
    rng = random.Random(SPLIT_SEED)
    for category in sorted(by_category):
        families = sorted(by_category[category])
        rng.shuffle(families)
        n_sealed = max(1, round(len(families) * 0.25))
        n_selection = max(1, round(len(families) * 0.3))
        for i, fam in enumerate(families):
            split_of[fam] = (
                "sealed" if i < n_sealed else "selection" if i < n_sealed + n_selection else "dev"
            )
    return [
        {**task, "split": split_of[task["family_id"]], "dataset_version": DATASET_VERSION}
        for task in tasks
    ]


def build() -> tuple[list[Product], dict[str, list[dict[str, Any]]]]:
    catalog = build_catalog()
    tasks = assign_splits(build_tasks(catalog))
    splits: dict[str, list[dict[str, Any]]] = {"dev": [], "selection": [], "sealed": []}
    for task in tasks:
        splits[task["split"]].append(task)
    return catalog, splits
