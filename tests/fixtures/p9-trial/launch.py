"""Fixed container entry point. The mounted input contains no expected answers."""

import json
import os
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace


def block_writes(event, args):
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        raise PermissionError("write attempt")
    if event in {"os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.chmod", "os.link"}:
        raise PermissionError("mutation attempt")


if __name__ == "__main__":
    if not os.statvfs("/inputs").f_flag & os.ST_RDONLY or os.getuid() != 65534:
        sys.exit(2)
    sys.addaudithook(block_writes)
    # Pydantic validated the numeric inputs before staging. Keep the tool's
    # actual function body, replacing only the host's data wrappers.
    module = runpy.run_path(
        "/inputs/tools/payment_reconciliation.py",
        init_globals={
            "PaymentReconciliationInput": SimpleNamespace,
            "PaymentReconciliationResult": dict,
            "ToolSandboxError": ValueError,
        },
    )
    inputs = json.loads(Path("/inputs/inputs.json").read_bytes())
    results = [module["reconcile_payment"](SimpleNamespace(**row)) for row in inputs]
    print(json.dumps(results, sort_keys=True, separators=(",", ":"), allow_nan=False))
