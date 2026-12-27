# Architecture
```mermaid
flowchart LR
  B[Genie web page] --> A[Agent loop]
  C[MCP client] -->|Bearer token, Streamable HTTP| M[MCP tools]
  A --> M
  A --> L[LLM API]
  R[REST API] --> K[core.py: rules and guardrails]
  M --> K
  K --> D[(SQLite)]
  K --> J[Dataset JSON]
```
## Data model
users(id, email, pw, profile), tokens(token hash, user_id), carts(user_id, dish_id, qty),
previews(id, user_id, snapshot, total, expires, used), orders(id, user_id, items, total, placed, cancelled).
Restaurants and dishes are read-only, loaded from JSON.

## Guardrails
- Diet and allergens are checked at add, preview and place.
- A confirmation id is per user, single use, expires in 10 minutes, and dies if cart or profile changes.
- Restaurant descriptions are never returned by any tool, so injected text cannot reach a model.
- Above ₹2,000 `place_order` needs `confirm_high_value`; Genie requires two yeses.
- Genie can only order after the user says yes to a preview from an earlier turn.

An external MCP client controls its own chat, so the server cannot prove a human said yes there.

## Trade-offs
- One service: one deploy, no network hop between agent and tools.
- SQLite instead of Postgres: no setup, but data is not durable on free hosting.
- Order status is computed from elapsed time, so no background worker is needed.
