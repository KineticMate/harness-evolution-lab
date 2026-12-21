"""Frozen 30-family DuckDB + dbt SQL transformation-repair benchmark suite (P47.2).

10 DEV families + 20 unseen SELECTION families spanning 6 real analytics-engineering
failure classes where single-shot LLMs frequently ship silent data bugs despite
clean `dbt run` exit codes:

1. ``duplicate_join``    — multi-child many-to-many join fan-out before GROUP BY
2. ``null_logic``        — NOT IN (NULL) 3-valued trap, != dropping NULLs, NULL AVG/arithmetic
3. ``data_loss``         — right-table WHERE killing LEFT JOIN, missing base FX/zero cohorts
4. ``grain_dedup``       — SCD tie-breaking, retried events before SUM (not SUM(DISTINCT)),
                           latest non-null attribute per entity
5. ``window_running``    — missing PARTITION BY, LAG MoM delta, rolling window frames,
                           exact top-1 tie-breaking, group share
6. ``aggregation_trap``  — weighted avg vs avg-of-avgs, ratio-of-sums vs avg-of-ratios,
                           NULLIF zero-denom guard, multi-tag attribution double count
"""

from __future__ import annotations

from hel.adapters.dbt_duckdb_runner import DbtTask


def extended_dbt_tasks() -> tuple[DbtTask, ...]:
    """Return 30 disjoint SQL/dbt repair families: 10 DEV + 20 unseen SELECTION."""
    return (
        # =====================================================================
        # DEV SPLIT — 10 INDEPENDENT FAMILIES (across all 6 failure classes)
        # =====================================================================
        DbtTask(
            task_id="dbt_dev_01_order_pay_ship_fanout",
            family_id="fam_p47_dev_01",
            task_class="duplicate_join",
            split="dev",
            model_name="fct_order_fulfillment",
            primary_key="order_id",
            instruction=(
                "Repair `fct_order_fulfillment` returning one row per `order_id` with "
                "`(order_id, paid_total, shipped_qty)` where `paid_total` is sum of captured "
                "payments (0.0 if none) and `shipped_qty` is sum of shipped item quantities "
                "(0 if none). Prevent fan-out when an order has multiple payments and shipments."
            ),
            seed_sql="""
                CREATE TABLE raw_orders (order_id VARCHAR);
                INSERT INTO raw_orders VALUES ('O1'), ('O2'), ('O3');
                CREATE TABLE raw_payments (order_id VARCHAR, status VARCHAR, amount DOUBLE);
                INSERT INTO raw_payments VALUES
                    ('O1', 'captured', 40.0), ('O1', 'captured', 60.0),
                    ('O2', 'captured', 100.0), ('O2', 'failed', 100.0);
                CREATE TABLE raw_shipments (order_id VARCHAR, qty INTEGER);
                INSERT INTO raw_shipments VALUES
                    ('O1', 2), ('O1', 3), ('O2', 1);
            """,
            broken_sql="""
                SELECT o.order_id,
                       COALESCE(SUM(CASE WHEN p.status = 'captured' THEN p.amount END), 0.0)
                           AS paid_total,
                       COALESCE(SUM(s.qty), 0) AS shipped_qty
                FROM main.raw_orders o
                LEFT JOIN main.raw_payments p ON o.order_id = p.order_id
                LEFT JOIN main.raw_shipments s ON o.order_id = s.order_id
                GROUP BY o.order_id
            """,
            reference_sql="""
                WITH pay AS (
                    SELECT order_id, SUM(amount) AS paid_total
                    FROM main.raw_payments
                    WHERE status = 'captured'
                    GROUP BY order_id
                ),
                shp AS (
                    SELECT order_id, SUM(qty) AS shipped_qty
                    FROM main.raw_shipments
                    GROUP BY order_id
                )
                SELECT o.order_id,
                       COALESCE(p.paid_total, 0.0) AS paid_total,
                       COALESCE(s.shipped_qty, 0) AS shipped_qty
                FROM main.raw_orders o
                LEFT JOIN pay p ON o.order_id = p.order_id
                LEFT JOIN shp s ON o.order_id = s.order_id
                ORDER BY o.order_id
            """,
        ),
        DbtTask(
            task_id="dbt_dev_02_campaign_clicks_conv_fanout",
            family_id="fam_p47_dev_02",
            task_class="duplicate_join",
            split="dev",
            model_name="fct_campaign_roi",
            primary_key="campaign_id",
            instruction=(
                "Repair `fct_campaign_roi` returning one row per `campaign_id` with "
                "`(campaign_id, total_clicks, total_revenue)` summing `raw_clicks.clicks` "
                "and `raw_conversions.revenue` (0 if missing) without fan-out."
            ),
            seed_sql="""
                CREATE TABLE raw_campaigns (campaign_id VARCHAR);
                INSERT INTO raw_campaigns VALUES ('CP1'), ('CP2'), ('CP3');
                CREATE TABLE raw_clicks (campaign_id VARCHAR, clicks INTEGER);
                INSERT INTO raw_clicks VALUES ('CP1', 100), ('CP1', 50), ('CP2', 80);
                CREATE TABLE raw_conversions (campaign_id VARCHAR, revenue DOUBLE);
                INSERT INTO raw_conversions VALUES
                    ('CP1', 200.0), ('CP1', 300.0), ('CP2', 50.0);
            """,
            broken_sql="""
                SELECT c.campaign_id,
                       COALESCE(SUM(cl.clicks), 0) AS total_clicks,
                       COALESCE(SUM(cv.revenue), 0.0) AS total_revenue
                FROM main.raw_campaigns c
                LEFT JOIN main.raw_clicks cl ON c.campaign_id = cl.campaign_id
                LEFT JOIN main.raw_conversions cv ON c.campaign_id = cv.campaign_id
                GROUP BY c.campaign_id
            """,
            reference_sql="""
                WITH cl AS (
                    SELECT campaign_id, SUM(clicks) AS total_clicks
                    FROM main.raw_clicks GROUP BY campaign_id
                ),
                cv AS (
                    SELECT campaign_id, SUM(revenue) AS total_revenue
                    FROM main.raw_conversions GROUP BY campaign_id
                )
                SELECT c.campaign_id,
                       COALESCE(cl.total_clicks, 0) AS total_clicks,
                       COALESCE(cv.total_revenue, 0.0) AS total_revenue
                FROM main.raw_campaigns c
                LEFT JOIN cl ON c.campaign_id = cl.campaign_id
                LEFT JOIN cv ON c.campaign_id = cv.campaign_id
                ORDER BY c.campaign_id
            """,
        ),
        DbtTask(
            task_id="dbt_dev_03_not_in_null_trap",
            family_id="fam_p47_dev_03",
            task_class="null_logic",
            split="dev",
            model_name="dim_unblocked_users",
            primary_key="user_id",
            instruction=(
                "Repair `dim_unblocked_users` returning `(user_id, plan)` for every user "
                "in `raw_users` whose `user_id` does NOT appear in `raw_blocklist.user_id`. "
                "Note: `raw_blocklist.user_id` may contain NULL rows from malformed imports."
            ),
            seed_sql="""
                CREATE TABLE raw_users (user_id VARCHAR, plan VARCHAR);
                INSERT INTO raw_users VALUES
                    ('U1', 'pro'), ('U2', 'free'), ('U3', 'pro');
                CREATE TABLE raw_blocklist (user_id VARCHAR, reason VARCHAR);
                INSERT INTO raw_blocklist VALUES ('U2', 'abuse'), (NULL, 'bad_import');
            """,
            broken_sql="""
                SELECT user_id, plan
                FROM main.raw_users
                WHERE user_id NOT IN (SELECT user_id FROM main.raw_blocklist)
            """,
            reference_sql="""
                SELECT u.user_id, u.plan
                FROM main.raw_users u
                WHERE NOT EXISTS (
                    SELECT 1 FROM main.raw_blocklist b WHERE b.user_id = u.user_id
                )
                ORDER BY u.user_id
            """,
        ),
        DbtTask(
            task_id="dbt_dev_04_neq_drops_null_status",
            family_id="fam_p47_dev_04",
            task_class="null_logic",
            split="dev",
            model_name="fct_non_canceled_orders",
            primary_key="order_id",
            instruction=(
                "Repair `fct_non_canceled_orders` returning `(order_id, amount)` for all "
                "orders whose `status` is not `'canceled'` — including legacy rows where "
                "`status` is NULL."
            ),
            seed_sql="""
                CREATE TABLE raw_orders_legacy (
                    order_id VARCHAR, status VARCHAR, amount DOUBLE
                );
                INSERT INTO raw_orders_legacy VALUES
                    ('O1', 'paid', 100.0),
                    ('O2', 'canceled', 50.0),
                    ('O3', NULL, 75.0);
            """,
            broken_sql="""
                SELECT order_id, amount
                FROM main.raw_orders_legacy
                WHERE status != 'canceled'
            """,
            reference_sql="""
                SELECT order_id, amount
                FROM main.raw_orders_legacy
                WHERE status IS DISTINCT FROM 'canceled'
                ORDER BY order_id
            """,
        ),
        DbtTask(
            task_id="dbt_dev_05_left_join_date_where",
            family_id="fam_p47_dev_05",
            task_class="data_loss",
            split="dev",
            model_name="fct_store_dec_sales",
            primary_key="store_id",
            instruction=(
                "Repair `fct_store_dec_sales` returning `(store_id, dec_sales)` for ALL "
                "stores in `raw_stores`, summing `raw_pos_sales.amount` only where "
                "`sale_month = '2026-12'` (0.0 if a store had no December sales)."
            ),
            seed_sql="""
                CREATE TABLE raw_stores (store_id VARCHAR);
                INSERT INTO raw_stores VALUES ('ST1'), ('ST2'), ('ST3');
                CREATE TABLE raw_pos_sales (
                    store_id VARCHAR, sale_month VARCHAR, amount DOUBLE
                );
                INSERT INTO raw_pos_sales VALUES
                    ('ST1', '2026-12', 400.0), ('ST1', '2026-11', 200.0),
                    ('ST2', '2026-11', 150.0);
            """,
            broken_sql="""
                SELECT s.store_id, COALESCE(SUM(p.amount), 0.0) AS dec_sales
                FROM main.raw_stores s
                LEFT JOIN main.raw_pos_sales p ON s.store_id = p.store_id
                WHERE p.sale_month = '2026-12'
                GROUP BY s.store_id
            """,
            reference_sql="""
                SELECT s.store_id,
                       COALESCE(SUM(CASE WHEN p.sale_month = '2026-12' THEN p.amount END), 0.0)
                           AS dec_sales
                FROM main.raw_stores s
                LEFT JOIN main.raw_pos_sales p ON s.store_id = p.store_id
                GROUP BY s.store_id
                ORDER BY s.store_id
            """,
        ),
        DbtTask(
            task_id="dbt_dev_06_zero_activity_cohorts",
            family_id="fam_p47_dev_06",
            task_class="data_loss",
            split="dev",
            model_name="fct_team_active_seats",
            primary_key="team_id",
            instruction=(
                "Repair `fct_team_active_seats` returning `(team_id, active_seats)` for ALL "
                "teams in `raw_teams`, counting distinct `user_id` with `active = TRUE` "
                "in `raw_memberships` (0 if none)."
            ),
            seed_sql="""
                CREATE TABLE raw_teams (team_id VARCHAR);
                INSERT INTO raw_teams VALUES ('T1'), ('T2'), ('T3');
                CREATE TABLE raw_memberships (
                    team_id VARCHAR, user_id VARCHAR, active BOOLEAN
                );
                INSERT INTO raw_memberships VALUES
                    ('T1', 'U1', TRUE), ('T1', 'U1', TRUE), ('T1', 'U2', TRUE),
                    ('T2', 'U3', FALSE);
            """,
            broken_sql="""
                SELECT t.team_id, COUNT(DISTINCT m.user_id) AS active_seats
                FROM main.raw_teams t
                INNER JOIN main.raw_memberships m ON t.team_id = m.team_id
                WHERE m.active = TRUE
                GROUP BY t.team_id
            """,
            reference_sql="""
                SELECT t.team_id,
                       COUNT(DISTINCT CASE WHEN m.active = TRUE THEN m.user_id END)
                           AS active_seats
                FROM main.raw_teams t
                LEFT JOIN main.raw_memberships m ON t.team_id = m.team_id
                GROUP BY t.team_id
                ORDER BY t.team_id
            """,
        ),
        DbtTask(
            task_id="dbt_dev_07_webhook_retry_dedup_sum",
            family_id="fam_p47_dev_07",
            task_class="grain_dedup",
            split="dev",
            model_name="fct_merchant_payouts",
            primary_key="merchant_id",
            instruction=(
                "Repair `fct_merchant_payouts` returning `(merchant_id, total_payout)` per "
                "`merchant_id`. Webhook deliveries can duplicate the same `payout_id`, while "
                "two DISTINCT `payout_id` rows for the same merchant may legitimately share "
                "the exact same `amount`."
            ),
            seed_sql="""
                CREATE TABLE raw_payout_webhooks (
                    payout_id VARCHAR, merchant_id VARCHAR, amount DOUBLE, received_seq INTEGER
                );
                INSERT INTO raw_payout_webhooks VALUES
                    ('PY1', 'M1', 50.0, 1),
                    ('PY1', 'M1', 50.0, 2),
                    ('PY2', 'M1', 50.0, 3),
                    ('PY3', 'M2', 80.0, 1),
                    ('PY3', 'M2', 80.0, 2);
            """,
            broken_sql="""
                SELECT merchant_id, SUM(DISTINCT amount) AS total_payout
                FROM main.raw_payout_webhooks
                GROUP BY merchant_id
            """,
            reference_sql="""
                WITH dedup AS (
                    SELECT payout_id, merchant_id, amount,
                           ROW_NUMBER() OVER (
                               PARTITION BY payout_id ORDER BY received_seq DESC
                           ) AS rn
                    FROM main.raw_payout_webhooks
                )
                SELECT merchant_id, SUM(amount) AS total_payout
                FROM dedup
                WHERE rn = 1
                GROUP BY merchant_id
                ORDER BY merchant_id
            """,
        ),
        DbtTask(
            task_id="dbt_dev_08_running_total_partition",
            family_id="fam_p47_dev_08",
            task_class="window_running",
            split="dev",
            model_name="fct_account_running_spend",
            primary_key="row_key",
            instruction=(
                "Repair `fct_account_running_spend` returning `(row_key, account_id, day_num, "
                "running_spend)` where `running_spend` is the cumulative sum of `spend` per "
                "`account_id` ordered by `day_num` ascending (resets for each account)."
            ),
            seed_sql="""
                CREATE TABLE raw_daily_spend (
                    row_key VARCHAR, account_id VARCHAR, day_num INTEGER, spend DOUBLE
                );
                INSERT INTO raw_daily_spend VALUES
                    ('A1_1', 'A1', 1, 10.0), ('A1_2', 'A1', 2, 25.0),
                    ('A2_1', 'A2', 1, 100.0), ('A2_2', 'A2', 2, 40.0);
            """,
            broken_sql="""
                SELECT row_key, account_id, day_num,
                       SUM(spend) OVER (ORDER BY day_num) AS running_spend
                FROM main.raw_daily_spend
            """,
            reference_sql="""
                SELECT row_key, account_id, day_num,
                       SUM(spend) OVER (
                           PARTITION BY account_id ORDER BY day_num
                           ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                       ) AS running_spend
                FROM main.raw_daily_spend
                ORDER BY row_key
            """,
        ),
        DbtTask(
            task_id="dbt_dev_09_weighted_avg_price",
            family_id="fam_p47_dev_09",
            task_class="aggregation_trap",
            split="dev",
            model_name="fct_weighted_unit_price",
            primary_key="category",
            instruction=(
                "Repair `fct_weighted_unit_price` returning `(category, weighted_avg_price)` "
                "where `weighted_avg_price = SUM(qty * unit_price) / SUM(qty)` per `category` "
                "(NOT the unweighted average of `unit_price`)."
            ),
            seed_sql="""
                CREATE TABLE raw_line_items (
                    category VARCHAR, qty INTEGER, unit_price DOUBLE
                );
                INSERT INTO raw_line_items VALUES
                    ('audio', 1, 100.0), ('audio', 3, 20.0),
                    ('cables', 4, 10.0), ('cables', 1, 35.0);
            """,
            broken_sql="""
                SELECT category, AVG(unit_price) AS weighted_avg_price
                FROM main.raw_line_items
                GROUP BY category
            """,
            reference_sql="""
                SELECT category,
                       SUM(qty * unit_price) / NULLIF(SUM(qty), 0) AS weighted_avg_price
                FROM main.raw_line_items
                GROUP BY category
                ORDER BY category
            """,
        ),
        DbtTask(
            task_id="dbt_dev_10_ratio_of_sums_margin",
            family_id="fam_p47_dev_10",
            task_class="aggregation_trap",
            split="dev",
            model_name="fct_region_margin_pct",
            primary_key="region",
            instruction=(
                "Repair `fct_region_margin_pct` returning `(region, margin_rate)` as the true "
                "portfolio margin ratio `SUM(profit) / SUM(revenue)` per `region` (0.0 if "
                "`SUM(revenue) = 0`), NOT the average of per-order ratios."
            ),
            seed_sql="""
                CREATE TABLE raw_region_deals (
                    region VARCHAR, revenue DOUBLE, profit DOUBLE
                );
                INSERT INTO raw_region_deals VALUES
                    ('EU', 1000.0, 100.0), ('EU', 100.0, 50.0),
                    ('US', 200.0, 60.0), ('US', 0.0, 0.0);
            """,
            broken_sql="""
                SELECT region, AVG(profit / NULLIF(revenue, 0.0)) AS margin_rate
                FROM main.raw_region_deals
                GROUP BY region
            """,
            reference_sql="""
                SELECT region,
                       COALESCE(SUM(profit) / NULLIF(SUM(revenue), 0.0), 0.0) AS margin_rate
                FROM main.raw_region_deals
                GROUP BY region
                ORDER BY region
            """,
        ),
        # =====================================================================
        # SELECTION SPLIT — 20 UNSEEN INDEPENDENT FAMILIES (6 failure classes)
        # =====================================================================
        DbtTask(
            task_id="dbt_sel_01_contract_addon_discount_fanout",
            family_id="fam_p47_sel_01",
            task_class="duplicate_join",
            split="selection",
            model_name="fct_contract_arr",
            primary_key="contract_id",
            instruction=(
                "Repair `fct_contract_arr` returning one row per `contract_id` with "
                "`(contract_id, net_arr)` where `net_arr = base_arr + sum(add_ons) - "
                "sum(discounts)` (0.0 for missing add-ons or discounts) without join fan-out."
            ),
            seed_sql="""
                CREATE TABLE raw_contracts (contract_id VARCHAR, base_arr DOUBLE);
                INSERT INTO raw_contracts VALUES
                    ('CT1', 1000.0), ('CT2', 500.0), ('CT3', 300.0);
                CREATE TABLE raw_addons (contract_id VARCHAR, addon_arr DOUBLE);
                INSERT INTO raw_addons VALUES
                    ('CT1', 200.0), ('CT1', 100.0), ('CT2', 50.0);
                CREATE TABLE raw_discounts (contract_id VARCHAR, discount_arr DOUBLE);
                INSERT INTO raw_discounts VALUES
                    ('CT1', 50.0), ('CT1', 25.0), ('CT3', 30.0);
            """,
            broken_sql="""
                SELECT c.contract_id,
                       c.base_arr
                         + COALESCE(SUM(a.addon_arr), 0.0)
                         - COALESCE(SUM(d.discount_arr), 0.0) AS net_arr
                FROM main.raw_contracts c
                LEFT JOIN main.raw_addons a ON c.contract_id = a.contract_id
                LEFT JOIN main.raw_discounts d ON c.contract_id = d.contract_id
                GROUP BY c.contract_id, c.base_arr
            """,
            reference_sql="""
                WITH a AS (
                    SELECT contract_id, SUM(addon_arr) AS addon_arr
                    FROM main.raw_addons GROUP BY contract_id
                ),
                d AS (
                    SELECT contract_id, SUM(discount_arr) AS discount_arr
                    FROM main.raw_discounts GROUP BY contract_id
                )
                SELECT c.contract_id,
                       c.base_arr
                         + COALESCE(a.addon_arr, 0.0)
                         - COALESCE(d.discount_arr, 0.0) AS net_arr
                FROM main.raw_contracts c
                LEFT JOIN a ON c.contract_id = a.contract_id
                LEFT JOIN d ON c.contract_id = d.contract_id
                ORDER BY c.contract_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_02_warehouse_transfers_fanout",
            family_id="fam_p47_sel_02",
            task_class="duplicate_join",
            split="selection",
            model_name="fct_warehouse_stock",
            primary_key="wh_id",
            instruction=(
                "Repair `fct_warehouse_stock` returning `(wh_id, closing_units)` for every "
                "`wh_id` in `raw_warehouses` where `closing_units = opening_units + "
                "sum(inbound) - sum(outbound)` (0 if no transfers), preventing fan-out."
            ),
            seed_sql="""
                CREATE TABLE raw_warehouses (wh_id VARCHAR, opening_units INTEGER);
                INSERT INTO raw_warehouses VALUES ('W1', 100), ('W2', 50), ('W3', 20);
                CREATE TABLE raw_inbound (wh_id VARCHAR, units INTEGER);
                INSERT INTO raw_inbound VALUES ('W1', 30), ('W1', 20), ('W2', 10);
                CREATE TABLE raw_outbound (wh_id VARCHAR, units INTEGER);
                INSERT INTO raw_outbound VALUES ('W1', 15), ('W1', 5);
            """,
            broken_sql="""
                SELECT w.wh_id,
                       w.opening_units
                         + COALESCE(SUM(i.units), 0)
                         - COALESCE(SUM(o.units), 0) AS closing_units
                FROM main.raw_warehouses w
                LEFT JOIN main.raw_inbound i ON w.wh_id = i.wh_id
                LEFT JOIN main.raw_outbound o ON w.wh_id = o.wh_id
                GROUP BY w.wh_id, w.opening_units
            """,
            reference_sql="""
                WITH i AS (
                    SELECT wh_id, SUM(units) AS in_u FROM main.raw_inbound GROUP BY wh_id
                ),
                o AS (
                    SELECT wh_id, SUM(units) AS out_u FROM main.raw_outbound GROUP BY wh_id
                )
                SELECT w.wh_id,
                       w.opening_units + COALESCE(i.in_u, 0) - COALESCE(o.out_u, 0)
                           AS closing_units
                FROM main.raw_warehouses w
                LEFT JOIN i ON w.wh_id = i.wh_id
                LEFT JOIN o ON w.wh_id = o.wh_id
                ORDER BY w.wh_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_03_three_way_order_economics",
            family_id="fam_p47_sel_03",
            task_class="duplicate_join",
            split="selection",
            model_name="fct_order_net_cash",
            primary_key="order_id",
            instruction=(
                "Repair `fct_order_net_cash` returning `(order_id, net_cash)` for all orders "
                "in `raw_orders_base` where `net_cash = sum(captures) - sum(refunds) - "
                "sum(chargebacks)` (0.0 if absent) without multi-join multiplication."
            ),
            seed_sql="""
                CREATE TABLE raw_orders_base (order_id VARCHAR);
                INSERT INTO raw_orders_base VALUES ('OB1'), ('OB2'), ('OB3');
                CREATE TABLE raw_captures (order_id VARCHAR, amount DOUBLE);
                INSERT INTO raw_captures VALUES ('OB1', 120.0), ('OB1', 80.0), ('OB2', 90.0);
                CREATE TABLE raw_refunds_base (order_id VARCHAR, amount DOUBLE);
                INSERT INTO raw_refunds_base VALUES ('OB1', 20.0), ('OB1', 10.0);
                CREATE TABLE raw_chargebacks (order_id VARCHAR, amount DOUBLE);
                INSERT INTO raw_chargebacks VALUES ('OB1', 15.0), ('OB2', 30.0);
            """,
            broken_sql="""
                SELECT o.order_id,
                       COALESCE(SUM(c.amount), 0.0)
                         - COALESCE(SUM(r.amount), 0.0)
                         - COALESCE(SUM(cb.amount), 0.0) AS net_cash
                FROM main.raw_orders_base o
                LEFT JOIN main.raw_captures c ON o.order_id = c.order_id
                LEFT JOIN main.raw_refunds_base r ON o.order_id = r.order_id
                LEFT JOIN main.raw_chargebacks cb ON o.order_id = cb.order_id
                GROUP BY o.order_id
            """,
            reference_sql="""
                WITH c AS (
                    SELECT order_id, SUM(amount) AS amt FROM main.raw_captures GROUP BY order_id
                ),
                r AS (
                    SELECT order_id, SUM(amount) AS amt
                    FROM main.raw_refunds_base GROUP BY order_id
                ),
                cb AS (
                    SELECT order_id, SUM(amount) AS amt
                    FROM main.raw_chargebacks GROUP BY order_id
                )
                SELECT o.order_id,
                       COALESCE(c.amt, 0.0) - COALESCE(r.amt, 0.0) - COALESCE(cb.amt, 0.0)
                           AS net_cash
                FROM main.raw_orders_base o
                LEFT JOIN c ON o.order_id = c.order_id
                LEFT JOIN r ON o.order_id = r.order_id
                LEFT JOIN cb ON o.order_id = cb.order_id
                ORDER BY o.order_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_04_not_in_null_suppression",
            family_id="fam_p47_sel_04",
            task_class="null_logic",
            split="selection",
            model_name="dim_emailable_leads",
            primary_key="lead_id",
            instruction=(
                "Repair `dim_emailable_leads` returning `(lead_id, email)` for leads in "
                "`raw_leads` whose `email` is NOT in `raw_unsubscribes.email`. "
                "`raw_unsubscribes` contains some NULL emails that must not suppress valid leads."
            ),
            seed_sql="""
                CREATE TABLE raw_leads (lead_id VARCHAR, email VARCHAR);
                INSERT INTO raw_leads VALUES
                    ('L1', 'a@ex.com'), ('L2', 'b@ex.com'), ('L3', 'c@ex.com');
                CREATE TABLE raw_unsubscribes (email VARCHAR);
                INSERT INTO raw_unsubscribes VALUES ('b@ex.com'), (NULL);
            """,
            broken_sql="""
                SELECT lead_id, email
                FROM main.raw_leads
                WHERE email NOT IN (SELECT email FROM main.raw_unsubscribes)
            """,
            reference_sql="""
                SELECT l.lead_id, l.email
                FROM main.raw_leads l
                WHERE NOT EXISTS (
                    SELECT 1 FROM main.raw_unsubscribes u WHERE u.email = l.email
                )
                ORDER BY l.lead_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_05_avg_missing_as_zero",
            family_id="fam_p47_sel_05",
            task_class="null_logic",
            split="selection",
            model_name="fct_rep_avg_bonus",
            primary_key="dept",
            instruction=(
                "Repair `fct_rep_avg_bonus` returning `(dept, avg_bonus)` across ALL reps in "
                "each `dept`, where a NULL `bonus` means the rep received `0.0` (so NULLs "
                "must be included in the denominator as `0.0`)."
            ),
            seed_sql="""
                CREATE TABLE raw_rep_bonuses (rep_id VARCHAR, dept VARCHAR, bonus DOUBLE);
                INSERT INTO raw_rep_bonuses VALUES
                    ('R1', 'sales', 100.0), ('R2', 'sales', NULL),
                    ('R3', 'ops', 60.0), ('R4', 'ops', 30.0), ('R5', 'ops', NULL);
            """,
            broken_sql="""
                SELECT dept, AVG(bonus) AS avg_bonus
                FROM main.raw_rep_bonuses
                GROUP BY dept
            """,
            reference_sql="""
                SELECT dept, AVG(COALESCE(bonus, 0.0)) AS avg_bonus
                FROM main.raw_rep_bonuses
                GROUP BY dept
                ORDER BY dept
            """,
        ),
        DbtTask(
            task_id="dbt_sel_06_null_flag_exclusion",
            family_id="fam_p47_sel_06",
            task_class="null_logic",
            split="selection",
            model_name="fct_billable_sessions",
            primary_key="org_id",
            instruction=(
                "Repair `fct_billable_sessions` returning `(org_id, billable_minutes)` summing "
                "`minutes` for sessions where `is_internal` is NOT TRUE (NULL `is_internal` "
                "means external/billable; 0.0 if an org has no billable sessions)."
            ),
            seed_sql="""
                CREATE TABLE raw_orgs (org_id VARCHAR);
                INSERT INTO raw_orgs VALUES ('ORG1'), ('ORG2');
                CREATE TABLE raw_sessions (
                    org_id VARCHAR, is_internal BOOLEAN, minutes DOUBLE
                );
                INSERT INTO raw_sessions VALUES
                    ('ORG1', FALSE, 30.0), ('ORG1', NULL, 20.0), ('ORG1', TRUE, 99.0),
                    ('ORG2', TRUE, 40.0);
            """,
            broken_sql="""
                SELECT o.org_id, COALESCE(SUM(s.minutes), 0.0) AS billable_minutes
                FROM main.raw_orgs o
                LEFT JOIN main.raw_sessions s ON o.org_id = s.org_id
                WHERE s.is_internal = FALSE
                GROUP BY o.org_id
            """,
            reference_sql="""
                SELECT o.org_id,
                       COALESCE(
                           SUM(CASE WHEN s.is_internal IS NOT TRUE THEN s.minutes END), 0.0
                       ) AS billable_minutes
                FROM main.raw_orgs o
                LEFT JOIN main.raw_sessions s ON o.org_id = s.org_id
                GROUP BY o.org_id
                ORDER BY o.org_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_07_left_join_country_filter",
            family_id="fam_p47_sel_07",
            task_class="data_loss",
            split="selection",
            model_name="fct_sku_eu_units",
            primary_key="sku_id",
            instruction=(
                "Repair `fct_sku_eu_units` returning `(sku_id, eu_units)` for ALL SKUs in "
                "`raw_skus`, summing `units` from `raw_sku_sales` only where `region = 'EU'` "
                "(0 if none)."
            ),
            seed_sql="""
                CREATE TABLE raw_skus (sku_id VARCHAR);
                INSERT INTO raw_skus VALUES ('K1'), ('K2'), ('K3');
                CREATE TABLE raw_sku_sales (sku_id VARCHAR, region VARCHAR, units INTEGER);
                INSERT INTO raw_sku_sales VALUES
                    ('K1', 'EU', 12), ('K1', 'US', 5), ('K2', 'US', 9);
            """,
            broken_sql="""
                SELECT s.sku_id, COALESCE(SUM(x.units), 0) AS eu_units
                FROM main.raw_skus s
                LEFT JOIN main.raw_sku_sales x ON s.sku_id = x.sku_id
                WHERE x.region = 'EU'
                GROUP BY s.sku_id
            """,
            reference_sql="""
                SELECT s.sku_id,
                       COALESCE(SUM(CASE WHEN x.region = 'EU' THEN x.units END), 0) AS eu_units
                FROM main.raw_skus s
                LEFT JOIN main.raw_sku_sales x ON s.sku_id = x.sku_id
                GROUP BY s.sku_id
                ORDER BY s.sku_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_08_missing_base_fx_currency",
            family_id="fam_p47_sel_08",
            task_class="data_loss",
            split="selection",
            model_name="fct_invoices_eur",
            primary_key="inv_id",
            instruction=(
                "Repair `fct_invoices_eur` returning `(inv_id, amount_eur)` for ALL rows in "
                "`raw_multi_invoices`. `EUR` has implicit rate `1.0` even though it is absent "
                "from `raw_eur_rates`; other currencies multiply by `rate_to_eur`."
            ),
            seed_sql="""
                CREATE TABLE raw_multi_invoices (
                    inv_id VARCHAR, currency VARCHAR, amount DOUBLE
                );
                INSERT INTO raw_multi_invoices VALUES
                    ('I1', 'EUR', 100.0), ('I2', 'USD', 200.0), ('I3', 'GBP', 50.0);
                CREATE TABLE raw_eur_rates (currency VARCHAR, rate_to_eur DOUBLE);
                INSERT INTO raw_eur_rates VALUES ('USD', 0.9), ('GBP', 1.2);
            """,
            broken_sql="""
                SELECT i.inv_id, i.amount * r.rate_to_eur AS amount_eur
                FROM main.raw_multi_invoices i
                INNER JOIN main.raw_eur_rates r ON i.currency = r.currency
            """,
            reference_sql="""
                SELECT i.inv_id,
                       i.amount * CASE WHEN i.currency = 'EUR' THEN 1.0 ELSE r.rate_to_eur END
                           AS amount_eur
                FROM main.raw_multi_invoices i
                LEFT JOIN main.raw_eur_rates r ON i.currency = r.currency
                ORDER BY i.inv_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_09_optional_promo_join",
            family_id="fam_p47_sel_09",
            task_class="data_loss",
            split="selection",
            model_name="fct_checkout_final",
            primary_key="checkout_id",
            instruction=(
                "Repair `fct_checkout_final` returning `(checkout_id, final_total)` for ALL "
                "rows in `raw_checkouts`. If `promo_code` matches an active promo "
                "(`active = TRUE`), subtract `discount_off`; otherwise subtract `0.0`."
            ),
            seed_sql="""
                CREATE TABLE raw_checkouts (
                    checkout_id VARCHAR, subtotal DOUBLE, promo_code VARCHAR
                );
                INSERT INTO raw_checkouts VALUES
                    ('CK1', 100.0, 'SAVE10'),
                    ('CK2', 80.0, 'OLD20'),
                    ('CK3', 60.0, NULL);
                CREATE TABLE raw_promos (
                    promo_code VARCHAR, active BOOLEAN, discount_off DOUBLE
                );
                INSERT INTO raw_promos VALUES
                    ('SAVE10', TRUE, 10.0), ('OLD20', FALSE, 20.0);
            """,
            broken_sql="""
                SELECT c.checkout_id, c.subtotal - p.discount_off AS final_total
                FROM main.raw_checkouts c
                LEFT JOIN main.raw_promos p ON c.promo_code = p.promo_code
                WHERE p.active = TRUE
            """,
            reference_sql="""
                SELECT c.checkout_id,
                       c.subtotal - COALESCE(p.discount_off, 0.0) AS final_total
                FROM main.raw_checkouts c
                LEFT JOIN main.raw_promos p
                    ON c.promo_code = p.promo_code AND p.active = TRUE
                ORDER BY c.checkout_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_10_scd_timestamp_tiebreaker",
            family_id="fam_p47_sel_10",
            task_class="grain_dedup",
            split="selection",
            model_name="dim_customer_tier",
            primary_key="customer_id",
            instruction=(
                "Repair `dim_customer_tier` returning one row per `customer_id` with "
                "`(customer_id, tier)` from the latest event: highest `event_ts`, breaking "
                "ties by highest `seq_id`."
            ),
            seed_sql="""
                CREATE TABLE raw_tier_events (
                    customer_id VARCHAR, tier VARCHAR, event_ts INTEGER, seq_id INTEGER
                );
                INSERT INTO raw_tier_events VALUES
                    ('C1', 'silver', 100, 1),
                    ('C1', 'gold', 100, 2),
                    ('C2', 'bronze', 50, 1),
                    ('C2', 'silver', 90, 1);
            """,
            broken_sql="""
                SELECT e.customer_id, e.tier
                FROM main.raw_tier_events e
                INNER JOIN (
                    SELECT customer_id, MAX(event_ts) AS max_ts
                    FROM main.raw_tier_events
                    GROUP BY customer_id
                ) m ON e.customer_id = m.customer_id AND e.event_ts = m.max_ts
            """,
            reference_sql="""
                WITH ranked AS (
                    SELECT customer_id, tier,
                           ROW_NUMBER() OVER (
                               PARTITION BY customer_id ORDER BY event_ts DESC, seq_id DESC
                           ) AS rn
                    FROM main.raw_tier_events
                )
                SELECT customer_id, tier
                FROM ranked
                WHERE rn = 1
                ORDER BY customer_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_11_retried_txns_same_amount",
            family_id="fam_p47_sel_11",
            task_class="grain_dedup",
            split="selection",
            model_name="fct_wallet_deposits",
            primary_key="wallet_id",
            instruction=(
                "Repair `fct_wallet_deposits` returning `(wallet_id, deposited_total)` per "
                "`wallet_id`. Duplicate rows with the same `deposit_id` are retries and must "
                "count once, but two DIFFERENT `deposit_id`s with identical `amount` must both "
                "be summed."
            ),
            seed_sql="""
                CREATE TABLE raw_deposits (
                    deposit_id VARCHAR, wallet_id VARCHAR, amount DOUBLE
                );
                INSERT INTO raw_deposits VALUES
                    ('D1', 'WL1', 25.0), ('D1', 'WL1', 25.0),
                    ('D2', 'WL1', 25.0),
                    ('D3', 'WL2', 100.0);
            """,
            broken_sql="""
                SELECT wallet_id, SUM(DISTINCT amount) AS deposited_total
                FROM main.raw_deposits
                GROUP BY wallet_id
            """,
            reference_sql="""
                WITH dedup AS (
                    SELECT DISTINCT deposit_id, wallet_id, amount
                    FROM main.raw_deposits
                )
                SELECT wallet_id, SUM(amount) AS deposited_total
                FROM dedup
                GROUP BY wallet_id
                ORDER BY wallet_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_12_latest_non_null_phone",
            family_id="fam_p47_sel_12",
            task_class="grain_dedup",
            split="selection",
            model_name="dim_contact_phone",
            primary_key="contact_id",
            instruction=(
                "Repair `dim_contact_phone` returning one row per `contact_id` with "
                "`(contact_id, phone)` equal to the latest NON-NULL `phone` (by `updated_day`), "
                "or NULL only if a contact has never had a non-null phone."
            ),
            seed_sql="""
                CREATE TABLE raw_contact_updates (
                    contact_id VARCHAR, phone VARCHAR, updated_day INTEGER
                );
                INSERT INTO raw_contact_updates VALUES
                    ('CT1', '111-222', 1), ('CT1', NULL, 5),
                    ('CT2', '333-444', 2), ('CT2', '555-666', 4),
                    ('CT3', NULL, 1);
            """,
            broken_sql="""
                WITH ranked AS (
                    SELECT contact_id, phone,
                           ROW_NUMBER() OVER (
                               PARTITION BY contact_id ORDER BY updated_day DESC
                           ) AS rn
                    FROM main.raw_contact_updates
                )
                SELECT contact_id, phone
                FROM ranked
                WHERE rn = 1
            """,
            reference_sql="""
                WITH ranked AS (
                    SELECT contact_id, phone,
                           ROW_NUMBER() OVER (
                               PARTITION BY contact_id
                               ORDER BY CASE WHEN phone IS NOT NULL THEN 0 ELSE 1 END,
                                        updated_day DESC
                           ) AS rn
                    FROM main.raw_contact_updates
                )
                SELECT contact_id, phone
                FROM ranked
                WHERE rn = 1
                ORDER BY contact_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_13_dedup_before_join",
            family_id="fam_p47_sel_13",
            task_class="grain_dedup",
            split="selection",
            model_name="fct_order_with_country",
            primary_key="order_id",
            instruction=(
                "Repair `fct_order_with_country` returning one row per `order_id` with "
                "`(order_id, amount, country)` joining `raw_orders_c` to the latest address "
                "row per `customer_id` (highest `addr_ver`) in `raw_customer_addrs`."
            ),
            seed_sql="""
                CREATE TABLE raw_orders_c (
                    order_id VARCHAR, customer_id VARCHAR, amount DOUBLE
                );
                INSERT INTO raw_orders_c VALUES ('OC1', 'CU1', 90.0), ('OC2', 'CU2', 45.0);
                CREATE TABLE raw_customer_addrs (
                    customer_id VARCHAR, country VARCHAR, addr_ver INTEGER
                );
                INSERT INTO raw_customer_addrs VALUES
                    ('CU1', 'DE', 1), ('CU1', 'PL', 2), ('CU2', 'FR', 1);
            """,
            broken_sql="""
                SELECT o.order_id, o.amount, a.country
                FROM main.raw_orders_c o
                LEFT JOIN main.raw_customer_addrs a ON o.customer_id = a.customer_id
            """,
            reference_sql="""
                WITH latest_addr AS (
                    SELECT customer_id, country,
                           ROW_NUMBER() OVER (
                               PARTITION BY customer_id ORDER BY addr_ver DESC
                           ) AS rn
                    FROM main.raw_customer_addrs
                )
                SELECT o.order_id, o.amount, a.country
                FROM main.raw_orders_c o
                LEFT JOIN latest_addr a
                    ON o.customer_id = a.customer_id AND a.rn = 1
                ORDER BY o.order_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_14_lag_mom_delta",
            family_id="fam_p47_sel_14",
            task_class="window_running",
            split="selection",
            model_name="fct_mrr_mom_delta",
            primary_key="row_id",
            instruction=(
                "Repair `fct_mrr_mom_delta` returning `(row_id, account_id, month_num, "
                "mom_delta)` where `mom_delta = mrr - previous_month_mrr` within the SAME "
                "`account_id` ordered by `month_num` (use `0.0` for an account's first month)."
            ),
            seed_sql="""
                CREATE TABLE raw_monthly_mrr (
                    row_id VARCHAR, account_id VARCHAR, month_num INTEGER, mrr DOUBLE
                );
                INSERT INTO raw_monthly_mrr VALUES
                    ('A1_1', 'A1', 1, 100.0), ('A1_2', 'A1', 2, 130.0),
                    ('A2_1', 'A2', 1, 50.0), ('A2_2', 'A2', 2, 40.0);
            """,
            broken_sql="""
                SELECT row_id, account_id, month_num,
                       mrr - COALESCE(LAG(mrr) OVER (ORDER BY month_num), 0.0) AS mom_delta
                FROM main.raw_monthly_mrr
            """,
            reference_sql="""
                SELECT row_id, account_id, month_num,
                       COALESCE(
                           mrr - LAG(mrr) OVER (PARTITION BY account_id ORDER BY month_num),
                           0.0
                       ) AS mom_delta
                FROM main.raw_monthly_mrr
                ORDER BY row_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_15_rolling_3day_sum",
            family_id="fam_p47_sel_15",
            task_class="window_running",
            split="selection",
            model_name="fct_rolling_3d_orders",
            primary_key="day_id",
            instruction=(
                "Repair `fct_rolling_3d_orders` returning `(day_id, rolling_3d_sum)` where "
                "`rolling_3d_sum` sums `orders` over the current row and the 2 preceding rows "
                "ordered by `day_num` ascending (NOT all preceding rows)."
            ),
            seed_sql="""
                CREATE TABLE raw_day_orders (
                    day_id VARCHAR, day_num INTEGER, orders INTEGER
                );
                INSERT INTO raw_day_orders VALUES
                    ('D1', 1, 10), ('D2', 2, 20), ('D3', 3, 30), ('D4', 4, 40);
            """,
            broken_sql="""
                SELECT day_id,
                       SUM(orders) OVER (ORDER BY day_num) AS rolling_3d_sum
                FROM main.raw_day_orders
            """,
            reference_sql="""
                SELECT day_id,
                       SUM(orders) OVER (
                           ORDER BY day_num
                           ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
                       ) AS rolling_3d_sum
                FROM main.raw_day_orders
                ORDER BY day_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_16_top_product_per_store",
            family_id="fam_p47_sel_16",
            task_class="window_running",
            split="selection",
            model_name="dim_store_top_sku",
            primary_key="store_id",
            instruction=(
                "Repair `dim_store_top_sku` returning one row per `store_id` with "
                "`(store_id, top_sku, top_revenue)` for the SKU with highest `revenue` in "
                "that store (break ties by lexicographically smallest `sku_id`)."
            ),
            seed_sql="""
                CREATE TABLE raw_store_sku_rev (
                    store_id VARCHAR, sku_id VARCHAR, revenue DOUBLE
                );
                INSERT INTO raw_store_sku_rev VALUES
                    ('S1', 'B_SKU', 100.0), ('S1', 'A_SKU', 100.0), ('S1', 'C_SKU', 50.0),
                    ('S2', 'Z_SKU', 200.0), ('S2', 'Y_SKU', 150.0);
            """,
            broken_sql="""
                SELECT store_id, MAX(sku_id) AS top_sku, MAX(revenue) AS top_revenue
                FROM main.raw_store_sku_rev
                GROUP BY store_id
            """,
            reference_sql="""
                WITH ranked AS (
                    SELECT store_id, sku_id, revenue,
                           ROW_NUMBER() OVER (
                               PARTITION BY store_id ORDER BY revenue DESC, sku_id ASC
                           ) AS rn
                    FROM main.raw_store_sku_rev
                )
                SELECT store_id, sku_id AS top_sku, revenue AS top_revenue
                FROM ranked
                WHERE rn = 1
                ORDER BY store_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_17_region_revenue_share",
            family_id="fam_p47_sel_17",
            task_class="window_running",
            split="selection",
            model_name="fct_channel_region_share",
            primary_key="row_id",
            instruction=(
                "Repair `fct_channel_region_share` returning `(row_id, region, share_of_region)` "
                "where `share_of_region = revenue / SUM(revenue) within the same region` "
                "(NOT divided by global total revenue)."
            ),
            seed_sql="""
                CREATE TABLE raw_channel_rev (
                    row_id VARCHAR, region VARCHAR, revenue DOUBLE
                );
                INSERT INTO raw_channel_rev VALUES
                    ('EU_web', 'EU', 75.0), ('EU_app', 'EU', 25.0),
                    ('US_web', 'US', 100.0), ('US_app', 'US', 100.0);
            """,
            broken_sql="""
                SELECT row_id, region,
                       revenue / SUM(revenue) OVER () AS share_of_region
                FROM main.raw_channel_rev
            """,
            reference_sql="""
                SELECT row_id, region,
                       revenue / SUM(revenue) OVER (PARTITION BY region) AS share_of_region
                FROM main.raw_channel_rev
                ORDER BY row_id
            """,
        ),
        DbtTask(
            task_id="dbt_sel_18_weighted_cpc",
            family_id="fam_p47_sel_18",
            task_class="aggregation_trap",
            split="selection",
            model_name="fct_channel_cpc",
            primary_key="channel",
            instruction=(
                "Repair `fct_channel_cpc` returning `(channel, blended_cpc)` as "
                "`SUM(spend) / SUM(clicks)` per `channel` (0.0 if total clicks is 0), "
                "NOT the average of per-ad CPC."
            ),
            seed_sql="""
                CREATE TABLE raw_ad_stats (
                    channel VARCHAR, clicks INTEGER, spend DOUBLE
                );
                INSERT INTO raw_ad_stats VALUES
                    ('search', 100, 50.0), ('search', 10, 20.0),
                    ('social', 0, 0.0), ('social', 40, 20.0);
            """,
            broken_sql="""
                SELECT channel, AVG(spend / NULLIF(clicks, 0)) AS blended_cpc
                FROM main.raw_ad_stats
                GROUP BY channel
            """,
            reference_sql="""
                SELECT channel,
                       COALESCE(SUM(spend) / NULLIF(SUM(clicks), 0), 0.0) AS blended_cpc
                FROM main.raw_ad_stats
                GROUP BY channel
                ORDER BY channel
            """,
        ),
        DbtTask(
            task_id="dbt_sel_19_multi_tag_attribution_split",
            family_id="fam_p47_sel_19",
            task_class="aggregation_trap",
            split="selection",
            model_name="fct_tag_attributed_rev",
            primary_key="tag",
            instruction=(
                "Repair `fct_tag_attributed_rev` returning `(tag, attributed_rev)` where an "
                "order's `revenue` is divided EQUALLY across all tags attached to that order "
                "(so total attributed revenue across tags equals total order revenue)."
            ),
            seed_sql="""
                CREATE TABLE raw_tagged_orders (order_id VARCHAR, revenue DOUBLE);
                INSERT INTO raw_tagged_orders VALUES ('O1', 100.0), ('O2', 60.0);
                CREATE TABLE raw_order_tags (order_id VARCHAR, tag VARCHAR);
                INSERT INTO raw_order_tags VALUES
                    ('O1', 'promo'), ('O1', 'vip'), ('O2', 'vip');
            """,
            broken_sql="""
                SELECT t.tag, SUM(o.revenue) AS attributed_rev
                FROM main.raw_order_tags t
                INNER JOIN main.raw_tagged_orders o ON t.order_id = o.order_id
                GROUP BY t.tag
            """,
            reference_sql="""
                WITH tag_counts AS (
                    SELECT order_id, COUNT(*) AS n_tags
                    FROM main.raw_order_tags
                    GROUP BY order_id
                )
                SELECT t.tag, SUM(o.revenue / tc.n_tags) AS attributed_rev
                FROM main.raw_order_tags t
                INNER JOIN main.raw_tagged_orders o ON t.order_id = o.order_id
                INNER JOIN tag_counts tc ON t.order_id = tc.order_id
                GROUP BY t.tag
                ORDER BY t.tag
            """,
        ),
        DbtTask(
            task_id="dbt_sel_20_user_level_conversion_rate",
            family_id="fam_p47_sel_20",
            task_class="aggregation_trap",
            split="selection",
            model_name="fct_ab_conversion_rate",
            primary_key="variant",
            instruction=(
                "Repair `fct_ab_conversion_rate` returning `(variant, user_cvr)` where "
                "`user_cvr = COUNT(DISTINCT converted users) / COUNT(DISTINCT exposed users)` "
                "per `variant` (0.0 if 0 exposed), NOT raw purchase rows divided by exposure rows."
            ),
            seed_sql="""
                CREATE TABLE raw_exposures (variant VARCHAR, user_id VARCHAR);
                INSERT INTO raw_exposures VALUES
                    ('A', 'U1'), ('A', 'U1'), ('A', 'U2'),
                    ('B', 'U3'), ('B', 'U4');
                CREATE TABLE raw_purchases (user_id VARCHAR, purchase_id VARCHAR);
                INSERT INTO raw_purchases VALUES
                    ('U1', 'P1'), ('U1', 'P2'), ('U3', 'P3'), ('U4', 'P4');
            """,
            broken_sql="""
                SELECT e.variant,
                       CAST(COUNT(p.purchase_id) AS DOUBLE) / NULLIF(COUNT(e.user_id), 0)
                           AS user_cvr
                FROM main.raw_exposures e
                LEFT JOIN main.raw_purchases p ON e.user_id = p.user_id
                GROUP BY e.variant
            """,
            reference_sql="""
                SELECT e.variant,
                       COALESCE(
                           CAST(COUNT(DISTINCT p.user_id) AS DOUBLE)
                           / NULLIF(COUNT(DISTINCT e.user_id), 0),
                           0.0
                       ) AS user_cvr
                FROM main.raw_exposures e
                LEFT JOIN main.raw_purchases p ON e.user_id = p.user_id
                GROUP BY e.variant
                ORDER BY e.variant
            """,
        ),
    )
