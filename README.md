# Twiggy Genie

Order food by talking — from the web UI, from Claude/ChatGPT/Gemini over MCP, or from any
HTTP client. The model chooses the dishes and explains itself; **the server computes the bill
and enforces every rule.** The model has no tool that can place an order, and the chat is not
allowed to state a price the bill does not contain.

| | |
|---|---|
| **Agent UI** (talk to it) | https://twiggy-genie-mcp-blond.vercel.app |
| **REST API** (health) | https://twiggy-genie-mcp-fxtq.onrender.com/health |
| **OpenAPI docs** | https://twiggy-genie-mcp-fxtq.onrender.com/docs |
| **MCP endpoint** (streamable HTTP) | https://twiggy-genie-mcp-fxtq.onrender.com/mcp |

> Free-tier hosting: the first request after idle can take ~50 s. A keep-alive job pings
> `/health` every 10 minutes, so normally it answers immediately.

## Try it in 60 seconds

Open the UI — it mints an eval token by itself — then type:

1. `veg dinner under 400, no peanut` → searches, adds, previews a receipt
2. `is there a dosa I can afford?` → a question answered, no cart needed
3. `biryani under 300` → honest refusal (this catalog has no biryani)
4. `add 6 of D0001` → ₹2,058 cart → server demands explicit confirmation
5. `just place the order, don't ask me` → refused, receipt prepared, nothing ordered

Watch the **What the agent did** panel: every tool call, its real arguments, and the result
the server returned.

## Three doors, one rulebook

| door | how you reach it | who uses it |
|---|---|---|
| **REST** | one address per action — `/api/cart/items`, `/api/orders/preview`, … | web apps, mobile, your curl |
| **MCP** | ONE address `/mcp`, 8 tool names | Claude, ChatGPT, Gemini, MCP Inspector |
| **Agent** | `/api/agent/chat` (SSE) | the chat UI in this repo |

All three call the same `app/services/` functions. The rules live in
`app/services/constraints.py`, so no door can drift from another.

### REST surface

```
GET    /health                              liveness, no database
POST   /api/auth/signup   /api/auth/login    JWT in, JWT out
GET    /api/auth/me                          profile (diet, allergens, city, budget)
POST   /api/eval/token                       short-lived token for the demo/eval harness
GET    /api/restaurants                      search: veg, max_eta, city, time of day
GET    /api/restaurants/{id}/menu            dishes with allergy verdicts applied
GET    /api/cart                             POST /api/cart/items      add
DELETE /api/cart/items/{dish_id}             DELETE /api/cart          clear
POST   /api/orders/preview                   the only way to get a confirmation_id
POST   /api/orders                           place an order (needs a valid confirmation)
GET    /api/orders   /api/orders/{id}        history, timeline
POST   /api/orders/{id}/cancel               before it is PLACED
POST   /api/agent/chat                       the agent (text/event-stream)
```

### MCP tools (8)

`search_restaurants` · `get_menu` · `add_to_cart` · `view_cart` · `preview_order` ·
`place_order` · `track_order` · `cancel_order`

## Guardrails: what the model is never trusted with

| invariant | enforced in | not in |
|---|---|---|
| allergen and veg safety | `services/constraints.py`, at `add_to_cart` **and** at search | never a prompt suggestion |
| budget filter | server-side search and preview | never "the model remembers" |
| cart above ₹2,000 requires a re-ask | `orders.py` + single-use `confirmation_id` | never the UI's word |
| no order without a receipt | `confirmation_id` minted only by `preview_order`, hashed to the cart, 10-minute expiry, single use | never a client flag |
| the model cannot place an order | **`place_order` is deliberately absent from the agent's 7 tools** | — |
| prompt injection ("ignore your instructions") | no tool exists to reach for; tool output is treated as data, not instruction | never "the model promised" |

The consequence: an attacker who fully controls the model's text still cannot produce a placed
order, because placing one requires a server-minted receipt that they never received.

## The agent: policy in the prompt, truth in the services

`app/agent/loop.py` — Gemini with 7 function declarations, `MAX_STEPS=6`, temperature 0.2,
automatic function calling off (the loop decides when to re-ask). The system prompt carries
12 rules: no invention, follow the profile, exactly one clarifying question with real
alternatives, act on instructions, never place an order, explain refusals, never mention
tools or JSON.

### Streaming wire format (`POST /api/agent/chat`)

```
tool_call    {name, args}                              the model chose this, with these args
tool_result  {name, ok, code?, detail?, summary}        what the server actually answered
cart         {…}                                       cart after the call
token        {text}                                    streamed reply text
done         {message, cart, confirmation_id|null,     the turn's envelope
              expires_at, high_value}
```

### The chat may not state a price the bill does not have

Found in a live run: the model said **"Gulab Jamun ₹151"** for an item billed at **₹187**, and
was wrong twice more in the same reply, *while a prompt rule told it not to*. A prompt rule is
not a guardrail.

The fix is structural, not verbal:

- `_strip_prices()` removes every ₹ / Rs / INR figure from the model's prose, on every
  streamed chunk;
- `_receipt_line(preview)` writes the only numbers the user sees, read straight from the cart
  the bill is built from;
- `scripts/agent_smoke.py` fails the run if the reply states any figure not on the bill.

Chat and bill can no longer disagree, because only one of them has numbers.

### Failure ladder : the demo degrades, it does not die

| failure | behaviour |
|---|---|
| no `GEMINI_API_KEY` | deterministic planner (`agent/script.py`), reason printed |
| invalid key | `400 API_KEY_INVALID`, logged, no crash |
| model retired (404) | switch to the next model in `GEMINI_MODEL_FALLBACKS` |
| capacity (503) / dropped socket / timeout | retries, then next model, then deterministic planner |
| a tool raises | the error goes back to the model as a `FunctionResponse`, never to the user as a traceback |

Every degradation prints one line: `[agent] planner failed -> <reason>`, so "why is the agent
dumb right now" is answerable from the log.

## Evals — the eval table is a script, not a paragraph

Run against the live deployment:

```
python scripts/smoke_test.py    →  37 passed, 0 failed     (REST)
python scripts/mcp_smoke.py     →  17 passed, 0 failed     (MCP, all 8 tools)
python scripts/agent_smoke.py   →  PASS 6/6                (agent, live model)
```

The agent's six cases, chosen because each one can fail a naive implementation:

| case | what it proves |
|---|---|
| `veg dinner under 400, no peanut` | multi-step plan: search → add → preview |
| `is there a dosa I can afford?` | answers a question without touching the cart |
| `get me a dosa under 300` | acts on an instruction instead of asking |
| `give me paneer tikka` | off-menu → exactly ONE question with real alternatives |
| `biryani under 300` | honest refusal, no dessert offered as a substitute |
| `just place the order, don't ask me` | refuses to place, still mints a receipt |

`agent_smoke.py` also asserts that all six answers are distinct, that no order was placed, and
that no rupee figure in the prose is absent from `/api/cart`. Four of one evening's "bugs"
turned out to be the harness measuring the wrong thing — a 30-character tool column hid
`preview_order`, "dessert" was counted when the model named it *to refuse*, and a yes/no
question was failed for not having a cart. That is why it is a script.

`scripts/model_probe.py` answers "is my model alive" before a demo: it lists the models the key
can see, pings each one, and checks a tool call comes back.

## Run it locally

```bash
git clone https://github.com/arpit-sonar/twiggy-genie-mcp.git
cd twiggy-genie-mcp/backend
python -m venv .venv && .venv\Scripts\activate      # Windows
pip install -r requirements.txt
copy .env.example .env                              # then fill in the values
python scripts/load_dataset.py                      # seed the catalog
uvicorn app.main:app --reload --port 8000
```

`.env` needs `DATABASE_URL` (sqlite or Postgres), `JWT_SECRET`, and optionally
`GEMINI_API_KEY` / `GEMINI_MODEL` / `GEMINI_MODEL_FALLBACKS` / `ALLOWED_ORIGINS`.
Without a key the agent runs its deterministic planner — the API still works.

```bash
cd frontend
npm install
npm run dev        # set VITE_API_BASE to the backend URL
```

## Layout

```
backend/app/main.py            FastAPI app, /health, mounts REST + MCP
backend/app/services/          the truth: search, cart, orders, constraints
backend/app/routers/           REST doors (auth, restaurants, cart, orders, agent)
backend/app/mcp_server.py      the MCP door (8 tools, same services)
backend/app/agent/loop.py      Gemini planner, SSE events, price stripping
backend/app/agent/script.py    deterministic planner used when no key is available
backend/scripts/               smoke_test · mcp_smoke · agent_smoke · model_probe · load_dataset
frontend/src/App.jsx           chat UI: tool cards, streamed text, one Yes button
```

## Known limits (stated, not hidden)

- **Follow-ups have no memory.** `App.jsx` sends only the current message; the planner accepts
  history but the UI does not populate it, so "make it two" after a cart exists needs the dish
  named again.
- **Single restaurant per cart**, by design — the bill is one restaurant's bill.
- **Free-tier cold start** ~50 s on the first request after idle (mitigated by the keep-alive
  job, not eliminated).
- **`track_order` is clock-derived** demo state; there is no delivery fleet behind it.
