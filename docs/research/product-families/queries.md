# Product-family DEV pool

This fixture contains 60 natural-language DEV requests in 30 paired families against
`datasets/search-v1/catalog.json` at dataset version `2026-11-15`.

There are ten specific-exclusion families, ten broad-intent or vocabulary-retrieval
families, and ten three-target multi-item families. Multi-item tasks pass when at
least two of three target groups are retrieved; reporting may also calculate the
stricter all-three completion rate as a secondary metric.

`tests/test_family_pool.py` keeps the fixture structurally separate from the public
DEV pools and the generated P14b fresh pool.
