"""Separate Diginetica stress test. Exact bought SKU recovery from session searches."""

import json
from urllib.request import urlopen

from prepare import ART, DOC, check, save, sha

REVISION = "5d4c4722b4c856897423f4201e9049164a2f7ce8"
OUT = ART / "orders"
HASHES = {
    "Product": "dfe3b14863402fac527f4693eb6c38026600fdbb7d523b9e435c8768d744e3ad",
    "ProductNameToken": "c34352cc65f3afef6a2291675f3891c6b3cc6ad31917ca244eec8976313ba871",
    "Purchase": "ba861387673acfcc8d5121277403ddceb1471df7009122c3145e407278b50a65",
    "Query": "989eeec9ed1e8554a37d5825e7c99ad4ff73c0568bffceaa1ecca9c93c9e2778",
    "QuerySearchstringToken": "d5b6677e00b35b4ce5104f4fd2d407b2de2974546e07c096beedc83fa5e53459",
}
SQL = """
WITH baskets AS (
    SELECT ordernumber, min(sessionId) sid, min(timestamp) bought,
           list(distinct itemId order by itemId) items
    FROM Purchase
    GROUP BY ordernumber
    HAVING count(distinct sessionId)=1
), single_order AS (
    SELECT * FROM baskets
    QUALIFY count(*) OVER (PARTITION BY sid)=1
), searches AS (
    SELECT q.queryId, q.sessionId, q.timestamp, list(t.token order by t.token) words
    FROM Query q JOIN QuerySearchstringToken t USING(queryId)
    GROUP BY 1,2,3
)
SELECT b.ordernumber, b.items, list(q.words order by q.timestamp,q.queryId) as history
FROM single_order b JOIN searches q ON q.sessionId=b.sid AND q.timestamp<b.bought
WHERE len(b.items) BETWEEN 2 AND 5
GROUP BY b.ordernumber,b.items ORDER BY b.ordernumber
"""


def connect():
    import duckdb

    db = duckdb.connect(config={"threads": 2})
    for name, pin in HASHES.items():
        path = ART / "sources" / f"diginetica-{name}.parquet"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            url = (
                "https://huggingface.co/datasets/stanford-star/dbinfer/resolve/"
                f"{REVISION}/dbinfer-diginetica/db/{name}.parquet"
            )
            with urlopen(url, timeout=90) as response:
                path.write_bytes(response.read())
        check(sha(path) == pin, "source drift")
        db.read_parquet(str(path)).create_view(name)
    return db


def token(t):
    return "tok" + str(t)


def prepare():
    OUT.mkdir(exist_ok=True, parents=True)
    db = connect()
    rows = db.sql(SQL).fetchall()
    check(len(rows) == 201, "unexpected order cohort")
    # Opaque keys avoid sending order IDs and SKU labels to HEL.
    tasks = {
        f"basket{i:03d}": " ".join(token(t) for words in queries for t in words)
        for i, (_, _, queries) in enumerate(rows)
    }
    gold = {f"basket{i:03d}": list(map(str, items)) for i, (_, items, _) in enumerate(rows)}
    save(OUT / "inputs.json", tasks)
    save(OUT / "labels.json", gold)
    names = db.sql("""SELECT itemId, list(token order by token)
       FROM Product JOIN ProductNameToken USING(itemId) GROUP BY itemId ORDER BY itemId""")
    count = 0
    with (OUT / "catalog.json").open("w") as stream:
        stream.write("[")
        for item, words in names.fetchall():
            if count:
                stream.write(",")
            stream.write(
                json.dumps(
                    dict(
                        id=str(item),
                        title=" ".join(map(token, words)),
                        description="",
                        category="",
                        attributes={},
                    ),
                    separators=(",", ":"),
                )
            )
            count += 1
        stream.write("]")
    check(count == 184047, "product count")
    (OUT / "method.md").write_bytes((DOC / "orders.md").read_bytes())
    print(len(rows), sum(len(x) for x in gold.values()), sum(len(q) for _, _, q in rows), count)
    db.close()


if __name__ == "__main__":
    prepare()
