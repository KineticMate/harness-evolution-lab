"""Deterministic generator for ``search-v2``: the benchmark for model-backed agents.

``search-v1`` is saturated for an LLM agent (a naive prompt scores about 95%), so it
cannot show whether a harness change helps. v2 keeps every v1 family and adds
requests whose answer depends on product attributes that are *not* in the title:
price, availability, size fit and combinations of constraints. Gold labels are still
computed from structured attributes only.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Callable
from typing import Any

from hel.adapters.search.dataset_builder import _Gold, build_catalog, build_tasks

DATASET_ID = "search-v2"
DATASET_VERSION = "2026-11-15"
SPLIT_SEED = 20261116

Product = dict[str, Any]
Keep = Callable[[str], bool]

BASE_PRICE = {
    "box": 1.60,
    "bubble_mailer": 0.45,
    "poly_mailer": 0.30,
    "board_envelope": 0.60,
    "paper_mailer": 0.55,
    "packing_tape": 2.80,
    "fragile_tape": 3.40,
    "bubble_wrap": 14.0,
    "packing_paper": 18.0,
    "peanuts": 22.0,
    "stretch_film": 9.0,
    "copy_paper": 5.50,
    "gloves": 7.50,
    "ballpoint": 8.0,
    "ring_binder": 2.90,
    "shipping_label": 11.0,
}
PLASTICS = {"pvc", "polypropylene", "polyethylene", "polystyrene", "lldpe", "plastic"}

# kind -> how a user names it
PHRASE = {
    "packing_tape": "packing tape",
    "box": "cardboard shipping box",
    "copy_paper": "copy paper",
    "gloves": "disposable gloves",
    "bubble_mailer": "bubble mailer",
    "stretch_film": "stretch film",
    "ballpoint": "ballpoint pens",
    "ring_binder": "ring binder",
    "poly_mailer": "poly mailer bag",
    "board_envelope": "rigid cardboard envelope",
}


def _unit(product_id: str, salt: str) -> float:
    digest = hashlib.sha256(f"{product_id}:{salt}".encode()).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF


def build_catalog_v2() -> list[Product]:
    catalog = build_catalog()
    for product in catalog:
        base = BASE_PRICE.get(product["kind"], 6.0)
        roll = _unit(product["id"], "stock")
        product["attributes"]["price"] = round(
            base * (0.6 + 0.9 * _unit(product["id"], "price")), 2
        )
        product["attributes"]["stock"] = (
            "discontinued" if roll < 0.12 else "out of stock" if roll < 0.34 else "in stock"
        )
    return catalog


def build_tasks_v2(products: list[Product]) -> list[dict[str, Any]]:
    g = _Gold(products)
    by_id = {p["id"]: p for p in products}
    tasks = build_tasks(products)  # every v1 family is kept as a regression guard

    def attr(pid: str, key: str) -> Any:
        return by_id[pid]["attributes"].get(key)

    def family(
        category: str, slug: str, queries: list[str], relevant: list[str], forbidden: list[str]
    ) -> None:
        if not relevant or not forbidden:  # a constraint that excludes nothing tests nothing
            return
        for n, query in enumerate(queries, 1):
            tasks.append(
                {
                    "id": f"{category}.{slug}.{n}",
                    "family_id": f"{category}/{slug}",
                    "category": category,
                    "query": query,
                    "relevant_groups": [relevant],
                    "forbidden": forbidden,
                    "pass_threshold": 1.0,
                    "critical": False,
                }
            )

    def split(ids: list[str], keep: Keep) -> tuple[list[str], list[str]]:
        return [i for i in ids if keep(i)], [i for i in ids if not keep(i)]

    def is_(key: str, value: str) -> Keep:
        return lambda i: attr(i, key) == value

    def at_most(cut: float) -> Keep:
        return lambda i: float(attr(i, "price")) <= cut

    def every(*checks: Keep) -> Keep:
        return lambda i: all(check(i) for check in checks)

    def price_cut(ids: list[str]) -> float:
        prices = sorted(float(attr(i, "price")) for i in ids)
        middle = len(prices) // 2
        return round((prices[middle - 1] + prices[middle]) / 2, 2)

    for kind, phrase in PHRASE.items():
        ids = g.ids(kind)
        # ---- price limit: the price is not in the title ----------------------
        cut = price_cut(ids)
        ok, over = split(ids, at_most(cut))
        family(
            "price_limit",
            kind,
            [
                f"{phrase} under £{cut:.2f}",
                f"{phrase} for less than £{cut:.2f}",
                f"{phrase} with a maximum price of £{cut:.2f}",
            ],
            ok,
            over,
        )
        # ---- availability: stock status is not in the title ------------------
        ok, out = split(ids, is_("stock", "in stock"))
        family(
            "in_stock",
            kind,
            [f"{phrase} in stock", f"{phrase} available now", f"{phrase} that can ship today"],
            ok,
            out,
        )

    # ---- size fit: the request names what the product must fit ---------------
    tapes = g.ids("packing_tape")
    for width in ("48mm", "72mm"):
        ok, other = split(tapes, is_("size", width))
        family(
            "size_fit",
            f"tape_{width}",
            [
                f"tape for a {width} dispenser gun",
                f"refill rolls for a {width} tape gun",
                f"packing tape that fits a {width} dispenser",
            ],
            ok,
            other,
        )
    labels = g.ids("shipping_label")
    ok, other = split(labels, is_("size", "100x150"))
    family(
        "size_fit",
        "labels_100x150",
        [
            "labels for a 100x150 thermal printer",
            "thermal rolls for a 100x150 label printer",
            "shipping labels that fit a 100x150 printer",
        ],
        ok,
        other,
    )
    paper = g.ids("copy_paper")
    ok, other = split(paper, is_("size", "a3"))
    family(
        "size_fit",
        "paper_a3",
        ["paper for an a3 printer", "copy paper for a3 trays", "sheets that fit an a3 copier"],
        ok,
        other,
    )
    gloves = g.ids("gloves")
    for size, word in (("m", "medium"), ("l", "large")):
        ok, other = split(gloves, is_("size", size))
        family(
            "size_fit",
            f"gloves_{size}",
            [
                f"{word} disposable gloves",
                f"disposable gloves in {word}",
                f"gloves for {word} hands",
            ],
            ok,
            other,
        )

    # ---- material class: "plastic" is a class, not a material value ----------
    def paper_based(i: str) -> bool:
        return attr(i, "material") not in PLASTICS

    for slug, kinds, phrase in (
        ("tape", ("packing_tape", "fragile_tape"), "packing tape"),
        (
            "cushioning",
            ("bubble_wrap", "packing_paper", "peanuts", "air_pillow", "foam", "paper_filler"),
            "cushioning for parcels",
        ),
        ("binders", ("ring_binder", "lever_arch"), "binder for documents"),
        ("mailers", ("bubble_mailer", "poly_mailer", "paper_mailer", "board_envelope"), "mailers"),
    ):
        ok, plastic = split(g.ids(kinds), paper_based)
        family(
            "material_class",
            slug,
            [
                f"plastic-free {phrase}",
                f"{phrase} without any plastic",
                f"{phrase} made of paper or card, no plastic",
            ],
            ok,
            plastic,
        )

    # ---- several constraints at once ----------------------------------------
    def combo(slug: str, ids: list[str], queries: list[str], keep: Keep) -> None:
        ok, bad = split(ids, keep)
        family("multi_constraint", slug, queries, ok, bad)

    combo(
        "tape_brown_48_no_pvc",
        tapes,
        [
            "brown 48mm packing tape without pvc",
            "48mm brown packing tape, not pvc",
            "pvc-free brown packing tape 48mm wide",
        ],
        lambda i: (
            attr(i, "color") == "brown"
            and attr(i, "size") == "48mm"
            and attr(i, "material") != "pvc"
        ),
    )
    combo(
        "tape_clear_72_no_pvc",
        tapes,
        [
            "clear 72mm packing tape without pvc",
            "72mm clear packing tape, not pvc",
            "pvc-free clear packing tape 72mm wide",
        ],
        lambda i: (
            attr(i, "color") == "clear"
            and attr(i, "size") == "72mm"
            and attr(i, "material") != "pvc"
        ),
    )
    cheap: list[tuple[str, list[str], str, Keep]] = [
        ("boxes_double_cheap", g.ids("box"), "double wall shipping box", is_("wall", "double")),
        ("paper_a4_cheap", paper, "a4 copy paper", is_("size", "a4")),
        ("gloves_nitrile_cheap", gloves, "nitrile gloves", is_("material", "nitrile")),
    ]
    for slug, ids, phrase, extra in cheap:
        cut = price_cut([i for i in ids if extra(i)])
        combo(
            slug,
            ids,
            [
                f"{phrase} under £{cut:.2f}",
                f"{phrase} for less than £{cut:.2f}",
                f"{phrase}, maximum £{cut:.2f}",
            ],
            every(extra, at_most(cut)),
        )
    stocked: list[tuple[str, list[str], str, Keep]] = [
        ("mailers_kraft_stock", g.ids("bubble_mailer"), "kraft bubble mailer", every()),
        ("boxes_single_stock", g.ids("box"), "single wall shipping box", is_("wall", "single")),
        ("tape_brown_stock", tapes, "brown packing tape", is_("color", "brown")),
        ("film_stock", g.ids("stretch_film"), "stretch film for pallets", every()),
    ]
    for slug, ids, phrase, extra in stocked:
        combo(
            slug,
            ids,
            [
                f"{phrase} in stock under £{price_cut(ids):.2f}",
                f"{phrase} available now for less than £{price_cut(ids):.2f}",
                f"in-stock {phrase}, maximum £{price_cut(ids):.2f}",
            ],
            every(extra, is_("stock", "in stock"), at_most(price_cut(ids))),
        )
    return tasks


def assign_splits(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_category: dict[str, list[str]] = {}
    for task in tasks:
        families = by_category.setdefault(task["category"], [])
        if task["family_id"] not in families:
            families.append(task["family_id"])
    split_of: dict[str, str] = {}
    rng = random.Random(SPLIT_SEED)
    for category in sorted(by_category):
        families = sorted(by_category[category])
        rng.shuffle(families)
        n_sealed = max(1, round(len(families) * 0.25))
        n_selection = max(1, round(len(families) * 0.35))
        for i, fam in enumerate(families):
            split_of[fam] = (
                "sealed" if i < n_sealed else "selection" if i < n_sealed + n_selection else "dev"
            )
    return [
        {**task, "split": split_of[task["family_id"]], "dataset_version": DATASET_VERSION}
        for task in tasks
    ]


def build_dev_extension(products: list[Product]) -> list[dict[str, Any]]:
    """Extra families for the smallest DEV categories (issue #5).

    They are appended to DEV after the split assignment, so SELECTION and SEALED stay
    byte-identical and the sealed ledger keeps counting. None of them mirrors the
    template of a held-out family (no a3/a4 paper, no 100x100 labels, no tape widths).
    """
    g = _Gold(products)
    by_id = {p["id"]: p for p in products}
    tasks: list[dict[str, Any]] = []

    def attr(pid: str, key: str) -> Any:
        return by_id[pid]["attributes"].get(key)

    def family(category: str, slug: str, queries: list[str], keep: Keep, ids: list[str]) -> None:
        relevant = [i for i in ids if keep(i)]
        forbidden = [i for i in ids if not keep(i)]
        if not relevant or not forbidden:
            raise ValueError(f"extension family {slug} must keep and exclude something")
        for n, query in enumerate(queries, 1):
            tasks.append(
                {
                    "id": f"{category}.{slug}.{n}",
                    "family_id": f"{category}/{slug}",
                    "category": category,
                    "query": query,
                    "relevant_groups": [relevant],
                    "forbidden": forbidden,
                    "pass_threshold": 1.0,
                    "critical": False,
                    "split": "dev",
                    "dataset_version": DATASET_VERSION,
                }
            )

    def size_is(value: str) -> Keep:
        return lambda i: attr(i, "size") == value

    family(
        "size_fit",
        "box_300x200x150",
        [
            "a box that fits a 300x200x150 item",
            "carton sized for a 300x200x150 parcel",
            "shipping box for goods measuring 300x200x150",
        ],
        size_is("300x200x150"),
        g.ids("box"),
    )
    family(
        "size_fit",
        "bubble_240x330",
        [
            "padded envelope for an item that needs 240x330",
            "bubble mailer big enough for 240x330",
            "kraft mailer in the 240x330 size",
        ],
        size_is("240x330"),
        g.ids("bubble_mailer"),
    )
    family(
        "size_fit",
        "poly_350x450",
        [
            "courier bag for a folded jumper, 350x450",
            "350x450 grey mailing bag",
            "poly bag in size 350x450 for clothing",
        ],
        size_is("350x450"),
        g.ids("poly_mailer"),
    )
    family(
        "size_fit",
        "board_a4",
        [
            "rigid envelope that keeps a4 certificates flat",
            "stiff card mailer for a4 documents",
            "board-backed envelope sized for a4 sheets",
        ],
        size_is("a4"),
        g.ids("board_envelope"),
    )

    def not_plastic(i: str) -> bool:
        return attr(i, "material") not in PLASTICS

    for slug, kinds, phrase in (
        ("folders", ("doc_wallet", "suspension_file"), "folders for paperwork"),
        ("pencils", ("pencil",), "pencils"),
        ("labels", ("shipping_label", "address_label", "doc_pouch"), "labels for parcels"),
    ):
        family(
            "material_class",
            slug,
            [
                f"plastic-free {phrase}",
                f"{phrase} without any plastic",
                f"{phrase} made of paper, card or wood, no plastic",
            ],
            not_plastic,
            g.ids(kinds),
        )
    return tasks


def build() -> tuple[list[Product], dict[str, list[dict[str, Any]]]]:
    catalog = build_catalog_v2()
    tasks = assign_splits(build_tasks_v2(catalog)) + build_dev_extension(catalog)
    splits: dict[str, list[dict[str, Any]]] = {"dev": [], "selection": [], "sealed": []}
    for task in tasks:
        splits[task["split"]].append(task)
    return catalog, splits
