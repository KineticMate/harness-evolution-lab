# Product Repair P5 blind query pool

`queries.json` is a locally authored, catalog-grounded evaluation fixture. It
contains 60 English requests in 30 families, with two genuinely different
phrasings for each fixed label signature. Its `dev` split is a compatibility
label for the offline `Task` schema only; this file must not be supplied to a
controller, prompt, tuning loop, or public performance claim before the blind
comparison is complete.

## Construction and assumptions

All labels were assigned from `datasets/search-v1/catalog.json` before any
search, ranking, provider, controller, or product implementation was invoked.
Each label names catalog IDs directly. A single-item family requires its sole
relevant group. A workflow family has three explicitly requested catalogue
items and passes when two of its three groups are returned (`2/3`). A forbidden
ID is an explicit exclusion: if it is returned, the request must fail even if
the wanted group is present. This makes the requested contrast testable rather
than relying on an inferred product relationship.

The pool has 18 specific-product-with-exclusion families, 6 positive specific
product families, and 6 three-item workflow families. The excluded products
are close alternatives with a clear relationship stated in the catalog: wall
strength, size, material, format, colour/opacity, application method, product
type, or use. The phrasing deliberately varies how that exclusion is expressed
(`not`, `rather than`, `exclude`, `leave out`, `skip`, `suppress`, and
`rule out`) without changing its gold signature.

The validation test checks exactly 30 two-task families, category counts,
unique task IDs and query strings, fixed within-family label signatures,
catalog membership, no overlap between a relevant group and forbidden IDs, and
disjoint IDs, family IDs, query strings, and complete label signatures against
the visible `search-v1` DEV set and the older public Product Search fixture.
It does not execute search, inspect rankings, or establish a quality result.

This is a synthetic known-catalog test, not a production-distribution or
independently human-labelled evaluation. Catalog topics can overlap older
fixtures even though exact task identities and full gold signatures are kept
disjoint.
