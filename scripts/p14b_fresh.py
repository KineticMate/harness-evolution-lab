"""Build the public, fixed P14.2b external search challenge.

This is deliberately a small challenge constructed from the existing public
catalog.  It is an external evaluation fixture, not a training split and is
never supplied to an evolution controller.  It gives a useful independence
check from the public ``search-v1`` DEV wording.  It does not establish a
production distribution or a statistically sealed holdout.
"""

# ruff: noqa: E501

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from hel.core.types import Task

VERSION = "p14b-fresh-public-v1"


def _match(product: dict[str, Any], rule: dict[str, str]) -> bool:
    """Match a gold set using only catalog structure, never search output."""
    for key, expected in rule.items():
        if key in {"kind", "category"}:
            value = product.get(key)
        else:
            value = product.get("attributes", {}).get(key)
        if value != expected:
            return False
    return True


def _ids(
    catalog: list[dict[str, Any]], rules: dict[str, str] | Iterable[dict[str, str]]
) -> list[str]:
    candidates = (rules,) if isinstance(rules, dict) else tuple(rules)
    found = [
        product["id"] for product in catalog if any(_match(product, rule) for rule in candidates)
    ]
    if not found:
        raise ValueError(f"challenge rule matched no catalog item: {candidates!r}")
    return found


# Each family has novel wording and is represented by two paraphrases.  Rules
# reference product fields so labels remain derivable from the supplied catalog.
_SPECS: tuple[dict[str, Any], ...] = (
    {
        "category": "exact_product",
        "slug": "brown_double_small_carton",
        "queries": (
            "double-wall courier carton 150x100x80",
            "150x100x80 shipping box with two walls",
        ),
        "relevant": ({"kind": "box", "size": "150x100x80", "wall": "double"},),
    },
    {
        "category": "exact_product",
        "slug": "large_single_carton",
        "queries": (
            "single-wall carton measuring 600x400x400",
            "big 600x400x400 one-wall box",
        ),
        "relevant": ({"kind": "box", "size": "600x400x400", "wall": "single"},),
    },
    {
        "category": "exact_product",
        "slug": "thermal_label_square",
        "queries": (
            "100x100 thermal shipping labels",
            "roll of 100x100 courier labels",
        ),
        "relevant": ({"kind": "shipping_label", "size": "100x100"},),
    },
    {
        "category": "exact_product",
        "slug": "cleaning_spray",
        "queries": (
            "750ml bottle of multi surface cleaning spray",
            "multi surface spray cleaner 750ml",
        ),
        "relevant": ({"kind": "spray", "material": "liquid"},),
    },
    {
        "category": "exact_product",
        "slug": "black_stretch_wrap",
        "queries": ("black hand pallet stretch wrap", "black stretch film for wrapping loads"),
        "relevant": ({"kind": "stretch_film", "color": "black"},),
    },
    {
        "category": "multi_variant",
        "slug": "mailers_for_small_orders",
        "queries": (
            "bubble mailers and padded paper mailers for web orders",
            "protective bubble envelopes plus paper padded mailers",
        ),
        "relevant": ({"kind": "bubble_mailer"}, {"kind": "paper_mailer"}),
    },
    {
        "category": "multi_variant",
        "slug": "office_paper_choices",
        "queries": (
            "a4 copy paper and coloured paper for an office printer",
            "recycled or premium a4 copy sheets plus coloured paper",
        ),
        "relevant": ({"kind": "copy_paper", "size": "a4"}, {"kind": "coloured_paper"}),
    },
    {
        "category": "multi_variant",
        "slug": "document_routing",
        "queries": (
            "file folder labels and transparent document sleeves",
            "labels for files plus sheet protectors for paperwork",
        ),
        "relevant": ({"kind": "file_label"}, {"kind": "sheet_protector"}),
    },
    {
        "category": "multi_variant",
        "slug": "fragile_packing_kit",
        "queries": (
            "bubble wrap plus fragile warning stickers",
            "cushioning bubble material and fragile labels for parcels",
        ),
        "relevant": ({"kind": "bubble_wrap"}, {"kind": "warning_sticker"}),
    },
    {
        "category": "multi_variant",
        "slug": "clean_workstation",
        "queries": (
            "screen cleaning wipes and multi-surface desk spray",
            "wipes for a monitor plus general surface cleaner",
        ),
        "relevant": ({"kind": "wipes"}, {"kind": "spray"}),
    },
    {
        "category": "broad_intent",
        "slug": "move_archives",
        "queries": (
            "archive boxes and file labels for a records move",
            "put old records in archive storage with file labels",
        ),
        "relevant": ({"kind": "archive_box"}, {"kind": "file_label"}),
    },
    {
        "category": "broad_intent",
        "slug": "prepare_trade_show",
        "queries": (
            "bubble wrap, packing tape and fragile stickers for a trade show",
            "protect samples with bubble wrap, seal with tape and mark fragile",
        ),
        "relevant": (
            {"kind": "bubble_wrap"},
            {"kind": "packing_tape"},
            {"kind": "warning_sticker"},
        ),
    },
    {
        "category": "broad_intent",
        "slug": "receipt_station",
        "queries": (
            "thermal receipt rolls and ballpoint pens for a counter",
            "checkout desk receipt paper rolls plus ballpoint pens",
        ),
        "relevant": ({"kind": "receipt_roll"}, {"kind": "ballpoint"}),
    },
    {
        "category": "broad_intent",
        "slug": "mailroom_documents",
        "queries": (
            "document enclosed pouches and thermal shipping labels",
            "put invoices in document pouches beside shipping labels",
        ),
        "relevant": ({"kind": "doc_pouch"}, {"kind": "shipping_label"}),
    },
    {
        "category": "broad_intent",
        "slug": "restock_desks",
        "queries": (
            "paper clips, a stapler and a box cutter for new desks",
            "desk restock with clips, stapling tool and safety knife",
        ),
        "relevant": ({"kind": "paper_clips"}, {"kind": "stapler"}, {"kind": "cutter"}),
    },
    {
        "category": "vocabulary",
        "slug": "dunnage",
        "queries": (
            "starch peanuts and shredded paper dunnage for void fill",
            "loose starch fill plus shredded paper to stop rattling",
        ),
        "relevant": ({"kind": "peanuts", "material": "starch"}, {"kind": "paper_filler"}),
    },
    {
        "category": "vocabulary",
        "slug": "clear_sealing_strip",
        "queries": (
            "clear 72mm sealing strip for carton packing",
            "transparent 72mm packing tape for parcels",
        ),
        "relevant": ({"kind": "packing_tape", "color": "clear", "size": "72mm"},),
    },
    {
        "category": "vocabulary",
        "slug": "folio_cover",
        "queries": ("PVC folio cover for paperwork", "transparent PVC document sleeves"),
        "relevant": ({"kind": "sheet_protector", "material": "pvc"},),
    },
    {
        "category": "vocabulary",
        "slug": "consignment_tags",
        "queries": (
            "consignment thermal labels for courier parcels",
            "dispatch shipping labels on a roll",
        ),
        "relevant": ({"kind": "shipping_label"},),
    },
    {
        "category": "vocabulary",
        "slug": "void_fill",
        "queries": (
            "packing paper and air pillows for carton void fill",
            "fill empty space with paper wrap and air pillow film",
        ),
        "relevant": ({"kind": "packing_paper"}, {"kind": "air_pillow"}),
    },
    {
        "category": "negative_constraint",
        "slug": "latex_free_gloves",
        "queries": (
            "nitrile gloves size m without latex for warehouse use",
            "non-latex nitrile disposable gloves in medium size",
        ),
        "relevant": ({"kind": "gloves", "material": "nitrile", "size": "m"},),
        "forbidden": ({"kind": "gloves", "material": "latex"},),
    },
    {
        "category": "negative_constraint",
        "slug": "pvc_free_tape",
        "queries": (
            "brown polypropylene carton tape without pvc",
            "non-pvc brown sealing tape made of polypropylene",
        ),
        "relevant": ({"kind": "packing_tape", "material": "polypropylene", "color": "brown"},),
        "forbidden": ({"kind": "packing_tape", "material": "pvc"},),
    },
    {
        "category": "negative_constraint",
        "slug": "plastic_free_mailer",
        "queries": (
            "padded paper courier mailer without plastic",
            "recyclable paper padded mailer without polyethylene",
        ),
        "relevant": ({"kind": "paper_mailer"},),
        "forbidden": ({"kind": "poly_mailer"},),
    },
    {
        "category": "negative_constraint",
        "slug": "pvc_free_document_cover",
        "queries": (
            "polypropylene document protector without pvc",
            "non-pvc transparent polypropylene file sleeve",
        ),
        "relevant": ({"kind": "sheet_protector", "material": "polypropylene"},),
        "forbidden": ({"kind": "sheet_protector", "material": "pvc"},),
    },
    {
        "category": "negative_constraint",
        "slug": "no_poly_bubble",
        "queries": (
            "kraft packing paper and starch peanuts without polyethylene",
            "cushioning with paper wrap and starch fill, no plastic film",
        ),
        "relevant": ({"kind": "packing_paper"}, {"kind": "peanuts", "material": "starch"}),
        "forbidden": ({"kind": "bubble_wrap"}, {"kind": "air_pillow"}, {"kind": "foam"}),
    },
)


def build(catalog: list[dict[str, Any]]) -> list[Task]:
    """Return 50 fixed public challenge tasks with catalog-derived labels."""
    if len(catalog) != len({str(product.get("id")) for product in catalog}):
        raise ValueError("catalog IDs must be unique")
    known = {str(product.get("id")) for product in catalog}
    tasks: list[Task] = []
    for spec in _SPECS:
        relevant = [_ids(catalog, rules) for rules in spec["relevant"]]
        forbidden = _ids(catalog, spec["forbidden"]) if "forbidden" in spec else []
        if set().union(*map(set, relevant)) & set(forbidden):
            raise ValueError(f"overlapping relevant and forbidden labels in {spec['slug']}")
        for number, query in enumerate(spec["queries"], 1):
            tasks.append(
                Task(
                    id=f"p14b.{spec['category']}.{spec['slug']}.{number}",
                    family_id=f"p14b/{spec['category']}/{spec['slug']}",
                    category=spec["category"],
                    split="dev",
                    dataset_version=VERSION,
                    query=query,
                    relevant_groups=relevant,
                    forbidden=forbidden,
                    pass_threshold=1.0 if len(relevant) < 3 else 2 / 3,
                    critical=spec["category"] == "negative_constraint",
                )
            )
    if len(tasks) != 50 or set().union(*(set(task.forbidden) for task in tasks)) - known:
        raise ValueError("unexpected P14.2b challenge shape")
    return tasks
