# Twiggy Genie
Food ordering over MCP: Commerce API, MCP server at `/mcp`, and a web agent in one FastAPI app.

## Setup
    pip install -r requirements.txt
    export LLM_API_KEY=... LLM_MODEL=...   # any OpenAI-compatible tool-calling model, see .env.example
    uvicorn app.main:app --port 8000
    python -m pytest -q

## Test token and MCP
    curl -X POST $URL/api/eval/token -H 'Content-Type: application/json' \
      -d '{"diet":"veg","allergens":["peanut"],"city":"bengaluru","budget":500}'
MCP Inspector: transport Streamable HTTP, URL `$URL/mcp`, header `Authorization: Bearer <token>`.

## Test logins
There are no preset accounts. Use Sign up on the home page, or a test token.

## Feature status
| Feature | Status |
|---|---|
| Auth, profile, per-user isolation | Done |
| Commerce API, ETA, lifecycle simulator | Done |
| 8 MCP tools with schemas | Done |
| Genie agent with tool calls and live cart | Built; needs an LLM key. Streams events, not tokens |
| Guardrails in code | Done |
| Eval script | Done; see results |
| Bonus features | Not built |

## Eval results
Not run yet. Run `python evals.py $URL` and paste the table here.
The success check is a heuristic: it does not judge spice or wording.

## Limitations
- SQLite on a free host is wiped on restart or redeploy; users and orders are lost.
- Chat history is in memory.
- `is_open` decides whether a restaurant takes orders; `open_hours` is not enforced.
- Delivery location is the city centre unless lat/lng are given.

## AI usage log
| Tool | Used for |
|---|---|
| Claude (Anthropic) | Design, application code, tests, eval script, documentation |
