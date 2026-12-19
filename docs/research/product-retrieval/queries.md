# Product Retrieval Pool

This offline DEV fixture contains 60 natural-language queries arranged as 30 paired-phrasing families. It has 12 specific-exclusion families, 12 broad-intent or vocabulary-retrieval families, and 6 three-group multi-item families scored at two of three groups.

The pool uses `datasets/search-v1/catalog.json`. Its identifiers, family identifiers, query text, and normalized relevance/forbidden-label signatures are intentionally disjoint from the visible DEV117 material, the public product-search and product-repair fixtures, and the public P14B fresh builder output.

Use this pool only with the public DEV evaluator; it is not sealed study data.
