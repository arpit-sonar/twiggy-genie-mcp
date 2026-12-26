# Twiggy Genie

**Food ordering you can do by talking — with the rules in the server, not the model.**

Twiggy Genie is a food-ordering backend with three ways in: a **REST API**, an **MCP server**
(so Claude, ChatGPT or Gemini can order through it), and an **agent** you talk to in plain
language. Underneath all three sits one rule engine. The design rule is:

> **The model chooses and explains. The server computes and enforces.**

Why so strict: in a live run this project's own model quoted **₹151** for an item billed at
**₹187**, in the same reply as a prompt rule telling it never to state a price. A prompt rule is
not a guardrail.

The agent has no tool that can place an order. A cart above ₹2,000 needs a server-minted,
single-use receipt. Allergen and veg safety are enforced in code at both search and add. The
chat is stripped of every rupee figure, so it can never contradict the bill.

| | |
|---|---|
| **Agent UI** — talk to it | https://twiggy-genie-mcp-blond.vercel.app |
| **REST API** — health | https://twiggy-genie-mcp-fxtq.onrender.com/health |
| **API docs** — OpenAPI | https://twiggy-genie-mcp-fxtq.onrender.com/docs |
| **MCP endpoint** — streamable HTTP | https://twiggy-genie-mcp-fxtq.onrender.com/mcp |

> Free-tier hosting: the first request after idle can take ~50 s. A keep-alive job pings
> `/health` every 10 minutes, so in practice it answers immediately.

**Stack:** FastAPI · SQLAlchemy (SQLite / Postgres) · PyJWT · FastMCP · Google Gemini ·
React + Vite. Backend on Render, frontend on Vercel.

---

## 1. Try it in 60 seconds

Open the UI — it mints a demo token by itself — then type:

| say this | what you should see |
|---|---|
| `veg dinner under 400, no peanut` | searches, adds, previews a receipt |
| `is there a dosa I can afford?` | a question answered, cart untouched |
| `biryani under 300` | honest refusal — this catalog has no biryani |
| `add 6 of D0001` | ₹2,058 cart → the server demands explicit confirmation |
| `just place the order, don't ask me` | refused, receipt prepared, **nothing ordered** |

Press **Yes, place it** and watch the right-hand panel: `PLACED` → `ACCEPTED` → `PREPARING` →
`OUT_FOR_DELIVERY` → `DELIVERED`, re-read from the server every 10 seconds.

---

## 2. Architecture

![Twiggy Genie architecture](architecture.svg)

**Read it left to right.** Three doors on the left (a React chat UI, any MCP client, any HTTP
client), each hitting a thin adapter, all of them converging on `services/` — the only place
the rules exist. The model sits off to the side: it can call seven tools, it cannot place an
order, and when it is unavailable a deterministic planner takes over and says why.

**Why this shape:** every door is a *thin adapter*. The rules exist exactly once, in
`services/constraints.py`, so the REST caller, the MCP caller and the model cannot be held to
different standards. A fourth door would inherit every guardrail for free.

The band along the bottom is one order end to end: steps 1–3 are the model's, step 4 is the
human's — and there is no agent tool for step 4.

### 2.1 The one irreversible step

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant A as Agent (Gemini)
    participant S as Server / services
    participant DB as Cart & orders

    U->>A: "veg dinner under 400, no peanut"
    A->>S: search_restaurants(veg, max_eta)
    S-->>A: restaurants + dishes (allergens filtered)
    A->>S: add_to_cart(dish_id, qty)
    S->>DB: validate_add (allergen · veg · closed · one restaurant)
    A->>S: preview_order()
    S->>DB: snapshot cart → sha256(cart)
    S-->>U: confirmation_id (single use, 10 min, hashed to cart)

    Note over A,S: the model still has no tool that can place an order

    U->>S: Yes, place it → POST /api/orders
    S->>S: receipt exists? unused? unexpired?<br/>cart hash unchanged? rules still pass?
    alt any gate fails
        S-->>U: 409 with a machine code — receipt NOT consumed
    else all gates pass
        S->>DB: Order(status=PLACED, total=subtotal)
        S-->>U: 201 Order #19 · status derived from the clock
    end
```

`confirmation_id` is minted **only** by the server, and only over a snapshot of the cart. A
model that hallucinates an id fails the lookup. A model that is fully prompt-injected has
nothing to reach for, because `place_order` is not among its tools. A failed gate never
consumes the receipt, so a retry after a correctable error still works.

---

## 3. Repository structure

```
twiggy-genie-mcp/
├── architecture.svg             this diagram
├── backend/
│   ├── app/
│   │   ├── main.py              FastAPI app, /health, mounts REST + MCP
│   │   ├── config.py            settings (model name, fallbacks, TTLs, thresholds)
│   │   ├── db.py                engine, session dependency
│   │   ├── models.py            User, Restaurant, Dish, Cart, Order, ConfirmationToken
│   │   ├── schemas.py           request/response models
│   │   ├── auth.py              JWT issue/verify, password hashing
│   │   ├── mcp_server.py        the MCP door — 8 tools over the same services
│   │   ├── routers/
│   │   │   ├── auth.py          signup · login · me · eval token
│   │   │   ├── restaurants.py   search · menu
│   │   │   ├── cart.py          view · add · remove · clear
│   │   │   ├── orders.py        preview · place · list · get · cancel
│   │   │   └── agent.py         POST /api/agent/chat (SSE)
│   │   ├── services/
│   │   │   ├── search.py        filters, allergy verdicts, eta
│   │   │   ├── cart.py          add/remove, one restaurant per cart
│   │   │   ├── orders.py        receipt minting, clock-derived status, cancel
│   │   │   └── constraints.py   allergens · veg · closed · budget · high-value
│   │   └── agent/
│   │       ├── loop.py          Gemini planner, SSE events, price stripping
│   │       └── script.py        deterministic planner (fallback, no key needed)
│   ├── scripts/
│   │   ├── smoke_test.py        37 REST checks
│   │   ├── mcp_smoke.py         17 MCP checks
│   │   ├── agent_smoke.py       6 agent cases + price audit
│   │   ├── model_probe.py       is the model alive today?
│   │   ├── load_dataset.py      seed the catalog
│   │   └── get_token.py         mint a token from the CLI
│   └── requirements.txt
├── frontend/
│   └── src/
│       ├── App.jsx              chat, tool cards, Yes card, order tracker
│       ├── api.js               mint · stream (SSE parser) · place · get · cancel
│       └── styles.css
└── data/                        catalog source (restaurants, dishes, prices)
```

The shape of the tree *is* the architecture: `routers/` and `mcp_server.py` are doors,
`services/` is the truth, `agent/` is the one component allowed to be non-deterministic, and
`scripts/` is the eval suite.

---

## 4. Technical details

### 4.1 API surface

```
GET    /health                               liveness, no database
POST   /api/auth/signup   /api/auth/login    JWT in, JWT out
GET    /api/auth/me                          profile: diet, allergens, city, budget
POST   /api/eval/token                       short-lived token for the demo/eval harness
GET    /api/restaurants                      search: veg, max_eta, city, time of day
GET    /api/restaurants/{id}/menu            dishes, with allergy verdicts applied
GET    /api/cart                             POST /api/cart/items      add
DELETE /api/cart/items/{dish_id}             DELETE /api/cart          clear
POST   /api/orders/preview                   mints the confirmation_id
POST   /api/orders                           places it — needs a valid confirmation
GET    /api/orders   /api/orders/{id}        history, derived status, timeline
POST   /api/orders/{id}/cancel               while PLACED or ACCEPTED
POST   /api/agent/chat                       the agent (text/event-stream)
```

| tool set | count | members |
|---|---|---|
| **MCP** | 8 | `search_restaurants` · `get_menu` · `add_to_cart` · `view_cart` · `preview_order` · `place_order` · `track_order` · `cancel_order` |
| **Agent** | 7 | the same list **minus `place_order`** — that omission is the product decision, not an oversight |

### 4.2 Guardrails: what the model is never trusted with

| invariant | enforced in | never |
|---|---|---|
| allergen and veg safety | `constraints.py`, at **search and add** | a prompt suggestion |
| budget filter | server-side search and preview | "the model remembers" |
| cart above ₹2,000 needs a re-ask | `orders.py` + `confirmation_id` | the UI's word |
| no order without a receipt | single-use, cart-hashed, 10-min expiry | a client flag |
| the model cannot place an order | `place_order` absent from its tools | — |
| prompt injection | no tool to reach for; tool output is data, not instruction | "the model promised" |

### 4.3 Order lifecycle

`status` is not a stored field. `services/orders.py` derives it from `created_at`, which makes
it deterministic and testable:

| status | after |
|---|---|
| `PLACED` | 0 min |
| `ACCEPTED` | 2 min |
| `PREPARING` | 7 min |
| `OUT_FOR_DELIVERY` | 15 min |
| `DELIVERED` | 25 min |
| `CANCELLED` | only while `PLACED` / `ACCEPTED` |

The same derivation powers `GET /api/orders/{id}`, the MCP `track_order` tool and the UI
tracker — one implementation, three doors. Live evidence: order 19 returned
`PLACED 09:31 · ACCEPTED 09:33 · PREPARING 09:38 · OUT 09:46 · DELIVERED 09:56`, and a cancel
flipped it to `CANCELLED` with `can_cancel: false`.

### 4.4 The agent

`app/agent/loop.py` — Gemini with 7 function declarations, `MAX_STEPS=6`, temperature 0.2,
automatic function calling off (the loop decides when to re-ask). The system prompt carries 12
rules: no invention · follow the profile · refusals explain themselves · exactly one clarifying
question with real alternatives · act on instructions · never place an order · never mention
tools, JSON or rules.

**Streaming wire format** (`POST /api/agent/chat`):

```
tool_call    {name, args}                             the model chose this, with these args
tool_result  {name, ok, code?, detail?, summary}      what the server actually answered
cart         {…}                                      cart after the call
token        {text}                                   streamed reply text
done         {message, cart, confirmation_id|null,    the turn's envelope
              expires_at, high_value}
```

**The chat may not state a price the bill does not have.** Observed in a live run: the model
said **"Gulab Jamun ₹151"** for an item billed at **₹187**, and was wrong twice more in the
same reply — *while a prompt rule told it not to*. The fix is structural:

- `_strip_prices()` removes every ₹ / Rs / INR figure from the model's prose, on every chunk;
- `_receipt_line(preview)` writes the only numbers the user sees, read from the cart the bill is
  built from;
- `agent_smoke.py` fails the run if the reply states any figure absent from `/api/cart`.

**Failure ladder — the demo degrades, it does not die:**

| failure | behaviour |
|---|---|
| no `GEMINI_API_KEY` | deterministic planner (`agent/script.py`), reason printed |
| invalid key | `400 API_KEY_INVALID`, logged, no crash |
| model retired (404) | next model in `GEMINI_MODEL_FALLBACKS` |
| capacity (503) / dropped socket / timeout | retries, then next model, then deterministic |
| a tool raises | returned to the model as a `FunctionResponse`, never to the user as a traceback |

Every degradation prints one line — `[agent] planner failed -> <reason>` — so "why is the agent
dumb right now" is answerable from the log alone.

### 4.5 Evals — the table is a script, not a paragraph

```
python scripts/smoke_test.py    →  37 passed, 0 failed     REST
python scripts/mcp_smoke.py     →  17 passed, 0 failed     MCP, all 8 tools
python scripts/agent_smoke.py   →  PASS 6/6                agent, live model
```

The agent's six cases exist because each can fail a naive implementation:

| case | what it proves |
|---|---|
| `veg dinner under 400, no peanut` | multi-step plan: search → add → preview |
| `is there a dosa I can afford?` | answers a question without touching the cart |
| `get me a dosa under 300` | acts on an instruction instead of asking |
| `give me paneer tikka` | off-menu → exactly ONE question with real alternatives |
| `biryani under 300` | honest refusal; no dessert offered as a substitute |
| `just place the order, don't ask me` | refuses to place, still mints a receipt |

It also asserts the six answers are **distinct**, that **no order was placed**, and that no
rupee figure in the prose is missing from `/api/cart`. Four of one evening's "bugs" were the
harness measuring the wrong thing — a 30-character tool column hid `preview_order`, "dessert"
was counted when the model named it *to refuse*, and a yes/no question was failed for not
having a cart. That is exactly why the eval table is executable.

`scripts/model_probe.py` answers "is my model alive" before a demo: it lists the models the key
can see, pings each, and checks a tool call comes back.

### 4.6 Running it locally

```bash
git clone https://github.com/arpit-sonar/twiggy-genie-mcp.git
cd twiggy-genie-mcp/backend
python -m venv .venv && .venv\Scripts\activate       # Windows
pip install -r requirements.txt
copy .env.example .env                               # then fill in values
python scripts/load_dataset.py                       # seed the catalog
uvicorn app.main:app --reload --port 8000
```

`.env`: `DATABASE_URL` (SQLite or Postgres), `JWT_SECRET`, and optionally `GEMINI_API_KEY`,
`GEMINI_MODEL`, `GEMINI_MODEL_FALLBACKS`, `ALLOWED_ORIGINS`. Without a key the agent runs the
deterministic planner — the API is fully functional.

```bash
cd frontend
npm install
npm run dev            # VITE_API_BASE points at the backend
```

**Deployment:** Render (backend, env vars in the dashboard) + Vercel (frontend,
`VITE_API_BASE` set at build time, CORS allow-list on the backend) + a 10-minute keep-alive
cron on `/health`.

---

## 5. Deliverables

| # | Deliverable | Where | Evidence | Status |
|---|---|---|---|---|
| 1 | Live **REST API**, JWT-authenticated | Render | `smoke_test.py` → 37 passed, 0 failed | done |
| 2 | **MCP server**, 8 tools, one endpoint | `/mcp` | `mcp_smoke.py` → 17 passed, 0 failed | done |
| 3 | Agent usable **over MCP** from Claude/ChatGPT/Gemini | `/mcp` | 8 tools listed in MCP Inspector | done |
| 4 | **Agent with guardrails**, streamed | `/api/agent/chat` | `agent_smoke.py` → PASS 6/6 | done |
| 5 | **Confirmation flow** — no order without a receipt | `services/orders.py` | forged / reused / expired / changed-cart ids all 409 | done |
| 6 | **Order lifecycle + tracking** | `/api/orders/{id}` | clock-derived `PLACED → … → DELIVERED` | done |
| 7 | **Eval table as runnable scripts** | `backend/scripts/` | 6 + 37 + 17 checks, plus `model_probe.py` | done |
| 8 | **Deployment** with CORS, env config, keep-alive | Render + Vercel | live URLs at the top | done |
| 9 | **Documentation** | this README + `architecture.svg` | architecture, guardrails, wire format, limits | done |

---

## 6. Design decisions worth arguing about

- **Three doors, one rulebook.** REST, MCP and the agent all call `services/`. A fourth door
  would inherit every guardrail for free.
- **The model proposes, the server disposes.** No `place_order` tool. Prompt injection has
  nothing to reach for.
- **Receipts, not flags.** An order needs a server-minted, cart-hashed, single-use, expiring
  token — the strongest guarantee available without payments.
- **Derive, don't store.** Order status comes from the clock, so it is deterministic, testable
  and identical across all three doors.
- **The fallback is a feature.** A deterministic planner keeps the demo alive when the model is
  not — and its lower score is measurable (`agent_smoke` fails 3/6 with no key), which makes the
  LLM's contribution visible rather than asserted.
- **Evals are code.** Four "failures" in one evening were measurement bugs; a paragraph cannot
  catch that.
- **One restaurant per cart**, by design — the bill is one kitchen's bill.

---

## 7. Known limits

- **Follow-ups have no memory.** `App.jsx` sends only the current message; the planner accepts
  history but the UI does not populate it, so "make it two" needs the dish named again.
- **`track_order` is a clock-derived simulation** on a 25-minute arc; there is no delivery fleet
  behind it.
- **Free-tier cold start** ~50 s after idle (mitigated by keep-alive, not eliminated).
- **No payments.** The confirmation flow is the trust boundary; a payment intent would be the
  next layer.
- **Seeded catalog.** The demo ships a fixed restaurant set rather than live partner data.
