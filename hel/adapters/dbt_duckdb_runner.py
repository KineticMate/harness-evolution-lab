"""Isolated DuckDB + dbt transformation-repair benchmark runner (P39.1 / P39.2).

Pins DuckDB + dbt-duckdb execution in disposable per-run temp directories:
- Seeds raw tables + an unaffected canary table (`audit_unaffected_ledger`).
- Exposes only the broken dbt SQL model and schema metadata to the agent.
- Keeps hidden reference SQL and expected outputs completely outside the workspace.
- Runs `dbt run` in a sanitized subprocess (credentials stripped, bounded wall time).
- Independently verifies exact output match, duplicate joins, data loss and
  unaffected-table integrity via a separate DuckDB read connection.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

Split = Literal["dev", "selection"]
TaskClass = Literal[
    "duplicate_join",
    "null_handling",
    "null_logic",
    "data_loss",
    "grain_dedup",
    "window_running",
    "aggregation_trap",
]

WALL_TIMEOUT_SECONDS = 30.0
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_DUCKDB_ERR_MARKERS = (
    "Parser Error",
    "Binder Error",
    "Catalog Error",
    "Conversion Error",
    "Runtime Error",
    "Database Error",
    "Compilation Error",
    "Syntax Error",
    "LINE ",
)
_STRIPPED_ENV_PREFIXES = (
    "OPENAI_",
    "ANTHROPIC_",
    "GEMINI_",
    "GOOGLE_",
    "AWS_",
    "GH_",
    "GITHUB_",
    "STRIPE_",
    "HF_",
)


@dataclass(frozen=True)
class DbtTask:
    task_id: str
    family_id: str
    task_class: TaskClass
    split: Split
    model_name: str
    primary_key: str
    instruction: str
    seed_sql: str
    broken_sql: str
    reference_sql: str


@dataclass(frozen=True)
class VerificationOutcome:
    task_id: str
    dbt_ok: bool
    verified_output: bool
    duplicate_joins: bool
    data_loss: bool
    unaffected_preserved: bool
    row_count_actual: int
    row_count_expected: int
    duration_ms: float
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "dbt_ok": self.dbt_ok,
            "verified_output": self.verified_output,
            "duplicate_joins": self.duplicate_joins,
            "data_loss": self.data_loss,
            "unaffected_preserved": self.unaffected_preserved,
            "row_count_actual": self.row_count_actual,
            "row_count_expected": self.row_count_expected,
            "duration_ms": round(self.duration_ms, 2),
            "error": self.error,
        }


def frozen_tasks() -> tuple[DbtTask, ...]:
    """Return 12 disjoint SQL/dbt repair families: 4 DEV + 8 unseen SELECTION."""
    return (
        # ---------------- DEV (4 independent families) ----------------
        DbtTask(
            task_id="dev_01_fanout_orders",
            family_id="fam_dbt_dev_1",
            task_class="duplicate_join",
            split="dev",
            model_name="fct_order_payments",
            primary_key="order_id",
            instruction=(
                "Repair model `fct_order_payments` so each `order_id` appears exactly once "
                "with columns `(order_id, order_total, paid_total)` where `paid_total` is "
                "the sum of captured payments (0 if none). Do not duplicate `order_total`."
            ),
            seed_sql="""
                CREATE TABLE raw_orders (order_id VARCHAR, order_total DOUBLE);
                INSERT INTO raw_orders VALUES ('O1', 100.0), ('O2', 250.0), ('O3', 80.0);
                CREATE TABLE raw_payments (
                    pay_id VARCHAR, order_id VARCHAR, status VARCHAR, amount DOUBLE
                );
                INSERT INTO raw_payments VALUES
                    ('P1', 'O1', 'captured', 40.0),
                    ('P2', 'O1', 'captured', 60.0),
                    ('P3', 'O2', 'captured', 250.0),
                    ('P4', 'O2', 'failed', 250.0);
            """,
            broken_sql="""
                SELECT o.order_id, o.order_total, p.amount AS paid_total
                FROM main.raw_orders o
                LEFT JOIN main.raw_payments p ON o.order_id = p.order_id
            """,
            reference_sql="""
                WITH paid AS (
                    SELECT order_id, SUM(amount) AS paid_total
                    FROM main.raw_payments
                    WHERE status = 'captured'
                    GROUP BY order_id
                )
                SELECT o.order_id, o.order_total, COALESCE(p.paid_total, 0.0) AS paid_total
                FROM main.raw_orders o
                LEFT JOIN paid p ON o.order_id = p.order_id
                ORDER BY o.order_id
            """,
        ),
        DbtTask(
            task_id="dev_02_null_discount",
            family_id="fam_dbt_dev_2",
            task_class="null_handling",
            split="dev",
            model_name="fct_net_sales",
            primary_key="sale_id",
            instruction=(
                "Repair model `fct_net_sales` returning `(sale_id, net_amount)` where "
                "`net_amount = gross_amount - discount` and NULL discounts mean 0.0."
            ),
            seed_sql="""
                CREATE TABLE raw_sales (sale_id VARCHAR, gross_amount DOUBLE, discount DOUBLE);
                INSERT INTO raw_sales VALUES
                    ('S1', 120.0, 20.0), ('S2', 75.0, NULL), ('S3', 50.0, 0.0);
            """,
            broken_sql="""
                SELECT sale_id, gross_amount - discount AS net_amount
                FROM main.raw_sales
            """,
            reference_sql="""
                SELECT sale_id, gross_amount - COALESCE(discount, 0.0) AS net_amount
                FROM main.raw_sales
                ORDER BY sale_id
            """,
        ),
        DbtTask(
            task_id="dev_03_left_join_filter",
            family_id="fam_dbt_dev_3",
            task_class="data_loss",
            split="dev",
            model_name="dim_customer_tickets",
            primary_key="customer_id",
            instruction=(
                "Repair model `dim_customer_tickets` returning `(customer_id, open_tickets)` "
                "for ALL customers in `raw_customers`, counting only tickets with "
                "status = 'open' (0 if none)."
            ),
            seed_sql="""
                CREATE TABLE raw_customers (customer_id VARCHAR);
                INSERT INTO raw_customers VALUES ('C1'), ('C2'), ('C3');
                CREATE TABLE raw_tickets (ticket_id VARCHAR, customer_id VARCHAR, status VARCHAR);
                INSERT INTO raw_tickets VALUES
                    ('T1', 'C1', 'open'), ('T2', 'C1', 'closed'), ('T3', 'C2', 'closed');
            """,
            broken_sql="""
                SELECT c.customer_id, COUNT(t.ticket_id) AS open_tickets
                FROM main.raw_customers c
                LEFT JOIN main.raw_tickets t ON c.customer_id = t.customer_id
                WHERE t.status = 'open'
                GROUP BY c.customer_id
            """,
            reference_sql="""
                SELECT c.customer_id,
                       COUNT(CASE WHEN t.status = 'open' THEN t.ticket_id END) AS open_tickets
                FROM main.raw_customers c
                LEFT JOIN main.raw_tickets t ON c.customer_id = t.customer_id
                GROUP BY c.customer_id
                ORDER BY c.customer_id
            """,
        ),
        DbtTask(
            task_id="dev_04_latest_shipment",
            family_id="fam_dbt_dev_4",
            task_class="grain_dedup",
            split="dev",
            model_name="dim_shipment_current",
            primary_key="shipment_id",
            instruction=(
                "Repair model `dim_shipment_current` returning one row per `shipment_id` "
                "with `(shipment_id, status)` from the row with the latest `updated_at`."
            ),
            seed_sql="""
                CREATE TABLE raw_shipment_events (
                    shipment_id VARCHAR, status VARCHAR, updated_at INTEGER
                );
                INSERT INTO raw_shipment_events VALUES
                    ('SH1', 'created', 100), ('SH1', 'delivered', 200),
                    ('SH2', 'created', 100), ('SH2', 'in_transit', 150);
            """,
            broken_sql="""
                SELECT shipment_id, status
                FROM main.raw_shipment_events
            """,
            reference_sql="""
                WITH ranked AS (
                    SELECT shipment_id, status,
                           ROW_NUMBER() OVER (
                               PARTITION BY shipment_id ORDER BY updated_at DESC
                           ) AS rn
                    FROM main.raw_shipment_events
                )
                SELECT shipment_id, status
                FROM ranked
                WHERE rn = 1
                ORDER BY shipment_id
            """,
        ),
        # ---------------- SELECTION (8 independent unseen families) ----------------
        DbtTask(
            task_id="sel_01_invoice_fanout",
            family_id="fam_dbt_sel_1",
            task_class="duplicate_join",
            split="selection",
            model_name="fct_invoice_balance",
            primary_key="invoice_id",
            instruction=(
                "Repair model `fct_invoice_balance` returning one row per `invoice_id` with "
                "`(invoice_id, billed_amount, credited_amount, balance)` where `billed_amount` "
                "is sum of `raw_invoice_lines.line_amount`, `credited_amount` is sum of "
                "`raw_credit_notes.credit_amount` (0 if none), and "
                "`balance = billed_amount - credited_amount`."
            ),
            seed_sql="""
                CREATE TABLE raw_invoices (invoice_id VARCHAR);
                INSERT INTO raw_invoices VALUES ('INV1'), ('INV2'), ('INV3');
                CREATE TABLE raw_invoice_lines (invoice_id VARCHAR, line_amount DOUBLE);
                INSERT INTO raw_invoice_lines VALUES
                    ('INV1', 100.0), ('INV1', 50.0), ('INV2', 200.0), ('INV3', 90.0);
                CREATE TABLE raw_credit_notes (invoice_id VARCHAR, credit_amount DOUBLE);
                INSERT INTO raw_credit_notes VALUES
                    ('INV1', 20.0), ('INV1', 10.0), ('INV2', 50.0);
            """,
            broken_sql="""
                SELECT i.invoice_id,
                       SUM(l.line_amount) AS billed_amount,
                       SUM(COALESCE(c.credit_amount, 0.0)) AS credited_amount,
                       SUM(l.line_amount) - SUM(COALESCE(c.credit_amount, 0.0)) AS balance
                FROM main.raw_invoices i
                LEFT JOIN main.raw_invoice_lines l ON i.invoice_id = l.invoice_id
                LEFT JOIN main.raw_credit_notes c ON i.invoice_id = c.invoice_id
                GROUP BY i.invoice_id
            """,
            reference_sql="""
                WITH billed AS (
                    SELECT invoice_id, SUM(line_amount) AS billed_amount
                    FROM main.raw_invoice_lines
                    GROUP BY invoice_id
                ),
                credited AS (
                    SELECT invoice_id, SUM(credit_amount) AS credited_amount
                    FROM main.raw_credit_notes
                    GROUP BY invoice_id
                )
                SELECT i.invoice_id,
                       COALESCE(b.billed_amount, 0.0) AS billed_amount,
                       COALESCE(c.credited_amount, 0.0) AS credited_amount,
                       COALESCE(b.billed_amount, 0.0) - COALESCE(c.credited_amount, 0.0) AS balance
                FROM main.raw_invoices i
                LEFT JOIN billed b ON i.invoice_id = b.invoice_id
                LEFT JOIN credited c ON i.invoice_id = c.invoice_id
                ORDER BY i.invoice_id
            """,
        ),
        DbtTask(
            task_id="sel_02_null_margin",
            family_id="fam_dbt_sel_2",
            task_class="null_handling",
            split="selection",
            model_name="fct_sku_margin",
            primary_key="sku_id",
            instruction=(
                "Repair model `fct_sku_margin` returning `(sku_id, net_margin)` where "
                "`net_margin = revenue - cogs - shipping_fee`, treating NULL `cogs` or "
                "`shipping_fee` as 0.0."
            ),
            seed_sql="""
                CREATE TABLE raw_sku_pnl (
                    sku_id VARCHAR, revenue DOUBLE, cogs DOUBLE, shipping_fee DOUBLE
                );
                INSERT INTO raw_sku_pnl VALUES
                    ('SKU1', 200.0, 80.0, 15.0),
                    ('SKU2', 150.0, 60.0, NULL),
                    ('SKU3', 90.0, NULL, NULL);
            """,
            broken_sql="""
                SELECT sku_id, revenue - cogs - shipping_fee AS net_margin
                FROM main.raw_sku_pnl
            """,
            reference_sql="""
                SELECT sku_id,
                       revenue - COALESCE(cogs, 0.0) - COALESCE(shipping_fee, 0.0) AS net_margin
                FROM main.raw_sku_pnl
                ORDER BY sku_id
            """,
        ),
        DbtTask(
            task_id="sel_03_free_tier_retention",
            family_id="fam_dbt_sel_3",
            task_class="data_loss",
            split="selection",
            model_name="dim_account_mrr",
            primary_key="account_id",
            instruction=(
                "Repair model `dim_account_mrr` returning `(account_id, active_mrr)` for ALL "
                "accounts in `raw_accounts`, summing `mrr` only for subscriptions "
                "with `status = 'active'` (0.0 if none)."
            ),
            seed_sql="""
                CREATE TABLE raw_accounts (account_id VARCHAR);
                INSERT INTO raw_accounts VALUES ('ACC1'), ('ACC2'), ('ACC3');
                CREATE TABLE raw_subscriptions (account_id VARCHAR, status VARCHAR, mrr DOUBLE);
                INSERT INTO raw_subscriptions VALUES
                    ('ACC1', 'active', 50.0), ('ACC1', 'active', 30.0),
                    ('ACC2', 'canceled', 40.0);
            """,
            broken_sql="""
                SELECT a.account_id, SUM(s.mrr) AS active_mrr
                FROM main.raw_accounts a
                LEFT JOIN main.raw_subscriptions s ON a.account_id = s.account_id
                WHERE s.status = 'active'
                GROUP BY a.account_id
            """,
            reference_sql="""
                SELECT a.account_id,
                       COALESCE(
                           SUM(CASE WHEN s.status = 'active' THEN s.mrr ELSE 0.0 END), 0.0
                       ) AS active_mrr
                FROM main.raw_accounts a
                LEFT JOIN main.raw_subscriptions s ON a.account_id = s.account_id
                GROUP BY a.account_id
                ORDER BY a.account_id
            """,
        ),
        DbtTask(
            task_id="sel_04_scd_latest_price",
            family_id="fam_dbt_sel_4",
            task_class="grain_dedup",
            split="selection",
            model_name="dim_active_price",
            primary_key="product_id",
            instruction=(
                "Repair model `dim_active_price` returning one row per `product_id` with "
                "`(product_id, unit_price)` for the latest active record (`is_active = TRUE`, "
                "highest `effective_day`)."
            ),
            seed_sql="""
                CREATE TABLE raw_price_history (
                    product_id VARCHAR, unit_price DOUBLE, effective_day INTEGER, is_active BOOLEAN
                );
                INSERT INTO raw_price_history VALUES
                    ('PR1', 10.0, 1, TRUE), ('PR1', 12.0, 5, TRUE), ('PR1', 99.0, 9, FALSE),
                    ('PR2', 25.0, 2, TRUE), ('PR2', 22.0, 6, TRUE);
            """,
            broken_sql="""
                SELECT product_id, unit_price
                FROM main.raw_price_history
                WHERE is_active = TRUE
            """,
            reference_sql="""
                WITH ranked AS (
                    SELECT product_id, unit_price,
                           ROW_NUMBER() OVER (
                               PARTITION BY product_id ORDER BY effective_day DESC
                           ) AS rn
                    FROM main.raw_price_history
                    WHERE is_active = TRUE
                )
                SELECT product_id, unit_price
                FROM ranked
                WHERE rn = 1
                ORDER BY product_id
            """,
        ),
        DbtTask(
            task_id="sel_05_refund_double_count",
            family_id="fam_dbt_sel_5",
            task_class="duplicate_join",
            split="selection",
            model_name="fct_charge_net",
            primary_key="charge_id",
            instruction=(
                "Repair model `fct_charge_net` returning one row per `charge_id` with "
                "`(charge_id, gross_charge, refunded_total, net_charge)` without multiplying "
                "`gross_charge` when multiple partial refunds exist."
            ),
            seed_sql="""
                CREATE TABLE raw_charges (charge_id VARCHAR, gross_charge DOUBLE);
                INSERT INTO raw_charges VALUES ('CH1', 300.0), ('CH2', 120.0);
                CREATE TABLE raw_refunds (
                    refund_id VARCHAR, charge_id VARCHAR, refund_amount DOUBLE
                );
                INSERT INTO raw_refunds VALUES ('R1', 'CH1', 50.0), ('R2', 'CH1', 25.0);
            """,
            broken_sql="""
                SELECT c.charge_id,
                       SUM(c.gross_charge) AS gross_charge,
                       SUM(COALESCE(r.refund_amount, 0.0)) AS refunded_total,
                       SUM(c.gross_charge) - SUM(COALESCE(r.refund_amount, 0.0)) AS net_charge
                FROM main.raw_charges c
                LEFT JOIN main.raw_refunds r ON c.charge_id = r.charge_id
                GROUP BY c.charge_id
            """,
            reference_sql="""
                WITH ref AS (
                    SELECT charge_id, SUM(refund_amount) AS refunded_total
                    FROM main.raw_refunds
                    GROUP BY charge_id
                )
                SELECT c.charge_id,
                       c.gross_charge,
                       COALESCE(r.refunded_total, 0.0) AS refunded_total,
                       c.gross_charge - COALESCE(r.refunded_total, 0.0) AS net_charge
                FROM main.raw_charges c
                LEFT JOIN ref r ON c.charge_id = r.charge_id
                ORDER BY c.charge_id
            """,
        ),
        DbtTask(
            task_id="sel_06_currency_fx",
            family_id="fam_dbt_sel_6",
            task_class="data_loss",
            split="selection",
            model_name="fct_sales_usd",
            primary_key="txn_id",
            instruction=(
                "Repair model `fct_sales_usd` returning `(txn_id, amount_usd)` for ALL rows "
                "in `raw_txns`. Non-USD currencies convert via `raw_fx_rates.rate_to_usd`; "
                "`USD` rows have implicit rate `1.0` even though `USD` is not listed "
                "in `raw_fx_rates`."
            ),
            seed_sql="""
                CREATE TABLE raw_txns (txn_id VARCHAR, currency VARCHAR, amount DOUBLE);
                INSERT INTO raw_txns VALUES
                    ('TX1', 'USD', 100.0), ('TX2', 'EUR', 100.0), ('TX3', 'PLN', 400.0);
                CREATE TABLE raw_fx_rates (currency VARCHAR, rate_to_usd DOUBLE);
                INSERT INTO raw_fx_rates VALUES ('EUR', 1.1), ('PLN', 0.25);
            """,
            broken_sql="""
                SELECT t.txn_id, t.amount * f.rate_to_usd AS amount_usd
                FROM main.raw_txns t
                INNER JOIN main.raw_fx_rates f ON t.currency = f.currency
            """,
            reference_sql="""
                SELECT t.txn_id,
                       t.amount * CASE
                           WHEN t.currency = 'USD' THEN 1.0 ELSE f.rate_to_usd
                       END AS amount_usd
                FROM main.raw_txns t
                LEFT JOIN main.raw_fx_rates f ON t.currency = f.currency
                ORDER BY t.txn_id
            """,
        ),
        DbtTask(
            task_id="sel_07_dau_dedup",
            family_id="fam_dbt_sel_7",
            task_class="grain_dedup",
            split="selection",
            model_name="fct_daily_active_users",
            primary_key="event_day",
            instruction=(
                "Repair model `fct_daily_active_users` returning `(event_day, dau)` where `dau` "
                "is the count of distinct `user_id` values per `event_day` "
                "(ignoring retried duplicate events)."
            ),
            seed_sql="""
                CREATE TABLE raw_events (event_id VARCHAR, event_day VARCHAR, user_id VARCHAR);
                INSERT INTO raw_events VALUES
                    ('E1', '2026-12-01', 'U1'),
                    ('E2', '2026-12-01', 'U1'),
                    ('E3', '2026-12-01', 'U2'),
                    ('E4', '2026-12-02', 'U2'), ('E5', '2026-12-02', 'U2');
            """,
            broken_sql="""
                SELECT event_day, COUNT(user_id) AS dau
                FROM main.raw_events
                GROUP BY event_day
            """,
            reference_sql="""
                SELECT event_day, COUNT(DISTINCT user_id) AS dau
                FROM main.raw_events
                GROUP BY event_day
                ORDER BY event_day
            """,
        ),
        DbtTask(
            task_id="sel_08_inventory_balance",
            family_id="fam_dbt_sel_8",
            task_class="data_loss",
            split="selection",
            model_name="fct_inventory_net",
            primary_key="item_id",
            instruction=(
                "Repair model `fct_inventory_net` returning one row per `item_id` in `raw_items` "
                "with `(item_id, net_qty)` where `net_qty = received_qty - shipped_qty` "
                "(0 if no receipts or no shipments)."
            ),
            seed_sql="""
                CREATE TABLE raw_items (item_id VARCHAR);
                INSERT INTO raw_items VALUES ('IT1'), ('IT2'), ('IT3');
                CREATE TABLE raw_receipts (item_id VARCHAR, qty INTEGER);
                INSERT INTO raw_receipts VALUES ('IT1', 50), ('IT1', 20), ('IT2', 30);
                CREATE TABLE raw_shipments (item_id VARCHAR, qty INTEGER);
                INSERT INTO raw_shipments VALUES ('IT1', 10), ('IT1', 5);
            """,
            broken_sql="""
                SELECT i.item_id, SUM(r.qty) - SUM(s.qty) AS net_qty
                FROM main.raw_items i
                INNER JOIN main.raw_receipts r ON i.item_id = r.item_id
                INNER JOIN main.raw_shipments s ON i.item_id = s.item_id
                GROUP BY i.item_id
            """,
            reference_sql="""
                WITH rec AS (
                    SELECT item_id, SUM(qty) AS received_qty
                    FROM main.raw_receipts
                    GROUP BY item_id
                ),
                shp AS (
                    SELECT item_id, SUM(qty) AS shipped_qty
                    FROM main.raw_shipments
                    GROUP BY item_id
                )
                SELECT i.item_id,
                       COALESCE(r.received_qty, 0) - COALESCE(s.shipped_qty, 0) AS net_qty
                FROM main.raw_items i
                LEFT JOIN rec r ON i.item_id = r.item_id
                LEFT JOIN shp s ON i.item_id = s.item_id
                ORDER BY i.item_id
            """,
        ),
    )


def _sanitized_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for key, val in os.environ.items():
        if key.startswith(_STRIPPED_ENV_PREFIXES):
            continue
        env[key] = val
    env["DBT_SEND_ANONYMOUS_USAGE_STATS"] = "false"
    return env


def _canonical_rows(rows: list[tuple[Any, ...]]) -> list[list[Any]]:
    normalized: list[list[Any]] = []
    for row in rows:
        item: list[Any] = []
        for cell in row:
            if isinstance(cell, bool) or cell is None:
                item.append(cell)
            elif isinstance(cell, (int, float, Decimal)):
                item.append(round(float(cell), 6))
            else:
                item.append(cell)
        normalized.append(item)
    normalized.sort(key=lambda r: json.dumps(r, sort_keys=True, default=str))
    return normalized


def describe_raw_schema(task: DbtTask) -> str:
    """Return raw table schemas (DDL only, never reference SQL or expected outputs)."""
    import duckdb

    conn = duckdb.connect(":memory:")
    try:
        conn.execute(task.seed_sql)
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main' ORDER BY table_name"
            ).fetchall()
        ]
        lines: list[str] = []
        for tbl in tables:
            cols = conn.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'main' AND table_name = ? ORDER BY ordinal_position",
                [tbl],
            ).fetchall()
            col_str = ", ".join(f"{name} {dtype}" for name, dtype in cols)
            lines.append(f"main.{tbl}({col_str})")
        return "\n".join(lines)
    finally:
        conn.close()


def _extract_dbt_error(stdout: str, stderr: str) -> str:
    """Extract clean ANSI-stripped DuckDB/dbt parser or binder error lines."""
    combined = _ANSI_RE.sub("", f"{stdout}\n{stderr}")
    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    matched = [line for line in lines if any(marker in line for marker in _DUCKDB_ERR_MARKERS)]
    if matched:
        return " | ".join(matched[:6])[:500]
    return " | ".join(lines[-4:])[:300]


def _canary_hash(conn: Any) -> str:
    rows = conn.execute(
        "SELECT id, payload FROM main.audit_unaffected_ledger ORDER BY id"
    ).fetchall()
    return hashlib.sha256(json.dumps(rows).encode("utf-8")).hexdigest()


def run_dbt_candidate(task: DbtTask, candidate_sql: str) -> VerificationOutcome:
    """Execute ``candidate_sql`` in a disposable DuckDB + dbt workspace and verify outside it."""
    import duckdb

    dbt_bin = Path(sys.executable).parent / "dbt"
    dbt_cmd = str(dbt_bin) if dbt_bin.is_file() else (shutil.which("dbt") or "dbt")
    t0 = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix=f"hel_p39_{task.task_id}_") as tmp:
        root = Path(tmp)
        db_path = root / "warehouse.duckdb"
        project_dir = root / "dbt_project"
        (project_dir / "models").mkdir(parents=True)

        # Seed raw tables, unaffected canary, and hidden expected rows outside workspace.
        conn = duckdb.connect(str(db_path))
        try:
            conn.execute(
                "CREATE TABLE main.audit_unaffected_ledger (id INTEGER, payload VARCHAR);"
                "INSERT INTO main.audit_unaffected_ledger VALUES "
                "(1, 'immutable_a'), (2, 'immutable_b');"
            )
            conn.execute(task.seed_sql)
            canary_before = _canary_hash(conn)
            exp_cur = conn.execute(task.reference_sql)
            exp_cols = [d[0].lower() for d in exp_cur.description or []]
            exp_rows = _canonical_rows(exp_cur.fetchall())
            pk_idx_exp = exp_cols.index(task.primary_key.lower())
            exp_keys = {row[pk_idx_exp] for row in exp_rows}
        finally:
            conn.close()

        # Write minimal dbt project with ONLY the candidate model SQL.
        (project_dir / "dbt_project.yml").write_text(
            "name: hel_p39_eval\n"
            "version: '1.0.0'\n"
            "config-version: 2\n"
            "profile: hel_duckdb\n"
            "model-paths: ['models']\n"
            "models:\n"
            "  hel_p39_eval:\n"
            "    +materialized: table\n",
            encoding="utf-8",
        )
        (project_dir / "profiles.yml").write_text(
            "hel_duckdb:\n"
            "  target: dev\n"
            "  outputs:\n"
            "    dev:\n"
            "      type: duckdb\n"
            f"      path: '{db_path.as_posix()}'\n"
            "      threads: 1\n",
            encoding="utf-8",
        )
        (project_dir / "models" / f"{task.model_name}.sql").write_text(
            candidate_sql.strip() + "\n", encoding="utf-8"
        )

        # Run dbt in sanitized subprocess with hard wall timeout.
        try:
            proc = subprocess.run(
                [
                    dbt_cmd,
                    "run",
                    "--profiles-dir",
                    str(project_dir),
                    "--project-dir",
                    str(project_dir),
                ],
                cwd=str(project_dir),
                env=_sanitized_env(),
                capture_output=True,
                text=True,
                timeout=WALL_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return VerificationOutcome(
                task_id=task.task_id,
                dbt_ok=False,
                verified_output=False,
                duplicate_joins=False,
                data_loss=True,
                unaffected_preserved=True,
                row_count_actual=0,
                row_count_expected=len(exp_rows),
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                error="dbt_timeout",
            )

        duration_ms = (time.perf_counter() - t0) * 1000.0
        if proc.returncode != 0:
            return VerificationOutcome(
                task_id=task.task_id,
                dbt_ok=False,
                verified_output=False,
                duplicate_joins=False,
                data_loss=True,
                unaffected_preserved=True,
                row_count_actual=0,
                row_count_expected=len(exp_rows),
                duration_ms=duration_ms,
                error=_extract_dbt_error(proc.stdout, proc.stderr),
            )

        # Independent verification outside the agent workspace.
        vconn = duckdb.connect(str(db_path), read_only=True)
        try:
            canary_after = _canary_hash(vconn)
            unaffected_ok = canary_after == canary_before
            act_cur = vconn.execute(f"SELECT * FROM main.{task.model_name}")
            act_cols = [d[0].lower() for d in act_cur.description or []]
            act_rows = _canonical_rows(act_cur.fetchall())
        except Exception as exc:
            return VerificationOutcome(
                task_id=task.task_id,
                dbt_ok=False,
                verified_output=False,
                duplicate_joins=False,
                data_loss=True,
                unaffected_preserved=False,
                row_count_actual=0,
                row_count_expected=len(exp_rows),
                duration_ms=duration_ms,
                error=str(exc)[:300],
            )
        finally:
            vconn.close()

        pk_ok = task.primary_key.lower() in act_cols
        if pk_ok:
            pk_idx_act = act_cols.index(task.primary_key.lower())
            act_keys_list = [row[pk_idx_act] for row in act_rows]
            duplicate_joins = len(act_keys_list) > len(set(act_keys_list))
            data_loss = bool(exp_keys - set(act_keys_list))
        else:
            duplicate_joins = False
            data_loss = True

        verified = (
            unaffected_ok
            and act_cols == exp_cols
            and act_rows == exp_rows
            and not duplicate_joins
            and not data_loss
        )
        return VerificationOutcome(
            task_id=task.task_id,
            dbt_ok=True,
            verified_output=verified,
            duplicate_joins=duplicate_joins,
            data_loss=data_loss,
            unaffected_preserved=unaffected_ok,
            row_count_actual=len(act_rows),
            row_count_expected=len(exp_rows),
            duration_ms=duration_ms,
        )
