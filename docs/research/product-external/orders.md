# Diginetica · actual orders, separate stress test

Use the five pinned database tables in orders.py from the Stanford STAR
mirror of 4DBInfer (CIKM Cup 2016). Select every session with one order
of 2–5 distinct SKUs and at least one linked, token-bearing search before
the first purchase timestamp. Exclude missing query links. Count an order
as complete only if the top five contain every distinct purchased SKU.
Count separate order lines as distinct SKU IDs. No quantities or substitutes.

Use all 184,047 product IDs and the original shared, anonymized token IDs.
Prefix tokens with "tok" so the executor can tokenize each atom stably.
Only product-name tokens are available as search text. Leave other fields
empty. Sort within each query because token order is unavailable. Concatenate
the session's earlier searches in time order into one input. Never pass
purchase, category, user or session identifiers, product targets or order
size to HEL. Use the same frozen checkpoint and evaluation policy as WANDS.
Report the lexical ceiling next to the ranking results. A preliminary
SQL check of name overlap motivated this diagnostic. This is a new task
on historical records, outside the official prediction leaderboard.

A purchase can be unrelated to the search in the same session. These
anonymous terms do not test language understanding. The original source
has missing query references. Neither recall nor order completion here
estimates performance for a retailer exposing real product text.
