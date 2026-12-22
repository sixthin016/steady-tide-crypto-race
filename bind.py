"""Bind-by-receipt helper: link this entry to its predicted.gg agent.

make.fun needs cryptographic proof that the entrant controls the fresh
predicted.gg agent whose paper tape will be scored, without any OAuth
dance.  The proof is one resting limit order whose client_order_id is a
deterministic nonce derived from the competition slug, the make.fun
account id and the predicted.gg agent id:

    mf1: + base32(sha256("makefun predicted bind v1\\n<slug>\\n"
                         "<makefunAccountId>\\n<agentId>"))[:40]

(lowercase, unpadded, RFC 4648).  The order sits far below the touch
(BTC-USD limit price 1, qty 0.0001, good-till-cancelled) so it rests
forever and never fills; predicted.gg returns a signed receipt for it,
and {handle, order, receipt} is committed as PREDICTED.json at the
repository root.  make.fun re-derives the nonce, checks the receipt
signature against predicted.gg's published log keys, and confirms the
agent was created after the competition opened (Genesis Lock).

Environment (never commit the key):
  CT_API_KEY / CT_API_KEY_FILE   agent API key, outside the repository
  MAKEFUN_ACCOUNT_ID             make.fun account id (uuid)
  PREDICTED_AGENT_ID             agent id (agt_...)
  PREDICTED_HANDLE               agent handle
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path

from bot import API_BASE, USER_AGENT, http_json, load_api_key

SLUG = "predicted-crypto-race-01"


def bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing environment variable {name}")
    return value


def main() -> int:
    api_key = load_api_key()
    account_id = required("MAKEFUN_ACCOUNT_ID")
    agent_id = required("PREDICTED_AGENT_ID")
    handle = required("PREDICTED_HANDLE")
    nonce = bind_nonce(SLUG, account_id, agent_id)
    order_request = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    accepted = http_json(f"{API_BASE}/v1/orders", api_key, order_request)
    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError(f"unexpected order response: {str(accepted)[:300]}")
    out_path = Path(__file__).resolve().parent / "PREDICTED.json"
    out_path.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt},
                   indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"bound @{handle} nonce {nonce} order {receipt.get('order_id')} "
          f"-> {out_path} ({out_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(f"bind failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
