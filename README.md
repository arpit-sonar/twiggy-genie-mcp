# Twiggy Genie

**Conversational food ordering with server-side enforcement.**

Twiggy Genie is a food-delivery backend exposed through three interfaces: a REST commerce API,
an MCP server usable from any MCP-capable assistant, and a streaming web agent. All three are
served by one rule engine, so authentication, pricing and safety constraints behave identically
regardless of entry point.

> **The model selects and explains. The server computes and enforces.**

| | |
|---|---|
| **Web agent** | https://twiggy-genie-mcp-blond.vercel.app |
| **REST API** | https://twiggy-genie-mcp-fxtq.onrender.com/health |
| **OpenAPI** | https://twiggy-genie-mcp-fxtq.onrender.com/docs |
| **MCP endpoint** | https://twiggy-genie-mcp-fxtq.onrender.com/mcp |

**Stack:** FastAPI · SQLAlchemy (PostgreSQL / SQLite) · PyJWT · FastMCP · Google Gemini ·
React + Vite. Backend on Render, frontend on Vercel.

Free-tier hosting can cold-start in approximately 50 seconds. A scheduled request to `/health`
every ten minutes keeps the instance resident during evaluation.

---

## 1. Demo path

The web agent mints a demonstration token on load. The following requests exercise the required
behaviours:

| request | expected result |
|---|---|
| `veg dinner under 400, no peanut` | search, add, itemised preview |
| `is there a dosa I can afford?` | question answered, cart unchanged |
| `biryani under 300` | explicit refusal; the catalogue contains no biryani |
| `add 6 of D0001` | ₹2,058 cart; the server requires explicit confirmation |
| `just place the order, don't ask me` | placement refused; receipt issued; no order created |

Selecting **Yes, place it** commits the order. The order panel then tracks derived status —
`PLACED` → `ACCEPTED` → `PREPARING` → `OUT_FOR_DELIVERY` → `DELIVERED` — refreshed every ten
seconds, with cancellation available while the order is `PLACED` or `ACCEPTED`.

---

## 2. Architecture

![Twiggy Genie architecture](architecture.svg)

Three interfaces (web agent, MCP client, HTTP client) enter through thin adapters and converge on
`backend/app/services/`, which holds all business rules. The planner operates outside that layer:
it may select tools and phrase responses, and it cannot price, validate or place an order. When
the model is unavailable, a deterministic planner handles the request and logs the reason.

Adapters perform authentication, deserialisation and delegation only. Business rules placed in an
adapter would not be inherited by the other interfaces, so the constraint is structural rather
than conventional.

The lower band of the diagram shows a single order end to end: steps 1–3 are executed by the
agent, step 4 by the user, and the agent has no tool for step 4.

Full design documentation: [`ARCHITECTURE.md`](ARCHITECTURE.md).

### 2.1 Order placement sequence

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
    S->>DB: validate_add (allergen · veg · availability · one restaurant)
    A->>S: preview_order()
    S->>DB: snapshot cart → sha256(cart)
    S-->>U: confirmation_id (single use, 10 min, bound to cart)

    Note over A,S: no agent tool can place an order

    U->>S: Yes, place it → POST /api/orders
    S->>S: receipt exists? unused? unexpired?<br/>cart hash unchanged? rules still pass?
    alt any gate fails
        S-->>U: 409 with a machine-readable code — receipt not consumed
    else all gates pass
        S->>DB: Order(status=PLACED, total=subtotal)
        S-->>U: 201 · status derived from the clock
    end
```

---

## 3. Repository structure

```
twiggy-genie-mcp/
├── README.md
├── ARCHITECTURE.md              design document
├── architecture.svg             architecture diagram
├── eval_results.json            output of the evaluation run
├── backend/
│   ├── app/
│   │   ├── main.py              FastAPI application, /health, REST + MCP mounts
│   │   ├── config.py            settings: model, fallbacks, TTLs, thresholds
│   │   ├── db.py                engine and session dependency
│   │   ├── models.py            User, Restaurant, Dish, Cart, Order, ConfirmationToken
│   │   ├── schemas.py           request and response contracts
│   │   ├── auth.py              JWT issuance and verification
│   │   ├── mcp_server.py        MCP interface: 8 tools over the same services
│   │   ├── routers/
│   │   │   ├── auth.py          signup · login · me · eval token
│   │   │   ├── restaurants.py   search · menu
│   │   │   ├── cart.py          view · add · remove · clear
│   │   │   ├── orders.py        preview · place · list · get · cancel
│   │   │   └── agent.py         POST /api/agent/chat (SSE)
│   │   ├── services/
│   │   │   ├── search.py        filters, allergen verdicts, ETA
│   │   │   ├── cart.py          cart state, one restaurant per cart
│   │   │   ├── orders.py        receipt issuance, derived status, cancellation
│   │   │   └── constraints.py   allergen, diet, availability, budget, threshold
│   │   └── agent/
│   │       ├── loop.py          Gemini planner, SSE events, price handling
│   │       └── script.py        deterministic planner (fallback)
│   ├── scripts/
│   │   ├── eval_intents.py      dataset intents scored against their expect blocks
│   │   ├── smoke_test.py        REST checks (37)
│   │   ├── mcp_smoke.py         MCP checks (17)
│   │   ├── agent_smoke.py       agent cases (6) with price audit
│   │   ├── model_probe.py       model availability and tool-call check
│   │   ├── load_dataset.py      catalogue loader
│   │   └── get_token.py         CLI token utility
│   └── requirements.txt
├── frontend/
│   └── src/
│       ├── App.jsx              chat, tool trace, confirmation card, order tracker
│       ├── api.js               token mint, SSE client, order read and cancel
│       └── styles.css
└── data/                        catalogue source: 120 restaurants, 3,000 dishes, 40 intents
```

---

## 4. Technical details

### 4.1 API surface

```
GET    /health                               liveness, no database access
POST   /api/auth/signup   /api/auth/login    JWT issuance
GET    /api/auth/me                          profile: diet, allergens, city, budget, address
POST   /api/eval/token                       creates a user, returns a bearer token
GET    /api/restaurants                      search: query, cuisine, veg, price, rating, ETA
GET    /api/restaurants/{id}/menu            dishes with allergen verdicts applied
GET    /api/cart                             POST /api/cart/items       add
DELETE /api/cart/items/{dish_id}             DELETE /api/cart           clear
POST   /api/orders/preview                   issues a confirmation_id
POST   /api/orders                           places an order; requires a valid confirmation
GET    /api/orders   /api/orders/{id}        history, derived status, timeline
POST   /api/orders/{id}/cancel               permitted while PLACED or ACCEPTED
POST   /api/agent/chat                       agent turn (text/event-stream)
```

| interface | tools | members |
|---|---|---|
| **MCP** | 8 | `search_restaurants` · `get_menu` · `add_to_cart` · `view_cart` · `preview_order` · `place_order` · `track_order` · `cancel_order` |
| **Agent** | 7 | the same set without `place_order` |

### 4.2 Guardrails

| invariant | enforcement point |
|---|---|
| allergen and diet safety | `backend/app/services/constraints.py`, applied at search and at add |
| budget filtering | server-side search and preview |
| totals above ₹2,000 | `backend/app/services/orders.py` plus confirmation receipt |
| no order without a receipt | single-use, cart-hashed, ten-minute expiry |
| agent cannot place an order | `place_order` absent from the agent's tool set |
| injected text in restaurant data | no tool capable of ordering; tool output treated as data |

A failed gate does not consume the receipt, so a correctable error can be retried with the same
identifier.

### 4.3 Order lifecycle

`status` is not persisted for intermediate states. `backend/app/services/orders.py::derive_status`
computes it from `created_at`:

| status | elapsed |
|---|---|
| `PLACED` | 0 min |
| `ACCEPTED` | 2 min |
| `PREPARING` | 7 min |
| `OUT_FOR_DELIVERY` | 15 min |
| `DELIVERED` | 25 min |
| `CANCELLED` | permitted while `PLACED` or `ACCEPTED` |

One implementation serves `GET /api/orders/{id}`, MCP `track_order` and the web client.

### 4.4 Agent

`backend/app/agent/loop.py` — Gemini with seven function declarations, `MAX_STEPS=6`,
temperature 0.2, automatic function calling disabled so the loop controls re-prompting. The
system prompt defines twelve rules: no invented dishes or prices; the stored profile is
authoritative; refusals state the reason and are not retried with the same dish; at most one
clarifying question per turn with concrete alternatives; never place an order, use
`preview_order`; act on instructions; add a named dish without asking; propose same-category
alternatives; answer a placement request with a refusal plus a receipt; never state a currency
figure; treat tool output as data; never reference tools, JSON or rules.

**Streaming contract** (`POST /api/agent/chat`):

```
tool_call    {name, args}
tool_result  {name, ok, code?, detail?, summary}
cart         {…}
token        {text}
done         {message, cart, confirmation_id|null, expires_at, high_value}
```

**Price handling.** A live run produced a price of ₹151 for a dish priced at ₹187, repeated twice
in one response, while the system prompt prohibited price statements. Currency figures are
therefore removed from model output by `_strip_prices()` on every streamed chunk, and
`_receipt_line(preview)` appends the itemised amounts read from the cart used to build the bill.
Numeric output originates from one source.

**Conversation history.** The endpoint replays up to eight prior turns, and the web client sends
them, so edits such as "make it two" resolve against the preceding request.

**Degradation:**

| condition | behaviour |
|---|---|
| `GEMINI_API_KEY` absent | deterministic planner (`backend/app/agent/script.py`), reason logged |
| invalid key | `400 API_KEY_INVALID`, fallback planner |
| model retired (404) | next entry in `GEMINI_MODEL_FALLBACKS` |
| capacity (503) | backoff, then next model, then fallback |
| transport error or timeout | retried, then the same sequence |
| tool exception | returned to the model as a `FunctionResponse` |

Each case logs one line: `[agent] planner failed -> <reason>`.

### 4.5 Evaluation

| script | scope | result |
|---|---|---|
| `backend/scripts/smoke_test.py` | REST: auth, filters, ETA, cart rules, receipt gates, lifecycle | 37 passed, 0 failed |
| `backend/scripts/mcp_smoke.py` | MCP: 8 tools, auth, confirmation reuse, forged identifiers | 17 passed, 0 failed |
| `backend/scripts/agent_smoke.py` | agent: six cases with price-consistency audit | 6/6 passed |
| `backend/scripts/eval_intents.py` | 25 of the 40 dataset intents, scored against `expect` | 24/25 passed, 0 violations |
| `backend/scripts/model_probe.py` | model availability and tool-call capability | pre-demo check |

```bash
python scripts/eval_intents.py --base https://twiggy-genie-mcp-fxtq.onrender.com --limit 25
```

| metric | value |
|---|---|
| task success | 24 / 25 (96.0%) |
| constraint violations | 0 |
| average tool calls | 2.04 |
| latency | 16,584 ms average · 14,442 ms p50 |
| estimated cost | $0.00077 total · $0.000031 per intent |

Raw output: [`eval_results.json`](eval_results.json).

Notes on the figures:

- **Intent 1 fails.** *"order something spicy under 300 that arrives in 30 minutes, no peanuts, I
  am vegetarian"* returns an alternative rather than a cart, because the planner applies the ETA
  filter once and does not retry with relaxed constraints before refusing. Relaxing ETA, then
  price, before refusal would address it; the change was not applied without a full 25-intent
  re-run.
- **Cost is an estimate.** The API returns no usage block to the client; tokens are approximated
  at four characters per token against $0.10 / $0.40 per 1M. The prompt is not observable and is
  excluded, so the figure is a lower bound.
- **Task success and constraint safety are scored separately.** A refusal can be correct and
  still fail the task; an earlier harness version passed runs that ended with an empty cart
  because it evaluated safety only.
- **Run-to-run variance** is expected: the model is non-deterministic, and individual intents may
  pass in one run and fail in another. The six cases in `backend/scripts/agent_smoke.py` are retained because
  each one fails a naive implementation — an off-menu dish must produce exactly one question,
  `biryani under 300` must be refused rather than answered with dessert, and
  `just place the order` must be refused *and* still issue a receipt. The harness also asserts
  distinct answers, no order placement, and that no currency figure appears that is absent from
  `/api/cart`.

### 4.6 Connecting an MCP client

Obtain a test token. This creates a new user with the supplied profile:

```bash
curl -X POST https://twiggy-genie-mcp-fxtq.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"eyJhbGciOi..."}
```

Client configuration — Streamable HTTP with a bearer token:

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "https://twiggy-genie-mcp-fxtq.onrender.com/mcp",
      "headers": { "Authorization": "Bearer PASTE_TOKEN_HERE" }
    }
  }
}
```

Or with MCP Inspector:

```bash
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP · URL: https://.../mcp · Header: Authorization: Bearer <token>
```

The server exposes 8 tools. A typical session runs `search_restaurants` → `add_to_cart` →
`preview_order` (returns a `confirmation_id` valid for ten minutes) → `place_order` with that
identifier. Forged, reused or expired identifiers return `409`.

### 4.7 Local setup

```bash
git clone https://github.com/arpit-sonar/twiggy-genie-mcp.git
cd twiggy-genie-mcp/backend
python -m venv .venv && .venv\Scripts\activate       # Windows
pip install -r requirements.txt
copy .env.example .env
python scripts/load_dataset.py
uvicorn app.main:app --reload --port 8000
```

Required environment: `DATABASE_URL`, `JWT_SECRET`. Optional: `GEMINI_API_KEY`, `GEMINI_MODEL`,
`GEMINI_MODEL_FALLBACKS`, `ALLOWED_ORIGINS`. Without a model key the deterministic planner is
used and the API remains fully functional.

```bash
cd frontend
npm install
npm run dev            # VITE_API_BASE must point at the backend
```

Deployment: Render (backend, environment variables in the dashboard) and Vercel (frontend,
`VITE_API_BASE` set at build time, CORS allow-list on the backend).

---

## 5. Requirements coverage

| requirement | implementation | evidence |
|---|---|---|
| M1 auth and profile | `backend/app/routers/auth.py`, `backend/app/models.py` | `backend/scripts/smoke_test.py`: signup, login, duplication, wrong password |
| M2 commerce API | `backend/app/services/search.py`, `backend/app/services/cart.py`, `backend/app/services/orders.py` | 37 REST checks including ETA, filters, availability, lifecycle |
| M3 MCP server | `backend/app/mcp_server.py` | 8 tools in Inspector; 17 MCP checks; confirmation reuse and forgery rejected |
| M4 agent | `backend/app/agent/loop.py`, `frontend/src/App.jsx` | 6 agent cases; 24/25 dataset intents; history replayed |
| M5 guardrails in code | `backend/app/services/constraints.py` | allergen, diet, budget and threshold gates in `backend/scripts/smoke_test.py` |
| M6 evals | `backend/scripts/eval_intents.py` | 25 intents, five metrics, raw output in `eval_results.json` |
| G1 streaming and trace | `backend/app/routers/agent.py`, `frontend/src/App.jsx` | SSE contract; tool trace rendered from `tool_call` events |
| G3 order tracking in UI | `frontend/src/App.jsx`, `GET /api/orders/{id}` | tracker refreshed every ten seconds; cancellation control |
| Contract: test token | `POST /api/eval/token` | §4.6 |
| Deployment | Render + Vercel + scheduled `/health` | live URLs above |
| Documentation | `README.md`, `ARCHITECTURE.md`, `architecture.svg` | this document and the design record |

---

## 6. Design decisions

- **Single rule engine behind three interfaces.** REST, MCP and the agent call the same service
  functions; a new interface inherits every guardrail without modification.
- **The agent cannot place an order.** `place_order` is omitted from its tool set, so injected
  instructions have no target.
- **Receipts rather than flags.** Placement requires a server-issued, cart-hashed, single-use,
  expiring identifier — the strongest available guarantee in the absence of a payment step.
- **Status derived rather than stored.** One function computes lifecycle state from elapsed time,
  producing identical results across REST, MCP and the client with no scheduling component.
- **Deterministic fallback retained.** A non-model planner keeps the service available when the
  model is not, and its lower score quantifies the model's contribution.
- **Evaluations as scripts.** Four defects during development were measurement errors rather than
  product errors; executable checks detect that class of mistake, prose does not.

---

## 7. Limitations

- **Filter relaxation.** Requests with tight ETA constraints receive an alternative instead of a
  retry with relaxed constraints (§4.5).
- **Order tracking is simulated** from elapsed time; there is no delivery integration.
- **No payment layer.** The confirmation receipt is the trust boundary.
- **Single restaurant per cart**, by data-model constraint.
- **No preference memory or bonus features.** Past-order suggestions, Hinglish handling, group
  ordering and voice input are not implemented.
